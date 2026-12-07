#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
build_dir="$repo_root/.conda/monitor-direct-build"

"$repo_root/tools/project-env" run cmake \
  -S "$repo_root/tools/monitor_direct_cpp" \
  -B "$build_dir" \
  -DCMAKE_PREFIX_PATH="$repo_root/.conda/studio"
"$repo_root/tools/project-env" run cmake --build "$build_dir" --parallel
