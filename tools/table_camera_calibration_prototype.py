#!/usr/bin/env python3
"""Research prototype for gravity-constrained camera-to-table calibration.

The script has two deliberately separate jobs:

1. Reconstruct a shared camera and relative camera poses with COLMAP/pycolmap.
2. Align an official ITTF table model to that reconstruction and export the
   resulting camera-to-table extrinsics for every view.

An optional independent single-image stress test receives image evidence plus
the reconstructed gravity direction, but never the SfM translation or yaw.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pycolmap
from scipy.optimize import differential_evolution, minimize

try:
    from numba import njit
except ImportError:  # Keep the prototype runnable without the optional accelerator.
    njit = None


# ITTF 2026 Laws 2.1 and 2.2; metres.
TABLE_LENGTH = 2.74
TABLE_WIDTH = 1.525
TABLE_HEIGHT = 0.76
SIDE_END_LINE_WIDTH = 0.020
CENTRE_LINE_WIDTH = 0.003
NET_HEIGHT = 0.1525
NET_POST_OUTSIDE = 0.1525
# The current ITTF net equipment specification permits 12--15 mm top tape.
NET_TAPE_HEIGHT = 0.015
MAX_NET_SAG = 0.010


@dataclass
class CameraRecord:
    name: str
    rotation: np.ndarray  # world -> camera
    translation: np.ndarray
    center: np.ndarray


@dataclass
class PlaneFrame:
    origin: np.ndarray
    normal: np.ndarray
    axis_u: np.ndarray
    axis_v: np.ndarray
    offset: float


@dataclass
class TableFrame:
    center: np.ndarray
    axis_x: np.ndarray
    axis_y: np.ndarray
    axis_z: np.ndarray
    world_units_per_metre: float


@dataclass
class FeatureMaps:
    name: str
    image_path: Path
    scale: float
    width: int
    height: int
    gray: np.ndarray
    gradient: np.ndarray
    gradient_x: np.ndarray
    gradient_y: np.ndarray
    table_probability: np.ndarray
    surface_clear: np.ndarray
    rgb: np.ndarray
    sampling_mode: str = "bilinear"
    stripe_offset_count: int = 5
    stripe_sample_stride: int = 1
    valid_mask: np.ndarray | None = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path, help="directory containing the JPG images")
    parser.add_argument("output", type=Path, help="output directory")
    parser.add_argument("--reuse-sfm", action="store_true", help="reuse output/sfm when present")
    parser.add_argument("--sfm-dir", type=Path, help="optional external COLMAP work directory")
    parser.add_argument("--max-image-size", type=int, default=1800, help="COLMAP SIFT extraction size")
    parser.add_argument("--map-width", type=int, default=1632, help="finest direct-score image width")
    parser.add_argument(
        "--camera-params",
        help="fixed OPENCV intrinsics fx,fy,cx,cy,k1,k2,p1,p2; otherwise SfM refines them",
    )
    parser.add_argument("--global-views", type=int, default=20, help="views used for table/SfM alignment")
    parser.add_argument("--per-image-maxiter", type=int, default=18, help="coarse DE iterations per image")
    parser.add_argument(
        "--evaluate-independent",
        action="store_true",
        help="also run the experimental image+gravity-only global pose search",
    )
    parser.add_argument("--limit", type=int, default=0, help="debug: solve only the first N images")
    return parser.parse_args()


def json_value(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value).__name__)


def run_sfm(images: Path, sfm_dir: Path, max_image_size: int, reuse: bool, fixed_camera_params: str | None) -> pycolmap.Reconstruction:
    model_dir = sfm_dir / "sparse" / "0"
    database = sfm_dir / "database.db"
    if reuse and model_dir.exists():
        return pycolmap.Reconstruction(model_dir)
    if sfm_dir.exists() and any(sfm_dir.iterdir()):
        raise RuntimeError(
            f"SfM directory is not empty: {sfm_dir}. Use --reuse-sfm or choose an empty directory."
        )
    (sfm_dir / "sparse").mkdir(parents=True)

    # Samsung's processed 0.5x JPEG is well represented by the OpenCV radial/
    # tangential model.  A 1050 px prior spans the expected ultra-wide basin;
    # the shared camera is refined by bundle adjustment.
    if fixed_camera_params:
        parsed = [float(value) for value in fixed_camera_params.split(",")]
        if len(parsed) != 8:
            raise ValueError("--camera-params needs fx,fy,cx,cy,k1,k2,p1,p2")
        camera_parameter_text = ",".join(str(value) for value in parsed)
    else:
        probe = cv2.imread(str(list_images(images)[0]), cv2.IMREAD_GRAYSCALE)
        if probe is None:
            raise RuntimeError("cannot decode the first image to initialize intrinsics")
        height, width = probe.shape
        initial_focal = 0.33 * width
        camera_parameter_text = f"{initial_focal},{initial_focal},{width / 2},{height / 2},0,0,0,0"
    reader = pycolmap.ImageReaderOptions(camera_model="OPENCV", camera_params=camera_parameter_text)
    extraction = pycolmap.FeatureExtractionOptions(
        max_image_size=max_image_size,
        num_threads=-1,
        use_gpu=False,
    )
    pycolmap.extract_features(
        database,
        images,
        camera_mode=pycolmap.CameraMode.SINGLE,
        reader_options=reader,
        extraction_options=extraction,
        device=pycolmap.Device.cpu,
    )
    pycolmap.match_exhaustive(
        database,
        matching_options=pycolmap.FeatureMatchingOptions(num_threads=-1, use_gpu=False),
        device=pycolmap.Device.cpu,
    )
    mapper_options = pycolmap.IncrementalPipelineOptions()
    if fixed_camera_params:
        mapper_options.ba_refine_focal_length = False
        mapper_options.ba_refine_extra_params = False
        mapper_options.mapper.abs_pose_refine_focal_length = False
        mapper_options.mapper.abs_pose_refine_extra_params = False
    else:
        # Processed ultra-wide JPEGs need not have their effective principal
        # point at the exact image centre.  Leaving COLMAP's default fixed
        # centre produced a small but coherent table-overlay residual here.
        mapper_options.ba_refine_principal_point = True
    models = pycolmap.incremental_mapping(database, images, sfm_dir / "sparse", options=mapper_options)
    if not models:
        raise RuntimeError("COLMAP did not produce a reconstruction")
    reconstruction = max(models.values(), key=lambda model: model.num_reg_images())
    if reconstruction.num_reg_images() != len(list_images(images)):
        print(
            f"warning: reconstructed {reconstruction.num_reg_images()} of "
            f"{len(list_images(images))} images",
            file=sys.stderr,
        )
    return reconstruction


def list_images(images: Path) -> list[Path]:
    supported = {".jpg", ".jpeg", ".png"}
    return sorted(path for path in images.iterdir() if path.suffix.lower() in supported)


def reconstruction_data(reconstruction: pycolmap.Reconstruction):
    if len(reconstruction.cameras) != 1:
        raise RuntimeError("prototype expects one shared physical camera")
    camera = next(iter(reconstruction.cameras.values()))
    if not camera.is_perspective:
        raise RuntimeError(f"expected a perspective camera, got {camera.model_name}")
    records = {}
    for image in reconstruction.images.values():
        transform = image.cam_from_world()
        records[image.name] = CameraRecord(
            name=image.name,
            rotation=np.asarray(transform.rotation.matrix()),
            translation=np.asarray(transform.translation),
            center=np.asarray(image.projection_center()),
        )
    points = list(reconstruction.points3D.values())
    xyz = np.asarray([point.xyz for point in points])
    colors = np.asarray([point.color for point in points])
    tracks = np.asarray([point.track.length() for point in points])
    errors = np.asarray([point.error for point in points])
    return camera, records, xyz, colors, tracks, errors


def estimate_table_plane(xyz: np.ndarray, tracks: np.ndarray, records: dict[str, CameraRecord]) -> PlaneFrame:
    centers = np.asarray([record.center for record in records.values()])
    _, _, camera_axes = np.linalg.svd(centers - centers.mean(axis=0), full_matrices=False)
    gravity = camera_axes[-1]

    # Pick the gravity sign that places the densest horizontal 3D layer below
    # the median camera.  The tabletop dominates because the books make it the
    # best textured horizontal surface in this capture.
    coordinates = xyz @ gravity
    selected = tracks >= 3
    q_low, q_high = np.percentile(coordinates[selected], [1, 99])
    bin_width = max(0.025, (q_high - q_low) / 320)
    bins = np.arange(q_low, q_high + bin_width, bin_width)
    histogram, edges = np.histogram(coordinates[selected], bins)
    camera_median = float(np.median(centers @ gravity))
    candidates = []
    for index in np.argsort(histogram)[::-1][:20]:
        value = float((edges[index] + edges[index + 1]) / 2)
        count = int(histogram[index])
        if value < camera_median - 0.15:
            candidates.append((count, value, gravity.copy()))
        if -value < -camera_median - 0.15:
            candidates.append((count, -value, -gravity.copy()))
    if not candidates:
        raise RuntimeError("could not find a horizontal point layer below the cameras")
    _, peak, normal = max(candidates, key=lambda item: item[0])
    signed = xyz @ normal
    initial = selected & (np.abs(signed - peak) < max(0.06, bin_width * 2.5))
    layer = xyz[initial]
    origin = np.median(layer, axis=0)
    _, _, basis = np.linalg.svd(layer - origin, full_matrices=False)
    fitted_normal = basis[-1]
    if fitted_normal @ normal < 0:
        fitted_normal *= -1
    offset = -float(fitted_normal @ origin)
    refined = selected & (np.abs(xyz @ fitted_normal + offset) < max(0.045, bin_width * 2))
    origin = np.mean(xyz[refined], axis=0)
    _, _, basis = np.linalg.svd(xyz[refined] - origin, full_matrices=False)
    fitted_normal = basis[-1]
    if fitted_normal @ normal < 0:
        fitted_normal *= -1
    offset = -float(fitted_normal @ origin)
    axis_u = basis[0]
    axis_u -= fitted_normal * (axis_u @ fitted_normal)
    axis_u /= np.linalg.norm(axis_u)
    axis_v = np.cross(fitted_normal, axis_u)
    return PlaneFrame(origin, fitted_normal, axis_u, axis_v, offset)


def load_feature_map(
    path: Path, target_width: int, pre_blur_sigma: float = 0.0
) -> FeatureMaps:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"cannot decode {path}")
    scale = min(1.0, target_width / image.shape[1])
    if scale != 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if pre_blur_sigma > 0:
        image = cv2.GaussianBlur(image, (0, 0), pre_blur_sigma)
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB).astype(np.float32)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    # Local contrast normalization makes scoring insensitive to exposure and
    # table colour while retaining the thin line and tape transitions.
    local = cv2.GaussianBlur(gray, (0, 0), 17)
    normalized = gray - local
    gx = cv2.Scharr(gray, cv2.CV_32F, 1, 0)
    gy = cv2.Scharr(gray, cv2.CV_32F, 0, 1)
    gradient = cv2.magnitude(gx, gy)
    robust = float(np.percentile(gradient, 96)) or 1.0
    gradient = np.clip(gradient / robust, 0, 2)
    gx /= robust
    gy /= robust

    # The laws require a uniformly dark, matt playing surface but do not fix
    # its hue.  Estimate that appearance independently in each image.  The
    # central/lower field is where an aimed table camera sees the playing
    # surface; low-gradient pixels reject lines, books, glare, and net mesh.
    h, w = gray.shape
    roi = np.zeros_like(gray, dtype=bool)
    roi[int(0.46 * h):int(0.88 * h), int(0.10 * w):int(0.90 * w)] = True
    candidates = lab[roi & (gradient < 0.24)]
    if len(candidates) < 500:
        candidates = lab[roi]
    step = max(1, len(candidates) // 18000)
    sample = candidates[::step].astype(np.float32)
    cv2.setRNGSeed(1249)
    _, labels, centres = cv2.kmeans(
        sample,
        5,
        None,
        (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 35, 0.2),
        4,
        cv2.KMEANS_PP_CENTERS,
    )
    counts = np.bincount(labels.ravel(), minlength=len(centres))
    eligible = np.where(
        (counts >= max(60, 0.07 * len(sample)))
        & (centres[:, 0] >= 28)
        & (centres[:, 0] <= 190)
    )[0]
    if not len(eligible):
        eligible = np.asarray([int(np.argmax(counts))])
    # Illumination makes one physical matt surface span several luminance
    # clusters.  Preserve the three most common plausible surface clusters and
    # take their union rather than selecting an unrealistically single colour.
    eligible = eligible[np.argsort(counts[eligible])[-3:]]
    distances = [np.linalg.norm(lab - centres[index], axis=2) for index in eligible]
    table_probability = np.max(
        [np.exp(-0.5 * (distance / 27.0) ** 2) for distance in distances],
        axis=0,
    ).astype(np.float32)
    # Books are an artificial stress-test occluder, not a deployment feature.
    # Exclude textured/non-table islands and a small dilated margin so their
    # printed edges cannot masquerade as regulation markings.
    local_texture = cv2.GaussianBlur(gradient, (0, 0), 3.0)
    clear = ((table_probability > 0.30) & (local_texture < 0.44)).astype(np.uint8)
    clear = cv2.morphologyEx(clear, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    surface_clear = cv2.erode(clear, np.ones((9, 9), np.uint8)).astype(np.float32)
    return FeatureMaps(
        path.name, path, scale, image.shape[1], image.shape[0], normalized,
        gradient, gx, gy, table_probability, surface_clear, rgb,
    )


if njit is not None:
    @njit(cache=True)
    def _bilinear_numba_2d(image, points):
        count = len(points)
        sampled = np.zeros(count, np.float32)
        valid = np.zeros(count, np.bool_)
        height, width = image.shape
        for index in range(count):
            x, y = points[index, 0], points[index, 1]
            if x < 0 or y < 0 or x >= width - 1 or y >= height - 1:
                continue
            x0, y0 = int(np.floor(x)), int(np.floor(y))
            dx, dy = x - x0, y - y0
            a = image[y0, x0]
            b = image[y0, x0 + 1]
            c = image[y0 + 1, x0]
            d = image[y0 + 1, x0 + 1]
            sampled[index] = (
                a * (1 - dx) * (1 - dy)
                + b * dx * (1 - dy)
                + c * (1 - dx) * dy
                + d * dx * dy
            )
            valid[index] = True
        return sampled, valid
else:
    _bilinear_numba_2d = None


def bilinear_numpy(
    image: np.ndarray, points: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    if len(points) == 0:
        return np.empty(0), np.empty(0, dtype=bool)
    h, w = image.shape[:2]
    x, y = points[:, 0], points[:, 1]
    valid = (x >= 0) & (y >= 0) & (x < w - 1) & (y < h - 1)
    result_shape = (len(points),) + image.shape[2:]
    out = np.zeros(result_shape, dtype=np.float32)
    if not np.any(valid):
        return out, valid
    xv, yv = x[valid], y[valid]
    x0, y0 = np.floor(xv).astype(int), np.floor(yv).astype(int)
    dx, dy = xv - x0, yv - y0
    a, b = image[y0, x0], image[y0, x0 + 1]
    c, d = image[y0 + 1, x0], image[y0 + 1, x0 + 1]
    if image.ndim == 3:
        dx, dy = dx[:, None], dy[:, None]
    out[valid] = a * (1 - dx) * (1 - dy) + b * dx * (1 - dy) + c * (1 - dx) * dy + d * dx * dy
    return out, valid


def bilinear(image: np.ndarray, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if _bilinear_numba_2d is not None and image.ndim == 2:
        return _bilinear_numba_2d(image, points)
    return bilinear_numpy(image, points)


def warm_bilinear_sampler():
    """Compile the optional exact sampler once before process workers fork."""
    if _bilinear_numba_2d is not None:
        _bilinear_numba_2d(
            np.zeros((2, 2), np.float32), np.zeros((1, 2), np.float64)
        )


def nearest(image: np.ndarray, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Fast coarse-level sampler; final precision levels retain bilinear."""
    if len(points) == 0:
        return np.empty(0), np.empty(0, dtype=bool)
    h, w = image.shape[:2]
    x = np.rint(points[:, 0]).astype(np.int32)
    y = np.rint(points[:, 1]).astype(np.int32)
    valid = (x >= 0) & (y >= 0) & (x < w) & (y < h)
    result_shape = (len(points),) + image.shape[2:]
    out = np.zeros(result_shape, dtype=np.float32)
    if np.any(valid):
        out[valid] = image[y[valid], x[valid]]
    return out, valid


def opencv_bilinear(
    image: np.ndarray, points: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Fast table-quantized bilinear sampling through OpenCV's C++ remap."""
    if len(points) == 0:
        return np.empty(0), np.empty(0, dtype=bool)
    h, w = image.shape[:2]
    x = points[:, 0].astype(np.float32)
    y = points[:, 1].astype(np.float32)
    valid = (x >= 0) & (y >= 0) & (x < w - 1) & (y < h - 1)
    sampled = cv2.remap(
        image,
        x.reshape(-1, 1),
        y.reshape(-1, 1),
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
    )
    result_shape = (len(points),) + image.shape[2:]
    sampled = np.asarray(sampled, np.float32).reshape(result_shape)
    sampled[~valid] = 0
    return sampled, valid


def triangular_linear(image: np.ndarray, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Continuous three-corner interpolation on a triangulated pixel grid."""
    if len(points) == 0:
        return np.empty(0), np.empty(0, dtype=bool)
    h, w = image.shape[:2]
    x, y = points[:, 0], points[:, 1]
    valid = (x >= 0) & (y >= 0) & (x < w - 1) & (y < h - 1)
    result_shape = (len(points),) + image.shape[2:]
    out = np.zeros(result_shape, dtype=np.float32)
    if not np.any(valid):
        return out, valid
    xv, yv = x[valid], y[valid]
    x0, y0 = np.floor(xv).astype(int), np.floor(yv).astype(int)
    dx, dy = xv - x0, yv - y0
    a, b = image[y0, x0], image[y0, x0 + 1]
    c, d = image[y0 + 1, x0], image[y0 + 1, x0 + 1]
    upper = dx + dy <= 1.0
    if image.ndim == 3:
        dx, dy, upper = dx[:, None], dy[:, None], upper[:, None]
    lower_value = a + (b - a) * dx + (c - a) * dy
    upper_value = d + (c - d) * (1 - dx) + (b - d) * (1 - dy)
    out[valid] = np.where(upper, lower_value, upper_value)
    return out, valid


def project_opencv(points_camera: np.ndarray, camera_params, scale: float = 1.0):
    if isinstance(camera_params, pycolmap.Camera):
        good_depth = points_camera[:, 2] > 1e-5
        uv = np.asarray(camera_params.img_from_cam(points_camera, check_cheirality=False)) * scale
        return uv, good_depth
    fx, fy, cx, cy, k1, k2, p1, p2 = camera_params
    z = points_camera[:, 2]
    good_depth = z > 1e-5
    safe_z = np.where(good_depth, z, 1)
    x, y = points_camera[:, 0] / safe_z, points_camera[:, 1] / safe_z
    r2 = x * x + y * y
    radial = 1 + k1 * r2 + k2 * r2 * r2
    xd = x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)
    yd = y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y
    uv = np.column_stack(((fx * xd + cx) * scale, (fy * yd + cy) * scale))
    return uv, good_depth


def sampled_line(a, b, count=40):
    ratios = np.linspace(0.03, 0.97, count)
    a, b = np.asarray(a, float), np.asarray(b, float)
    return a[None, :] * (1 - ratios[:, None]) + b[None, :] * ratios[:, None]


def model_samples() -> dict[str, np.ndarray]:
    lx, wy = TABLE_LENGTH / 2, TABLE_WIDTH / 2
    line = SIDE_END_LINE_WIDTH
    groups: dict[str, list[np.ndarray]] = {
        "border_edge": [], "border_white": [], "border_inner": [],
        "centre_edge": [], "centre_white": [], "centre_inner": [],
        "net_edge": [], "net_white": [], "net_below": [],
        "middle_edge": [], "middle_clear": [],
        "interior": [],
    }
    # End lines x = +/- lx.  White band is wholly inside the playing surface.
    for side in (-1, 1):
        x_outer = side * lx
        x_inner = side * (lx - line)
        groups["border_edge"] += [sampled_line([x_outer, -wy, 0], [x_outer, wy, 0], 44), sampled_line([x_inner, -wy, 0], [x_inner, wy, 0], 44)]
        groups["border_white"].append(sampled_line([side * (lx - line / 2), -wy + line, 0], [side * (lx - line / 2), wy - line, 0], 44))
        groups["border_inner"].append(sampled_line([side * (lx - 0.055), -wy + 0.05, 0], [side * (lx - 0.055), wy - 0.05, 0], 44))
    for side in (-1, 1):
        y_outer = side * wy
        y_inner = side * (wy - line)
        groups["border_edge"] += [sampled_line([-lx, y_outer, 0], [lx, y_outer, 0], 56), sampled_line([-lx, y_inner, 0], [lx, y_inner, 0], 56)]
        groups["border_white"].append(sampled_line([-lx + line, side * (wy - line / 2), 0], [lx - line, side * (wy - line / 2), 0], 56))
        groups["border_inner"].append(sampled_line([-lx + 0.05, side * (wy - 0.055), 0], [lx - 0.05, side * (wy - 0.055), 0], 56))
    # Doubles centre line, parallel with the side lines.
    groups["centre_edge"] += [sampled_line([-lx, -CENTRE_LINE_WIDTH / 2, 0], [lx, -CENTRE_LINE_WIDTH / 2, 0], 52), sampled_line([-lx, CENTRE_LINE_WIDTH / 2, 0], [lx, CENTRE_LINE_WIDTH / 2, 0], 52)]
    groups["centre_white"].append(sampled_line([-lx, 0, 0], [lx, 0, 0], 52))
    groups["centre_inner"] += [sampled_line([-lx, -0.025, 0], [lx, -0.025, 0], 52), sampled_line([-lx, 0.025, 0], [lx, 0.025, 0], 52)]
    # Most folding tables expose the join between their two movable halves at
    # the net plane.  It is not a painted ITTF line, so use it only as a dark
    # surface edge with clear-table support on both sides.
    groups["middle_edge"].append(sampled_line([0, -wy, 0], [0, wy, 0], 52))
    groups["middle_clear"] += [
        sampled_line([-0.035, -wy, 0], [-0.035, wy, 0], 52),
        sampled_line([0.035, -wy, 0], [0.035, wy, 0], 52),
    ]
    net_extent = wy + NET_POST_OUTSIDE
    groups["net_edge"] += [sampled_line([0, -net_extent, NET_HEIGHT], [0, net_extent, NET_HEIGHT], 52), sampled_line([0, -net_extent, NET_HEIGHT - NET_TAPE_HEIGHT], [0, net_extent, NET_HEIGHT - NET_TAPE_HEIGHT], 52)]
    groups["net_white"].append(sampled_line([0, -net_extent, NET_HEIGHT - NET_TAPE_HEIGHT / 2], [0, net_extent, NET_HEIGHT - NET_TAPE_HEIGHT / 2], 52))
    groups["net_below"].append(sampled_line([0, -net_extent, NET_HEIGHT - 0.035], [0, net_extent, NET_HEIGHT - 0.035], 52))
    xs, ys = np.meshgrid(np.linspace(-1.15, 1.15, 8), np.linspace(-0.58, 0.58, 5))
    groups["interior"].append(np.column_stack((xs.ravel(), ys.ravel(), np.zeros(xs.size))))
    return {name: np.concatenate(parts) for name, parts in groups.items()}


SAMPLES = model_samples()


def table_points_to_world(points: np.ndarray, frame: TableFrame) -> np.ndarray:
    basis = np.column_stack((frame.axis_x, frame.axis_y, frame.axis_z))
    return frame.center + frame.world_units_per_metre * (points @ basis.T)


def score_projected_groups(projected: dict[str, np.ndarray], fmap: FeatureMaps) -> tuple[float, dict[str, float]]:
    sampler = {
        "nearest": nearest,
        "linear": triangular_linear,
        "opencv_bilinear": opencv_bilinear,
    }.get(fmap.sampling_mode, bilinear)
    sample = sampler
    if fmap.valid_mask is not None:
        def sample(image, points):
            values, valid = sampler(image, points)
            support, supported = sampler(fmap.valid_mask, points)
            return values, valid & supported & (support > .999)
    values = {}
    valid_masks = {}
    for name, uv in projected.items():
        # Net geometry is still projected for overlays and edge-distance KPIs,
        # but the current surface-only objective deliberately does not use it.
        # Avoid its expensive stripe filtering on every optimizer evaluation.
        if name.startswith("net_"):
            continue
        if name.endswith("edge"):
            sampled_x, valid_x = sample(fmap.gradient_x, uv)
            sampled_y, valid_y = sample(fmap.gradient_y, uv)
            tangent = np.gradient(uv, axis=0)
            tangent /= np.maximum(1e-6, np.linalg.norm(tangent, axis=1, keepdims=True))
            sampled = np.abs(sampled_x * (-tangent[:, 1]) + sampled_y * tangent[:, 0])
            valid = valid_x & valid_y
        elif name == "interior":
            sampled, valid = sample(fmap.table_probability, uv)
        else:
            sampled, valid = sample(fmap.gray, uv)
        values[name] = sampled
        valid_masks[name] = valid
    border_total = len(SAMPLES["border_white"])
    visible = int(np.sum(valid_masks["border_white"])) / border_total
    if visible < 0.34:
        return -2.0 + visible, {"visible": visible}

    def robust_mean(array, low=0.12, high=0.18):
        if len(array) < 6:
            return 0.0
        ordered = np.sort(np.asarray(array).ravel())
        start = int(len(ordered) * low)
        stop = max(start + 1, int(len(ordered) * (1 - high)))
        return float(np.mean(ordered[start:stop]))

    def stripe_kernel(outer_uv, inner_uv, centre_uv, inner_dark_uv, outer_dark_uv=None):
        """Score a bright stripe using its pose-predicted image thickness.

        A generic edge score is easily attracted to books, the table apron, or
        room structure.  A regulation line instead has two transitions with a
        known metric separation: dark-to-light at the first edge and
        light-to-dark at the second.  Sampling along the projected vector
        between those edges makes this a perspective-aware matched filter.
        """
        stride = max(1, fmap.stripe_sample_stride)
        outer_uv = outer_uv[::stride]
        inner_uv = inner_uv[::stride]
        centre_uv = centre_uv[::stride]
        inner_dark_uv = inner_dark_uv[::stride]
        if outer_dark_uv is not None:
            outer_dark_uv = outer_dark_uv[::stride]
        delta = inner_uv - outer_uv
        width = np.linalg.norm(delta, axis=1)
        normal = delta / np.maximum(width[:, None], 1e-6)
        if outer_dark_uv is None:
            outer_dark_uv = outer_uv - 0.80 * delta
        # A small cross-stripe search gives the optimizer a capture basin even
        # when its current projection is a pixel or two from the line.  Every
        # candidate retains the same predicted edge separation, so the search
        # does not relax the metric-width constraint.
        candidates = []
        search_step = np.maximum(width, 1.0)
        multipliers = np.asarray(
            (-1.5, 0.0, 1.5)
            if fmap.stripe_offset_count == 3
            else (-1.5, -0.75, 0.0, 0.75, 1.5),
            float,
        )
        shifts = multipliers[:, None, None] * search_step[None, :, None] * normal[None, :, :]
        sample_shape = shifts.shape[:2]

        def sample_offsets(image, points):
            sampled, valid = sample(
                image, (points[None, :, :] + shifts).reshape(-1, 2)
            )
            return sampled.reshape(sample_shape), valid.reshape(sample_shape)

        # Batch all five capture-basin offsets.  The old implementation made
        # forty tiny bilinear calls per physical stripe; batching performs the
        # identical samples in eight calls and removes millions of Python and
        # temporary-array operations over a full optimization.
        gx_outer, valid_gxo = sample_offsets(fmap.gradient_x, outer_uv)
        gy_outer, valid_gyo = sample_offsets(fmap.gradient_y, outer_uv)
        gx_inner, valid_gxi = sample_offsets(fmap.gradient_x, inner_uv)
        gy_inner, valid_gyi = sample_offsets(fmap.gradient_y, inner_uv)
        white, valid_white = sample_offsets(fmap.gray, centre_uv)
        outer_dark, valid_outer = sample_offsets(fmap.gray, outer_dark_uv)
        inner_dark, valid_inner = sample_offsets(fmap.gray, inner_dark_uv)
        # The eroded clear-surface mask excludes a wide margin around every
        # gradient, including the stripe being measured. Sampling it only a
        # few pixels inside that stripe can invalidate an otherwise exact fit.
        # Test table appearance at the dark flank instead; continuity and
        # paired polarity still reject unrelated isolated object edges.
        inner_table, valid_clear = sample_offsets(fmap.table_probability, inner_dark_uv)

        first_transition = gx_outer * normal[None, :, 0] + gy_outer * normal[None, :, 1]
        second_transition = -(
            gx_inner * normal[None, :, 0] + gy_inner * normal[None, :, 1]
        )
        paired_edges = np.sqrt(
            np.clip(first_transition, 0, 2.5) * np.clip(second_transition, 0, 2.5)
        )
        profiles = (2 * white - outer_dark - inner_dark) / 36.0
        valid_offsets = (
            valid_gxo & valid_gyo & valid_gxi & valid_gyi
            & valid_white & valid_outer & valid_inner & valid_clear
            & (inner_table > 0.30) & (width[None, :] >= 0.18)
        )
        for offset_index in range(len(multipliers)):
            paired_edge = paired_edges[offset_index]
            profile = profiles[offset_index]
            valid = valid_offsets[offset_index]
            quality = 0.55 * paired_edge + 0.45 * np.clip(profile, -0.5, 2.0)
            # One offset is selected for the whole physical stripe.  Selecting
            # independently at every sample would let a projected side wander
            # between unrelated book and logo edges, defeating the continuity
            # that makes a regulation marking distinctive.
            aggregate = robust_mean(quality[valid], 0.14, 0.20)
            candidates.append((aggregate, paired_edge, profile, valid))
        _, best_paired, best_profile, best_valid = max(candidates, key=lambda item: item[0])
        return best_paired, best_profile, width, best_valid

    border_edge_counts = (88, 88, 112, 112)
    border_band_counts = (44, 44, 56, 56)

    def slices(counts):
        result = []
        start = 0
        for count in counts:
            result.append(slice(start, start + count))
            start += count
        return result

    side_scores = []
    side_edge_scores = []
    side_contrasts = []
    side_paired_scores = []
    side_stripe_scores = []
    side_widths = []
    for edge_slice, band_slice in zip(slices(border_edge_counts), slices(border_band_counts)):
        white_valid = valid_masks["border_white"][band_slice]
        if np.mean(white_valid) < 0.24:
            continue
        edge_valid = valid_masks["border_edge"][edge_slice]
        side_edge = robust_mean(values["border_edge"][edge_slice][edge_valid], 0.12, 0.18)
        edge_uv = projected["border_edge"][edge_slice]
        sample_count = len(projected["border_white"][band_slice])
        paired_edge, stripe_profile, stripe_width, stripe_valid = stripe_kernel(
            edge_uv[:sample_count],
            edge_uv[sample_count:sample_count * 2],
            projected["border_white"][band_slice],
            projected["border_inner"][band_slice],
        )
        side_paired = robust_mean(paired_edge[stripe_valid], 0.14, 0.20)
        side_stripe = robust_mean(stripe_profile[stripe_valid], 0.14, 0.20)
        paired = white_valid & valid_masks["border_inner"][band_slice]
        side_contrast = robust_mean(
            (values["border_white"][band_slice][paired] - values["border_inner"][band_slice][paired]) / 30.0,
            0.16,
            0.20,
        )
        side_edge_scores.append(side_edge)
        side_contrasts.append(side_contrast)
        side_paired_scores.append(side_paired)
        side_stripe_scores.append(side_stripe)
        side_widths.extend(stripe_width[stripe_valid])
        side_scores.append(
            0.46 * side_paired
            + 0.34 * float(np.clip(side_stripe, -0.35, 1.5))
            + 0.14 * side_edge
            + 0.06 * float(np.clip(side_contrast, -0.25, 1.0))
        )
    if len(side_scores) < 2:
        return -1.5 + 0.1 * len(side_scores), {"visible": visible, "supported_sides": len(side_scores)}
    border_edge = float(np.mean(side_edge_scores))
    border_paired_edge = float(np.mean(side_paired_scores))
    border_stripe = float(np.mean(side_stripe_scores))
    border_projected_width = float(np.median(side_widths)) if side_widths else 0.0
    centre_edge = robust_mean(values["centre_edge"][valid_masks["centre_edge"]], 0.20, 0.30)
    # Local-normalized white bands should be brighter than samples 3.5--5.5 cm
    # inside the table.  Trimming rejects books, glare, clamps, and occlusion.
    border_contrast = float(np.mean(side_contrasts))
    # A pose must explain the table as a connected quadrilateral.  Weighting
    # almost entirely by the mean allowed a few strong sides to hide another
    # side displaced by tens of pixels (for example 092253).
    border_side_mean = float(np.mean(side_scores))
    border_side_min = float(np.min(side_scores))
    border_side_q25 = float(np.percentile(side_scores, 25))
    border_side_median = float(np.median(side_scores))
    conservative_border = 0.82 * border_side_mean + 0.18 * border_side_min
    # Retain this diagnostic for a conditional consistency-recovery pass.  It
    # is deliberately not multiplied into the primary score: doing so fixed
    # 092253 but created worse basins on 092246 and 092350.
    side_balance = float(np.clip(border_side_q25 / max(border_side_mean, 1e-4), 0.08, 1.0))
    border_structure = conservative_border
    centre_n = len(values["centre_white"])
    centre_reference = (values["centre_inner"][:centre_n] + values["centre_inner"][centre_n:centre_n * 2]) / 2
    centre_valid = valid_masks["centre_white"] & valid_masks["centre_inner"][:centre_n] & valid_masks["centre_inner"][centre_n:centre_n * 2]
    centre_contrast = robust_mean((values["centre_white"][centre_valid] - centre_reference[centre_valid]) / 24.0, 0.25, 0.30)
    centre_paired, centre_profile, centre_width, centre_stripe_valid = stripe_kernel(
        projected["centre_edge"][:centre_n],
        projected["centre_edge"][centre_n:centre_n * 2],
        projected["centre_white"],
        projected["centre_inner"][centre_n:centre_n * 2],
        projected["centre_inner"][:centre_n],
    )
    centre_paired_edge = robust_mean(centre_paired[centre_stripe_valid], 0.22, 0.28)
    centre_stripe = robust_mean(centre_profile[centre_stripe_valid], 0.22, 0.28)
    centre_projected_width = float(np.median(centre_width[centre_stripe_valid])) if np.any(centre_stripe_valid) else 0.0
    middle_n = len(projected["middle_edge"])
    middle_clear_a, middle_valid_a = sample(fmap.surface_clear, projected["middle_clear"][:middle_n])
    middle_clear_b, middle_valid_b = sample(fmap.surface_clear, projected["middle_clear"][middle_n:middle_n * 2])
    middle_valid = (
        valid_masks["middle_edge"] & middle_valid_a & middle_valid_b
        & (middle_clear_a > 0.5) & (middle_clear_b > 0.5)
    )
    middle_edge = robust_mean(values["middle_edge"][middle_valid], 0.18, 0.24)
    interior_probability = robust_mean(values["interior"][valid_masks["interior"]], 0.34, 0.04)

    # Reject degenerate small/off-screen solutions.  Convex-hull area remains
    # useful even when one or two physical corners fall outside the frame.
    border_uv = projected["border_white"][valid_masks["border_white"]].astype(np.float32)
    if len(border_uv) >= 4:
        projected_area = cv2.contourArea(cv2.convexHull(border_uv)) / (fmap.width * fmap.height)
    else:
        projected_area = 0.0
    area_factor = float(np.clip(projected_area / 0.08, 0, 1) * np.clip((1.45 - projected_area) / 0.25, 0, 1))
    # Blend the original conservative table-wide objective with the newer
    # occlusion-aware seam objective.  A single high-contrast parallel edge can
    # otherwise overwhelm the perimeter evidence (notably in 092350), while a
    # clear seam remains valuable on book-heavy frames such as 092234/092304.
    score = (
        0.565 * border_structure
        + 0.06 * centre_paired_edge
        + 0.05 * np.clip(centre_stripe, -0.5, 1.5)
        + 0.02 * centre_edge
        + 0.075 * middle_edge
        # A candidate seam that crosses books or leaves the estimated playing
        # surface is often a net/apron edge masquerading as the table join.
        # Reward clear-table support explicitly instead of allowing one strong
        # gradient to dominate this otherwise weak translation constraint.
        + 0.06 * float(np.mean(middle_valid))
        + 0.17 * interior_probability
    )
    # A tiny visibility preference prevents a small off-frame fragment from
    # beating a correctly projected, well-supported table.
    score += 0.025 * min(1.0, visible / 0.62)
    visibility_factor = float(np.clip((visible - 0.30) / 0.32, 0, 1))
    score *= (0.30 + 0.70 * area_factor) * (0.25 + 0.75 * visibility_factor)
    return score, {
        "visible": visible,
        "supported_sides": len(side_scores),
        "projected_area": projected_area,
        "border_edge": border_edge,
        "border_contrast": border_contrast,
        "border_paired_edge": border_paired_edge,
        "border_stripe_response": border_stripe,
        "border_projected_width_px": border_projected_width,
        "border_structure": border_structure,
        "border_side_mean": border_side_mean,
        "border_side_min": border_side_min,
        "border_side_q25": border_side_q25,
        "border_side_median": border_side_median,
        "border_side_spread": border_side_mean - border_side_min,
        "border_side_balance": side_balance,
        "centre_edge": centre_edge,
        "centre_paired_edge": centre_paired_edge,
        "centre_stripe_response": centre_stripe,
        "centre_projected_width_px": centre_projected_width,
        "net_edge": 0.0,
        "net_paired_edge": 0.0,
        "net_stripe_response": 0.0,
        "net_projected_width_px": 0.0,
        "middle_edge": middle_edge,
        "middle_clear_fraction": float(np.mean(middle_valid)),
        "interior_probability": interior_probability,
    }


def sagged_points(name: str, points: np.ndarray, net_sag: float) -> np.ndarray:
    if not name.startswith("net_") or net_sag <= 0:
        return points
    adjusted = points.copy()
    net_extent = TABLE_WIDTH / 2 + NET_POST_OUTSIDE
    # A shallow symmetric parabola is a sufficient nuisance model at this
    # scale: zero displacement at the posts and the fitted maximum at centre.
    profile = np.clip(1.0 - (adjusted[:, 1] / net_extent) ** 2, 0, 1)
    adjusted[:, 2] -= net_sag * profile
    return adjusted


def project_world_groups(frame: TableFrame, record: CameraRecord, camera_params: np.ndarray, fmap: FeatureMaps, net_sag: float = 0.0):
    projected = {}
    for name, points in SAMPLES.items():
        world = table_points_to_world(sagged_points(name, points, net_sag), frame)
        camera_points = world @ record.rotation.T + record.translation
        uv, depth = project_opencv(camera_points, camera_params, fmap.scale)
        uv[~depth] = -1e6
        projected[name] = uv
    return projected


def initial_table_center(plane: PlaneFrame, records: dict[str, CameraRecord]) -> np.ndarray:
    intersections = []
    for record in records.values():
        forward_world = record.rotation.T @ np.array([0.0, 0.0, 1.0])
        denominator = plane.normal @ forward_world
        if abs(denominator) < 1e-5:
            continue
        distance = -(plane.normal @ record.center + plane.offset) / denominator
        if distance > 0:
            intersections.append(record.center + distance * forward_world)
    if not intersections:
        return plane.origin.copy()
    center = np.median(np.asarray(intersections), axis=0)
    return center - plane.normal * (plane.normal @ center + plane.offset)


def frame_from_plane_parameters(parameters, plane: PlaneFrame, base_center: np.ndarray) -> TableFrame:
    du, dv, yaw, scale = parameters
    center = base_center + du * plane.axis_u + dv * plane.axis_v
    axis_x = math.cos(yaw) * plane.axis_u + math.sin(yaw) * plane.axis_v
    axis_y = np.cross(plane.normal, axis_x)
    return TableFrame(center, axis_x, axis_y, plane.normal, scale)


def align_table_to_sfm(plane, records, camera_params, maps, workers=1) -> tuple[TableFrame, dict]:
    base_center = initial_table_center(plane, records)

    def objective(parameters):
        frame = frame_from_plane_parameters(parameters, plane, base_center)
        net_sag = 0.0
        scores = []
        for fmap in maps:
            record = records[fmap.name]
            score, info = score_projected_groups(project_world_groups(frame, record, camera_params, fmap, net_sag), fmap)
            if info.get("visible", 0) >= 0.16:
                scores.append(score)
        if len(scores) < max(4, len(maps) // 3):
            return 3.0
        scores.sort()
        trim = max(1, len(scores) // 8)
        return -float(np.mean(scores[trim:-trim] if len(scores) > 2 * trim else scores))

    result = differential_evolution(
        objective,
        bounds=[(-1.8, 1.8), (-1.8, 1.8), (0, math.pi), (0.8, 3.6)],
        seed=1219,
        popsize=14,
        maxiter=34,
        tol=2e-3,
        polish=False,
        workers=workers,
        updating="deferred" if workers != 1 else "immediate",
    )
    refined = minimize(objective, result.x, method="Nelder-Mead", options={"maxiter": 220, "xatol": 2e-4, "fatol": 2e-5})
    frame = frame_from_plane_parameters(refined.x, plane, base_center)
    return frame, {
        "parameters": refined.x,
        "net_sag_m": 0.0,
        "score": -float(refined.fun),
        "coarse_score": -float(result.fun),
        "coarse_evaluations": int(result.nfev),
        "refine_evaluations": int(refined.nfev),
    }


def reference_camera_pose(frame: TableFrame, record: CameraRecord):
    basis = np.column_stack((frame.axis_x, frame.axis_y, frame.axis_z))
    center_table = (basis.T @ (record.center - frame.center)) / frame.world_units_per_metre
    rotation_camera_table = record.rotation @ basis
    return center_table, rotation_camera_table


def gravity_basis(table_up_camera: np.ndarray):
    z = table_up_camera / np.linalg.norm(table_up_camera)
    seed = np.array([1.0, 0.0, 0.0])
    seed -= z * (seed @ z)
    if np.linalg.norm(seed) < 0.2:
        seed = np.array([0.0, 1.0, 0.0])
        seed -= z * (seed @ z)
    e1 = seed / np.linalg.norm(seed)
    e2 = np.cross(z, e1)
    return e1, e2, z


def camera_from_table_parameters(parameters, table_up_camera):
    cx, cy, height, yaw = parameters
    e1, e2, z = gravity_basis(table_up_camera)
    x = math.cos(yaw) * e1 + math.sin(yaw) * e2
    y = np.cross(z, x)
    rotation = np.column_stack((x, y, z))
    center = np.array([cx, cy, height])
    translation = -rotation @ center
    return rotation, translation, center


def line_quad_pose_hypotheses(fmap, table_up_camera, camera_params, limit=10):
    """Generate gravity-consistent planar PnP poses from paired stripe edges."""
    gray = cv2.cvtColor(fmap.rgb.astype(np.uint8), cv2.COLOR_RGB2GRAY)
    detected = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(gray)[0]
    if detected is None:
        return []

    def sample_map(array, points):
        return bilinear(array, points)[0]

    raw_segments = []
    for line in detected:
        start, end = line[:2], line[2:]
        delta = end - start
        length = float(np.linalg.norm(delta))
        midpoint = (start + end) / 2
        if length < 0.09 * min(fmap.width, fmap.height) or midpoint[1] < 0.18 * fmap.height:
            continue
        tangent = delta / max(length, 1e-6)
        normal = np.array([-tangent[1], tangent[0]])
        samples = start + np.linspace(0.08, 0.92, 18)[:, None] * delta
        gradient = float(np.mean(sample_map(fmap.gradient, samples)))
        side_a = float(np.mean(sample_map(fmap.table_probability, samples + 5 * normal)))
        side_b = float(np.mean(sample_map(fmap.table_probability, samples - 5 * normal)))
        # Long continuous lines dominate; surface evidence on either side keeps
        # wall/window segments from filling the shortlist.
        rank = length * (0.45 + min(1.2, gradient)) * (0.35 + max(side_a, side_b))
        angle = math.atan2(delta[1], delta[0]) % math.pi
        raw_segments.append((rank, line.copy(), angle))
    raw_segments.sort(key=lambda item: item[0], reverse=True)
    raw_segments = raw_segments[:72]

    def angle_difference(a, b):
        difference = abs(a - b) % math.pi
        return min(difference, math.pi - difference)

    # Turn two close, overlapping LSD edges into one stripe centreline.  The
    # 20 mm table markings are normally several pixels wide at this prototype
    # resolution; their two edges must enclose a locally bright band.  This
    # rejects isolated book, apron, wall, and window edges before planar PnP.
    stripe_segments = []
    for first, second in itertools.combinations(raw_segments, 2):
        if angle_difference(first[2], second[2]) > math.radians(9):
            continue
        angle = math.atan2(
            math.sin(2 * first[2]) + math.sin(2 * second[2]),
            math.cos(2 * first[2]) + math.cos(2 * second[2]),
        ) / 2 % math.pi
        tangent = np.array([math.cos(angle), math.sin(angle)])
        normal = np.array([-tangent[1], tangent[0]])
        line_a, line_b = first[1], second[1]
        interval_a = sorted((line_a[:2] @ tangent, line_a[2:] @ tangent))
        interval_b = sorted((line_b[:2] @ tangent, line_b[2:] @ tangent))
        low, high = max(interval_a[0], interval_b[0]), min(interval_a[1], interval_b[1])
        overlap = high - low
        if overlap < 0.065 * min(fmap.width, fmap.height):
            continue
        offset_a = ((line_a[:2] + line_a[2:]) / 2) @ normal
        offset_b = ((line_b[:2] + line_b[2:]) / 2) @ normal
        separation = abs(offset_b - offset_a)
        if not (0.7 <= separation <= 15.0):
            continue
        centre_offset = (offset_a + offset_b) / 2
        ratios = np.linspace(0.08, 0.92, 20)
        along = low + ratios * overlap
        centre_samples = along[:, None] * tangent + centre_offset * normal
        flank_a = centre_samples - 1.15 * separation * normal
        flank_b = centre_samples + 1.15 * separation * normal
        centre_value = sample_map(fmap.gray, centre_samples)
        flank_value_a = sample_map(fmap.gray, flank_a)
        flank_value_b = sample_map(fmap.gray, flank_b)
        profile = float(np.median((2 * centre_value - flank_value_a - flank_value_b) / 32.0))
        if profile < 0.05:
            continue
        edge_a = centre_samples - 0.5 * separation * normal
        edge_b = centre_samples + 0.5 * separation * normal
        gradient_a = sample_map(fmap.gradient_x, edge_a) * normal[0] + sample_map(fmap.gradient_y, edge_a) * normal[1]
        gradient_b = sample_map(fmap.gradient_x, edge_b) * normal[0] + sample_map(fmap.gradient_y, edge_b) * normal[1]
        paired_polarity = float(np.median(np.sqrt(np.clip(-gradient_a * gradient_b, 0, 6))))
        surface = max(
            float(np.mean(sample_map(fmap.table_probability, flank_a))),
            float(np.mean(sample_map(fmap.table_probability, flank_b))),
        )
        centreline = np.concatenate((
            low * tangent + centre_offset * normal,
            high * tangent + centre_offset * normal,
        ))
        rank = overlap * (0.25 + min(profile, 2.0)) * (0.20 + min(paired_polarity, 1.5)) * (0.35 + surface)
        stripe_segments.append((rank, centreline, angle))
    stripe_segments.sort(key=lambda item: item[0], reverse=True)
    # Fall back to generic long lines only if the image does not expose enough
    # resolved 20 mm stripes.  The direct scorer still validates every pose.
    segments = stripe_segments[:32] if len(stripe_segments) >= 4 else raw_segments[:28]
    if len(segments) < 4:
        return []

    def homogeneous_line(line):
        a = np.array([line[0], line[1], 1.0])
        b = np.array([line[2], line[3], 1.0])
        result = np.cross(a, b)
        return result / max(1e-9, np.linalg.norm(result[:2]))

    def intersection(first, second):
        result = np.cross(homogeneous_line(first), homogeneous_line(second))
        return None if abs(result[2]) < 1e-6 else result[:2] / result[2]

    parallel_pairs = []
    for first, second in itertools.combinations(range(len(segments)), 2):
        if angle_difference(segments[first][2], segments[second][2]) > math.radians(24):
            continue
        line = segments[first][1]
        tangent = line[2:] - line[:2]
        tangent /= max(1e-9, np.linalg.norm(tangent))
        normal = np.array([-tangent[1], tangent[0]])
        midpoint_a = (line[:2] + line[2:]) / 2
        other = segments[second][1]
        midpoint_b = (other[:2] + other[2:]) / 2
        separation = abs((midpoint_b - midpoint_a) @ normal)
        if separation < 0.055 * min(fmap.width, fmap.height):
            continue
        rank = segments[first][0] + segments[second][0]
        # Circular mean is adequate because the pair was already gated.
        mean_angle = math.atan2(
            math.sin(2 * segments[first][2]) + math.sin(2 * segments[second][2]),
            math.cos(2 * segments[first][2]) + math.cos(2 * segments[second][2]),
        ) / 2 % math.pi
        parallel_pairs.append((rank, first, second, mean_angle))
    parallel_pairs.sort(reverse=True)
    parallel_pairs = parallel_pairs[:80]

    combinations = []
    for first_index, second_index in itertools.combinations(range(len(parallel_pairs)), 2):
        first = parallel_pairs[first_index]
        second = parallel_pairs[second_index]
        if len({first[1], first[2], second[1], second[2]}) < 4:
            continue
        if angle_difference(first[3], second[3]) < math.radians(28):
            continue
        combinations.append((first[0] + second[0], first, second))
    combinations.sort(reverse=True, key=lambda item: item[0])
    combinations = combinations[:900]

    if isinstance(camera_params, pycolmap.Camera):
        if camera_params.model_name != "OPENCV":
            return []
        pnp_params = np.asarray(camera_params.params)
    else:
        pnp_params = np.asarray(camera_params)
    fx, fy, cx, cy = pnp_params[:4]
    camera_matrix = np.array([
        [fx * fmap.scale, 0, cx * fmap.scale],
        [0, fy * fmap.scale, cy * fmap.scale],
        [0, 0, 1],
    ], dtype=float)
    distortion = np.asarray(pnp_params[4:], dtype=float)
    # Stripe centrelines, rather than the outside table edges, form the quad.
    lx = TABLE_LENGTH / 2 - SIDE_END_LINE_WIDTH / 2
    wy = TABLE_WIDTH / 2 - SIDE_END_LINE_WIDTH / 2
    object_points = np.asarray([
        [-lx, -wy, 0], [lx, -wy, 0], [lx, wy, 0], [-lx, wy, 0],
    ], dtype=np.float32)
    e1, e2, _ = gravity_basis(table_up_camera)
    hypotheses = []
    for _, first, second in combinations:
        a, b = first[1], first[2]
        c, d = second[1], second[2]
        quad = [
            intersection(segments[a][1], segments[c][1]),
            intersection(segments[b][1], segments[c][1]),
            intersection(segments[b][1], segments[d][1]),
            intersection(segments[a][1], segments[d][1]),
        ]
        if any(point is None for point in quad):
            continue
        quad = np.asarray(quad, dtype=np.float32)
        centroid = np.mean(quad, axis=0)
        ordering = np.argsort(np.arctan2(quad[:, 1] - centroid[1], quad[:, 0] - centroid[0]))
        quad = quad[ordering]
        area = abs(cv2.contourArea(quad)) / (fmap.width * fmap.height)
        if area < 0.055 or area > 1.35:
            continue
        if not (-0.15 * fmap.width < centroid[0] < 1.15 * fmap.width and -0.15 * fmap.height < centroid[1] < 1.15 * fmap.height):
            continue
        for permutation in range(8):
            image_points = np.roll(quad if permutation < 4 else quad[::-1], permutation % 4, axis=0)
            solved, rotation_vector, translation_vector = cv2.solvePnP(
                object_points,
                image_points,
                camera_matrix,
                distortion,
                flags=cv2.SOLVEPNP_ITERATIVE,
            )
            if not solved:
                continue
            rotation, _ = cv2.Rodrigues(rotation_vector)
            center = -rotation.T @ translation_vector[:, 0]
            if not (0.12 < center[2] < 2.6 and np.linalg.norm(center) <= 6.0 and abs(center[1]) >= TABLE_WIDTH / 2):
                continue
            gravity_error = math.degrees(math.acos(np.clip(rotation[:, 2] @ table_up_camera, -1, 1)))
            if gravity_error > 13:
                continue
            yaw = math.atan2(rotation[:, 0] @ e2, rotation[:, 0] @ e1) % (2 * math.pi)
            parameters = np.array([center[0], center[1], center[2], yaw])
            hypotheses.append((gravity_error, parameters))
    hypotheses.sort(key=lambda item: item[0])
    distinct = []
    for gravity_error, parameters in hypotheses:
        if any(np.linalg.norm(parameters[:3] - existing[1][:3]) < 0.12 for existing in distinct):
            continue
        distinct.append((gravity_error, parameters))
        if len(distinct) >= limit:
            break
    return [parameters for _, parameters in distinct]


def project_camera_groups(rotation, translation, camera_params, fmap, net_sag=0.0):
    projected = {}
    for name, points in SAMPLES.items():
        camera_points = sagged_points(name, points, net_sag) @ rotation.T + translation
        uv, depth = project_opencv(camera_points, camera_params, fmap.scale)
        uv[~depth] = -1e6
        projected[name] = uv
    return projected


def solve_one_image(fmap, table_up_camera, camera_params, maxiter, seed):
    trajectory_x = np.linspace(-1.25, 1.25, 29)
    trajectory = np.column_stack((
        trajectory_x,
        np.zeros_like(trajectory_x),
        0.18 + 0.62 * np.sin(np.linspace(0, math.pi, len(trajectory_x))),
    ))

    def make_objective(stage_map):
      def objective(parameters):
        rotation, translation, center = camera_from_table_parameters(parameters[:4], table_up_camera)
        net_sag = float(np.clip(parameters[4], 0, MAX_NET_SAG))
        distance = np.linalg.norm(center)
        if distance > 6.0 or abs(center[1]) < TABLE_WIDTH / 2:
            return 3.0 + max(0.0, distance - 6.0) + max(0.0, TABLE_WIDTH / 2 - abs(center[1]))
        center_uv, center_depth = project_opencv(translation[None, :], camera_params, stage_map.scale)
        if not center_depth[0]:
            return 4.0
        nx = center_uv[0, 0] / stage_map.width
        ny = center_uv[0, 1] / stage_map.height
        if not (0.16 <= nx <= 0.84 and 0.18 <= ny <= 0.88):
            outside = max(0.16 - nx, nx - 0.84, 0.18 - ny, ny - 0.88, 0.0)
            return 2.5 + outside
        trajectory_camera = trajectory @ rotation.T + translation
        trajectory_uv, trajectory_depth = project_opencv(trajectory_camera, camera_params, stage_map.scale)
        trajectory_visible = trajectory_depth & (
            (trajectory_uv[:, 0] >= 0) & (trajectory_uv[:, 0] < stage_map.width)
            & (trajectory_uv[:, 1] >= 0) & (trajectory_uv[:, 1] < stage_map.height)
        )
        visibility = float(np.mean(trajectory_visible))
        if visibility < 0.72:
            return 2.0 + (0.72 - visibility)
        score, _ = score_projected_groups(
            project_camera_groups(rotation, translation, camera_params, stage_map, net_sag), stage_map
        )
        # Prefer, but do not force, the optical centre close to table centre.
        centrality = ((nx - 0.5) / 0.34) ** 2 + ((ny - 0.55) / 0.37) ** 2
        return -score + 0.035 * centrality
      return objective

    coarse_map = load_feature_map(fmap.image_path, max(272, fmap.width // 3))
    medium_map = load_feature_map(fmap.image_path, max(coarse_map.width + 1, 2 * fmap.width // 3))
    coarse_objective = make_objective(coarse_map)
    medium_objective = make_objective(medium_map)
    fine_objective = make_objective(fmap)

    coarse_candidates = []
    for side_index, y_bounds in enumerate(((TABLE_WIDTH / 2, 6.0), (-6.0, -TABLE_WIDTH / 2))):
        coarse_candidates.append(differential_evolution(
            coarse_objective,
            bounds=[(-2.3, 2.3), y_bounds, (0.18, 2.35), (0, 2 * math.pi), (0, 0)],
            seed=seed + side_index,
            popsize=10,
            maxiter=maxiter,
            tol=4e-3,
            polish=False,
            updating="immediate",
        ))
    # Keep a geometrically diverse beam from both side-of-table samplers.  A
    # candidate is not discarded merely because its coarse score is second or
    # third best; fine pixels can reverse that ordering.
    ranked_samples = []
    for candidate in coarse_candidates:
        ranked_samples.extend(zip(candidate.population_energies, candidate.population))
    for parameters in line_quad_pose_hypotheses(coarse_map, table_up_camera, camera_params, limit=12):
        parameters = np.append(parameters, 0.0)
        ranked_samples.append((coarse_objective(parameters), parameters))
    ranked_samples.sort(key=lambda item: item[0])
    starts = []
    for _, parameters in ranked_samples:
        if any(np.linalg.norm(parameters[:3] - existing[:3]) < 0.18 for existing in starts):
            continue
        starts.append(np.asarray(parameters))
        if len(starts) >= 10:
            break
    sampled_parameters = starts[0]
    sampled_rotation, sampled_translation, sampled_center = camera_from_table_parameters(sampled_parameters[:4], table_up_camera)
    sampled_score, sampled_parts = score_projected_groups(
        project_camera_groups(sampled_rotation, sampled_translation, camera_params, fmap, sampled_parameters[4]), fmap
    )

    medium_candidates = [
        minimize(medium_objective, start, method="Nelder-Mead", options={"maxiter": 90, "xatol": 1.5e-3, "fatol": 7e-5})
        for start in starts
    ]
    medium_candidates.sort(key=lambda candidate: candidate.fun)
    fine_starts = []
    for candidate in medium_candidates:
        if any(np.linalg.norm(candidate.x[:3] - existing[:3]) < 0.10 for existing in fine_starts):
            continue
        fine_starts.append(candidate.x)
        if len(fine_starts) >= 5:
            break
    refined_candidates = [
        minimize(fine_objective, start, method="Nelder-Mead", options={"maxiter": 150, "xatol": 5e-4, "fatol": 2e-5})
        for start in fine_starts
    ]
    refined = min(refined_candidates, key=lambda candidate: candidate.fun)
    rotation, translation, center = camera_from_table_parameters(refined.x[:4], table_up_camera)
    score, parts = score_projected_groups(
        project_camera_groups(rotation, translation, camera_params, fmap, refined.x[4]), fmap
    )
    return {
        "parameters": refined.x,
        "rotation": rotation,
        "translation": translation,
        "center": center,
        "score": score,
        "score_parts": parts,
        "net_sag_m": float(refined.x[4]),
        "sampled": {
            "parameters": sampled_parameters,
            "rotation": sampled_rotation,
            "translation": sampled_translation,
            "center": sampled_center,
            "net_sag_m": float(sampled_parameters[4]),
            "score": sampled_score,
            "score_parts": sampled_parts,
        },
        "sampled_candidate_count": len(starts),
        "fine_candidate_count": len(fine_starts),
        "coarse_evaluations": int(sum(candidate.nfev for candidate in coarse_candidates)),
        "refine_evaluations": int(sum(candidate.nfev for candidate in medium_candidates + refined_candidates)),
    }


def refine_sampled_pose(fmap, table_up_camera, camera_params, center, rotation, net_sag):
    """Coarse-to-fine direct refinement around a sampled/SfM candidate."""
    e1, e2, _ = gravity_basis(table_up_camera)
    yaw = math.atan2(rotation[:, 0] @ e2, rotation[:, 0] @ e1)
    start = np.array([center[0], center[1], center[2], yaw], float)
    medium_map = load_feature_map(fmap.image_path, min(816, max(408, fmap.width // 2)))

    lower = np.array([center[0] - 0.18, center[1] - 0.18, max(0.10, center[2] - 0.12), yaw - 0.08])
    upper = np.array([center[0] + 0.18, center[1] + 0.18, min(2.7, center[2] + 0.12), yaw + 0.08])
    bounds = list(zip(lower, upper))

    def objective(parameters, stage_map):
        pose_rotation, translation, _ = camera_from_table_parameters(parameters, table_up_camera)
        score, _ = score_projected_groups(
            project_camera_groups(pose_rotation, translation, camera_params, stage_map, 0.0), stage_map
        )
        return -score

    # Multiple nearby hypotheses protect the direct method from choosing the
    # wrong edge of a stripe or an apron edge in the first coarse iteration.
    perturbations = [
        (0, 0, 0, 0), (0.10, 0, 0, 0), (-0.10, 0, 0, 0),
        (0, 0.10, 0, 0), (0, -0.10, 0, 0),
        (0, 0, 0.06, 0), (0, 0, -0.06, 0),
        (0, 0, 0, 0.045), (0, 0, 0, -0.045),
    ]
    starts = [np.clip(start + np.array([dx, dy, dz, da]), lower, upper) for dx, dy, dz, da in perturbations]
    coarse_refined = [
        minimize(
            objective, candidate, args=(medium_map,), method="Powell", bounds=bounds,
            options={"maxiter": 35, "xtol": 8e-4, "ftol": 8e-5},
        )
        for candidate in starts
    ]
    coarse_refined.sort(key=lambda candidate: candidate.fun)
    fine_candidates = [
        minimize(
            objective, candidate.x, args=(fmap,), method="Powell", bounds=bounds,
            options={"maxiter": 45, "xtol": 2e-4, "ftol": 2e-5},
        )
        for candidate in coarse_refined[:4]
    ]
    refined = min(fine_candidates, key=lambda candidate: candidate.fun)
    pose_rotation, translation, refined_center = camera_from_table_parameters(refined.x, table_up_camera)
    score, parts = score_projected_groups(
        project_camera_groups(pose_rotation, translation, camera_params, fmap, 0.0), fmap
    )
    return {
        "parameters": refined.x,
        "rotation": pose_rotation,
        "translation": translation,
        "center": refined_center,
        "net_sag_m": 0.0,
        "score": score,
        "score_parts": parts,
        "candidate_count": len(starts),
        "refine_evaluations": int(sum(item.nfev for item in coarse_refined + fine_candidates)),
    }


def direct_candidate_is_coherent(sampled: dict, refined: dict) -> bool:
    """Require direct alignment to improve without sacrificing line coherence."""
    def value(metrics, key):
        return float(metrics.get(key, float("nan")))

    checks = (
        value(refined, "border_edge_clear_distance_px")
        <= 1.08 * value(sampled, "border_edge_clear_distance_px") + 0.6,
        value(refined, "border_edge_clear_distance_p90_px")
        <= 1.20 * value(sampled, "border_edge_clear_distance_p90_px") + 2.0,
        value(refined, "border_edge_distance_p90_px")
        <= 1.35 * value(sampled, "border_edge_distance_p90_px") + 3.0,
    )
    centre_supported = value(refined, "centre_edge_clear_support_fraction") >= 0.12
    middle_supported = value(refined, "middle_edge_clear_support_fraction") >= 0.12
    centre_ok = (
        not centre_supported
        or value(refined, "centre_edge_clear_distance_px")
        <= 1.35 * value(sampled, "centre_edge_clear_distance_px") + 2.0
    )
    middle_ok = (
        not middle_supported
        or value(refined, "middle_edge_clear_distance_px")
        <= 1.50 * value(sampled, "middle_edge_clear_distance_px") + 2.0
    )
    return bool(all(checks) and centre_ok and middle_ok)


def rotation_error_degrees(predicted: np.ndarray, reference: np.ndarray) -> float:
    def angle(rotation):
        cosine = np.clip((np.trace(rotation) - 1) / 2, -1, 1)
        return math.degrees(math.acos(cosine))
    # The table evidence is invariant under a 180 degree turn around z.
    symmetry = np.diag([-1.0, -1.0, 1.0])
    return min(angle(predicted @ reference.T), angle(predicted @ symmetry @ reference.T))


def model_reprojection_error(predicted, reference, camera_params, scale):
    points = np.concatenate((SAMPLES["border_edge"], SAMPLES["net_edge"], SAMPLES["centre_edge"]))
    pred_cam = points @ predicted[0].T + predicted[1]
    ref_cam = points @ reference[0].T + reference[1]
    pred_uv, pred_good = project_opencv(pred_cam, camera_params, scale)
    ref_uv, ref_good = project_opencv(ref_cam, camera_params, scale)
    good = pred_good & ref_good
    if not np.any(good):
        return float("nan")
    return float(np.median(np.linalg.norm(pred_uv[good] - ref_uv[good], axis=1)))


def observed_edge_distances(projected, fmap):
    # Distance to the nearest strong observed edge, expressed in original-image
    # pixels.  This is appearance-agnostic and therefore useful across table
    # colours, but books can make it optimistic; the overlays remain mandatory.
    non_edge = (fmap.gradient < 0.34).astype(np.uint8)
    distance = cv2.distanceTransform(non_edge, cv2.DIST_L2, 3)
    result = {}
    border_clear = []
    band_start = 0
    for band_count in (44, 44, 56, 56):
        support, support_valid = bilinear(
            fmap.surface_clear, projected["border_inner"][band_start:band_start + band_count]
        )
        clear = support_valid & (support > 0.5)
        border_clear.extend((clear, clear))
        band_start += band_count
    border_clear = np.concatenate(border_clear)
    centre_n = len(projected["centre_white"])
    centre_a, centre_valid_a = bilinear(fmap.surface_clear, projected["centre_inner"][:centre_n])
    centre_b, centre_valid_b = bilinear(fmap.surface_clear, projected["centre_inner"][centre_n:centre_n * 2])
    centre_clear_one = centre_valid_a & centre_valid_b & (centre_a > 0.5) & (centre_b > 0.5)
    middle_n = len(projected["middle_edge"])
    middle_a, middle_valid_a = bilinear(fmap.surface_clear, projected["middle_clear"][:middle_n])
    middle_b, middle_valid_b = bilinear(fmap.surface_clear, projected["middle_clear"][middle_n:middle_n * 2])
    middle_clear = middle_valid_a & middle_valid_b & (middle_a > 0.5) & (middle_b > 0.5)
    clear_masks = {
        "border_edge": border_clear,
        "centre_edge": np.concatenate((centre_clear_one, centre_clear_one)),
        "middle_edge": middle_clear,
    }
    for name in ("border_edge", "centre_edge", "middle_edge", "net_edge"):
        samples, valid = bilinear(distance, projected[name])
        values = samples[valid] / fmap.scale
        result[name.replace("_edge", "_edge_distance_px")] = float(np.median(values)) if len(values) else float("nan")
        result[name.replace("_edge", "_edge_distance_p90_px")] = float(np.percentile(values, 90)) if len(values) else float("nan")
        if name in clear_masks:
            clear_valid = valid & clear_masks[name]
            clear_values = samples[clear_valid] / fmap.scale
            result[name.replace("_edge", "_edge_clear_distance_px")] = (
                float(np.median(clear_values)) if len(clear_values) else float("nan")
            )
            result[name.replace("_edge", "_edge_clear_distance_p90_px")] = (
                float(np.percentile(clear_values, 90)) if len(clear_values) else float("nan")
            )
            result[name.replace("_edge", "_edge_clear_support_fraction")] = float(np.mean(clear_valid))
        if name == "border_edge" and len(values):
            valid_uv = projected[name][valid]
            centre = np.array([fmap.width / 2, fmap.height / 2])
            radius = np.linalg.norm(valid_uv - centre, axis=1) / math.hypot(fmap.width, fmap.height)
            for label, low, high in (("inner", 0.0, 0.22), ("middle", 0.22, 0.38), ("outer", 0.38, float("inf"))):
                selected = (radius >= low) & (radius < high)
                result[f"border_edge_distance_{label}_radius_px"] = (
                    float(np.median(values[selected])) if np.any(selected) else float("nan")
                )
    return result


def dense_feature_lines(net_sag=0.0):
    lx, wy = TABLE_LENGTH / 2, TABLE_WIDTH / 2
    lines = {
        "perimeter": [
            sampled_line([-lx, -wy, 0], [lx, -wy, 0], 180),
            sampled_line([lx, -wy, 0], [lx, wy, 0], 110),
            sampled_line([lx, wy, 0], [-lx, wy, 0], 180),
            sampled_line([-lx, wy, 0], [-lx, -wy, 0], 110),
        ],
        "inner line edges": [
            sampled_line([-lx + SIDE_END_LINE_WIDTH, -wy + SIDE_END_LINE_WIDTH, 0], [lx - SIDE_END_LINE_WIDTH, -wy + SIDE_END_LINE_WIDTH, 0], 180),
            sampled_line([lx - SIDE_END_LINE_WIDTH, -wy + SIDE_END_LINE_WIDTH, 0], [lx - SIDE_END_LINE_WIDTH, wy - SIDE_END_LINE_WIDTH, 0], 110),
            sampled_line([lx - SIDE_END_LINE_WIDTH, wy - SIDE_END_LINE_WIDTH, 0], [-lx + SIDE_END_LINE_WIDTH, wy - SIDE_END_LINE_WIDTH, 0], 180),
            sampled_line([-lx + SIDE_END_LINE_WIDTH, wy - SIDE_END_LINE_WIDTH, 0], [-lx + SIDE_END_LINE_WIDTH, -wy + SIDE_END_LINE_WIDTH, 0], 110),
        ],
        "centre line": [sampled_line([-lx, 0, 0], [lx, 0, 0], 180)],
        "table halves seam": [sampled_line([0, -wy, 0], [0, wy, 0], 120)],
        "net tape": [
            sampled_line([0, -wy - NET_POST_OUTSIDE, NET_HEIGHT], [0, wy + NET_POST_OUTSIDE, NET_HEIGHT], 180),
            sampled_line([0, -wy - NET_POST_OUTSIDE, NET_HEIGHT - NET_TAPE_HEIGHT], [0, wy + NET_POST_OUTSIDE, NET_HEIGHT - NET_TAPE_HEIGHT], 180),
        ],
        "net posts": [
            sampled_line([0, -wy - NET_POST_OUTSIDE, 0], [0, -wy - NET_POST_OUTSIDE, NET_HEIGHT], 50),
            sampled_line([0, wy + NET_POST_OUTSIDE, 0], [0, wy + NET_POST_OUTSIDE, NET_HEIGHT], 50),
        ],
    }
    if net_sag > 0:
        lines["net tape"] = [sagged_points("net_tape", points, net_sag) for points in lines["net tape"]]
    return lines


def draw_polyline(image, uv, color, thickness, dashed=False):
    h, w = image.shape[:2]
    valid = np.isfinite(uv).all(axis=1) & (uv[:, 0] > -w) & (uv[:, 0] < 2 * w) & (uv[:, 1] > -h) & (uv[:, 1] < 2 * h)
    safe_uv = np.clip(np.nan_to_num(uv, nan=-1e6, posinf=1e6, neginf=-1e6), -1e6, 1e6)
    points = np.round(safe_uv).astype(np.int32)
    for index in range(len(points) - 1):
        if not (valid[index] and valid[index + 1]):
            continue
        if dashed and index % 8 >= 4:
            continue
        cv2.line(image, tuple(points[index]), tuple(points[index + 1]), color, thickness, cv2.LINE_AA)


def render_overlay(
    image_path, output_path, camera_params, predicted, reference, metrics,
    predicted_sag=0.0, reference_sag=0.0,
):
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    lines = dense_feature_lines(predicted_sag)
    if reference is not None:
        for _, polylines in dense_feature_lines(reference_sag).items():
            for points in polylines:
                ref_camera = points @ reference[0].T + reference[1]
                ref_uv, _ = project_opencv(ref_camera, camera_params, 1.0)
                draw_polyline(image, ref_uv, (255, 0, 255), 3, dashed=True)
    colours = {
        "perimeter": (30, 235, 60),
        "inner line edges": (40, 220, 255),
        "centre line": (255, 210, 40),
        "table halves seam": (180, 80, 255),
        "net tape": (20, 80, 255),
        "net posts": (255, 140, 30),
    }
    for name, polylines in lines.items():
        for points in polylines:
            pred_camera = points @ predicted[0].T + predicted[1]
            pred_uv, _ = project_opencv(pred_camera, camera_params, 1.0)
            draw_polyline(image, pred_uv, colours[name], 6 if name == "net tape" else 4)
    overlay = image.copy()
    cv2.rectangle(overlay, (18, 18), (1230, 164), (0, 0, 0), -1)
    image = cv2.addWeighted(overlay, 0.58, image, 0.42, 0)
    if reference is None:
        text = [
            "BATCH AUTO  green perimeter / yellow line edges / cyan centre / red net tape",
            f"border edge distance {metrics['border_edge_distance_px']:.1f} px median   {metrics['border_edge_distance_p90_px']:.1f} px p90",
            f"visible border {metrics['score_visible'] * 100:.0f}%   direct score {metrics['direct_score']:.3f}",
        ]
    else:
        stage = metrics.get("stage", "direct refined").upper()
        if "position_error_cm" in metrics:
            text = [
                f"{stage} green/yellow/cyan/red   batch SfM reference magenta dashed",
                f"position {metrics['position_error_cm']:.1f} cm   height {metrics['height_error_cm']:.1f} cm   rotation {metrics['rotation_error_deg']:.2f} deg",
                f"model reprojection {metrics['model_reprojection_error_px']:.1f} px   direct score {metrics['direct_score']:.3f}",
            ]
        else:
            text = [
                f"{stage} green/yellow/cyan/red   sampled projection magenta dashed",
                f"sample-to-refined {metrics['sample_to_refined_position_cm']:.1f} cm   {metrics['sample_to_refined_rotation_deg']:.2f} deg   sag {metrics['net_sag_m'] * 1000:.1f} mm",
                f"border edge {metrics['border_edge_distance_px']:.1f} px median   direct score {metrics['direct_score']:.3f}",
            ]
    for index, line in enumerate(text):
        cv2.putText(image, line, (36, 60 + index * 40), cv2.FONT_HERSHEY_SIMPLEX, 0.86, (255, 255, 255), 2, cv2.LINE_AA)
    if image.shape[1] > 1800:
        scale = 1800 / image.shape[1]
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(output_path), image, [cv2.IMWRITE_JPEG_QUALITY, 91])


def make_contact_sheet(overlays: list[Path], output: Path):
    thumbs = []
    for path in overlays:
        image = cv2.imread(str(path))
        scale = min(320 / image.shape[1], 240 / image.shape[0])
        thumb = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        canvas = np.full((270, 330, 3), 245, dtype=np.uint8)
        x = (330 - thumb.shape[1]) // 2
        canvas[5:5 + thumb.shape[0], x:x + thumb.shape[1]] = thumb
        cv2.putText(canvas, path.stem, (8, 260), cv2.FONT_HERSHEY_SIMPLEX, 0.47, (20, 20, 20), 1, cv2.LINE_AA)
        thumbs.append(canvas)
    columns = 4
    rows = math.ceil(len(thumbs) / columns)
    sheet = np.full((rows * 270, columns * 330, 3), 225, dtype=np.uint8)
    for index, thumb in enumerate(thumbs):
        y, x = divmod(index, columns)
        sheet[y * 270:(y + 1) * 270, x * 330:(x + 1) * 330] = thumb
    cv2.imwrite(str(output), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])


def main():
    args = parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    image_paths = list_images(args.images)
    if not image_paths:
        raise SystemExit(f"no images found in {args.images}")
    sfm_dir = args.sfm_dir if args.sfm_dir else args.output / "sfm"
    reconstruction = run_sfm(
        args.images,
        sfm_dir,
        args.max_image_size,
        args.reuse_sfm,
        args.camera_params,
    )
    camera, records, xyz, colors, tracks, point_errors = reconstruction_data(reconstruction)
    camera_params = np.asarray(camera.params)
    plane = estimate_table_plane(xyz, tracks, records)

    registered_paths = [path for path in image_paths if path.name in records]
    indexes = np.linspace(0, len(registered_paths) - 1, min(args.global_views, len(registered_paths))).round().astype(int)
    global_paths = [registered_paths[index] for index in sorted(set(indexes))]
    global_maps = [load_feature_map(path, min(816, args.map_width)) for path in global_paths]
    table_frame, alignment = align_table_to_sfm(plane, records, camera, global_maps)
    del global_maps
    reference_net_sag = float(alignment["net_sag_m"])

    overlays_dir = args.output / "overlays"
    overlays_dir.mkdir(exist_ok=True)
    sampled_overlays_dir = args.output / "sampled_overlays"
    sampled_overlays_dir.mkdir(exist_ok=True)
    candidate_overlays_dir = args.output / "direct_candidate_overlays"
    candidate_overlays_dir.mkdir(exist_ok=True)
    rows = []
    sampled_rows = []
    candidate_rows = []
    overlays = []
    sampled_overlays = []
    candidate_overlays = []
    refined_pose_by_name = {}
    candidate_pose_by_name = {}
    solve_paths = registered_paths[:args.limit] if args.limit else registered_paths
    for index, path in enumerate(solve_paths):
        print(f"[{index + 1}/{len(solve_paths)}] calibrating {path.name}", flush=True)
        fmap = load_feature_map(path, args.map_width)
        reference_center, reference_rotation = reference_camera_pose(table_frame, records[path.name])
        table_up_camera = reference_rotation[:, 2]
        reference_translation = -reference_rotation @ reference_center
        if not args.evaluate_independent:
            sampled_projected = project_camera_groups(
                reference_rotation, reference_translation, camera, fmap, reference_net_sag
            )
            sampled_score, sampled_parts = score_projected_groups(sampled_projected, fmap)
            sampled_metrics = {
                "image": path.name,
                "stage": "sampled alignment",
                "direct_score": float(sampled_score),
                "camera_x_m": float(reference_center[0]),
                "camera_y_m": float(reference_center[1]),
                "height_above_table_m": float(reference_center[2]),
                "net_sag_m": reference_net_sag,
                **observed_edge_distances(sampled_projected, fmap),
                **{f"score_{key}": float(value) for key, value in sampled_parts.items()},
            }
            sampled_rows.append(sampled_metrics)
            sampled_overlay_path = sampled_overlays_dir / path.name
            render_overlay(
                path, sampled_overlay_path, camera,
                (reference_rotation, reference_translation), None, sampled_metrics,
                predicted_sag=reference_net_sag,
            )
            sampled_overlays.append(sampled_overlay_path)

            solved = refine_sampled_pose(
                fmap, table_up_camera, camera,
                reference_center, reference_rotation, reference_net_sag,
            )
            projected = project_camera_groups(
                solved["rotation"], solved["translation"], camera, fmap, solved["net_sag_m"]
            )
            metrics = {
                "image": path.name,
                "stage": "direct refined",
                "direct_score": float(solved["score"]),
                "camera_x_m": float(solved["center"][0]),
                "camera_y_m": float(solved["center"][1]),
                "height_above_table_m": float(solved["center"][2]),
                "net_sag_m": solved["net_sag_m"],
                "sample_to_refined_position_cm": float(np.linalg.norm(solved["center"] - reference_center) * 100),
                "sample_to_refined_rotation_deg": rotation_error_degrees(solved["rotation"], reference_rotation),
                "refine_evaluations": solved["refine_evaluations"],
                **observed_edge_distances(projected, fmap),
                **{f"score_{key}": float(value) for key, value in solved["score_parts"].items()},
            }
            candidate_pose_by_name[path.name] = solved
            candidate_rows.append(metrics.copy())
            candidate_overlay_path = candidate_overlays_dir / path.name
            render_overlay(
                path, candidate_overlay_path, camera,
                (solved["rotation"], solved["translation"]),
                (reference_rotation, reference_translation), metrics,
                predicted_sag=solved["net_sag_m"], reference_sag=reference_net_sag,
            )
            candidate_overlays.append(candidate_overlay_path)

            accepted = direct_candidate_is_coherent(sampled_metrics, metrics)
            metrics["direct_candidate_accepted"] = accepted
            if accepted:
                selected = solved
            else:
                selected = {
                    "rotation": reference_rotation,
                    "translation": reference_translation,
                    "center": reference_center,
                    "net_sag_m": reference_net_sag,
                }
                candidate_metrics = metrics
                metrics = {
                    **sampled_metrics,
                    "stage": "sampled retained",
                    "direct_candidate_accepted": False,
                    "candidate_direct_score": candidate_metrics["direct_score"],
                    "candidate_position_change_cm": candidate_metrics["sample_to_refined_position_cm"],
                    "candidate_rotation_change_deg": candidate_metrics["sample_to_refined_rotation_deg"],
                    "sample_to_refined_position_cm": 0.0,
                    "sample_to_refined_rotation_deg": 0.0,
                    "refine_evaluations": candidate_metrics["refine_evaluations"],
                }
            rows.append(metrics)
            refined_pose_by_name[path.name] = selected
            overlay_path = overlays_dir / path.name
            render_overlay(
                path,
                overlay_path,
                camera,
                (selected["rotation"], selected["translation"]),
                (reference_rotation, reference_translation),
                metrics,
                predicted_sag=selected["net_sag_m"],
                reference_sag=reference_net_sag,
            )
            overlays.append(overlay_path)
            continue

        solved = solve_one_image(fmap, table_up_camera, camera, args.per_image_maxiter, 9000 + index)
        # Resolve the unavoidable 180 degree table-direction ambiguity for
        # translation metrics as well as rotation metrics.
        symmetry_center = reference_center * np.array([-1, -1, 1])
        position_error_a = np.linalg.norm(solved["center"] - reference_center)
        position_error_b = np.linalg.norm(solved["center"] - symmetry_center)
        metric_reference_center = reference_center if position_error_a <= position_error_b else symmetry_center
        if position_error_b < position_error_a:
            symmetry = np.diag([-1.0, -1.0, 1.0])
            metric_reference_rotation = reference_rotation @ symmetry
        else:
            metric_reference_rotation = reference_rotation
        metric_reference_translation = -metric_reference_rotation @ metric_reference_center
        metrics = {
            "image": path.name,
            "stage": "direct refined",
            "direct_score": float(solved["score"]),
            "position_error_cm": float(np.linalg.norm(solved["center"] - metric_reference_center) * 100),
            "height_error_cm": float(abs(solved["center"][2] - metric_reference_center[2]) * 100),
            "rotation_error_deg": rotation_error_degrees(solved["rotation"], reference_rotation),
            "model_reprojection_error_px": model_reprojection_error(
                (solved["rotation"], solved["translation"]),
                (metric_reference_rotation, metric_reference_translation),
                camera,
                1.0,
            ),
            "estimated_camera_x_m": float(solved["center"][0]),
            "estimated_camera_y_m": float(solved["center"][1]),
            "estimated_height_m": float(solved["center"][2]),
            "reference_camera_x_m": float(metric_reference_center[0]),
            "reference_camera_y_m": float(metric_reference_center[1]),
            "reference_height_m": float(metric_reference_center[2]),
            "net_sag_m": solved["net_sag_m"],
            "sampled_candidate_count": solved["sampled_candidate_count"],
            "fine_candidate_count": solved["fine_candidate_count"],
            "coarse_evaluations": solved["coarse_evaluations"],
            "refine_evaluations": solved["refine_evaluations"],
            **{f"score_{key}": float(value) for key, value in solved["score_parts"].items()},
        }
        sampled = solved["sampled"]
        sampled_error_a = np.linalg.norm(sampled["center"] - reference_center)
        sampled_error_b = np.linalg.norm(sampled["center"] - symmetry_center)
        sampled_reference_center = reference_center if sampled_error_a <= sampled_error_b else symmetry_center
        sampled_reference_rotation = reference_rotation if sampled_error_a <= sampled_error_b else reference_rotation @ np.diag([-1.0, -1.0, 1.0])
        sampled_reference_translation = -sampled_reference_rotation @ sampled_reference_center
        sampled_metrics = {
            "image": path.name,
            "stage": "sampled alignment",
            "direct_score": float(sampled["score"]),
            "position_error_cm": float(np.linalg.norm(sampled["center"] - sampled_reference_center) * 100),
            "height_error_cm": float(abs(sampled["center"][2] - sampled_reference_center[2]) * 100),
            "rotation_error_deg": rotation_error_degrees(sampled["rotation"], reference_rotation),
            "model_reprojection_error_px": model_reprojection_error(
                (sampled["rotation"], sampled["translation"]),
                (sampled_reference_rotation, sampled_reference_translation),
                camera, 1.0,
            ),
            "net_sag_m": sampled["net_sag_m"],
            **{f"score_{key}": float(value) for key, value in sampled["score_parts"].items()},
        }
        sampled_rows.append(sampled_metrics)
        sampled_overlay_path = sampled_overlays_dir / path.name
        render_overlay(
            path, sampled_overlay_path, camera,
            (sampled["rotation"], sampled["translation"]),
            (sampled_reference_rotation, sampled_reference_translation),
            sampled_metrics,
            predicted_sag=sampled["net_sag_m"],
            reference_sag=reference_net_sag,
        )
        sampled_overlays.append(sampled_overlay_path)
        rows.append(metrics)
        overlay_path = overlays_dir / path.name
        render_overlay(
            path,
            overlay_path,
            camera,
            (solved["rotation"], solved["translation"]),
            (metric_reference_rotation, metric_reference_translation),
            metrics,
            predicted_sag=solved["net_sag_m"],
            reference_sag=reference_net_sag,
        )
        overlays.append(overlay_path)

    with (args.output / "per_image_metrics.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(dict.fromkeys(key for row in rows for key in row)))
        writer.writeheader()
        writer.writerows(rows)
    with (args.output / "sampled_per_image_metrics.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(sampled_rows[0]))
        writer.writeheader()
        writer.writerows(sampled_rows)
    if candidate_rows:
        with (args.output / "direct_candidate_per_image_metrics.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(candidate_rows[0]))
            writer.writeheader()
            writer.writerows(candidate_rows)
    make_contact_sheet(overlays, args.output / "overlay_contact_sheet.jpg")
    make_contact_sheet(sampled_overlays, args.output / "sampled_overlay_contact_sheet.jpg")
    if candidate_overlays:
        make_contact_sheet(candidate_overlays, args.output / "direct_candidate_overlay_contact_sheet.jpg")

    numeric = (
        ["position_error_cm", "height_error_cm", "rotation_error_deg", "model_reprojection_error_px", "direct_score"]
        if args.evaluate_independent
        else [
            "border_edge_distance_px", "border_edge_distance_p90_px",
            "border_edge_clear_distance_px", "border_edge_clear_distance_p90_px",
            "centre_edge_distance_px", "centre_edge_clear_distance_px",
            "middle_edge_distance_px", "middle_edge_clear_distance_px",
            "net_edge_distance_px", "direct_score",
        ]
    )
    aggregates = {}
    sampled_aggregates = {}
    for key in numeric:
        values = np.asarray([row[key] for row in rows], float)
        aggregates[key] = {
            "median": float(np.nanmedian(values)),
            "p90": float(np.nanpercentile(values, 90)),
            "maximum": float(np.nanmax(values)),
        }
        sampled_values = np.asarray([row[key] for row in sampled_rows], float)
        sampled_aggregates[key] = {
            "median": float(np.nanmedian(sampled_values)),
            "p90": float(np.nanpercentile(sampled_values, 90)),
            "maximum": float(np.nanmax(sampled_values)),
        }
    summary = {
        "dataset": {
            "image_count": len(image_paths),
            "registered_image_count": reconstruction.num_reg_images(),
            "image_size": [int(camera.width), int(camera.height)],
            "phone": "Samsung Galaxy A34 5G, 0.5x camera",
        },
        "sfm": {
            "point_count": reconstruction.num_points3D(),
            "observation_count": reconstruction.compute_num_observations(),
            "mean_track_length": reconstruction.compute_mean_track_length(),
            "mean_reprojection_error_px": reconstruction.compute_mean_reprojection_error(),
            "point_reprojection_error_median_px": float(np.median(point_errors)),
            "camera_model": camera.model_name,
            "camera_parameters": camera_params,
        },
        "official_model_metres": {
            "length": TABLE_LENGTH,
            "width": TABLE_WIDTH,
            "surface_height": TABLE_HEIGHT,
            "side_end_line_width": SIDE_END_LINE_WIDTH,
            "centre_line_width": CENTRE_LINE_WIDTH,
            "net_height": NET_HEIGHT,
            "post_outside_side_line": NET_POST_OUTSIDE,
            "net_top_tape_height": NET_TAPE_HEIGHT,
            "maximum_modelled_net_centre_sag": MAX_NET_SAG,
        },
        "dataset_measured_net_profile_metres": {
            "window_side_height": 0.156,
            "centre_height": 0.147,
            "far_side_height": 0.143,
            "measurement_accuracy": 0.0015,
            "used_for_camera_pose_scoring": False,
            "note": "Measured dataset net is both slanted and sagged; retained for overlay validation only.",
        },
        "table_plane_world": {
            "origin": plane.origin,
            "normal": plane.normal,
            "offset": plane.offset,
        },
        "table_alignment": {
            "center": table_frame.center,
            "axis_x": table_frame.axis_x,
            "axis_y": table_frame.axis_y,
            "axis_z": table_frame.axis_z,
            "world_units_per_metre": table_frame.world_units_per_metre,
            **alignment,
        },
        "auto_calibration_kpis": aggregates,
        "sampled_alignment_kpis": sampled_aggregates,
        "direct_refinement_gate": {
            "accepted_images": int(sum(bool(row.get("direct_candidate_accepted")) for row in rows)),
            "rejected_images": int(sum(not bool(row.get("direct_candidate_accepted")) for row in rows)) if candidate_rows else 0,
        },
        "evaluation_note": (
            "Experimental independent mode: SfM translations/yaw are evaluation-only. Each image solve receives image evidence, fixed shared intrinsics, and the SfM-derived gravity direction."
            if args.evaluate_independent
            else "Default batch mode: relative camera poses come from SfM; fixed shared intrinsics and the fitted table plane/official geometry produce camera-to-table extrinsics. Edge-distance KPIs are image-fit diagnostics, not surveyed physical ground truth."
        ),
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2, default=json_value) + "\n")
    poses = {}
    for name, record in sorted(records.items()):
        poses[name] = {
            "world_to_camera_rotation": record.rotation,
            "world_to_camera_translation": record.translation,
            "camera_center_world": record.center,
        }
    (args.output / "sfm_camera_poses.json").write_text(json.dumps(poses, indent=2, default=json_value) + "\n")
    camera_to_table = {}
    for name, record in sorted(records.items()):
        center, rotation = reference_camera_pose(table_frame, record)
        camera_to_table[name] = {
            "table_to_camera_rotation": rotation,
            "table_to_camera_translation_metres": -rotation @ center,
            "camera_center_in_table_metres": center,
            "table_up_in_camera": rotation[:, 2],
        }
    (args.output / "camera_to_table_poses.json").write_text(
        json.dumps(camera_to_table, indent=2, default=json_value) + "\n"
    )
    if refined_pose_by_name:
        refined_poses = {
            name: {
                "table_to_camera_rotation": solved["rotation"],
                "table_to_camera_translation_metres": solved["translation"],
                "camera_center_in_table_metres": solved["center"],
                "table_up_in_camera": solved["rotation"][:, 2],
                "estimated_net_centre_sag_m": solved["net_sag_m"],
            }
            for name, solved in sorted(refined_pose_by_name.items())
        }
        (args.output / "refined_camera_to_table_poses.json").write_text(
            json.dumps(refined_poses, indent=2, default=json_value) + "\n"
        )
    if candidate_pose_by_name:
        candidate_poses = {
            name: {
                "table_to_camera_rotation": solved["rotation"],
                "table_to_camera_translation_metres": solved["translation"],
                "camera_center_in_table_metres": solved["center"],
                "table_up_in_camera": solved["rotation"][:, 2],
                "estimated_net_centre_sag_m": solved["net_sag_m"],
            }
            for name, solved in sorted(candidate_pose_by_name.items())
        }
        (args.output / "direct_candidate_camera_to_table_poses.json").write_text(
            json.dumps(candidate_poses, indent=2, default=json_value) + "\n"
        )
    print(json.dumps(summary["auto_calibration_kpis"], indent=2))


if __name__ == "__main__":
    main()
