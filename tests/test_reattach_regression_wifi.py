"""
Review 2026-12-09 (dashboard):

- P1: a standalone build runs a test as `<exe> --main --config ...`, which
  the identity check (src/main.py paths only) never recognized, so after a
  restart the dashboard didn't know its own run.
- P1: a pid that couldn't be checked at boot was kept only in the file,
  not in memory, so Start saw nothing running.
- P1: two quick Regression starts both passed the check; a Regression
  could also start on the phone the long run was using (and vice versa).
- P1: in Wi-Fi mode, phone A picked in the list and phone B's address
  typed in connected to B but ran on A.

Run: .venv/bin/pytest tests/test_reattach_regression_wifi.py -v
"""
import json
import threading
from unittest import mock

import pytest

import web.app as app_mod


# ── standalone identity ──────────────────────────────────────────────────────

EXE = "/Applications/AK Automation.app/Contents/MacOS/AK Automation"


@pytest.mark.parametrize("cmdline", [
    f"{EXE} --main --config /x/_web_run.yaml",
    f"{EXE} --main-ios --config /x/_web_run.yaml",
    f'"{EXE}" --main --config /x/_web_run.yaml',
])
def test_frozen_run_is_recognized(monkeypatch, cmdline):
    monkeypatch.setattr(app_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod.sys, "executable", EXE)
    assert app_mod._cmdline_is_our_run(cmdline) is True


@pytest.mark.parametrize("cmdline", [
    f"{EXE} --run-regression --config /x/_web_reg.yaml",   # a regression, not the long run
    f"{EXE}",                                              # the dashboard itself
    "/other/app --main --config /x/_web_run.yaml",          # someone else's --main
    f"{EXE} --mainframe",
])
def test_frozen_other_processes_are_not_ours(monkeypatch, cmdline):
    monkeypatch.setattr(app_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod.sys, "executable", EXE)
    assert app_mod._cmdline_is_our_run(cmdline) is False


def test_windows_frozen_run_is_recognized(monkeypatch):
    exe = "C:\\Program Files\\AK\\AK.exe"
    monkeypatch.setattr(app_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod.sys, "executable", exe)
    out = f'"{exe}" --main --config C:\\AK\\config\\_web_run.yaml'.replace("\\", "/")
    assert app_mod._cmdline_is_our_run(out) is True


def test_unfrozen_ignores_mode_flags(monkeypatch):
    monkeypatch.delattr(app_mod.sys, "frozen", raising=False)
    exe = app_mod.sys.executable
    assert app_mod._cmdline_is_our_run(f"{exe} --main --config x") is False


# ── unverified pid at boot ───────────────────────────────────────────────────

@pytest.fixture
def clean_state(monkeypatch, tmp_path):
    for k, v in {"proc": None, "pid": None, "start_ts": None, "out_dir": None,
                 "stopping": False}.items():
        monkeypatch.setitem(app_mod._state, k, v)
    for k, v in {"proc": None, "starting": False, "device": "", "pid": None,
                 "run_id": None}.items():
        monkeypatch.setitem(app_mod._reg_state, k, v)
    state_file = tmp_path / "web_run_state.json"
    monkeypatch.setattr(app_mod, "_RUN_STATE_FILE", state_file)
    return state_file


def test_unverified_pid_at_boot_is_held_and_blocks_start(monkeypatch, clean_state):
    clean_state.write_text(json.dumps({"pid": 4242, "start_ts": 1000.0, "out_dir": None}))
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: None)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    app_mod._load_persisted_run()
    assert app_mod._state["pid"] == 4242 and clean_state.exists()

    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58"})
    assert r.status_code == 503 and spawned == []


def test_dead_pid_at_boot_is_still_cleared(monkeypatch, clean_state):
    clean_state.write_text(json.dumps({"pid": 4242, "start_ts": 1000.0}))
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: False)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: False)
    app_mod._load_persisted_run()
    assert app_mod._state["pid"] is None and not clean_state.exists()


# ── regression: duplicates and the long run ─────────────────────────────────

class _Proc:
    pid = 777
    stdout = iter(())

    def poll(self):
        return None


def _quiet_regression(monkeypatch, tmp_path):
    """Popen spawns nothing; output files go to tmp."""
    monkeypatch.setattr(app_mod, "ROOT", tmp_path)
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(app_mod, "REG_RUNS_DIR", tmp_path / "regression_runs")
    monkeypatch.setattr(app_mod, "_REG_STATE_FILE", tmp_path / "web_reg_state.json")
    monkeypatch.setattr(app_mod, "_stream_reg_output", lambda *a: None)


def test_two_quick_regression_starts_spawn_one(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    gate, spawned = threading.Event(), []

    def slow_popen(*a, **k):
        spawned.append(a)
        gate.wait(5)          # first start still inside Popen
        return _Proc()
    monkeypatch.setattr(app_mod.subprocess, "Popen", slow_popen)

    results = []
    t = threading.Thread(target=lambda: results.append(
        app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"}).status_code))
    t.start()
    for _ in range(100):
        if spawned:
            break
        threading.Event().wait(0.02)
    second = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    gate.set()
    t.join(5)
    assert second.status_code == 400 and results == [200] and len(spawned) == 1
    assert app_mod._reg_state["starting"] is False


def test_failed_regression_start_frees_the_slot(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod, "_adb_connect_error", lambda addr: ("ADB connect failed: x", 400))
    r = app_mod.app.test_client().post("/api/regression/start",
                                       json={"wifi_mode": True, "wifi_addr": "10.0.0.5:5555"})
    assert r.status_code == 400 and app_mod._reg_state["starting"] is False


def _long_run_on(monkeypatch, device):
    monkeypatch.setitem(app_mod._state, "proc", _Proc())
    monkeypatch.setitem(app_mod._state, "platform", "android")
    monkeypatch.setitem(app_mod._state, "device", device)


def test_regression_refused_on_the_long_runs_phone(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    _long_run_on(monkeypatch, "R58")
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a) or _Proc())
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 409 and spawned == []


def test_regression_refused_on_the_same_phone_over_wifi(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    _long_run_on(monkeypatch, "R58")
    monkeypatch.setattr(app_mod, "_adb_serialno",
                        lambda d: {"R58": "R58", "10.0.0.5:5555": "R58"}.get(d))
    monkeypatch.setattr(app_mod, "_adb_connect_error", lambda addr: None)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a) or _Proc())
    r = app_mod.app.test_client().post("/api/regression/start",
                                       json={"wifi_mode": True, "wifi_addr": "10.0.0.5:5555"})
    assert r.status_code == 409 and spawned == []


def test_regression_allowed_on_another_phone(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    _long_run_on(monkeypatch, "R58")
    monkeypatch.setattr(app_mod, "_adb_serialno", lambda d: d)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a) or _Proc())
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "S9X"})
    assert r.status_code == 200 and len(spawned) == 1
    assert app_mod._reg_state["device"] == "S9X"


def test_regression_refused_while_the_long_run_cant_be_checked(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    monkeypatch.setitem(app_mod._state, "pid", 4242)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid: None)
    (tmp_path / "config" / "_web_run.yaml").write_text("platform: android\nandroid: {udid: R58}\n")
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a) or _Proc())
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 409 and spawned == []


def test_regression_allowed_beside_an_ios_long_run(monkeypatch, tmp_path, clean_state):
    _quiet_regression(monkeypatch, tmp_path)
    monkeypatch.setitem(app_mod._state, "proc", _Proc())
    monkeypatch.setitem(app_mod._state, "platform", "ios")
    monkeypatch.setitem(app_mod._state, "device", "")
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a) or _Proc())
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 200 and len(spawned) == 1


def test_long_run_refused_on_the_regressions_phone(monkeypatch, clean_state):
    monkeypatch.setitem(app_mod._reg_state, "proc", _Proc())
    monkeypatch.setitem(app_mod._reg_state, "device", "R58")
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58"})
    assert r.status_code == 409 and spawned == []


def test_long_run_refused_while_a_regression_is_starting(monkeypatch, clean_state):
    monkeypatch.setitem(app_mod._reg_state, "starting", True)
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={"device": "R58"})
    assert r.status_code == 409 and spawned == []


# ── Wi-Fi target ─────────────────────────────────────────────────────────────

def _no_connect(monkeypatch):
    calls = []
    monkeypatch.setattr(app_mod, "_adb_connect_error", lambda addr: calls.append(addr))
    return calls


def test_wifi_address_of_another_phone_is_refused_before_connecting(monkeypatch, clean_state):
    connects = _no_connect(monkeypatch)
    monkeypatch.setattr(app_mod, "_usb_wifi_ip", lambda s: "10.0.0.7")   # A16 is on .7
    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    r = app_mod.app.test_client().post("/api/start", json={
        "device": "A16SERIAL", "wifi_mode": True, "wifi_addr": "10.0.0.5:5555"})  # S9's address
    assert r.status_code == 400 and "another phone" in r.get_json()["error"]
    assert connects == [] and spawned == []


def test_regression_wifi_mismatch_is_refused_too(monkeypatch, clean_state):
    connects = _no_connect(monkeypatch)
    r = app_mod.app.test_client().post("/api/regression/start", json={
        "device": "10.0.0.7:5555", "wifi_mode": True, "wifi_addr": "10.0.0.5:5555"})
    assert r.status_code == 400 and connects == []


def test_unreadable_usb_wifi_ip_is_refused(monkeypatch):
    monkeypatch.setattr(app_mod, "_usb_wifi_ip", lambda s: None)
    dev, err = app_mod._wifi_target("A16SERIAL", "10.0.0.5:5555")
    assert dev is None and err


@pytest.mark.parametrize("device", ["", "10.0.0.5:5555", "10.0.0.5:4444", "A16SERIAL"])
def test_matching_target_runs_over_wifi(monkeypatch, device):
    monkeypatch.setattr(app_mod, "_usb_wifi_ip", lambda s: "10.0.0.5")
    assert app_mod._wifi_target(device, "10.0.0.5:5555") == ("10.0.0.5:5555", None)


def test_usb_wifi_ip_reads_ip_route():
    class R:
        returncode = 0
        stdout = "192.168.0.0/24 dev wlan0 proto kernel scope link src 192.168.0.41\n"
    with mock.patch.object(app_mod.subprocess, "run", return_value=R()) as run:
        assert app_mod._usb_wifi_ip("A16SERIAL") == "192.168.0.41"
    assert run.call_args[0][0][:3] == ["adb", "-s", "A16SERIAL"]
