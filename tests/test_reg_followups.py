"""
Review 2026-12-10 on 641f560 (dashboard, identity / regression follow-ups):

1. P1: an unverifiable pid was held forever -- on Windows a process the
   dashboard can't read (elevated, service) gives an empty command line
   every time, so a pid reused after a reboot blocked Start/Stop/Regression
   for good. A process that started after the run was launched is not it.
2. P2: api_start ran adb and ps calls with _lock held, freezing status,
   Stop and the watchdog for tens of seconds.
3. P2: a Wi-Fi address typed without a port became the udid ("1.2.3.4"),
   but adb lists the phone as "1.2.3.4:5555".
4. P2: the regression log tail split a line written in two pieces and
   added blank lines.
5. P2: a re-attached regression watcher only checked "alive", so a reused
   pid kept it (and the state file) forever; a run that ended while the
   server was down lost its results.
6. P2: clearing the regression state file could delete a newer run's file.

Run: .venv/bin/pytest tests/test_reg_followups.py -v
"""
import json
import sys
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
    monkeypatch.setattr(app_mod, "_REG_STATE_FILE", tmp_path / "web_reg_state.json")
    monkeypatch.setattr(app_mod, "_RUN_STATE_FILE", tmp_path / "web_run_state.json")
    return tmp_path


# ── 1. start time settles an unknown identity ───────────────────────────────

def test_unknown_pid_that_started_after_the_run_is_not_ours(monkeypatch):
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: None)
    monkeypatch.setattr(app_mod, "_pid_start_time", lambda pid: 5000.0)
    assert app_mod._identity_since(4242, 1000.0) is False


def test_unknown_pid_that_started_with_the_run_stays_unknown(monkeypatch):
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: None)
    monkeypatch.setattr(app_mod, "_pid_start_time", lambda pid: 1000.4)
    assert app_mod._identity_since(4242, 1000.0) is None


def test_unreadable_start_time_stays_unknown(monkeypatch):
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: None)
    assert app_mod._identity_since(4242, 1000.0) is None      # conftest: start time None


def test_reused_pid_after_reboot_doesnt_block_start_forever(monkeypatch, st):
    (st / "web_run_state.json").write_text(json.dumps({"pid": 4242, "start_ts": 1000.0}))
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: None)  # unreadable
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(app_mod, "_pid_start_time", lambda pid: 9_000_000.0)    # after a reboot
    app_mod._load_persisted_run()
    assert app_mod._state["pid"] is None
    assert app_mod._run_activity() is None


def test_stop_doesnt_signal_a_reused_unreadable_pid(monkeypatch, st):
    monkeypatch.setitem(app_mod._state, "pid", 4242)
    monkeypatch.setitem(app_mod._state, "start_ts", 1000.0)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: None)
    monkeypatch.setattr(app_mod, "_pid_start_time", lambda pid: 9_000_000.0)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(app_mod, "_screen_timeout_backstop", lambda: None)
    kills = []
    monkeypatch.setattr(app_mod.os, "kill", lambda *a: kills.append(a))
    r = app_mod.app.test_client().post("/api/stop")
    assert r.status_code == 200 and kills == [] and app_mod._state["pid"] is None


def test_reused_regression_pid_at_boot_doesnt_hold_the_phone(monkeypatch, st):
    run_dir = st / "regression_runs" / "r1"
    run_dir.mkdir(parents=True)
    (st / "web_reg_state.json").write_text(json.dumps(
        {"pid": 4242, "device": "R58", "run_id": "r1", "run_dir": str(run_dir),
         "start_ts": 1000.0}))
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: None)
    monkeypatch.setattr(app_mod, "_pid_start_time", lambda pid: 9_000_000.0)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    app_mod._load_persisted_reg()
    with app_mod._reg_lock:
        assert app_mod._reg_activity() is None
    assert not (st / "web_reg_state.json").exists()


_REAL_START_TIME = app_mod._pid_start_time        # before conftest stubs it


@pytest.mark.parametrize("use_psutil", [True, False])
def test_pid_start_time_reads_this_process(monkeypatch, use_psutil):
    import os
    import time
    if not use_psutil:
        monkeypatch.setitem(sys.modules, "psutil", None)      # import fails -> ps / PowerShell
    t = _REAL_START_TIME(os.getpid())
    assert t is not None and time.time() - 86400 * 30 < t <= time.time() + 1


# ── 2. slow checks don't hold _lock ─────────────────────────────────────────

def test_wifi_checks_run_without_holding_the_run_lock(monkeypatch, st):
    held = []

    def probe(*a):
        held.append(app_mod._lock.locked())
        return None
    monkeypatch.setattr(app_mod, "_wifi_target", lambda d, w: (probe() or w, None))
    monkeypatch.setattr(app_mod, "_adb_connect_error", lambda w: probe())
    monkeypatch.setitem(app_mod._reg_state, "starting", True)
    monkeypatch.setitem(app_mod._reg_state, "device", "OTHER")
    monkeypatch.setattr(app_mod, "_same_phone", lambda a, b: probe() or True)
    r = app_mod.app.test_client().post("/api/start", json={
        "device": "", "wifi_mode": True, "wifi_addr": "10.0.0.5:5555"})
    assert r.status_code == 409
    assert held == [False, False, False]


def test_regression_that_started_during_the_checks_refuses_the_start(monkeypatch, st):
    def connect(addr):
        # a regression claims a phone while Start is connecting
        app_mod._reg_state["starting"] = True
        return None
    monkeypatch.setattr(app_mod, "_adb_connect_error", connect)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={
        "device": "", "wifi_mode": True, "wifi_addr": "10.0.0.5:5555"})
    assert r.status_code == 409 and spawned == []


# ── 3. bare IP gets adb's default port ──────────────────────────────────────

@pytest.mark.parametrize("device", ["", "10.0.0.5:5555", "SERIAL"])
def test_bare_ip_target_is_ip_5555(monkeypatch, device):
    monkeypatch.setattr(app_mod, "_usb_wifi_ip", lambda s: "10.0.0.5")
    assert app_mod._wifi_target(device, "10.0.0.5") == ("10.0.0.5:5555", None)


def test_explicit_port_is_kept():
    assert app_mod._wifi_target("", "10.0.0.5:4444") == ("10.0.0.5:4444", None)


# ── 4. whole lines only ─────────────────────────────────────────────────────

def test_log_tail_joins_a_line_written_in_pieces(monkeypatch, st):
    run_dir = st / "regression_runs" / "r1"
    run_dir.mkdir(parents=True)
    log = run_dir / "log.txt"
    log.write_bytes(b"")
    monkeypatch.setitem(app_mod._reg_state, "run_id", "r1")
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)
    writes = iter([b"step one", b"\n", b"step tw", b"o\r\nlast no newline"])
    polls = {"n": 0}

    def still_running():
        polls["n"] += 1
        chunk = next(writes, None)
        if chunk is None:
            return False
        with open(log, "ab") as f:
            f.write(chunk)
        return True
    app_mod._tail_reg_log("r1", str(run_dir), still_running)
    assert app_mod._reg_state["log"] == ["step one", "step two", "last no newline"]


# ── 5. watcher ends on a reused pid; finished-while-down keeps results ──────

def test_watcher_ends_when_the_pid_is_reused(monkeypatch, st):
    run_dir = st / "regression_runs" / "r1"
    run_dir.mkdir(parents=True)
    monkeypatch.setitem(app_mod._reg_state, "run_id", "r1")
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)              # reused: alive forever
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: False)
    done = threading.Event()
    t = threading.Thread(target=lambda: (app_mod._watch_reattached_reg(4242, "r1", str(run_dir)),
                                         done.set()), daemon=True)
    t.start()
    assert done.wait(5)
    assert app_mod._reg_state["done"] is True and app_mod._reg_state["pid"] is None


def test_regression_finished_while_down_shows_its_results(monkeypatch, st):
    run_dir = st / "regression_runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "results.json").write_text(json.dumps({"passed": 5}))
    (st / "web_reg_state.json").write_text(json.dumps(
        {"pid": 4242, "device": "R58", "run_id": "r1", "run_dir": str(run_dir)}))
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: False)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: False)
    app_mod._load_persisted_reg()
    assert app_mod._reg_state["done"] is True
    assert app_mod._reg_state["results"] == {"passed": 5}
    assert not (st / "web_reg_state.json").exists()


# ── 6. clearing can't race a new run's persist ─────────────────────────────

def test_clear_and_persist_are_serialized_by_the_lock(monkeypatch, st):
    """_finish_reg_run clears the file while holding _reg_lock, the same
    lock a new run persists under, so read-check-unlink can't interleave."""
    seen = []
    real_clear = app_mod._clear_reg_state_file
    monkeypatch.setattr(app_mod, "_clear_reg_state_file",
                        lambda rid: (seen.append(app_mod._reg_lock.locked()), real_clear(rid)))
    real_persist = app_mod._persist_reg_state
    monkeypatch.setattr(app_mod, "_persist_reg_state",
                        lambda *a: (seen.append(app_mod._reg_lock.locked()), real_persist(*a)))
    monkeypatch.setitem(app_mod._reg_state, "run_id", "old")
    app_mod._finish_reg_run("old", str(st / "nowhere"), 0)

    class P:
        pid = 9

        def poll(self):
            return None
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: P())
    monkeypatch.setattr(app_mod, "_stream_reg_output", lambda *a: None)
    assert app_mod.app.test_client().post("/api/regression/start",
                                          json={"device": "R58"}).status_code == 200
    assert seen == [True, True, True]          # clear, pre-spawn check, real write
    saved = json.loads((st / "web_reg_state.json").read_text())
    assert saved["start_ts"] and saved["pid"] == 9
