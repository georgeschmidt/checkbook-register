"""Start the dashboard in the background (used by the Windows logon task).

Run with .venv\\Scripts\\pythonw.exe so no console window appears. It does not
open a browser tab; output goes to data\\dashboard.log in the data folder. To start the dashboard
by hand with a browser tab, use `python register.py dashboard` instead.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ.setdefault("REGISTER_DASH_NO_BROWSER", "1")

import config  # noqa: E402

config.ensure_dirs()

# pythonw has no console: send output to a log so startup errors are visible.
log = open(config.DATA_DIR / "dashboard.log", "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log

import register  # noqa: E402  (after the environment is set up)

sys.exit(register.main(["dashboard"]))
