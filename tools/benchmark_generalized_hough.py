#!/usr/bin/env python3
"""Evaluate experimental perimeter/interior GHT on frozen annotated images."""
import argparse
import hashlib
import json
import time
from pathlib import Path

import cv2
import numpy as np
from generalized_hough_table import initialize, model_edges
from nearest_stripe_initialization import project
from table_calibration_annotation_server import AnnotationStore


def boundary_residuals(candidate, reference, k, shape):
    """Visible inner perimeter point-to-segment error; minimize 180deg symmetry."""
    r = np.array(reference['table_to_camera_rotation'])
    t = np.array(reference['table_to_camera_translation_metres'])
    rr, tt = np.array(candidate['rotation']), np.array(candidate['translation'])
    observed, expected = [], []
    for points, _ in model_edges(96):
        uv, good = project(points, r, t, k)
        good &= (uv[:, 0] >= 0) & (uv[:, 0] < shape[1]) & (uv[:, 1] >= 0) & (uv[:, 1] < shape[0])
        observed.extend(uv[good])
        ends, front = project(points[[0, -1]], rr, tt, k)
        if front.all():
            expected.append(ends)
    if not observed or not expected:
        return np.array([])
    p = np.array(observed)
    distances = []
    for a, b in expected:
        d = b-a
        u = np.clip(((p-a) @ d)/(d @ d), 0, 1)
        distances.append(np.linalg.norm(p-a-u[:, None]*d, axis=1))
    return np.min(distances, axis=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--names', nargs='*')
    parser.add_argument('--metric-lines', action='store_true', help='evaluate metric line-triplet solver')
    parser.add_argument('--ransac-lines',action='store_true',help='line-triplet RANSAC with metric assignments')
    parser.add_argument('--trials',type=int,default=500)
    parser.add_argument('--rng-seed',type=int,default=42)
    parser.add_argument('--direct-refine',action='store_true')
    args = parser.parse_args()
    cv2.setNumThreads(1)
    root = Path('artifacts/table-camera-calibration-prototype/robust-autocalibration-20261114')
    images = Path('/tmp/table-calibration-images')
    store = AnnotationStore(images, root/'inputs')
    refs_path = root/'joint-ground-truth/selected_ground_truth_poses.json'
    references = json.loads(refs_path.read_text())
    names = sorted(set(references) & set(store.annotations['frames']) & set(store.image_names))
    if args.names:
        names = [n for n in names if n in args.names]
    args.output.mkdir(parents=True, exist_ok=False)
    camera = store.camera
    w = 1280
    scale = w/camera.width
    h = round(camera.height*scale)
    fx, fy, cx, cy = np.array(camera.params)[:4]*scale
    k = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1.]])
    yy, xx = np.mgrid[:h, :w]
    rays = np.column_stack(((xx.ravel()-cx)/fx, (yy.ravel()-cy)/fy, np.ones(xx.size)))
    uv = np.asarray(camera.img_from_cam(rays, check_cheirality=False))
    mapx = uv[:, 0].reshape(h, w).astype(np.float32)
    mapy = uv[:, 1].reshape(h, w).astype(np.float32)
    rows = []
    for name in names:
        started = time.monotonic()
        ref = references[name]
        image = cv2.remap(cv2.imread(str(images/name), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION), mapx, mapy, cv2.INTER_LINEAR)
        if args.ransac_lines:
            from ransac_table_calibration import initialize as ransac_initialize
            result=ransac_initialize(image,k,np.array(ref['table_up_in_camera']),trials=args.trials,seed=args.rng_seed)
            if args.direct_refine:
                from ransac_table_calibration import direct_refine
                result=direct_refine(image,k,np.array(ref['table_up_in_camera']),result)
        elif args.metric_lines:
            from metric_table_calibration import initialize as metric_initialize
            result = metric_initialize(image, k, np.array(ref['table_up_in_camera']))
        else:
            result = initialize(image, k, np.array(ref['table_up_in_camera']))
        for candidate in result['candidates']:
            residuals = boundary_residuals(candidate, ref, k, image.shape)
            candidate['referenceBoundaryMedianErrorPx'] = float(np.median(residuals)) if len(residuals) else None
            candidate['referenceBoundaryP95ErrorPx'] = float(np.percentile(residuals, 95)) if len(residuals) else None
        errors = [c['referenceBoundaryMedianErrorPx'] for c in result['candidates'] if c['referenceBoundaryMedianErrorPx'] is not None]
        row = {'image': name, 'seconds': time.monotonic()-started,
               'topErrorPx': errors[0] if errors else None, 'bestRetainedErrorPx': min(errors) if errors else None, **result}
        rows.append(row)
        overlay = image.copy()
        for r, t, color in [(np.array(ref['table_to_camera_rotation']), np.array(ref['table_to_camera_translation_metres']), (0, 220, 0))] + ([(np.array(result['candidates'][0]['rotation']), np.array(result['candidates'][0]['translation']), (0, 0, 255))] if errors else []):
            for points, _ in model_edges():
                p, front = project(points, r, t, k)
                if front.all() and np.isfinite(p).all():
                    cv2.polylines(overlay, [np.int32(np.clip(p, -20000, 20000))], False, color, 2)
        cv2.putText(overlay, name+' green: reference; red: top '+('RANSAC' if args.ransac_lines else 'metric' if args.metric_lines else 'Hough')+' candidate', (12, 24), 0, .55, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.imwrite(str(args.output/(Path(name).stem+'-overlay.jpg')), overlay)
        if args.ransac_lines and result['candidates']:
            from generalized_hough_table import plane_basis,pose
            basis=plane_basis(np.array(ref['table_up_in_camera']))
            chosen=result['candidates'][0]
            def render_parameters(parameters,path):
                rr,tt=pose(parameters,basis);pic=image.copy()
                for points,_ in model_edges():
                    uv,good=project(points,rr,tt,k)
                    if good.all():cv2.polylines(pic,[np.int32(np.clip(uv,-20000,20000))],False,(0,0,255),1,cv2.LINE_AA)
                cv2.imwrite(str(path),pic)
            render_parameters(chosen['initialParameters'],args.output/(Path(name).stem+'-sampled.jpg'))
            for level,stage in enumerate(chosen.get('directStages',[])):
                directory=args.output/Path(name).stem/f'level-{level}';directory.mkdir(parents=True)
                render_parameters(stage['initialParameters'],directory/'before.jpg');render_parameters(stage['parameters'],directory/'after.jpg')
                (directory/'metrics.json').write_text(json.dumps(stage,indent=2))
        (args.output/'rows.partial.json').write_text(json.dumps(rows, indent=2)+'\n')
        print(json.dumps({key: row[key] for key in ('image', 'seconds', 'featureCount', 'topErrorPx', 'bestRetainedErrorPx')}), flush=True)
    algorithm_file=Path(__file__).with_name('ransac_table_calibration.py' if args.ransac_lines else 'metric_table_calibration.py' if args.metric_lines else 'generalized_hough_table.py')
    report = {'schema': 'table-perimeter-generalized-hough-experiment/v1',
              'algorithm':algorithm_file.name,
              'protocol': 'Rectified single exposures, frozen calibrated K and oracle gravity only. No reference pose/annotations supplied to candidate generator. All annotated views included; reference is annotation/SfM-constrained, not surveyed.',
              'model': ('Sample compatible line triplets; enumerate metric perimeter/center/seam/net assignments; finite segment consensus capped per physical marking, robust all-inlier line refinement; fixed K/gravity.' if args.ransac_lines else 'Known metric parallel/perpendicular line assignments plus 20mm stripe proposals; dark inward support, optional soft color, center visibility, secondary raised net verification; fixed gravity.' if args.metric_lines else 'Known rectangular inner paint/surface interface, bright paint on outward side and locally darker inward flank; no paired edges, neutral-white or table-color filter; fixed gravity for initialization.'),
              'metric': 'Median visible reference inner-perimeter point distance to nearest finite candidate edge in rectified 1280px image. Selection is image-only; best retained is oracle diagnostic. A low median alone is not full pose accuracy.',
              'frames': len(rows), 'topWithin5Px': sum(r['topErrorPx'] is not None and r['topErrorPx'] < 5 for r in rows),
              'retainedWithin5Px': sum(r['bestRetainedErrorPx'] is not None and r['bestRetainedErrorPx'] < 5 for r in rows),
              'topP95Within5Px': sum(bool(r['candidates']) and r['candidates'][0]['referenceBoundaryP95ErrorPx'] is not None and r['candidates'][0]['referenceBoundaryP95ErrorPx'] < 5 for r in rows),
              'retainedP95Within5Px': sum(any(c['referenceBoundaryP95ErrorPx'] is not None and c['referenceBoundaryP95ErrorPx'] < 5 for c in r['candidates']) for r in rows),
              'algorithmHash': hashlib.sha256(algorithm_file.read_bytes()).hexdigest(),
              'referencesHash': hashlib.sha256(refs_path.read_bytes()).hexdigest(), 'rows': rows, 'accepted': False}
    (args.output/'report.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, indent=2))


if __name__ == '__main__':
    main()
