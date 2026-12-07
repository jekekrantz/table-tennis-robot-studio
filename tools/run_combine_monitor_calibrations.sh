#!/usr/bin/env bash
set -euo pipefail
tools_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
calibration_env="${XDG_CACHE_HOME:-$HOME/.cache}/ttrs-monitor-calibration-v1"
if [[ ! -x "$calibration_env/bin/python" ]]; then
    python3 -m venv "$calibration_env"
fi
if ! "$calibration_env/bin/python" -c 'import cv2, numpy, scipy; assert hasattr(cv2.aruco, "ArucoDetector")' 2>/dev/null; then
    "$calibration_env/bin/python" -m pip install 'opencv-contrib-python-headless>=4.10,<5' 'numpy>=1.24,<3' 'scipy>=1.10,<2' Pillow websocket-client
fi
cd "$tools_dir/.."
exec "$calibration_env/bin/python" "$tools_dir/combine_monitor_calibrations.py" "$@"
