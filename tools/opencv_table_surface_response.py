#!/usr/bin/env python3
"""Inspect a soft green/blue, moderately dark, smooth tabletop appearance model."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
import shutil
import cv2
import numpy as np
from table_surface_model import surface_scores
from opencv_boundary_region_responses import show_result

DEFAULT_MODEL = Path(__file__).resolve().parents[1] / 'models/table_surface_gmm.json'


def process(job):
    source, output, model, window, width = job
    cv2.setNumThreads(1)
    image = cv2.imread(str(source))
    if image is None:
        raise ValueError(f'Cannot read {source}')
    output.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, output / source.name)
    if width and image.shape[1] > width:
        image = cv2.resize(image, (width, max(1, round(image.shape[0]*width/image.shape[1]))), interpolation=cv2.INTER_AREA)
    maps = surface_scores(image, model, window)
    np.savez_compressed(output / 'responses.npz', **maps)
    panels = [image]
    for key, data in maps.items():
        view = np.uint8(np.clip(data * 255, 0, 255))
        if not cv2.imwrite(str(output / (key + '.png')), view):
            raise OSError('Cannot write response')
        panel = cv2.cvtColor(view, cv2.COLOR_GRAY2BGR)
        cv2.putText(panel, key, (10,25), cv2.FONT_HERSHEY_SIMPLEX, .6, (0,255,255), 1)
        panels.append(panel)
    while len(panels) % 4:
        panels.append(np.zeros_like(image))
    preview = output / 'comparison.jpg'
    cv2.imwrite(str(preview), np.vstack([np.hstack(panels[i:i+4]) for i in range(0,len(panels),4)]))
    (output / 'model.json').write_text(json.dumps({'model': model, 'window':window,'max_width':width},indent=2))
    return preview


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--model',type=Path,default=DEFAULT_MODEL)
    parser.add_argument('--window',type=int,default=7)
    parser.add_argument('--max-width',type=int,default=1024)
    parser.add_argument('--workers',type=int,default=28)
    parser.add_argument('-v','--view',action='store_true')
    args=parser.parse_args()
    model=json.loads(args.model.read_text())
    if args.window < 1 or args.workers < 1 or args.max_width < 0:
        parser.error('Invalid window, workers or max-width')
    check_keys = ('smooth_scale',) if model.get('type') == 'lab_gmm_likelihood_ratio' else ('hue_softness','saturation_softness','value_softness','smooth_scale')
    for k in check_keys:
        if not np.isfinite(model[k]) or model[k]<=0:
            parser.error(f'Model {k} must be positive and finite')
    source,output=args.input.resolve(),args.output.resolve()
    root=source if source.is_dir() else source.parent
    files=sorted(p for p in (source.rglob('*') if source.is_dir() else [source])
                 if p.is_file() and p.suffix.lower() in {'.jpg','.jpeg','.png','.tif','.tiff'} and output not in p.parents)
    if not files:
        parser.error('No images found')
    viewing=args.view
    try:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures=[pool.submit(process,(p,output/p.relative_to(root).parent/p.name,model,args.window,args.max_width)) for p in files]
            for future in as_completed(futures):
                preview=future.result()
                print(preview,flush=True)
                if viewing:
                    viewing=show_result(str(preview))
    finally:
        if args.view:
            try: cv2.destroyAllWindows()
            except cv2.error: pass


if __name__=='__main__':
    main()
