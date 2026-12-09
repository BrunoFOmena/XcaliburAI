"""Nextflow adapter: plans and executes runs with logs and provenance."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from xcalibur.execution.base import (
    EngineNotFoundError,
    RunInterrupted,
    RunResult,
    RunSpec,
    UnsupportedPlatformError,
)
from xcalibur.execution.software import collect_software
from xcalibur.provenance import RunRecord

_VERSION_TIMEOUT = 30
_CANCEL_GRACE = 10
_POLL = 0.2
_SWEEP_GRACE = 5


class NextflowEngine:
    name = "nextflow"

    def __init__(self, executable: str = "nextflow") -> None:
        self.executable = executable

    def build_command(self, spec: RunSpec) -> list[str]:
        """Build the argument list (never a shell string) from validated parts."""
        profile = spec.profile or spec.plugin.manifest.workflow.profile
        cmd = [self.executable, "run", str(spec.plugin.workflow_path.absolute())]
        if profile:
            cmd += ["-profile", profile]
        if spec.resume:
            cmd.append("-resume")
        for key in sorted(spec.params):
            cmd += [f"--{key}", _render(spec.params[key])]
        for key in sorted(spec.inputs):
            # The subprocess runs inside the run directory, so paths must be absolute.
            cmd += [f"--{key}", str(spec.inputs[key].absolute())]
        cmd += ["-with-report", str(_report_path(spec))]
        return cmd

    def version(self) -> str | None:
        """Version string reported by the executable, or None if unavailable."""
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                [self.executable, "-version"],
                capture_output=True,
                text=True,
                timeout=_VERSION_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        # Real Nextflow prints an ASCII banner ("N E X T F L O W") before the version line.
        for line in proc.stdout.splitlines():
            if "version" in line.lower():
                return line.strip()
        return None

    def check_available(self) -> None:
        """Raise if a real run cannot start here: an unsupported platform
        (``UnsupportedPlatformError``) or no Nextflow executable (``EngineNotFoundError``).
        Callers use it to fail before printing or creating anything."""
        if not supports_execution():
            raise UnsupportedPlatformError(
                "Running workflows is supported on Linux and macOS only (Nextflow does not run "
                "natively on Windows). Use WSL, or plan the run with --dry-run."
            )
        if shutil.which(self.executable) is None:
            raise EngineNotFoundError(
                f"Nextflow executable '{self.executable}' was not found. Install Nextflow "
                "(https://www.nextflow.io/docs/latest/install.html) and make sure it is on "
                "PATH, or pass the full path to the executable."
            )

    def run(self, spec: RunSpec) -> RunResult:
        """Plan (``spec.dry_run``) or execute a run and write its provenance record.

        While Nextflow runs, SIGINT/SIGTERM cancel it (the run ends ``cancelled``). One that
        arrives after Nextflow ended on its own does not cancel anything: the run keeps its
        real outcome and ``RunInterrupted`` (a ``KeyboardInterrupt``) carrying the
        ``RunResult`` is raised once the record is written (#55). Signal
        handlers can only be installed from the main thread: called from any other thread,
        a run is not cancelled by a signal and Python delivers it to the main thread as
        usual. Code that runs several workflows in parallel threads has to stop them itself.
        """
        command = self.build_command(spec)
        if spec.dry_run:
            return RunResult(run_id=spec.run_id, status="planned", command=command)
        if spec.workspace is None:
            raise ValueError("A workspace is required to execute a run (dry_run=False).")
        self.check_available()

        # From here on SIGINT/SIGTERM only request cancellation; they never raise, so no
        # signal can leave Nextflow running or skip the provenance record.
        with _CancelRequest() as cancel:
            result = self._execute(spec, command, cancel)
        # The handlers are restored, all of them before any signal could run one (#116):
        # a signal from now on reaches the caller directly. One
        # that came after Nextflow ended on its own (while the group was swept or the
        # record written) did not cancel anything, but must not be lost either (#55).
        if cancel.requested and result.status != "cancelled":
            _note_late_interrupt(result, cancel.signal_name)
            raise RunInterrupted(result, cancel.signal_name)
        return result

    def _execute(self, spec: RunSpec, command: list[str], cancel: _CancelRequest) -> RunResult:
        run_dir = spec.run_dir.absolute()
        log_path = run_dir / "nextflow.log"
        manifest = spec.plugin.manifest
        # The record (with the engine version, which takes a moment) is built before the
        # run directory exists, so the directory never shows up long without a record.
        record = RunRecord(
            run_id=spec.run_id,
            domain=manifest.name,
            domain_version=manifest.version,
            engine=self.name,
            engine_version=self.version(),
            container=manifest.workflow.container,
            command=command,
            params=spec.params,
            inputs={k: str(v.absolute()) for k, v in spec.inputs.items()},
            resumed=spec.resume,
        )
        # Creates the run directory and claims the attempt number atomically (status
        # "running"). A new run (not a resume) may only claim the first attempt: if another
        # run took it since the plan was checked, RunExistsError, before the log is opened
        # or Nextflow started (#59).
        record.reserve(run_dir, new=not spec.resume)
        attempt = record.attempt

        try:
            status, returncode = self._launch(spec, command, cancel, run_dir, log_path, attempt)
        except BaseException:
            # Anything unexpected (an OSError on the log or the report, a bug while waiting):
            # the record must not stay "running" forever. Mark it failed, then re-raise.
            record.status = "failed"
            record.finished_at = datetime.now(UTC)
            record.write(run_dir)
            raise

        record.status = status
        record.returncode = returncode
        record.finished_at = datetime.now(UTC)
        record.software = _software(run_dir, cancelled=status == "cancelled")
        record_path = record.write(run_dir)
        return RunResult(
            run_id=spec.run_id,
            status=status,  # type: ignore[arg-type]
            command=command,
            returncode=returncode,
            log_path=log_path,
            run_dir=run_dir,
            record_path=record_path,
        )


    def _launch(
        self,
        spec: RunSpec,
        command: list[str],
        cancel: _CancelRequest,
        run_dir: Path,
        log_path: Path,
        attempt: int,
    ) -> tuple[str, int | None]:
        """Start Nextflow and wait for it; return ``(status, returncode)``."""
        status = "failed"
        returncode: int | None = None
        with log_path.open("a" if attempt > 1 else "w", encoding="utf-8") as log:
            if cancel.requested:
                status = "cancelled"
                log.write("xcalibur: run cancelled before Nextflow started (SIGINT/SIGTERM)\n")
            else:
                # Nextflow refuses to overwrite a report: set the old one aside, and drop it
                # only once the new process has started (put it back if it cannot start).
                report = _report_path(spec)
                previous_report = report.with_name(report.name + ".previous")
                # A backup left by an attempt that died between setting the report aside and
                # starting Nextflow is that attempt's report: put it back, so it is handled
                # like any report. With a report present, the stale backup is replaced (#59).
                if previous_report.exists() and not report.exists():
                    previous_report.replace(report)
                set_aside = report.exists()
                if set_aside:
                    report.replace(previous_report)
                try:
                    proc = subprocess.Popen(  # noqa: S603 - built from manifest + validated params
                        command,
                        cwd=run_dir,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,  # own process group, so children can be stopped
                    )
                except OSError as exc:
                    if set_aside:
                        previous_report.replace(report)
                    log.write(f"xcalibur: could not start Nextflow: {exc}\n")
                else:
                    if set_aside:
                        previous_report.unlink(missing_ok=True)
                    try:
                        returncode, cancelled = _wait(proc, cancel)
                    finally:
                        # Any unexpected error while waiting: never leave the group behind.
                        if proc.poll() is None:
                            returncode = _terminate(proc)
                        # Nextflow can exit (failed, cancelled or even succeeded) while tasks
                        # it started, such as a conda environment build, are still running.
                        _sweep_group(proc)
                    if cancelled:
                        status = "cancelled"
                        log.write("xcalibur: run cancelled (SIGINT/SIGTERM)\n")
                    else:
                        status = "succeeded" if returncode == 0 else "failed"
        return status, returncode


def _note_late_interrupt(result: RunResult, signal_name: str) -> None:
    """Say in the run's log that a stop request came after the run ended (best effort)."""
    if result.log_path is None:
        return
    try:
        with result.log_path.open("a", encoding="utf-8") as log:
            log.write(
                f"xcalibur: {signal_name} received after Nextflow had ended; the run is kept "
                f"as {result.status}\n"
            )
    except OSError:
        pass


def _software(run_dir: Path, cancelled: bool = False) -> dict | None:
    """What the tasks used, for the record; never lets a failure here fail the run.

    A cancelled run does not call Docker, so the cancellation returns quickly (#97).
    """
    try:
        return collect_software(run_dir, describe_images=not cancelled)
    except Exception as exc:  # noqa: BLE001 - provenance is best effort, the run is done
        return {"notes": [f"software could not be collected: {type(exc).__name__}: {exc}"]}


def supports_execution() -> bool:
    """True where runs can be executed and cancelled as a process group (POSIX)."""
    return hasattr(os, "killpg") and hasattr(signal, "SIGKILL")


def _report_path(spec: RunSpec) -> Path:
    return spec.run_dir.absolute() / "nextflow_report.html"


def _signal_group(proc: subprocess.Popen[bytes], sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _wait(proc: subprocess.Popen[bytes], cancel: _CancelRequest) -> tuple[int, bool]:
    """Wait for the run; on a cancel request stop the group. Returns (returncode, cancelled)."""
    while True:
        if cancel.requested:
            return _terminate(proc), True
        try:
            return proc.wait(timeout=_POLL), False
        except subprocess.TimeoutExpired:
            continue


def _terminate(proc: subprocess.Popen[bytes]) -> int:
    _signal_group(proc, signal.SIGTERM)
    try:
        return proc.wait(timeout=_CANCEL_GRACE)
    except subprocess.TimeoutExpired:
        _signal_group(proc, signal.SIGKILL)
        return proc.wait()


def _group_exists(proc: subprocess.Popen[bytes]) -> bool:
    """True while ``killpg(pgid, 0)`` finds the run's group, zombies included.

    A group we may not signal (``PermissionError``: the id now belongs to another user's
    processes) is not the run's, so it does not count.
    """
    try:
        os.killpg(proc.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _group_alive(proc: subprocess.Popen[bytes]) -> bool:
    """True while the run's process group has a member that can still be stopped.

    A member that already exited but was not reaped yet (a zombie) does not count: a
    signal does nothing to it, and it lasts until its parent reaps it, which may be never
    when xcalibur runs as PID 1 in a container without an init (``docker run --init``).
    ``killpg(pgid, 0)`` counts zombies, so on Linux the members are read from ``/proc``;
    without a usable ``/proc`` (macOS, or one of another PID namespace) zombies still
    count, and the sweep may wait its grace time.
    """
    if not _group_exists(proc):
        return False
    live = _group_has_live_member(proc.pid)
    return True if live is None else live


def _group_has_live_member(pgid: int, proc_root: str = "/proc") -> bool | None:
    """Whether group ``pgid`` has a member that is not a zombie, read from ``/proc``.

    A process whose main thread exited while other threads still run shows the zombie
    state too: it counts as live when it still has more than one thread.

    None when ``/proc`` cannot be used, so the caller falls back to ``killpg``: not Linux,
    or a ``/proc`` of another PID namespace (its ``self`` is not our pid), where the
    group ids would not match ours.
    """
    try:
        if os.readlink(os.path.join(proc_root, "self")) != str(os.getpid()):
            return None
        entries = os.listdir(proc_root)
    except OSError:
        return None
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, name, "stat"), "rb") as handle:
                stat = handle.read()
        except OSError:
            continue  # exited meanwhile
        # "pid (comm) state ppid pgrp ... num_threads (20th) ...": comm may hold spaces
        # and parentheses, so fields are counted after its closing one.
        fields = stat[stat.rfind(b")") + 1 :].split()
        if len(fields) < 18 or not fields[2].isdigit() or int(fields[2]) != pgid:
            continue
        if fields[0] not in (b"Z", b"X"):
            return True
        if fields[17].isdigit() and int(fields[17]) > 1:
            return True  # main thread gone, other threads still running
    return False


def _sweep_group(proc: subprocess.Popen[bytes]) -> None:
    """Stop whatever is left in the run's process group after Nextflow itself exited.

    The group is the run's own session, so anything still in it is an orphan of the run.
    SIGTERM goes to the group whenever it exists, zombies included (harmless to them), so
    a member ``/proc`` could not see (forked after the listing) still gets it; ``/proc``
    only decides whether to wait and send SIGKILL.
    """
    if not _group_exists(proc):
        return
    _signal_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + _SWEEP_GRACE
    while time.monotonic() < deadline:
        if not _group_alive(proc):
            return
        time.sleep(0.1)
    _signal_group(proc, signal.SIGKILL)


class _CancelRequest:
    """Turns SIGINT/SIGTERM into a cancel request for the duration of a run.

    The handlers only set a flag, so a signal can arrive at any point (before the
    subprocess starts, right after it, or a second Ctrl+C while stopping it) without
    interrupting the code that stops Nextflow and writes the record. Signals can only be
    handled in the main thread; elsewhere this is a no-op (see ``NextflowEngine.run``). A
    signal the process already ignores stays ignored.
    """

    _SIGNALS = (signal.SIGINT, signal.SIGTERM)

    def __init__(self) -> None:
        self.requested = False
        self.signal_name = ""
        self._previous: dict[int, object] = {}

    def _handler(self, signum, frame) -> None:
        if not self.requested:
            self.signal_name = signal.Signals(signum).name
        self.requested = True

    def __enter__(self) -> _CancelRequest:
        if threading.current_thread() is threading.main_thread():
            for sig in self._SIGNALS:
                if signal.getsignal(sig) is signal.SIG_IGN:
                    continue
                self._previous[sig] = signal.signal(sig, self._handler)
        return self

    def __exit__(self, *exc: object) -> None:
        if not self._previous:
            return
        # Restore every handler even if a signal runs one of them midway (#116): a Ctrl+C
        # between two restorations would raise KeyboardInterrupt from the first one and
        # leave the other signal bound to this finished request. Blocking both signals
        # keeps one sent to this thread pending until the mask is lifted, but the mask is
        # per thread: with another thread alive (the log follower of FollowingEngine) the
        # kernel can deliver it there, and Python still runs the handler here at the next
        # check. So each restoration also runs in the ``finally`` of the one before.
        items = [
            (sig, previous if previous is not None else signal.SIG_DFL)
            for sig, previous in self._previous.items()
        ]
        self._previous.clear()
        if hasattr(signal, "pthread_sigmask"):
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, self._SIGNALS)
            try:
                _restore_each(items)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        else:
            _restore_each(items)


def _restore_each(items: list[tuple[int, object]]) -> None:
    """Restore the handlers one by one, each in the ``finally`` of the one before, so an
    exception raised by a signal after one restoration still restores the rest. A second
    signal while the ``finally`` runs can still cut it short: this is best effort."""
    if not items:
        return
    (sig, handler), rest = items[0], items[1:]
    try:
        signal.signal(sig, handler)
    finally:
        _restore_each(rest)


def _render(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if text.startswith("-") and not _is_number(text):
        raise ValueError(f"Parameter value {text!r} would be read as an engine option.")
    return text


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True
