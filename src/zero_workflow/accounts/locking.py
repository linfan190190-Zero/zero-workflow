"""Coordinate writers with existing Zero Box processes sharing this directory."""
from contextlib import contextmanager
import os
from pathlib import Path


class BoxBusy(RuntimeError):
    pass


@contextmanager
def exclusive_store(directory: Path):
    """Own the data directory before service initialization, including first-run writes."""
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / ".server.lock"
    if lock.is_symlink() or lock.resolve().parent != directory.resolve():
        raise ValueError("无效的服务锁路径。")
    with lock.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BoxBusy("账号目录正在使用。") from exc
        yield  # The OS releases the lock on close or process exit.
