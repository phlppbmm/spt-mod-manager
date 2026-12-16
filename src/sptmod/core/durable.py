"""Making sure that what was written survives a power cut."""

import ctypes
import os
import sys
from collections.abc import Iterable
from pathlib import Path


def flush(folder: Path, files: Iterable[Path] = ()) -> None:
    """Wait until everything written so far is on the disk.

    Linux flushes the whole file system of ``folder`` at once, which takes a
    fraction of the time of flushing thousands of files one by one. Windows
    offers that to administrators only, so there ``files`` are flushed; git
    does the same for what it records.

    Raises:
        OSError: the system could not write everything.
    """
    if sys.platform == "win32":
        for file in files:
            with file.open("rb+") as handle:
                os.fsync(handle.fileno())
    else:
        handle = os.open(folder, os.O_RDONLY)
        try:
            if ctypes.CDLL(None, use_errno=True).syncfs(handle) != 0:
                number = ctypes.get_errno()
                raise OSError(number, os.strerror(number))
        finally:
            os.close(handle)
