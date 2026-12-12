"""Portable project storage: embedded media plus transactional editing state.

Media is copied in bounded chunks on the first save. Subsequent saves update
only the small JSON document, so autosave does not recopy a multi-GB video.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import threading

from PySide6.QtCore import QThread, Signal

from .models import ExportPreset, TrimRange

PROJECT_SUFFIX = ".shortformatic"
PROJECT_SUFFIXES = (PROJECT_SUFFIX, ".cliplet")
CHUNK_SIZE = 4 * 1024 * 1024


def validate_state(state: dict) -> dict:
    if not isinstance(state, dict) or state.get("version") != 1:
        raise ValueError("Unsupported or invalid Shortformatic project version.")
    name = state.get("source_name")
    if not isinstance(name, str) or not name or Path(name).name != name or any(c in name for c in '\\/:\x00'):
        raise ValueError("The project contains an invalid source filename.")
    ExportPreset(state["preset"])
    rows = state.get("trims")
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError("Invalid project trim list.")
    ids = set()
    for row in rows:
        trim = TrimRange(**row)
        for value in (trim.start, trim.end, trim.fade_in_duration, trim.fade_out_duration, trim.volume):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("Project trim values must be finite numbers.")
        if trim.start < 0 or trim.end <= trim.start or not 0 <= trim.volume <= 1 or min(trim.fade_in_duration, trim.fade_out_duration) <= 0:
            raise ValueError("Invalid trim times, fades or volume in the project.")
        if not isinstance(trim.id, str) or not trim.id or trim.id in ids or not isinstance(trim.filename, str):
            raise ValueError("Invalid or duplicate trim identity in the project.")
        for flag in (trim.fade_in, trim.fade_out, trim.volume_enabled, trim.muted):
            if not isinstance(flag, bool):
                raise ValueError("Invalid project checkbox setting.")
        ids.add(trim.id)
    seconds = state.get("autosave_seconds", 60)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 31 <= seconds <= 86400:
        raise ValueError("Save per seconds must be between 31 and 86400.")
    if not isinstance(state.get("autosave_enabled", True), bool) or not isinstance(state.get("output_dir", ""), str):
        raise ValueError("Invalid project output or autosave settings.")
    sequence = state.get("sequence", len(rows))
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ValueError("Invalid project trim numbering.")
    if state.get("active_trim") is not None and not isinstance(state["active_trim"], str):
        raise ValueError("Invalid active project trim.")
    return state


def _check_cancel(cancel: threading.Event | None):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Project operation cancelled.")


def _read_state(connection: sqlite3.Connection) -> dict:
    row = connection.execute("SELECT value FROM metadata WHERE key='state'").fetchone()
    if row is None or len(row[0]) > 16 * 1024 * 1024:
        raise ValueError("This file is not a valid Shortformatic project.")
    return validate_state(json.loads(row[0]))


def save_project(path: Path, source: Path, state: dict, *, update: bool = False,
                 cancel: threading.Event | None = None) -> None:
    state = validate_state(state)
    path, source = Path(path).resolve(), Path(source).resolve()
    if path == source:
        raise ValueError("A project cannot replace its source video.")
    _check_cancel(cancel)
    serialized = json.dumps(state, ensure_ascii=False, allow_nan=False)
    if update:
        # A read/write URI never silently creates a missing or moved project.
        connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)
        try:
            previous = _read_state(connection)
            if previous["source_name"] != state["source_name"]:
                raise ValueError("The saved project's source video has changed. Use Save Project As.")
            with connection:
                _check_cancel(cancel)
                connection.execute("UPDATE metadata SET value=? WHERE key='state'", (serialized,))
        finally:
            connection.close()
        return
    descriptor, temporary_name = tempfile.mkstemp(prefix=".shortformatic-", suffix=".tmp", dir=path.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        connection = sqlite3.connect(temporary)
        try:
            with connection:
                connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                connection.execute("CREATE TABLE media (chunk INTEGER PRIMARY KEY, data BLOB NOT NULL)")
                digest, size = hashlib.sha256(), 0
                with source.open("rb") as video:
                    index = 0
                    while data := video.read(CHUNK_SIZE):
                        _check_cancel(cancel)
                        connection.execute("INSERT INTO media VALUES (?, ?)", (index, data))
                        digest.update(data)
                        size += len(data)
                        index += 1
                if not size:
                    raise ValueError("The source video is empty.")
                connection.executemany("INSERT INTO metadata VALUES (?, ?)", [
                    ("state", serialized), ("sha256", digest.hexdigest()), ("size", str(size)),
                ])
        finally:
            connection.close()
        _check_cancel(cancel)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def load_project(path: Path, cancel: threading.Event | None = None):
    """Return validated state, an extracted video, and its owned temp directory."""
    directory = tempfile.TemporaryDirectory(prefix="shortformatic-project-")
    try:
        connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            state = _read_state(connection)
            metadata = dict(connection.execute("SELECT key, value FROM metadata WHERE key IN ('sha256', 'size')"))
            source = Path(directory.name) / state["source_name"]
            digest, size = hashlib.sha256(), 0
            with source.open("xb") as target:
                for index, (chunk, data) in enumerate(connection.execute("SELECT chunk, data FROM media ORDER BY chunk")):
                    _check_cancel(cancel)
                    if chunk != index or len(data) > CHUNK_SIZE:
                        raise ValueError("The project's embedded video is damaged.")
                    target.write(data)
                    digest.update(data)
                    size += len(data)
            if not size or str(size) != metadata.get("size") or digest.hexdigest() != metadata.get("sha256"):
                raise ValueError("The project's embedded video is incomplete or damaged.")
        finally:
            connection.close()
        _check_cancel(cancel)
        return state, source, directory
    except BaseException:
        directory.cleanup()
        raise


class ProjectWorker(QThread):
    saved = Signal(str, object)
    loaded = Signal(str, object, object, object)
    failed = Signal(str)

    def __init__(self, path: Path, source: Path | None = None, state: dict | None = None,
                 update: bool = False):
        super().__init__()
        self.path, self.source, self.state, self.update = path, source, state, update
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            if self.source is None:
                state, source, directory = load_project(self.path, self._cancel)
                self.loaded.emit(str(self.path), state, source, directory)
            else:
                save_project(self.path, self.source, self.state, update=self.update, cancel=self._cancel)
                self.saved.emit(str(self.path), self.state)
        except InterruptedError:
            pass
        except Exception as exc:
            self.failed.emit(str(exc))
