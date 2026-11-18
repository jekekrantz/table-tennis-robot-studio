#!/usr/bin/env python3
"""Local smooth-bright | falling-gradient | smooth-dark boundary response."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import argparse
import json
import shutil

import cv2
import numpy as np
from table_surface_model import color_scores, learned_color_scores


def region_kernels(bright_width, gradient_width, dark_width, length, angle):
    """Three rectangles sharing a boundary direction, centered on the middle band.

    At angle zero the regions run left to right. Positive angles rotate that
    direction clockwise in image coordinates. Widths are across the boundary;
    length is along it. All response maps are anchored at the middle band.
    """
    radius = int(np.ceil(np.hypot(max(bright_width, dark_width) + gradient_width / 2,
                                 length / 2))) + 1
    y, x = np.mgrid[-radius:radius + 1, -radius:radius + 1]
    theta = np.deg2rad(angle)
    across = x * np.cos(theta) + y * np.sin(theta)
    along = -x * np.sin(theta) + y * np.cos(theta)
    # Shift even-width middle bands half a pixel so they have exactly N samples
    # at angle zero, with no overlap between neighboring regions.
    across = across + (0.5 if gradient_width % 2 == 0 else 0)
    along = along + (0.5 if length % 2 == 0 else 0)
    half = gradient_width / 2
    ranges = [(-half - bright_width, -half), (-half, half), (half, half + dark_width)]
    kernels = []
    for lo, hi in ranges:
        mask = ((across >= lo) & (across < hi) &
                (along >= -length / 2) & (along < length / 2)).astype(np.float32)
        if mask.sum() == 0:
            raise ValueError('Region has no sampled pixels; increase widths or length')
        kernels.append(mask / mask.sum())
    return kernels, radius


def responses(gray, bright_width, gradient_width, dark_width, length, angle, smooth_scale,
              bgr=None, dark_hue_min=70, dark_hue_max=280,
              dark_min_saturation=0.15, dark_max_value=0.60,
              dark_hue_softness=20, dark_saturation_softness=0.06,
              dark_value_softness=0.12, surface_model=None):
    src = gray.astype(np.float32) / 255.0
    # Sobel / 8 expresses gradient approximately in normalized intensity/pixel.
    gx = cv2.Sobel(src, cv2.CV_32F, 1, 0, ksize=3, scale=1 / 8)
    gy = cv2.Sobel(src, cv2.CV_32F, 0, 1, ksize=3, scale=1 / 8)
    gradient = cv2.magnitude(gx, gy)
    theta = np.deg2rad(angle)
    # Positive only for intensity falling along the bright-to-dark normal.
    # Average the signed derivative before clipping so opposite transitions
    # within the middle band cancel instead of both contributing evidence.
    falling_gradient = -(gx * np.cos(theta) + gy * np.sin(theta))
    kernels, radius = region_kernels(bright_width, gradient_width, dark_width, length, angle)
    def average(data, kernel):
        return cv2.filter2D(data, -1, kernel, borderType=cv2.BORDER_REFLECT101)
    bright, middle, dark = kernels
    bright_intensity = np.clip(average(src, bright), 0, 1)
    dark_intensity = np.clip(average(src, dark), 0, 1)
    bright_smoothness = np.exp(-np.maximum(average(gradient, bright), 0) / smooth_scale)
    bright_intensity = bright_intensity ** 2
    dark_smoothness = np.exp(-np.maximum(average(gradient, dark), 0) / smooth_scale)
    if bgr is None:
        bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    color_score = (learned_color_scores(bgr, surface_model)['color_affinity']
                   if surface_model is not None else color_scores(
        bgr, hue_min=dark_hue_min, hue_max=dark_hue_max,
        hue_softness=dark_hue_softness, min_saturation=dark_min_saturation,
        saturation_softness=dark_saturation_softness, max_value=dark_max_value,
        value_softness=dark_value_softness)['color_affinity'])
    color_support = np.clip(average(color_score, dark), 0, 1)
    maps = {
        'bright_intensity': bright_intensity,
        'bright_low_gradient': bright_smoothness,
        'bright_region_response': bright_intensity * bright_smoothness,
        'gradient_region_response': np.maximum(average(falling_gradient, middle), 0),
        'dark_low_intensity': 1 - dark_intensity,
        'dark_low_gradient': dark_smoothness,
        'dark_color_support': color_support,
        'dark_region_response': (1 - dark_intensity) * dark_smoothness * color_support,
    }
    # All three supports share the same anchor and orientation. Multiplication
    # requires the entire ordered pattern, rather than accepting any one part.
    maps['boundary_response'] = (maps['bright_region_response'] *
                                 maps['gradient_region_response'] *
                                 maps['dark_region_response'])
    valid = np.zeros(gray.shape, np.float32)
    # Include the Sobel stencil: no reflected source pixels in valid responses.
    border = radius + 1
    valid[border:-border, border:-border] = 1
    for data in maps.values():
        data *= valid
    maps['valid'] = valid
    return maps


def process(job):
    path, output, options = job
    cv2.setNumThreads(1)
    image = cv2.imread(str(path))
    if image is None:
        raise ValueError(f'Cannot read {path}')
    output.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, output / path.name)
    cap = options['max_width']
    if cap and image.shape[1] > cap:
        image = cv2.resize(image, (cap, max(1, round(image.shape[0] * cap / image.shape[1]))),
                           interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    response_options = {k: v for k, v in options.items()
                        if k not in ('max_width', 'display_gain', 'surface_model')}
    model = (json.loads(Path(options['surface_model']).read_text())
             if options.get('surface_model') else None)
    maps = responses(gray, bgr=image, surface_model=model, **response_options)
    def write(name, data):
        if not cv2.imwrite(str(output / name), data):
            raise OSError(f'Cannot write {output / name}')
    write('grayscale.png', gray)
    previews = {}
    for name, data in maps.items():
        # Fixed scales across the whole dataset. Middle gradient is boosted for
        # visibility; the NPZ always stores its original intensity/pixel units.
        gain = (options['display_gain'] if name == 'boundary_response'
                else 4 if name == 'gradient_region_response' else 1)
        previews[name] = np.uint8(np.clip(data * gain * 255, 0, 255))
        write(f'{name}.png', previews[name])
    np.savez_compressed(output / 'responses.npz', **maps)
    panels = []
    for name in ('bright_region_response', 'gradient_region_response', 'dark_region_response'):
        panel = cv2.cvtColor(previews[name], cv2.COLOR_GRAY2BGR)
        cv2.putText(panel, name, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
        panels.append(panel)
    write('comparison.jpg', np.vstack((np.hstack((image, panels[0])),
                                       np.hstack((panels[1], panels[2])))))
    # All three responses also appear in one strip for direct comparison.
    write('region_responses.jpg', np.hstack(panels))
    boundary = cv2.cvtColor(previews['boundary_response'], cv2.COLOR_GRAY2BGR)
    cv2.putText(boundary, 'combined boundary response', (10, 25),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    write('boundary_comparison.jpg', np.hstack((image, boundary)))
    # Two rows: source / combined / bright, then grayscale / gradient / dark.
    viewer = np.vstack((np.hstack((image, boundary, panels[0])),
                        np.hstack((cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), panels[1], panels[2]))))
    write('all_responses.jpg', viewer)
    (output / 'parameters.json').write_text(json.dumps({**options, 'source_image': str(path)}, indent=2) + '\n')
    return str(path), str(output / 'all_responses.jpg')


def show_result(preview):
    """Display completed work on the main process; wait for navigation input."""
    image = cv2.imread(preview)
    if image is None:
        raise OSError(f'Cannot read preview {preview}')
    title = 'Boundary responses: any key = next, Q/Esc = stop viewing'
    cv2.namedWindow(title, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(title, 1200, 850)
    cv2.imshow(title, image)
    while True:
        key = cv2.waitKey(50)
        if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
            return False
        if key >= 0:
            return (key & 0xff) not in (27, ord('q'), ord('Q'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--bright-width', type=int, default=5)
    parser.add_argument('--gradient-width', type=int, default=3)
    parser.add_argument('--dark-width', type=int, default=9)
    parser.add_argument('--length', type=int, default=15, help='Region length along the boundary')
    parser.add_argument('--angle', type=float, default=0, help='Bright-to-dark direction clockwise from right, degrees')
    parser.add_argument('--smooth-scale', type=float, default=0.05,
                        help='Mean gradient at which smoothness falls to exp(-1)')
    parser.add_argument('--dark-hue-min', type=float, default=70, help='Minimum accepted hue in degrees (default: 70)')
    parser.add_argument('--dark-hue-max', type=float, default=280, help='Maximum accepted hue in degrees (default: 280)')
    parser.add_argument('--dark-min-saturation', type=float, default=0.15,
                        help='Saturation score midpoint, 0..1 (default: 0.15)')
    parser.add_argument('--dark-max-value', type=float, default=0.60,
                        help='Darkness score midpoint in HSV value, 0..1 (default: 0.60)')
    parser.add_argument('--dark-hue-softness', type=float, default=20,
                        help='Hue transition softness in degrees (default: 20)')
    parser.add_argument('--dark-saturation-softness', type=float, default=0.06,
                        help='Saturation transition softness (default: 0.06)')
    parser.add_argument('--dark-value-softness', type=float, default=0.12,
                        help='Darkness transition softness (default: 0.12)')
    parser.add_argument('--workers', type=int, default=28)
    parser.add_argument('--surface-model', type=str,
                        help='Use a fitted Lab GMM JSON for dark-side color affinity, replacing the HSV color options')
    parser.add_argument('--display-gain', type=float, default=32,
                        help='Combined-response preview brightness multiplier (default: 32; raw scores unchanged)')
    parser.add_argument('-v', '--view', action='store_true',
                        help='Show each completed result immediately; any key advances, Q/Esc stops viewing')
    parser.add_argument('--max-width', type=int, default=1024, help='Processing width cap; 0 keeps original size')
    args = parser.parse_args()
    if min(args.bright_width, args.gradient_width, args.dark_width, args.length, args.workers) < 1:
        parser.error('Widths, length and workers must be positive')
    if not np.isfinite(args.smooth_scale) or args.smooth_scale <= 0 or not np.isfinite(args.angle) or args.max_width < 0:
        parser.error('Invalid smooth-scale, angle or max-width')
    if not np.isfinite(args.display_gain) or args.display_gain <= 0:
        parser.error('--display-gain must be positive and finite')
    if not (0 <= args.dark_hue_min <= args.dark_hue_max <= 360 and
            0 <= args.dark_min_saturation <= 1 and 0 <= args.dark_max_value <= 1):
        parser.error('Hue bounds must be ordered within 0..360; saturation/value must be within 0..1')
    if any(not np.isfinite(v) or v <= 0 for v in
           (args.dark_hue_softness, args.dark_saturation_softness, args.dark_value_softness)):
        parser.error('Color softness values must be positive and finite')
    source, output = args.input.resolve(), args.output.resolve()
    root = source if source.is_dir() else source.parent
    files = sorted(p for p in (source.rglob('*') if source.is_dir() else [source])
                   if p.is_file() and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.tif', '.tiff'}
                   and output not in p.parents)
    if not files:
        parser.error('No input images found')
    options = {k: getattr(args, k) for k in ('bright_width', 'gradient_width', 'dark_width',
                                            'length', 'angle', 'smooth_scale', 'max_width', 'display_gain',
                                            'dark_hue_min', 'dark_hue_max', 'dark_min_saturation', 'dark_max_value',
                                            'dark_hue_softness', 'dark_saturation_softness', 'dark_value_softness',
                                            'surface_model')}
    jobs = [(p, output / p.relative_to(root).parent / p.name, options) for p in files]
    viewing = args.view
    from boundary_response_viewer import RegionResponseViewer
    viewer = RegionResponseViewer(args.display_gain)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(process, job) for job in jobs]
        try:
            for future in as_completed(futures):
                path, preview = future.result()
                print(f'Processed {path}', flush=True)
                if viewing:
                    viewing = viewer.show(Path(preview).parent)
                    if not viewing:
                        cv2.destroyAllWindows()
        finally:
            if args.view:
                try:
                    cv2.destroyAllWindows()
                except cv2.error:
                    pass


if __name__ == '__main__':
    main()
