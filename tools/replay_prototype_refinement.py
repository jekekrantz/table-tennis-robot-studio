#!/usr/bin/env python3
"""Replay the existing prototype objective/Powell stages on a saved app pose.

No app scorer, annotations, new edge losses or new optimizer are used here.
RANSAC generation is deliberately outside this refinement-parity fixture.
"""
import argparse
import json
import math
from pathlib import Path
import time

import cv2
import numpy as np
import pycolmap
from scipy.optimize import minimize
from table_camera_calibration_prototype import load_feature_map,gravity_basis,score_projected_groups,project_camera_groups
from pyramid_direct_autocalibration_experiment import evaluate,pose_from_image_parameters,SEARCH_DELTAS,PYRAMID_WIDTHS


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image',type=Path)
    parser.add_argument('settings',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--full-resolution',action='store_true',help='Append original-resolution refinement after unchanged prototype levels')
    parser.add_argument('--surface-objective',action='store_true',help='Diagnostic: original surface scorer without the global trajectory/centering priors')
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=False);cv2.setNumThreads(1)
    saved=json.loads(args.settings.read_text());cal=saved['calibration'];p=cal['pose'];intrinsic=cal['cameraIntrinsics']
    camera=pycolmap.Camera(model='OPENCV',width=intrinsic['referenceWidth'],height=intrinsic['referenceHeight'],
        params=[intrinsic['fx'],intrinsic['fy'],intrinsic['cx'],intrinsic['cy'],*intrinsic.get('distortion',[0]*5)[:4]])
    if any(abs(v)>1e-12 for v in intrinsic.get('distortion',[])):raise ValueError('Replay adapter currently requires zero distortion')
    side=1 if saved['cameraSide']=='right' else -1
    heading=-side*math.pi/2+math.radians(p['yawDeg']);down=math.radians(p['downDeg']);roll=math.radians(p['rollDeg'])
    forward=np.array([math.cos(down)*math.cos(heading),math.cos(down)*math.sin(heading),-math.sin(down)])
    right=np.array([math.sin(heading),-math.cos(heading),0]);up=np.array([math.sin(down)*math.cos(heading),math.sin(down)*math.sin(heading),math.cos(down)])
    r=np.array([right*math.cos(roll)+up*math.sin(roll),right*math.sin(roll)-up*math.cos(roll),forward])
    center=np.array([p['alongM'],side*(1.525/2+p['distanceM']),p['heightAboveTableM']]);t=-r@center
    vertical=r[:,2];e1,e2,_=gravity_basis(vertical);yaw=math.atan2(e2@r[:,0],e1@r[:,0])
    uv=np.asarray(camera.img_from_cam(t[None,:]))[0]
    parameters=np.array([uv[0]/camera.width,uv[1]/camera.height,center[2],yaw])
    widths=list(PYRAMID_WIDTHS)
    if args.full_resolution:widths.append(camera.width)
    report={'objective':'pyramid_direct_autocalibration_experiment.evaluate','scorer':'table_camera_calibration_prototype.score_projected_groups',
        'optimizer':'scipy bounded Powell','sampling':'linear through816, bilinear thereafter','initialPose':p,'levels':[],
        'note':'Source objective/stages reused; starting pose is the saved app result. Optional final source-resolution level is explicitly an extension.'}
    if args.surface_objective:report['objective']='original surface score only; global-prior diagnostic ablation'
    def objective_parts(q,fmap):
        if not args.surface_objective:return evaluate(q,vertical,camera,fmap)
        pose=pose_from_image_parameters(q,vertical,camera,fmap)
        score,parts=score_projected_groups(project_camera_groups(pose['rotation'],pose['translation'],camera,fmap,0),fmap)
        return -score,score,parts,pose
    for level,width in enumerate(widths):
        start=time.monotonic();fmap=load_feature_map(args.image,width)
        if width<=816:fmap.sampling_mode='linear'
        delta=SEARCH_DELTAS[min(level,len(SEARCH_DELTAS)-1)];lower=parameters-delta;upper=parameters+delta
        lower[:3]=np.maximum(lower[:3],[.08,.12,.12]);upper[:3]=np.minimum(upper[:3],[.92,.94,2.6])
        before=parameters.copy();before_cost,_,before_parts,_=objective_parts(before,fmap);best=[before_cost,before.copy()];trace=[]
        def objective(q):
            cost,score,parts,_=objective_parts(q,fmap);trace.append({'cost':cost,'score':score,'parameters':q.tolist()})
            if cost<best[0]:best[:]=[cost,q.copy()]
            return cost
        minimize(objective,np.clip(parameters,lower,upper),method='Powell',bounds=list(zip(lower,upper)),options={'maxiter':28,'xtol':2e-4,'ftol':2e-5})
        parameters=best[1];cost,score,parts,pose=objective_parts(parameters,fmap)
        row={'width':fmap.width,'height':fmap.height,'costBefore':before_cost,'costAfter':cost,'partsBefore':before_parts,'partsAfter':parts,
            'parametersBefore':before.tolist(),'parametersAfter':parameters.tolist(),'rotation':pose['rotation'].tolist(),'cameraCenter':pose['center'].tolist(),
            'evaluations':len(trace),'seconds':time.monotonic()-start}
        report['levels'].append(row)
        (args.output/f'level-{level}-trace.json').write_text(json.dumps(trace))
        (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps({k:row[k] for k in ['width','costBefore','costAfter','evaluations','seconds']}),flush=True)


if __name__=='__main__':main()
