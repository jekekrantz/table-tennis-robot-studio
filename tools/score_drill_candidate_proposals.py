"""Score and conservatively filter saved signed detector proposals.

Candidate labels come from accepted image-only trajectories: proposals within
``positive_radius_px`` of the fitted image path are positive examples, and
proposals farther than ``negative_radius_px`` in the same frames are negatives.
The held-out shots set a low confidence threshold so filtering retains nearly
all track-consistent proposals.
"""
import argparse
import json
import math
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from tools.drill_workspace import read_json, write_json


FEATURES = ("log_noise_normalized_strength", "log_min_size", "log_area",
            "log_aspect_ratio", "log_image_edge_distance")


def feature_row(candidate, width, height):
    x, y = float(candidate["xPx"]), float(candidate["yPx"])
    w, h = max(1., float(candidate["widthPx"])), max(1., float(candidate["heightPx"]))
    strength = float(candidate["strength"])
    area = float(candidate["areaPx"])
    edge = max(0., min(x, width-x, y, height-y))
    return np.array([math.log1p(max(0., strength)), math.log1p(min(w,h)),
                     math.log1p(max(0.,area)), math.log1p(max(w,h)/min(w,h)),
                     math.log1p(edge)], dtype=np.float32)


def shot_proposals(folder, number):
    per_shot = folder / "candidate-proposals" / f"{number}.json"
    if per_shot.is_file():
        return read_json(per_shot)
    combined = read_json(folder / "candidate-proposals.json")
    return next(row for row in combined["shots"] if row["number"] == number)


def trajectory_labels(shot, proposal, width, height, positive_radius, negative_radius,
                      negatives_per_frame, rng):
    path = {int(row[0]): np.asarray(row[-2:],dtype=float)
            for row in shot.get("fitSamples", [])}
    xrows, yrows = [], []
    for frame in proposal["frames"]:
        target = path.get(int(frame["frame"]))
        candidates = frame["candidates"]
        if target is None or not candidates:
            continue
        rows = [(candidate, feature_row(candidate,width,height),
                 float(np.linalg.norm(np.array([candidate["xPx"],candidate["yPx"]])-target)))
                for candidate in candidates]
        positive = [features for _,features,distance in rows if distance <= positive_radius]
        negative = [features for _,features,distance in rows if distance >= negative_radius]
        if not positive:
            continue
        xrows.extend(positive); yrows.extend([1]*len(positive))
        if len(negative)>negatives_per_frame:
            ids=rng.choice(len(negative),negatives_per_frame,replace=False)
            negative=[negative[i] for i in ids]
        xrows.extend(negative); yrows.extend([0]*len(negative))
    return xrows,yrows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis",type=Path,help="Saved observations, trajectories, and candidate proposals")
    parser.add_argument("output",type=Path,help="Estimation workspace to update with scored proposals")
    parser.add_argument("--positive-radius-px",type=float,default=8.)
    parser.add_argument("--negative-radius-px",type=float,default=30.)
    parser.add_argument("--negative-proposals-per-frame",type=int,default=8)
    parser.add_argument("--positive-loss",type=float,default=.0001,
                        help="Maximum held-out positive fraction below the filter threshold")
    parser.add_argument("--min-logit-margin",type=float,default=.1,
                        help="Lower the held-out quantile threshold by this score margin")
    args=parser.parse_args()
    analysis=args.analysis.resolve(); output=args.output.resolve()
    rng=np.random.default_rng(20261128)
    training_x=[];training_y=[];validation_x=[];validation_y=[]
    training_keys=[];validation_keys=[];run_data=[]
    width,height=1280,720

    for out_run in sorted(output.glob("drill-run-*")):
        in_run=analysis/out_run.name
        camera=read_json(in_run/"camera.json")
        width,height=camera.get("imageSize",[1280,720])
        trajectories=read_json(out_run/"trajectories.json")["shots"]
        shot_lookup={shot["number"]:shot for shot in trajectories}
        observations=read_json(in_run/"observations.json")["shots"]
        observation_lookup={shot["number"]:shot for shot in observations}
        for number in sorted(observation_lookup):
            fit=shot_lookup[number]
            if fit.get("status")!="table_bounce":
                continue
            proposal=shot_proposals(in_run,number)
            x,y=trajectory_labels(fit,proposal,width,height,args.positive_radius_px,
                                  args.negative_radius_px,args.negative_proposals_per_frame,rng)
            if not x:
                continue
            # Hold out whole shots; each run has a distinct deterministic key.
            token=int(out_run.name.split("-")[2])
            validation=(int(number)*31+token%97)%5==0
            dest_x=validation_x if validation else training_x
            dest_y=validation_y if validation else training_y
            dest_x.extend(x);dest_y.extend(y)
            (validation_keys if validation else training_keys).append((out_run.name,number))
        run_data.append((out_run,in_run))

    if not training_x or not validation_x or len(set(training_y))<2:
        raise ValueError("Insufficient successful trajectories for held-out candidate scoring")
    scaler=StandardScaler().fit(np.asarray(training_x,dtype=np.float32))
    classifier=LogisticRegression(C=.8,class_weight="balanced",max_iter=300,solver="lbfgs")
    classifier.fit(scaler.transform(np.asarray(training_x,dtype=np.float32)),np.asarray(training_y))
    valid_x=np.asarray(validation_x,dtype=np.float32)
    valid_y=np.asarray(validation_y,dtype=np.int8)
    valid_logits=classifier.decision_function(scaler.transform(valid_x))
    positive_logits=valid_logits[valid_y==1]
    negative_logits=valid_logits[valid_y==0]
    threshold=float(np.quantile(positive_logits,args.positive_loss)-args.min_logit_margin)
    validation_positive_recall=float(np.mean(positive_logits>=threshold))
    validation_hard_negative_keep=float(np.mean(negative_logits>=threshold))
    coef=classifier.coef_[0].tolist()

    model_report={
        "schema":"table-tennis-robot-studio/candidate-score/v1",
        "features":list(FEATURES),"featureMean":scaler.mean_.tolist(),
        "featureScale":scaler.scale_.tolist(),"scaledCoefficients":coef,
        "intercept":float(classifier.intercept_[0]),"filterThresholdLogit":threshold,
        "positiveRadiusPx":args.positive_radius_px,
        "negativeRadiusPx":args.negative_radius_px,
        "targetHeldOutPositiveLoss":args.positive_loss,
        "heldOutPositiveRecall":validation_positive_recall,
        "heldOutHardNegativeKeepRate":validation_hard_negative_keep,
        "trainingPositiveCount":int(sum(training_y)),
        "trainingNegativeCount":int(len(training_y)-sum(training_y)),
        "heldOutPositiveCount":int(sum(validation_y)),
        "heldOutNegativeCount":int(len(validation_y)-sum(validation_y)),
        "trainingShots":len(training_keys),"heldOutShots":len(validation_keys),
        "noiseNormalization":"strength is the signed detector's mean |residual|/local temporal noise evidence, scaled by 12",
        "probabilityCalibration":"relative score only; balanced logistic output is not a calibrated probability",
    }

    total=kept=removed=0
    by_run=[]
    for out_run,in_run in run_data:
        trajectories=read_json(out_run/"trajectories.json")["shots"]
        shots=[];run_total=run_kept=0
        for fit in trajectories:
            number=fit["number"]
            proposal=shot_proposals(in_run,number)
            new_frames=[]
            for frame in proposal["frames"]:
                scored=[]
                candidates=frame["candidates"]
                feature_matrix=np.asarray([feature_row(raw,width,height) for raw in candidates],
                                          dtype=np.float32)
                logits=classifier.decision_function(scaler.transform(feature_matrix))
                for raw,logit in zip(candidates,logits,strict=True):
                    logit=float(logit)
                    score=1./(1.+math.exp(-max(-60.,min(60.,logit))))
                    x,y=float(raw["xPx"]),float(raw["yPx"])
                    edge=max(0.,min(x,width-x,y,height-y))
                    w,h=float(raw["widthPx"]),float(raw["heightPx"])
                    candidate={**raw,"noiseNormalizedStrength":raw["strength"],
                               "minSizePx":min(w,h),"maxSizePx":max(w,h),
                               "aspectRatio":max(w,h)/max(1.,min(w,h)),
                               "edgeDistancePx":round(edge,2),
                               "candidateScore":round(score,6),
                               "scoreLogit":round(logit,4)}
                    total+=1;run_total+=1
                    if logit>=threshold:
                        scored.append(candidate);kept+=1;run_kept+=1
                if scored:
                    new_frames.append({"frame":frame["frame"],"candidates":scored,
                                       "originalCount":len(frame["candidates"]),
                                       "filteredCount":len(frame["candidates"])-len(scored)})
            shots.append({"number":number,"frames":new_frames})
        proposal_dir=out_run/"candidate-proposals"
        if proposal_dir.is_symlink():
            proposal_dir.unlink()
        elif proposal_dir.exists():
            import shutil;shutil.rmtree(proposal_dir)
        proposal_dir.mkdir(parents=True,exist_ok=True)
        for shot in shots:
            write_json(proposal_dir/f"{shot['number']}.json",shot)
        write_json(out_run/"candidate-proposals.json",{
            "schema":"table-tennis-robot-studio/scored-proposals-index/v1",
            "run":out_run.name,"proposalMode":"paired-signed-v2 + learned conservative score",
            "candidateScoreModel":"../candidate-detection-score-model.json",
            "shots":[{"number":shot["number"],"framesWithCandidates":len(shot["frames"]),
                      "candidateCount":sum(len(frame["candidates"]) for frame in shot["frames"])}
                     for shot in shots]})
        by_run.append({"run":out_run.name,"before":run_total,"kept":run_kept,
                       "removed":run_total-run_kept})
    model_report.update({"candidateCountBefore":total,"candidateCountKept":kept,
                         "candidateCountRemoved":total-kept,
                         "candidateKeepRate":kept/max(1,total),
                         "candidateRemovalRate":(total-kept)/max(1,total),
                         "runs":by_run})
    write_json(output/"candidate-detection-score-model.json",model_report)
    print(json.dumps({key:model_report[key] for key in (
        "heldOutPositiveRecall","heldOutHardNegativeKeepRate","candidateCountBefore",
        "candidateCountKept","candidateCountRemoved","candidateRemovalRate","runs")},indent=2))


if __name__=="__main__":
    main()
