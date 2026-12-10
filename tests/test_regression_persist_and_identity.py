"""
Review 2026-12-10 (dashboard, on c98a7ec):

- P1: a standalone Regression's proc and phone lived only in the web
  server's memory; after a web-only restart its phone looked free, so a
  second test could start on it.
- P1: the standalone identity check accepted any command line holding the
  executable path with --main somewhere after it -- a reused pid running
  another program with those as arguments would pass, and Stop acts on it.
- P2: a finished regression's output thread wrote done/exit code into the
  shared state after the next run had started, and every run shared one
  result file.

Run: .venv/bin/pytest tests/test_regression_persist_and_identity.py -v
"""
import json
import threading

import pytest

import web.app as app_mod

EXE = "/Applications/AK Automation.app/Contents/MacOS/AK Automation"


# ── exact standalone identity ───────────────────────────────────────────────

@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(app_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod.sys, "executable", EXE)


@pytest.mark.parametrize("cmdline", [
    f"/usr/bin/open {EXE} --main",                        # exe only as an argument
    f"/usr/bin/python3 tool.py {EXE} --main --config x",
    f"{EXE} --config x --main",                           # flag not first
    f"{EXE}-old --main",                                  # a longer path that starts like ours
    f"{EXE} --run-regression --config x",                 # a regression isn't the long run
])
def test_frozen_lookalikes_are_not_the_long_run(frozen, cmdline):
    assert app_mod._cmdline_is_our_run(cmdline) is False


@pytest.mark.parametrize("cmdline", [
    f"{EXE} --main --config x",
    f'"{EXE}" --main-ios --config x\n',
])
def test_frozen_long_run_still_matches(frozen, cmdline):
    assert app_mod._cmdline_is_our_run(cmdline) is True


def test_frozen_regression_matches_only_as_regression(frozen):
    line = f"{EXE} --run-regression --config x"
    assert app_mod._cmdline_is_our_run(line, app_mod._REG_MODES) is True
    assert app_mod._cmdline_is_our_run(f"{EXE} --main", app_mod._REG_MODES) is False


def test_unfrozen_regression_matches_its_script(monkeypatch):
    monkeypatch.delattr(app_mod.sys, "frozen", raising=False)
    script = str(app_mod.ROOT / "src" / "run_regression.py")
    assert app_mod._cmdline_is_our_run(f"python {script} --config x", app_mod._REG_MODES)
    assert not app_mod._cmdline_is_our_run(f"python {script} --config x")


# ── regression survives a web restart ───────────────────────────────────────

@pytest.fixture
def reg(monkeypatch, tmp_path):
    for k, v in {"proc": None, "pid": None, "starting": False, "device": "", "run_id": None,
                 "log": [], "results": None, "done": False, "exit_code": None}.items():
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


def _saved(tmp_path, pid=4242, device="R58", run_id="r1"):
    run_dir = tmp_path / "regression_runs" / run_id
    run_dir.mkdir(parents=True)
    (tmp_path / "web_reg_state.json").write_text(json.dumps(
        {"pid": pid, "device": device, "run_id": run_id, "run_dir": str(run_dir)}))
    return run_dir


def test_start_persists_the_regression(monkeypatch, reg):
    class P:
        pid = 555

        def poll(self):
            return None
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: P())
    monkeypatch.setattr(app_mod, "_stream_reg_output", lambda *a: None)
    r = app_mod.app.test_client().post("/api/regression/start", json={"device": "R58"})
    assert r.status_code == 200
    saved = json.loads((reg / "web_reg_state.json").read_text())
    assert saved["pid"] == 555 and saved["device"] == "R58"
    assert saved["run_dir"].endswith(saved["run_id"])


@pytest.mark.parametrize("ident", [True, None])
def test_after_restart_the_regressions_phone_stays_taken(monkeypatch, reg, ident):
    _saved(reg)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: ident)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(app_mod, "_watch_reattached_reg", lambda *a: None)
    app_mod._load_persisted_reg()

    spawned = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    c = app_mod.app.test_client()
    assert c.post("/api/start", json={"device": "R58"}).status_code == 409
    assert c.post("/api/regression/start", json={"device": "S9X"}).status_code == 400
    assert c.get("/api/regression/status").get_json()["running"] is True
    assert spawned == []


def test_dead_regression_at_boot_clears_the_file(monkeypatch, reg):
    _saved(reg)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: False)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: False)
    app_mod._load_persisted_reg()
    assert not (reg / "web_reg_state.json").exists() and app_mod._reg_state["pid"] is None


def test_reused_pid_at_boot_is_not_held(monkeypatch, reg):
    _saved(reg)
    monkeypatch.setattr(app_mod, "_pid_identity", lambda pid, modes=None: False)
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: True)
    app_mod._load_persisted_reg()
    assert app_mod._reg_state["pid"] is None


def test_reattached_regression_finishes_with_its_results(monkeypatch, reg):
    run_dir = _saved(reg)
    (run_dir / "log.txt").write_text("step 1\nstep 2\n")
    (run_dir / "results.json").write_text(json.dumps({"passed": 3}))
    alive = iter([True, False])
    monkeypatch.setattr(app_mod, "_pid_alive", lambda pid: next(alive, False))
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)
    monkeypatch.setitem(app_mod._reg_state, "run_id", "r1")
    monkeypatch.setitem(app_mod._reg_state, "pid", 4242)
    app_mod._watch_reattached_reg(4242, "r1", str(run_dir))
    st = app_mod._reg_state
    assert st["done"] and st["results"] == {"passed": 3} and st["log"] == ["step 1", "step 2"]
    assert st["pid"] is None and not (reg / "web_reg_state.json").exists()


# ── one run's end doesn't land on the next ──────────────────────────────────

def test_old_runs_end_does_not_touch_the_new_run(monkeypatch, reg):
    old_dir = reg / "regression_runs" / "old"
    old_dir.mkdir(parents=True)
    (old_dir / "results.json").write_text(json.dumps({"old": True}))
    monkeypatch.setitem(app_mod._reg_state, "run_id", "new")
    app_mod._finish_reg_run("old", str(old_dir), 0)
    st = app_mod._reg_state
    assert st["done"] is False and st["exit_code"] is None and st["results"] is None


def test_old_runs_end_keeps_the_new_runs_state_file(monkeypatch, reg):
    new_dir = _saved(reg, run_id="new")
    monkeypatch.setitem(app_mod._reg_state, "run_id", "new")
    app_mod._finish_reg_run("old", str(reg / "nowhere"), 0)
    assert (reg / "web_reg_state.json").exists() and new_dir.exists()


def test_each_run_gets_its_own_result_file(monkeypatch, reg):
    cmds = []

    class P:
        pid = 1

        def poll(self):
            return 0          # exits at once, so the next start is allowed
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda cmd, **k: cmds.append(cmd) or P())
    monkeypatch.setattr(app_mod, "_stream_reg_output", lambda *a: None)
    c = app_mod.app.test_client()
    for _ in range(2):
        assert c.post("/api/regression/start", json={"device": "R58"}).status_code == 200
    files = [cmd[cmd.index("--result-json") + 1] for cmd in cmds]
    assert files[0] != files[1]


def test_live_output_goes_to_the_runs_log(monkeypatch, reg):
    run_dir = reg / "regression_runs" / "r1"
    run_dir.mkdir(parents=True)
    monkeypatch.setitem(app_mod._reg_state, "run_id", "r1")
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)

    class P:
        def __init__(self):
            self.polls = 0

        def poll(self):
            self.polls += 1
            if self.polls == 1:
                (run_dir / "log.txt").write_text("hello\n")
            return None if self.polls < 3 else 7

        def wait(self):
            return 7
    app_mod._stream_reg_output(P(), "r1", str(run_dir))
    assert app_mod._reg_state["log"] == ["hello"] and app_mod._reg_state["exit_code"] == 7
