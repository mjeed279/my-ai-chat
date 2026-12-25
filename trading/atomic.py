"""Whole files or none. A process that dies while writing leaves the old file, never half of a new
one that the next step would read as complete. The text goes to a temporary file in the same
directory (``os.replace`` is atomic only inside one file system), reaches the disk, then takes the
name. Nothing is left behind when writing fails.
"""

from __future__ import annotations

import json
import os


def write_text(path, text: str) -> None:
    """Replace ``path`` by ``text`` (UTF-8, line ends as given). Creates the directory."""
    path = os.fspath(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json(path, obj, **kw) -> None:
    """``json.dumps(obj, **kw)`` into ``path``. An object JSON cannot hold leaves the old file."""
    write_text(path, json.dumps(obj, **kw))
