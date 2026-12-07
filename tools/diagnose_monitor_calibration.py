#!/usr/bin/env python3
"""Read-only grouped geometry audit for a saved monitor calibration session."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import combine_monitor_calibrations as combine  # noqa: E402


MODELS = {
    "baseline_fix_k3": cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_K3,
    "zero_distortion": cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_ZERO_TANGENT_DIST |
                       cv2.CALIB_FIX_K1 | cv2.CALIB_FIX_K2 | cv2.CALIB_FIX_K3 |
                       cv2.CALIB_FIX_K4 | cv2.CALIB_FIX_K5 | cv2.CALIB_FIX_K6,
    "radial_k1_k2": cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_ZERO_TANGENT_DIST |
                    cv2.CALIB_FIX_K3 | cv2.CALIB_FIX_K4 | cv2.CALIB_FIX_K5 | cv2.CALIB_FIX_K6,
    "rational": cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_K3 | cv2.CALIB_RATIONAL_MODEL,
}


def fit(views, flags, initial=None):
    w, h = views[0]["size"]
    k = (np.float64([[w, 0, (w - 1) / 2], [0, w, (h - 1) / 2], [0, 0, 1]])
         if initial is None else np.asarray(initial,dtype=np.float64).copy())
    rms, k, d, rv, tv = cv2.calibrateCamera(
        [v["object"] for v in views], [v["image"] for v in views], (w, h), k, None,
        flags=flags, criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 1e-8))
    if not np.isfinite(k).all() or not np.isfinite(d).all() or not np.isfinite(rms):
        raise ValueError("non-finite fit")
    return rms, k, d, rv, tv


def eval_pose(view, k, d):
    # Preserve the production evaluator's alternating whole-marker split.
    train = (np.arange(len(view["object"])) // 4) % 2 == 0
    ok, r, t = cv2.solvePnP(view["object"][train], view["image"][train], k, d,
                            flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError("solvePnP failed")
    r, t = cv2.solvePnPRefineLM(view["object"][train], view["image"][train], k, d, r, t)
    predicted = cv2.projectPoints(view["object"][~train], r, t, k, d)[0].reshape(-1, 2)
    observed = view["image"][~train]
    delta = predicted - observed
    return predicted, observed, delta


def stats(arr):
    norms = np.linalg.norm(arr, axis=1)
    return {"corners": int(len(norms)), "rmsPx": float(np.sqrt(np.mean(norms**2))),
            "medianPx": float(np.median(norms)), "p90Px": float(np.quantile(norms, .9)),
            "p95Px": float(np.quantile(norms, .95)), "p99Px": float(np.quantile(norms, .99)),
            "maxPx": float(np.max(norms)), "meanDxPx": float(np.mean(arr[:, 0])),
            "meanDyPx": float(np.mean(arr[:, 1]))}


def grouped_audit(views, flags, initial=None):
    rows, residuals, fold_parameters = [], [], []
    poses = sorted({v["pose"] for v in views})
    for pose in poses:
        train = [v for v in views if v["pose"] != pose]
        test = [v for v in views if v["pose"] == pose]
        train_rms, k, d, _, _ = fit(train, flags, initial)
        fold_parameters.append({"heldOutPose": int(pose), "trainingFitRmsPx": float(train_rms),
                                "fx": float(k[0, 0]), "fy": float(k[1, 1]),
                                "cx": float(k[0, 2]), "cy": float(k[1, 2]),
                                "distortion": d.ravel().tolist()})
        fold_deltas = []
        for view in test:
            predicted, observed, delta = eval_pose(view, k, d)
            fold_deltas.append(delta)
            for p, q, e in zip(predicted, observed, delta):
                residuals.append({"pose": pose, "x": float(q[0]), "y": float(q[1]),
                                  "dx": float(e[0]), "dy": float(e[1]),
                                  "error": float(np.linalg.norm(e))})
        joined = np.vstack(fold_deltas)
        rows.append({"pose": int(pose), "trainingFitRmsPx": float(train_rms), **stats(joined)})
    return rows, residuals, fold_parameters


def parameter_stability(folds):
    names = ("fx", "fy", "cx", "cy")
    summary = {}
    for name in names:
        values = np.asarray([fold[name] for fold in folds], dtype=float)
        summary[name] = {"median": float(np.median(values)), "min": float(values.min()),
                         "max": float(values.max()), "range": float(np.ptp(values))}
    distortion_lengths = {len(fold["distortion"]) for fold in folds}
    if len(distortion_lengths) == 1:
        values = np.asarray([fold["distortion"] for fold in folds], dtype=float)
        summary["distortion"] = {"median": np.median(values, axis=0).tolist(),
                                 "min": values.min(axis=0).tolist(),
                                 "max": values.max(axis=0).tolist()}
    return summary


def metadata_transfer_comparison(camera, profile, fitted_matrix, mode):
    """Use the production camera-geometry adapter for a diagnostic mode fit."""
    from camera_geometry import compare_mode_intrinsics
    return compare_mode_intrinsics(camera, profile, fitted_matrix, mode)


def redetection_audit(session, views, mode):
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    parameters = cv2.aruco.DetectorParameters()
    parameters.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = cv2.aruco.ArucoDetector(dictionary, parameters)
    results = []
    for view in views:
        source = Path(view["sourcePath"])
        folder = source.parent
        if mode == "full-res":
            images = [cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
                      for path in sorted(folder.glob("*-full-res-*.jpg"))]
        else:
            video = next(iter(folder.glob("*-720p240.mp4")), None)
            images = list(combine.calibration.video_frames(video)) if video else []
        saved = view["image"].reshape(-1, 4, 2).astype(float)
        best = None
        for image in images:
            if image is None:
                continue
            corners, ids, _ = detector.detectMarkers(image)
            if ids is None:
                continue
            found = np.asarray([item.reshape(4, 2) for _, item in sorted(zip(ids.ravel(), corners))])
            if not len(found):
                continue
            # NPZ files do not retain marker IDs. Compare the point sets by globally
            # matching marker centers, then allow cyclic corner order within each marker.
            cost = np.linalg.norm(saved.mean(axis=1)[:, None] - found.mean(axis=1)[None, :], axis=2)
            saved_ids, found_ids = linear_sum_assignment(cost)
            center_shift = cost[saved_ids, found_ids]
            corner_shift = []
            for i, j in zip(saved_ids, found_ids):
                corner_shift.append(min(float(np.mean(np.linalg.norm(
                    saved[i] - np.roll(found[j], offset, axis=0), axis=1))) for offset in range(4)))
            score = float(np.quantile(center_shift, .95))
            candidate = {"frameCenterShiftP95Px": score,
                         "frameCenterShiftMedianPx": float(np.median(center_shift)),
                         "cornerMeanShiftMedianPx": float(np.median(corner_shift)),
                         "cornerMeanShiftP95Px": float(np.quantile(corner_shift, .95)),
                         "matchedMarkers": int(len(saved_ids)),
                         "savedMarkers": int(len(saved)), "detectedMarkers": int(len(found)),
                         "unmatchedSavedMarkers": int(len(saved) - len(saved_ids)),
                         "unmatchedDetectedMarkers": int(len(found) - len(found_ids))}
            if best is None or score < best["frameCenterShiftP95Px"]:
                best = candidate
        results.append({"source": str(source), "pose": int(view["pose"]), "bestFrame": best})
    measurable = [r["bestFrame"] for r in results if r["bestFrame"]]
    return {"views": results, "viewsWithRedetection": len(measurable),
            "viewsTotal": len(results),
            "medianOfViewCenterP95Px": float(np.median([r["frameCenterShiftP95Px"] for r in measurable])) if measurable else None,
            "medianOfViewCornerMeanPx": float(np.median([r["cornerMeanShiftMedianPx"] for r in measurable])) if measurable else None,
            "medianOfViewCornerP95Px": float(np.median([r["cornerMeanShiftP95Px"] for r in measurable])) if measurable else None}


def held_pose_rms(camera_views, held_views, flags, initial=None):
    _, k, d, _, _ = fit(camera_views, flags, initial)
    errors = []
    for view in held_views:
        _, _, delta = eval_pose(view, k, d)
        errors.extend(np.linalg.norm(delta, axis=1))
    return float(np.sqrt(np.mean(np.square(errors))))


def independent_final_validation(training_views, final_views, flags, target=.5,
                                 initial=None, minimum_final_poses=4):
    """Fit only on development views and score untouched whole physical poses."""
    if not training_views or not final_views:
        raise ValueError("Training and final-test views must both be nonempty.")
    training_poses={int(view["pose"]) for view in training_views}
    final_poses={int(view["pose"]) for view in final_views}
    if training_poses & final_poses:
        raise ValueError("A physical pose appears in both training and final-test data.")
    training_rms,k,d,_,_=fit(training_views,flags,initial)
    pose_rows=[]
    all_deltas=[]
    for pose in sorted(final_poses):
        deltas=[]
        for view in (item for item in final_views if int(item["pose"])==pose):
            _,_,delta=eval_pose(view,k,d)
            deltas.append(delta)
        joined=np.vstack(deltas)
        all_deltas.append(joined)
        pose_rows.append({"pose":int(pose),**stats(joined)})
    pooled=stats(np.vstack(all_deltas))
    worst=max(row["rmsPx"] for row in pose_rows)
    enough=len(final_poses)>=minimum_final_poses
    passed=bool(enough and worst<=target)
    return {"status":"passed" if passed else "failed" if enough else "provisional",
            "split":"independent physical-pose final test; intrinsics fit from training sessions only",
            "modelFlags":int(flags),"targetRmsPx":float(target),
            "minimumFinalPoseCount":int(minimum_final_poses),
            "trainingPoseCount":len(training_poses),"trainingViewCount":len(training_views),
            "trainingFitRmsPx":float(training_rms),"finalPoseCount":len(final_poses),
            "finalViewCount":len(final_views),"worstFinalPoseRmsPx":float(worst),
            "pooledFinalCornerRmsPx":pooled["rmsPx"],"pooledFinalResiduals":pooled,
            "finalPoseResults":pose_rows,"cameraMatrix":k.tolist(),
            "distortionOpenCV":d.ravel().tolist(),"imageSize":list(map(int,training_views[0]["size"])),
            "meetsTarget":passed,
            "reason":None if passed else ("The independent final poses exceed the requested held-out RMS target."
                                           if enough else "At least four untouched physical final-test poses are required.")}


def independent_final_validation_sessions(training_session_paths, final_test_session_paths,
                                           model_name="baseline_fix_k3", target=.5):
    """Load raw sessions, check compatibility, and keep final poses out of fitting."""
    if model_name not in MODELS:
        raise ValueError(f"Unknown distortion model {model_name!r}.")
    training_roots=[Path(path).expanduser().resolve() for path in training_session_paths]
    final_roots=[Path(path).expanduser().resolve() for path in final_test_session_paths]
    if not training_roots or not final_roots:
        raise ValueError("Provide at least one training session and one final-test session.")
    if set(training_roots)&set(final_roots):
        raise ValueError("Training and final-test sessions must be disjoint.")
    roots=training_roots+final_roots
    reports=[]
    for root in roots:
        report_path=root/"calibration.json"
        if not report_path.is_file():
            raise ValueError(f"No calibration.json found at {report_path}.")
        report=combine.read_json(report_path)
        if report.get("combinedFrom"):
            raise ValueError(f"Pass raw session folders, not a combined report: {root}.")
        reports.append(report)
    if any(report.get("schema")!="monitor-camera-calibration/v1" for report in reports):
        raise ValueError("Only monitor-camera-calibration/v1 sessions are supported.")
    combine.require_compatible(reports,roots)
    observations={"training":{mode:[] for mode in combine.calibration.MODES},
                  "finalTest":{mode:[] for mode in combine.calibration.MODES}}
    pose_offset=0
    for index,(root,report) in enumerate(zip(roots,reports)):
        dataset=combine.load_dataset(root,report,pose_offset)
        split="training" if index<len(training_roots) else "finalTest"
        for mode,views in dataset.items():
            observations[split][mode].extend(views)
        local_poses=[int(view["pose"])-pose_offset for views in dataset.values() for view in views]
        pose_offset+=max(local_poses,default=-1)+1
    camera=reports[0]["cameraMetadata"]
    results={}
    for mode in combine.calibration.MODES:
        train=observations["training"][mode]
        test=observations["finalTest"][mode]
        if not train or not test:
            results[mode]={"status":"unavailable",
                           "reason":"Training or independent final-test sessions contain no point arrays for this mode."}
            continue
        initial=None
        if mode=="full-res":
            try:
                from camera_geometry import metadata_model
                initial=np.asarray(metadata_model(camera,train[0]["profile"])["K"],dtype=np.float64)
            except (ImportError,ValueError,KeyError,TypeError):
                initial=None
        try:
            results[mode]=independent_final_validation(train,test,MODELS[model_name],target,initial)
        except (cv2.error,ValueError) as error:
            results[mode]={"status":"unavailable","reason":str(error)}
    return {"schema":"monitor-camera-independent-final-validation/v1",
            "modelName":model_name,"sourceDatasetIds":{"training":[str(path) for path in training_roots],
                                                         "finalTest":[str(path) for path in final_roots]},
            "resultPolicy":"The final-test views are never included in the intrinsic fit or model selection.",
            "modes":results}


def nested_grouped_validation(views, seed=23, outer_folds=4, initial=None):
    """Nested pose-grouped CV; exploratory until a separate final pose set exists."""
    poses = np.asarray(sorted({v["pose"] for v in views}))
    rng = np.random.default_rng(seed)
    shuffled = poses.copy()
    rng.shuffle(shuffled)
    outer_groups = [set(chunk.tolist()) for chunk in np.array_split(shuffled, min(outer_folds, len(shuffled)))]
    fold_results = []
    all_outer_errors = {name: [] for name in MODELS}
    for outer_index, outer_test_poses in enumerate(outer_groups):
        outer_train = [v for v in views if v["pose"] not in outer_test_poses]
        outer_test = [v for v in views if v["pose"] in outer_test_poses]
        inner_poses = sorted({v["pose"] for v in outer_train})
        selected_scores = {}
        for name, flags in MODELS.items():
            inner_pose_scores = []
            for held_pose in inner_poses:
                train = [v for v in outer_train if v["pose"] != held_pose]
                held = [v for v in outer_train if v["pose"] == held_pose]
                inner_pose_scores.append(held_pose_rms(train, held, flags, initial))
            selected_scores[name] = float(max(inner_pose_scores))
        selected = min(selected_scores, key=selected_scores.get)
        selected_errors = []
        for pose in sorted(outer_test_poses):
            train = [v for v in outer_train]
            held = [v for v in outer_test if v["pose"] == pose]
            error = held_pose_rms(train, held, MODELS[selected], initial)
            selected_errors.append({"pose": int(pose), "rmsPx": error})
            all_outer_errors[selected].append(error)
        fold_results.append({"fold": outer_index, "outerTestPoses": sorted(map(int, outer_test_poses)),
                             "selectedModelByInnerWorstPoseRms": selected,
                             "innerWorstPoseRmsByModel": selected_scores,
                             "outerPoseResults": selected_errors})
    all_scores = [x["rmsPx"] for fold in fold_results for x in fold["outerPoseResults"]]
    return {"status": "exploratory; no untouched final physical poses remain",
            "grouping": "physical pose; captures/patterns at the same pose stay together",
            "selectionObjective": "minimum inner-CV worst-pose RMS",
            "outerPoseRms": {"worst": float(max(all_scores)),
                             "meanPoseRms": float(np.mean(all_scores)),
                             "pooledPoseRms": float(np.sqrt(np.mean(np.square(all_scores))))},
            "selectionCounts": {name: sum(f["selectedModelByInnerWorstPoseRms"] == name
                                          for f in fold_results) for name in MODELS},
            "folds": fold_results}


def radius_sensitivity(views, reference_radius_mm, initial=None):
    """Explore cylindrical-target radius sensitivity without changing saved views."""
    if not reference_radius_mm or reference_radius_mm <= 0:
        return {"status": "unavailable", "reason": "No positive reference cylinder radius was recorded."}
    radii = [2500., 3000., 3400., float(reference_radius_mm), 4300., 5000., 7000., None]
    original_objects = [np.asarray(view["object"], dtype=np.float64) for view in views]
    results = []
    for candidate_radius in radii:
        candidate_views = []
        for view, points in zip(views, original_objects):
            theta = np.arctan2(points[:, 0], reference_radius_mm + points[:, 2])
            arc = reference_radius_mm * theta
            if candidate_radius is None:
                obj = np.column_stack((arc, points[:, 1], np.zeros(len(points))))
            else:
                angle = arc / candidate_radius
                obj = np.column_stack((candidate_radius*np.sin(angle), points[:, 1],
                                       candidate_radius*(np.cos(angle)-1)))
            candidate = dict(view)
            candidate["object"] = obj.astype(np.float32)
            candidate_views.append(candidate)
        pose_scores = []
        for pose in sorted({int(view["pose"]) for view in candidate_views}):
            train = [view for view in candidate_views if view["pose"] != pose]
            held = [view for view in candidate_views if view["pose"] == pose]
            pose_scores.append({"pose": pose, "rmsPx": held_pose_rms(train, held, MODELS["baseline_fix_k3"],initial)})
        values = [item["rmsPx"] for item in pose_scores]
        results.append({"radiusMm": candidate_radius,
                        "meanPoseRmsPx": float(np.mean(values)),
                        "pooledPoseRmsPx": float(np.sqrt(np.mean(np.square(values)))),
                        "worstPoseRmsPx": float(max(values)), "poseResults": pose_scores})
    best = min(results, key=lambda item: item["pooledPoseRmsPx"])
    return {"status": "exploratory; sensitivity analysis, not a physical radius measurement",
            "referenceRadiusMm": float(reference_radius_mm),
            "radiusParameterization": "horizontal circular cylinder; screen vertical axis is cylinder axis",
            "candidateResults": results,
            "bestTestedCandidateByPooledPoseRms": best["radiusMm"]}


def write_diagnostic_plots(result, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    for mode, entry in result["models"].items():
        residuals=entry.get("baselineResiduals",[])
        if residuals:
            x=np.asarray([item["x"] for item in residuals]);y=np.asarray([item["y"] for item in residuals])
            dx=np.asarray([item["dx"] for item in residuals]);dy=np.asarray([item["dy"] for item in residuals])
            error=np.hypot(dx,dy);fig,axes=plt.subplots(1,2,figsize=(14,6),constrained_layout=True)
            image_size=(3840,2160) if mode=="full-res" else (1280,720)
            scatter=axes[0].scatter(x,y,c=error,s=5,cmap="magma",vmin=0,vmax=np.quantile(error,.98))
            axes[0].invert_yaxis();axes[0].set_aspect("equal")
            axes[0].set(xlabel="x (px)",ylabel="y (px)",title=f"{mode}: grouped held-out corner error")
            fig.colorbar(scatter,ax=axes[0],label="error (px)")
            bins_x=np.clip((x/image_size[0]*12).astype(int),0,11)
            bins_y=np.clip((y/image_size[1]*8).astype(int),0,7)
            gx=[];gy=[];ux=[];uy=[]
            for iy in range(8):
                for ix in range(12):
                    selected=(bins_x==ix)&(bins_y==iy)
                    if np.count_nonzero(selected)<8:continue
                    gx.append(np.median(x[selected]));gy.append(np.median(y[selected]))
                    ux.append(np.median(dx[selected]));uy.append(np.median(dy[selected]))
            axes[1].quiver(gx,gy,ux,uy,angles="xy",scale_units="xy",scale=.1,width=.004)
            axes[1].invert_yaxis();axes[1].set_aspect("equal")
            axes[1].set(xlabel="x (px)",ylabel="y (px)",title="Median residual vectors (10x magnified)")
            axes[1].grid(alpha=.25)
            fig.savefig(output/f"{mode}_residual_map.png",dpi=150);plt.close(fig)
        poses=entry["models"]["baseline_fix_k3"]["poseResults"]
        if poses:
            fig,axis=plt.subplots(figsize=(11,4),constrained_layout=True)
            axis.bar([item["pose"] for item in poses],[item["rmsPx"] for item in poses],color="#4678a8")
            axis.axhline(.5,color="crimson",linestyle="--",label="0.5 px target")
            axis.set(xlabel="physical pose group",ylabel="held-out RMS (px)",
                     title=f"{mode}: worst held-out pose {max(item['rmsPx'] for item in poses):.3f} px")
            axis.legend();fig.savefig(output/f"{mode}_per_pose.png",dpi=150);plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, nargs="?",
                        help="Session to audit; for final validation use --training-session and --final-test-session.")
    parser.add_argument("--training-session", action="append", type=Path,
                        help="Raw development session; repeat this option to add sessions.")
    parser.add_argument("--final-test-session", action="append", type=Path,
                        help="Untouched raw final-test session; repeat this option to add sessions.")
    parser.add_argument("--model", choices=sorted(MODELS), default="baseline_fix_k3",
                        help="Fixed distortion model selected using training data only.")
    parser.add_argument("--target", type=float, default=.5,
                        help="Worst whole-pose held-out RMS target in pixels.")
    parser.add_argument("--output", type=Path, default=Path("/tmp/monitor-calibration-geometry-audit"))
    args = parser.parse_args()
    if args.final_test_session:
        training_sessions=args.training_session or ([args.session] if args.session else [])
        if not training_sessions:
            parser.error("Provide a training session with --training-session or the positional session argument.")
        if not np.isfinite(args.target) or args.target<=0:
            parser.error("--target must be finite and positive.")
        try:
            result=independent_final_validation_sessions(training_sessions,args.final_test_session,
                                                         args.model,args.target)
        except (OSError,ValueError,KeyError,TypeError,cv2.error) as error:
            parser.error(str(error))
        args.output.mkdir(parents=True,exist_ok=True)
        output_path=args.output/"independent_final_validation.json"
        output_path.write_text(json.dumps(result,indent=2)+"\n")
        print(f"Independent final validation: {output_path}")
        for mode,entry in result["modes"].items():
            print(f"{mode}: {entry.get('status','unavailable')} · "
                  f"{entry.get('worstFinalPoseRmsPx','n/a')} px worst pose · "
                  f"{entry.get('finalPoseCount',0)} untouched poses")
        return
    if args.training_session:
        parser.error("--training-session requires at least one --final-test-session.")
    if args.session is None:
        parser.error("Provide a session to audit or independent training/final-test sessions.")
    report_path = args.session / "calibration.json"
    report = combine.read_json(report_path)
    data = combine.load_dataset(args.session, report, 0)
    radius_mm = (report.get("display") or {}).get("radiusMm")
    initial_by_mode={mode:None for mode in data}
    metadata_model_status="not used"
    if data.get("full-res"):
        try:
            from camera_geometry import metadata_model
            initial_by_mode["full-res"]=np.asarray(metadata_model(
                report["cameraMetadata"],data["full-res"][0]["profile"])["K"],dtype=np.float64)
            metadata_model_status="Camera2 intrinsics mapped through recorded centered output-aspect crop"
        except (ImportError,ValueError,KeyError,TypeError) as error:
            metadata_model_status=f"unavailable; used production default initialization ({error})"
    folders = sorted(args.session.glob("position-*-capture-*"))
    for mode, views in data.items():
        paths = [folder / f"{mode}-points.npz" for folder in folders
                 if (folder / f"{mode}-points.npz").is_file()]
        if len(paths) == len(views):
            for view, path in zip(views, paths):
                view["sourcePath"] = str(path.resolve())
    args.output.mkdir(parents=True, exist_ok=True)
    result = {"session": str(args.session.resolve()), "models": {}, "notes": [
        "Grouped by stored physical pose; every capture at a pose is held out together.",
        "Held-out camera pose is estimated from alternating whole markers, then scored on withheld markers.",
        "The existing poses are exploratory model comparison, not a final independent test set.",
        f"Full-resolution initialization: {metadata_model_status}."]}
    for mode, views in data.items():
        if not views:
            continue
        mode_entry = {"views": len(views), "poses": len({v['pose'] for v in views}), "models": {}}
        mode_entry["initialCameraMatrix"]=(initial_by_mode[mode].tolist() if initial_by_mode.get(mode) is not None
                                            else "production default focal/center initialization")
        mode_entry["savedVsRedetected"] = redetection_audit(args.session, views, mode)
        mode_entry["nestedGroupedValidation"] = nested_grouped_validation(views,initial=initial_by_mode.get(mode))
        mode_entry["cylinderRadiusSensitivity"] = radius_sensitivity(views,radius_mm,initial_by_mode.get(mode))
        result["models"][mode] = mode_entry
        for name, flags in MODELS.items():
            try:
                rows, residuals, folds = grouped_audit(views, flags,initial_by_mode.get(mode))
                flat = np.array([[r["dx"], r["dy"]] for r in residuals])
                summary = {"pooled": stats(flat), "worstPoseRmsPx": max(r["rmsPx"] for r in rows),
                           "poseResults": rows, "foldParameterStability": parameter_stability(folds),
                           "foldFits": folds, "distortionModelFlags": int(flags)}
                # Final all-view fit is diagnostic only; fold scores are the model comparison.
                rms, k, d, _, _ = fit(views, flags,initial_by_mode.get(mode))
                summary["allViewFitRmsPx"] = float(rms)
                summary["cameraMatrix"] = k.tolist()
                summary["distortionOpenCV"] = d.ravel().tolist()
                if name=="baseline_fix_k3":
                    try:
                        summary["camera2MappingComparison"]=metadata_transfer_comparison(
                            report["cameraMetadata"],views[0]["profile"],k,mode)
                    except (ImportError,ValueError,KeyError,TypeError) as error:
                        summary["camera2MappingComparison"]={"status":"unavailable","reason":str(error)}
                # Compare each leave-pose-out solution to the all-view map in the same pixels.
                grid = np.float64([(x, y) for y in np.linspace(.03, .97, 7)
                                   for x in np.linspace(.03, .97, 9)]) * (np.asarray(views[0]["size"]) - 1)
                reference = cv2.undistortPoints(grid, k, d, P=k)
                map_drift = []
                for fold in folds:
                    fk = np.float64([[fold["fx"], 0, fold["cx"]],
                                     [0, fold["fy"], fold["cy"]], [0, 0, 1]])
                    fd = np.asarray(fold["distortion"], dtype=float)
                    shift = cv2.undistortPoints(grid, fk, fd, P=fk) - reference
                    map_drift.extend(np.linalg.norm(shift, axis=2).ravel())
                summary["leavePoseOutUndistortionMapDriftPx"] = {
                    "median": float(np.median(map_drift)), "p95": float(np.quantile(map_drift, .95)),
                    "max": float(np.max(map_drift))}
                mode_entry["models"][name] = summary
                if name == "baseline_fix_k3":
                    mode_entry["baselineResiduals"] = residuals
            except Exception as exc:  # retain failure as data; other variants still run
                mode_entry["models"][name] = {"error": f"{type(exc).__name__}: {exc}"}

    json_path = args.output / "geometry_diagnostics.json"
    json_path.write_text(json.dumps(result, indent=2) + "\n")
    write_diagnostic_plots(result,args.output)
    for mode, entry in result["models"].items():
        rows = entry.get("models", {}).get("baseline_fix_k3", {}).get("poseResults", [])
        if rows:
            with (args.output / f"{mode}_per_pose.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader(); writer.writerows(rows)
        residuals = entry.get("baselineResiduals", [])
        if residuals:
            with (args.output / f"{mode}_residual_vectors.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(residuals[0]))
                writer.writeheader(); writer.writerows(residuals)
    print(json.dumps({mode: {name: {"pooled": model.get("pooled"),
                                    "worstPoseRmsPx": model.get("worstPoseRmsPx"),
                                    "error": model.get("error")}
                      for name, model in entry["models"].items()}
                      for mode, entry in result["models"].items()}, indent=2))
    print(f"Detailed report: {json_path}")


if __name__ == "__main__":
    main()
