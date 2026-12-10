"""
Review 2026-12-10 (on 1261979), P1: _cmdline_is_our_run() returned True
whenever this installation's src/main.py or src/run_regression.py path
appeared anywhere in the command line -- even in a standalone build, before
the executable/first-argument check. A reused pid running another program
that took that path as an argument was taken for our run (re-attach, and
Stop would signal it). The path now counts only as a python interpreter's
first argument, and not at all in a standalone build.

Run: .venv/bin/pytest tests/test_cmdline_position.py -v
"""
import pytest

import web.app as app_mod

EXE = "/Applications/AK Automation.app/Contents/MacOS/AK Automation"


def _main():
    return str(app_mod.ROOT / "src" / "main.py").replace("\\", "/")


def _reg():
    return str(app_mod.ROOT / "src" / "run_regression.py").replace("\\", "/")


@pytest.fixture
def unfrozen(monkeypatch):
    monkeypatch.delattr(app_mod.sys, "frozen", raising=False)


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(app_mod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_mod.sys, "executable", EXE)


@pytest.mark.parametrize("make", [
    lambda: f"/usr/bin/vim {_main()}",
    lambda: f"/usr/bin/less {_main()} --config x",
    lambda: f"/usr/bin/python3 tool.py {_main()}",            # script is not python's first arg
    lambda: f"/usr/bin/grep -r foo {_main()}",
    lambda: f"/usr/bin/vim /tmp/python {_main()}",             # a file named python, not argv[0]
    lambda: f"/usr/bin/python3 {_main()}.bak",                  # a longer path
])
def test_source_path_as_an_argument_is_not_our_run(unfrozen, make):
    assert app_mod._cmdline_is_our_run(make()) is False


@pytest.mark.parametrize("make", [
    lambda: f"{app_mod.sys.executable} {_main()} --config x",
    lambda: f"/usr/local/bin/python3.13 {_main()} --config x",
    lambda: f'"C:/Python313/python.exe" "{_main()}" --config x\r\n',
    lambda: f"python {_main()}",
])
def test_python_running_our_script_is_our_run(unfrozen, make):
    assert app_mod._cmdline_is_our_run(make()) is True


def test_source_regression_by_position(unfrozen):
    assert app_mod._cmdline_is_our_run(f"python {_reg()} --config x", app_mod._REG_MODES)
    assert not app_mod._cmdline_is_our_run(f"/usr/bin/tail -f {_reg()}", app_mod._REG_MODES)


@pytest.mark.parametrize("make", [
    lambda: f"/usr/bin/vim {_main()}",
    lambda: f"/usr/bin/python3 {_main()} --config x",          # even a real-looking source run
    lambda: f"/usr/bin/tail {_reg()}",
])
def test_standalone_ignores_source_paths(frozen, make):
    assert app_mod._cmdline_is_our_run(make()) is False
    assert app_mod._cmdline_is_our_run(make(), app_mod._REG_MODES) is False


def test_standalone_still_matches_its_own_runs(frozen):
    assert app_mod._cmdline_is_our_run(f"{EXE} --main --config x") is True
    assert app_mod._cmdline_is_our_run(f"{EXE} --run-regression --config x",
                                       app_mod._REG_MODES) is True
