"""Run provenance: everything needed to reproduce and audit an execution.

The record is read while its run goes on (``get_run_status``, ``read_results``, the chat's
``/runs``), so it is never written in place: each version goes to a temporary file in the
same directory and is then put in place whole (#59).
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from xcalibur.version import __version__
from xcalibur.workspace import validate_run_id


class RunExistsError(FileExistsError):
    """A new run (not a resume) found the first attempt of its ``run_id`` already taken."""


class RunRecord(BaseModel):
    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    xcalibur_version: str = __version__
    domain: str
    domain_version: str
    engine: str
    command: list[str]
    params: dict[str, Any]
    inputs: dict[str, str] = Field(default_factory=dict)
    status: str = "planned"
    returncode: int | None = None
    engine_version: str | None = None
    container: str | None = None
    resumed: bool = False
    attempt: int = 1
    finished_at: datetime | None = None
    software: dict[str, Any] | None = None
    """Tools the run's tasks used: conda packages per process and container images with
    their tool lists (see ``xcalibur.execution.software``); None when nothing ran."""

    @field_validator("run_id")
    @classmethod
    def _safe_run_id(cls, value: str) -> str:
        return validate_run_id(value)

    @property
    def filename(self) -> str:
        """First attempt: ``run-<id>.json``; later ones: ``run-<id>.attempt-<n>.json``."""
        return self.filename_for(self.run_id, self.attempt)

    @staticmethod
    def next_attempt(directory: Path, run_id: str) -> int:
        """Number of the next attempt, from the records already in ``directory``."""
        validate_run_id(run_id)
        existing = {p.name for p in directory.glob(f"run-{run_id}*.json")}
        attempt = 1
        while RunRecord.filename_for(run_id, attempt) in existing:
            attempt += 1
        return attempt

    def reserve(self, directory: Path, *, new: bool = False) -> Path:
        """Claim the next free attempt number in ``directory`` and write this record there.

        The record is published exclusively and whole (see ``_publish_new``), so two runs
        of the same ``run_id`` started at the same time never get the same attempt, and no
        reader sees the file half written. With ``new`` (a run that is not a resume) only
        the first attempt may be claimed: if it is taken, ``RunExistsError``, so of two new
        runs of one ``run_id`` started together exactly one goes on. Sets ``attempt`` and
        ``status="running"``; :meth:`write` later replaces the file with the outcome.
        """
        directory.mkdir(parents=True, exist_ok=True)
        attempt = 1 if new else self.next_attempt(directory, self.run_id)
        while True:
            path = directory / self.filename_for(self.run_id, attempt)
            claimed = self.model_copy(update={"attempt": attempt, "status": "running"})
            try:
                _publish_new(path, claimed.model_dump_json(indent=2))
            except FileExistsError:
                if new:
                    raise RunExistsError(f"run {self.run_id!r} already exists") from None
                attempt += 1
                continue
            self.attempt = attempt
            self.status = "running"
            return path

    @staticmethod
    def filename_for(run_id: str, attempt: int) -> str:
        if attempt == 1:
            return f"run-{run_id}.json"
        return f"run-{run_id}.attempt-{attempt}.json"

    def write(self, directory: Path) -> Path:
        """Write the record over its attempt's file in one step (``os.replace``): a reader
        gets the previous version or this one, never a partial file."""
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / self.filename
        temp = _write_temp(path, self.model_dump_json(indent=2))
        try:
            os.replace(temp, path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        return path


def _write_temp(path: Path, text: str) -> Path:
    """``text`` in a new hidden file next to ``path`` (``.<name>.<random>.tmp``): outside
    the ``run-<id>*.json`` pattern that readers list, with the usual file permissions."""
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:12]}.tmp")
    handle = temp.open("x", encoding="utf-8")
    try:
        with handle:
            handle.write(text)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


def _publish_new(path: Path, text: str) -> None:
    """Create ``path`` holding ``text``, only if it does not exist (``FileExistsError``).

    The complete file is hard-linked into place, which fails if the name is taken, so a
    reader never sees it partly written. A file system without hard links (FAT/exFAT, some
    network shares) falls back to creating ``path`` exclusively and writing it in place:
    still a single owner, but a reader may then catch the file before its content.
    """
    temp = _write_temp(path, text)
    try:
        try:
            os.link(temp, path)
        except FileExistsError:
            raise
        except OSError:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(text)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:  # the record is in place; a stray hidden file must not fail the run
            pass
