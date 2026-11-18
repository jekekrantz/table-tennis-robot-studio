"""Run independent per-image RANSAC evaluations with bounded host parallelism."""
import argparse,json,subprocess,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
import numpy as np


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',required=True,type=Path);p.add_argument('--workers',type=int,default=4)
    p.add_argument('--trials',type=int,default=100);p.add_argument('--seed',type=int,default=42)
    p.add_argument('--direct-refine',action='store_true')
    p.add_argument('--names',nargs='*');args=p.parse_args()
    inventory=Path('artifacts/camera-pipeline/sol-metric-lines-all-20261116/report.json')
    names=args.names or [r['image'] for r in json.loads(inventory.read_text())['rows']]
    args.output.mkdir(parents=True,exist_ok=False)
    def run(name):
        out=args.output/Path(name).stem
        command=[sys.executable,'tools/benchmark_generalized_hough.py','--ransac-lines','--trials',str(args.trials),
                 '--rng-seed',str(args.seed),'--names',name,'--output',str(out)]
        if args.direct_refine:command.append('--direct-refine')
        result=subprocess.run(command,capture_output=True,text=True)
        (args.output/(Path(name).stem+'.log')).write_text(result.stdout+result.stderr)
        if result.returncode:raise RuntimeError(f'{name}: exit {result.returncode}; see retained log')
        return json.loads((out/'report.json').read_text())['rows'][0]
    rows=[]
    with ThreadPoolExecutor(max_workers=max(1,min(24,args.workers))) as pool:
        jobs=[pool.submit(run,name) for name in names]
        for job in as_completed(jobs):
            row=job.result();rows.append(row)
            print(json.dumps({k:row[k] for k in ('image','topErrorPx','seconds')}),flush=True)
            (args.output/'rows.partial.json').write_text(json.dumps(rows,indent=2))
    rows.sort(key=lambda r:r['image'])
    refs=json.loads(Path('artifacts/table-camera-calibration-prototype/robust-autocalibration-20261114/joint-ground-truth/selected_ground_truth_poses.json').read_text())
    def summary(items):
        return {'frames':len(items),'medianWithin5Px':sum(r['topErrorPx'] is not None and r['topErrorPx']<5 for r in items),
                'p95Within5Px':sum(bool(r['candidates']) and r['candidates'][0]['referenceBoundaryP95ErrorPx']<5 for r in items),
                'medianErrorPx':float(np.median([r['topErrorPx'] for r in items if r['topErrorPx'] is not None])),
                'medianRuntimeSeconds':float(np.median([r['seconds'] for r in items]))}
    side=[r for r in rows if abs(refs[r['image']]['camera_center_in_table_metres'][1])>.7625]
    report={'protocol':'Fresh independent line RANSAC, fixed calibrated K; reference gravity substitutes for missing historical IMU. Reference translation/yaw withheld from algorithm. Subset labels used only for reporting.',
            'trials':args.trials,'seed':args.seed,'directRefinement':args.direct_refine,'all':summary(rows),'side':summary(side),'rows':rows,'accepted':False}
    (args.output/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2))


if __name__=='__main__':main()
