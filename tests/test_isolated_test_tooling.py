"""Synthetic-only regression tests for the local test launcher's staging policy."""
import importlib.util
import os
from pathlib import Path

import pytest


@pytest.fixture
def runner(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_isolated_tests.py"
    spec = importlib.util.spec_from_file_location("isolated_runner_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "STAGE_FILES", ("tests/test_example.py",))
    return module


def test_staging_only_copies_manifest(runner, tmp_path):
    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    (source / "tests/test_example.py").write_text("# synthetic test\n")
    (source / "tests/unreviewed.py").write_text("# must not be staged\n")
    (source / "tests/unreviewed.txt").write_text("synthetic unrelated input")
    stage = tmp_path / "stage"
    runner._stage_workspace(source, stage)
    assert sorted(str(p.relative_to(stage)) for p in stage.rglob("*") if p.is_file()) == [
        "tests/test_example.py",
    ]


@pytest.mark.parametrize("kind", ["leaf-symlink", "parent-symlink", "fifo", "directory"])
def test_staging_rejects_nonregular_inputs(runner, tmp_path, kind):
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "synthetic-target"
    target.mkdir()
    (target / "test_example.py").write_text("# synthetic test\n")
    if kind == "parent-symlink":
        (source / "tests").symlink_to(target, target_is_directory=True)
    else:
        (source / "tests").mkdir()
        leaf = source / "tests/test_example.py"
        if kind == "leaf-symlink":
            leaf.symlink_to(target / "test_example.py")
        elif kind == "fifo":
            os.mkfifo(leaf)
        else:
            leaf.mkdir()
    stage = tmp_path / "stage"
    with pytest.raises(ValueError, match="regular file/directory"):
        runner._stage_workspace(source, stage)
    assert not stage.exists(), "validation must finish before any input is copied"


@pytest.mark.parametrize("item", ["../outside.py", "/outside.py"])
def test_staging_rejects_manifest_escape(runner, monkeypatch, tmp_path, item):
    monkeypatch.setattr(runner, "STAGE_FILES", (item,))
    with pytest.raises(ValueError, match="invalid staged path"):
        runner._stage_workspace(tmp_path, tmp_path / "stage")
