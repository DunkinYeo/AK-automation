"""
Review 2026-12-10 on 0c6210c:

- P1: Start didn't look at "stopping". The previous run's process can exit
  before Stop finishes its cleanup; a Start from another tab in that gap
  was then wiped by the cleanup (state + recovery file) and ran untracked.
  Start is refused while stopping, and Stop clears only the run it stopped.
- P2: the long run's recovery file write ignored errors and Start said ok.
- P2: when the regression's recovery file couldn't be saved and the run
  couldn't be stopped either, tracking was dropped and "stopped" reported.

Run: .venv/bin/pytest tests/test_stop_start_race.py -v
"""
import json
import threading

import pytest

import web.app as app_mod


@pytest.fixture
def st(monkeypatch, tmp_path):
    for k, v in {"proc": None, "pid": None, "starting": False, "device": "", "run_id": None,
                 "start_ts": None, "log": [], "results": None, "done": False,
                 "exit_code": None}.items():
        monkeypatch.setitem(app_mod._reg_state, k, v)
    for k, v in {"proc": None, "pid": None, "start_ts": None, "out_dir": None,
                 "stopping": False}.items():
        monkeypatch.setitem(app_mod._state, k, v)
    monkeypatch.setattr(app_mod, "ROOT", tmp_path)
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(app_mod, "REG_RUNS_DIR", tmp_path / "regression_runs")
    monkeypatch.setattr(app_mod, "_REG_STATE_FILE", tmp_path / "runtime" / "web_reg_state.json")
    monkeypatch.setattr(app_mod, "_RUN_STATE_FILE", tmp_path / "runtime" / "web_run_state.json")
    monkeypatch.setattr(app_mod, "_screen_timeout_backstop", lambda: None)
    monkeypatch.setattr(app_mod, "_clear_interval_override", lambda: None)
    return tmp_path


class _Proc:
    _next = 100

    def __init__(self, dies=True):
        _Proc._next += 1
        self.pid = _Proc._next
        self.dies = dies
        self.exited = False

    def poll(self):
        return 0 if self.exited else None

    def terminate(self):
        if self.dies:
            self.exited = True

    kill = terminate

    def wait(self, timeout=None):
        return 0 if self.exited else None


# ── P1 ─────────────────────────────────────────────────────────────────────

def test_start_is_refused_while_stopping(monkeypatch, st):
    monkeypatch.setitem(app_mod._state, "stopping", True)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58", "platform": "ios"})
    assert r.status_code == 409 and spawned == []


def test_start_between_exit_and_stop_cleanup_keeps_the_new_run(monkeypatch, st):
    """Two tabs: the old run exits, Stop is still cleaning up, a second
    Start comes in. The second run's pid and recovery file must survive."""
    old = _Proc()
    monkeypatch.setitem(app_mod._state, "proc", old)
    monkeypatch.setitem(app_mod._state, "pid", old.pid)
    monkeypatch.setitem(app_mod._state, "start_ts", 1.0)
    new = _Proc()
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: new)

    exited, release = threading.Event(), threading.Event()
    starts = []
    real_wait = old.wait

    def wait(timeout=None):
        exited.set()
        release.wait(5)            # Stop still in its teardown
        return real_wait(timeout)
    old.wait = wait

    t = threading.Thread(target=lambda: starts.append(
        app_mod.app.test_client().post("/api/stop").status_code))
    t.start()
    assert exited.wait(5)
    second = app_mod.app.test_client().post("/api/start", json={"device": "R58", "platform": "ios"})
    release.set()
    t.join(5)
    assert second.status_code == 409                       # refused: still stopping
    assert starts == [200] and app_mod._state["proc"] is None


def test_stop_does_not_clear_a_run_that_replaced_it(monkeypatch, st):
    old, new = _Proc(), _Proc(dies=False)
    monkeypatch.setitem(app_mod._state, "proc", old)
    monkeypatch.setitem(app_mod._state, "pid", old.pid)
    app_mod._persist_run_state(new.pid, 2.0)

    def terminate():
        old.exited = True
        # something replaced the run while Stop was waiting
        app_mod._state["proc"], app_mod._state["pid"] = new, new.pid
    old.terminate = terminate
    r = app_mod.app.test_client().post("/api/stop")
    assert r.status_code == 200
    assert app_mod._state["proc"] is new and app_mod._state["pid"] == new.pid
    assert json.loads(app_mod._RUN_STATE_FILE.read_text())["pid"] == new.pid


# ── P2: long run recovery file ─────────────────────────────────────────────

def test_long_run_unwritable_file_refuses_before_spawning(monkeypatch, st):
    monkeypatch.setattr(app_mod, "_write_json_atomic", lambda path, data: False)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58", "platform": "ios"})
    assert r.status_code == 500 and spawned == []


def test_long_run_failed_write_after_spawn_stops_it(monkeypatch, st):
    answers = iter([True, False])
    monkeypatch.setattr(app_mod, "_persist_run_state", lambda *a: next(answers))
    proc = _Proc()
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: proc)
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58", "platform": "ios"})
    assert r.status_code == 500 and proc.exited
    assert app_mod._state["proc"] is None and app_mod._state["pid"] is None


def test_long_run_that_wont_stop_stays_tracked(monkeypatch, st):
    answers = iter([True, False])
    monkeypatch.setattr(app_mod, "_persist_run_state", lambda *a: next(answers))
    proc = _Proc(dies=False)
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: proc)
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58", "platform": "ios"})
    assert r.status_code == 500 and "still running" in r.get_json()["error"]
    assert app_mod._state["proc"] is proc
    with app_mod._lock:
        assert app_mod._run_activity() == "active"


def test_run_state_write_is_atomic(st):
    assert app_mod._persist_run_state(7, 1.0) is True
    assert json.loads(app_mod._RUN_STATE_FILE.read_text())["pid"] == 7
    assert not list(app_mod._RUN_STATE_FILE.parent.glob("*.tmp"))


# ── P2: regression that won't stop ─────────────────────────────────────────

def test_regression_that_wont_stop_keeps_its_phone(monkeypatch, st):
    answers = iter([True, False])
    monkeypatch.setattr(app_mod, "_persist_reg_state", lambda *a: next(answers))
    proc = _Proc(dies=False)
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: proc)
    streams = []
    monkeypatch.setattr(app_mod, "_stream_reg_output", lambda *a: streams.append(a))
    c = app_mod.app.test_client()
    r = c.post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 500 and "still running" in r.get_json()["error"]
    assert app_mod._reg_state["proc"] is proc and app_mod._reg_state["device"] == "R58"
    assert len(streams) == 1                                     # its end is still recorded
    assert c.post("/api/start", json={"device": "R58"}).status_code == 409


# ── review 2026-12-11: the gap was in the file/device cleanup ──────────────

def test_start_during_stops_file_cleanup_is_refused_and_later_start_keeps_its_file(monkeypatch, st):
    """Stop used to drop "stopping" before deleting the recovery file and
    restoring the device; a Start in that gap got 200, then lost its file."""
    old = _Proc()
    monkeypatch.setitem(app_mod._state, "proc", old)
    monkeypatch.setitem(app_mod._state, "pid", old.pid)
    monkeypatch.setitem(app_mod._state, "start_ts", 1.0)
    app_mod._persist_run_state(old.pid, 1.0)

    in_cleanup, release = threading.Event(), threading.Event()

    def slow_backstop():                     # device restore, the last cleanup step
        in_cleanup.set()
        release.wait(5)
    monkeypatch.setattr(app_mod, "_screen_timeout_backstop", slow_backstop)
    new = _Proc(dies=False)
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: new)

    stops = []
    t = threading.Thread(target=lambda: stops.append(
        app_mod.app.test_client().post("/api/stop").status_code))
    t.start()
    assert in_cleanup.wait(5)
    c = app_mod.app.test_client()
    during = c.post("/api/start", json={"device": "R58", "platform": "ios"})
    release.set()
    t.join(5)
    assert during.status_code == 409 and stops == [200]
    assert app_mod._state["stopping"] is False

    after = c.post("/api/start", json={"device": "R58", "platform": "ios"})
    assert after.status_code == 200
    assert json.loads(app_mod._RUN_STATE_FILE.read_text())["pid"] == new.pid


def test_stop_cleanup_keeps_a_file_naming_another_run(monkeypatch, st):
    old = _Proc()
    monkeypatch.setitem(app_mod._state, "proc", old)
    monkeypatch.setitem(app_mod._state, "pid", old.pid)
    app_mod._persist_run_state(999, 2.0)          # a newer run's file
    assert app_mod.app.test_client().post("/api/stop").status_code == 200
    assert json.loads(app_mod._RUN_STATE_FILE.read_text())["pid"] == 999


def test_stopping_is_released_even_if_cleanup_raises(monkeypatch, st):
    old = _Proc()
    monkeypatch.setitem(app_mod._state, "proc", old)
    monkeypatch.setitem(app_mod._state, "pid", old.pid)

    def boom():
        raise RuntimeError("adb gone")
    monkeypatch.setattr(app_mod, "_screen_timeout_backstop", boom)
    app_mod.app.testing = False
    try:
        app_mod.app.test_client().post("/api/stop")
    finally:
        app_mod.app.testing = True
    assert app_mod._state["stopping"] is False
