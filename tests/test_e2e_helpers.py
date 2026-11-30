"""Helpers of the end-to-end test (tests/e2e), checked without running the pipeline (#51)."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).parent / "e2e" / "test_echolas_e2e.py"
_spec = importlib.util.spec_from_file_location("echolas_e2e_helpers", _PATH)
e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e2e)


def test_newick_spaces_are_not_leaves():
    leaves, clades = e2e._leaf_sets("(SA1:0.1, (SA2:0.2, SA3:0.3)90/100:0.01 ,\n SB1:0.4);\n")
    assert leaves == {"SA1", "SA2", "SA3", "SB1"}
    assert {"SA2", "SA3"} in clades and set() not in clades


def test_workdir_that_is_a_file_fails_clearly(tmp_path):
    path = tmp_path / "file"
    path.write_text("x")
    with pytest.raises(pytest.fail.Exception, match="is a file, not a directory"):
        e2e._prepare_workdir(path)
    assert path.read_text() == "x"


def test_workdir_of_someone_else_is_refused(tmp_path):
    (tmp_path / "notes.txt").write_text("mine")
    with pytest.raises(pytest.fail.Exception, match="was not created by this test"):
        e2e._prepare_workdir(tmp_path)
    assert (tmp_path / "notes.txt").exists()


def test_workdir_of_an_earlier_run_is_wiped(tmp_path):
    root = tmp_path / "e2e"
    e2e._prepare_workdir(root)
    for name in ("data", "workspace"):
        (root / name / "deep").mkdir(parents=True)
    (root / "xcalibur.stderr.log").write_text("old")
    e2e._prepare_workdir(root)
    assert sorted(p.name for p in root.iterdir()) == [e2e.MARKER]


def test_workdir_of_an_earlier_run_with_new_files_is_refused(tmp_path):
    root = tmp_path / "e2e"
    e2e._prepare_workdir(root)
    (root / "workspace").mkdir()
    (root / "analysis.ipynb").write_text("someone's work")
    with pytest.raises(pytest.fail.Exception, match="also holds analysis.ipynb"):
        e2e._prepare_workdir(root)
    assert (root / "analysis.ipynb").exists() and (root / "workspace").exists()


def test_a_new_workdir_is_created_with_the_marker(tmp_path):
    root = tmp_path / "a" / "b"
    e2e._prepare_workdir(root)
    assert (root / e2e.MARKER).is_file()
