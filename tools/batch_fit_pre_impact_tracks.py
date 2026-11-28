"""Fit only incoming detections across a recorded shot set."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inspector',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('camera',type=Path)
    parser.add_argument('shot_plan',type=Path)
    args=parser.parse_args()
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    trajectories=args.inspector/'trajectory-results.json'
    shots=json.loads(trajectories.read_text())
    command=[sys.executable,'-m','tools.fit_even_weight_ball_track',
             str(trajectories),str(args.camera),str(args.shot_plan)]

    def run(shot):
        name=shot['shot']
        visual_time=shot['trajectories'][0]['bounceSeconds']
        audio_path=args.tracking/name/'physics-fit-audio/physics-fit.json'
        audio=json.loads(audio_path.read_text())['audioBounceConstraint']
        audio_time=audio['estimatedImpactVideoTimeSeconds']
        cutoff=min(visual_time,audio_time)
        output=args.inspector/name/'pre-impact-batch-trajectory.json'
        subprocess.run([*command,name,str(output),'--before-impact',str(cutoff),
                        '--audio-fit',str(audio_path)],capture_output=True,text=True,check=True)
        result=json.loads(output.read_text())
        result.update(kind='Incoming-only batch fit',cutoffSource='earlier of ranked visual impact and corrected audio',
                      visualImpactSeconds=visual_time,audioImpactSeconds=audio_time)
        result['retainedAfterCutoff']=sum('alternativeTo' not in b
            for f in shot['frames'] if f['seconds']>=cutoff for b in f['candidates'])
        output.write_text(json.dumps(result,indent=2)+'\n')
        return dict(shot=name,**{k:v for k,v in result.items() if k not in ('path','matches')})

    rows=[]
    failures=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        jobs={pool.submit(run,s):s['shot'] for s in shots}
        for job in concurrent.futures.as_completed(jobs):
            try:
                rows.append(job.result())
            except subprocess.CalledProcessError as error:
                failures.append(dict(shot=jobs[job],error=error.stderr.strip()))
    rows.sort(key=lambda row:row['shot'])
    (args.inspector/'pre-impact-batch-summary.json').write_text(json.dumps(dict(shots=rows,failures=failures),indent=2)+'\n')
    print('fits',len(rows),'excluded',sum(r['retainedAfterCutoff'] for r in rows))
    if rows:
        print('median RMS',np.median([r['rmsPx'] for r in rows]),'ranked RMS on same frames',
              np.median([r['robustAllDetectionRmsPx'] for r in rows]))
    if failures:
        print(failures)


if __name__=='__main__':
    main()
