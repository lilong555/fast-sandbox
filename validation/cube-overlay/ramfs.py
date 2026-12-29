import stat
from pathlib import Path

with Path("ramfs.cpio").open("wb") as stream:

    def align(n):
        stream.write(b"\0" * (-stream.tell() % n))

    def entry(ino, path, mode, data=b"", rdev=(0, 0)):
        name = path.encode() + b"\0"
        fields = (
            ino,
            mode,
            0,
            0,
            2 if stat.S_ISDIR(mode) else 1,
            0,
            len(data),
            0,
            0,
            *rdev,
            len(name),
            0,
        )
        stream.write(b"070701" + b"".join(f"{number:08x}".encode() for number in fields))
        stream.write(name)
        align(4)
        stream.write(data)
        align(4)

    entry(1, "dev", stat.S_IFDIR | 0o755)
    entry(2, "dev/console", stat.S_IFCHR | 0o600, rdev=(5, 1))
    entry(3, "dev/null", stat.S_IFCHR | 0o666, rdev=(1, 3))
    entry(4, "dev/ttyS0", stat.S_IFCHR | 0o600, rdev=(4, 64))
    entry(5, "init", stat.S_IFREG | 0o755, Path("init").read_bytes())
    entry(6, "TRAILER!!!", 0)
    align(512)
