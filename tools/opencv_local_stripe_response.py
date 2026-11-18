#!/usr/bin/env python3
"""Local grayscale stripe evidence: bilateral contrast and along-line consistency."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import shutil
import cv2
import numpy as np


def stripe_response(gray):
    """Float response in intensity units; no global table mask or pose needed."""
    src = gray.astype(np.float32) / 255.0
    best = np.zeros_like(src)
    # Widths refer to processing pixels, not original image pixels.
    for width in (1, 2, 3, 5, 8, 12):
        length = max(13, width * 5)
        radius = length // 2
        for angle in range(0, 180, 10):
            theta = np.deg2rad(angle)
            tangent = np.array([np.cos(theta), np.sin(theta)])
            normal = np.array([-tangent[1], tangent[0]])
            kernel = np.zeros((2 * radius + 1, 2 * radius + 1), np.float32)
            a = np.rint(radius - tangent * (radius - 1)).astype(int)
            b = np.rint(radius + tangent * (radius - 1)).astype(int)
            cv2.line(kernel, tuple(a), tuple(b), 1, max(1, width // 2))
            kernel /= kernel.sum()
            center = cv2.filter2D(src, -1, kernel, borderType=cv2.BORDER_REFLECT101)
            second = cv2.filter2D(src * src, -1, kernel, borderType=cv2.BORDER_REFLECT101)
            spread = np.sqrt(np.maximum(second - center * center, 0))
            sides = []
            side_spreads = []
            for sign in (-1, 1):
                offset = normal * (width + 1) * sign
                matrix = np.array([[1, 0, offset[0]], [0, 1, offset[1]]], np.float32)
                sides.append(cv2.warpAffine(center, matrix, (gray.shape[1], gray.shape[0]),
                                            flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT101))
                side_spreads.append(cv2.warpAffine(spread, matrix, (gray.shape[1], gray.shape[0]),
                                                   flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT101))
            left, right = sides
            # Both sides must be darker. A single step edge therefore scores low.
            contrast = np.maximum(np.minimum(center - left, center - right) - 0.015, 0)
            symmetry = np.exp(-np.abs(left - right) / 0.10)
            continuity = np.exp(-spread / 0.12)
            smooth_flanks = np.exp(-(side_spreads[0] + side_spreads[1]) / 0.06)
            score = contrast * symmetry * continuity * smooth_flanks * (1 + 0.15 * np.sqrt(width - 1))
            np.maximum(best, score, out=best)
    # Reflected pixels are unsuitable evidence at the image perimeter.
    best[:32] = 0
    best[-32:] = 0
    best[:, :32] = 0
    best[:, -32:] = 0
    return best


def process(job):
    path, output, max_width = job
    cv2.setNumThreads(1)
    image = cv2.imread(str(path))
    if image is None:
        raise ValueError(f'Cannot read {path}')
    output.mkdir(parents=True, exist_ok=True)
    # Keep an untouched copy of the source alongside the derived outputs.
    shutil.copy2(path, output / path.name)
    if max_width and image.shape[1] > max_width:
        image = cv2.resize(image, (max_width, round(image.shape[0] * max_width / image.shape[1])),
                           interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    response = stripe_response(gray)
    output.mkdir(parents=True, exist_ok=True)
    view = np.uint8(np.clip(response * 1020, 0, 255))
    for name, data in [('color.jpg', image), ('grayscale.png', gray), ('stripe_response.png', view),
                       ('comparison.jpg', np.hstack((gray, view)))]:
        if not cv2.imwrite(str(output / name), data):
            raise OSError(f'Cannot write {output / name}')
    np.save(output / 'stripe_response.npy', response)
    return str(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=28)
    parser.add_argument('--max-width', type=int, default=1024,
                        help='Processing width cap, 0 for original resolution (default: 1024)')
    args = parser.parse_args()
    if args.workers < 1 or args.max_width < 0:
        parser.error('workers must be positive and max-width nonnegative')
    source = args.input.resolve()
    output = args.output.resolve()
    root = source if source.is_dir() else source.parent
    files = sorted(p for p in (source.rglob('*') if source.is_dir() else [source])
                   if p.is_file() and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.tif', '.tiff'}
                   and output not in p.parents)
    if not files:
        parser.error('No input images found')
    jobs = [(p, output / p.relative_to(root).parent / p.name, args.max_width) for p in files]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for path in pool.map(process, jobs):
            print(f'Processed {path}', flush=True)


if __name__ == '__main__':
    main()
