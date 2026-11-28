"""Compare a common ball illumination fit across shortlisted RANSAC hypotheses."""
import argparse
import math
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares, lsq_linear
from scipy.special import expit

from tools.inspect_drill_ransac import detector_patch
from tools.analyze_drill_dataset import load_recording
from tools.drill_workspace import read_json
from tools.fit_drill_geometry import Camera
from tools.fit_drill_trajectories import write_json
from tools.refit_drill_ransac_spin import refit_spin

TERMS = ["Ambient","Upper left","Overhead","Upper right","Front"]


def basis(x, y, candidate, directions):
    blur,angle,row_ratio = candidate["motion"]
    dx,dy = x-candidate["x"],y-candidate["y"]
    offsets = (np.linspace(-.5,.5,7)[:,None]+row_ratio*dy)*blur
    u,v = dx-np.cos(angle)*offsets,dy-np.sin(angle)*offsets
    radius = candidate["diameter"]*.5
    distance = np.hypot(u,v)
    opacity = expit((radius-distance)/.55)
    normals = np.stack((u/radius,v/radius,np.sqrt(np.maximum(0.,1.-(distance/radius)**2))),axis=-1)
    normals /= np.maximum(1.,np.linalg.norm(normals,axis=-1,keepdims=True))
    lambert = np.maximum(0.,normals@directions.T)
    return np.column_stack((opacity.mean(axis=0),(opacity[...,None]*lambert).mean(axis=0)))


def robust_cost(residual):
    return np.mean(9*(np.hypot(1,residual/3)-1))


def geometric_votes(row, detections, sigma, gate):
    triples = [row[6:9],*(row[9] if len(row)>9 else [])]
    votes = []
    for (_,_,error),detection in zip(triples,detections):
        quality = math.log1p(np.clip(detection["score"],0,8000)/100)/math.log(81)
        votes.append((1+quality)*math.exp(-math.sqrt(2)*max(0.,error/sigma-1.5)/1.5) if error<gate*sigma else 0.)
    return np.asarray(votes)


def directions_for(camera):
    up = camera.r[:2,2].copy()
    up /= np.linalg.norm(up)
    sideways = np.array([-up[1],up[0]])
    directions = np.array([np.r_[.58*up-.52*sideways,.64],np.r_[.80*up,.60],
                           np.r_[.58*up+.52*sideways,.64],[0.,0.,1.]])
    return directions/np.linalg.norm(directions,axis=1,keepdims=True)


def solve_lighting(choices):
    design = np.concatenate([patch[0] for patch in choices])
    target = np.concatenate([patch[1] for patch in choices])
    initial = np.array([105.,25.,35.,25.,10.])
    prior = .04*np.eye(len(initial))
    coefficients = initial.copy()
    for _ in range(4):
        weights = (1+((design@coefficients-target)/3)**2)**(-.25)
        coefficients = lsq_linear(np.vstack((design*weights[:,None],prior)),
                                  np.r_[target*weights,prior@initial],bounds=(0.,255.)).x
    if coefficients.sum()>255:
        coefficients *= 255./coefficients.sum()
    return coefficients


def calculate(source, analysis, shot, report, output, *, image_patches=None):
    cam = Camera(read_json(analysis/"camera.json"))
    direction = directions_for(cam)
    recording = load_recording(source)
    if image_patches is None:
        background = cv2.imread(str(analysis/"diagnostic-backgrounds"/f"{shot}.png"),0)
        models = read_json(analysis/"detection-refinement.json")[str(shot)]
    detections = {d["frame"]:[d,*d.get("alternatives",[])] for d in report["detections"]}
    held = set(report["heldOutFrames"])
    sigma,gate=(report["defaults"][key] for key in ("sigma","gate"))
    patches = {}
    direct_patch = None
    for index,(frame,group) in enumerate(detections.items()):
        if frame!=50038 and index%3 and len(group)==1:
            continue
        if image_patches is None:
            if str(frame) not in models:
                continue
            gray,bg,variance,x0,y0=detector_patch(recording,frame,models[str(frame)],background)
        else:
            if frame not in image_patches:
                continue
            gray,bg,variance,x0,y0=image_patches[frame]
        yy,xx=np.indices(gray.shape)
        x,y=xx.ravel()+x0,yy.ravel()+y0
        keep=np.zeros(len(x),dtype=bool)
        for candidate in group:
            blur = candidate["motion"][0]
            keep |= np.hypot(x-candidate["x"],y-candidate["y"]) < candidate["diameter"]/2+blur/2+3
        sampled = np.flatnonzero(keep)[::3]
        chunks=[]
        for candidate in group:
            A=basis(x[sampled],y[sampled],candidate,direction)
            inv_noise=1/np.sqrt(variance.ravel()[sampled])
            target=(gray.ravel()[sampled]-(1-A[:,0])*bg.ravel()[sampled])*inv_noise
            chunks.append((A*inv_noise[:,None],target))
        patches[frame]=chunks
        if output is not None and frame==50038:
            direct_patch=(gray,bg,variance,x,y,keep)

    def hypothesis_support(candidate):
        return sum(max(geometric_votes(row,detections[row[0]],sigma,gate)) for row in candidate["samples"] if row[0] not in held)

    shortlist=sorted(report["variants"]["Grouped detections"],key=hypothesis_support,reverse=True)[:12]
    experiments=[]
    for item in shortlist:
        observations = {row[0]:geometric_votes(row,detections[row[0]],sigma,gate) for row in item["samples"] if row[0] in patches}
        base = {f:x[:len(patches[f])] for f,x in observations.items()}
        training = {f:vote for f,vote in base.items() if f not in held and vote.max()>0}
        if len(training)<12:
            continue
        choices={f:int(vote.argmax()) for f,vote in training.items()}
        for _ in range(3):
            coefficients=solve_lighting([patches[f][slot] for f,slot in choices.items()])
            scores={f:[math.exp(-robust_cost(A@coefficients-y)/8) for A,y in patches[f]] for f in base}
            choices={f:int(np.argmax(vote*(1+.35*np.asarray(scores[f][:len(vote)])))) for f,vote in training.items()}
        residuals=[patches[f][int(vote.argmax())][0]@coefficients-patches[f][int(vote.argmax())][1]
                   for f,vote in base.items() if f in held and vote.max()>0]
        rms=float(np.sqrt(np.mean(np.concatenate(residuals)**2))) if residuals else None
        experiments.append({**item,"lightingVotes":scores,"lightingCoefficients":coefficients.tolist(),
                            "sharedLightHeldRms":rms,"sharedLightTrainingFrames":len(training)})
    if not experiments:
        raise ValueError("No shortlist with enough illumination support")
    report["variants"]["Shared lighting"]=experiments
    winner=max(experiments,key=lambda c:hypothesis_support(c)+sum(max(x) for x in c["lightingVotes"].values())*.35)
    report["lighting"]={"terms":TERMS,"maxBonusPerDetection":.35,"shortlisted":len(experiments)}
    spin_candidates = refit_spin(recording, analysis, report)
    if spin_candidates:
        report["variants"]["Shared lighting + spin"] = spin_candidates
    if direct_patch is None:
        return
    gray,bg,variance,x,y,keep=direct_patch
    coefficients=np.asarray(winner["lightingCoefficients"])
    noise=np.sqrt(variance.ravel()[keep])

    def predict(candidate):
        A=basis(x,y,candidate,direction)
        return np.clip((1-A[:,0])*bg.ravel()+A@coefficients,0.,255.)

    fits=[]
    for candidate in detections[50038]:
        start=np.array([candidate["x"],candidate["y"],candidate["diameter"]])
        def with_state(q):
            return {**candidate,"x":q[0],"y":q[1],"diameter":q[2]}
        def residual(q):
            return (predict(with_state(q))[keep]-gray.ravel()[keep])/noise
        fit=least_squares(residual,start,bounds=(start-[4.,4.,3.],start+[4.,4.,3.]),
                          loss="soft_l1",f_scale=3,max_nfev=60)
        fits.append((fit.cost,with_state(fit.x),predict(candidate)))
    _,state,before=min(fits,key=lambda row:row[0])
    after=predict(state)
    path="detector-50038-shared-light.webp"
    if not cv2.imwrite(str(output/path),np.rint(after).reshape(gray.shape).astype(np.uint8),
                       [cv2.IMWRITE_WEBP_QUALITY,101]):
        raise OSError(f"Could not write {path}")
    report["detectorTrials"]["50038"]["shared"]={
        "image":path,"coefficients":coefficients.tolist(),"fitState":[float(state[k]) for k in ("x","y","diameter")],
        "mae":[float(np.mean(abs(estimate-gray.ravel())[keep])) for estimate in (before,after)],
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording",type=Path)
    parser.add_argument("analysis",type=Path)
    parser.add_argument("shot",type=int)
    parser.add_argument("review",type=Path)
    args=parser.parse_args()
    cv2.setNumThreads(1)
    report=read_json(args.review)
    calculate(args.recording,args.analysis,args.shot,report,args.review.parent)
    write_json(args.review,report)
    print(report["lighting"],report["detectorTrials"].get("50038",{}).get("shared"))


if __name__=="__main__":
    main()
