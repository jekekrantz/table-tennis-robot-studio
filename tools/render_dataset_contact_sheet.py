#!/usr/bin/env python3
"""Render one labeled frame per commanded shot for a quick dataset audit."""

from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path

import cv2
import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("timeline", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--offset-seconds", type=float, default=-0.30)
    parser.add_argument("--columns", type=int, default=5)
    parser.add_argument("--tile-width", type=int, default=480)
    args = parser.parse_args()

    rows = list(csv.DictReader(args.timeline.open(encoding="utf-8")))
    capture = cv2.VideoCapture(str(args.video))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open {args.video}")
    tiles = []
    try:
        for row in rows:
            time_seconds = float(row["robot_ball_video_time_s"]) + args.offset_seconds
            capture.set(cv2.CAP_PROP_POS_MSEC, max(0, time_seconds) * 1000)
            ok, frame = capture.read()
            if not ok:
                raise RuntimeError(f"Could not read sample {row['sample_index']} at {time_seconds:.3f}s")
            height, width = frame.shape[:2]
            tile_height = round(height * args.tile_width / width)
            tile = cv2.resize(frame, (args.tile_width, tile_height), interpolation=cv2.INTER_AREA)
            label = f"{int(row['sample_index']):02d} {row['condition_id']}  t={time_seconds:.2f}s"
            cv2.rectangle(tile, (0, 0), (args.tile_width, 30), (0, 0, 0), -1)
            cv2.putText(tile, label, (8, 21), cv2.FONT_HERSHEY_SIMPLEX, .50, (255, 255, 255), 1, cv2.LINE_AA)
            tiles.append(tile)
    finally:
        capture.release()

    columns = max(1, args.columns)
    rows_count = math.ceil(len(tiles) / columns)
    tile_height = tiles[0].shape[0]
    sheet = np.zeros((rows_count * tile_height, columns * args.tile_width, 3), dtype=np.uint8)
    for index, tile in enumerate(tiles):
        y, x = divmod(index, columns)
        sheet[y * tile_height:(y + 1) * tile_height, x * args.tile_width:(x + 1) * args.tile_width] = tile
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(args.output), sheet):
        raise RuntimeError(f"Could not write {args.output}")
    print(f"Wrote {len(tiles)} samples to {args.output}")


if __name__ == "__main__":
    main()
