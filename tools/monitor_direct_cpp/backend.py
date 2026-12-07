"""Load the optional native Ceres backend after building it with CMake."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def load_native_backend():
    build_dir = Path(__file__).resolve().parents[2] / ".conda" / "monitor-direct-build"
    candidates = sorted(build_dir.glob("_monitor_direct_cpp*.so"))
    if not candidates:
        raise RuntimeError(
            "Native monitor backend is not built. Run tools/build_monitor_direct_cpp.sh first.")
    path = candidates[0]
    spec = importlib.util.spec_from_file_location("_monitor_direct_cpp", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load native monitor backend at {path}.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
