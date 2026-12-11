"""
/api/stop says ok only when the run's process is gone -- review 2026-12-08:

- P1: re-attached run (pid only) whose `ps` check failed: no signal was
  sent, yet the run was cleared and ok:true returned -- the page showed
  Stopped while the test went on. Same when the signal itself raised.
- P2: tracked run (Popen) whose terminate()/kill() raised: "stopping" was
  never cleared, so every later Stop answered already_stopping and Stop
  could not be retried.

Run: .venv/bin/pytest tests/test_stop_failure_paths.py -v
"""
import subprocess

import web.app as app_mod


def _state(monkeypatch, proc=None, pid=None):
    monkeypatch.setitem(app_mod._state, "proc", proc)
    monkeypatch.setitem(app_mod._state, "pid", pid)
    monkeypatch.setitem(app_mod._state, "start_ts", 1.0)
    monkeypatch.setitem(app_mod._state, "out_dir", "/tmp/x")
    monkeypatch.setitem(app_mod._state, "stopping", False)
    cleared = []
    monkeypatch.setattr(app_mod, "_clear_run_state", lambda *a: cleared.append(1))
    monkeypatch.setattr(app_mod, "_clear_interval_override", lambda: None)
    monkeypatch.setattr(app_mod, "_screen_timeout_backstop", lambda: None)
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)
    return app_mod.app.test_client(), cleared


def test_unverifiable_reattached_pid_is_not_reported_stopped(monkeypatch):
    c, cleared = _state(monkeypatch, pid=4242)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: None)      # ps failed
    kills = []
    monkeypatch.setattr(app_mod.os, "kill", lambda *a: kills.append(a))
    r = c.post("/api/stop")
    assert r.status_code == 503 and r.get_json()["ok"] is False
    assert kills == []
    assert app_mod._state["pid"] == 4242 and app_mod._state["stopping"] is False
    assert cleared == []


def test_signal_that_raises_keeps_the_run_and_allows_a_retry(monkeypatch):
    c, cleared = _state(monkeypatch, pid=4242)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: True)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)

    def _kill(pid, sig):
        raise PermissionError("Operation not permitted")
    monkeypatch.setattr(app_mod.os, "kill", _kill)
    r = c.post("/api/stop")
    body = r.get_json()
    assert r.status_code == 500 and body["ok"] is False and "still running" in body["error"]
    assert app_mod._state["pid"] == 4242 and app_mod._state["stopping"] is False
    assert cleared == []
    # Retry is possible (not "already_stopping").
    assert "already_stopping" not in c.post("/api/stop").get_json()


def test_reattached_pid_that_is_someone_elses_is_cleared(monkeypatch):
    # Alive but not ours (pid reused): nothing of ours to stop -- clear it.
    c, cleared = _state(monkeypatch, pid=4242)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: False)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    r = c.post("/api/stop")
    assert r.get_json()["ok"] is True and app_mod._state["pid"] is None and cleared


class _Proc:
    def __init__(self, terminate_raises=False, kill_raises=False, exits=True):
        self.alive = True
        self.terminate_raises, self.kill_raises, self.exits = terminate_raises, kill_raises, exits

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        if self.terminate_raises:
            raise OSError("terminate failed")
        if self.exits:
            self.alive = False

    def wait(self, timeout=None):
        if self.alive:
            raise subprocess.TimeoutExpired("x", timeout)
        return 0

    def kill(self):
        if self.kill_raises:
            raise OSError("kill failed")
        self.alive = False


def test_terminate_that_raises_does_not_stick_in_stopping(monkeypatch):
    p = _Proc(terminate_raises=True)
    c, cleared = _state(monkeypatch, proc=p)
    r = c.post("/api/stop")
    assert r.status_code == 500 and "terminate failed" in r.get_json()["error"]
    assert app_mod._state["stopping"] is False and app_mod._state["proc"] is p
    assert cleared == []


def test_kill_that_raises_after_the_wait_does_not_stick(monkeypatch):
    p = _Proc(exits=False, kill_raises=True)
    c, _ = _state(monkeypatch, proc=p)
    r = c.post("/api/stop")
    assert r.status_code == 500 and app_mod._state["stopping"] is False


def test_a_normal_stop_still_clears_and_says_ok(monkeypatch):
    p = _Proc()
    c, cleared = _state(monkeypatch, proc=p)
    r = c.post("/api/stop")
    assert r.get_json() == {"ok": True}
    assert app_mod._state["proc"] is None and app_mod._state["stopping"] is False and cleared


def test_a_hung_process_killed_after_the_wait_is_stopped(monkeypatch):
    p = _Proc(exits=False)
    c, _ = _state(monkeypatch, proc=p)
    assert c.post("/api/stop").get_json() == {"ok": True}
