"""Runtime state always lives outside the checkout."""

import os
from pathlib import Path

STATE = Path(
    os.getenv("OSMO_STATE_DIR")
    or Path(os.environ["LOCALAPPDATA"]) / "OsmoAction1Webcam"
)
STATE.mkdir(parents=True, exist_ok=True)
TARGET = os.getenv("OSMO_CAMERA", "").strip()
ADAPTER = os.getenv("OSMO_ADAPTER", "").strip()
