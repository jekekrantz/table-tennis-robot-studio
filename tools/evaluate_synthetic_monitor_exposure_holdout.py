"""Create a reviewable synthetic exposure/ISO holdout evaluation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = Path(__file__).resolve().parent
for import_root in (REPO_ROOT, TOOLS_DIR):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

import cv2
import numpy as np
from scipy.optimize import least_squares

from tools.fit_synthetic_monitor_alignment import fit
from tools.monitor_camera_calibration import (
    PHOTOMETRIC_LEVELS,
    _renderer_response_profiles,
)
from tools.serve_monitor_alignment_viewer import Review
from tools.synthetic_monitor_alignment_dataset import make_dataset


BASE_EXPOSURE_NS = 8_000_000
BASE_ISO = 400
HELDOUT_EXPOSURE_NS = 4_000_000
HELDOUT_ISO = 800


def _json_safe(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _calibrate_profile_from_gray_fields(profile_id: str, *, gain: float,
                                        black_code: float, gamma: float,
                                        seed: int) -> dict:
    """Fit the renderer LUT from synthetic gray fields, never texture captures."""
    rng = np.random.default_rng(seed)
    codes = np.asarray(PHOTOMETRIC_LEVELS, dtype=np.float64)
    x = codes / 255.0
    rows = []
    for pose in range(1, 5):
        measured = black_code + gain * x ** gamma
        measured_rgb = np.repeat(measured[:, None], 3, axis=1)
        measured_rgb += rng.normal(0.0, 0.2, measured_rgb.shape)
        channels = {}
        for channel_index, channel in enumerate(("red", "green", "blue")):
            observed = measured_rgb[:, channel_index]

            def residual(parameters):
                offset, amplitude, gamma = parameters
                return (offset + amplitude * x ** gamma - observed) / 8.0

            fit_result = least_squares(
                residual, [0.0, 255.0, 1.8],
                bounds=([-32.0, 40.0, 0.35], [100.0, 400.0, 4.0]),
                loss="soft_l1", max_nfev=100)
            offset, amplitude, gamma = map(float, fit_result.x)
            channels[channel] = {"offsetCode": offset,
                                 "gainCode": amplitude,
                                 "gamma": gamma}
        rows.append({"processingProfileId": profile_id, "pose": pose,
                     "channels": channels})
    model = _renderer_response_profiles(rows)[profile_id]
    model["syntheticCalibration"] = {
        "type": "separate-uniform-gray-fields",
        "poseCount": len(rows),
        "displayedCodes": codes.astype(int).tolist(),
        "noiseSigmaCode": 0.2,
        "injectedGamma": gamma,
        "directTextureSamplesUsed": False,
    }
    return model


def _write_kpi_chart(path: Path, values: list[tuple[str, float]]) -> None:
    width, row_height, top = 1120, 68, 66
    height = top + row_height * len(values) + 35
    image = np.full((height, width, 3), (29, 33, 39), dtype=np.uint8)
    cv2.putText(image, "Synthetic curved-monitor holdout KPIs", (28, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (238, 241, 245), 2, cv2.LINE_AA)
    max_value = max(1.0, max(value for _, value in values))
    bar_left, bar_width = 300, 650
    colors = [(92, 190, 132), (91, 157, 224), (229, 164, 77)]
    for index, (label, value) in enumerate(values):
        y = top + index * row_height
        cv2.putText(image, label, (28, y + 31), cv2.FONT_HERSHEY_SIMPLEX,
                    0.62, (220, 225, 232), 1, cv2.LINE_AA)
        extent = int(round(bar_width * value / max_value))
        cv2.rectangle(image, (bar_left, y + 9), (bar_left + bar_width, y + 39),
                      (58, 64, 73), -1)
        cv2.rectangle(image, (bar_left, y + 9), (bar_left + extent, y + 39),
                      colors[index % len(colors)], -1)
        cv2.putText(image, f"{value:.3f} codes", (bar_left + bar_width + 18, y + 31),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.58, (238, 241, 245), 1, cv2.LINE_AA)
    if not cv2.imwrite(str(path), image):
        raise OSError(f"Could not write KPI chart: {path}")


def _write_exposure_example(review: Review, output_path: Path,
                            capture: dict[str, object]) -> None:
    pose, pattern = int(capture["pose"]), str(capture["patternId"])
    iteration = len(review.iterations) - 1
    panels = []
    for layer, label in (("measured", "Measured"),
                         ("predicted", "Prediction"),
                         ("residual", "Signed residual x5")):
        encoded = review.image(pose, pattern, iteration, layer, "crop")
        decoded = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None:
            raise ValueError(f"Could not decode {layer} viewer image for {pattern}.")
        cv2.rectangle(decoded, (0, 0), (decoded.shape[1], 28), (32, 36, 43), -1)
        cv2.putText(decoded, label, (9, 20), cv2.FONT_HERSHEY_SIMPLEX,
                    0.52, (245, 245, 245), 1, cv2.LINE_AA)
        panels.append(decoded)
    common_height = max(panel.shape[0] for panel in panels)
    normalized = []
    for panel in panels:
        if panel.shape[0] != common_height:
            panel = cv2.resize(panel, (int(panel.shape[1] * common_height / panel.shape[0]),
                                       common_height), interpolation=cv2.INTER_NEAREST)
        normalized.append(panel)
    canvas = cv2.hconcat(normalized)
    if not cv2.imwrite(str(output_path), canvas):
        raise OSError(f"Could not write held-out exposure image: {output_path}")


def evaluate(output_dir: Path, *, seed: int = 20261208,
             heldout_gamma: float = 1.0, positions: int = 2,
             frames: int = 2, frame_noise_sigma: float = 0.0,
             camera_error_scale: float = 0.25,
             pose_error_scale: float = 0.25, sigma_px: float = 0.8) -> dict:
    output_dir = Path(output_dir)
    if not np.isfinite(heldout_gamma) or heldout_gamma <= 0:
        raise ValueError("Held-out gamma must be finite and positive.")
    if positions < 2 or frames < 1:
        raise ValueError("The evaluator needs at least two poses and one frame per burst.")
    if (not np.isfinite([frame_noise_sigma, camera_error_scale,
                         pose_error_scale, sigma_px]).all()
            or frame_noise_sigma < 0 or camera_error_scale < 0
            or pose_error_scale < 0 or sigma_px < 0):
        raise ValueError("Noise, initialization error, and blur settings must be finite and nonnegative.")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    dataset_dir = output_dir / "dataset"
    make_dataset(dataset_dir, display_size=(480, 200), camera_size=(320, 180),
                 positions=positions, frames=frames,
                 frame_noise_sigma=frame_noise_sigma, sigma_px=sigma_px,
                 pose_error_scale=pose_error_scale,
                 capture_renderer="supersampled-2x",
                 camera_error_scale=camera_error_scale,
                 seed=seed)
    manifest_path = dataset_dir / "dataset.json"
    dataset = json.loads(manifest_path.read_text())
    repeated = []
    for row_index, row in enumerate(dataset["captures"]):
        row["targetPatternId"] = row["patternId"]
        row["exposureTimeNs"], row["iso"] = BASE_EXPOSURE_NS, BASE_ISO
        if row["pose"] != 1 or row["band"] != 3:
            continue
        clone = dict(row)
        clone["captureId"] = f"bracket-{row_index + 1:05d}"
        clone["patternId"] = f"{clone['captureId']}::{row['patternId']}"
        clone["exposureTimeNs"], clone["iso"] = HELDOUT_EXPOSURE_NS, HELDOUT_ISO
        clone["burstPath"] = f"pose-01/{clone['captureId']}-burst.npz"
        source_burst = dataset_dir / row["burstPath"]
        with np.load(source_burst) as archive:
            frames = archive["frames"].astype(np.float32).copy()
        # A controlled synthetic camera-setting response is applied to every
        # repeat at the held-out matched-EV pair. It is an injected stressor,
        # not a measured model of this phone's exposure or ISO response.
        frames = np.clip(np.rint(
            12.0 + 0.8 * 255.0 * (frames / 255.0) ** heldout_gamma),
            0, 255).astype(np.uint8)
        np.savez_compressed(dataset_dir / clone["burstPath"], frames=frames,
                            robustMean=frames.astype(np.float32).mean(axis=0))
        repeated.append(clone)
    if not repeated:
        raise RuntimeError("Synthetic generator produced no band-3 captures at pose 1.")
    dataset["captures"].extend(repeated)
    manifest_path.write_text(json.dumps(dataset, indent=2) + "\n")

    training_pose_ids = tuple(range(1, positions))
    fit_dir = output_dir / "fit"
    started = time.perf_counter()
    fit_report = fit(
        dataset_dir, fit_dir, bands=(1, 3), stride=16, max_nfev=8,
        training_poses=training_pose_ids, evaluate_holdout_local=False,
        holdout_exposure_iso=(HELDOUT_EXPOSURE_NS, HELDOUT_ISO),
        optimizer_backend="cpp", num_threads=4)
    runtime_seconds = time.perf_counter() - started
    exposure = fit_report["heldOutExposureIso"]
    review = Review(dataset_dir, fit_dir / "fit.json")
    heldout_pattern_metrics = [
        review.final_metrics[(int(pose), pattern)]
        for pose, patterns in fit_report["withinPosePatternSplit"][
            "heldOutPatternIdsByPose"].items()
        for pattern in patterns
    ]
    heldout_pattern_pixels = sum(
        metric["scoredPixels"] for metric in heldout_pattern_metrics)
    if not heldout_pattern_pixels:
        raise RuntimeError("Synthetic held-out pattern split has no scored pixels.")
    heldout_pattern_bias = sum(
        metric["biasCode"] * metric["scoredPixels"]
        for metric in heldout_pattern_metrics) / heldout_pattern_pixels
    report = {
        "schema": "synthetic-monitor-exposure-holdout-evaluation/v1",
        "dataset": f"{positions}-pose 480x200 curved monitor, 320x180 camera, supersampled-2x renderer",
        "seed": seed,
        "combinedStressors": {
            "displayedCodeGamma": heldout_gamma,
            "effectiveBlurSigmaPx": sigma_px,
            "perFrameNoiseSigmaCode": frame_noise_sigma,
            "framesPerBurstCount": int(frames.shape[0]),
            "cameraInitializationErrorScale": camera_error_scale,
            "poseInitializationErrorScale": pose_error_scale,
            "trainingPoses": list(training_pose_ids),
            "heldOutPose": positions,
        },
        "training": {"poses": fit_report["trainingPoses"],
                     "patterns": fit_report["trainingCaptures"],
                     "exposureTimeNs": BASE_EXPOSURE_NS, "iso": BASE_ISO},
        "heldOutPatternSplit": {"captures": fit_report["heldOutCaptures"],
                                "initialRmsCode": fit_report["initialHeldOutRmsCode"],
                                "finalRmsCode": fit_report["finalHeldOutRmsCode"],
                                "finalBiasCode": heldout_pattern_bias,
                                "scoredPixels": heldout_pattern_pixels},
        "heldOutExposureIso": exposure,
        "heldOutPhysicalPose": {"poses": fit_report["heldOutPoses"],
                                "captureCount": fit_report["heldOutPoseCaptures"],
                                "finalRmsCode": fit_report["finalHeldOutPoseRmsCode"],
                                "truthOverlayGridRmsPx": fit_report[
                                    "finalHeldOutPoseOverlayGridError"]["pooledRmsPx"],
                                "truthOverlayGridWorstPoseRmsPx": fit_report[
                                    "finalHeldOutPoseOverlayGridError"]["worstPoseRmsPx"]},
        "trainingRmsCode": fit_report["finalRmsCode"],
        "truthOverlayGridRmsPx": fit_report["finalOverlayGridError"]["pooledRmsPx"],
        "truthOverlayGridWorstPoseRmsPx": fit_report["finalOverlayGridError"]["worstPoseRmsPx"],
        "cameraParameterError": fit_report["parameterError"],
        "optimizer": {"backend": fit_report["optimizerBackend"],
                      "status": fit_report["optimizerStatus"],
                      "threads": (fit_report["nativeOptimizer"].get("numThreads")
                                  if fit_report.get("nativeOptimizer") else None),
                      "iterations": fit_report["nativeOptimizer"].get("iterations")
                          if fit_report.get("nativeOptimizer") else fit_report["evaluations"],
                      "elapsedSeconds": runtime_seconds},
        "exposureInjection": {"gain": 0.8, "offsetCode": 12.0,
                               "gamma": heldout_gamma,
                               "description": "controlled synthetic stressor; not measured camera response"},
        "note": "The held-out exposure/ISO pair is excluded from fitting. Image-code error measures transfer under the injected setting response; geometric truth KPIs come from the synthetic fixture.",
    }
    selected = [row for row in review.state()["records"]
                if row["pose"] == 1 and row["exposureTimeNs"] == HELDOUT_EXPOSURE_NS
                and row["iso"] == HELDOUT_ISO]
    if not selected:
        raise RuntimeError("Viewer state omitted the held-out exposure captures.")
    worst = max(selected, key=lambda row: row["finalRmsCode"])
    _write_exposure_example(
        review, output_dir / "heldout-exposure-example-uncorrected.png", worst)

    # Oracle upper bound: a flat-field calibration has identified the exact
    # response for this applied camera profile. This is intentionally not
    # fitted from the direct-alignment texture captures.
    calibrated_profile = "synthetic|4ms|iso800"
    calibrated_dataset = json.loads(manifest_path.read_text())
    for row in calibrated_dataset["captures"]:
        if (row.get("exposureTimeNs"), row.get("iso")) == (
                HELDOUT_EXPOSURE_NS, HELDOUT_ISO):
            row["processingProfileId"] = calibrated_profile
        else:
            row["processingProfileId"] = "synthetic|8ms|iso400"
    calibrated_dataset["photometricModelsByProfile"] = {
        calibrated_profile: {
            "status": "synthetic-oracle-profile-calibration",
            "levels": list(PHOTOMETRIC_LEVELS) + [255],
            "response": {str(level): 204.0 * (level / 255.0) ** heldout_gamma
                         for level in list(PHOTOMETRIC_LEVELS) + [255]},
            "screenMap": [[1.0]],
            "cameraMap": [[1.0]],
            "blackCode": 12.0,
        }
    }
    manifest_path.write_text(json.dumps(calibrated_dataset, indent=2) + "\n")
    calibrated_fit_dir = output_dir / "fit-profile-calibrated"
    calibrated_started = time.perf_counter()
    calibrated_fit = fit(
        dataset_dir, calibrated_fit_dir, bands=(1, 3), stride=16, max_nfev=8,
        training_poses=training_pose_ids, evaluate_holdout_local=False,
        holdout_exposure_iso=(HELDOUT_EXPOSURE_NS, HELDOUT_ISO),
        optimizer_backend="cpp", num_threads=4)
    calibrated_runtime = time.perf_counter() - calibrated_started
    calibrated_exposure = calibrated_fit["heldOutExposureIso"]
    calibrated_review = Review(dataset_dir, calibrated_fit_dir / "fit.json")
    calibrated_selected = [row for row in calibrated_review.state()["records"]
                           if row["pose"] == 1
                           and row["exposureTimeNs"] == HELDOUT_EXPOSURE_NS
                           and row["iso"] == HELDOUT_ISO]
    if not calibrated_selected:
        raise RuntimeError("Viewer state omitted calibrated-profile captures.")
    calibrated_worst = max(calibrated_selected,
                           key=lambda row: row["finalRmsCode"])
    _write_exposure_example(
        calibrated_review,
        output_dir / "heldout-exposure-example-profile-calibrated.png",
        calibrated_worst)
    report["profileCalibrationControl"] = {
        "type": "known-response-oracle-upper-bound",
        "processingProfileId": calibrated_profile,
        "gain": 0.8,
        "gamma": heldout_gamma,
        "blackCode": 12.0,
        "heldOutExposureIso": calibrated_exposure,
        "runtimeSeconds": calibrated_runtime,
        "cameraParameterMaxAbsDifferenceFromUncorrected": float(np.max(np.abs(
            np.asarray(fit_report["fittedCameraParameters"], dtype=np.float64) -
            np.asarray(calibrated_fit["fittedCameraParameters"], dtype=np.float64)))),
        "truthOverlayGridRmsPx": calibrated_fit["finalOverlayGridError"][
            "pooledRmsPx"],
        "truthOverlayGridWorstPoseRmsPx": calibrated_fit["finalOverlayGridError"][
            "worstPoseRmsPx"],
        "note": "The response is supplied as if estimated from separate flat-field exposure captures; it is not learned from the held-out direct textures.",
    }
    # Learn the same response family from a separate gray-field capture set.
    # This is the data-driven transfer path that the oracle control bounds.
    learned_model = _calibrate_profile_from_gray_fields(
        calibrated_profile, gain=0.8 * 255.0, black_code=12.0,
        gamma=heldout_gamma, seed=seed + 1)
    learned_dataset = json.loads(manifest_path.read_text())
    learned_dataset["photometricModelsByProfile"] = {
        calibrated_profile: learned_model
    }
    manifest_path.write_text(json.dumps(learned_dataset, indent=2) + "\n")
    learned_fit_dir = output_dir / "fit-profile-gray-calibrated"
    learned_started = time.perf_counter()
    learned_fit = fit(
        dataset_dir, learned_fit_dir, bands=(1, 3), stride=16, max_nfev=8,
        training_poses=training_pose_ids, evaluate_holdout_local=False,
        holdout_exposure_iso=(HELDOUT_EXPOSURE_NS, HELDOUT_ISO),
        optimizer_backend="cpp", num_threads=4)
    learned_runtime = time.perf_counter() - learned_started
    learned_exposure = learned_fit["heldOutExposureIso"]
    learned_review = Review(dataset_dir, learned_fit_dir / "fit.json")
    learned_selected = [row for row in learned_review.state()["records"]
                        if row["pose"] == 1
                        and row["exposureTimeNs"] == HELDOUT_EXPOSURE_NS
                        and row["iso"] == HELDOUT_ISO]
    if not learned_selected:
        raise RuntimeError("Viewer state omitted gray-calibrated profile captures.")
    learned_worst = max(learned_selected, key=lambda row: row["finalRmsCode"])
    _write_exposure_example(
        learned_review,
        output_dir / "heldout-exposure-example-gray-calibrated.png",
        learned_worst)
    learned_camera_delta = float(np.max(np.abs(
        np.asarray(fit_report["fittedCameraParameters"], dtype=np.float64) -
        np.asarray(learned_fit["fittedCameraParameters"], dtype=np.float64))))
    report["profileCalibrationFromGrayFields"] = {
        "type": "estimated-response-from-separate-gray-fields",
        "processingProfileId": calibrated_profile,
        "calibration": learned_model["syntheticCalibration"],
        "estimatedBlackCode": learned_model["blackCode"],
        "estimatedFullScaleResponseCode": learned_model["response"]["255"],
        "estimatedGammaByChannel": {
            channel: parameters["gamma"] for channel, parameters in
            learned_model["fittedRgbPowerLawParameters"].items()
        },
        "heldOutExposureIso": learned_exposure,
        "runtimeSeconds": learned_runtime,
        "cameraParameterMaxAbsDifferenceFromUncorrected": learned_camera_delta,
        "truthOverlayGridRmsPx": learned_fit["finalOverlayGridError"]["pooledRmsPx"],
        "truthOverlayGridWorstPoseRmsPx": learned_fit["finalOverlayGridError"]["worstPoseRmsPx"],
        "note": "The LUT is fitted from four synthetic gray-field pose groups. Direct texture captures are excluded from response fitting; they are used only for the held-out transfer score.",
    }
    (output_dir / "validation.json").write_text(
        json.dumps(_json_safe(report), indent=2) + "\n")
    _write_kpi_chart(output_dir / "exposure-holdout-kpis.png", [
        ("Training images", fit_report["finalRmsCode"]),
        ("Held-out patterns", fit_report["finalHeldOutRmsCode"]),
        ("Held-out exposure/ISO", exposure["finalRmsCode"]),
        ("Calibrated exposure/ISO",
         calibrated_exposure["finalRmsCode"]),
        ("Gray-field calibrated",
         learned_exposure["finalRmsCode"]),
    ])
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261208)
    parser.add_argument("--heldout-gamma", type=float, default=1.0,
                        help="Synthetic held-out profile gamma response exponent.")
    parser.add_argument("--positions", type=int, default=2)
    parser.add_argument("--frames", type=int, default=2)
    parser.add_argument("--frame-noise-sigma", type=float, default=0.0)
    parser.add_argument("--camera-error-scale", type=float, default=0.25)
    parser.add_argument("--pose-error-scale", type=float, default=0.25)
    parser.add_argument("--sigma-px", type=float, default=0.8)
    args = parser.parse_args()
    report = evaluate(
        args.output, seed=args.seed, heldout_gamma=args.heldout_gamma,
        positions=args.positions, frames=args.frames,
        frame_noise_sigma=args.frame_noise_sigma,
        camera_error_scale=args.camera_error_scale,
        pose_error_scale=args.pose_error_scale, sigma_px=args.sigma_px)
    print(json.dumps(_json_safe({
        "validation": str((args.output / "validation.json").resolve()),
        "combinedStressors": report["combinedStressors"],
        "heldOutPatternSplit": report["heldOutPatternSplit"],
        "heldOutExposureIso": {
            key: report["heldOutExposureIso"].get(key)
            for key in ("captureCount", "initialRmsCode", "finalRmsCode",
                        "finalBiasCode")},
        "heldOutPhysicalPose": report["heldOutPhysicalPose"],
        "truthOverlayGridRmsPx": report["truthOverlayGridRmsPx"],
        "truthOverlayGridWorstPoseRmsPx": report[
            "truthOverlayGridWorstPoseRmsPx"],
        "estimatedGammaByChannel": report[
            "profileCalibrationFromGrayFields"]["estimatedGammaByChannel"],
        "optimizer": report["optimizer"],
    }), indent=2))


if __name__ == "__main__":
    main()
