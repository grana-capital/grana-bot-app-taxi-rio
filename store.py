"""Small JSON files shared by threads, processes and the two copies of the plugin that coexist during a reload."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path


def write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


class Store:
    """A dict on disk. update() is atomic; a broken file raises instead of looking empty (it may hold the 24 h cap)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextlib.contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.path.with_name(self.path.name + ".lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def read(self) -> dict:
        try:
            d = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(d, dict):
            raise ValueError(self.path.name)
        return d

    def update(self, fn):
        """fn changes the dict in place; its return value is returned."""
        with self._lock():
            d = self.read()
            r = fn(d)
            write_private(self.path, json.dumps(d, ensure_ascii=False).encode())
            return r

    def pop(self, key):
        return self.update(lambda d: d.pop(key, None))

    def put(self, key, value) -> None:
        self.update(lambda d: d.__setitem__(key, value))

    def clear(self) -> None:
        with self._lock():
            self.path.unlink(missing_ok=True)
