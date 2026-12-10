import sys

import pytest


@pytest.fixture(autouse=True)
def _no_real_process_start_time(monkeypatch):
    """Tests use made-up pids (4242, ...) that may be real processes on the
    machine running them; reading their real start time would make the
    start-time check in web.app depend on that machine. Tests that cover
    the check patch _pid_start_time themselves."""
    mod = sys.modules.get("web.app")
    if mod is not None:
        monkeypatch.setattr(mod, "_pid_start_time", lambda pid: None)
