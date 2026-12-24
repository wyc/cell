"""Darwin getattrlistbulk(2) for mount validation, no document reads or cache."""

import ctypes
import errno
import os
import struct

# sys/attr.h, in the order in which Darwin packs common attributes. Require
# an explicit returned mask on every entry, never interpret omitted fields.
NAME, DEVICE, TYPE = 1, 2, 8
OWNER, MODE, ACCESS = 0x8000, 0x20000, 0x200000
RETURNED = 0x80000000
COMMON = RETURNED | NAME | DEVICE | TYPE | OWNER | MODE | ACCESS
LINKCOUNT = 1
REQUEST = struct.pack("=HH5I", 5, 0, COMMON, 0, 0, LINKCOUNT, 0)
# Record size, attribute_set_t, attrreference_t, dev_t, vnode type, uid,
# permissions and effective user access. Only regular files need link count.
HEADER = struct.Struct("=6IiIi4I")
LINKS = struct.Struct("=I")
NAME_REF = 24
VREG, VDIR = 1, 2


class Unsupported(Exception):
    """Retry this whole directory using per-entry stat and access checks."""


def records(buf, count):
    offset = 0
    for _ in range(count):
        if offset + HEADER.size > len(buf):
            raise Unsupported
        (
            size,
            common,
            volume,
            dirs,
            files,
            fork,
            delta,
            length,
            dev,
            kind,
            uid,
            mode,
            access,
        ) = HEADER.unpack_from(buf, offset)
        end = offset + size
        if (
            common != COMMON
            or volume
            or dirs
            or fork
            or files not in (0, LINKCOUNT)
            or size < HEADER.size
            or end > len(buf)
        ):
            raise Unsupported
        start = offset + NAME_REF + delta
        if (
            start < offset + HEADER.size + (LINKS.size if files else 0)
            or length < 2
            or start + length > end
            or buf[start + length - 1] != 0
        ):
            raise Unsupported
        name = bytes(buf[start : start + length - 1])
        if kind != VDIR and files != LINKCOUNT:
            raise Unsupported
        links = LINKS.unpack_from(buf, offset + HEADER.size)[0] if files else 0
        yield name, dev, kind, uid, mode, access, links
        offset = end


class Reader:
    def __init__(self):
        fn = ctypes.CDLL(None, use_errno=True).getattrlistbulk
        fn.argtypes = (
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint64,
        )
        fn.restype = ctypes.c_int
        self.read = fn
        self.buf = bytearray(128 * 1024)
        self.address = (ctypes.c_char * len(self.buf)).from_buffer(self.buf)

    def files(self, parent, names, directories):
        # Use a separate directory cursor. Compare with fwalk's file set so a
        # short enumeration, duplicate or renamed file can't escape validation.
        expected = {os.fsencode(name) for name in names}
        folders = {os.fsencode(name) for name in directories}
        if len(expected) != len(names) or len(folders) != len(directories):
            raise Unsupported
        fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            while True:
                n = self.read(fd, REQUEST, self.address, len(self.buf), 0)
                if n < 0:
                    error = ctypes.get_errno()
                    if error in (
                        errno.ENOTSUP,
                        errno.EINVAL,
                        errno.ERANGE,
                        errno.ENOSYS,
                    ):
                        raise Unsupported
                    raise OSError(error, os.strerror(error))
                if not n:
                    break
                for name, dev, kind, uid, mode, access, links in records(self.buf, n):
                    group = folders if kind == VDIR else expected
                    if name not in group:
                        raise ValueError("Mounted files changed during validation.")
                    group.remove(name)
                    if kind != VDIR:
                        yield dev, kind, uid, mode, access, links
            if expected or folders:
                raise ValueError("Mounted files changed during validation.")
        finally:
            os.close(fd)
