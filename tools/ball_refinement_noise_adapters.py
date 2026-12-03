"""Adapters from existing monitor-calibration exports to ball-refinement noise APIs.

Calibration fitting remains owned by ``monitor_photometric_models.py``. This
module only evaluates its versioned conditional-GGD table as a provider.
"""
from __future__ import annotations

from itertools import product
from typing import Any, Mapping

import numpy as np

from tools.ball_refinement_likelihood import (
    ConditionalNoiseField,
    NoiseFeatureSpec,
)


class MonitorNoiseTableProvider:
    """Vectorized adapter for ``monitor_photometric_models`` GGD tables.

    The monitor fitter stores luma code in 0..255 and Sobel gradients normalized
    by 255 code levels. This adapter maps inputs and residual outputs to/from the
    likelihood's normalized [0,1] code domain.
    """

    feature_spec = NoiseFeatureSpec(
        stencil="sobel3",
        intensity_range=(0.0, 255.0),
        gradient_units="normalized-code-per-pixel",
        gradient_range=(-1.0, 1.0),
    )

    def __init__(self, model: Mapping[str, Any], *,
                 processing_profile: str | None = None):
        selected = dict(model)
        if selected.get("status") == "separate-profiles":
            if processing_profile is None:
                raise ValueError("Select processing_profile for a separate-profiles noise model.")
            profiles = selected.get("byProcessingProfile", {})
            if processing_profile not in profiles:
                raise ValueError(f"Unknown processing profile: {processing_profile}")
            selected = dict(profiles[processing_profile])
        if selected.get("status") in ("unavailable", "failed"):
            raise ValueError(f"Conditional noise table is not usable: {selected.get('status')}")
        conditioning = selected.get("conditioning") or {}
        parameters = selected.get("parameters") or {}
        values = np.asarray(parameters.get("values"), dtype=object)
        if values.ndim != 4 or values.shape[-1] != 3:
            raise ValueError("Noise table must have intensity x gx x gy x (mu,alpha,beta) values.")
        intensity_bins = int(conditioning.get("intensityBins", values.shape[0]))
        edges = np.asarray(conditioning.get("gradientBinEdgesNormalized", [-0.02, 0.02]),
                            dtype=np.float64)
        if (values.shape[:3] != (intensity_bins, 3, 3) or edges.shape != (2,)
                or not np.all(np.isfinite(edges)) or not edges[0] < edges[1]):
            raise ValueError("Conditional-noise table dimensions or gradient edges are invalid.")
        try:
            numeric = np.asarray(values.tolist(), dtype=np.float64)
        except (TypeError, ValueError):
            numeric = np.full(values.shape, np.nan, dtype=np.float64)
            for index in np.ndindex(values.shape[:-1]):
                cell = values[index]
                if cell is not None:
                    try:
                        numeric[index] = np.asarray(cell, dtype=np.float64)
                    except (TypeError, ValueError):
                        pass
        populated = np.isfinite(numeric[..., 1]) & np.isfinite(numeric[..., 0]) \
            & np.isfinite(numeric[..., 2]) & (numeric[..., 1] > 0) & (numeric[..., 2] > 0)
        if not np.any(populated):
            raise ValueError("Conditional-noise table has no valid fitted cells.")
        self._values = numeric
        self._populated = populated
        self._intensity_bins = intensity_bins
        self._gradient_edges = edges
        self._intensity_centers = (np.arange(intensity_bins, dtype=np.float64) + 0.5) * 256.0 / intensity_bins
        self._gradient_centers = np.asarray([(edges[0] - 1.0) / 2.0,
                                             (edges[0] + edges[1]) / 2.0,
                                             (edges[1] + 1.0) / 2.0])
        self._output_scale = 1.0 / 255.0
        self._processing_profile = processing_profile
        self._model_status = str(selected.get("status", "unspecified"))

    @staticmethod
    def _bracket(values: np.ndarray, centers: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        upper = np.searchsorted(centers, values, side="right")
        upper = np.clip(upper, 1, len(centers) - 1)
        lower = upper - 1
        below = values <= centers[0]
        above = values >= centers[-1]
        lower = np.where(below, 0, np.where(above, len(centers) - 1, lower))
        upper = np.where(below | above, lower, upper)
        fraction = np.zeros_like(values, dtype=np.float64)
        np.divide(values - centers[lower], centers[upper] - centers[lower],
                  out=fraction, where=upper != lower)
        return lower.astype(np.int32), upper.astype(np.int32), fraction

    def evaluate(self, predicted_intensity: np.ndarray, gradient_x: np.ndarray,
                 gradient_y: np.ndarray) -> ConditionalNoiseField:
        intensity, gx, gy = np.broadcast_arrays(
            np.asarray(predicted_intensity, dtype=np.float64),
            np.asarray(gradient_x, dtype=np.float64), np.asarray(gradient_y, dtype=np.float64))
        if not (np.all(np.isfinite(intensity)) and np.all(np.isfinite(gx)) and np.all(np.isfinite(gy))):
            raise ValueError("Conditional-noise features must be finite.")
        original = (intensity.copy(), gx.copy(), gy.copy())
        in_domain = ((intensity >= 0.0) & (intensity <= 255.0)
                     & (gx >= -1.0) & (gx <= 1.0)
                     & (gy >= -1.0) & (gy <= 1.0))
        intensity = np.clip(intensity, 0.0, 255.0)
        gx = np.clip(gx, -1.0, 1.0)
        gy = np.clip(gy, -1.0, 1.0)
        lo_i, hi_i, fi = self._bracket(intensity, self._intensity_centers)
        lo_x, hi_x, fx = self._bracket(gx, self._gradient_centers)
        lo_y, hi_y, fy = self._bracket(gy, self._gradient_centers)
        shape = intensity.shape
        accum = np.zeros((*shape, 3), dtype=np.float64)
        total = np.zeros(shape, dtype=np.float64)
        expected_neighbors = np.zeros(shape, dtype=np.int8)
        used_neighbors = np.zeros(shape, dtype=np.int8)
        for bi, bx, by in product((0, 1), repeat=3):
            indices_i = hi_i if bi else lo_i
            indices_x = hi_x if bx else lo_x
            indices_y = hi_y if by else lo_y
            weights = ((fi if bi else 1.0 - fi)
                       * (fx if bx else 1.0 - fx)
                       * (fy if by else 1.0 - fy))
            expected_neighbors += weights > 1e-12
            cell = self._values[indices_i, indices_x, indices_y]
            valid = np.isfinite(cell).all(axis=-1) & (cell[..., 1] > 0) & (cell[..., 2] > 0)
            use = valid & (weights > 1e-12)
            used_neighbors += use
            total += np.where(use, weights, 0.0)
            transformed = np.stack((cell[..., 0], np.log(np.maximum(cell[..., 1], 1e-300)),
                                    np.log(np.maximum(cell[..., 2], 1e-300))), axis=-1)
            accum += np.where(use[..., None], transformed * weights[..., None], 0.0)
        supported = total > 1e-12
        params = np.zeros_like(accum)
        params[supported] = accum[supported] / total[supported, None]
        params[..., 1:] = np.exp(params[..., 1:])

        if np.any(~supported):
            # Sparse tables use the same deterministic nearest-cell rule as the
            # existing scalar calibration evaluator, with intensity/gx/gy bin IDs.
            cell_i = np.minimum(self._intensity_bins - 1,
                                np.floor(intensity / 256.0 * self._intensity_bins).astype(np.int32))
            cell_x = np.digitize(gx, self._gradient_edges).astype(np.int32)
            cell_y = np.digitize(gy, self._gradient_edges).astype(np.int32)
            populated_cells = np.argwhere(self._populated)
            flat_unsupported = np.flatnonzero(~supported.ravel())
            flat_cells = np.column_stack((cell_i.ravel()[flat_unsupported],
                                           cell_x.ravel()[flat_unsupported],
                                           cell_y.ravel()[flat_unsupported]))
            for start in range(0, len(flat_unsupported), 16384):
                positions = flat_unsupported[start:start + 16384]
                cells = flat_cells[start:start + 16384]
                distances = np.sum((cells[:, None, :] - populated_cells[None, :, :]) ** 2, axis=-1)
                nearest = populated_cells[np.argmin(distances, axis=1)]
                for position, key in zip(positions, nearest):
                    params.reshape(-1, 3)[position] = self._values[tuple(key)]
            supported[:] = True

        fallback_count = int(np.count_nonzero(used_neighbors < expected_neighbors))
        fallback_count += int(np.count_nonzero(expected_neighbors == 0))
        return ConditionalNoiseField(
            residual_location=params[..., 0] * self._output_scale,
            alpha=params[..., 1] * self._output_scale,
            beta=params[..., 2], support=supported & in_domain,
            diagnostics={"adapter": "monitor_photometric_models GGD table",
                         "table_status": self._model_status,
                         "processing_profile": self._processing_profile,
                         "output_units": "normalized",
                         "interpolated_or_sparse_fallback_pixels": fallback_count,
                         "out_of_domain_pixels": int(np.count_nonzero(~in_domain)),
                         "conditioning_clipped_pixels": int(np.count_nonzero(
                             (original[0] != intensity) | (original[1] != gx) | (original[2] != gy))),
                         "generic_location_convention": "residual_location around predicted code"})
