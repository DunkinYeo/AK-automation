"""
Review 2026-12-08, P2: after run_complete, while the run's process is still
cleaning up, /api/status says running:false, finishing:true. poll() and
init() ignored finishing, turned Start back on, and a Start then was
refused as "Already running". They now show the result, keep Start (and
the standalone log capture) off and keep polling until finishing clears.

Runs the page's real poll / init / showFinishing in node with a stub DOM.
Run: .venv/bin/pytest tests/test_dashboard_finishing_js.py -v
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parent.parent / "web" / "templates" / "index.html"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def _fn(src, head):
    i = src.index(head)
    if head.startswith(("let ", "const ")):
        return src[i:src.index("\n", i) + 1]
    return src[i:src.index("\n}\n", i) + 3]


def _page_js():
    src = TEMPLATE.read_text(encoding="utf-8")
    return "\n".join(_fn(src, h) for h in (
        "async function poll()", "async function init()", "function showFinishing(",
        "let _finishingShown", "function finishCode(", "function showFinished(",
        "function setUIRunning(", "function resetStopBtn(", "function setUIStopping("))


STUB = r"""
const els = {};
function el(id) {
  if (!els[id]) els[id] = { id, style: {}, textContent: '', innerHTML: '', className: '', disabled: false,
                            value: '', classList: { toggle() {} }, querySelectorAll: () => [] };
  return els[id];
}
const document = { getElementById: el };
let pollTimer = null, _stopRequested = false, _formSyncedToRun = false, _captureLogsSchedulerReady = false;
const calls = [];
function startPolling() { calls.push('startPolling'); pollTimer = 1; }
function stopPolling() { calls.push('stopPolling'); pollTimer = null; }
function setCaptureLogsEnabled(on, why) { calls.push('capture:' + on); }
for (const f of ['renderLog', 'updateProgress', 'updateNextInject', 'processSuiteEvents', 'updateStats',
                 'processConnEvents', 'updateAppiumUI', 'syncFormToRunningSession', 'requestNotificationPermission',
                 'populateDevices', 'initSuiteGrid', 'initConnGrid', 'restoreFields'])
  globalThis[f] = () => {};
let statusQueue = [];
global.fetch = async (url) => ({ json: async () => url === '/api/init' ? { appium: true, devices: [] } : statusQueue.shift() });
function state() { return { start: el('start-btn').disabled, chip: el('run-chip').textContent, polling: pollTimer, calls }; }
"""

FINISHING = {"running": False, "stopping": False, "finishing": True, "outcome": "complete",
             "exit_code": None, "events": []}
DONE = {"running": False, "stopping": False, "finishing": False, "outcome": "complete",
        "exit_code": 0, "events": []}


def _run(body):
    out = subprocess.run([NODE, "-e", STUB + _page_js() + "\n(async () => {\n" + body + "\n})();\n"],
                         capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return [json.loads(l) for l in out.stdout.strip().splitlines()]


def test_poll_while_finishing_holds_start_and_keeps_polling():
    a, b = _run(f"""
      pollTimer = 1;
      statusQueue = [{json.dumps(FINISHING)}, {json.dumps(DONE)}];
      await poll(); console.log(JSON.stringify(state()));
      await poll(); console.log(JSON.stringify(state()));
    """)
    assert a["start"] is True and a["polling"] == 1
    assert a["chip"].startswith("Complete") and "finishing" in a["chip"]
    assert "capture:false" in a["calls"] and "stopPolling" not in a["calls"]
    assert b["start"] is False and b["polling"] is None and b["chip"] == "Complete"


def test_page_opened_while_finishing_holds_start_and_polls():
    (a,) = _run(f"""
      statusQueue = [{json.dumps(FINISHING)}];
      await init(); console.log(JSON.stringify(state()));
    """)
    assert a["start"] is True and a["polling"] == 1 and "finishing" in a["chip"]


def test_finished_run_enables_start_on_open():
    (a,) = _run(f"""
      statusQueue = [{json.dumps(DONE)}];
      await init(); console.log(JSON.stringify(state()));
    """)
    assert a["start"] is False and a["polling"] is None and a["chip"] == "Complete"
