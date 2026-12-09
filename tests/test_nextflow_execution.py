import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from xcalibur.agents.core_tools import RunArgs, preview_run, run_pipeline
from xcalibur.agents.tools import ToolContext, ToolError
from xcalibur.execution import nextflow
from xcalibur.execution.base import (
    EngineNotFoundError,
    RunInterrupted,
    RunSpec,
    UnsupportedPlatformError,
)
from xcalibur.execution.nextflow import NextflowEngine
from xcalibur.manifest import DomainManifest
from xcalibur.provenance import RunExistsError, RunRecord
from xcalibur.registry import DomainPlugin, DomainRegistry
from xcalibur.workspace import Workspace

FAKE = """#!/bin/sh
if [ "$1" = "-version" ]; then
  printf "      N E X T F L O W\\n      version 24.04.0 build 5917\\n"; exit 0
fi
echo "args: $@"
echo "stdin: $(readlink /proc/$$/fd/0)"
case "$*" in *--fail*) echo "boom" >&2; exit 3;; esac
case "$*" in *--hang*) sleep 30;; esac
case "$*" in *--leak*) sleep 30 & echo "left $!"; exit 1;; esac
exit 0
"""


def fake_nextflow(tmp_path: Path) -> str:
    path = tmp_path / "bin" / "nextflow"
    path.parent.mkdir()
    path.write_text(FAKE)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def make_plugin(container="img:1"):
    manifest = DomainManifest.model_validate(
        {
            "name": "demo",
            "display_name": "demo",
            "version": "1.2.3",
            "workflow": {"entrypoint": "main.nf", "container": container},
            "params": [{"name": "mode", "default": "AUTO"}],
        }
    )
    return DomainPlugin(manifest=manifest, root=Path("/pkg"))


def spec(tmp_path, **kw):
    kw.setdefault("params", {"mode": "AUTO"})
    return RunSpec(
        plugin=make_plugin(), workspace=Workspace(tmp_path / "ws").ensure(), dry_run=False, **kw
    )


def test_success_creates_run_dir_log_and_record(tmp_path):
    s = spec(tmp_path)
    result = NextflowEngine(fake_nextflow(tmp_path)).run(s)
    assert result.status == "succeeded" and result.returncode == 0
    assert result.run_dir == tmp_path / "ws" / "runs" / s.run_id
    assert "args: run /pkg/main.nf" in result.log_path.read_text()
    record = json.loads(result.record_path.read_text())
    assert record["status"] == "succeeded"
    assert record["run_id"] == s.run_id
    assert record["engine_version"] == "version 24.04.0 build 5917"
    assert record["container"] == "img:1"
    assert record["params"] == {"mode": "AUTO"}
    assert record["command"][1] == "run"


def test_failure_preserves_log_and_returncode(tmp_path):
    result = NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path, params={"fail": True}))
    assert result.status == "failed" and result.returncode == 3
    assert "boom" in result.log_path.read_text()
    assert json.loads(result.record_path.read_text())["returncode"] == 3


def test_missing_binary_gives_clear_error(tmp_path):
    with pytest.raises(EngineNotFoundError, match="not found"):
        NextflowEngine("definitely-not-installed").run(spec(tmp_path))
    assert list((tmp_path / "ws" / "runs").iterdir()) == []


def test_dry_run_touches_nothing(tmp_path):
    s = RunSpec(plugin=make_plugin(), params={}, workspace=Workspace(tmp_path / "ws"))
    result = NextflowEngine("definitely-not-installed").run(s)
    assert result.status == "planned"
    assert not (tmp_path / "ws").exists()


def test_resume_flag(tmp_path):
    s = spec(tmp_path, resume=True)
    assert "-resume" in NextflowEngine().build_command(s)
    assert "-resume" not in NextflowEngine().build_command(spec(tmp_path))


def test_command_is_a_list_with_no_shell_interpretation(tmp_path):
    cmd = NextflowEngine().build_command(spec(tmp_path, params={"x": "a; rm -rf /"}))
    assert "a; rm -rf /" in cmd and isinstance(cmd, list)


def test_execution_requires_workspace():
    s = RunSpec(plugin=make_plugin(), params={}, dry_run=False)
    with pytest.raises(ValueError, match="workspace is required"):
        NextflowEngine("nextflow").run(s)


def test_relative_paths_become_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = RunSpec(
        plugin=make_plugin(),
        params={},
        inputs={"reads": Path("data/r.fq")},
        workspace=Workspace(Path("ws")),
    )
    cmd = NextflowEngine().build_command(s)
    assert cmd[cmd.index("--reads") + 1] == str(tmp_path / "data" / "r.fq")
    assert Path(cmd[cmd.index("-with-report") + 1]).is_absolute()


def test_option_like_value_is_rejected_but_negative_numbers_pass(tmp_path):
    engine = NextflowEngine()
    with pytest.raises(ValueError, match="engine option"):
        engine.build_command(spec(tmp_path, params={"x": "-with-docker"}))
    assert "-1" in engine.build_command(spec(tmp_path, params={"x": -1}))


def test_resume_reuses_run_dir_appends_log_and_replaces_report(tmp_path):
    engine = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    r1 = engine.run(first)
    report = r1.run_dir / "nextflow_report.html"
    report.write_text("old")
    r2 = engine.run(spec(tmp_path, run_id=first.run_id, resume=True))
    assert r2.run_dir == r1.run_dir and r2.status == "succeeded"
    assert r2.log_path.read_text().count("args: run") == 2
    assert not report.exists()
    assert json.loads(r2.record_path.read_text())["resumed"] is True


@pytest.mark.skipif(sys.platform == "win32", reason="posix signals")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_signal_cancels_run(tmp_path, sig):
    script = f"""
import sys
sys.path.insert(0, {str(Path(__file__).parent.parent / "src")!r})
from pathlib import Path
from xcalibur.execution.base import RunSpec
from xcalibur.execution.nextflow import NextflowEngine
from xcalibur.manifest import DomainManifest
from xcalibur.registry import DomainPlugin
from xcalibur.workspace import Workspace
wf = {{"entrypoint": "m.nf"}}
m = DomainManifest.model_validate(
    {{"name": "d", "display_name": "d", "version": "1", "workflow": wf}}
)
s = RunSpec(plugin=DomainPlugin(manifest=m, root=Path("/p")), params={{"hang": True}},
            workspace=Workspace(Path({str(tmp_path / "ws")!r})).ensure(), dry_run=False)
print(NextflowEngine({fake_nextflow(tmp_path)!r}).run(s).status, flush=True)
"""
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    deadline = time.time() + 15
    while time.time() < deadline and not list((tmp_path / "ws" / "runs").glob("*/nextflow.log")):
        time.sleep(0.1)
    time.sleep(0.5)
    os.kill(proc.pid, sig)
    out, _ = proc.communicate(timeout=20)
    assert out.strip() == "cancelled"
    record = next((tmp_path / "ws" / "runs").glob("*/run-*.json"))
    assert json.loads(record.read_text())["status"] == "cancelled"


@pytest.mark.parametrize("bad", ["../x", "a/b", "", "a b", "x\n", "..", "-x", "_x"])
def test_invalid_run_id_is_rejected_without_touching_disk(tmp_path, bad):
    ws = Workspace(tmp_path / "ws")
    with pytest.raises(ValueError, match="Invalid run_id"):
        RunSpec(plugin=make_plugin(), params={}, workspace=ws, run_id=bad)
    with pytest.raises(ValueError, match="Invalid run_id"):
        ws.run_dir(bad)
    assert not (tmp_path / "ws").exists()


def test_resume_keeps_one_record_per_attempt(tmp_path):
    engine = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path, params={"fail": True})
    r1 = engine.run(first)
    r2 = engine.run(spec(tmp_path, run_id=first.run_id, resume=True))
    r3 = engine.run(spec(tmp_path, run_id=first.run_id, resume=True))
    assert r1.record_path.name == f"run-{first.run_id}.json"
    assert r2.record_path.name == f"run-{first.run_id}.attempt-2.json"
    assert r3.record_path.name == f"run-{first.run_id}.attempt-3.json"
    records = [json.loads(r.record_path.read_text()) for r in (r1, r2, r3)]
    assert [r["attempt"] for r in records] == [1, 2, 3]
    assert records[0]["status"] == "failed" and records[0]["resumed"] is False
    assert records[1]["resumed"] is True


def test_report_kept_when_resume_cannot_start(tmp_path):
    engine = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    run_dir = engine.run(first).run_dir
    report = run_dir / "nextflow_report.html"
    report.write_text("old")
    with pytest.raises(EngineNotFoundError):
        NextflowEngine("definitely-not-installed").run(
            spec(tmp_path, run_id=first.run_id, resume=True)
        )
    assert report.read_text() == "old"


def test_record_inputs_are_absolute_and_stdin_is_closed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = spec(tmp_path, inputs={"reads": Path("data/r.fq")})
    result = NextflowEngine(fake_nextflow(tmp_path)).run(s)
    inputs = json.loads(result.record_path.read_text())["inputs"]
    assert inputs == {"reads": str(tmp_path / "data" / "r.fq")}
    if Path("/proc/self/fd/0").exists():  # Linux: the engine reads from /dev/null, never a tty
        assert "stdin: /dev/null" in result.log_path.read_text()


def test_concurrent_attempts_of_one_run_id_never_collide(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    records = [
        RunRecord(run_id="r1", domain="d", domain_version="1", engine="e", command=[], params={})
        for _ in range(16)
    ]
    barrier = threading.Barrier(len(records))

    def claim(record):
        barrier.wait()
        return record.reserve(run_dir)

    with ThreadPoolExecutor(len(records)) as pool:
        paths = list(pool.map(claim, records))
    assert sorted(r.attempt for r in records) == list(range(1, 17))
    assert len(set(paths)) == 16
    assert all(json.loads(p.read_text())["status"] == "running" for p in paths)


def test_record_says_running_while_the_engine_runs(tmp_path):
    engine = NextflowEngine(fake_nextflow(tmp_path))
    s = spec(tmp_path, params={"hang": True})
    seen = {}
    real_wait = subprocess.Popen.wait

    def wait(proc, timeout=None):
        record = s.run_dir / f"run-{s.run_id}.json"
        seen.setdefault("status", json.loads(record.read_text())["status"])
        os.killpg(proc.pid, signal.SIGKILL)  # the whole group, so `sleep` goes too
        return real_wait(proc, timeout)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess.Popen, "wait", wait)
        result = engine.run(s)
    assert seen["status"] == "running"
    assert json.loads(result.record_path.read_text())["status"] == "failed"


def test_unexpected_error_marks_the_record_failed_and_stops_the_run(tmp_path, monkeypatch):
    import xcalibur.execution.nextflow as nf

    def broken_wait(proc, cancel):
        raise RuntimeError("bug while waiting")

    monkeypatch.setattr(nf, "_wait", broken_wait)
    s = spec(tmp_path, params={"hang": True})
    with pytest.raises(RuntimeError, match="bug while waiting"):
        NextflowEngine(fake_nextflow(tmp_path)).run(s)
    record = json.loads((s.run_dir / f"run-{s.run_id}.json").read_text())
    assert record["status"] == "failed" and record["finished_at"] is not None


def test_report_kept_when_the_process_cannot_start(tmp_path):
    good = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    run_dir = good.run(first).run_dir
    report = run_dir / "nextflow_report.html"
    report.write_text("old")
    broken = tmp_path / "broken" / "nextflow"
    broken.parent.mkdir()
    broken.write_text("#!/definitely/not/an/interpreter\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    result = NextflowEngine(str(broken)).run(spec(tmp_path, run_id=first.run_id, resume=True))
    assert result.status == "failed" and result.returncode is None
    assert report.read_text() == "old"
    assert not (run_dir / "nextflow_report.html.previous").exists()


def test_old_report_is_dropped_once_the_process_starts(tmp_path):
    engine = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    run_dir = engine.run(first).run_dir
    (run_dir / "nextflow_report.html").write_text("old")
    engine.run(spec(tmp_path, run_id=first.run_id, resume=True))
    assert not (run_dir / "nextflow_report.html").exists()
    assert not (run_dir / "nextflow_report.html.previous").exists()


def test_profile_overrides_the_manifest_default(tmp_path):
    plugin = make_plugin()
    plugin.manifest.workflow.profile = "standard"
    base = {"plugin": plugin, "params": {}}
    assert NextflowEngine().build_command(RunSpec(**base))[3:5] == ["-profile", "standard"]
    cmd = NextflowEngine().build_command(RunSpec(**base, profile="test"))
    assert cmd[3:5] == ["-profile", "test"] and "standard" not in cmd


# -- cancellation lifecycle (#20) --------------------------------------------------------

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="posix signals")
linux_proc = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")


class StraySignal(Exception):
    """A SIGINT/SIGTERM that no run handler took: the test fails, the session goes on."""


@pytest.fixture(autouse=True)
def stray_signal_guard():
    """Tests here send SIGINT to pytest itself. If a regression leaves a signal to the
    previous handler, Python's default would stop the whole session (KeyboardInterrupt)
    or kill it (SIGTERM); this handler turns it into an exception in that test (#56)."""
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        yield
        return

    def guard(signum, frame):
        raise StraySignal(f"{signal.Signals(signum).name} reached the test's own handler")

    previous = {sig: signal.signal(sig, guard) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _stat(path: Path) -> tuple[bytes, int, int] | None:
    """(state, pgrp, num_threads) from a /proc/<pid>/stat, read as bytes and independently
    of the engine; None if the process is gone."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    fields = data[data.rfind(b")") + 1 :].split()
    if len(fields) < 18:
        return None
    return fields[0], int(fields[2]), int(fields[17])


def _running(state: bytes, threads: int) -> bool:
    """Not a zombie, or a zombie main thread whose other threads still run."""
    return state not in (b"Z", b"X") or threads > 1


def process_stopped(pid: int, timeout: float = 5.0) -> bool:
    """True once ``pid`` has exited. A zombie counts as exited: who reaps an orphan (init,
    a subreaper, or nobody when the tests run as PID 1 in a container) is not up to
    xcalibur. Without /proc (macOS) an exited orphan is seen only once launchd reaps it."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if Path("/proc/self/stat").exists():
            info = _stat(Path(f"/proc/{pid}/stat"))
            if info is None or not _running(info[0], info[2]):
                return True
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
        time.sleep(0.05)
    return False


def group_is_gone(pgid: int, timeout: float = 5.0) -> bool:
    """True once no process (Nextflow or a child it started) is left running in the group.

    On Linux a zombie is not counted: an orphan the run stopped is reaped by init or a
    subreaper, or by nobody when the tests run as PID 1 (#56). Without /proc (macOS) the
    group must disappear, which relies on launchd reaping the orphans."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if Path("/proc/self/stat").exists():
            infos = (_stat(path) for path in Path("/proc").glob("[0-9]*/stat"))
            if not any(i and i[1] == pgid and _running(i[0], i[2]) for i in infos):
                return True
        else:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return True
        time.sleep(0.05)
    return False


def track_start(monkeypatch, interrupt: bool) -> list[int]:
    """Record the run's pid; with ``interrupt``, send SIGINT to ourselves right after the
    run's Popen returns, which was the race window before #20."""
    started: list[int] = []
    real_popen = subprocess.Popen

    def popen(cmd, *args, **kwargs):
        proc = real_popen(cmd, *args, **kwargs)
        if list(cmd[1:2]) == ["run"]:
            started.append(proc.pid)
            if interrupt:
                os.kill(os.getpid(), signal.SIGINT)
        return proc

    monkeypatch.setattr(nextflow.subprocess, "Popen", popen)
    return started


@posix_only
@pytest.mark.parametrize("attempt", range(5))
def test_signal_right_after_start_cancels_and_leaves_no_orphan(tmp_path, monkeypatch, attempt):
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    started = track_start(monkeypatch, interrupt=True)
    result = NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path, params={"hang": True}))
    assert result.status == "cancelled"
    assert json.loads(result.record_path.read_text())["status"] == "cancelled"
    assert "run cancelled" in result.log_path.read_text()
    assert len(started) == 1 and group_is_gone(started[0])
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


@posix_only
def test_signal_before_start_cancels_without_starting_nextflow(tmp_path, monkeypatch):
    engine = NextflowEngine(fake_nextflow(tmp_path))
    started = track_start(monkeypatch, interrupt=False)

    def version():  # Ctrl+C while the engine version is read (a JVM start-up)
        os.kill(os.getpid(), signal.SIGINT)
        return "version 24.04.0"

    monkeypatch.setattr(engine, "version", version)
    result = engine.run(spec(tmp_path, params={"hang": True}))
    assert result.status == "cancelled" and result.returncode is None
    assert started == []
    assert "args: run" not in result.log_path.read_text()
    assert json.loads(result.record_path.read_text())["status"] == "cancelled"


@posix_only
def test_second_interrupt_does_not_stop_the_cleanup(tmp_path, monkeypatch):
    started = track_start(monkeypatch, interrupt=True)
    real_signal_group = nextflow._signal_group

    def impatient(proc, sig):  # Ctrl+C again while xcalibur stops Nextflow
        os.kill(os.getpid(), signal.SIGINT)
        real_signal_group(proc, sig)

    monkeypatch.setattr(nextflow, "_signal_group", impatient)
    result = NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path, params={"hang": True}))
    assert result.status == "cancelled"
    assert json.loads(result.record_path.read_text())["status"] == "cancelled"
    assert group_is_gone(started[0])


@posix_only
def test_unexpected_error_while_waiting_still_stops_the_group(tmp_path, monkeypatch):
    started = track_start(monkeypatch, interrupt=False)

    def broken_wait(proc, cancel):
        raise RuntimeError("boom")

    monkeypatch.setattr(nextflow, "_wait", broken_wait)
    with pytest.raises(RuntimeError, match="boom"):
        NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path, params={"hang": True}))
    assert group_is_gone(started[0])


@posix_only
def test_processes_left_behind_by_nextflow_are_stopped(tmp_path, monkeypatch):
    """Nextflow can fail and exit while a task it started (a conda build) still runs."""
    result = NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path, params={"leak": True}))
    assert result.status == "failed" and result.returncode == 1
    log = result.log_path.read_text().splitlines()
    left = next(line for line in log if line.startswith("left "))
    # The orphan was stopped; whether something reaped it afterwards is not checked (#56).
    assert process_stopped(int(left.split()[1]), timeout=1.0)


# -- a stop request after Nextflow ended on its own (#55) --------------------------------


def interrupt_during(monkeypatch, target, name: str, sig: int = signal.SIGINT) -> None:
    """Send ``sig`` to ourselves when ``target.name`` is called, then let it run."""
    real = getattr(target, name)

    def late(*args, **kwargs):
        os.kill(os.getpid(), sig)
        return real(*args, **kwargs)

    monkeypatch.setattr(target, name, late)


@posix_only
@pytest.mark.parametrize("params, status", [({}, "succeeded"), ({"fail": True}, "failed")])
def test_signal_during_the_sweep_keeps_the_outcome_and_reaches_the_caller(
    tmp_path, monkeypatch, params, status
):
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    interrupt_during(monkeypatch, nextflow, "_sweep_group")
    s = spec(tmp_path, params=params)
    with pytest.raises(KeyboardInterrupt) as caught:
        NextflowEngine(fake_nextflow(tmp_path)).run(s)
    assert isinstance(caught.value, RunInterrupted)
    result = caught.value.result
    assert result.status == status and caught.value.signal_name == "SIGINT"
    record = json.loads((s.run_dir / f"run-{s.run_id}.json").read_text())
    assert record["status"] == status and record["finished_at"] is not None
    assert result.record_path == s.run_dir / f"run-{s.run_id}.json"
    log = result.log_path.read_text()
    assert f"SIGINT received after Nextflow had ended; the run is kept as {status}" in log
    assert "run cancelled" not in log
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


@posix_only
def test_sigterm_while_the_record_is_written_is_raised_after_the_write(tmp_path, monkeypatch):
    interrupt_during(monkeypatch, RunRecord, "write", signal.SIGTERM)
    s = spec(tmp_path)
    with pytest.raises(RunInterrupted, match="SIGTERM received after run") as caught:
        NextflowEngine(fake_nextflow(tmp_path)).run(s)
    assert caught.value.result.status == "succeeded"
    record = json.loads(caught.value.result.record_path.read_text())
    assert record["status"] == "succeeded" and record["returncode"] == 0


def interrupt_between_restorations(monkeypatch) -> list[int]:
    """Send SIGINT to ourselves right after a handler is restored to the caller's one,
    the window between the two restorations of ``_CancelRequest.__exit__`` (#116)."""
    real = signal.signal
    restored: list[int] = []

    def proxy(sig, handler):
        previous = real(sig, handler)
        if handler is signal.default_int_handler and not restored:
            restored.append(sig)
            os.kill(os.getpid(), signal.SIGINT)
        return previous

    monkeypatch.setattr(nextflow.signal, "signal", proxy)
    return restored


@posix_only
def test_ctrl_c_while_handlers_are_restored_leaves_none_of_the_request(monkeypatch):
    signal.signal(signal.SIGINT, signal.default_int_handler)
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt):
        with nextflow._CancelRequest():
            restored = interrupt_between_restorations(monkeypatch)
    monkeypatch.undo()
    assert restored == [signal.SIGINT]
    # The Ctrl+C reached the caller, but only once both handlers were back.
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) & {signal.SIGINT, signal.SIGTERM} == set()


@posix_only
def test_a_ctrl_c_run_between_restorations_despite_the_mask_restores_both(monkeypatch):
    """The mask is per thread: a SIGINT the kernel gives to another thread (the log
    follower) still runs its handler in this one, between two restorations. That is
    simulated here by raising KeyboardInterrupt right after SIGINT is restored."""
    signal.signal(signal.SIGINT, signal.default_int_handler)
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    real = signal.signal

    def proxy(sig, handler):
        previous = real(sig, handler)
        if handler is signal.default_int_handler:
            raise KeyboardInterrupt
        return previous

    with pytest.raises(KeyboardInterrupt):
        with nextflow._CancelRequest():
            monkeypatch.setattr(nextflow.signal, "signal", proxy)
    monkeypatch.undo()
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) & {signal.SIGINT, signal.SIGTERM} == set()


@posix_only
def test_without_a_signal_mask_each_handler_is_still_restored(monkeypatch):
    signal.signal(signal.SIGINT, signal.default_int_handler)
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt):
        with nextflow._CancelRequest():
            monkeypatch.delattr(nextflow.signal, "pthread_sigmask")
            interrupt_between_restorations(monkeypatch)
    monkeypatch.undo()
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


@posix_only
def test_a_cancelled_run_is_returned_not_raised(tmp_path, monkeypatch):
    """A signal that did cancel the run is reported by the status, as before (#20)."""
    track_start(monkeypatch, interrupt=True)
    result = NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path, params={"hang": True}))
    assert result.status == "cancelled"
    assert "received after Nextflow had ended" not in result.log_path.read_text()


def test_platform_without_process_groups_gets_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delattr(nextflow.os, "killpg", raising=False)
    with pytest.raises(UnsupportedPlatformError, match="Linux and macOS only"):
        NextflowEngine(fake_nextflow(tmp_path)).run(spec(tmp_path))
    assert list((tmp_path / "ws" / "runs").iterdir()) == []
    # Planning does not need process groups.
    planned = RunSpec(plugin=make_plugin(), params={}, workspace=Workspace(tmp_path / "ws"))
    assert NextflowEngine("nextflow").run(planned).status == "planned"


# -- process-group sweep and signal tests (#56) ------------------------------------------

@linux_proc
def test_a_group_left_with_only_zombies_is_not_waited_for():
    """A zombie keeps killpg(pgid, 0) working until it is reaped; the sweep must not wait
    5 s for it (xcalibur as PID 1 in a container without an init never reaps it)."""
    proc = subprocess.Popen(["sh", "-c", "exit 0"], start_new_session=True)
    try:
        assert process_stopped(proc.pid)  # exited, not reaped: a zombie
        os.killpg(proc.pid, 0)  # what the old check saw: the group still "exists"
        assert nextflow._group_alive(proc) is False
        started = time.monotonic()
        nextflow._sweep_group(proc)
        assert time.monotonic() - started < 1
    finally:
        proc.wait()


@linux_proc
def test_a_live_member_keeps_the_group_alive():
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        assert nextflow._group_alive(proc) is True
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def test_a_group_we_may_not_signal_is_not_waited_for(monkeypatch):
    """A PermissionError means the group id now belongs to another user's processes."""

    def killpg(pgid, sig):
        raise PermissionError

    class Proc:
        pid = 12345

    monkeypatch.setattr(nextflow.os, "killpg", killpg, raising=False)
    assert nextflow._group_alive(Proc()) is False
    started = time.monotonic()
    nextflow._sweep_group(Proc())
    assert time.monotonic() - started < 1


def fake_proc(tmp_path: Path, self_pid: int | None = None) -> Path:
    root = tmp_path / "proc"
    root.mkdir()
    (root / "self").symlink_to(str(os.getpid() if self_pid is None else self_pid))
    return root


def fake_member(
    root: Path, pid: int, comm: str | bytes, state: str, pgrp: int, threads: int = 1
) -> None:
    # Fields after "(comm)": state ppid pgrp session tty_nr ... num_threads is the 18th.
    rest = " ".join(["0"] * 13)
    name = comm if isinstance(comm, bytes) else comm.encode()
    (root / str(pid)).mkdir()
    (root / str(pid) / "stat").write_bytes(
        f"{pid} (".encode() + name + f") {state} 1 {pgrp} {pgrp} {rest} {threads} 0 0\n".encode()
    )


def test_group_members_are_read_from_proc(tmp_path):
    root = fake_proc(tmp_path)
    fake_member(root, 10, "nf (b) x", "Z", 77)  # comm with spaces and parentheses
    fake_member(root, 11, "other", "S", 78)
    assert nextflow._group_has_live_member(77, str(root)) is False
    fake_member(root, 12, "sleep", "S", 77)
    assert nextflow._group_has_live_member(77, str(root)) is True
    assert nextflow._group_has_live_member(99, str(root)) is False
    (root / "self").unlink()  # not a procfs
    assert nextflow._group_has_live_member(77, str(root)) is None
    assert nextflow._group_has_live_member(77, str(tmp_path / "missing")) is None


def test_a_zombie_main_thread_with_live_threads_counts_as_live(tmp_path):
    root = fake_proc(tmp_path)
    fake_member(root, 10, "java", "Z", 77, threads=3)
    assert nextflow._group_has_live_member(77, str(root)) is True


def test_a_proc_of_another_pid_namespace_is_not_used(tmp_path):
    """Its group ids would not be ours: fall back to killpg."""
    root = fake_proc(tmp_path, self_pid=os.getpid() + 1)
    fake_member(root, 10, "sleep", "S", 77)
    assert nextflow._group_has_live_member(77, str(root)) is None


def test_comm_that_is_not_utf8_does_not_break_the_helpers(tmp_path):
    root = tmp_path / "1"
    root.mkdir()
    (root / "stat").write_bytes(b"1 (\xff\xfe x) S 0 5 5 " + b"0 " * 13 + b"2 0 0\n")
    assert _stat(root / "stat") == (b"S", 5, 2)


def test_comm_that_is_not_utf8_does_not_break_the_group_check(tmp_path):
    root = fake_proc(tmp_path)
    fake_member(root, 10, b"\xff\xfe x", "Z", 77)
    assert nextflow._group_has_live_member(77, str(root)) is False
    # A ")" inside the comm: the fields are counted after the last one, not the first.
    fake_member(root, 11, b"\xff\xfe) S 1 99 (x", "S", 77)
    assert nextflow._group_has_live_member(77, str(root)) is True


@linux_proc
def test_a_process_whose_main_thread_exited_is_still_stopped():
    """Linux shows such a process as a zombie while its other threads run (audit of
    #113): the sweep must still stop it, as the killpg check did."""
    code = (
        "import ctypes, threading, time\n"
        "threading.Thread(target=time.sleep, args=(30,)).start()\n"
        "ctypes.CDLL(None).pthread_exit(None)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            info = _stat(Path(f"/proc/{proc.pid}/stat"))
            if info and info[0] == b"Z" and info[2] > 1:
                break
            time.sleep(0.05)
        else:
            pytest.fail("the main thread did not exit while another thread ran")
        assert nextflow._group_alive(proc) is True
        nextflow._sweep_group(proc)
        assert proc.wait(timeout=5) == -signal.SIGTERM
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


@linux_proc
def test_the_sweep_signals_the_group_even_when_proc_sees_no_live_member(monkeypatch):
    """A member forked after the /proc listing is not seen: it still gets SIGTERM."""
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        monkeypatch.setattr(nextflow, "_group_has_live_member", lambda pgid: False)
        nextflow._sweep_group(proc)
        assert proc.wait(timeout=5) == -signal.SIGTERM
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


@posix_only
def test_a_stray_signal_fails_only_the_test(tmp_path, monkeypatch):
    """Simulated regression: the run installs no handlers. The guard turns the Ctrl+C
    into a failure of this test instead of a KeyboardInterrupt that stops the session."""
    monkeypatch.setattr(nextflow._CancelRequest, "__enter__", lambda self: self)
    engine = NextflowEngine(fake_nextflow(tmp_path))

    def version():
        os.kill(os.getpid(), signal.SIGINT)
        return "version 24.04.0"

    monkeypatch.setattr(engine, "version", version)
    with pytest.raises(StraySignal, match="SIGINT"):
        engine.run(spec(tmp_path))


# -- #59: atomic record writes, one owner per new run_id, no stale report backup ----------


def _record(run_id="r1", size=0):
    return RunRecord(run_id=run_id, domain="d", domain_version="1", engine="e", command=[],
                     params={"pad": "x" * size})


def _read_until(stop: threading.Event, read) -> tuple[int, list[Exception]]:
    reads, bad = 0, []
    while not stop.is_set():
        try:
            read()
        except ValueError as exc:  # pydantic's ValidationError, or JSON cut short
            bad.append(exc)
        reads += 1
    return reads, bad


def test_a_reader_never_sees_the_record_half_rewritten(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    record = _record(size=200_000)
    path = record.reserve(run_dir)
    stop = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        reader = pool.submit(
            _read_until, stop, lambda: RunRecord.model_validate_json(path.read_text("utf-8"))
        )
        try:
            for i in range(200):
                record.status = "succeeded" if i % 2 else "failed"
                record.params = {"pad": "x" * (200_000 + 7 * i)}
                record.write(run_dir)
        finally:
            stop.set()
        reads, bad = reader.result()
    assert bad == [] and reads > 0
    assert sorted(p.name for p in run_dir.iterdir()) == ["run-r1.json"]  # no temporary left


def test_a_reader_never_sees_a_claimed_attempt_half_written(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)

    def read_latest():
        attempts = RunRecord.next_attempt(run_dir, "r1") - 1
        if attempts:
            text = (run_dir / RunRecord.filename_for("r1", attempts)).read_text("utf-8")
            RunRecord.model_validate_json(text)

    stop = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        reader = pool.submit(_read_until, stop, read_latest)
        try:
            for _ in range(60):
                _record(size=200_000).reserve(run_dir)
        finally:
            stop.set()
        reads, bad = reader.result()
    assert bad == [] and reads > 0
    assert len(list(run_dir.glob("run-r1*.json"))) == 60
    assert not list(run_dir.glob(".*"))


def test_new_runs_of_one_run_id_started_together_claim_it_once(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    records = [_record() for _ in range(16)]
    barrier = threading.Barrier(len(records))

    def claim(record):
        barrier.wait()
        try:
            return record.reserve(run_dir, new=True)
        except RunExistsError:
            return None

    with ThreadPoolExecutor(len(records)) as pool:
        paths = list(pool.map(claim, records))
    assert sum(path is not None for path in paths) == 1
    assert sorted(p.name for p in run_dir.iterdir()) == ["run-r1.json"]
    assert json.loads((run_dir / "run-r1.json").read_text())["attempt"] == 1


def test_a_record_is_still_claimed_once_without_hard_links(tmp_path, monkeypatch):
    # FAT/exFAT and some network shares refuse os.link: exclusive create instead.
    def no_links(src, dst):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)
    run_dir = tmp_path / "runs" / "r1"
    first = _record()
    path = first.reserve(run_dir, new=True)
    with pytest.raises(RunExistsError):
        _record().reserve(run_dir, new=True)
    second = _record()
    second.reserve(run_dir)  # a resume takes the next attempt
    assert json.loads(path.read_text())["status"] == "running"
    assert (first.attempt, second.attempt) == (1, 2)
    assert sorted(p.name for p in run_dir.iterdir()) == ["run-r1.attempt-2.json", "run-r1.json"]


def test_a_new_run_whose_id_was_taken_meanwhile_never_starts(tmp_path):
    # Both passed the plan's run_exists check; the engine refuses the second one.
    engine = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    engine.run(first)
    log = first.run_dir / "nextflow.log"
    before = log.read_text()
    with pytest.raises(RunExistsError):
        engine.run(spec(tmp_path, run_id=first.run_id))
    assert log.read_text() == before  # not reopened, nothing started
    assert [p.name for p in first.run_dir.glob("run-*.json")] == [f"run-{first.run_id}.json"]


def test_two_new_runs_of_one_run_id_at_once_one_runs_the_other_gets_run_exists(
    tmp_path, monkeypatch
):
    import xcalibur.agents.core_tools as core_tools

    domains = DomainRegistry()
    domains.register(make_plugin())
    ctx = ToolContext(domains=domains, workspace=Workspace(tmp_path / "ws").ensure(),
                      engine=NextflowEngine(fake_nextflow(tmp_path)))
    args = RunArgs(domain="demo", run_id="same")
    plan = preview_run(args, ctx)
    # Hold both runs right after their run_exists check, so both pass it.
    barrier = threading.Barrier(2, timeout=30)
    real_spec = core_tools._spec

    def spec_then_wait(*a, **kw):
        result = real_spec(*a, **kw)
        barrier.wait()
        return result

    monkeypatch.setattr(core_tools, "_spec", spec_then_wait)

    def start(_):
        try:
            return run_pipeline(args, replace(ctx, approved_plan=plan))["status"]
        except ToolError as exc:
            return exc.kind

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(start, range(2)))
    assert outcomes == ["run_exists", "succeeded"]
    run_dir = ctx.workspace.run_dir("same")
    assert [p.name for p in run_dir.glob("run-*.json")] == ["run-same.json"]
    assert (run_dir / "nextflow.log").read_text().count("args: ") == 1  # one Nextflow


@pytest.mark.parametrize("with_report", [False, True])
def test_a_stale_report_backup_never_blocks_or_outlives_an_attempt(tmp_path, with_report):
    # An attempt that died between setting the report aside and starting Nextflow.
    engine = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    run_dir = engine.run(first).run_dir
    backup = run_dir / "nextflow_report.html.previous"
    backup.write_text("report of the interrupted attempt")
    if with_report:
        (run_dir / "nextflow_report.html").write_text("newer report")
    result = engine.run(spec(tmp_path, run_id=first.run_id, resume=True))
    assert result.status == "succeeded"
    assert not backup.exists()
    assert not (run_dir / "nextflow_report.html").exists()  # the fake writes none


def test_a_stale_backup_is_the_report_kept_when_the_attempt_cannot_start(tmp_path):
    good = NextflowEngine(fake_nextflow(tmp_path))
    first = spec(tmp_path)
    run_dir = good.run(first).run_dir
    (run_dir / "nextflow_report.html.previous").write_text("old")
    broken = tmp_path / "broken" / "nextflow"
    broken.parent.mkdir()
    broken.write_text("#!/definitely/not/an/interpreter\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    result = NextflowEngine(str(broken)).run(spec(tmp_path, run_id=first.run_id, resume=True))
    assert result.status == "failed" and result.returncode is None
    assert (run_dir / "nextflow_report.html").read_text() == "old"
    assert not (run_dir / "nextflow_report.html.previous").exists()
