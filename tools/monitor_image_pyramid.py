"""Dataset resampling helpers for coarse-to-fine monitor alignment."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np


def scaled_camera_parameters(parameters, scale_x, scale_y):
    """Scale fx/fy/cx/cy using OpenCV's pixel-center resize convention."""
    fx, fy, cx, cy = map(float, parameters)
    return [fx * scale_x, fy * scale_y,
            (cx + 0.5) * scale_x - 0.5,
            (cy + 0.5) * scale_y - 0.5]


def _resize_gray(image, size, interpolation=cv2.INTER_AREA):
    return cv2.resize(np.asarray(image), tuple(map(int, size)), interpolation=interpolation)


def build_pyramid_dataset(source_dir: Path, output_dir: Path, factor: int):
    """Create an antialiased lower-resolution copy with consistent intrinsics."""
    source_dir, output_dir = Path(source_dir).resolve(), Path(output_dir).resolve()
    if isinstance(factor, bool) or int(factor) != factor or factor < 2:
        raise ValueError("A pyramid dataset factor must be an integer of at least two.")
    factor = int(factor)
    source = json.loads((source_dir / "dataset.json").read_text())
    original_width, original_height = map(int, source["camera"]["imageSize"])
    width = max(1, int(round(original_width / factor)))
    height = max(1, int(round(original_height / factor)))
    scale_x, scale_y = width / original_width, height / original_height
    output_dir.mkdir(parents=True, exist_ok=True)
    bursts_dir, masks_dir = output_dir / "bursts", output_dir / "masks"
    bursts_dir.mkdir(exist_ok=True)
    masks_dir.mkdir(exist_ok=True)
    manifest = json.loads(json.dumps(source))
    manifest["camera"]["imageSize"] = [width, height]
    matrix = np.asarray(source["camera"]["cameraMatrix"], dtype=np.float64).copy()
    matrix[0, 0] *= scale_x
    matrix[1, 1] *= scale_y
    matrix[0, 2] = (matrix[0, 2] + 0.5) * scale_x - 0.5
    matrix[1, 2] = (matrix[1, 2] + 0.5) * scale_y - 0.5
    manifest["camera"]["cameraMatrix"] = matrix.tolist()
    if "initialCameraMatrix" in manifest["camera"]:
        initial = np.asarray(manifest["camera"]["initialCameraMatrix"], dtype=np.float64).copy()
        initial[0, 0] *= scale_x
        initial[1, 1] *= scale_y
        initial[0, 2] = (initial[0, 2] + 0.5) * scale_x - 0.5
        initial[1, 2] = (initial[1, 2] + 0.5) * scale_y - 0.5
        manifest["camera"]["initialCameraMatrix"] = initial.tolist()
    image_formation = manifest["imageFormation"]
    original_sigma = float(image_formation["sigmaPx"])
    # INTER_AREA contributes the variance of a box reconstruction filter.
    filter_variance = ((1.0 - scale_x ** 2) +
                       (1.0 - scale_y ** 2)) / 24.0
    image_formation["sigmaPx"] = float(np.sqrt(
        original_sigma ** 2 * scale_x * scale_y + filter_variance))
    image_formation["pyramidFactor"] = factor
    image_formation["pyramidSourceSize"] = [original_width, original_height]
    source_to_level = {}
    for index, row in enumerate(manifest["captures"]):
        original_row = source["captures"][index]
        target_path = (source_dir / original_row["targetPath"]).resolve()
        row["targetPath"] = str(target_path)
        source_burst = source_dir / original_row["burstPath"]
        with np.load(source_burst) as archive:
            arrays = {key: archive[key] for key in archive.files}
        if "frames" in arrays:
            arrays["frames"] = np.stack([
                _resize_gray(frame, (width, height), cv2.INTER_AREA)
                for frame in arrays["frames"]]).astype(arrays["frames"].dtype)
        if "robustMean" in arrays:
            arrays["robustMean"] = _resize_gray(
                arrays["robustMean"], (width, height), cv2.INTER_AREA).astype(np.float32)
        burst_name = f"capture-{index:05d}.npz"
        np.savez_compressed(bursts_dir / burst_name, **arrays)
        row["burstPath"] = f"bursts/{burst_name}"
        source_to_level[original_row["scoringMaskPath"]] = None
        for field in ("scoringMaskPath", "observedScreenMaskPath"):
            relative = original_row.get(field)
            if not relative:
                continue
            if relative not in source_to_level or source_to_level[relative] is None:
                input_mask = cv2.imread(str(source_dir / relative), cv2.IMREAD_GRAYSCALE)
                if input_mask is None:
                    raise FileNotFoundError(f"Pyramid source mask is missing: {relative}")
                resized = _resize_gray(input_mask, (width, height), cv2.INTER_NEAREST)
                filename = f"{field.removesuffix('Path')}-{len(source_to_level):05d}.png"
                path = masks_dir / filename
                if not cv2.imwrite(str(path), resized):
                    raise OSError(f"Could not write pyramid mask: {path}")
                source_to_level[relative] = f"masks/{filename}"
            row[field] = source_to_level[relative]
    manifest["imagePyramid"] = {"factor": factor, "scaleX": scale_x,
                                 "scaleY": scale_y,
                                 "sourceDataset": str(source_dir)}
    (output_dir / "dataset.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest
