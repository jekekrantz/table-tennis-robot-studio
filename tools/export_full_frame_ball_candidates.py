"""Run the basic residual detector over complete frames in the commanded flight window."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2

from tools.analyze_tracking_background import candidates
from tools.temporal_background import LinearBackground


def export_shot(shot, output):
    review = shot/'physics-fit-audio/review'
    with (review/'frame-states.jsonl').open() as stream:
        states = [json.loads(line) for line in stream]
    events = json.loads((review/'events.json').read_text())['events']
    fire = next(e['timeSeconds'] for e in events if e['kind']=='robot_fire')
    robot = [s['timeSeconds'] for s in states if s['trajectories']['ROBOT']['supported']]
    if not robot or max(robot)<fire:
        raise ValueError(f'{shot.name}: no commanded tabletop interval after fire')
    exit_time = max(robot)
    selected = [s for s in states if fire<=s['timeSeconds']<=exit_time]
    model = LinearBackground.load(shot/'background-analysis/background.npz')
    video, = shot.glob('*.mp4')
    folder=output/shot.name
    folder.mkdir()
    cap=cv2.VideoCapture(str(video))
    if not cap.isOpened() or not cap.set(cv2.CAP_PROP_POS_FRAMES,selected[0]['frame']):
        cap.release()
        raise RuntimeError(f'{shot.name}: unable to seek to first frame')
    frames=[]
    try:
        for item in selected:
            ok, image=cap.read()
            if not ok:
                raise RuntimeError(f'{shot.name}: could not decode frame {item["frame"]}')
            i,t=item['frame'],item['timeSeconds']
            gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            blobs=candidates(gray,*model.predict(t),i)
            values=[dict(x=b.x,y=b.y,width=b.width,height=b.height,area=b.area,
                         difference=b.difference,brightness=b.brightness) for b in blobs]
            if not cv2.imwrite(str(folder/f'{i}.jpg'),image,[cv2.IMWRITE_JPEG_QUALITY,86]):
                raise OSError(f'{shot.name}: could not write frame {i}')
            frames.append(dict(frame=i,seconds=t,candidates=values))
    finally:
        cap.release()
    result=dict(shot=shot.name,fire=fire,exit=exit_time,frames=frames)
    (folder/'candidates.json').write_text(json.dumps(result))
    print(shot.name,len(frames),sum(len(f['candidates']) for f in frames),flush=True)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    cv2.setNumThreads(1)
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    args.output.mkdir(parents=True,exist_ok=False)
    shots=sorted(p for p in args.tracking.glob('shot-*') if p.is_dir())
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        data=list(pool.map(lambda shot:export_shot(shot,args.output),shots))
    (args.output/'candidates.json').write_text(json.dumps(data))
    template=Path(__file__).with_name('full_frame_ball_candidates.html').read_text()
    (args.output/'index.html').write_text(template.replace('__DATA__',json.dumps(data)))


if __name__=='__main__':
    main()
