"""Advisory file locks that work on macOS, Linux and Windows.

POSIX uses ``fcntl.flock`` on the whole file. Windows has no ``fcntl``; there the
lock is ``msvcrt.locking`` on one byte far past the end of the file, so other
processes can still read what the holder wrote (for example its pid). In both cases the OS drops the lock
when the process exits.
"""

import os
import sys
import time

if sys.platform == "win32":
    import msvcrt

    _LOCK_OFFSET = 1 << 30  # past any real content; Windows allows locks beyond EOF

    def try_lock(fd: int) -> bool:
        """Take an exclusive lock without waiting. Return False if another process holds it."""
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
        finally:
            os.lseek(fd, 0, os.SEEK_SET)

    def unlock(fd: int) -> None:
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.lseek(fd, pos, os.SEEK_SET)

else:
    import errno
    import fcntl

    def try_lock(fd: int) -> bool:
        """Take an exclusive lock without waiting. Return False if another process holds it."""
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                return False
            raise

    def unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def lock(fd: int, poll_seconds: float = 0.05) -> None:
    """Take an exclusive lock, waiting as long as needed."""
    while not try_lock(fd):
        time.sleep(poll_seconds)
