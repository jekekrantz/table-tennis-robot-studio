#!/usr/bin/env python3
"""Compare table-region temporal luma variation in matched manual captures.

This measures an ISP/codec/lighting noise proxy, not isolated sensor noise.
Only the first1.5s is used; single-shot capture pre-roll must be ball-free.
"""
import argparse,json
from pathlib import Path
import cv2
import numpy as np
if __package__:
    from .fit_physics_ball_trajectory import Projector
else:
    from fit_physics_ball_trajectory import Projector


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--videos',type=Path,nargs='+',required=True)
    parser.add_argument('--configuration',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=False)
    camera=json.loads(args.configuration.read_text())['camera'];report={'metric':'table temporal luma variation (ISP/codec/lighting proxy)','cases':[]}
    for path in args.videos:
        side=json.loads(path.with_suffix('.json').read_text());applied=side['recordingState']['appliedSettings']
        cap=cv2.VideoCapture(str(path));cap.set(cv2.CAP_PROP_ORIENTATION_AUTO,0);gray=[];sample=None
        try:
            for i in range(360):
                ok,frame=cap.read()
                if not ok:break
                if i==120:sample=frame.copy()
                if i>=60 and i%8 in (0,1):gray.append(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY))
        finally:cap.release()
        if len(gray)<40 or sample is None:raise ValueError('Insufficient ball-free pre-roll')
        values=np.stack(gray).astype(np.float32);median=np.median(values,axis=0)
        projector=Projector(camera,sample.shape[1]/camera['referenceWidth'])
        length,width=2.74,1.525
        corners=[projector.project({'x':x,'y':y,'z':0}) for x,y in [(.05,-width/2+.05),(length-.05,-width/2+.05),(length-.05,width/2-.05),(.05,width/2-.05)]]
        if not all(corners):raise ValueError('Table polygon crosses camera plane')
        mask=np.zeros(median.shape,np.uint8);cv2.fillPoly(mask,[np.int32([[p[0],p[1]] for p in corners])],1)
        mask=(mask>0)&(median>15)&(median<180)
        delta=values[1::2]-values[::2]
        # Remove global brightness changes; retain local flicker/noise/codec effects.
        delta-=np.median(delta[:,mask],axis=1)[:,None,None]
        stable=np.quantile(abs(delta),.95,axis=0)<20;mask&=stable
        noise=np.sqrt(np.mean(np.clip(delta,-20,20)**2,axis=0)/2)
        case={'video':str(path),'exposureTimeNs':applied['exposureTimeNs'],'iso':applied['iso'],
              'frameDurationNs':applied['frameDurationNs'],'pixels':int(mask.sum()),
              'medianTableLuma':float(np.median(median[mask])),
              'temporalLumaRms':float(np.sqrt(np.mean(noise[mask]**2))),
              'medianPixelTemporalSigma':float(np.median(noise[mask])),
              'focusDistanceDiopters':applied['focusDistanceDiopters']}
        report['cases'].append(case)
        prefix=f"{applied['exposureTimeNs']//1000}us-iso{applied['iso']}"
        cv2.imwrite(str(args.output/(prefix+'-sample.jpg')),sample)
        cv2.imwrite(str(args.output/(prefix+'-median.jpg')),median.astype(np.uint8))
        cv2.imwrite(str(args.output/(prefix+'-noise-map.png')),np.where(mask,np.clip(noise*25.5,0,255),0).astype(np.uint8))
    baseline=min(report['cases'],key=lambda c:c['exposureTimeNs'])
    for case in report['cases']:case['noiseRatioToShortest']=case['temporalLumaRms']/baseline['temporalLumaRms']
    (args.output/'comparison.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
