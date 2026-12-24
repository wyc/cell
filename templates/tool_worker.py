"""Unprivileged command worker. Only this sandbox mounts task files."""

import json
import os
import resource
import select
import selectors
import signal
import socket
import subprocess
import sys
import time


def check_privileges(supervisor):
    """Check the actual worker after exec, without mounting procfs."""
    import ctypes
    import errno

    libc = ctypes.CDLL(None, use_errno=True)
    # Linux capability ABI v3, two 32-bit words each for effective, permitted
    # and inheritable. Empty permitted and inheritable sets imply no ambient.
    header = (ctypes.c_uint32 * 2)(0x20080522, 0)
    caps = (ctypes.c_uint32 * 6)()
    if (
        os.getresuid() != (os.geteuid(),) * 3
        or os.getresgid() != (os.getegid(),) * 3
        or not os.geteuid()
        or not os.getegid()
        or os.getgroups()
        or resource.getrlimit(resource.RLIMIT_CORE) != (0, 0)
        or libc.capget(header, caps) != 0
        or any(caps)
        or libc.prctl(39, 0, 0, 0, 0) != 1  # PR_GET_NO_NEW_PRIVS
        or libc.prctl(21, 0, 0, 0, 0) != 2  # PR_GET_SECCOMP, filter
    ):
        raise RuntimeError("unsafe worker privileges")
    for cap in range(65):
        result = libc.prctl(23, cap, 0, 0, 0)  # PR_CAPBSET_READ
        if result == -1 and cap and ctypes.get_errno() == errno.EINVAL:
            break
        if result != 0:
            raise RuntimeError("unsafe capability bounding set")
    else:
        raise RuntimeError("unknown capability range")
    number = {"aarch64": 219, "x86_64": 250}[os.uname().machine]
    if libc.syscall(number, 0, -3, 0, 0, 0) != -1 or ctypes.get_errno() != errno.EPERM:
        raise RuntimeError("worker keyring policy missing")
    if supervisor:
        # Namespace init accepts signals from peers only for installed
        # handlers. Undo Python's interactive SIGINT handler before readiness.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        if (
            os.getpid() != 1
            or libc.prctl(4, 0, 0, 0, 0) != 0  # PR_SET_DUMPABLE
            or libc.prctl(3, 0, 0, 0, 0) != 0  # PR_GET_DUMPABLE
        ):
            raise RuntimeError("unsafe tool supervisor")


def execute(command, control=None):
    proc = subprocess.Popen(
        ["/bin/bash", "--noprofile", "--norc", "-c", command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
    output = bytearray()
    deadline = time.monotonic() + 60
    try:
        with selectors.DefaultSelector() as events:
            events.register(proc.stdout, selectors.EVENT_READ)
            if control is not None:
                events.register(control, selectors.EVENT_READ)
            while True:
                left = deadline - time.monotonic()
                ready = events.select(left) if left > 0 else []
                if not ready:
                    return b"\1Command timed out"
                if any(key.fileobj is control for key, _ in ready):
                    # The controller left while a command was still running.
                    # Abort the process group and fail collection.
                    raise SystemExit(1)
                block = os.read(proc.stdout.fileno(), 8192)
                if not block:
                    break
                output.extend(block)
                if len(output) > 65536:
                    return b"\1" + output[:65500] + b"\nOutput limit reached"
        code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        if code:
            return b"\1" + output[:65500] + f"\nExit status {code}".encode()
        return b"\0" + output
    except subprocess.TimeoutExpired:
        return b"\1Command timed out"
    finally:
        proc.stdout.close()
        # Reap a producer that has already exited or received SIGPIPE.
        # Kill a still-running command group only after this brief grace.
        try:
            proc.wait(timeout=0.1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


def check_network():
    if [name for _, name in socket.if_nameindex()] != ["lo"]:
        raise RuntimeError("expected isolated worker loopback")
    # The controller holds this exact address until it gets our ready byte.
    # No listener is created and no packets need to leave this namespace.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 8080))


def check_mounts(expected):
    if not expected:
        if os.path.lexists("/mnt"):
            raise RuntimeError("unexpected mount directory")
        return
    if {"/mnt/" + name for name in os.listdir("/mnt")} != set(expected):
        raise RuntimeError("unexpected mount set")
    required = os.ST_RDONLY | os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
    for target in expected:
        if os.statvfs(target).f_flag & required != required or os.access(
            target, os.W_OK
        ):
            raise RuntimeError("unsafe worker mount")
        with os.scandir(target) as entries:
            next(entries, None)


def terminal():
    """Give Bash its own controlling PTY inside the worker for job control."""
    import errno
    import pty
    import termios
    import tty

    def write(fd, data):
        while data:
            data = data[os.write(fd, data) :]

    def exit_code(status):
        code = os.waitstatus_to_exitcode(status)
        return code if code >= 0 else 128 - code

    size = termios.tcgetwinsize(0)
    saved = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        pid, master = pty.fork()
        if not pid:
            termios.tcsetwinsize(0, size)
            os.environ.update(HISTFILE="/dev/null", PS1=r"\w \$ ", SHELL="/bin/bash")
            os.execl("/bin/bash", "bash", "--noprofile", "--norc", "-i")
        try:
            while True:
                ready, _, _ = select.select([master, 0], [], [], 0.2)
                if not ready:
                    # Background jobs can retain the slave after Bash exits.
                    # The worker PID namespace must end with the shell.
                    ended, status = os.waitpid(pid, os.WNOHANG)
                    if ended:
                        return exit_code(status)
                current = termios.tcgetwinsize(0)
                if current != size:
                    termios.tcsetwinsize(master, current)
                    size = current
                for fd in ready:
                    try:
                        data = os.read(fd, 8192)
                    except OSError as exc:
                        if fd != master or exc.errno != errno.EIO:
                            raise
                        data = b""
                    if not data:
                        if fd == 0:
                            raise RuntimeError("terminal disconnected")
                        return exit_code(os.waitpid(pid, 0)[1])
                    write(1 if fd == master else master, data)
        finally:
            os.close(master)
    finally:
        termios.tcsetattr(0, termios.TCSANOW, saved)
        termios.tcflush(0, termios.TCIFLUSH)


def read_command():
    """Consume only the bounded argv frame. The program inherits raw stdin."""

    def take(size):
        data = bytearray()
        while len(data) < size:
            chunk = os.read(0, size - len(data))
            if not chunk:
                raise ValueError("incomplete command")
            data.extend(chunk)
        return data

    size = int.from_bytes(take(4), "big")
    if not 0 < size <= 65536:
        raise ValueError("invalid command size")
    argv = json.loads(take(size).decode("utf-8"))
    if (
        not isinstance(argv, list)
        or not 1 <= len(argv) <= 1024
        or any(not isinstance(arg, str) or "\0" in arg for arg in argv)
        or not argv[0]
    ):
        raise ValueError("invalid command")
    return argv


def main():
    check_privileges(sys.argv[1:2] not in (["shell"], ["exec"]))
    if (
        os.geteuid() == 0
        or os.getcwd() != "/home/agent/work"
        or any(
            os.path.exists(path)
            for path in (
                "/proc/self",
                "/sys",
                "/opt/runtime",
                "/run/link",
                "/run/worker.py",
                "/run/adapter.py",
                "/home/agent/.local/share/opencode",
                "/home/agent/.config",
            )
        )
        or any(k.startswith(("OPENCODE_", "CELL_", "SSH_")) for k in os.environ)
        or not os.access("/home/agent/out", os.W_OK)
    ):
        raise RuntimeError("invalid tool environment")
    check_network()
    if sys.argv[1:2] in (["shell"], ["exec"]):
        end = 3 + int(sys.argv[2])
        check_mounts(sys.argv[3:end])
        if sys.argv[1] == "shell":
            raise SystemExit(terminal())
        argv = read_command()
        try:
            os.execvp(argv[0], argv)
        except FileNotFoundError:
            print("Command not found in this worker.", file=sys.stderr)
            raise SystemExit(127)
        except OSError:
            print("Cannot execute this program in the worker.", file=sys.stderr)
            raise SystemExit(126)
    check_mounts(sys.argv[1:])
    with (
        socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as server,
        socket.fromfd(1, socket.AF_UNIX, socket.SOCK_STREAM) as control,
    ):
        serve(server, control)


def serve(server, control):
    control.sendall(b"1")
    while True:
        # As PID 1 we also adopt orphaned descendants. Only reap between
        # calls, when execute() has collected its own child's exit status.
        while True:
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break
        readable, _, _ = select.select([control, server], [], [], 1)
        if control in readable:
            if control.recv(1) != b"Q":
                raise SystemExit(1)
            return
        if server not in readable:
            continue
        link, _ = server.accept()
        with link:
            try:
                link.settimeout(5)
                with link.makefile("rb") as stream:
                    command = stream.read(65537)
                if not 0 < len(command) <= 65536 or b"\0" in command:
                    continue
                link.sendall(execute(command, control))
            except (ValueError, OSError):
                continue


if __name__ == "__main__":
    main()
