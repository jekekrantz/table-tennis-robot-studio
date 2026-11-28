#!/usr/bin/env python3
"""Local server for table-camera ground-truth annotation and pose refitting."""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import re
import sys
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import cv2
import numpy as np
import pycolmap
from scipy.optimize import least_squares


TABLE_LENGTH = 2.74
TABLE_WIDTH = 1.525
PERIMETER_LINE_WIDTH = 0.020
CENTRE_LINE_WIDTH = 0.003
LINE_CONTROL_KEYS = tuple(
    [f"outer:{index}" for index in range(4)]
    + [f"inner:{index}" for index in range(4)]
    + ["doubles:0", "seam:0"]
)
DEFAULT_CONTROL_NOISE_PX = 4.0


def sampled_line(first, second, count=80):
    ratios = np.linspace(0.0, 1.0, count)
    first = np.asarray(first, float)
    second = np.asarray(second, float)
    return first[None, :] * (1 - ratios[:, None]) + second[None, :] * ratios[:, None]


def rotation_error_degrees(first, second):
    relative = first @ second.T
    cosine = np.clip((np.trace(relative) - 1) / 2, -1, 1)
    return math.degrees(math.acos(cosine))


def json_ready(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value).__name__)


def clip_segment_to_image(first, second, width, height):
    first = np.asarray(first, float)
    second = np.asarray(second, float)
    delta = second - first
    minimum, maximum = 0.0, 1.0
    for direction, distance in (
        (-delta[0], first[0]),
        (delta[0], width - first[0]),
        (-delta[1], first[1]),
        (delta[1], height - first[1]),
    ):
        if abs(direction) < 1e-12:
            if distance < 0:
                return None
            continue
        ratio = distance / direction
        if direction < 0:
            minimum = max(minimum, ratio)
        else:
            maximum = min(maximum, ratio)
        if minimum > maximum:
            return None
    return np.stack((first + delta * minimum, first + delta * maximum))


def closest_polyline_residual(point, polyline):
    point = np.asarray(point, float)
    first = polyline[:-1]
    delta = polyline[1:] - first
    squared = np.sum(delta * delta, axis=1)
    ratios = np.divide(
        np.sum((point - first) * delta, axis=1),
        squared,
        out=np.zeros_like(squared),
        where=squared > 1e-12,
    )
    ratios = np.clip(ratios, 0.0, 1.0)
    nearest = first + ratios[:, None] * delta
    differences = nearest - point
    return differences[np.argmin(np.sum(differences * differences, axis=1))]


class AnnotationStore:
    def __init__(self, images: Path, artifacts: Path):
        self.images = images.resolve()
        self.artifacts = artifacts.resolve()
        self.static = (Path(__file__).parent / "table-calibration-annotator").resolve()
        self.annotation_path = self.artifacts / "ground_truth_annotations.json"
        self.lock = threading.Lock()

        self.summary = json.loads((self.artifacts / "summary.json").read_text())
        self.poses = json.loads((self.artifacts / "refined_camera_to_table_poses.json").read_text())
        self.sfm_poses = json.loads((self.artifacts / "sfm_camera_poses.json").read_text())
        self.image_names = sorted(name for name in self.poses if (self.images / name).is_file())
        width, height = self.summary["dataset"]["image_size"]
        model_name = self.summary["sfm"]["camera_model"]
        parameters = np.asarray(self.summary["sfm"]["camera_parameters"], float)
        self.camera = pycolmap.Camera.create_from_model_name(
            1, model_name, float(np.mean(parameters[:2])), width, height
        )
        self.camera.params = parameters
        self.original_still = self.summary.get("originalStill", False)
        x = np.linspace(-.5, width-.5, 128)
        y = np.linspace(-.5, height-.5, 128)
        boundary = np.concatenate((
            np.column_stack((x, np.full_like(x, y[0]))),
            np.column_stack((np.full_like(y[1:], x[-1]), y[1:])),
            np.column_stack((x[-2::-1], np.full_like(x[-2::-1], y[-1]))),
            np.column_stack((np.full_like(y[-2:0:-1], x[0]), y[-2:0:-1])),
        ))
        rays = np.asarray([self.camera.cam_from_img(pixel) for pixel in boundary], float)
        hull = cv2.convexHull(rays.astype(np.float32), clockwise=False).reshape(-1, 2)
        area = np.sum(hull[:, 0] * np.roll(hull[:, 1], -1)
                      - hull[:, 1] * np.roll(hull[:, 0], -1))
        self.sensor_ray_fov = hull if area > 0 else hull[::-1].copy()
        self.sensor_frustum_planes = self._frustum_planes(self.sensor_ray_fov)
        self.annotations = self._load_annotations()

    def _load_annotations(self):
        if self.annotation_path.exists():
            data = json.loads(self.annotation_path.read_text())
            if data.get("version") == 1:
                if data.get("globalRefit") and any(
                    "lineControlNoiseSet" not in frame
                    for frame in data.get("frames", {}).values()
                ):
                    data["globalRefit"]["stale"] = True
                return data
        return self._empty_annotations()

    def _empty_annotations(self, label="Annotation run", previous_archive=None):
        created = datetime.now(timezone.utc)
        result = {
            "version": 1,
            "runId": created.strftime("%Y%m%dT%H%M%S.%fZ"),
            "runLabel": label,
            "createdAt": created.isoformat(),
            "imageSize": self.summary["dataset"]["image_size"],
            "cameraModel": self.camera.model_name,
            "frames": {},
        }
        if previous_archive:
            result["previousRunArchive"] = previous_archive
        return result

    def _save_annotations(self):
        temporary = self.annotation_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.annotations, indent=2, default=json_ready) + "\n")
        os.replace(temporary, self.annotation_path)

    def new_run(self, label=None):
        cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", (label or "annotation-run")).strip("-")
        cleaned = cleaned[:48] or "annotation-run"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        runs = self.artifacts / "annotation-runs"
        archive = runs / f"{stamp}-{cleaned}.json"
        with self.lock:
            runs.mkdir(parents=True, exist_ok=True)
            temporary = archive.with_suffix(".json.tmp")
            temporary.write_text(
                json.dumps(self.annotations, indent=2, default=json_ready) + "\n"
            )
            os.replace(temporary, archive)
            relative_archive = str(archive.relative_to(self.artifacts))
            self.annotations = self._empty_annotations(
                label or "Annotation run", relative_archive
            )
            self._save_annotations()
        return {
            "archive": relative_archive,
            "runId": self.annotations["runId"],
            "runLabel": self.annotations["runLabel"],
        }

    @staticmethod
    def pose_arrays(pose):
        return (
            np.asarray(pose["table_to_camera_rotation"], float),
            np.asarray(pose["table_to_camera_translation_metres"], float),
        )

    def pose_from_global_parameters(self, name, parameters):
        parameters = np.asarray(parameters, float)
        table_to_world_rotation = cv2.Rodrigues(parameters[:3])[0]
        center = parameters[3:6]
        scale = math.exp(parameters[6])
        sfm = self.sfm_poses[name]
        world_to_camera_rotation = np.asarray(
            sfm["world_to_camera_rotation"], float
        )
        world_to_camera_translation = np.asarray(
            sfm["world_to_camera_translation"], float
        )
        camera_rotation = world_to_camera_rotation @ table_to_world_rotation
        camera_translation = (
            world_to_camera_rotation @ center + world_to_camera_translation
        ) / scale
        camera_center = -camera_rotation.T @ camera_translation
        return {
            "table_to_camera_rotation": camera_rotation,
            "table_to_camera_translation_metres": camera_translation,
            "camera_center_in_table_metres": camera_center,
            "table_up_in_camera": camera_rotation[:, 2],
            "estimated_net_centre_sag_m": 0.0,
        }

    def project(self, points, rotation, translation):
        camera_points = np.asarray(points, float) @ rotation.T + translation
        return np.asarray(self.camera.img_from_cam(camera_points, check_cheirality=False))

    @staticmethod
    def _frustum_planes(ray_polygon):
        """Return inward-facing plane normals for a normalized image polygon."""
        planes = []
        for first, second in zip(ray_polygon, np.roll(ray_polygon, -1, axis=0)):
            edge = second - first
            # CCW polygon interior is left of each edge. Multiply the 2D
            # half-plane equation by camera Z to obtain a 3D plane.
            planes.append(np.asarray([
                -edge[1], edge[0], edge[1] * first[0] - edge[0] * first[1]
            ], float))
        return np.asarray(planes)

    def clip_camera_segment_to_frustum(self, first, second, near=.02):
        """Clip a camera-space 3D segment to the near plane and image frustum."""
        first = np.asarray(first, float)
        second = np.asarray(second, float)
        planes = np.vstack((self.sensor_frustum_planes, [0.0, 0.0, 1.0]))
        limits = np.asarray([0.0, 1.0])
        for plane in planes:
            threshold = near if np.array_equal(plane, [0.0, 0.0, 1.0]) else 0.0
            start_value = float(plane @ first - threshold)
            end_value = float(plane @ second - threshold)
            if start_value < 0 and end_value < 0:
                return None
            if (start_value < 0) != (end_value < 0):
                crossing = start_value / (start_value - end_value)
                if start_value < 0:
                    limits[0] = max(limits[0], crossing)
                else:
                    limits[1] = min(limits[1], crossing)
                if limits[0] > limits[1]:
                    return None
        delta = second - first
        return first + limits[0] * delta, first + limits[1] * delta

    @staticmethod
    def handle_world_points():
        lx, wy = TABLE_LENGTH / 2, TABLE_WIDTH / 2
        inset = PERIMETER_LINE_WIDTH
        return {
            "outer": np.asarray([
                [-lx, -wy, 0], [lx, -wy, 0], [lx, wy, 0], [-lx, wy, 0],
            ], float),
            "inner": np.asarray([
                [-lx + inset, -wy + inset, 0],
                [lx - inset, -wy + inset, 0],
                [lx - inset, wy - inset, 0],
                [-lx + inset, wy - inset, 0],
            ], float),
            "doubles": np.asarray([
                [-lx + inset, 0, 0], [lx - inset, 0, 0],
            ], float),
            "seam": np.asarray([
                [0, -wy + inset, 0], [0, wy - inset, 0],
            ], float),
        }

    @staticmethod
    def world_polylines():
        lx, wy = TABLE_LENGTH / 2, TABLE_WIDTH / 2
        inset = PERIMETER_LINE_WIDTH
        return {
            "outer": [
                sampled_line([-lx, -wy, 0], [lx, -wy, 0]),
                sampled_line([lx, -wy, 0], [lx, wy, 0]),
                sampled_line([lx, wy, 0], [-lx, wy, 0]),
                sampled_line([-lx, wy, 0], [-lx, -wy, 0]),
            ],
            "inner": [
                sampled_line([-lx + inset, -wy + inset, 0], [lx - inset, -wy + inset, 0]),
                sampled_line([lx - inset, -wy + inset, 0], [lx - inset, wy - inset, 0]),
                sampled_line([lx - inset, wy - inset, 0], [-lx + inset, wy - inset, 0]),
                sampled_line([-lx + inset, wy - inset, 0], [-lx + inset, -wy + inset, 0]),
            ],
            "doubles": [sampled_line([-lx + inset, 0, 0], [lx - inset, 0, 0], 120)],
            "seam": [sampled_line([0, -wy + inset, 0], [0, wy - inset, 0], 80)],
        }

    def geometry(self, rotation, translation):
        def overlay(points):
            world_endpoints = np.asarray([points[0], points[-1]], float)
            camera_endpoints = world_endpoints @ rotation.T + translation
            clipped = self.clip_camera_segment_to_frustum(*camera_endpoints)
            if clipped is None:
                return []
            camera_points = sampled_line(clipped[0], clipped[1], 512)
            projected = np.asarray(self.camera.img_from_cam(camera_points, check_cheirality=False))
            width, height = self.summary["dataset"]["image_size"]
            in_image = (projected[:, 0] >= -.5) & (projected[:, 0] <= width-.5) & (
                projected[:, 1] >= -.5
            ) & (projected[:, 1] <= height-.5)
            return [pixel.tolist() if valid else None
                    for pixel, valid in zip(projected, in_image)]

        return {
            name: [overlay(points) for points in polylines]
            for name, polylines in self.world_polylines().items()
        }

    def handles(self, rotation, translation):
        return {
            name: self.project(points, rotation, translation).tolist()
            for name, points in self.handle_world_points().items()
        }

    @staticmethod
    def line_segments_from_points(points):
        segments = {}
        for group in ("outer", "inner"):
            for index in range(4):
                segments[f"{group}:{index}"] = np.stack(
                    (points[group][index], points[group][(index + 1) % 4])
                )
        segments["doubles:0"] = np.asarray(points["doubles"], float)
        segments["seam:0"] = np.asarray(points["seam"], float)
        return segments

    def initialize_line_controls(self, points):
        width, height = self.summary["dataset"]["image_size"]
        controls = {}
        for key, segment in self.line_segments_from_points(points).items():
            visible = clip_segment_to_image(segment[0], segment[1], width, height)
            source = visible if visible is not None else segment
            controls[key] = np.stack((
                source[0] * 0.75 + source[1] * 0.25,
                source[0] * 0.25 + source[1] * 0.75,
            ))
        return controls

    @staticmethod
    def validate_line_controls(line_controls):
        if not isinstance(line_controls, dict):
            raise ValueError("lineControls must be an object")
        result = {}
        for key in LINE_CONTROL_KEYS:
            values = np.asarray(line_controls.get(key), float)
            if values.shape != (2, 2) or not np.isfinite(values).all():
                raise ValueError(f"{key} must contain two finite image points")
            if np.linalg.norm(values[1] - values[0]) < 1.0:
                raise ValueError(f"{key} control points must remain separated")
            result[key] = values
        return result

    @staticmethod
    def default_line_reliability():
        return {key: np.ones(2, dtype=bool) for key in LINE_CONTROL_KEYS}

    @staticmethod
    def validate_line_reliability(line_reliability):
        if line_reliability is None:
            return AnnotationStore.default_line_reliability()
        if not isinstance(line_reliability, dict):
            raise ValueError("lineReliability must be an object")
        result = {}
        for key in LINE_CONTROL_KEYS:
            values = line_reliability.get(key)
            if (
                not isinstance(values, list)
                or len(values) != 2
                or any(type(value) is not bool for value in values)
            ):
                raise ValueError(f"{key} reliability must contain two booleans")
            result[key] = np.asarray(values, dtype=bool)
        return result

    @staticmethod
    def default_line_control_noise():
        return {
            key: np.full(2, DEFAULT_CONTROL_NOISE_PX, dtype=float)
            for key in LINE_CONTROL_KEYS
        }

    @staticmethod
    def default_line_control_noise_set():
        return {key: np.zeros(2, dtype=bool) for key in LINE_CONTROL_KEYS}

    @staticmethod
    def validate_line_control_noise_set(line_control_noise_set):
        if line_control_noise_set is None:
            return AnnotationStore.default_line_control_noise_set()
        if not isinstance(line_control_noise_set, dict):
            raise ValueError("lineControlNoiseSet must be an object")
        result = {}
        for key in LINE_CONTROL_KEYS:
            values = line_control_noise_set.get(key)
            if (
                not isinstance(values, list)
                or len(values) != 2
                or any(type(value) is not bool for value in values)
            ):
                raise ValueError(f"{key} noise-set state must contain two booleans")
            result[key] = np.asarray(values, dtype=bool)
        return result

    @staticmethod
    def validate_line_control_noise(line_control_noise):
        if line_control_noise is None:
            return AnnotationStore.default_line_control_noise()
        if not isinstance(line_control_noise, dict):
            raise ValueError("lineControlNoisePx must be an object")
        result = {}
        for key in LINE_CONTROL_KEYS:
            values = np.asarray(line_control_noise.get(key), dtype=float)
            if (
                values.shape != (2,)
                or not np.isfinite(values).all()
                or np.any(values > 1000.0)
            ):
                raise ValueError(
                    f"{key} noise must contain two finite values no greater than 1000 pixels"
                )
            result[key] = np.maximum(values, 1.0)
        return result

    def world_line_samples(self):
        groups = self.world_polylines()
        result = {}
        for group in ("outer", "inner"):
            for index, points in enumerate(groups[group]):
                result[f"{group}:{index}"] = points
        result["doubles:0"] = groups["doubles"][0]
        result["seam:0"] = groups["seam"][0]
        return result

    def frame(self, name):
        if name not in self.poses:
            raise KeyError(name)
        rotation, translation = self.pose_arrays(self.poses[name])
        stored = self.annotations["frames"].get(name)
        response = {
            "name": name,
            "originalStill": self.original_still,
            "overlayCamera": {
                "parameters": self.camera.params[:9].tolist(),
                "rayFov": self.sensor_ray_fov[::4].tolist(),
            } if self.original_still else None,
            "imageUrl": f"/images/{name}",
            "imageSize": self.summary["dataset"]["image_size"],
            "proposed": {
                "geometry": self.geometry(rotation, translation),
                "handles": self.handles(rotation, translation),
                "pose": self.poses[name],
            },
            "annotation": stored,
            "globalSummary": self.annotations.get("globalRefit"),
        }
        if stored and stored.get("refitPose") and stored.get("lineControlNoiseSet"):
            refit_rotation, refit_translation = self.pose_arrays(stored["refitPose"])
            response["refit"] = {
                "geometry": self.geometry(refit_rotation, refit_translation),
                "pose": stored["refitPose"],
                "metrics": stored.get("fitMetrics"),
            }
        global_summary = self.annotations.get("globalRefit")
        global_pose = stored.get("globalRefitPose") if stored else None
        if not global_pose and global_summary and name in self.sfm_poses:
            global_pose = self.pose_from_global_parameters(
                name, global_summary["parameters"]
            )
        if global_pose:
            global_rotation, global_translation = self.pose_arrays(global_pose)
            response["globalRefit"] = {
                "geometry": self.geometry(global_rotation, global_translation),
                "pose": global_pose,
                "metrics": stored.get("globalFitMetrics") if stored else None,
                "summary": global_summary,
            }
        return response

    @staticmethod
    def validate_points(points):
        result = {}
        expected = {"outer": 4, "inner": 4, "doubles": 2, "seam": 2}
        for name, count in expected.items():
            values = np.asarray(points.get(name), float)
            if values.shape != (count, 2) or not np.isfinite(values).all():
                raise ValueError(f"{name} must contain {count} finite image points")
            result[name] = values
        return result

    def save_frame(
        self, name, points, reviewed=False, line_controls=None, line_reliability=None,
        line_control_noise=None, line_control_noise_set=None,
    ):
        if name not in self.poses:
            raise KeyError(name)
        validated = self.validate_points(points)
        validated_controls = (
            self.validate_line_controls(line_controls) if line_controls is not None else None
        )
        validated_reliability = self.validate_line_reliability(line_reliability)
        validated_noise = self.validate_line_control_noise(line_control_noise)
        validated_noise_set = self.validate_line_control_noise_set(line_control_noise_set)
        with self.lock:
            geometry_changed = name not in self.annotations["frames"]
            existing = self.annotations["frames"].get(name, {})
            previous_points = existing.get("points")
            serialized_points = {key: value.tolist() for key, value in validated.items()}
            if previous_points is not None and previous_points != serialized_points:
                existing.pop("refitPose", None)
                existing.pop("fitMetrics", None)
                geometry_changed = True
            if validated_controls is not None:
                serialized_controls = {
                    key: value.tolist() for key, value in validated_controls.items()
                }
                if existing.get("lineControls") not in (None, serialized_controls):
                    existing.pop("refitPose", None)
                    existing.pop("fitMetrics", None)
                    geometry_changed = True
                existing["lineControls"] = serialized_controls
            serialized_reliability = {
                key: [bool(value) for value in values]
                for key, values in validated_reliability.items()
            }
            default_reliability = {
                key: [True, True] for key in LINE_CONTROL_KEYS
            }
            if existing.get("lineReliability", default_reliability) != serialized_reliability:
                existing.pop("refitPose", None)
                existing.pop("fitMetrics", None)
                geometry_changed = True
            existing["lineReliability"] = serialized_reliability
            serialized_noise = {
                key: [float(value) for value in values]
                for key, values in validated_noise.items()
            }
            default_noise = {
                key: [DEFAULT_CONTROL_NOISE_PX, DEFAULT_CONTROL_NOISE_PX]
                for key in LINE_CONTROL_KEYS
            }
            if existing.get("lineControlNoisePx", default_noise) != serialized_noise:
                existing.pop("refitPose", None)
                existing.pop("fitMetrics", None)
                geometry_changed = True
            existing["lineControlNoisePx"] = serialized_noise
            serialized_noise_set = {
                key: [bool(value) for value in values]
                for key, values in validated_noise_set.items()
            }
            default_noise_set = {
                key: [False, False] for key in LINE_CONTROL_KEYS
            }
            if existing.get("lineControlNoiseSet", default_noise_set) != serialized_noise_set:
                existing.pop("refitPose", None)
                existing.pop("fitMetrics", None)
                geometry_changed = True
            existing["lineControlNoiseSet"] = serialized_noise_set
            existing.update({
                "points": serialized_points,
                "reviewed": bool(reviewed),
                "updatedAt": datetime.now(timezone.utc).isoformat(),
            })
            self.annotations["frames"][name] = existing
            if geometry_changed and self.annotations.get("globalRefit"):
                self.annotations["globalRefit"]["stale"] = True
                self.annotations["globalRefit"]["staleAt"] = (
                    datetime.now(timezone.utc).isoformat()
                )
            self._save_annotations()
        return existing

    def fit_pose(
        self, name, points, reviewed=False, line_controls=None, line_reliability=None,
        line_control_noise=None, line_control_noise_set=None,
    ):
        targets = self.validate_points(points)
        controls = (
            self.validate_line_controls(line_controls)
            if line_controls is not None
            else self.initialize_line_controls(targets)
        )
        reliability = self.validate_line_reliability(line_reliability)
        control_noise = self.validate_line_control_noise(line_control_noise)
        noise_set = self.validate_line_control_noise_set(line_control_noise_set)
        active_controls = [
            (key, index)
            for key in LINE_CONTROL_KEYS
            for index in range(2)
            if reliability[key][index] and noise_set[key][index]
        ]
        active_lines = {key for key, _ in active_controls}
        if len(active_controls) < 8 or len(active_lines) < 4:
            raise ValueError(
                "At least 8 covariance-set, reliable control points across 4 lines are required to refit"
            )
        world_lines = self.world_line_samples()
        all_world = np.concatenate([world_lines[key] for key in LINE_CONTROL_KEYS])
        proposed_rotation, proposed_translation = self.pose_arrays(self.poses[name])
        rotation_vector = cv2.Rodrigues(proposed_rotation)[0][:, 0]
        initial = np.concatenate((rotation_vector, proposed_translation))

        active_noise = np.asarray([
            control_noise[key][index] for key, index in active_controls
        ])

        def residual(parameters, weighted=True):
            rotation = cv2.Rodrigues(parameters[:3])[0]
            camera_points = all_world @ rotation.T + parameters[3:]
            if np.any(camera_points[:, 2] <= 0.02):
                return np.full(len(active_controls) * 2, 1e4)
            projected = np.asarray(
                self.camera.img_from_cam(camera_points, check_cheirality=False)
            )
            values = []
            offset = 0
            for key in LINE_CONTROL_KEYS:
                count = len(world_lines[key])
                polyline = projected[offset:offset + count]
                offset += count
                for index, point in enumerate(controls[key]):
                    if reliability[key][index] and noise_set[key][index]:
                        point_residual = closest_polyline_residual(point, polyline)
                        if weighted:
                            point_residual = point_residual / control_noise[key][index]
                        values.extend(point_residual)
            return np.asarray(values)

        before_residual = residual(initial, weighted=False).reshape(-1, 2)
        starts = [initial]
        stored = self.annotations["frames"].get(name, {})
        if stored.get("refitPose"):
            stored_rotation, stored_translation = self.pose_arrays(stored["refitPose"])
            starts.append(np.concatenate((
                cv2.Rodrigues(stored_rotation)[0][:, 0], stored_translation
            )))
        candidates = []
        for start in starts:
            coarse = least_squares(
                residual, start, method="trf", loss="linear", max_nfev=220,
                xtol=1e-10, ftol=1e-10, gtol=1e-10,
            )
            refined = least_squares(
                residual, coarse.x, method="trf", loss="soft_l1", f_scale=1.5,
                max_nfev=320, xtol=1e-11, ftol=1e-11, gtol=1e-11,
            )
            candidates.append(refined)
        result = min(candidates, key=lambda candidate: np.mean(residual(candidate.x) ** 2))
        fitted_rotation = cv2.Rodrigues(result.x[:3])[0]
        fitted_translation = result.x[3:]
        after_residual = residual(result.x, weighted=False).reshape(-1, 2)
        before_norm = np.linalg.norm(before_residual, axis=1)
        after_norm = np.linalg.norm(after_residual, axis=1)
        before_weighted_norm = before_norm / active_noise
        after_weighted_norm = after_norm / active_noise
        proposed_center = -proposed_rotation.T @ proposed_translation
        fitted_center = -fitted_rotation.T @ fitted_translation
        metrics = {
            "fitMode": "line_controls",
            "pointCount": len(active_controls),
            "totalControlCount": len(LINE_CONTROL_KEYS) * 2,
            "excludedControlCount": len(LINE_CONTROL_KEYS) * 2 - len(active_controls),
            "unsetControlCount": int(sum(
                not noise_set[key][index]
                for key in LINE_CONTROL_KEYS for index in range(2)
            )),
            "reliableLineCount": len(active_lines),
            "beforeRmsPx": float(np.sqrt(np.mean(before_norm ** 2))),
            "beforeMedianPx": float(np.median(before_norm)),
            "beforeMaxPx": float(np.max(before_norm)),
            "beforeWeightedRmsSigma": float(
                np.sqrt(np.mean(before_weighted_norm ** 2))
            ),
            "afterRmsPx": float(np.sqrt(np.mean(after_norm ** 2))),
            "afterMedianPx": float(np.median(after_norm)),
            "afterMaxPx": float(np.max(after_norm)),
            "afterWeightedRmsSigma": float(
                np.sqrt(np.mean(after_weighted_norm ** 2))
            ),
            "meanControlNoisePx": float(np.mean(active_noise)),
            "minControlNoisePx": float(np.min(active_noise)),
            "maxControlNoisePx": float(np.max(active_noise)),
            "cameraCentreDeltaCm": float(np.linalg.norm(fitted_center - proposed_center) * 100),
            "rotationDeltaDeg": rotation_error_degrees(fitted_rotation, proposed_rotation),
            "optimizerEvaluations": int(result.nfev),
            "optimizerSuccess": bool(result.success),
        }
        pose = {
            "table_to_camera_rotation": fitted_rotation,
            "table_to_camera_translation_metres": fitted_translation,
            "camera_center_in_table_metres": fitted_center,
            "table_up_in_camera": fitted_rotation[:, 2],
            "estimated_net_centre_sag_m": 0.0,
        }
        serialized_reliability = {
            key: [bool(value) for value in values]
            for key, values in reliability.items()
        }
        serialized_noise = {
            key: [float(value) for value in values]
            for key, values in control_noise.items()
        }
        serialized_noise_set = {
            key: [bool(value) for value in values]
            for key, values in noise_set.items()
        }
        saved = self.save_frame(
            name, targets, reviewed, controls, serialized_reliability, serialized_noise,
            serialized_noise_set,
        )
        with self.lock:
            saved["refitPose"] = json.loads(json.dumps(pose, default=json_ready))
            saved["fitMetrics"] = metrics
            self._save_annotations()
        print(
            f"[fit] {name}: line-control RMS {metrics['beforeRmsPx']:.2f}px -> "
            f"{metrics['afterRmsPx']:.2f}px, centre delta "
            f"{metrics['cameraCentreDeltaCm']:.2f}cm",
            flush=True,
        )
        return {
            "geometry": self.geometry(fitted_rotation, fitted_translation),
            "pose": json.loads(json.dumps(pose, default=json_ready)),
            "metrics": metrics,
            "overall": self.overall_metrics(),
        }

    def fit_all_annotated(self):
        with self.lock:
            stored_frames = json.loads(json.dumps(self.annotations["frames"]))
            previous_global = self.annotations.get("globalRefit")

        world_lines = self.world_line_samples()
        all_world = np.concatenate([world_lines[key] for key in LINE_CONTROL_KEYS])
        entries = []
        skipped = {}
        for name in self.image_names:
            stored = stored_frames.get(name)
            if not stored or not stored.get("points") or name not in self.sfm_poses:
                continue
            try:
                points = self.validate_points(stored["points"])
                controls = (
                    self.validate_line_controls(stored["lineControls"])
                    if stored.get("lineControls") is not None
                    else self.initialize_line_controls(points)
                )
                reliability = self.validate_line_reliability(
                    stored.get("lineReliability")
                )
                noise = self.validate_line_control_noise(
                    stored.get("lineControlNoisePx")
                )
                noise_set = self.validate_line_control_noise_set(
                    stored.get("lineControlNoiseSet")
                )
            except (TypeError, ValueError) as error:
                skipped[name] = str(error)
                continue
            active = [
                (key, index)
                for key in LINE_CONTROL_KEYS
                for index in range(2)
                if reliability[key][index] and noise_set[key][index]
            ]
            if len(active) < 8:
                skipped[name] = "fewer than 8 covariance-set, reliable controls"
                continue
            sfm = self.sfm_poses[name]
            entries.append({
                "name": name,
                "controls": controls,
                "reliability": reliability,
                "noise": noise,
                "noiseSet": noise_set,
                "active": active,
                "rotation": np.asarray(sfm["world_to_camera_rotation"], float),
                "translation": np.asarray(sfm["world_to_camera_translation"], float),
            })

        if len(entries) < 2:
            raise ValueError(
                "At least two annotated images with 8 covariance-set, reliable controls each are required"
            )

        alignment = self.summary["table_alignment"]
        initial_rotation = np.column_stack((
            alignment["axis_x"], alignment["axis_y"], alignment["axis_z"]
        ))
        initial_center = np.asarray(alignment["center"], float)
        initial_scale = float(alignment["world_units_per_metre"])
        initial = np.concatenate((
            cv2.Rodrigues(initial_rotation)[0][:, 0],
            initial_center,
            [math.log(initial_scale)],
        ))

        def unpack(parameters):
            return (
                cv2.Rodrigues(parameters[:3])[0],
                parameters[3:6],
                math.exp(parameters[6]),
            )

        def entry_residual(entry, parameters, weighted=True):
            table_to_world_rotation, center, scale = unpack(parameters)
            world_points = all_world @ table_to_world_rotation.T * scale + center
            camera_points = (
                world_points @ entry["rotation"].T + entry["translation"]
            )
            if np.any(camera_points[:, 2] <= 0.02):
                return np.full(len(entry["active"]) * 2, 1e4)
            projected = np.asarray(
                self.camera.img_from_cam(camera_points, check_cheirality=False)
            )
            values = []
            offset = 0
            for key in LINE_CONTROL_KEYS:
                count = len(world_lines[key])
                polyline = projected[offset:offset + count]
                offset += count
                for index, point in enumerate(entry["controls"][key]):
                    if (
                        entry["reliability"][key][index]
                        and entry["noiseSet"][key][index]
                    ):
                        value = closest_polyline_residual(point, polyline)
                        if weighted:
                            value = value / entry["noise"][key][index]
                        values.extend(value)
            return np.asarray(values)

        def residual(parameters):
            return np.concatenate([
                entry_residual(entry, parameters, weighted=True)
                for entry in entries
            ])

        starts = [initial]
        if previous_global and previous_global.get("parameters"):
            parameters = previous_global["parameters"]
            starts.append(np.asarray(parameters, float))
        lower = np.full(7, -np.inf)
        upper = np.full(7, np.inf)
        lower[6] = math.log(initial_scale * 0.25)
        upper[6] = math.log(initial_scale * 4.0)
        candidates = []
        for start in starts:
            coarse = least_squares(
                residual, start, bounds=(lower, upper), method="trf", loss="linear",
                max_nfev=350, xtol=1e-10, ftol=1e-10, gtol=1e-10,
            )
            refined = least_squares(
                residual, coarse.x, bounds=(lower, upper), method="trf",
                loss="soft_l1", f_scale=1.5, max_nfev=500,
                xtol=1e-11, ftol=1e-11, gtol=1e-11,
            )
            candidates.append(refined)
        result = min(candidates, key=lambda candidate: np.mean(residual(candidate.x) ** 2))
        table_to_world_rotation, center, scale = unpack(result.x)

        frame_results = {}
        all_before_norm = []
        all_after_norm = []
        all_before_weighted = []
        all_after_weighted = []
        for entry in entries:
            before_raw = entry_residual(entry, initial, weighted=False).reshape(-1, 2)
            after_raw = entry_residual(entry, result.x, weighted=False).reshape(-1, 2)
            before_norm = np.linalg.norm(before_raw, axis=1)
            after_norm = np.linalg.norm(after_raw, axis=1)
            active_noise = np.asarray([
                entry["noise"][key][index] for key, index in entry["active"]
            ])
            before_weighted = before_norm / active_noise
            after_weighted = after_norm / active_noise
            all_before_norm.extend(before_norm)
            all_after_norm.extend(after_norm)
            all_before_weighted.extend(before_weighted)
            all_after_weighted.extend(after_weighted)

            camera_rotation = entry["rotation"] @ table_to_world_rotation
            camera_translation = (
                entry["rotation"] @ center + entry["translation"]
            ) / scale
            camera_center = -camera_rotation.T @ camera_translation
            proposed_rotation, proposed_translation = self.pose_arrays(
                self.poses[entry["name"]]
            )
            proposed_center = -proposed_rotation.T @ proposed_translation
            metrics = {
                "fitMode": "global_sfm_table",
                "pointCount": len(entry["active"]),
                "excludedControlCount": 20 - len(entry["active"]),
                "unsetControlCount": int(sum(
                    not entry["noiseSet"][key][index]
                    for key in LINE_CONTROL_KEYS for index in range(2)
                )),
                "beforeRmsPx": float(np.sqrt(np.mean(before_norm ** 2))),
                "afterRmsPx": float(np.sqrt(np.mean(after_norm ** 2))),
                "afterMedianPx": float(np.median(after_norm)),
                "afterMaxPx": float(np.max(after_norm)),
                "beforeWeightedRmsSigma": float(
                    np.sqrt(np.mean(before_weighted ** 2))
                ),
                "afterWeightedRmsSigma": float(
                    np.sqrt(np.mean(after_weighted ** 2))
                ),
                "meanControlNoisePx": float(np.mean(active_noise)),
                "cameraCentreDeltaCm": float(
                    np.linalg.norm(camera_center - proposed_center) * 100
                ),
                "rotationDeltaDeg": rotation_error_degrees(
                    camera_rotation, proposed_rotation
                ),
            }
            pose = {
                "table_to_camera_rotation": camera_rotation,
                "table_to_camera_translation_metres": camera_translation,
                "camera_center_in_table_metres": camera_center,
                "table_up_in_camera": camera_rotation[:, 2],
                "estimated_net_centre_sag_m": 0.0,
            }
            frame_results[entry["name"]] = {"pose": pose, "metrics": metrics}

        all_before_norm = np.asarray(all_before_norm)
        all_after_norm = np.asarray(all_after_norm)
        all_before_weighted = np.asarray(all_before_weighted)
        all_after_weighted = np.asarray(all_after_weighted)
        summary = {
            "fitMode": "global_sfm_table",
            "frameCount": len(entries),
            "pointCount": int(len(all_after_norm)),
            "includedFrames": [entry["name"] for entry in entries],
            "skippedFrames": skipped,
            "beforeRmsPx": float(np.sqrt(np.mean(all_before_norm ** 2))),
            "afterRmsPx": float(np.sqrt(np.mean(all_after_norm ** 2))),
            "afterMedianPx": float(np.median(all_after_norm)),
            "afterMaxPx": float(np.max(all_after_norm)),
            "beforeWeightedRmsSigma": float(
                np.sqrt(np.mean(all_before_weighted ** 2))
            ),
            "afterWeightedRmsSigma": float(
                np.sqrt(np.mean(all_after_weighted ** 2))
            ),
            "worldUnitsPerMetre": scale,
            "tableCenterWorld": center,
            "tableToWorldRotation": table_to_world_rotation,
            "parameters": result.x,
            "optimizerEvaluations": int(result.nfev),
            "optimizerSuccess": bool(result.success),
            "stale": False,
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        with self.lock:
            for frame in self.annotations["frames"].values():
                frame.pop("globalRefitPose", None)
                frame.pop("globalFitMetrics", None)
            for name, value in frame_results.items():
                frame = self.annotations["frames"][name]
                frame["globalRefitPose"] = json.loads(
                    json.dumps(value["pose"], default=json_ready)
                )
                frame["globalFitMetrics"] = value["metrics"]
            self.annotations["globalRefit"] = json.loads(
                json.dumps(summary, default=json_ready)
            )
            self._save_annotations()

        print(
            f"[fit-all] {len(entries)} frames: RMS {summary['beforeRmsPx']:.2f}px -> "
            f"{summary['afterRmsPx']:.2f}px, scale {scale:.5f} world units/m",
            flush=True,
        )
        return {
            "summary": json.loads(json.dumps(summary, default=json_ready)),
            "frames": {
                name: {
                    "geometry": self.geometry(
                        value["pose"]["table_to_camera_rotation"],
                        value["pose"]["table_to_camera_translation_metres"],
                    ),
                    "pose": json.loads(json.dumps(value["pose"], default=json_ready)),
                    "metrics": value["metrics"],
                }
                for name, value in frame_results.items()
            },
        }

    def overall_metrics(self):
        reviewed = []
        for name, frame in self.annotations["frames"].items():
            if (
                frame.get("reviewed")
                and frame.get("fitMetrics")
                and frame.get("lineControlNoiseSet")
            ):
                reviewed.append((name, frame["fitMetrics"]))
        if not reviewed:
            return {"reviewedFrames": 0, "totalFrames": len(self.image_names)}
        return {
            "reviewedFrames": len(reviewed),
            "totalFrames": len(self.image_names),
            "beforeRmsMedianPx": float(np.median([item[1]["beforeRmsPx"] for item in reviewed])),
            "afterRmsMedianPx": float(np.median([item[1]["afterRmsPx"] for item in reviewed])),
            "cameraCentreDeltaMedianCm": float(
                np.median([item[1]["cameraCentreDeltaCm"] for item in reviewed])
            ),
            "rotationDeltaMedianDeg": float(
                np.median([item[1]["rotationDeltaDeg"] for item in reviewed])
            ),
        }

    def manifest(self):
        frames = self.annotations["frames"]
        return {
            "images": self.image_names,
            "imageSize": self.summary["dataset"]["image_size"],
            "cameraModel": self.camera.model_name,
            "runId": self.annotations.get("runId", "legacy-run"),
            "runLabel": self.annotations.get("runLabel", "Legacy annotation run"),
            "createdAt": self.annotations.get("createdAt"),
            "annotated": [name for name in self.image_names if name in frames],
            "reviewed": [name for name in self.image_names if frames.get(name, {}).get("reviewed")],
            "overall": self.overall_metrics(),
            "shortcuts": {
                "previousNext": "Left / Right",
                "refit": "R or Enter",
                "toggleRefit": "G",
                "review": "M",
                "reset": "Escape",
            },
        }


class Handler(BaseHTTPRequestHandler):
    store: AnnotationStore = None

    def log_message(self, fmt, *args):
        sys.stdout.write("[http] " + fmt % args + "\n")

    def send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, default=json_ready).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        if not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/manifest":
            self.send_json(self.store.manifest())
            return
        if parsed.path.startswith("/api/frame/"):
            name = unquote(parsed.path.removeprefix("/api/frame/"))
            try:
                self.send_json(self.store.frame(name))
            except KeyError:
                self.send_error(HTTPStatus.NOT_FOUND)
            return
        if parsed.path.startswith("/images/"):
            name = Path(unquote(parsed.path.removeprefix("/images/"))).name
            if name not in self.store.image_names:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self.send_file(self.store.images / name)
            return
        relative = "index.html" if parsed.path in {"", "/"} else parsed.path.lstrip("/")
        path = (self.store.static / relative).resolve()
        if self.store.static not in path.parents and path != self.store.static:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        self.send_file(path)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length))
            if self.path == "/api/annotations":
                saved = self.store.save_frame(
                    payload["name"], payload["points"], payload.get("reviewed", False),
                    payload.get("lineControls"), payload.get("lineReliability"),
                    payload.get("lineControlNoisePx"), payload.get("lineControlNoiseSet"),
                )
                self.send_json({"saved": saved, "overall": self.store.overall_metrics()})
                return
            if self.path == "/api/refit":
                result = self.store.fit_pose(
                    payload["name"], payload["points"], payload.get("reviewed", False),
                    payload.get("lineControls"), payload.get("lineReliability"),
                    payload.get("lineControlNoisePx"), payload.get("lineControlNoiseSet"),
                )
                self.send_json(result)
                return
            if self.path == "/api/refit-all":
                self.send_json(self.store.fit_all_annotated())
                return
            if self.path == "/api/new-run":
                result = self.store.new_run(payload.get("label"))
                result["manifest"] = self.store.manifest()
                self.send_json(result)
                return
            self.send_error(HTTPStatus.NOT_FOUND)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except Exception as error:
            self.send_json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    return parser.parse_args()


def main():
    args = parse_args()
    store = AnnotationStore(args.images, args.artifacts)
    Handler.store = store
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Table calibration annotator: http://{args.host}:{args.port}", flush=True)
    print(f"Images: {store.images}", flush=True)
    print(f"Annotations: {store.annotation_path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
