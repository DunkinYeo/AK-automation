"""
Review 2026-12-10 on 52b617e:

- P1: Stop on a re-attached run checked identity only before SIGTERM, then
  watched "alive" for up to 150 s and sent SIGKILL without checking again.
  If the run exited and its pid was reused meanwhile, the new process was
  force-killed. Stop now re-checks identity while waiting and before
  SIGKILL.
- P2: the regression recovery file write swallowed errors and the start
  answered ok; after a web restart the running regression's phone looked
  free. The write is atomic and checked: refused before spawning if the
  file can't be written, and the spawned run is stopped if the real write
  fails.

Run: .venv/bin/pytest tests/test_stop_recheck_and_reg_persist.py -v
"""
import json
import signal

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
    monkeypatch.setattr(app_mod, "_RUN_STATE_FILE", tmp_path / "web_run_state.json")
    monkeypatch.setattr(app_mod, "_screen_timeout_backstop", lambda: None)
    monkeypatch.setattr(app_mod, "_clear_interval_override", lambda: None)
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)
    return tmp_path


# ── Stop ───────────────────────────────────────────────────────────────────

def _reattached(monkeypatch, identities):
    """identities: what successive identity checks answer."""
    monkeypatch.setitem(app_mod._state, "pid", 4242)
    monkeypatch.setitem(app_mod._state, "start_ts", 1000.0)
    seq = iter(identities)
    last = {"v": identities[-1]}

    def ident(pid, modes=None):
        last["v"] = next(seq, last["v"])
        return last["v"]
    monkeypatch.setattr(app_mod, "_pid_identity", ident)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)     # the number stays in use
    kills = []
    monkeypatch.setattr(app_mod.os, "kill", lambda pid, sig: kills.append(sig))
    return kills


def test_pid_reused_during_the_wait_is_not_force_killed(monkeypatch, st):
    # ours at the start, then the run exits and the number is reused
    kills = _reattached(monkeypatch, [True, True, False])
    r = app_mod.app.test_client().post("/api/stop")
    assert kills == [signal.SIGTERM]
    assert r.status_code == 200 and app_mod._state["pid"] is None


def test_still_our_run_after_the_wait_is_force_killed(monkeypatch, st):
    kills = _reattached(monkeypatch, [True])
    t = {"now": 0.0}
    monkeypatch.setattr(app_mod.time, "time", lambda: t.__setitem__("now", t["now"] + 20) or t["now"])
    r = app_mod.app.test_client().post("/api/stop")
    assert kills == [signal.SIGTERM, signal.SIGKILL]
    assert r.status_code == 500                       # it survived even SIGKILL in this fake


def test_unconfirmable_before_sigkill_sends_no_sigkill(monkeypatch, st):
    kills = _reattached(monkeypatch, [True, None])
    t = {"now": 0.0}
    monkeypatch.setattr(app_mod.time, "time", lambda: t.__setitem__("now", t["now"] + 20) or t["now"])
    r = app_mod.app.test_client().post("/api/stop")
    assert kills == [signal.SIGTERM]
    assert r.status_code == 500 and app_mod._state["pid"] == 4242
    assert "confirm" in r.get_json()["error"]


# ── Regression recovery file ───────────────────────────────────────────────

class _Proc:
    pid = 777

    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_persist_is_atomic_and_reports_success(st):
    with app_mod._reg_lock:
        assert app_mod._persist_reg_state(1, "R58", "r1", st / "d", 5.0) is True
    saved = json.loads(app_mod._REG_STATE_FILE.read_text())
    assert saved["pid"] == 1 and not list(app_mod._REG_STATE_FILE.parent.glob("*.tmp"))


def test_persist_reports_failure(monkeypatch, st):
    def boom(*a, **k):
        raise OSError("No space left on device")
    monkeypatch.setattr(app_mod.os, "replace", boom)
    with app_mod._reg_lock:
        assert app_mod._persist_reg_state(1, "R58", "r1", st / "d", 5.0) is False
    assert not list(app_mod._REG_STATE_FILE.parent.glob("*.tmp"))


def test_unwritable_recovery_file_refuses_before_spawning(monkeypatch, st):
    monkeypatch.setattr(app_mod, "_persist_reg_state", lambda *a: False)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 500 and spawned == []
    assert app_mod._reg_state["starting"] is False


def test_failed_write_after_spawn_stops_the_run(monkeypatch, st):
    answers = iter([True, False])                     # probe ok, real write fails
    monkeypatch.setattr(app_mod, "_persist_reg_state", lambda *a: next(answers))
    proc = _Proc()
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: proc)
    streams = []
    monkeypatch.setattr(app_mod, "_stream_reg_output", lambda *a: streams.append(a))
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 500 and proc.terminated and streams == []
    assert app_mod._reg_state["proc"] is None and app_mod._reg_state["pid"] is None
    # and the slot is free again
    with app_mod._reg_lock:
        assert app_mod._reg_activity() is None


def test_probe_file_without_pid_is_dropped_at_boot(monkeypatch, st):
    run_dir = st / "regression_runs" / "r1"
    run_dir.mkdir(parents=True)
    with app_mod._reg_lock:
        app_mod._persist_reg_state(None, "R58", "r1", run_dir, 5.0)
    app_mod._load_persisted_reg()
    assert app_mod._reg_state["pid"] is None and not app_mod._REG_STATE_FILE.exists()
