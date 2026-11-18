#!/usr/bin/env python3
"""Experimental gravity-constrained generalized Hough table candidate generator.

Votes use single bright-to-dark painted perimeter transitions, not stripe pairs.
Inputs are a rectified BGR image, its K, and table-up in camera coordinates.
"""
from __future__ import annotations

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter
from scipy.optimize import minimize

try:
    from .nearest_stripe_initialization import LENGTH, WIDTH, project, sample
except ImportError:
    from nearest_stripe_initialization import LENGTH, WIDTH, project, sample


def plane_basis(up):
    up = np.asarray(up, float).copy()
    up /= np.linalg.norm(up)
    x = np.array([1., 0., 0.])
    x -= up * (up @ x)
    if np.linalg.norm(x) < .1:
        x = np.array([0., 0., 1.])
        x -= up * (up @ x)
    x /= np.linalg.norm(x)
    return np.column_stack((x, np.cross(up, x), up))


def model_edges(samples=56):
    """Inner paint/surface interface and inward normals, centered table frame."""
    a, b = LENGTH / 2 - .020, WIDTH / 2 - .020
    rows = []
    for axis, extent, along in [(0, a, b), (1, b, a)]:
        for sign in (-1, 1):
            points = np.zeros((samples, 3))
            points[:, axis] = sign * extent
            points[:, 1-axis] = np.linspace(-along, along, samples)
            inward = np.zeros(3)
            inward[axis] = -sign
            rows.append((points, inward))
    return rows


def features(image, k, up):
    """LSD segments with local luminance polarity; no hue/table-color gate."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    lines = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(gray.astype(np.uint8))[0]
    result = []
    if lines is None:
        return result
    inverse = np.linalg.inv(k)
    for ends in lines.reshape(-1, 2, 2):
        tangent = ends[1] - ends[0]
        length = np.linalg.norm(tangent)
        if length < 28:
            continue
        tangent /= length
        normal = np.array([-tangent[1], tangent[0]])
        points = ends[0] + np.linspace(.08, .92, 12)[:, None] * (ends[1]-ends[0])
        plus = sample(gray, points + normal*1.5)
        minus = sample(gray, points - normal*1.5)
        difference = float(np.median(plus-minus))
        # A weak gradient may vote weakly; do not demand white neutrality.
        if abs(difference) < 6:
            continue
        inward_image = -np.sign(difference)*normal
        rays = np.column_stack((points, np.ones(len(points)))) @ inverse.T
        denominator = rays @ up
        valid = denominator < -.04
        if valid.sum() < 4:
            continue
        plane = np.cross(inverse @ np.r_[ends[0], 1.], inverse @ np.r_[ends[1], 1.])
        direction = np.cross(up, plane)
        direction /= max(np.linalg.norm(direction), 1e-12)
        # Intersect plane one metre below camera, then determine the inward side.
        q = -rays[valid] / denominator[valid, None]
        shifted = np.column_stack((points[valid]+inward_image*3, np.ones(valid.sum()))) @ inverse.T
        shifted = -shifted / (shifted @ up)[:, None]
        inward = np.median(shifted-q, axis=0)
        inward -= direction * (inward @ direction)
        inward -= up * (inward @ up)
        inward /= max(np.linalg.norm(inward), 1e-12)
        result.append({'points': points[valid], 'q': q, 'inward': inward,
                       'direction': direction, 'weight': min(abs(difference)/50, 1.),
                       'length': float(length), 'ends': ends})
    return sorted(result, key=lambda f: f['weight']*f['length'], reverse=True)[:180]


def pose(parameters, basis):
    yaw, height, tx, ty = parameters
    c, s = np.cos(yaw), np.sin(yaw)
    rotation = basis @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.]])
    translation = rotation @ np.array([tx, ty, -height])
    return rotation, translation


def evidence_score(parameters, basis, gray, k, edges, paint_image=None):
    """Soft local paint-minus-inward evidence; missing visible edges cost support."""
    rotation, translation = pose(parameters, basis)
    scores, supports = [], []
    for points, inward in edges:
        uv, front = project(points, rotation, translation, k)
        inside, good = project(points + inward*.045, rotation, translation, k)
        paint, good_paint = project(points - inward*.009, rotation, translation, k)
        valid = front & good & good_paint
        for p in (uv, inside, paint):
            valid &= np.isfinite(p).all(axis=1) & (p[:, 0] >= 2) & (p[:, 0] < gray.shape[1]-2) & (p[:, 1] >= 2) & (p[:, 1] < gray.shape[0]-2)
        count = int(valid.sum())
        if count < 8:
            continue
        # No color estimate from the image center; compare adjacent local patches.
        contrast = sample(gray if paint_image is None else paint_image, paint[valid])-sample(gray, inside[valid])
        response = np.clip(contrast/55, -1, 1)
        # Average across every expected visible sample, including absent paint.
        scores.append(float(np.mean(response)))
        supports.append(float(np.mean(contrast > 10)))
    if not scores:
        return -1., []
    # Multiple independent edges should beat a single well-aligned distractor.
    score = float(np.mean(scores)) * min(1., len(scores)/2)
    center = -rotation.T @ translation
    # Authorized side placement is only a weak preference, not an exclusion.
    side = abs(center[1]) / max(np.linalg.norm(center[:2]), .01)
    score += .025 * side
    return score, supports


def initialize(image, k, up, limit=12, refine=True):
    """Sparse perspective GHT over yaw, height and planar table translation.

    Each observed transition point votes along compatible finite model edges.
    Gravity is fixed for candidate generation; output is never calibration acceptance.
    """
    up = np.asarray(up, float).copy()
    up /= np.linalg.norm(up)
    basis = plane_basis(up)
    observations = features(image, k, up)
    if not observations:
        return {'candidates': [], 'featureCount': 0, 'accepted': False}
    # Two rectangle direction classes; yaw modulo pi retains 180-degree ambiguity.
    histogram = np.zeros(90)
    for f in observations:
        d = basis.T @ f['direction']
        angle = np.arctan2(d[1], d[0]) % (np.pi/2)
        histogram[int(round(angle*180/np.pi)) % 90] += f['weight']*min(f['length'], 200)
    histogram = gaussian_filter(histogram, 1.2, mode='wrap')
    modes = []
    for index in np.argsort(histogram)[::-1]:
        if all(min(abs(index-j), 90-abs(index-j)) >= 4 for j in modes):
            modes.append(int(index))
        if len(modes) == 6:
            break
    yaws = [np.deg2rad(m + offset) for m in modes for offset in (0, 90)]
    step, extent = .08, 8.
    size = int(2*extent/step)+1
    edges = model_edges(40)
    seeds = []
    for yaw in yaws:
        rotation, _ = pose([yaw, 1, 0, 0], basis)
        compatible = [[] for _ in edges]
        for f in observations:
            inward = rotation.T @ f['inward']
            for ei, (_, normal) in enumerate(edges):
                if inward @ normal > np.cos(np.deg2rad(5)):
                    compatible[ei].append(f)
        for height in np.linspace(.13, 1.20, 29):
            votes = np.zeros((size, size), np.float32)
            for (points, _), group in zip(edges, compatible):
                if not group:
                    continue
                q = np.concatenate([f['q'] @ rotation * height for f in group])[:, :2]
                weights = np.concatenate([np.full(len(f['q']), f['weight']) for f in group])
                # R-table offset: observed plane point minus model boundary point.
                offset = q[:, None, :] - points[None, :, :2]
                bins = np.rint((offset+extent)/step).astype(int)
                valid = (bins >= 0).all(axis=2) & (bins < size).all(axis=2)
                indices = bins[:, :, 0]*size+bins[:, :, 1]
                values = np.broadcast_to(weights[:, None], valid.shape)
                votes += np.bincount(indices[valid], weights=values[valid], minlength=size*size).reshape(size, size)
            votes = gaussian_filter(votes, .8)
            for _ in range(2):
                cell = np.unravel_index(np.argmax(votes), votes.shape)
                strength = float(votes[cell])
                if strength <= 0:
                    break
                seeds.append((strength, np.array([yaw, height, cell[0]*step-extent, cell[1]*step-extent])))
                x, y = cell
                votes[max(0,x-3):x+4, max(0,y-3):y+4] = 0
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    scoring_edges = model_edges()
    ranked = []
    for strength, parameters in sorted(seeds, key=lambda item: item[0], reverse=True):
        # Keep different scale/position basins before expensive image verification.
        if any(abs(parameters[1]-p[1]) < .07 and np.linalg.norm(parameters[2:]-p[2:]) < .18
               and abs(np.sin(parameters[0]-p[0])) < .07 for _, p in ranked):
            continue
        center_xy = -parameters[2:]
        if abs(center_xy[0]) < LENGTH/2 and abs(center_xy[1]) < WIDTH/2:
            continue
        ranked.append((strength, parameters))
    # Coarse bins exceed paint width. Dilate only the paint lookup for seed
    # ranking; final image verification/refinement uses the unmodified image.
    coarse_paint = cv2.dilate(gray, np.ones((11, 11), np.uint8))
    ranked.sort(key=lambda item: evidence_score(item[1], basis, gray, k, scoring_edges, coarse_paint)[0], reverse=True)
    candidates = []
    for strength, parameters in ranked[:max(limit, 18)]:
        if refine:
            bounds = [(parameters[0]-.07, parameters[0]+.07),
                      (max(.13, parameters[1]-.09), min(1.20, parameters[1]+.09)),
                      (parameters[2]-.20, parameters[2]+.20),
                      (parameters[3]-.20, parameters[3]+.20)]
            optimized = minimize(lambda p: -evidence_score(p, basis, gray, k, scoring_edges)[0],
                                 parameters, method='Powell', bounds=bounds,
                                 options={'maxiter': 14, 'maxfev': 450, 'xtol': .001})
            if optimized.fun < -evidence_score(parameters, basis, gray, k, scoring_edges)[0]:
                parameters = optimized.x
        score, support = evidence_score(parameters, basis, gray, k, scoring_edges)
        rotation, translation = pose(parameters, basis)
        candidates.append({'rotation': rotation.tolist(), 'translation': translation.tolist(),
                           'cameraCenterM': (-rotation.T @ translation).tolist(),
                           'parameters': parameters.tolist(), 'score': score,
                           'edgeSupport': support, 'houghVotes': strength})
    candidates.sort(key=lambda row: row['score'], reverse=True)
    return {'candidates': candidates[:limit], 'featureCount': len(observations),
            'yawModesDegrees': [float(np.rad2deg(y)) for y in yaws],
            'accumulator': {'translationStepM': step, 'translationExtentM': extent,
                            'heightSamples': 29, 'yawToleranceDegrees': 5},
            'accepted': False}
