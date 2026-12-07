"""Shared, smooth backward optical flow for monitor-alignment diagnostics."""
from __future__ import annotations

import cv2
import numpy as np


def _uint8(image):
    return np.clip(np.rint(np.asarray(image, dtype=np.float32)), 0, 255).astype(np.uint8)


def estimate_shared_backward_flow(measured_images, predicted_images, mask, *,
                                  smooth_sigma=6.0, winsize=25, levels=4, iterations=4,
                                  poly_n=7, poly_sigma=1.5):
    """Estimate measured-to-predicted flows and robustly share them across patterns.

    The resulting field is a backward sampling flow: output pixel ``q`` samples
    the predicted image at ``q + flow[q]``. Per-pattern fields are combined by
    their component-wise median, then normalized Gaussian smoothing enforces a
    common low-frequency warp without bleeding background vectors into the ROI.
    """
    if len(measured_images) != len(predicted_images) or not measured_images:
        raise ValueError("Measured and predicted image lists must be nonempty and paired.")
    support = np.asarray(mask, dtype=bool)
    if not np.any(support):
        raise ValueError("The flow mask must contain supported pixels.")
    shape = support.shape
    fields = []
    for measured, predicted in zip(measured_images, predicted_images):
        first, second = _uint8(measured), _uint8(predicted)
        if first.shape != shape or second.shape != shape:
            raise ValueError("Flow images and mask must have the same dimensions.")
        fields.append(cv2.calcOpticalFlowFarneback(
            first, second, None, pyr_scale=0.5, levels=int(levels),
            winsize=int(winsize), iterations=int(iterations), poly_n=int(poly_n),
            poly_sigma=float(poly_sigma), flags=0))
    stack = np.stack(fields, axis=0).astype(np.float32)
    robust_center = np.median(stack, axis=0).astype(np.float32)
    spread = np.median(np.linalg.norm(stack - robust_center[None, ...], axis=3), axis=0)
    if smooth_sigma > 0:
        weights = support.astype(np.float32)
        denominator = cv2.GaussianBlur(weights, (0, 0), sigmaX=float(smooth_sigma))
        smoothed = np.empty_like(robust_center)
        for axis in range(2):
            numerator = cv2.GaussianBlur(robust_center[..., axis] * weights,
                                         (0, 0), sigmaX=float(smooth_sigma))
            smoothed[..., axis] = numerator / np.maximum(denominator, 1e-4)
        robust_center = smoothed
    robust_center[~support] = 0
    magnitude = np.linalg.norm(robust_center, axis=2)
    has_cross_pattern_support = len(fields) >= 2
    stats = {
        "patterns": len(fields),
        "supportedPixels": int(support.sum()),
        "smoothSigmaPx": float(smooth_sigma),
        "medianMagnitudePx": float(np.median(magnitude[support])),
        "p95MagnitudePx": float(np.quantile(magnitude[support], 0.95)),
        "medianPatternSpreadPx": (float(np.median(spread[support]))
                                   if has_cross_pattern_support else None),
        "p95PatternSpreadPx": (float(np.quantile(spread[support], 0.95))
                               if has_cross_pattern_support else None),
    }
    return robust_center, spread.astype(np.float32), stats


def warp_with_backward_flow(image, flow):
    source = np.asarray(image)
    height, width = source.shape[:2]
    grid_y, grid_x = np.mgrid[:height, :width].astype(np.float32)
    return cv2.remap(source, grid_x + flow[..., 0], grid_y + flow[..., 1],
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def flow_visualization(flow, mask, *, magnitude_scale_px=0.75):
    vector = np.asarray(flow, dtype=np.float32)
    support = np.asarray(mask, dtype=bool)
    magnitude, angle = cv2.cartToPolar(vector[..., 0], vector[..., 1], angleInDegrees=True)
    hsv = np.zeros((*support.shape, 3), dtype=np.uint8)
    hsv[..., 0] = np.mod(angle * 0.5, 180).astype(np.uint8)
    hsv[..., 1] = np.where(support, 255, 0).astype(np.uint8)
    hsv[..., 2] = np.where(support,
                           np.clip(magnitude / max(float(magnitude_scale_px), 1e-3) * 255,
                                    24, 255), 20).astype(np.uint8)
    image = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    height, width = support.shape
    for y in range(12, height, 24):
        for x in range(12, width, 24):
            if not support[y, x] or magnitude[y, x] < 0.06:
                continue
            end = (int(round(x + vector[y, x, 0] * 12)),
                   int(round(y + vector[y, x, 1] * 12)))
            cv2.arrowedLine(image, (x, y), end, (245, 245, 245), 1,
                            cv2.LINE_AA, tipLength=0.28)
    return image
