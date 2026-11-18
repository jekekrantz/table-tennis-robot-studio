#!/usr/bin/env python3
"""Generate annotation-derived edge region labels and evaluate independent responses.

Labels are weak image-space references: straight annotated spans may contain
occlusion. They are not a dense visibility annotation or surveyed ground truth.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import cv2
import numpy as np

DEFAULT_ANNOTATIONS = Path('artifacts/table-camera-calibration-prototype/ground_truth_annotations.json')


def ranking_metrics(scores, positives):
    """Grouped-threshold precision/recall and average precision (ties handled)."""
    order = np.argsort(-scores, kind='stable')
    scores, positives = scores[order], positives[order]
    ends = np.r_[np.flatnonzero(np.diff(scores)), len(scores) - 1]
    tp = np.cumsum(positives)[ends].astype(float)
    precision = tp / (ends + 1)
    recall = tp / positives.sum()
    ap = np.sum(np.diff(np.r_[0, recall]) * precision)
    f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-12)
    best = int(np.argmax(f1))
    return {'averagePrecision': float(ap), 'bestF1': float(f1[best]),
            'bestThreshold': float(scores[ends[best]]),
            'precisionAtBestF1': float(precision[best]), 'recallAtBestF1': float(recall[best]),
            'positivePixels': int(positives.sum()), 'negativePixels': int((~positives).sum())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('images', type=Path)
    parser.add_argument('--annotations', type=Path, default=DEFAULT_ANNOTATIONS)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--responses', type=Path, help='Optional output from opencv_boundary_region_responses.py')
    parser.add_argument('--bright-width', type=int, default=5)
    parser.add_argument('--gradient-width', type=int, default=3)
    parser.add_argument('--dark-width', type=int, default=9)
    parser.add_argument('--max-width', type=int, default=1024)
    parser.add_argument('--edge-tolerance', type=float, default=1.5, help='Minimum edge tolerance in processing pixels')
    args = parser.parse_args()
    if min(args.bright_width, args.gradient_width, args.dark_width) < 1 or args.max_width < 0 or args.edge_tolerance <= 0:
        parser.error('Invalid widths, image size or tolerance')
    annotations = json.loads(args.annotations.read_text())
    args.output.mkdir(parents=True, exist_ok=True)
    cv2.setNumThreads(1)
    rows, skipped = [], []
    for name, frame in annotations['frames'].items():
        path = args.images / name
        image = cv2.imread(str(path))
        if image is None or not frame.get('reviewed'):
            skipped.append(name)
            continue
        original_h, original_w = image.shape[:2]
        if [original_w, original_h] != annotations['imageSize']:
            raise ValueError(f'Annotation dimensions differ from {path}')
        if args.max_width and original_w > args.max_width:
            image = cv2.resize(image, (args.max_width, round(original_h * args.max_width / original_w)), interpolation=cv2.INTER_AREA)
        h, w = image.shape[:2]
        scale = np.array([w / original_w, h / original_h])
        yy, xx = np.mgrid[:h, :w]
        coords = np.stack((xx, yy), axis=-1)
        positive = np.zeros((h, w), bool)
        nearby = np.zeros_like(positive)
        ignore = np.zeros_like(positive)
        exclusion = np.zeros_like(positive)
        destination = args.output / name
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination / name)
        overlay = image.copy()
        edge_info = []
        # Exclude all other annotated lines from local negative labels, including
        # outer stripe edges, center marking and seam (not all are positives).
        for key, controls in frame['lineControls'].items():
            a, b = np.array(controls) * scale
            direction = b - a
            length = np.linalg.norm(direction)
            if length < 1:
                continue
            tangent = direction / length
            delta = coords - a
            along = delta @ tangent
            distance = abs(delta @ np.array([-tangent[1], tangent[0]]))
            exclusion |= (along >= -5) & (along <= length + 5) & (distance <= args.edge_tolerance * 2 + args.gradient_width)
        for key, controls in frame['lineControls'].items():
            # Inner edges have a well-defined bright stripe / dark tabletop side.
            if not key.startswith('inner:'):
                continue
            if not all(frame.get('lineReliability', {}).get(key, [False, False])):
                continue
            if not all(frame.get('lineControlNoiseSet', {}).get(key, [False, False])):
                continue
            outer_key = key.replace('inner:', 'outer:')
            if outer_key not in frame['lineControls']:
                continue
            a, b = np.array(controls) * scale
            tangent = b - a
            length = np.linalg.norm(tangent)
            if length <= 2:
                continue
            tangent /= length
            normal = np.array([-tangent[1], tangent[0]])
            outer_mid = np.mean(np.array(frame['lineControls'][outer_key]) * scale, axis=0)
            # Normal points from white stripe toward the table interior.
            if normal @ ((a + b) / 2 - outer_mid) < 0:
                normal = -normal
            delta = coords - a
            along, across = delta @ tangent, delta @ normal
            span = (along >= 0) & (along <= length)
            half = args.gradient_width / 2
            labels = np.zeros((h, w), np.uint8)
            labels[span & (across >= -half - args.bright_width) & (across < -half)] = 1
            labels[span & (abs(across) <= half)] = 2
            labels[span & (across > half) & (across <= half + args.dark_width)] = 3
            # Endpoint noise is supplied by the annotations in original pixels.
            tolerance = max(args.edge_tolerance, max(frame['lineControlNoisePx'][key]) * max(scale))
            pos = span & (abs(across) <= tolerance)
            positive |= pos
            ignore |= span & (abs(across) <= 2 * tolerance)
            nearby |= span & (abs(across) <= 2 * tolerance + max(args.bright_width, args.dark_width) + 12)
            if not cv2.imwrite(str(destination / (key.replace(':', '-') + '-regions.png')), labels):
                raise OSError('Cannot write labels')
            region_view = image.copy()
            for value, color in ((1, (0, 255, 255)), (2, (0, 0, 255)), (3, (255, 100, 0))):
                selected = labels == value
                region_view[selected] = (0.4 * region_view[selected] + 0.6 * np.array(color)).astype(np.uint8)
            cv2.imwrite(str(destination / (key.replace(':', '-') + '-regions-overlay.jpg')), region_view)
            cv2.line(overlay, tuple(np.rint(a).astype(int)), tuple(np.rint(b).astype(int)), (0, 0, 255), 2)
            edge_info.append({'line': key, 'normalAngleDeg': float(np.rad2deg(np.arctan2(normal[1], normal[0]))),
                              'tolerancePx': float(tolerance)})
        negative = nearby & ~ignore & ~exclusion & ~positive
        evaluation = np.zeros((h, w), np.uint8)
        evaluation[negative] = 1
        evaluation[positive] = 2
        cv2.imwrite(str(destination / 'evaluation_labels.png'), evaluation)
        cv2.imwrite(str(destination / 'annotated_edges.jpg'), overlay)
        row = {'image': name, 'edges': edge_info, 'metrics': {}}
        if args.responses:
            response_file = args.responses / name / 'responses.npz'
            if not response_file.exists():
                row['missingResponses'] = True
            else:
                with np.load(response_file) as maps:
                    if maps['valid'].shape != positive.shape:
                        raise ValueError(f'Response dimensions differ for {name}')
                    valid = maps['valid'] > 0
                    samples = (positive | negative) & valid
                    truth = positive[samples]
                    if truth.any() and (~truth).any():
                        for key in ('bright_region_response', 'gradient_region_response', 'dark_region_response', 'boundary_response'):
                            if key in maps:
                                row['metrics'][key] = ranking_metrics(maps[key][samples], truth)
        rows.append(row)
    report = {
        'annotations': str(args.annotations),
        'annotationsSha256': hashlib.sha256(args.annotations.read_bytes()).hexdigest(),
        'parameters': vars(args),
        'regionLabels': {'0': 'unknown', '1': 'bright', '2': 'gradient', '3': 'dark'},
        'evaluationLabels': {'0': 'ignore', '1': 'nearby negative', '2': 'edge positive'},
        'scope': 'Reviewed reliable finite inner-edge annotation spans; no image-derived adjustment',
        'limitations': 'Straight spans lack dense visibility labels; occlusions and annotation uncertainty remain. '
                      'Metrics evaluate the supplied response orientation, without a ground-truth orientation oracle. '
                      'Best F1 thresholds are descriptive in-sample results, not held-out validation.',
        'skipped': skipped, 'rows': rows}
    report['macroAveragePrecision'] = {
        key: float(np.mean([row['metrics'][key]['averagePrecision'] for row in rows if key in row['metrics']]))
        for key in ('bright_region_response', 'gradient_region_response', 'dark_region_response', 'boundary_response')
        if any(key in row['metrics'] for row in rows)}
    (args.output / 'report.json').write_text(json.dumps(report, default=str, indent=2) + '\n')
    print(f'Generated labels for {len(rows)} images; report: {args.output / "report.json"}')


if __name__ == '__main__':
    main()
