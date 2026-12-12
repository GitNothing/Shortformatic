from dataclasses import asdict
import json
import sqlite3
import threading

import pytest

from video_trimmer.models import ExportPreset, TrimRange
from video_trimmer.projects import load_project, save_project, validate_state


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "source video.mp4"
    data = bytes(range(256)) * 20000
    source.write_bytes(data)
    state = {
        "version": 1, "source_name": source.name,
        "trims": [asdict(TrimRange("second", 2, 3, "custom", True, True, .2, .3, True, .25, True)),
                  asdict(TrimRange("first", 0, 1, "other"))],
        "preset": ExportPreset.WEB.value, "output_dir": str(tmp_path / "Clips"),
        "autosave_enabled": True, "autosave_seconds": 31,
        "sequence": 5, "active_trim": "second",
    }
    return tmp_path / "project.cliplet", source, state, data


def test_project_is_self_contained_after_move_and_source_deletion(project, tmp_path):
    path, source, state, data = project
    save_project(path, source, state)
    source.unlink()
    moved = tmp_path / "moved.cliplet"
    path.rename(moved)
    restored, extracted, directory = load_project(moved)
    try:
        assert restored == state
        assert extracted.name == "source video.mp4"
        assert extracted.read_bytes() == data
        assert [row["id"] for row in restored["trims"]] == ["second", "first"]
    finally:
        directory.cleanup()


def test_autosave_updates_only_metadata_and_does_not_recopy_source(project):
    path, source, state, data = project
    save_project(path, source, state)
    original_size = path.stat().st_size
    source.unlink()  # Updating an existing project never reads the source.
    changed = {**state, "autosave_seconds": 120, "trims": list(reversed(state["trims"]))}
    save_project(path, source, changed, update=True)
    assert path.stat().st_size == original_size
    loaded, video, directory = load_project(path)
    try:
        assert loaded == changed
        assert video.read_bytes() == data
    finally:
        directory.cleanup()
    assert not path.with_name(path.name + "-journal").exists()


def test_cancelled_save_preserves_existing_project(project):
    path, source, state, _ = project
    save_project(path, source, state)
    previous = path.read_bytes()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        save_project(path, source, state, cancel=cancel)
    assert path.read_bytes() == previous
    assert not list(path.parent.glob(".shortformatic-*.tmp"))


def test_failed_save_does_not_replace_existing_project(project):
    path, source, state, _ = project
    save_project(path, source, state)
    previous = path.read_bytes()
    with pytest.raises(FileNotFoundError):
        save_project(path, source.with_name("missing.mp4"), state)
    assert path.read_bytes() == previous
    assert not list(path.parent.glob(".shortformatic-*.tmp"))


def test_detects_embedded_media_corruption(project):
    path, source, state, _ = project
    save_project(path, source, state)
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE media SET data=? WHERE chunk=0", (b"damaged",))
    with pytest.raises(ValueError, match="damaged"):
        load_project(path)


@pytest.mark.parametrize("seconds", [0, 30, 30.5, True, 86401])
def test_autosave_interval_must_be_greater_than_30(project, seconds):
    _, _, state, _ = project
    with pytest.raises(ValueError, match="seconds"):
        validate_state({**state, "autosave_seconds": seconds})


@pytest.mark.parametrize("name", ["../video.mp4", "C:\\video.mp4", "folder/video.mp4", "bad\x00.mp4"])
def test_project_cannot_extract_outside_its_temp_directory(project, name):
    _, _, state, _ = project
    with pytest.raises(ValueError, match="filename"):
        validate_state({**state, "source_name": name})


def test_invalid_project_does_not_create_a_new_file(tmp_path):
    missing = tmp_path / "missing.cliplet"
    with pytest.raises(sqlite3.OperationalError):
        load_project(missing)
    assert not missing.exists()


def test_invalid_manifest_does_not_overwrite_saved_state(project):
    path, source, state, _ = project
    save_project(path, source, state)
    with pytest.raises(ValueError):
        save_project(path, source, {**state, "autosave_seconds": 30}, update=True)
    with sqlite3.connect(path) as connection:
        saved = json.loads(connection.execute("SELECT value FROM metadata WHERE key='state'").fetchone()[0])
        assert saved == state
