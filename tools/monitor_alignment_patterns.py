#!/usr/bin/env python3
"""Deterministic, nonrepeating monitor textures for direct image alignment."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np


BAND_CYCLES_ACROSS_WIDTH = (18, 28, 44, 68, 104, 160)
VARIANT_ASPECTS = ((1.0, 1.0), (1.7, 0.75), (0.75, 1.7))
INVERTED_BANDS = (0, 2, 4)
SHARP_BANDS = (3, 4, 5)


def alignment_patterns(size: tuple[int, int], seed: int = 20261203, *,
                       coarse_to_fine: bool = False):
    """Yield source images and metadata for six overlapping frequency bands.

    The three independently seeded fields at each band have isotropic,
    horizontally elongated, and vertically elongated structure. Their random
    spatial layout avoids the duplicate matches produced by periodic grids.
    """
    width, height = map(int, size)
    if width < 64 or height < 32:
        raise ValueError("The monitor target must be at least 64 by 32 pixels.")

    def build(band, variant, family, inverted=False):
        cycles = BAND_CYCLES_ACROSS_WIDTH[band]
        period = width / cycles
        aspect_x, aspect_y = VARIANT_ASPECTS[variant]
        grid_width = max(3, round(width / max(4, period * aspect_x)))
        grid_height = max(3, round(height / max(4, period * aspect_y)))
        if family == "smooth":
            grid_width = max(3, round(width / max(4, period * aspect_x)))
            grid_height = max(3, round(height / max(4, period * aspect_y)))
            pattern_seed = int(seed + 1009 * band + 37 * variant)
            rng = np.random.default_rng(pattern_seed)
            knots = rng.standard_normal((grid_height, grid_width)).astype(np.float32)
            field = cv2.resize(knots, (width, height), interpolation=cv2.INTER_CUBIC)
            low, high = np.quantile(field, (0.02, 0.98))
            if high <= low:
                raise ValueError("The generated texture has no contrast.")
            image = np.clip(128 + 80 * (field - (high + low) / 2) / ((high - low) / 2),
                            48, 208).astype(np.uint8)
            name = f"band-{band + 1:02d}-texture-{variant + 1:02d}"
            record = {
                "id": name,
                "family": "smooth",
                "band": band + 1,
                "variant": variant + 1,
                "cyclesAcrossWidth": cycles,
                "approximatePeriodPx": period,
                "gridSize": [grid_width, grid_height],
                "seed": pattern_seed,
                "inverted": False,
            }
            if inverted:
                record = dict(record, id=name + "-inverted", inverted=True)
                image = 255 - image
            return record, image
        if family == "sharp":
            sharp_seed = int(seed + 500003 + 1009 * band + 37 * variant)
            sharp_rng = np.random.default_rng(sharp_seed)
            sharp_knots = sharp_rng.standard_normal((grid_height, grid_width)).astype(np.float32)
            sharp_field = cv2.resize(sharp_knots, (width, height), interpolation=cv2.INTER_CUBIC)
            sharp_image = np.where(sharp_field >= np.median(sharp_field), 240, 16).astype(np.uint8)
            return ({"id":f"band-{band + 1:02d}-sharp-{variant + 1:02d}",
                     "family":"sharp", "band":band + 1, "variant":variant + 1,
                     "cyclesAcrossWidth":cycles, "approximatePeriodPx":period,
                     "gridSize":[grid_width,grid_height], "seed":sharp_seed,
                     "inverted":False, "codeLevels":[16,240]}, sharp_image)
        raise ValueError(f"Unknown monitor texture family: {family}")

    if coarse_to_fine:
        specs = [(band, variant, "smooth", False)
                 for band in range(len(BAND_CYCLES_ACROSS_WIDTH))
                 for variant in range(len(VARIANT_ASPECTS))]
        specs += [(band, 0, "smooth", True) for band in INVERTED_BANDS]
        specs += [(band, variant, "sharp", False) for band in SHARP_BANDS
                  for variant in range(len(VARIANT_ASPECTS))]
    else:
        specs = []
        for band in range(len(BAND_CYCLES_ACROSS_WIDTH)):
            for variant in range(len(VARIANT_ASPECTS)):
                specs.append((band, variant, "smooth", False))
                if variant == 0 and band in INVERTED_BANDS:
                    specs.append((band, variant, "smooth", True))
                if band in SHARP_BANDS:
                    specs.append((band, variant, "sharp", False))
    for band, variant, family, inverted in specs:
        yield build(band, variant, family, inverted)


def boundary_alignment_patterns(size: tuple[int, int]):
    """Yield known full-field and color-coded perimeter targets.

    Black/white captures reveal the emissive panel footprint by temporal
    contrast against static bezel and room illumination. The RGB perimeter
    labels each side with a distinct luma/chroma signature, making edge
    orientation and partial occlusion easier to diagnose.
    """
    width, height = map(int, size)
    if width < 64 or height < 32:
        raise ValueError("The monitor target must be at least 64 by 32 pixels.")
    black = np.full((height, width, 3), 16, dtype=np.uint8)
    white = np.full((height, width, 3), 240, dtype=np.uint8)
    perimeter = np.full((height, width, 3), 128, dtype=np.uint8)
    border_x = max(2, round(width * 0.012))
    border_y = max(2, round(height * 0.025))
    # OpenCV BGR order: top red, right green, bottom blue, left white.
    perimeter[:border_y, :] = (24, 24, 240)
    perimeter[:, -border_x:] = (24, 240, 24)
    perimeter[-border_y:, :] = (240, 24, 24)
    perimeter[:, :border_x] = (240, 240, 240)
    specs = (
        ("boundary-black-field", black, "black-field"),
        ("boundary-white-field", white, "white-field"),
        ("boundary-rgb-perimeter", perimeter, "color-coded-perimeter"),
    )
    for variant, (name, image, kind) in enumerate(specs, start=1):
        yield ({"id": name, "family": "boundary", "stage": "screen-boundary",
                "band": 0, "variant": variant, "boundaryPattern": kind,
                "codeLevels": [16, 240], "inverted": False}, image)


def write_pattern_set(output_dir: Path, size: tuple[int, int], seed: int = 20261203):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for record, image in alignment_patterns(size, seed):
        path = output_dir / f"{record['id']}.png"
        if not cv2.imwrite(str(path), image):
            raise OSError(f"Could not write monitor pattern {path}")
        records.append(dict(record, path=path.name,
                            sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    manifest = {
        "schema": "monitor-alignment-patterns/v1",
        "displayPixels": list(map(int, size)),
        "pixelFormat": "uint8-grayscale-code",
        "seed": int(seed),
        "patterns": records,
    }
    (output_dir / "patterns.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--seed", type=int, default=20261203)
    args = parser.parse_args()
    manifest = write_pattern_set(args.output, (args.width, args.height), args.seed)
    print(json.dumps({"output": str(args.output.resolve()),
                      "patterns": len(manifest["patterns"]),
                      "bands": len(BAND_CYCLES_ACROSS_WIDTH)}))


if __name__ == "__main__":
    main()
