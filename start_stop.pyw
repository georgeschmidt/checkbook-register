"""Start or stop the background dashboard, for desktop shortcuts on Windows.

    pythonw start_stop.pyw start     start it if needed, then open the web page
    pythonw start_stop.pyw stop      stop it (asks first if intake is running)

It controls the "Register Dashboard" task; see docs/windows-startup.md.
"""

import ctypes
import json
import subprocess
import sys
import time
import urllib.request
import webbrowser

import config

TASK = "Register Dashboard"
URL = f"http://127.0.0.1:{config.DASHBOARD_PORT}"
INFO, WARNING, YES_NO, NO_IS_DEFAULT, ON_TOP, YES = 0x40, 0x30, 0x4, 0x100, 0x40000, 6


def box(text: str, style: int = INFO) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, "Checkbook Register", style | ON_TOP)


def job() -> dict | None:
    """The intake job's state, or None when the app isn't answering."""
    try:
        with urllib.request.urlopen(URL + "/api/intake/job", timeout=3) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def task(action: str) -> str:
    """schtasks /run or /end. Returns what went wrong, or ''."""
    r = subprocess.run(["schtasks", action, "/tn", TASK], capture_output=True, text=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    return (r.stderr or r.stdout).strip() if r.returncode else ""


def wait(up: bool, seconds: int) -> bool:
    end = time.monotonic() + seconds
    while (job() is not None) != up:
        if time.monotonic() > end:
            return False
        time.sleep(0.5)
    return True


def start() -> None:
    if job() is None:
        problem = task("/run")
        if problem or not wait(True, 45):
            box("The register didn't start.\n\n" + (problem or
                f"Look at the end of {config.DATA_DIR / 'dashboard.log'}"), WARNING)
            return
    webbrowser.open(URL)


def stop() -> None:
    state = job()
    if state is None:
        task("/end")                           # in case it is stuck
        box("The register isn't running.")
        return
    if state["running"] and box("Intake is still running. Stopping now cuts it off.\n\nStop anyway?",
                                WARNING | YES_NO | NO_IS_DEFAULT) != YES:
        return
    problem = task("/end")
    if problem or not wait(False, 15):
        box("The register is still running.\n\n" + (problem or
            "It may have been started by hand in a terminal window."), WARNING)
        return
    box("The register has stopped.")


if __name__ == "__main__":
    {"start": start, "stop": stop}[sys.argv[1]]()
