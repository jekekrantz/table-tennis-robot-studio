#!/usr/bin/env python3
"""Make grayscale and bright-line response images with OpenCV.

The filter bank uses elongated center-positive / flank-negative kernels at
several orientations and scales. It favors narrow, bright table markings while
removing slowly varying illumination. It is an inspection aid, not a detector
that knows which response pixels belong to the table's inside lines.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import sys

import cv2
import numpy as np


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}


def matched_line_kernel(length: int, width: int, angle_degrees: float) -> np.ndarray:
    """Build a zero-mean kernel positive along a bright line, negative nearby."""
    length = max(9, int(length) | 1)
    width = max(1, int(width) | 1)
    half = length // 2
    radius = max(3, width * 3)
    size = int(np.ceil(np.hypot(half, radius))) * 2 + 1
    kernel = np.zeros((size, size), dtype=np.float32)
    center = size // 2
    cv2.line(kernel, (center - half, center), (center + half, center), 1.0, width)
    # Subtract a surrounding rectangular band to reject broad bright regions.
    cv2.rectangle(kernel, (center - half, center - radius),
                  (center + half, center + radius), -1.0 / (2 * radius + 1), -1)
    cv2.line(kernel, (center - half, center), (center + half, center), 1.0, width)
    matrix = cv2.getRotationMatrix2D((center, center), angle_degrees, 1.0)
    rotated = cv2.warpAffine(kernel, matrix, (size, size), flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT)
    # Keep a stable response scale when filter lengths and widths vary.
    positive = rotated > 0
    negative = rotated < 0
    if np.any(positive):
        rotated[positive] /= max(float(rotated[positive].sum()), 1e-6)
    if np.any(negative):
        rotated[negative] *= float(rotated[positive].sum()) / max(abs(float(rotated[negative].sum())), 1e-6)
    return rotated


def line_response(gray: np.ndarray) -> np.ndarray:
    """Return high responses for wide bright lines with strong intensity contrast."""
    source = cv2.GaussianBlur(gray, (3, 3), 0.8).astype(np.float32) / 255.0
    responses = []
    # Include wide stripe kernels; width weighting makes a similarly contrasted
    # wider line produce a higher score than a one-pixel ridge.
    for length, width in ((15, 1), (25, 1), (39, 3), (39, 5), (51, 9), (65, 15)):
        for angle in (0, 30, 60, 90, 120, 150):
            kernel = matched_line_kernel(length, width, angle)
            gray_match = cv2.filter2D(source, cv2.CV_32F, kernel,
                                      borderType=cv2.BORDER_REFLECT101)
            # The normalized center/flank kernel makes the response proportional
            # to the grayscale intensity difference across the line. Favor wide
            # stripes with an additional scale-dependent gain.
            width_gain = 1.0 + 0.2 * np.sqrt(width - 1)
            responses.append(width_gain * np.maximum(gray_match, 0.0))
    return np.maximum.reduce(responses)


def normalize_response(response: np.ndarray) -> np.ndarray:
    # Use a fixed scale so the displayed response preserves intensity contrast
    # between images instead of stretching every image to its own maximum.
    return np.uint8(np.clip(response * 510.0, 0, 255))


def low_color_variance_response(bgr: np.ndarray, window_size: int) -> np.ndarray:
    """Score N-by-N neighborhoods highly when their Lab colors are consistent."""
    if window_size < 1:
        raise ValueError("variance window size must be at least 1")
    # Odd windows keep each output pixel centered on its neighborhood.
    window_size = window_size if window_size % 2 else window_size + 1
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    kernel = (window_size, window_size)
    channel_variances = []
    for channel in cv2.split(lab):
        mean = cv2.boxFilter(channel, cv2.CV_32F, kernel, normalize=True,
                             borderType=cv2.BORDER_REFLECT101)
        mean_square = cv2.boxFilter(channel * channel, cv2.CV_32F, kernel,
                                    normalize=True, borderType=cv2.BORDER_REFLECT101)
        channel_variances.append(np.maximum(mean_square - mean * mean, 0.0))
    variance = np.mean(channel_variances, axis=0)
    # A smooth inverse-variance mapping: perfectly uniform areas approach 255;
    # increasingly varied neighborhoods decay toward zero.
    return np.uint8(np.clip(255.0 * np.exp(-variance / 64.0), 0, 255))


def process_image(source: Path, destination: Path, variance_window: int) -> None:
    image = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"OpenCV could not read image: {source}")
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    response = normalize_response(line_response(gray))
    uniform_response = low_color_variance_response(image, variance_window)
    destination.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(destination / "grayscale.png"), gray):
        raise OSError(f"Could not write grayscale image in {destination}")
    if not cv2.imwrite(str(destination / "line_response.png"), response):
        raise OSError(f"Could not write line response in {destination}")
    if not cv2.imwrite(str(destination / f"low_color_variance_n{variance_window}.png"), uniform_response):
        raise OSError(f"Could not write low-color-variance response in {destination}")


def process_job(job: tuple[str, str, int]) -> tuple[str, str | None]:
    """Picklable worker entry point for process-pool execution."""
    source_text, destination_text, variance_window = job
    try:
        # Let the process pool provide parallelism without each worker spawning
        # its own OpenCV thread team.
        cv2.setNumThreads(1)
        process_image(Path(source_text), Path(destination_text), variance_window)
        return source_text, None
    except (OSError, ValueError, cv2.error) as exc:
        return source_text, str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="An image or a folder of images")
    parser.add_argument("--output", type=Path,
                        help="Output folder (default: <input-name>-line-responses beside input)")
    parser.add_argument("--workers", type=int, default=28,
                        help="Number of worker processes (default: 28)")
    parser.add_argument("--variance-window", type=int, default=15,
                        help="N for the N-by-N low-color-variance filter (default: 15; even values round up)")
    args = parser.parse_args()

    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.variance_window < 1:
        parser.error("--variance-window must be at least 1")

    source = args.input.expanduser()
    if not source.exists():
        parser.error(f"input does not exist: {source}")
    output = args.output.expanduser() if args.output else source.parent / f"{source.name}-line-responses"
    if source.is_file():
        if source.suffix.lower() not in IMAGE_SUFFIXES:
            parser.error(f"unsupported image type: {source.suffix}")
        files = [source]
        root = source.parent
    elif source.is_dir():
        files = sorted(path for path in source.rglob("*")
                       if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
                       and output not in path.parents)
        root = source
    else:
        parser.error(f"input is not a regular file or directory: {source}")
    if not files:
        parser.error(f"no supported images found under {source}")

    jobs = [(str(path), str(output / path.relative_to(root).parent / path.stem), args.variance_window)
            for path in files]
    failed = 0
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(process_job, job) for job in jobs]
        for future in as_completed(futures):
            source_text, error = future.result()
            if error:
                print(f"ERROR {source_text}: {error}", file=sys.stderr)
                failed += 1
            else:
                source = Path(source_text)
                print(f"Wrote {output / source.relative_to(root).parent / source.stem}")
    print(f"Processed {len(files) - failed}/{len(files)} images; output: {output}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
