"""Prepare exact tracker backgrounds and render detection crops from native video."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import json
from pathlib import Path

import av
import cv2
import numpy as np

from tools.analyze_drill_dataset import load_recording, luma, scan, proposal_mask
from tools.build_ball_evidence_inspector import evidence_maps
from tools.drill_ball_background import predict_patch
from tools.drill_signed_ball_proposals import signed_proposal_maps
from tools.refine_signed_ball_silhouette import exposure_components, refine


def snapshot(task):
    source,analysis=task
    recording=load_recording(source)
    target=analysis/source.name/"diagnostic-backgrounds"
    target.mkdir(parents=True,exist_ok=True)

    def save(index,background):
        path=target/f"{index+1}.png"
        pending=target/f"{index+1}.tmp.png"
        if not cv2.imwrite(str(pending),background,[cv2.IMWRITE_PNG_COMPRESSION,1]):
            raise OSError(f"Could not write {path}")
        pending.replace(path)

    scan(recording,None,background_sink=save,detect=False)
    return source.name


@lru_cache(maxsize=8)
def recording_data(source, analysis):
    recording=load_recording(source)
    folder=analysis/source.name
    report=json.loads((folder/"observations.json").read_text())
    fits=json.loads((folder/"trajectories.json").read_text())["shots"]
    model_path = folder / "detection-refinement.json"
    models = json.loads(model_path.read_text()) if model_path.is_file() else {}
    return recording, folder, report, fits, models


def frames_by_index(recording, indices):
    indices = sorted(set(indices))
    if not indices:
        return {}
    wanted = recording.pts[indices]
    images = {}
    next_index = 0
    with av.open(str(recording.file(".mp4"))) as video:
        stream = video.streams.video[0]
        stream.codec_context.thread_count = 1
        video.seek(int(np.floor((wanted[0]/1e6)/stream.time_base)),stream=stream,backward=True)
        for image in video.decode(stream):
            if image.pts is None:
                continue
            pts = round(image.pts*image.time_base*1e6)
            expected = wanted[next_index]
            if abs(pts-expected)<=1:
                images[indices[next_index]] = luma(image)
                next_index += 1
                if next_index==len(indices):
                    break
            elif pts>expected+1:
                break
    if len(images)!=len(indices):
        raise ValueError("Could not match diagnostic frames to their encoded timestamps")
    return images


def frame_images(recording,frame):
    indices = [frame-4,frame-3,frame,frame+3,frame+4]
    images = frames_by_index(recording, indices)
    return [images[i] for i in indices]


def signed_colors(values,limit=64):
    amount=np.clip(np.abs(values)/limit,0,1)
    return np.stack([np.where(values<0,255,28)*amount,45*amount,
                     np.where(values>0,255,28)*amount],axis=-1).astype(np.uint8)


def curved_light_trial(observed, background, variance, fitted, camera, crop, model, exposure):
    """Compare a curved lighting model at the trajectory's approximate size."""
    world = np.asarray(fitted[2:5])
    depth = np.dot(camera["rotation"][2],world)+camera["translation"][2]
    if depth <= .1:
        return None
    k = camera["matrix"]
    diameter = .04*np.sqrt(k[0][0]*k[1][1])/depth
    if not 5. <= diameter <= 55.:
        return None
    x0,y0 = crop
    seed = np.asarray(fitted[-2:])-[x0,y0]
    yy,xx = np.indices(observed.shape)
    patch = model.get("backgroundPatch")
    motion = np.asarray(model["motionPriorPx"]) if "motionPriorPx" in model else (
        exposure*np.asarray(patch["velocityPxPerSec"]) if patch else
        model["blur"]*np.array([np.cos(model["angle"]),np.sin(model["angle"])]))
    ratio = model["readoutPerRow"]
    trial = refine(observed,background,variance,np.ones(observed.shape,bool),seed,
                   (.90*diameter,1.10*diameter),motion,fast=True,curved_light=True,
                   readout_ratio=ratio,motion_sigma_px=.65+.07*np.linalg.norm(motion),
                   diameter_prior=(diameter,.075*diameter))
    if not trial or "normalLight" not in trial or np.linalg.norm([trial["x"]-seed[0],trial["y"]-seed[1]])>4.:
        return None
    def overlay(m, x, y):
        u,v = (xx-x).ravel(),(yy-y).ravel()
        delta,_ = exposure_components(u,v,background.ravel(),m["diameter"],m["blur"],
                   m["angle"],m["brightness"],*m["shading"],v*ratio,m.get("normalLight"))
        return np.clip(background+delta.reshape(background.shape),0.,255.)
    previous = overlay(model,model["x"]-x0,model["y"]-y0)
    candidate = overlay(trial,trial["x"],trial["y"])
    region = np.hypot(xx-seed[0],yy-seed[1]) <= .5*(diameter+model["blur"])+5
    rms = lambda patch: float(np.sqrt(np.mean((observed[region]-patch[region])**2)))
    before,after = rms(previous),rms(candidate)
    return candidate,before,after,trial


def detection_geometry(model, detection, crop):
    x0,y0,w,h = crop
    _,x,y,width,height,*_ = detection
    if not model:
        return [[x-width/2,y-height/2],[x+width/2,y-height/2],
                [x+width/2,y+height/2],[x-width/2,y+height/2]]
    yy,xx = np.indices((h,w))
    u,v = (xx+x0-model["x"]).ravel(),(yy+y0-model["y"]).ravel()
    _,opacity=exposure_components(u,v,0.,model["diameter"],model["blur"],model["angle"],
        model["brightness"],*model["shading"],v*model["readoutPerRow"],model.get("normalLight"))
    contours,_ = cv2.findContours((opacity.reshape(h,w)>=.15).astype(np.uint8),
                                  cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    points = cv2.approxPolyDP(max(contours,key=cv2.contourArea),.4,True).reshape(-1,2)
    return (points+[x0,y0]).tolist()


def render(source,analysis,shot,frame,observed_only=False):
    recording,folder,report,fits,models=recording_data(source,analysis)
    observations=report["shots"]
    if not (1<=shot<=len(observations) and 4<=frame<len(recording.pts)-4):
        raise ValueError("Frame or shot is outside the recording")
    detection=next((row for row in observations[shot-1]["observations"] if row[0]==frame),None)
    if detection is None:
        raise ValueError("This frame has no saved detection for the selected shot")
    background=cv2.imread(str(folder/"diagnostic-backgrounds"/f"{shot}.png"),cv2.IMREAD_GRAYSCALE)
    if background is None:
        raise FileNotFoundError("Detection background snapshot is missing")
    _,x,y,w,h,*_=detection
    previous,previous_near,observed,next_near,next_image=frame_images(recording,frame)
    radius=int(np.clip(max(w,h)*1.3,24,72))
    x0,y0=int(np.clip(round(x)-radius,0,observed.shape[1]-2*radius)),int(np.clip(round(y)-radius,0,observed.shape[0]-2*radius))
    model = models.get(str(shot), {}).get(str(frame))
    if model and "crop" in model:
        x0, y0, crop_width, crop_height = model["crop"]
    else:
        crop_width = crop_height = 2*radius
    roi=np.s_[y0:y0+crop_height,x0:x0+crop_width]
    observed=observed[roi]
    if observed_only:
        camera = json.loads((folder/"camera.json").read_text())
        depth = [*camera["rotation"][2],camera["translation"][2]]
        focal = [camera["matrix"][0][0],camera["matrix"][1][1]]
        crop = [x0,y0,crop_width,crop_height]
        return observed, crop, depth, focal, detection_geometry(model,detection,crop)
    background=background[roi]
    raw_background = background
    temporal_samples = np.stack([image[roi].astype(float) for image in
                                 (previous,previous_near,next_near,next_image)])
    patch = (model or {}).get("backgroundPatch")
    if patch:
        offsets = recording.seconds[frame+np.array([-4,-3,3,4])] - recording.seconds[frame]
        _,background,variance,_,_ = predict_patch(raw_background,observed,temporal_samples,offsets,
                                                  patch["seed"],patch["velocityPxPerSec"],patch["radiusPx"])
    elif model:
        background = np.clip(model["backgroundGain"]*background+model["backgroundOffset"], 0, 255)
    temporal=observed.astype(np.int16)-np.minimum(previous[roi],next_image[roi])
    residual=observed.astype(np.int16)-background
    mask=proposal_mask(observed, raw_background, previous[roi], next_image[roi],
                       signed=report.get("proposalMode") == "signed") > 0
    rows=np.arange(y0,y0+crop_height)
    mask&=((rows>=60)&(rows<previous.shape[0]-4))[:,None]
    def bgr(image):
        return cv2.cvtColor(image,cv2.COLOR_GRAY2BGR)
    fit = fits[shot-1]
    track = fit.get("fitSamples", []) + fit.get("reboundExtensionSamples", [])
    fitted=next((sample for sample in track if sample[0]==frame),None)
    predicted=None
    if model:
        yy, xx = np.indices(observed.shape)
        u, v = xx.ravel()+x0-model["x"], yy.ravel()+y0-model["y"]
        delta,_ = exposure_components(u, v, background.ravel(), model["diameter"], model["blur"],
                               model["angle"], model["brightness"], *model["shading"],
                               v*model["readoutPerRow"], model.get("normalLight"))
        predicted = background + delta.reshape(observed.shape)
    panels=[("Observed luminance",bgr(observed)),
            ("Predicted background",bgr(np.rint(background).astype(np.uint8))),("Observed minus background",signed_colors(residual)),
            ("Temporal residual",signed_colors(temporal)),("Initial proposal mask",bgr(mask.astype(np.uint8)*255))]
    if report.get("proposalMode")=="paired-signed-v2":
        _,bright,dark = signed_proposal_maps(observed,raw_background,previous[roi],next_image[roi])
        if not patch:
            variance = np.maximum(9.,(1.4826*np.median(abs(temporal_samples-np.median(temporal_samples,axis=0)),axis=0))**2)
        z, _, evidence, smooth = evidence_maps(observed,background,variance,np.ones(observed.shape,bool))
        panels[3:5] = [("Bright and dark proposal lobes",signed_colors(bright.astype(float)-dark,1)),
                       ("Noise-normalized residual",signed_colors(z,8)),
                       ("Ball evidence",signed_colors(evidence,12)),
                       ("Smoothed ball evidence",signed_colors(smooth,6))]
    if predicted is not None:
        panels[3:3]=[("Rendered detector fit + background",bgr(np.rint(np.clip(predicted,0,255)).astype(np.uint8))),
                     ("Observed minus ball prediction",signed_colors(observed-predicted))]
        if fitted:
            if not patch:
                variance = np.maximum(9.,(1.4826*np.median(abs(temporal_samples-np.median(temporal_samples,axis=0)),axis=0))**2)
            camera = json.loads((folder/"camera.json").read_text())
            trial = curved_light_trial(observed,background,variance,fitted,camera,(x0,y0),model,
                                       report["medianExposureMs"]*.001)
            if trial:
                candidate,before,after,_ = trial
                panels.extend([(f"Curved light trial · RMS {before:.2f} to {after:.2f} Y",
                                bgr(np.rint(candidate).astype(np.uint8))),
                               ("Observed minus curved light trial",signed_colors(observed-candidate,24))])
    else:
        panels.append(("No saved direct ball fit", np.zeros((*observed.shape,3),np.uint8)))
    return panels


def render_sheet(panels):
    width,height=320,345
    columns=3
    sheet=np.full(((len(panels)+columns-1)//columns*height,columns*width,3),23,np.uint8)
    for i,(label,patch) in enumerate(panels):
        y,x=(i//columns)*height,(i%columns)*width
        h, w = patch.shape[:2]
        scale = width / max(h, w)
        resized_w, resized_h = max(1, round(w*scale)), max(1, round(h*scale))
        left, top = x+(width-resized_w)//2, y+25+(width-resized_h)//2
        sheet[top:top+resized_h,left:left+resized_w] = cv2.resize(
            patch, (resized_w,resized_h), interpolation=cv2.INTER_NEAREST)
        cv2.putText(sheet,label,(x+8,y+17),cv2.FONT_HERSHEY_SIMPLEX,.47,(230,230,230),1,cv2.LINE_AA)
    return cv2.imencode(".png",sheet)[1].tobytes()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset",type=Path)
    parser.add_argument("analysis",type=Path)
    parser.add_argument("--workers",type=int,default=6)
    args=parser.parse_args()
    tasks=[(path,args.analysis) for path in sorted(args.dataset.glob("drill-run-*")) if path.is_dir()]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for run in pool.map(snapshot,tasks):
            print(run,flush=True)


if __name__ == "__main__":
    main()
