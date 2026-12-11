"""
/api/status settles the run's state from its terminal event, whether its
process is alive, and whether a Stop is in progress -- review 2026-12-08:

- P1: after run_complete, while the process is still tearing down, the
  API said running=false, exit_code=null; the page turned null into -1,
  showed Failed and stopped polling.
- P2: a re-attached run whose pid died with no terminal event came back
  as running=true from its old run_start and start_ts.
- P2: during a Stop (stopping=True) with no terminal event yet, the old
  events turned running back to true, and the response had no stopping.

Run: .venv/bin/pytest tests/test_status_single_verdict.py -v
"""
import json
import time

import web.app as app_mod


class _Proc:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


def _state(monkeypatch, tmp_path, events, proc=None, pid=None, stopping=False):
    (tmp_path / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    monkeypatch.setitem(app_mod._state, "proc", proc)
    monkeypatch.setitem(app_mod._state, "pid", pid)
    monkeypatch.setitem(app_mod._state, "start_ts", time.time() - 60)
    monkeypatch.setitem(app_mod._state, "out_dir", str(tmp_path))
    monkeypatch.setitem(app_mod._state, "stopping", stopping)
    monkeypatch.setattr(app_mod, "_clear_run_state", lambda *a: None)
    monkeypatch.setattr(app_mod, "_persist_run_state", lambda *a: None)
    monkeypatch.setattr(app_mod, "appium_ok", lambda force=False: True)
    return app_mod.app.test_client()


START = {"ts": "2026-12-08T10:00:00", "event": "run_start", "data": {}}
INJECT = {"ts": "2026-12-08T10:05:00", "event": "inject_done", "data": {}}
COMPLETE = {"ts": "2026-12-08T11:00:00", "event": "run_complete", "data": {"status": "ok"}}


def test_completed_run_still_tearing_down_is_complete_not_failed(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT, COMPLETE], proc=_Proc(None))
    s = c.get("/api/status").get_json()
    assert s["running"] is False
    assert s["exit_code"] is None
    assert s["outcome"] == "complete"
    assert s["finishing"] is True


def test_completed_run_that_exited_is_complete(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, COMPLETE], proc=_Proc(0))
    s = c.get("/api/status").get_json()
    assert (s["running"], s["outcome"], s["finishing"], s["exit_code"]) == (False, "complete", False, 0)


def test_reattached_run_whose_pid_died_is_not_running(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT], pid=424242)
    monkeypatch.setattr(app_mod, "_pid_is_our_run", lambda pid: False)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: False)
    s = c.get("/api/status").get_json()
    assert s["running"] is False
    assert s["outcome"] == "failed"
    assert s["events"][-1]["event"] == "run_failed"
    assert "code unknown" in s["events"][-1]["data"]["error"]
    # and it stays that way on the next poll
    s = c.get("/api/status").get_json()
    assert s["running"] is False


def test_reattached_run_still_alive_is_running(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT], pid=424242)
    monkeypatch.setattr(app_mod, "_pid_is_our_run", lambda pid: True)
    s = c.get("/api/status").get_json()
    assert (s["running"], s["outcome"]) == (True, None)


def test_stop_in_progress_is_stopping_not_running(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT], proc=_Proc(None), stopping=True)
    s = c.get("/api/status").get_json()
    assert s["running"] is False
    assert s["stopping"] is True
    assert s["outcome"] is None


def test_stop_in_progress_on_a_reattached_run_is_stopping(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT], pid=424242, stopping=True)
    monkeypatch.setattr(app_mod, "_pid_is_our_run", lambda pid: True)
    s = c.get("/api/status").get_json()
    assert (s["running"], s["stopping"], s["outcome"]) == (False, True, None)


def test_stopped_process_without_terminal_event_is_not_logged_as_a_crash(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT], proc=_Proc(-15), stopping=True)
    s = c.get("/api/status").get_json()
    assert all(e["event"] != "run_failed" for e in s["events"])
    assert (s["running"], s["stopping"]) == (False, True)


def test_running_run_is_running(monkeypatch, tmp_path):
    c = _state(monkeypatch, tmp_path, [START, INJECT], proc=_Proc(None))
    s = c.get("/api/status").get_json()
    assert (s["running"], s["stopping"], s["outcome"], s["finishing"]) == (True, False, None, False)
