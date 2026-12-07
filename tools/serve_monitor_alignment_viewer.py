#!/usr/bin/env python3
"""Local review server for synthetic monitor alignment fits."""
from __future__ import annotations

import argparse
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from time import perf_counter
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from synthetic_monitor_geometry import camera_to_display_map, look_at
from fit_synthetic_monitor_alignment import (camera_matrix, display_outline_points,
                                             boundary_observation_confidence,
                                             observed_screen_signed_distance,
                                             projected_boundary_visibility,
                                             projected_boundary_distance,
                                             _capture_sampling_factor,
                                             _supersampled_camera_matrix,
                                             _downsample_capture_prediction)
from monitor_photometric_models import (render_monitor_target, evaluate_noise_model_arrays,
                                         quantized_ggd_nll)
from monitor_shared_flow import (estimate_shared_backward_flow, flow_visualization,
                                 warp_with_backward_flow)
from monitor_view_response import (center_view_cosine, response_affine,
                                   local_surface_view_angles)
from monitor_edge_response import apply_edge_response, distance_inside_mask
from monitor_image_pyramid import scaled_camera_parameters
try:
    from .monitor_camera_calibration import surface_points
except ImportError:
    from monitor_camera_calibration import surface_points


class Review:
    def __init__(self, dataset_path: Path, fit_path: Path, *,
                 allow_dataset_override=False, compute_all_metrics=True):
        self.root = dataset_path.resolve()
        fit_path = fit_path.resolve()
        self.dataset = json.loads((self.root / "dataset.json").read_text())
        self.fit = json.loads(fit_path.read_text())
        self.view_response_model = self.fit.get("viewResponseModel")
        self.edge_response_model = self.fit.get("edgeResponseModel")
        if self.edge_response_model is not None:
            expected_size = self.edge_response_model.get("cameraImageSize")
            if expected_size is not None and list(expected_size) != list(self.dataset["camera"]["imageSize"]):
                raise ValueError("The edge-response model image size does not match the dataset.")
        sweep_path = fit_path.with_name("boundary-weight-sweep.json")
        self.boundary_weight_sweep = (json.loads(sweep_path.read_text())
                                      if sweep_path.exists() else None)
        if self.fit["sourceDataset"] != str(self.root):
            if not allow_dataset_override:
                raise ValueError("The fit and dataset paths do not match.")
            fit_dataset_path = Path(self.fit["sourceDataset"]).resolve() / "dataset.json"
            if not fit_dataset_path.is_file():
                raise ValueError("The fit source dataset is unavailable for compatibility checking.")
            fit_dataset = json.loads(fit_dataset_path.read_text())
            compatible_fields = ("camera", "display", "poses", "imageFormation",
                                 "photometricModelsByProfile", "noiseModelsByProfile",
                                 "captureSourceProfile")
            for field in compatible_fields:
                if fit_dataset.get(field) != self.dataset.get(field):
                    raise ValueError(
                        f"Dataset override is incompatible: {field} differs from the fit source.")
        self.rows = {(row["pose"], row["patternId"]): row for row in self.dataset["captures"]}
        split = self.fit.get("withinPosePatternSplit", {})
        self.training_pattern_ids_by_pose = {
            int(pose): set(pattern_ids)
            for pose, pattern_ids in split.get("trainingPatternIdsByPose", {}).items()
        }
        self.display_outline = display_outline_points(self.dataset["display"])
        self.local_refined_poses = {
            int(item["pose"]): item["refinedPose"]
            for item in self.fit.get("heldOutPoseLocalRefinements", [])
            if item.get("refinedPose") is not None
        }
        self.local_photometric_by_pose = {
            int(item["pose"]): item["photometricAffine"]
            for item in self.fit.get("heldOutPoseLocalRefinements", [])
            if item.get("photometricAffine") is not None
        }
        self.image_boundary_summaries = {}
        fitted_initial = self.fit.get("initialPoseParameters", {})
        self.poses = {}
        for row in self.dataset["poses"]:
            pose_id = row["id"]
            initial = fitted_initial.get(str(pose_id))
            if initial is not None:
                self.poses[pose_id] = (np.asarray(initial["rotationVector"], dtype=np.float64),
                                       np.asarray(initial["translationVector"], dtype=np.float64))
            elif "initialRotationVector" in row and "initialTranslationVector" in row:
                self.poses[pose_id] = (np.asarray(row["initialRotationVector"], dtype=np.float64),
                                       np.asarray(row["initialTranslationVector"], dtype=np.float64))
            else:
                self.poses[pose_id] = look_at(np.asarray(row["positionMm"], dtype=np.float64),
                                              np.zeros(3, dtype=np.float64))
        self.iterations = []
        if self.fit.get("strategy") == "image-pyramid":
            base_width, base_height = map(int, self.dataset["camera"]["imageSize"])
            for stage in self.fit["imagePyramid"]["stages"]:
                stage_fit = (self.fit if stage["factor"] == 1 else
                             json.loads((fit_path.parent / stage["fitPath"]).read_text()))
                stage_width, stage_height = map(int, stage["cameraImageSize"])
                scale_x, scale_y = base_width / stage_width, base_height / stage_height
                for item in stage_fit["history"]:
                    converted = dict(item, stage=f"image {stage['factor']}x")
                    converted["cameraParameters"] = scaled_camera_parameters(
                        item["cameraParameters"], scale_x, scale_y)
                    self.iterations.append(converted)
        elif self.fit.get("strategy") == "progressive":
            for stage in self.fit["stages"]:
                stage_fit = json.loads((fit_path.parent / stage["fitPath"]).read_text())
                self.iterations.extend(dict(item, stage=stage["name"])
                                       for item in stage_fit["history"])
        elif self.fit.get("strategy") == "coarse-to-fine":
            coarse_path = fit_path.parent / "coarse-stage" / "fit.json"
            coarse_fit = json.loads(coarse_path.read_text())
            self.iterations.extend(dict(item, stage="coarse band 1") for item in coarse_fit["history"])
        self.iterations.extend(dict(item, stage="joint bands") for item in self.fit["history"])
        last = self.iterations[-1]
        camera_matches = np.allclose(last["cameraParameters"],
                                     self.fit["fittedCameraParameters"], rtol=0, atol=1e-8)
        pose_matches = (not self.fit.get("fitPoses") or
                        last.get("poseParameters") == self.fit["fittedPoseParameters"])
        if not (camera_matches and pose_matches):
            entry = {"evaluation": self.fit["evaluations"], "stage": "joint bands",
                     "seconds": self.fit["elapsedSeconds"],
                     "rmsCode": self.fit["finalRmsCode"],
                     "cameraParameters": self.fit["fittedCameraParameters"]}
            if "finalObjectiveRmsCode" in self.fit:
                entry["objectiveRmsCode"] = self.fit["finalObjectiveRmsCode"]
            if self.fit.get("fitPoses"):
                entry["poseParameters"] = self.fit["fittedPoseParameters"]
            self.iterations.append(entry)
        # Startup needs sortable image/edge KPIs for every capture. The raw-frame
        # GGD likelihood is expensive and only relevant for the selected capture,
        # so calculate it on the metrics endpoint rather than for all rows here.
        if compute_all_metrics:
            self.initial_scores = {key: self.metrics(*key, 0, include_likelihood=False)["rmsCode"]
                                  for key in self.rows}
            self.final_metrics = {key: self.metrics(*key, len(self.iterations) - 1,
                                                    include_likelihood=False)
                                  for key in self.rows}
            self.final_scores = {key: metrics["rmsCode"]
                                 for key, metrics in self.final_metrics.items()}
        else:
            self.initial_scores = {}
            self.final_metrics = {}
            self.final_scores = {}

    def _pose_values(self, pose, iteration, pose_fit="global"):
        pose_parameters = self.iterations[iteration].get("poseParameters", {}).get(str(pose))
        rotation, translation = (self.poses[pose] if pose_parameters is None else
                                 (pose_parameters["rotationVector"], pose_parameters["translationVector"]))
        if pose_fit == "local" and pose in self.local_refined_poses:
            pose_parameters = self.local_refined_poses[pose]
            rotation, translation = pose_parameters["rotationVector"], pose_parameters["translationVector"]
        return np.asarray(rotation, dtype=np.float64), np.asarray(translation, dtype=np.float64)

    @lru_cache(maxsize=18)
    def _map(self, pose, iteration, pose_fit="global", sampling_factor=1,
             camera_parameters_key=None):
        camera = self.dataset["camera"]
        display = self.dataset["display"]
        rotation, translation = self._pose_values(pose, iteration, pose_fit)
        parameters = (self.iterations[iteration]["cameraParameters"]
                      if camera_parameters_key is None else camera_parameters_key)
        fitted_k = camera_matrix(parameters)
        scaled_k = _supersampled_camera_matrix(fitted_k, sampling_factor)
        scaled_size = tuple(int(dimension * sampling_factor)
                            for dimension in camera["imageSize"])
        return camera_to_display_map(
            scaled_k, camera["distortionOpenCV"], rotation, translation, scaled_size,
            display["pixels"], display["physicalSizeMm"], display["radiusMm"])

    @lru_cache(maxsize=6)
    def _unwrapped_map(self, pose, iteration, pose_fit="global"):
        """Map a flat monitor-space raster into the selected camera image."""
        camera = self.dataset["camera"]
        display = self.dataset["display"]
        display_width, display_height = map(int, display["pixels"])
        # Keep browser payloads manageable for 4K monitor captures while
        # retaining the display's native aspect ratio and subpixel geometry.
        scale = min(1.0, 1920.0 / max(display_width, display_height))
        output_width = max(1, int(round(display_width * scale)))
        output_height = max(1, int(round(display_height * scale)))
        u, v = np.meshgrid(np.arange(output_width, dtype=np.float64),
                           np.arange(output_height, dtype=np.float64))
        display_pixels = np.column_stack((
            (u.ravel() + 0.5) * display_width / output_width - 0.5,
            (v.ravel() + 0.5) * display_height / output_height - 0.5))
        points = surface_points(display_pixels, display["pixels"],
                                display["physicalSizeMm"], display["radiusMm"])
        rotation, translation = self._pose_values(pose, iteration, pose_fit)
        camera_parameters = self.iterations[iteration]["cameraParameters"]
        projected = cv2.projectPoints(
            points, rotation, translation, camera_matrix(camera_parameters),
            np.asarray(camera["distortionOpenCV"], dtype=np.float64))[0].reshape(
                output_height, output_width, 2)
        map_x = projected[..., 0].astype(np.float32)
        map_y = projected[..., 1].astype(np.float32)
        camera_width, camera_height = map(int, camera["imageSize"])
        valid = (np.isfinite(map_x) & np.isfinite(map_y) &
                 (map_x >= 0) & (map_x < camera_width - 1) &
                 (map_y >= 0) & (map_y < camera_height - 1))
        map_x[~valid] = -1
        map_y[~valid] = -1
        return map_x, map_y

    @lru_cache(maxsize=80)
    def _measurement(self, pose, pattern):
        path = self.root / self.rows[(pose, pattern)]["burstPath"]
        with np.load(path) as data:
            if "robustMean" in data:
                return data["robustMean"].astype(np.float32)
            return data["frames"].astype(np.float32).mean(axis=0)

    def _exposure_pair(self, pose, pattern, compare_pattern):
        """Validate that two captures share a pose and displayed target."""
        primary_key = (pose, pattern)
        compare_key = (pose, compare_pattern)
        if primary_key not in self.rows or compare_key not in self.rows:
            raise ValueError("Unknown exposure comparison capture.")
        primary = self.rows[primary_key]
        compare = self.rows[compare_key]
        primary_target = primary.get("targetPatternId", pattern)
        compare_target = compare.get("targetPatternId", compare_pattern)
        if primary_target != compare_target:
            raise ValueError("Exposure comparison captures must show the same target pattern.")
        if (primary.get("exposureTimeNs"), primary.get("iso")) == (
                compare.get("exposureTimeNs"), compare.get("iso")):
            raise ValueError("Exposure comparison captures must use different exposure/ISO settings.")
        return primary, compare

    def exposure_difference_metrics(self, pose, pattern, compare_pattern):
        """Measure the raw A-minus-B capture difference on the fixed pose mask."""
        self._exposure_pair(pose, pattern, compare_pattern)
        first = self._measurement(pose, pattern)
        second = self._measurement(pose, compare_pattern)
        if first.shape != second.shape:
            raise ValueError("Exposure comparison images must have matching dimensions.")
        difference = first - second
        values = difference[self._mask(pose)]
        if not values.size:
            raise ValueError("Exposure comparison scoring mask is empty.")
        return {"pose": int(pose), "patternId": pattern,
                "comparePatternId": compare_pattern,
                "targetPatternId": self.rows[(pose, pattern)].get("targetPatternId", pattern),
                "rmsCode": float(np.sqrt(np.mean(values * values))),
                "biasCode": float(np.mean(values)),
                "p95AbsCode": float(np.quantile(np.abs(values), 0.95)),
                "scoredPixels": int(values.size),
                "differenceDefinition": "measured A minus measured B; fixed pose scoring mask"}

    @lru_cache(maxsize=2)
    def _frames(self, pose, pattern):
        path = self.root / self.rows[(pose, pattern)]["burstPath"]
        with np.load(path) as data:
            if "frames" not in data:
                return None
            return data["frames"].astype(np.float32)

    @lru_cache(maxsize=80)
    def _source(self, pose, pattern):
        return cv2.imread(str(self.root / self.rows[(pose, pattern)]["targetPath"]),
                          cv2.IMREAD_GRAYSCALE)

    @lru_cache(maxsize=4)
    def _mask(self, pose):
        sample = next(row for row in self.dataset["captures"] if row["pose"] == pose)
        mask = cv2.imread(str(self.root / sample["scoringMaskPath"]), cv2.IMREAD_GRAYSCALE) > 0
        boundary_band_px = int(self.fit.get("boundaryBandPx", 0))
        if boundary_band_px:
            size = 2 * boundary_band_px + 1
            mask = cv2.dilate(mask.astype(np.uint8), np.ones((size, size), np.uint8)) > 0
        return mask

    @lru_cache(maxsize=24)
    def _truth_screen_mask(self, pose):
        """Return synthetic truth or an image-derived reference screen footprint."""
        pose_row = next(row for row in self.dataset["poses"] if row["id"] == pose)
        if "truthRotationVector" not in pose_row:
            capture_row = next((row for row in self.dataset["captures"]
                                if row["pose"] == pose and row.get("observedScreenMaskPath")), None)
            if capture_row is None:
                expected = self._mask(pose)
                boundary_rows = [{"measurement": self._measurement(pose, row["patternId"])}
                                 for row in self.dataset["captures"] if row["pose"] == pose]
                observation_distance, summary = observed_screen_signed_distance(
                    boundary_rows,
                    expected_aspect=(self.dataset["display"]["physicalSizeMm"][0] /
                                     self.dataset["display"]["physicalSizeMm"][1]),
                    expected_screen_mask=expected)
                self.image_boundary_summaries[pose] = summary
                # Across-pattern variation can select the calibration texture
                # inside the panel instead of the panel edge. Do not present a
                # weak segmentation as a measured screen boundary: that creates
                # a convincing but false rectangular residual in the viewer.
                if (observation_distance is None or
                        boundary_observation_confidence(summary) < 0.05):
                    return None
                return observation_distance > 0
            image = cv2.imread(str(self.root / capture_row["observedScreenMaskPath"]),
                               cv2.IMREAD_GRAYSCALE)
            return image > 0 if image is not None else None
        if "cameraMatrix" not in self.dataset["camera"]:
            return None
        camera = self.dataset["camera"]
        display = self.dataset["display"]
        _, _, valid = camera_to_display_map(
            np.asarray(camera["cameraMatrix"], dtype=np.float64),
            camera["distortionOpenCV"], pose_row["truthRotationVector"],
            pose_row["truthTranslationVector"], camera["imageSize"],
            display["pixels"], display["physicalSizeMm"], display["radiusMm"])
        return valid

    @lru_cache(maxsize=24)
    def _boundary_reference_mask(self, pose):
        """Best available screen footprint for edge-local residual inspection."""
        reference = self._truth_screen_mask(pose)
        return self._mask(pose) if reference is None else reference

    def prediction(self, pose, pattern, iteration, pose_fit="global",
                   camera_parameters=None, image_scale=1.0):
        image_scale = float(image_scale)
        if not np.isfinite(image_scale) or not 0 < image_scale <= 1:
            raise ValueError("Prediction image scale must be in (0, 1].")
        capture_factor = _capture_sampling_factor(self.dataset)
        sampling_factor = capture_factor * image_scale
        camera_parameters_key = (None if camera_parameters is None else
                                 tuple(map(float, camera_parameters)))
        map_x, map_y, _ = self._map(pose, iteration, pose_fit, sampling_factor,
                                    camera_parameters_key)
        sigma = self.dataset["imageFormation"]["sigmaPx"]
        row = self.rows[(pose, pattern)]
        photometric_model = self.dataset.get("photometricModelsByProfile", {}).get(
            row.get("processingProfileId"))
        local_angle_model = self.fit.get("localAngleResponseModel")
        angle_x = angle_y = None
        if local_angle_model is not None:
            rotation, translation = self._pose_values(pose, iteration, pose_fit)
            display = self.dataset["display"]
            angle_x, angle_y, _ = local_surface_view_angles(
                map_x, map_y, rotation, translation, display["pixels"],
                display["physicalSizeMm"], display["radiusMm"])
        prediction = render_monitor_target(
            self._source(pose, pattern), map_x, map_y,
            tuple(max(1, int(round(dimension * sampling_factor)))
                  for dimension in self.dataset["camera"]["imageSize"]),
            sigma_px=sigma * sampling_factor, photometric_model=photometric_model,
            local_angle_model=local_angle_model, angle_x=angle_x, angle_y=angle_y)
        output_size = tuple(max(1, int(round(dimension * image_scale)))
                            for dimension in self.dataset["camera"]["imageSize"])
        if prediction.shape[1::-1] != output_size:
            prediction = cv2.resize(prediction, output_size, interpolation=cv2.INTER_AREA)
        if self.view_response_model is not None:
            rotation, translation = self._pose_values(pose, iteration, pose_fit)
            gain, offset = response_affine(self.view_response_model, rotation, translation)
            screen_mask = self._map(pose, iteration, pose_fit, image_scale,
                                    camera_parameters_key)[2] > 0
            corrected = np.clip(np.rint(
                gain * prediction.astype(np.float32) + offset), 0, 255).astype(np.uint8)
            prediction = prediction.copy()
            prediction[screen_mask] = corrected[screen_mask]
        if self.edge_response_model is not None:
            screen_mask = self._map(pose, iteration, pose_fit, image_scale,
                                    camera_parameters_key)[2] > 0
            edge_distance = distance_inside_mask(screen_mask) / image_scale
            edge_distance[~screen_mask] = max(self.edge_response_model["distanceBinEdgesPx"]) + 1.0
            prediction = np.clip(np.rint(apply_edge_response(
                prediction, edge_distance, self.edge_response_model)), 0, 255).astype(np.uint8)
        affine = self.local_photometric_by_pose.get(pose) if pose_fit == "local" else None
        if affine is not None:
            screen_mask = self._map(pose, iteration, pose_fit, image_scale,
                                    camera_parameters_key)[2] > 0
            corrected = np.clip(np.rint(
                float(affine["gain"]) * prediction.astype(np.float32) +
                float(affine["offsetCode"])), 0, 255).astype(np.uint8)
            prediction = prediction.copy()
            prediction[screen_mask] = corrected[screen_mask]
        return prediction

    def metrics(self, pose, pattern, iteration, pose_fit="global", include_likelihood=True):
        measured = self._measurement(pose, pattern)
        predicted = self.prediction(pose, pattern, iteration, pose_fit)
        mask = self._mask(pose)
        difference = measured - predicted
        residual = difference[mask]
        excluded = difference[~mask]
        result = {"rmsCode": float(np.sqrt(np.mean(residual * residual))),
                  "biasCode": float(np.mean(residual)),
                  "p95AbsCode": float(np.quantile(np.abs(residual), 0.95)),
                  "scoredPixels": int(mask.sum()),
                  "excludedRmsCode": (float(np.sqrt(np.mean(excluded * excluded)))
                                      if excluded.size else None),
                  "excludedBiasCode": float(np.mean(excluded)) if excluded.size else None,
                  "excludedPixels": int((~mask).sum())}
        histogram_edges = np.linspace(-128.0, 128.0, 65)
        histogram_counts, _ = np.histogram(residual, bins=histogram_edges)
        result["residualHistogram"] = {
            "binEdgesCode": histogram_edges.tolist(),
            "counts": histogram_counts.astype(np.int64).tolist(),
            "underflow": int(np.count_nonzero(residual < histogram_edges[0])),
            "overflow": int(np.count_nonzero(residual > histogram_edges[-1])),
            "samples": int(residual.size),
        }
        affine = self.local_photometric_by_pose.get(pose) if pose_fit == "local" else None
        if affine is not None:
            result["localPhotometricGain"] = float(affine["gain"])
            result["localPhotometricOffsetCode"] = float(affine["offsetCode"])
        if self.view_response_model is not None:
            rotation, translation = self._pose_values(pose, iteration, pose_fit)
            gain, offset = response_affine(self.view_response_model, rotation, translation)
            result["sharedViewResponseGain"] = gain
            result["sharedViewResponseOffsetCode"] = offset
            result["sharedViewCosine"] = center_view_cosine(rotation, translation)
        profile = self.rows[(pose, pattern)].get("processingProfileId")
        noise_model = self.dataset.get("noiseModelsByProfile", {}).get(profile)
        frames = self._frames(pose, pattern) if noise_model and include_likelihood else None
        if noise_model and frames is not None:
            gx = cv2.Sobel(predicted, cv2.CV_32F, 1, 0, ksize=3, scale=1 / 8) / 255.0
            gy = cv2.Sobel(predicted, cv2.CV_32F, 0, 1, ksize=3, scale=1 / 8) / 255.0
            mu, alpha, beta = evaluate_noise_model_arrays(noise_model, predicted, gx, gy)
            support = mask & (predicted > 4) & (predicted < 250)
            observed = frames[:, support]
            valid = (observed > 0) & (observed < 255)
            residual_frames = observed - predicted[support][None, :]
            losses = quantized_ggd_nll(
                residual_frames, mu[support][None, :], alpha[support][None, :],
                beta[support][None, :], quantization_step=1.0, reduction="none")
            result["conditionalGgdNllNatsPerFrameObservation"] = (
                float(np.mean(losses[valid])) if np.any(valid) else None)
            result["conditionalGgdObservations"] = int(valid.sum())
        fitted_observation = self.fit.get("screenBoundaryObservations", {}).get(str(pose), {})
        capture_row = next((row for row in self.dataset["captures"]
                            if row["pose"] == pose and row.get("observedScreenMaskPath")), None)
        result["boundarySourceSignal"] = (
            capture_row.get("observedScreenMaskSourceSignal", fitted_observation.get("sourceSignal"))
            if capture_row else fitted_observation.get("sourceSignal"))
        result["boundarySeparationScore"] = (
            capture_row.get("observedScreenMaskSeparationScore", fitted_observation.get("separationScore"))
            if capture_row else fitted_observation.get("separationScore"))
        edge_observation = self.fit.get("screenBoundaryEdgePointsByPose", {}).get(str(pose))
        edge_summary = edge_observation.get("summary", {}) if edge_observation else {}
        result["boundaryFitConfidence"] = edge_summary.get(
            "meanConfidence", fitted_observation.get("fitConfidence"))
        result["boundaryVisibleOutlineSamples"] = fitted_observation.get("fitVisibleOutlineSamples")
        result["boundaryVisibleOutlineSamples"] = edge_summary.get(
            "fitVisibleOutlineSamples", result["boundaryVisibleOutlineSamples"])
        result["initialBoundaryRmsPx"] = self.fit.get("initialScreenBoundaryRmsByPosePx", {}).get(str(pose))
        measured_edge_points = edge_observation
        if edge_summary:
            result["boundarySourceSignal"] = edge_summary.get("method")
            result["boundarySeparationScore"] = edge_summary.get("medianInwardContrastCodePerPx")
        truth_mask = self._truth_screen_mask(pose)
        if truth_mask is not None or measured_edge_points:
            image_boundary_summary = self.image_boundary_summaries.get(pose, {})
            if image_boundary_summary and not measured_edge_points:
                result["boundarySourceSignal"] = image_boundary_summary.get("sourceSignal")
                result["boundarySeparationScore"] = image_boundary_summary.get("separationScore")
                result["boundaryFitConfidence"] = boundary_observation_confidence(
                    image_boundary_summary)
            # Report edge and interior errors separately so a narrow silhouette
            # residual cannot hide in the whole-screen RMS.
            pose_row = next(row for row in self.dataset["poses"] if row["id"] == pose)
            if measured_edge_points:
                # The marker-derived scoring mask is eroded four pixels. Restore
                # its approximate footprint, then use measured edge-gradient
                # points for distance-to-boundary regions. This avoids letting
                # thresholded marker texture masquerade as the bezel contour.
                reference_mask = cv2.dilate(
                    self._mask(pose).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
                edge_pixels = np.ones(reference_mask.shape, dtype=np.uint8)
                for point in measured_edge_points["points"]:
                    x, y = np.rint(point).astype(int)
                    if 0 <= x < edge_pixels.shape[1] and 0 <= y < edge_pixels.shape[0]:
                        edge_pixels[y, x] = 0
                edge_distance = cv2.distanceTransform(edge_pixels, cv2.DIST_L2, 3)
                edge = reference_mask & (edge_distance <= 4.0)
                edge_4_to_8 = reference_mask & (edge_distance > 4.0) & (edge_distance <= 8.0)
                edge_0_to_8 = reference_mask & (edge_distance <= 8.0)
                core = reference_mask & (edge_distance > 4.0)
                core_8_plus = reference_mask & (edge_distance > 8.0)
                outside_edge = (~reference_mask) & (edge_distance <= 4.0)
            else:
                reference_mask = truth_mask
                inside_distance = cv2.distanceTransform(
                    truth_mask.astype(np.uint8), cv2.DIST_L2, 3)
                outside_distance = cv2.distanceTransform(
                    (~truth_mask).astype(np.uint8), cv2.DIST_L2, 3)
                edge = truth_mask & (inside_distance <= 4.0)
                edge_4_to_8 = truth_mask & (inside_distance > 4.0) & (inside_distance <= 8.0)
                edge_0_to_8 = truth_mask & (inside_distance <= 8.0)
                core = truth_mask & (inside_distance > 4.0)
                core_8_plus = truth_mask & (inside_distance > 8.0)
                outside_edge = (~truth_mask) & (outside_distance <= 4.0)
            _, _, fitted_mask = self._map(pose, iteration, pose_fit)

            pose_parameters = self.iterations[iteration].get("poseParameters", {}).get(str(pose))
            if pose_fit == "local" and pose in self.local_refined_poses:
                pose_parameters = self.local_refined_poses[pose]
            if pose_parameters is None:
                rotation, translation = self.poses[pose]
            else:
                rotation = pose_parameters["rotationVector"]
                translation = pose_parameters["translationVector"]
            signed_distance = (cv2.distanceTransform(reference_mask.astype(np.uint8), cv2.DIST_L2, 3) -
                               cv2.distanceTransform((~reference_mask).astype(np.uint8), cv2.DIST_L2, 3))
            visible_outline = projected_boundary_visibility(
                np.r_[rotation, translation], self.iterations[iteration]["cameraParameters"],
                self.dataset["camera"]["distortionOpenCV"], self.display_outline,
                signed_distance.shape)
            result["boundaryVisibleOutlineSamples"] = int(visible_outline.sum())
            if measured_edge_points:
                projected_samples = cv2.projectPoints(
                    self.display_outline[np.asarray(measured_edge_points["outlineIndices"], dtype=np.int32)],
                    np.asarray(rotation, dtype=np.float64).reshape(3),
                    np.asarray(translation, dtype=np.float64).reshape(3),
                    camera_matrix(self.iterations[iteration]["cameraParameters"]),
                    np.asarray(self.dataset["camera"]["distortionOpenCV"], dtype=np.float64)
                )[0].reshape(-1, 2)
                displacement = projected_samples - np.asarray(measured_edge_points["points"])
                boundary_residual = np.sum(
                    displacement * np.asarray(measured_edge_points["normals"]), axis=1)
                weights = np.asarray(measured_edge_points["weights"], dtype=np.float64)
                result["boundaryRmsPx"] = float(np.sqrt(
                    np.sum(weights * boundary_residual ** 2) / max(np.sum(weights), 1e-12)))
            else:
                boundary_residual = projected_boundary_distance(
                    np.r_[rotation, translation],
                    self.iterations[iteration]["cameraParameters"],
                    self.dataset["camera"]["distortionOpenCV"], self.display_outline,
                    signed_distance, visible_outline)

            def rms(region):
                values = difference[region]
                return float(np.sqrt(np.mean(values * values))) if values.size else None

            union = np.count_nonzero(reference_mask | fitted_mask)
            result.update({
                "edgeRmsCode": rms(edge),
                "edge4To8RmsCode": rms(edge_4_to_8),
                "edge0To8RmsCode": rms(edge_0_to_8),
                "coreRmsCode": rms(core),
                "core8PlusRmsCode": rms(core_8_plus),
                "outsideEdgeRmsCode": rms(outside_edge),
                "boundaryRmsPx": (result.get("boundaryRmsPx") if measured_edge_points else
                                  float(np.sqrt(np.mean(boundary_residual ** 2)))),
                "edgeReference": ("synthetic truth" if "truthRotationVector" in pose_row
                                  else "marker footprint plus captured edge gradient"
                                  if measured_edge_points else "image-derived screen footprint"),
                "referenceEdgePixels": int(edge.sum()),
                "silhouetteIou": float(np.count_nonzero(reference_mask & fitted_mask) / union)
                if union else 1.0,
            })
            if "truthRotationVector" in pose_row:
                result["truthEdgePixels"] = int(edge.sum())
        return result

    def objective_slice(self, pose, pattern, iteration, axes=("fx", "cx"),
                        pose_fit="global", grid_size=11):
        """Score a coarse fixed-mask photometric slice with all other values frozen."""
        axis_indices = {"fx": 0, "fy": 1, "cx": 2, "cy": 3}
        axes = tuple(axes)
        grid_size = int(grid_size)
        if (len(axes) != 2 or axes[0] == axes[1] or
                any(axis not in axis_indices for axis in axes)):
            raise ValueError("Objective-slice axes must be two distinct values from fx, fy, cx, cy.")
        if grid_size < 5 or grid_size > 21 or grid_size % 2 == 0:
            raise ValueError("Objective-slice grid size must be odd and between 5 and 21.")
        if pose_fit not in ("global", "local"):
            raise ValueError("Unknown pose fit mode.")
        started = perf_counter()
        base = np.asarray(self.iterations[iteration]["cameraParameters"], dtype=np.float64)
        if base.shape != (4,):
            raise ValueError("Objective slices currently require four shared camera parameters.")
        width, height = map(int, self.dataset["camera"]["imageSize"])
        span_by_axis = {"fx": max(2.0, abs(base[0]) * 0.015),
                        "fy": max(2.0, abs(base[1]) * 0.015),
                        "cx": max(2.0, width * 0.01),
                        "cy": max(2.0, height * 0.01)}
        x_index, y_index = (axis_indices[axis] for axis in axes)
        x_values = np.linspace(base[x_index] - span_by_axis[axes[0]],
                               base[x_index] + span_by_axis[axes[0]], grid_size)
        y_values = np.linspace(base[y_index] - span_by_axis[axes[1]],
                               base[y_index] + span_by_axis[axes[1]], grid_size)
        scale = 0.25
        output_size = (max(1, int(round(width * scale))),
                       max(1, int(round(height * scale))))
        measured = self._measurement(pose, pattern)
        if measured.shape[1::-1] != output_size:
            measured = cv2.resize(measured, output_size, interpolation=cv2.INTER_AREA)
        mask = self._mask(pose).astype(np.float32)
        if mask.shape[1::-1] != output_size:
            mask = cv2.resize(mask, output_size, interpolation=cv2.INTER_AREA) > 0.5
        else:
            mask = mask > 0.5
        if not np.any(mask):
            raise ValueError("Objective-slice scoring mask has no supported pixels at quarter resolution.")
        values = np.empty((grid_size, grid_size), dtype=np.float64)
        for yi, y_value in enumerate(y_values):
            for xi, x_value in enumerate(x_values):
                parameters = base.copy()
                parameters[x_index] = x_value
                parameters[y_index] = y_value
                predicted = self.prediction(
                    pose, pattern, iteration, pose_fit,
                    camera_parameters=parameters, image_scale=scale)
                residual = measured[mask] - predicted[mask]
                values[yi, xi] = np.sqrt(np.mean(residual * residual))
        center = grid_size // 2
        minimum_y, minimum_x = np.unravel_index(np.argmin(values), values.shape)
        return {"schema": "monitor-photometric-objective-slice/v1",
                "pose": int(pose), "patternId": pattern, "iteration": int(iteration),
                "poseFit": pose_fit, "axes": list(axes), "axisUnits": "camera pixels",
                "xValues": x_values.tolist(), "yValues": y_values.tolist(),
                "rmsCode": values.tolist(), "resolutionScale": scale,
                "scoredPixels": int(mask.sum()),
                "centerRmsCode": float(values[center, center]),
                "minimumRmsCode": float(values[minimum_y, minimum_x]),
                "minimumAt": {axes[0]: float(x_values[minimum_x]),
                              axes[1]: float(y_values[minimum_y])},
                "runtimeSeconds": float(perf_counter() - started),
                "objectiveDefinition": "fixed-mask single-capture photometric RMS; all other camera, pose, response, and blur parameters held fixed"}

    @lru_cache(maxsize=24)
    def shared_flow(self, pose, iteration, pose_fit="global"):
        training_ids = self.training_pattern_ids_by_pose.get(pose)
        if training_ids:
            selected_ids = training_ids
        else:
            # A whole pose held out from parameter fitting can still be
            # inspected by estimating a local diagnostic flow from texture-01
            # and applying it to the other textures at that pose.
            selected_ids = {
                pattern for (pose_id, pattern), row in self.rows.items()
                if pose_id == pose and row.get("family", "smooth") == "smooth"
                and pattern.endswith("texture-01")
            }
        rows = [(pattern, row) for (pose_id, pattern), row in self.rows.items()
                if pose_id == pose and pattern in selected_ids
                and row.get("family", "smooth") == "smooth"]
        if not rows:
            raise ValueError(f"Pose {pose} has no smooth patterns for shared-flow estimation.")
        measured = [self._measurement(pose, pattern) for pattern, _ in rows]
        predicted = [self.prediction(pose, pattern, iteration, pose_fit) for pattern, _ in rows]
        flow, spread, stats = estimate_shared_backward_flow(measured, predicted, self._mask(pose))
        stats = dict(stats, sourcePatternIds=[pattern for pattern, _ in rows])
        return flow, spread, stats

    def flow_metrics(self, pose, pattern, iteration, pose_fit="global"):
        flow, spread, stats = self.shared_flow(pose, iteration, pose_fit)
        measured = self._measurement(pose, pattern)
        predicted = self.prediction(pose, pattern, iteration, pose_fit)
        corrected = warp_with_backward_flow(predicted, flow)
        mask = self._mask(pose)
        before = (measured - predicted)[mask]
        after = (measured - corrected)[mask]
        stats = dict(stats)
        stats.update({"patternId": pattern,
                      "imageRmsBeforeCode": float(np.sqrt(np.mean(before ** 2))),
                      "imageRmsAfterCode": float(np.sqrt(np.mean(after ** 2))),
                      "p95PatternSpreadPx": (
                          float(np.quantile(spread[mask], 0.95))
                          if stats["patterns"] >= 2 else None),
                      "flowHeldOutPattern": pattern not in stats["sourcePatternIds"],
                      "flowSourcePatternIds": stats["sourcePatternIds"]})
        return stats

    def image(self, pose, pattern, iteration, layer, view, pose_fit="global",
              compare_pattern=None):
        measured = self._measurement(pose, pattern)
        mask = self._mask(pose)
        if layer == "measured":
            image = np.rint(measured).astype(np.uint8)
        elif layer == "exposure-difference":
            if compare_pattern is None:
                raise ValueError("Exposure difference requires a comparison capture.")
            self._exposure_pair(pose, pattern, compare_pattern)
            compared = self._measurement(pose, compare_pattern)
            if measured.shape != compared.shape:
                raise ValueError("Exposure comparison images must have matching dimensions.")
            difference = measured - compared
            image = np.clip(128.0 + difference * 5.0, 0, 255).astype(np.uint8)
        elif layer == "mask":
            image = mask.astype(np.uint8) * 255
        elif layer == "boundary":
            # Compare the known synthetic display footprint with the current
            # projection. On real captures only the projected scoring-mask
            # boundary is available, so keep that outline visible by itself.
            image = cv2.cvtColor(np.rint(measured).astype(np.uint8), cv2.COLOR_GRAY2BGR)
            _, _, fitted_mask = self._map(pose, iteration, pose_fit)

            def draw_outline(binary, color, thickness):
                contours, _ = cv2.findContours(binary.astype(np.uint8), cv2.RETR_EXTERNAL,
                                               cv2.CHAIN_APPROX_NONE)
                cv2.drawContours(image, contours, -1, color, thickness, cv2.LINE_AA)

            truth_mask = self._truth_screen_mask(pose)
            edge_observation = self.fit.get("screenBoundaryEdgePointsByPose", {}).get(str(pose))
            edge_points = edge_observation.get("points") if edge_observation else None
            if edge_points:
                for point in edge_points:
                    cv2.circle(image, tuple(np.rint(point).astype(int)), 1,
                               (60, 235, 60), -1, cv2.LINE_AA)
                draw_outline(fitted_mask, (235, 60, 235), 1)
            elif truth_mask is not None:
                draw_outline(truth_mask, (60, 235, 60), 2)
                draw_outline(fitted_mask, (235, 60, 235), 1)
            else:
                draw_outline(mask, (60, 220, 255), 1)
        elif layer == "edge-residual":
            predicted = self.prediction(pose, pattern, iteration, pose_fit)
            difference = measured - predicted
            reference = self._boundary_reference_mask(pose)
            edge_observation = self.fit.get("screenBoundaryEdgePointsByPose", {}).get(str(pose))
            edge_points = edge_observation.get("points") if edge_observation else None
            if edge_points:
                edge_mask = np.zeros(reference.shape, dtype=np.uint8)
                for point in edge_points:
                    x, y = np.rint(point).astype(int)
                    if 0 <= x < edge_mask.shape[1] and 0 <= y < edge_mask.shape[0]:
                        edge_mask[y, x] = 1
                edge_mask = cv2.dilate(edge_mask, np.ones((17, 17), np.uint8)) > 0
                edge_band = edge_mask
            else:
                inside = cv2.distanceTransform(reference.astype(np.uint8), cv2.DIST_L2, 3)
                outside = cv2.distanceTransform((~reference).astype(np.uint8), cv2.DIST_L2, 3)
                edge_band = np.abs(inside - outside) <= 8.0
            signed = np.clip(128 + difference * 5, 0, 255).astype(np.uint8)
            image = np.full((*difference.shape, 3), 128, dtype=np.uint8)
            gray = cv2.cvtColor(signed, cv2.COLOR_GRAY2BGR)
            image[edge_band] = gray[edge_band]
            _, _, fitted_mask = self._map(pose, iteration, pose_fit)

            def draw_outline(binary, color, thickness):
                contours, _ = cv2.findContours(binary.astype(np.uint8), cv2.RETR_EXTERNAL,
                                               cv2.CHAIN_APPROX_NONE)
                cv2.drawContours(image, contours, -1, color, thickness, cv2.LINE_AA)

            truth = self._truth_screen_mask(pose)
            if edge_points:
                for point in edge_points:
                    cv2.circle(image, tuple(np.rint(point).astype(int)), 1,
                               (60, 235, 60), -1, cv2.LINE_AA)
            else:
                draw_outline(reference, (60, 235, 60) if truth is not None else (60, 220, 255), 1)
            draw_outline(fitted_mask, (235, 60, 235), 1)
        elif layer in ("scored-residual", "excluded-residual"):
            predicted = self.prediction(pose, pattern, iteration, pose_fit)
            difference = measured.astype(np.float32) - predicted.astype(np.float32)
            signed = np.clip(128 + difference * 5, 0, 255).astype(np.uint8)
            support = mask if layer == "scored-residual" else ~mask
            image = np.full((*difference.shape, 3), 128, dtype=np.uint8)
            gray = cv2.cvtColor(signed, cv2.COLOR_GRAY2BGR)
            image[support] = gray[support]
        elif layer == "flow":
            flow, _, _ = self.shared_flow(pose, iteration, pose_fit)
            image = flow_visualization(flow, mask)
        else:
            predicted = self.prediction(pose, pattern, iteration, pose_fit)
            if layer == "predicted":
                image = np.clip(np.rint(predicted), 0, 255).astype(np.uint8)
            else:
                difference = measured - predicted
                if layer == "residual":
                    # A fixed signed scale permits comparison across iterations.
                    image = np.clip(128 + difference * 5, 0, 255).astype(np.uint8)
                elif layer == "loss":
                    image = np.clip(np.abs(difference) * 10, 0, 255).astype(np.uint8)
                else:
                    raise ValueError("Unknown image layer.")
        if view == "crop":
            ys, xs = np.where(mask)
            margin = 12
            y0, y1 = max(0, ys.min() - margin), min(image.shape[0], ys.max() + margin + 1)
            x0, x1 = max(0, xs.min() - margin), min(image.shape[1], xs.max() + margin + 1)
            image = image[y0:y1, x0:x1]
        elif view == "unwrapped":
            map_x, map_y = self._unwrapped_map(pose, iteration, pose_fit)
            interpolation = cv2.INTER_NEAREST if layer == "mask" else cv2.INTER_LINEAR
            border_value = (128, 128, 128) if image.ndim == 3 else 128
            image = cv2.remap(image, map_x, map_y, interpolation,
                              borderMode=cv2.BORDER_CONSTANT, borderValue=border_value)
        elif view != "native":
            raise ValueError("Unknown view.")
        ok, data = cv2.imencode(".png", image)
        if not ok:
            raise OSError("Could not encode review image.")
        return data.tobytes()

    def state(self):
        records = []
        for key, row in self.rows.items():
            heldout_pose = key[0] in self.fit.get("heldOutPoses", [])
            final_metrics = self.final_metrics.get(key, {})
            training_ids = self.training_pattern_ids_by_pose.get(key[0])
            heldout_pattern = (key[1] not in training_ids if training_ids is not None else
                               key[1].endswith(("texture-03", "-inverted")))
            records.append({"pose": key[0], "patternId": key[1],
                            "targetPatternId": row.get("targetPatternId", key[1]),
                            "captureId": row.get("captureId", key[1]),
                            "band": row["band"],
                            "processingProfileId": row.get("processingProfileId"),
                            "exposureTimeNs": row.get("exposureTimeNs"),
                            "iso": row.get("iso"),
                            "initialRmsCode": row.get("startingPhotometricRmsCode",
                                                       self.initial_scores.get(key)),
                            "finalRmsCode": self.final_scores.get(key),
                            "edgeRmsCode": final_metrics.get("edgeRmsCode"),
                            "edge4To8RmsCode": final_metrics.get("edge4To8RmsCode"),
                            "edge0To8RmsCode": final_metrics.get("edge0To8RmsCode"),
                            "coreRmsCode": final_metrics.get("coreRmsCode"),
                            "core8PlusRmsCode": final_metrics.get("core8PlusRmsCode"),
                            "boundaryRmsPx": final_metrics.get("boundaryRmsPx"),
                            "heldOut": heldout_pose or heldout_pattern,
                            "heldOutPose": heldout_pose,
                            "heldOutPattern": heldout_pattern})
        summary = {key: self.fit[key] for key in (
                    "initialRmsCode", "finalRmsCode", "initialHeldOutRmsCode",
                    "finalHeldOutRmsCode", "elapsedSeconds")}
        summary["geometryReferenceLabel"] = self.fit.get(
            "geometryReferenceLabel", self.dataset.get("geometryReferenceLabel", "synthetic truth"))
        summary["markerGeometryBaseline"] = self.fit.get(
            "markerGeometryBaseline", self.dataset.get("markerGeometryBaseline"))
        for key in ("strategy", "fitPoses", "intrinsicsPrior", "pipelineInitialHeldOutRmsCode",
                    "pipelineInitialOverlayGridError", "initialOverlayGridError",
                    "finalOverlayGridError", "finalIntrinsicsOnlyOverlayGridError",
                    "finalPoseOnlyOverlayGridError", "pipelineElapsedSeconds",
                    "trainingPoses", "heldOutPoses", "initialHeldOutPoseRmsCode",
                    "pipelineInitialHeldOutPoseRmsCode", "finalHeldOutPoseRmsCode",
                    "finalHeldOutPoseTruthPoseRmsCode", "finalHeldOutPoseReferencePoseRmsCode",
                    "finalTrainingOverlayGridError",
                    "finalHeldOutPoseOverlayGridError", "stages",
                    "finalHeldOutSmoothRmsCode", "finalHeldOutSharpRmsCode",
                    "heldOutPoseLocalRefinements", "screenBoundaryWeightCodePerPx",
                    "initialScreenBoundaryRmsPx", "finalScreenBoundaryRmsPx",
                    "screenBoundaryObservations", "photometricModelsAppliedByProfile",
                    "viewResponseModel", "localAngleResponseModel", "edgeResponseModel",
                    "renderSigmaPx", "renderFwhmPx", "imagePyramid",
                    "heldOutExposureIso", "withinPosePatternSplit"):
            if key in self.fit:
                summary[key] = self.fit[key]
        for key in ("lossModel", "noiseModelsAppliedByProfile",
                    "posePrior",
                    "initialTrainingNllNatsPerFrameObservation",
                    "finalTrainingNllNatsPerFrameObservation",
                    "finalHeldOutNllNatsPerFrameObservation",
                    "finalHeldOutPoseNllNatsPerFrameObservation",
                    "ggdWarmStartCameraParameters", "ggdWarmStartRmsCode",
                    "ggdWarmStartSeconds", "ggdWarmStartNllNatsPerFrameObservation"):
            if key in self.fit:
                summary[key] = self.fit[key]
        if self.boundary_weight_sweep:
            summary["boundaryWeightSweep"] = self.boundary_weight_sweep
        return {"schema": "monitor-alignment-review/v1", "records": records,
                "iterations": self.iterations, "fitSummary": summary}


def make_handler(review):
    html = (Path(__file__).with_name("monitor_alignment_viewer.html")).read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            try:
                if parsed.path == "/":
                    content, kind = html, "text/html; charset=utf-8"
                elif parsed.path == "/api/state":
                    content, kind = json.dumps(review.state()).encode(), "application/json"
                elif parsed.path in ("/api/metrics", "/api/flow-metrics", "/api/image",
                                     "/api/objective-slice", "/api/exposure-difference-metrics"):
                    pose = int(query["pose"])
                    pattern = query["pattern"]
                    iteration = int(query["iteration"])
                    pose_fit = query.get("poseFit", "global")
                    if pose_fit not in ("global", "local"):
                        raise ValueError("Unknown pose fit mode.")
                    if (pose, pattern) not in review.rows or iteration not in range(len(review.iterations)):
                        raise ValueError("Unknown pose, pattern, or iteration.")
                    if parsed.path == "/api/metrics":
                        content, kind = json.dumps(review.metrics(pose, pattern, iteration, pose_fit)).encode(), "application/json"
                    elif parsed.path == "/api/exposure-difference-metrics":
                        compare_pattern = query.get("comparePattern")
                        if compare_pattern is None:
                            raise ValueError("Exposure comparison requires comparePattern.")
                        content = json.dumps(review.exposure_difference_metrics(
                            pose, pattern, compare_pattern)).encode()
                        kind = "application/json"
                    elif parsed.path == "/api/flow-metrics":
                        content, kind = json.dumps(review.flow_metrics(pose, pattern, iteration, pose_fit)).encode(), "application/json"
                    elif parsed.path == "/api/objective-slice":
                        axes = tuple(query.get("axes", "fx-cx").split("-"))
                        grid_size = int(query.get("gridSize", "11"))
                        report = review.objective_slice(
                            pose, pattern, iteration, axes, pose_fit, grid_size)
                        content, kind = json.dumps(report).encode(), "application/json"
                    else:
                        content = review.image(pose, pattern, iteration,
                                               query.get("layer", "measured"),
                                               query.get("view", "native"), pose_fit,
                                               query.get("comparePattern"))
                        kind = "image/png"
                else:
                    self.send_error(404)
                    return
            except (KeyError, ValueError, IndexError) as error:
                self.send_error(400, str(error))
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    review = Review(args.dataset, args.fit)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(review))
    print(f"Review viewer at http://127.0.0.1:{args.port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
