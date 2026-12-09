"""Test-wide guards and shared fixtures."""

import os
import shutil
import socket

import pytest


@pytest.fixture(autouse=True)
def _no_network(request, monkeypatch):
    """No test may reach the network (LLM tests use a simulated HTTP transport), except the
    opt-in check against a real model (marker ``llm``, issue #67)."""
    if request.node.get_closest_marker("llm") is not None:
        return

    def blocked(*args, **kwargs):
        raise RuntimeError("network access is blocked in tests")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture(scope="session")
def bcftools() -> str:
    """Path of the real bcftools for the tests marked ``bcftools`` (#152).

    ``XCALIBUR_TEST_BCFTOOLS`` names it (the CI points it at the version the pipeline
    pins); otherwise the one on PATH. Missing, the test is skipped, or fails when
    ``XCALIBUR_TEST_BCFTOOLS_REQUIRED=1``, so a job meant to run them cannot pass by
    skipping them.
    """
    named = os.environ.get("XCALIBUR_TEST_BCFTOOLS")
    if named:
        if not (os.path.isfile(named) and os.access(named, os.X_OK)):
            pytest.fail(f"XCALIBUR_TEST_BCFTOOLS={named} is not an executable file")
        return named
    path = shutil.which("bcftools")
    if path:
        return path
    reason = "needs bcftools (set XCALIBUR_TEST_BCFTOOLS)"
    if os.environ.get("XCALIBUR_TEST_BCFTOOLS_REQUIRED") == "1":
        pytest.fail(f"{reason}: XCALIBUR_TEST_BCFTOOLS_REQUIRED=1")
    pytest.skip(reason)
