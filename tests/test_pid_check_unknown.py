"""
A failed process check is "unknown", not "some other process" -- review
2026-12-08 on 918c81c:

- P1: ps / PowerShell exiting non-zero with empty output doesn't raise in
  communicate(); the empty command line was read as "not our run", so
  Stop sent no signal, cleared the run and said ok.
- P1: Start's duplicate guard (_run_already_active) took an unverifiable
  pid as "nothing running", so after a server restart a second run could
  start on the same phone. Start now waits (503) until the check works.

Run: .venv/bin/pytest tests/test_pid_check_unknown.py -v
"""
from unittest import mock

import web.app as app_mod


def _ps(returncode, out):
    class _P:
        def __init__(self, *a, **kw):
            self.returncode = None

        def communicate(self, timeout=None):
            self.returncode = returncode
            return out, ""

        def kill(self):
            pass

        def wait(self, timeout=None):
            pass
    return _P


def test_failed_ps_with_empty_output_on_a_live_pid_is_unknown():
    with mock.patch.object(app_mod, "_pid_alive", return_value=True), \
         mock.patch.object(app_mod.subprocess, "Popen", _ps(1, "")):
        assert app_mod._pid_identity(4242) is None
        assert app_mod._pid_is_our_run(4242) is False          # unchanged for its callers


def test_empty_command_line_with_exit_0_on_a_live_pid_is_unknown():
    with mock.patch.object(app_mod, "_pid_alive", return_value=True), \
         mock.patch.object(app_mod.subprocess, "Popen", _ps(0, "\n")):
        assert app_mod._pid_identity(4242) is None


def test_failed_ps_on_a_pid_that_died_meanwhile_is_gone():
    alive = iter([True, False])                                 # alive at first, gone at recheck
    with mock.patch.object(app_mod, "_pid_alive", side_effect=lambda pid: next(alive)), \
         mock.patch.object(app_mod.subprocess, "Popen", _ps(1, "")):
        assert app_mod._pid_identity(4242) is False


def test_a_real_other_command_line_is_still_not_ours():
    with mock.patch.object(app_mod, "_pid_alive", return_value=True), \
         mock.patch.object(app_mod.subprocess, "Popen", _ps(0, "/usr/bin/vim notes.txt\n")):
        assert app_mod._pid_identity(4242) is False


def _reattached(monkeypatch, ident):
    monkeypatch.setitem(app_mod._state, "proc", None)
    monkeypatch.setitem(app_mod._state, "pid", 4242)
    monkeypatch.setitem(app_mod._state, "stopping", False)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: ident)
    return app_mod.app.test_client()


def test_stop_with_a_failed_ps_keeps_the_run(monkeypatch):
    c = _reattached(monkeypatch, None)
    kills = []
    monkeypatch.setattr(app_mod.os, "kill", lambda *a: kills.append(a))
    r = c.post("/api/stop")
    assert r.status_code == 503 and kills == [] and app_mod._state["pid"] == 4242


def test_start_waits_while_the_previous_run_cant_be_checked(monkeypatch):
    c = _reattached(monkeypatch, None)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    r = c.post("/api/start", json={"device": "SERIAL1"})
    assert r.status_code == 503 and "confirm" in r.get_json()["error"]
    assert spawned == []
    assert app_mod._run_already_active() is True


def test_start_is_refused_while_a_confirmed_run_is_going(monkeypatch):
    c = _reattached(monkeypatch, True)
    r = c.post("/api/start", json={"device": "SERIAL1"})
    assert r.status_code == 400 and r.get_json()["error"] == "Already running."


def test_a_pid_that_is_someone_elses_does_not_block_start():
    with mock.patch.dict(app_mod._state, {"proc": None, "pid": 4242}), \
         mock.patch.object(app_mod, "_pid_identity", return_value=False):
        assert app_mod._run_activity() is None and app_mod._run_already_active() is False
