"""Session-scoped, text-only preview. Never forward a browser request."""

import contextlib
import secrets
import socketserver
import subprocess
import sys
import threading
import time


def allowed(request, host, token):
    lines = request.split(b"\r\n")
    if (
        not lines
        or lines[0] != b"GET /" + token + b" HTTP/1.1"
        or lines[-2:] != [b"", b""]
    ):
        return False
    seen = set()
    for row in lines[1:-2]:
        name, sep, value = row.partition(b":")
        key = name.lower()
        if (
            not sep
            or key != key.strip()
            or key in seen
            or key
            in (
                b"origin",
                b"referer",
                b"transfer-encoding",
                b"content-length",
                b"upgrade",
                b"authorization",
            )
        ):
            return False
        seen.add(key)
        if key == b"host" and value.strip() != host:
            return False
        if key == b"sec-fetch-site" and value.strip() != b"none":
            return False
    return b"host" in seen


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        end = time.monotonic() + 2
        request = bytearray()
        try:
            while b"\r\n\r\n" not in request:
                if len(request) >= 8192 or time.monotonic() >= end:
                    return
                self.request.settimeout(max(0.01, end - time.monotonic()))
                chunk = self.request.recv(8192 - len(request))
                if not chunk:
                    return
                request.extend(chunk)
            if len(request) > 8192 or not allowed(
                bytes(request), self.server.host, self.server.token
            ):
                return
            status = b"503 Service Unavailable"
            data = b"Preview unavailable"
            if time.monotonic() >= self.server.after:
                self.server.after = time.monotonic() + 1
                try:
                    body = self.server.capture()
                    if 0 < len(body) <= 256 * 1024:
                        body.decode("utf8")
                        data = body
                        status = b"200 OK"
                except (subprocess.SubprocessError, OSError, ValueError):
                    pass
            self.request.settimeout(1)
            self.request.sendall(
                b"HTTP/1.1 " + status + b"\r\nConnection: close\r\n"
                b"Cache-Control: no-store\r\nContent-Type: text/plain; charset=utf-8\r\n"
                b"X-Content-Type-Options: nosniff\r\nContent-Security-Policy: sandbox; default-src 'none'; frame-ancestors 'none'\r\n"
                b"Referrer-Policy: no-referrer\r\nCross-Origin-Resource-Policy: same-origin\r\n"
                b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data
            )
        except OSError:
            return


@contextlib.contextmanager
def listener(capture):
    # One request at a time, with an absolute read deadline. No framework
    # logging, URL decoding, browser header forwarding or upstream redirects.
    token = secrets.token_urlsafe(32)

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        server.after = 0
        host = "127.0.0.1:" + str(server.server_address[1])
        server.host = host.encode()
        server.token = token.encode()
        server.capture = capture
        thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield f"http://{host}/{token}"
        finally:
            server.shutdown()
            thread.join()


@contextlib.contextmanager
def preview(port, capture):
    if port is None:
        yield
        return
    with listener(capture) as url:
        print(
            f"Local text preview of worker port {port}. Keep this session URL private.\n{url}",
            file=sys.stderr,
            flush=True,
        )
        yield
