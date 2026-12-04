"""Cross-process atomic append for JSONL audit logs.

Why this module exists
----------------------
``os.open(path, O_APPEND)`` + ``os.write`` *looks* atomic, and on POSIX with a
single small write it mostly is. On Windows the CRT resolves O_APPEND by
seeking to end-of-file and then writing as two separate steps, so two processes
appending at the same instant overwrite each other's tail. Measured against this
package's own audit log shape (330-byte JSON records, 6 writer processes x 400
records):

    plain O_APPEND   -> 1,656 of 2,400 lines landed (31% silently lost),
                        13 lines unparseable (tail fragments such as ``}}``)
    locked append    -> 2,400 of 2,400 lines landed, 0 unparseable

That is exactly the corruption signature found in the live ``_locks/events.jsonl``
(11 fragment lines, all ``}}``), so every JSONL writer in this package goes
through :func:`append_line`.

The lock
--------
Writers serialise on an advisory byte lock over **byte 0** of the target file.
The byte matters: locking at end-of-file gives each writer a *different* offset,
which is not a mutex at all (an earlier attempt did that and still lost data).
Byte 0 is a position every writer agrees on.

The lock is advisory and best-effort: if it cannot be taken within
``lock_timeout`` the line is still written rather than dropped, because losing
an audit line is worse than a rare interleave. ``OSError`` from the write itself
propagates, so callers keep their existing "audit must never break the action"
guards.
"""

from __future__ import annotations

import os
import time

if os.name == "nt":  # pragma: no cover - platform split
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:  # pragma: no cover - platform split
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def append_line(path: str, payload: bytes, lock_timeout: float = 5.0) -> None:
    """Append ``payload`` (one record, newline included) to ``path`` atomically.

    ``payload`` must already be encoded UTF-8 and end with ``b"\\n"``.
    Raises ``OSError`` if the file cannot be opened or written.
    """
    if not payload.endswith(b"\n"):
        payload += b"\n"

    # O_RDWR (not O_WRONLY): Windows byte locks need read access on the handle.
    # Deliberately NOT O_APPEND - we place the write offset ourselves while
    # holding the lock, which is what makes the append atomic.
    fd = os.open(path, os.O_CREAT | os.O_RDWR)
    try:
        deadline = time.monotonic() + lock_timeout
        locked = _try_lock(fd)
        while not locked and time.monotonic() < deadline:
            time.sleep(0.001)
            locked = _try_lock(fd)
        try:
            os.lseek(fd, 0, os.SEEK_END)
            written = 0
            while written < len(payload):
                written += os.write(fd, payload[written:])
        finally:
            if locked:
                _unlock(fd)
    finally:
        os.close(fd)


def append_json_line(path: str, text: str, lock_timeout: float = 5.0) -> None:
    """Convenience wrapper for an already-serialised JSON string."""
    append_line(path, text.encode("utf-8"), lock_timeout=lock_timeout)
