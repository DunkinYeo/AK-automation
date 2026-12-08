"""
Two dashboard page bugs from the 2026-12-08 review, run in node against the
real functions from web/templates/index.html with a stub DOM:

- P1: a Stop whose /api/stop failed (HTTP 500, network) still showed
  "Stopped" and ended polling, while the run may still be going.
- P2: a finished run's Elapsed grew with the time the page was opened
  (08:00-10:00 run shown at 12:00 read "4h 0m").

Run: .venv/bin/pytest tests/test_dashboard_stop_and_elapsed_js.py -v
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parent.parent / "web" / "templates" / "index.html"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def _fn(src: str, head: str) -> str:
    """Source of the top-level function/const starting with `head`."""
    i = src.index(head)
    if head.startswith("const"):
        return src[i:src.index("\n", i) + 1]
    j = src.index("\n}\n", i)
    return src[i:j + 3]


def _page_js() -> str:
    src = TEMPLATE.read_text(encoding="utf-8")
    parts = [_fn(src, "const RUN_END_EVENTS"), _fn(src, "function updateProgress("),
             _fn(src, "function setUIStopping("), _fn(src, "function resetStopBtn("),
             _fn(src, "async function stopTest(")]
    return "\n".join(parts)


STUB = r"""
const els = {};
function el(id) {
  if (!els[id]) els[id] = { id, style: {}, textContent: '', innerHTML: '', className: '', disabled: false, value: '' };
  return els[id];
}
const document = { getElementById: el };
let pollTimer = 1, _stopRequested = false;
const calls = [];
function startPolling() { calls.push('startPolling'); pollTimer = 1; }
function stopPolling() { calls.push('stopPolling'); pollTimer = null; }
function setUIRunning(r) { calls.push('setUIRunning:' + r); }
function confirm() { return true; }
const alerts = [];
function alert(m) { alerts.push(m); }
let runStartTs = null;
"""


def _run(body: str, fixed_now_iso: str | None = None) -> dict:
    now = ""
    if fixed_now_iso:
        now = f"const _realNow = Date.now; Date.now = () => new Date({json.dumps(fixed_now_iso)}).getTime();\n"
    script = STUB + now + _page_js() + "\n(async () => {\n" + body + "\n})();\n"
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


# -- P1: failed Stop ----------------------------------------------------------

def _stop_with(fetch_js: str) -> dict:
    return _run(f"""
      global.fetch = {fetch_js};
      await stopTest();
      console.log(JSON.stringify({{chip: el('run-chip').textContent, calls, alerts,
                                   pollTimer, stopDisabled: el('stop-btn').disabled}}));
    """)


def test_stop_http_500_is_not_shown_as_stopped():
    r = _stop_with("async () => ({ ok: false, status: 500, json: async () => ({ error: 'boom' }) })")
    assert r["chip"] == "Stop failed"
    assert "stopPolling" not in r["calls"]
    assert r["pollTimer"] == 1
    assert r["stopDisabled"] is False
    assert r["alerts"] and "boom" in r["alerts"][0]


def test_stop_network_error_is_not_shown_as_stopped():
    r = _stop_with("async () => { throw new Error('offline'); }")
    assert r["chip"] == "Stop failed"
    assert "stopPolling" not in r["calls"]
    assert r["stopDisabled"] is False


def test_stop_without_ok_in_body_is_not_shown_as_stopped():
    r = _stop_with("async () => ({ ok: true, status: 200, json: async () => ({}) })")
    assert r["chip"] == "Stop failed"


def test_successful_stop_shows_stopped():
    r = _stop_with("async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) })")
    assert r["chip"] == "Stopped"
    assert "stopPolling" in r["calls"]
    assert r["alerts"] == []


def test_other_tabs_stop_keeps_showing_stopping():
    r = _stop_with("async () => ({ ok: true, status: 200, json: async () => ({ ok: true, already_stopping: true }) })")
    assert r["chip"] == "Stopping…"
    assert "stopPolling" not in r["calls"]


# -- P2: elapsed of a finished run --------------------------------------------

def _elapsed(events, now_iso):
    return _run(f"""
      updateProgress({json.dumps(events)});
      console.log(JSON.stringify({{elapsed: el('elapsed-text').textContent}}));
    """, fixed_now_iso=now_iso)["elapsed"]


START = {"ts": "2026-12-08T08:00:00", "event": "run_start", "data": {"duration_hours": 24}}


@pytest.mark.parametrize("end", ["run_complete", "run_failed", "run_ended_study_complete"])
def test_finished_run_elapsed_stops_at_its_end(end):
    events = [START, {"ts": "2026-12-08T10:00:00", "event": end, "data": {}},
              {"ts": "2026-12-08T10:00:05", "event": "screen_timeout_set", "data": {}}]
    assert _elapsed(events, "2026-12-08T12:00:00") == "2h 0m"


def test_running_run_elapsed_follows_the_clock():
    assert _elapsed([START], "2026-12-08T12:00:00") == "4h 0m"


def test_an_earlier_runs_end_does_not_stop_a_newer_run():
    events = [{"ts": "2026-12-08T06:00:00", "event": "run_start", "data": {"duration_hours": 24}},
              {"ts": "2026-12-08T07:00:00", "event": "run_complete", "data": {}},
              START]
    assert _elapsed(events, "2026-12-08T12:00:00") == "4h 0m"
