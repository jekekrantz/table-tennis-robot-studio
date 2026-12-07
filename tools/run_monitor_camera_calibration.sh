#!/usr/bin/env bash
set -euo pipefail
tools_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd -- "$tools_dir/.." && pwd)"
project_python="$repo_root/.conda/studio/bin/python"
if [[ -x "$project_python" ]] && "$project_python" -c 'import cv2, numpy, scipy, PIL.ImageTk, websocket; assert hasattr(cv2.aruco, "ArucoDetector")' 2>/dev/null; then
    calibration_python="$project_python"
else
    calibration_env="${XDG_CACHE_HOME:-$HOME/.cache}/ttrs-monitor-calibration-v1"
    if [[ ! -x "$calibration_env/bin/python" ]]; then
        python3 -m venv "$calibration_env"
    fi
    if ! "$calibration_env/bin/python" -c 'import cv2, numpy, scipy, PIL.ImageTk, websocket; assert hasattr(cv2.aruco, "ArucoDetector")' 2>/dev/null; then
        "$calibration_env/bin/python" -m pip install 'opencv-contrib-python-headless>=4.10,<5' 'numpy>=1.24,<3' 'scipy>=1.10,<2' Pillow websocket-client
    fi
    calibration_python="$calibration_env/bin/python"
fi
cd "$tools_dir/.."
companion_apk="android/monitor-calibration/build/outputs/apk/debug/monitor-calibration-debug.apk"
if [[ ! -f "$companion_apk" && " $* " != *" --help "* && " $* " != *" --install "* ]]; then
    if [[ -z "${JAVA_HOME:-}" && -x "$HOME/android-studio/jbr/bin/java" ]]; then
        export JAVA_HOME="$HOME/android-studio/jbr"
    fi
    if [[ -z "${ANDROID_HOME:-}" && -d "$HOME/Android/Sdk" ]]; then
        export ANDROID_HOME="$HOME/Android/Sdk"
    fi
    android/gradlew -p android :monitor-calibration:assembleDebug
fi
exec "$calibration_python" "$tools_dir/monitor_camera_calibration.py" "$@"
