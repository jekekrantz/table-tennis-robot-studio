#!/usr/bin/env python3
"""Fit monitor shading and conditional noise from saved camera capture profiles."""
from __future__ import annotations

from pathlib import Path
import math
import json
import struct
import zlib

import cv2
import numpy as np


def _source_dataset_id(path):
    resolved=Path(path).expanduser().resolve()
    for parent in resolved.parents:
        if parent.name.startswith("position-"):
            return str(parent.parent)
    return str(resolved.parent)


def normalized_ggd_nll(residuals, mu, alpha, beta, reduction="mean"):
    """Return the complete normalized generalized-Gaussian negative log likelihood."""
    if not (np.isfinite(mu) and np.isfinite(alpha) and np.isfinite(beta) and alpha > 0 and beta > 0):
        raise ValueError("GGD location must be finite and scale/shape must be positive finite values.")
    values = np.asarray(residuals,dtype=np.float64)
    terms = (math.log(2.)+math.log(alpha)+math.lgamma(1./beta)-math.log(beta)
             +(np.abs(values-mu)/alpha)**beta)
    if reduction == "none":
        return terms
    if reduction == "sum":
        return float(np.sum(terms))
    if reduction == "mean":
        return float(np.mean(terms)) if values.size else math.nan
    raise ValueError(f"Unsupported reduction: {reduction}")


def quantized_ggd_nll(residuals, mu, alpha, beta, quantization_step=1.0, reduction="mean"):
    """Score quantized residual codes by their GGD bin probability, not point density.

    A residual code represents an interval centered on the measured residual. This
    evaluator is appropriate for integer luma codes; the continuous density above
    remains available for unquantized synthetic or downstream observations.
    """
    if not (np.isfinite(quantization_step) and quantization_step > 0):
        raise ValueError("GGD parameters and quantization step must be positive finite values.")
    values,mu_values,alpha_values,beta_values=np.broadcast_arrays(
        np.asarray(residuals,dtype=np.float64),np.asarray(mu,dtype=np.float64),
        np.asarray(alpha,dtype=np.float64),np.asarray(beta,dtype=np.float64))
    if (not all(np.isfinite(item).all() for item in (values,mu_values,alpha_values,beta_values))
            or np.any(alpha_values<=0) or np.any(beta_values<=0)):
        raise ValueError("Quantized GGD residuals and parameters must be finite with positive scale/shape.")
    lower=values-float(quantization_step)/2
    upper=values+float(quantization_step)/2
    shape=1./beta_values
    z_lower=np.power(np.abs((lower-mu_values)/alpha_values),beta_values)
    z_upper=np.power(np.abs((upper-mu_values)/alpha_values),beta_values)
    from scipy.special import gammaincc
    left=upper<=mu_values
    right=lower>=mu_values
    probability=np.empty_like(values)
    probability[left]=.5*(gammaincc(shape[left],z_upper[left])-gammaincc(shape[left],z_lower[left]))
    probability[right]=.5*(gammaincc(shape[right],z_lower[right])-gammaincc(shape[right],z_upper[right]))
    crossing=~(left|right)
    probability[crossing]=1.-.5*gammaincc(shape[crossing],z_lower[crossing])-.5*gammaincc(shape[crossing],z_upper[crossing])
    # Subnormal probabilities are too sensitive to special-function rounding
    # across platforms. Use the documented local-density tail approximation
    # once a bin probability is below the smallest normal float.
    invalid=(~np.isfinite(probability))|(probability<np.finfo(float).tiny)
    losses=np.empty_like(values)
    losses[~invalid]=-np.log(np.maximum(probability[~invalid],np.finfo(float).tiny))
    if np.any(invalid):
        # The local-density approximation is only a numerical tail fallback when
        # the two CDF evaluations underflow to the same floating-point value.
        from scipy.special import gammaln
        midpoint=(lower[invalid]+upper[invalid])/2
        local_mu=mu_values[invalid];local_alpha=alpha_values[invalid];local_beta=beta_values[invalid]
        log_density=(np.log(local_beta)-math.log(2.)-np.log(local_alpha)
                     -gammaln(1./local_beta)
                     -(np.abs((midpoint-local_mu)/local_alpha)**local_beta))
        log_probability=log_density+math.log(float(quantization_step))
        losses[invalid]=-log_probability
    if reduction=="none":return losses
    if reduction=="sum":return float(np.sum(losses))
    if reduction=="mean":return float(np.mean(losses)) if losses.size else math.nan
    raise ValueError(f"Unsupported reduction: {reduction}")


def ggd_cdf(values, mu, alpha, beta):
    """CDF of the same normalized generalized-Gaussian convention used by the fitter."""
    from scipy.special import gammainc
    if not (np.isfinite(mu) and np.isfinite(alpha) and np.isfinite(beta) and alpha > 0 and beta > 0):
        raise ValueError("GGD location must be finite and scale/shape must be positive finite values.")
    values = np.asarray(values, dtype=np.float64)
    z = np.power(np.abs(values-mu)/alpha, beta)
    regularized_gamma = gammainc(1./beta, z)
    return np.where(values >= mu, .5+.5*regularized_gamma, .5-.5*regularized_gamma)


def ggd_quantile(probabilities, mu, alpha, beta):
    """Inverse CDF for the exported GGD parameterization."""
    from scipy.special import gammaincinv
    if not (np.isfinite(mu) and np.isfinite(alpha) and np.isfinite(beta) and alpha > 0 and beta > 0):
        raise ValueError("GGD location must be finite and scale/shape must be positive finite values.")
    p = np.asarray(probabilities, dtype=np.float64)
    if np.any(~np.isfinite(p)) or np.any((p < 0) | (p > 1)):
        raise ValueError("GGD quantile probabilities must be finite and between zero and one.")
    tail = np.where(p < .5, 1.-2.*p, 2.*p-1.)
    magnitude = alpha*np.power(gammaincinv(1./beta, tail), 1./beta)
    return np.where(p < .5, mu-magnitude, mu+magnitude)


def _temporal_residuals(stack, step, mask, blocks=4):
    """Return leave-one-frame-out samples and contiguous-block holdout diagnostics."""
    stack = np.asarray(stack, dtype=np.float32)
    if stack.ndim != 3 or len(stack) < 3:
        raise ValueError("At least three decoded frames are required for temporal residuals.")
    leave_one_out = []
    for frame_index, frame in enumerate(stack):
        reference = np.median(np.delete(stack, frame_index, axis=0), axis=0)
        leave_one_out.append((frame-reference)[::step, ::step][mask])
    block_residuals = []
    indices = np.arange(len(stack))
    for held_indices in np.array_split(indices, min(blocks, len(stack))):
        train_indices = np.setdiff1d(indices, held_indices)
        if not len(held_indices) or not len(train_indices):
            continue
        reference = np.median(stack[train_indices], axis=0)
        for frame_index in held_indices:
            block_residuals.append((stack[int(frame_index)]-reference)[::step, ::step][mask])
    def summary(samples):
        values = np.concatenate(samples) if samples else np.asarray([], dtype=np.float32)
        if not len(values):
            return {"samples": 0, "meanCode": None, "stdCode": None, "p95AbsCode": None}
        return {"samples": int(len(values)), "meanCode": float(np.mean(values)),
                "stdCode": float(np.std(values)), "p95AbsCode": float(np.quantile(np.abs(values), .95))}
    return leave_one_out, block_residuals, {"leaveOneFrameOut": summary(leave_one_out),
                                            "leaveOneTemporalBlockOut": summary(block_residuals),
                                            "temporalBlocks": int(min(blocks, len(stack)))}


def _correlation(left, right, mask=None):
    left, right = np.broadcast_arrays(np.asarray(left, dtype=np.float64),
                                      np.asarray(right, dtype=np.float64))
    if mask is not None:
        valid = np.asarray(mask, dtype=bool)
        if valid.shape != left.shape:
            valid = np.broadcast_to(valid, left.shape)
        left, right = left[valid], right[valid]
    else:
        left, right = left.ravel(), right.ravel()
    if len(left) < 3:
        return None
    left = left - np.mean(left)
    right = right - np.mean(right)
    denominator = float(np.sqrt(np.mean(left*left)*np.mean(right*right)))
    return float(np.mean(left*right)/denominator) if denominator > 1e-12 else None


def _residual_correlation_diagnostics(stack, expected, mask, step=8):
    """Measure spatial and sampled-frame temporal correlation of image residuals."""
    residual = (np.asarray(stack, dtype=np.float32)-np.asarray(expected, dtype=np.float32)[None])[::,::step,::step]
    valid = np.asarray(mask, dtype=bool)[::step,::step]
    temporal = {}
    for lag in (1,2):
        if len(residual) > lag:
            temporal[str(lag)] = _correlation(residual[:-lag], residual[lag:], valid)
    horizontal_mask = valid[:,:-1] & valid[:,1:]
    vertical_mask = valid[:-1,:] & valid[1:,:]
    spatial = {
        "horizontalNeighbor":_correlation(residual[:,:,:-1],residual[:,:,1:],horizontal_mask),
        "verticalNeighbor":_correlation(residual[:,:-1,:],residual[:,1:,:],vertical_mask),
    }
    return {"temporalLagCorrelationBySampledFrame":temporal,"spatialNeighborCorrelation":spatial,
            "pixelStride":step,"sampledFrames":int(len(residual)),
            "meaning":"Correlations are descriptive residual statistics, not an independence guarantee."}


def _robust_gain_offset(predicted, observed, mask):
    x = np.asarray(predicted, dtype=np.float64)[mask]
    y = np.asarray(observed, dtype=np.float64)[mask]
    if len(x) < 100 or np.std(x) < 1e-6:
        return 1., 0., "insufficient-intensity-support"
    design = np.column_stack((x, np.ones_like(x)))
    weights = np.ones_like(x)
    parameters = np.asarray([1.,0.])
    for _ in range(5):
        root = np.sqrt(weights)
        parameters = np.linalg.lstsq(design*root[:,None],y*root,rcond=None)[0]
        error = y-design@parameters
        center = np.median(error)
        scale = max(1.4826*float(np.median(np.abs(error-center))),.25)
        magnitude = np.abs(error-center)
        weights = np.minimum(1.,1.345*scale/np.maximum(magnitude,1e-12))
    gain,offset=map(float,parameters)
    if not np.isfinite([gain,offset]).all() or gain<=.05 or gain>=8.:
        return 1.,0.,"unstable-fit"
    return gain,offset,"estimated"


def _register_and_compensate_stack(stack, expected, valid_mask, step=8):
    """Align each frame to the predicted target and remove fitted global luma drift.

    The operation is diagnostic only; fitted residual models continue to use the
    original decoded samples. Per-frame values before and after each correction are retained so
    global motion or brightness changes are not silently called pixel noise.
    """
    stack=np.asarray(stack,dtype=np.float32)
    expected=np.asarray(expected,dtype=np.float32)
    valid=np.asarray(valid_mask,dtype=bool)
    if stack.ndim!=3 or expected.shape!=stack.shape[1:] or valid.shape!=expected.shape:
        raise ValueError("Registration inputs must share one luma image shape.")
    height,width=expected.shape
    predicted_gx=cv2.Sobel(expected,cv2.CV_32F,1,0,ksize=3,scale=1/8)/255.
    predicted_gy=cv2.Sobel(expected,cv2.CV_32F,0,1,ksize=3,scale=1/8)/255.
    flat=valid&(expected>4)&(expected<250)&(np.hypot(predicted_gx,predicted_gy)<.02)
    registration_mask=(valid&(expected>4)&(expected<250)).astype(np.uint8)*255
    textured=float(np.std(expected[registration_mask>0])) if np.any(registration_mask) else 0.
    has_texture=textured>2. and float(np.std(np.hypot(predicted_gx[valid],predicted_gy[valid])))>1e-4
    registered=np.empty_like(stack,dtype=np.float32)
    compensated=np.empty_like(stack,dtype=np.float32)
    common_valid=valid.copy()
    frames=[]
    criteria=(cv2.TERM_CRITERIA_EPS|cv2.TERM_CRITERIA_COUNT,80,1e-6)
    for index,frame in enumerate(stack):
        warp=np.eye(2,3,dtype=np.float32)
        correlation=None
        registration_status="unavailable-flat-target"
        if has_texture:
            try:
                correlation,warp=cv2.findTransformECC(
                    expected/255.,frame/255.,warp,cv2.MOTION_TRANSLATION,criteria,registration_mask,5)
                registration_status="estimated"
            except cv2.error:
                registration_status="failed-identity-used"
                warp=np.eye(2,3,dtype=np.float32)
        aligned=cv2.warpAffine(frame,warp,(width,height),
                               flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REPLICATE)
        aligned_valid=cv2.warpAffine(valid.astype(np.uint8),warp,(width,height),
                                     flags=cv2.INTER_NEAREST|cv2.WARP_INVERSE_MAP,
                                     borderMode=cv2.BORDER_CONSTANT)>0
        common_valid &= aligned_valid
        fit_mask=flat&aligned_valid
        if np.count_nonzero(fit_mask)<100:
            fit_mask=valid&aligned_valid&(expected>4)&(expected<250)
        gain,offset,brightness_status=_robust_gain_offset(expected,aligned,fit_mask)
        registered[index]=aligned
        compensated[index]=(aligned-offset)/gain
        frames.append({"frameIndex":int(index),"registrationStatus":registration_status,
                       "registrationCorrelation":float(correlation) if correlation is not None else None,
                       "alignmentWarpTranslationPx":([float(warp[0,2]),float(warp[1,2])]
                                                       if registration_status=="estimated" else None),
                       "brightnessStatus":brightness_status,"fittedGain":float(gain),
                       "fittedOffsetCode":float(offset)})
    sampled_mask=common_valid[::step,::step]
    for index,item in enumerate(frames):
        def stats(image):
            values=(image-expected)[::step,::step][sampled_mask]
            return {"meanCode":float(np.mean(values)),"stdCode":float(np.std(values)),
                    "p95AbsCode":float(np.quantile(np.abs(values),.95))} if len(values) else None
        item["rawResidual"]=stats(stack[index])
        item["registeredResidual"]=stats(registered[index])
        item["registeredAndBrightnessCompensatedResidual"]=stats(compensated[index])
    estimated_shifts=[item["alignmentWarpTranslationPx"] for item in frames
                      if item["alignmentWarpTranslationPx"] is not None]
    shifts=np.asarray(estimated_shifts,dtype=np.float64).reshape(-1,2)
    gains=np.asarray([item["fittedGain"] for item in frames],dtype=np.float64)
    offsets=np.asarray([item["fittedOffsetCode"] for item in frames],dtype=np.float64)
    summary={"registrationSuccessFrames":sum(item["registrationStatus"]=="estimated" for item in frames),
             "frameCount":len(frames),
             "alignmentWarpTranslationMedianAbsPx":np.median(np.abs(shifts),axis=0).tolist() if len(shifts) else None,
             "alignmentWarpTranslationP95MagnitudePx":float(np.quantile(np.linalg.norm(shifts,axis=1),.95)) if len(shifts) else None,
             "globalGainP10P50P90":np.quantile(gains,[.1,.5,.9]).tolist(),
             "globalOffsetCodeP10P50P90":np.quantile(offsets,[.1,.5,.9]).tolist(),
             "residualCorrelationBeforeCompensation":_residual_correlation_diagnostics(stack,expected,common_valid,step),
             "residualCorrelationAfterCompensation":_residual_correlation_diagnostics(compensated,expected,common_valid,step)}
    diagnostic={"method":"ECC global translation to predicted target, followed by robust per-frame affine luma gain/offset fit",
                "trainingUses":"diagnostic comparison only; GGD training keeps original decoded frames to avoid resampling their noise",
                "warpConvention":"translation mapping used with WARP_INVERSE_MAP to resample captured frames onto predicted-image coordinates",
                "brightnessFit":"Huber-IRLS observed = gain * expected + offset on unsaturated low-gradient support; robust fallback to all valid target support",
                "estimatedFromEachCapture":"pose-specific target geometry and each decoded capture; this is a nuisance correction, not a sensor noise parameter",
                "perFrame":frames,"summary":summary}
    return registered,compensated,common_valid,diagnostic


def noise_feature_bins(expected_intensity, gradient_x, gradient_y, intensity_bins=6,
                       gradient_edges=(-.02,.02)):
    """Shared, versioned luma-code and signed-gradient binning used by fit/evaluate."""
    edges=np.asarray(gradient_edges,dtype=np.float64)
    if intensity_bins<=0 or edges.ndim!=1 or not np.isfinite(edges).all() or np.any(np.diff(edges)<=0):
        raise ValueError("Noise feature bins need a positive intensity-bin count and increasing finite gradient edges.")
    intensity = np.clip(np.asarray(expected_intensity,dtype=np.float64),0.,255.)
    gx = np.clip(np.asarray(gradient_x,dtype=np.float64),-1.,1.)
    gy = np.clip(np.asarray(gradient_y,dtype=np.float64),-1.,1.)
    if not (np.isfinite(intensity).all() and np.isfinite(gx).all() and np.isfinite(gy).all()):
        raise ValueError("Noise feature inputs must be finite.")
    intensity_bin = np.minimum(intensity_bins-1,np.floor(intensity/256.*intensity_bins)).astype(np.int32)
    gx_bin = np.digitize(gx,edges).astype(np.int32)
    gy_bin = np.digitize(gy,edges).astype(np.int32)
    return np.stack(np.broadcast_arrays(intensity_bin,gx_bin,gy_bin),axis=-1)


def evaluate_noise_model(model, expected_intensity, gradient_x, gradient_y):
    """Interpolate a conditional GGD table, with a deterministic sparse-table fallback."""
    if model.get("status") == "separate-profiles":
        raise ValueError("Select one processing profile from byProcessingProfile before evaluation.")
    conditioning = model.get("conditioning") or {}
    parameters = model.get("parameters") or {}
    values = np.asarray(parameters.get("values"),dtype=object)
    intensity_bins = int(conditioning.get("intensityBins",values.shape[0]))
    gx_edges = np.asarray(conditioning.get("gradientBinEdgesNormalized",[-.02,.02]),dtype=float)
    gy_edges = gx_edges
    if values.ndim != 4 or values.shape[-1] != 3:
        raise ValueError("Noise model parameters must be an intensity x gx x gy x (mu,alpha,beta) table.")
    if (gx_edges.shape!=(2,) or not np.isfinite(gx_edges).all() or gx_edges[0]>=gx_edges[1]
            or values.shape[:3]!=(intensity_bins,3,3)):
        raise ValueError("Noise model conditioning edges or parameter-table dimensions are inconsistent.")
    original = np.asarray([expected_intensity,gradient_x,gradient_y],dtype=float)
    if not np.isfinite(original).all():
        raise ValueError("Noise evaluator inputs must be finite.")
    clipped = np.asarray([np.clip(expected_intensity,0.,255.),np.clip(gradient_x,-1.,1.),
                          np.clip(gradient_y,-1.,1.)],dtype=float)
    cell = noise_feature_bins(*clipped,intensity_bins=intensity_bins,
                              gradient_edges=tuple(gx_edges)).reshape(3).astype(int)
    populated = np.argwhere(np.isfinite(np.asarray(values[:,:, :,1],dtype=float)))
    if not len(populated):
        raise ValueError("Noise model has no fitted cells.")
    centers = ((np.arange(intensity_bins)+.5)*256./intensity_bins,
               np.asarray([(gx_edges[0]-1.)/2,(gx_edges[0]+gx_edges[1])/2,(gx_edges[1]+1.)/2]),
               np.asarray([(gy_edges[0]-1.)/2,(gy_edges[0]+gy_edges[1])/2,(gy_edges[1]+1.)/2]))
    def bracket(value, axis):
        values_axis = centers[axis]
        upper = int(np.searchsorted(values_axis,value,side="right"))
        if upper <= 0: return [(0,1.)]
        if upper >= len(values_axis): return [(len(values_axis)-1,1.)]
        lower = upper-1
        fraction = float((value-values_axis[lower])/(values_axis[upper]-values_axis[lower]))
        if fraction <= 1e-12: return [(lower,1.)]
        if fraction >= 1.-1e-12: return [(upper,1.)]
        return [(lower,1.-fraction),(upper,fraction)]
    axes = [bracket(float(value),axis) for axis,value in enumerate(clipped)]
    candidates=[]
    for i,wi in axes[0]:
        for j,wj in axes[1]:
            for k,wk in axes[2]:
                weight=wi*wj*wk; params=np.asarray(values[i,j,k],dtype=float)
                if weight>0 and np.isfinite(params).all(): candidates.append((weight,params,(i,j,k)))
    if candidates:
        total=sum(item[0] for item in candidates)
        params=np.zeros(3,dtype=float)
        for weight,item_params,_ in candidates:
            params+=weight*np.asarray([item_params[0],math.log(item_params[1]),math.log(item_params[2])])
        params=np.asarray([params[0]/total,math.exp(params[1]/total),math.exp(params[2]/total)])
        selected=tuple(min(candidates,key=lambda item:np.sum((np.asarray(item[2])-cell)**2))[2])
        expected_neighbors=int(np.prod([len(axis) for axis in axes]))
        fallback="none" if expected_neighbors==1 and len(candidates)==1 else "interpolated"
        if len(candidates)<expected_neighbors:fallback="sparse-neighborhood-interpolation"
        mu,alpha,beta=map(float,params)
    else:
        distances = np.sum((populated-cell[None,:])**2,axis=1)
        selected=tuple(map(int,populated[int(np.argmin(distances))]))
        mu,alpha,beta=map(float,values[selected])
        fallback="nearest-populated-cell"
    if alpha <= 0 or beta <= 0 or not np.isfinite([mu,alpha,beta]).all():
        raise ValueError("Selected noise-model cell contains invalid GGD parameters.")
    return {"mu":mu,"alpha":alpha,"beta":beta,"cell":list(map(int,selected)),"fallback":fallback,
            "conditioningClipped":bool(np.any(clipped!=original))}


def evaluate_noise_model_arrays(model, expected_intensity, gradient_x, gradient_y):
    """Vectorized counterpart of ``evaluate_noise_model`` for image objectives."""
    if model.get("status") == "separate-profiles":
        raise ValueError("Select one processing profile from byProcessingProfile before evaluation.")
    conditioning = model.get("conditioning") or {}
    table = np.asarray((model.get("parameters") or {}).get("values"), dtype=np.float64)
    intensity_bins = int(conditioning.get("intensityBins", table.shape[0] if table.ndim else 0))
    gx_edges = np.asarray(conditioning.get("gradientBinEdgesNormalized", [-.02, .02]), dtype=np.float64)
    if (table.shape != (intensity_bins, 3, 3, 3) or gx_edges.shape != (2,) or
            not np.isfinite(gx_edges).all() or gx_edges[0] >= gx_edges[1]):
        raise ValueError("Noise model table or conditioning edges are inconsistent.")
    intensity, gx, gy = np.broadcast_arrays(
        np.asarray(expected_intensity, dtype=np.float64),
        np.asarray(gradient_x, dtype=np.float64), np.asarray(gradient_y, dtype=np.float64))
    if not (np.isfinite(intensity).all() and np.isfinite(gx).all() and np.isfinite(gy).all()):
        raise ValueError("Noise evaluator inputs must be finite.")
    intensity = np.clip(intensity, 0., 255.)
    gx = np.clip(gx, -1., 1.)
    gy = np.clip(gy, -1., 1.)
    centers = ((np.arange(intensity_bins) + .5) * 256. / intensity_bins,
               np.asarray([(gx_edges[0] - 1.) / 2, gx_edges.mean(), (gx_edges[1] + 1.) / 2]),
               np.asarray([(gx_edges[0] - 1.) / 2, gx_edges.mean(), (gx_edges[1] + 1.) / 2]))

    def bracket(values, axis):
        axis_centers = centers[axis]
        upper = np.searchsorted(axis_centers, values, side="right")
        lower = np.clip(upper - 1, 0, len(axis_centers) - 1)
        upper = np.clip(upper, 0, len(axis_centers) - 1)
        denominator = axis_centers[upper] - axis_centers[lower]
        fraction = np.zeros(values.shape, dtype=np.float64)
        separated = upper != lower
        fraction[separated] = ((values[separated] - axis_centers[lower[separated]]) /
                               denominator[separated])
        return lower, upper, fraction

    axes = (bracket(intensity, 0), bracket(gx, 1), bracket(gy, 2))
    weighted = np.zeros((*intensity.shape, 3), dtype=np.float64)
    weight_sum = np.zeros(intensity.shape, dtype=np.float64)
    for xi in (0, 1):
        ix = axes[0][xi]
        wx = axes[0][2] if xi else 1. - axes[0][2]
        for yi in (0, 1):
            iy = axes[1][yi]
            wy = axes[1][2] if yi else 1. - axes[1][2]
            for zi in (0, 1):
                iz = axes[2][zi]
                wz = axes[2][2] if zi else 1. - axes[2][2]
                params = table[ix, iy, iz]
                weight = wx * wy * wz
                valid = (weight > 0) & np.isfinite(params).all(axis=-1)
                contribution = weight * valid
                weighted[..., 0] += contribution * np.where(valid, params[..., 0], 0.)
                weighted[..., 1] += contribution * np.where(valid, np.log(np.maximum(params[..., 1], 1e-300)), 0.)
                weighted[..., 2] += contribution * np.where(valid, np.log(np.maximum(params[..., 2], 1e-300)), 0.)
                weight_sum += contribution
    result = np.empty_like(weighted)
    valid_result = weight_sum > 0
    result[..., 0] = 0.
    result[..., 1:] = 0.
    result[valid_result, 0] = weighted[valid_result, 0] / weight_sum[valid_result]
    result[valid_result, 1:] = np.exp(weighted[valid_result, 1:] / weight_sum[valid_result, None])
    if not np.all(valid_result):
        populated = np.argwhere(np.isfinite(table[..., 1]))
        if not len(populated):
            raise ValueError("Noise model has no fitted cells.")
        cells = noise_feature_bins(intensity, gx, gy, intensity_bins=intensity_bins,
                                   gradient_edges=tuple(gx_edges)).astype(np.int32)
        distances = np.full(intensity.shape, np.inf, dtype=np.float64)
        fallback = np.zeros((*intensity.shape, 3), dtype=np.float64)
        for cell in populated:
            distance = np.sum((cells - cell) ** 2, axis=-1)
            better = (~valid_result) & (distance < distances)
            fallback[better] = table[tuple(cell)]
            distances[better] = distance[better]
        result[~valid_result] = fallback[~valid_result]
    if np.any(~np.isfinite(result)) or np.any(result[..., 1:] <= 0):
        raise ValueError("Selected noise-model parameters are invalid.")
    return result[..., 0], result[..., 1], result[..., 2]


def render_monitor_target(source, map_x, map_y, camera_size, *, sigma_px=0.0,
                         photometric_model=None, local_angle_model=None,
                         angle_x=None, angle_y=None):
    """Render display codes into camera luma using a calibrated flat-field model.

    ``photometric_model`` is a ``fit_shading`` result with ``levels``,
    ``response``, ``blackCode``, ``screenMap`` and ``cameraMap``. The fitted
    code response and screen shading are applied in display coordinates before
    camera resampling; camera shading and the effective PSF are applied after.
    """
    source = np.asarray(source)
    if source.ndim != 2 or not np.isfinite(source).all():
        raise ValueError("source must be a finite grayscale display image.")
    map_x = np.asarray(map_x, dtype=np.float32)
    map_y = np.asarray(map_y, dtype=np.float32)
    width, height = map(int, camera_size)
    if map_x.shape != (height, width) or map_y.shape != map_x.shape:
        raise ValueError("Camera-to-display maps must match camera_size.")
    if not np.isfinite(sigma_px) or sigma_px < 0:
        raise ValueError("sigma_px must be finite and nonnegative.")

    if photometric_model:
        levels = np.asarray(photometric_model["levels"], dtype=np.float64)
        response_map = photometric_model["response"]
        response = np.asarray([response_map.get(str(int(level)),
                                                 response_map.get(int(level)))
                               for level in levels], dtype=np.float64)
        if (levels.ndim != 1 or len(levels) < 2 or response.shape != levels.shape or
                not np.isfinite(levels).all() or not np.isfinite(response).all() or
                np.any(np.diff(levels) <= 0) or np.any(response < 0)):
            raise ValueError("Flat-field response must have sorted levels and finite nonnegative responses.")
        if "screenMap" not in photometric_model or "cameraMap" not in photometric_model:
            raise ValueError("Flat-field model needs both screenMap and cameraMap.")
        # Flat-field captures start above black. Anchor display code zero at
        # zero emitted signal, then interpolate and clamp outside measured levels.
        source_response = np.interp(source.astype(np.float64),
                                    np.r_[0.0, levels], np.r_[0.0, response])
        screen_map = np.asarray(photometric_model["screenMap"], dtype=np.float32)
        camera_map = np.asarray(photometric_model["cameraMap"], dtype=np.float32)
        if (screen_map.ndim != 2 or camera_map.ndim != 2 or
                not np.isfinite(screen_map).all() or not np.isfinite(camera_map).all() or
                np.any(screen_map <= 0) or np.any(camera_map <= 0)):
            raise ValueError("Flat-field maps must be finite positive 2D arrays.")
        screen_gain = cv2.resize(screen_map, (source.shape[1], source.shape[0]),
                                 interpolation=cv2.INTER_LINEAR)
        camera_gain = cv2.resize(camera_map, (width, height), interpolation=cv2.INTER_LINEAR)
        display_luma = source_response.astype(np.float32) * screen_gain
        rendered = cv2.remap(display_luma, map_x, map_y, cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        if local_angle_model is not None:
            if angle_x is None or angle_y is None:
                raise ValueError("Local-angle response requires horizontal and vertical angle maps.")
            try:
                from .monitor_view_response import apply_local_angle_response
            except ImportError:  # pragma: no cover
                from monitor_view_response import apply_local_angle_response
            rendered = apply_local_angle_response(rendered, angle_x, angle_y,
                                                  local_angle_model)
        rendered = (float(photometric_model.get("blackCode", 0.0)) + rendered * camera_gain)
    else:
        rendered = cv2.remap(source.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        if local_angle_model is not None:
            if angle_x is None or angle_y is None:
                raise ValueError("Local-angle response requires horizontal and vertical angle maps.")
            try:
                from .monitor_view_response import apply_local_angle_response
            except ImportError:  # pragma: no cover
                from monitor_view_response import apply_local_angle_response
            rendered = apply_local_angle_response(rendered, angle_x, angle_y,
                                                  local_angle_model)
    if sigma_px > 0:
        rendered = cv2.GaussianBlur(rendered, (0, 0), sigmaX=float(sigma_px),
                                    sigmaY=float(sigma_px))
    residual_model = (local_angle_model or {}).get("outputCodeSpatialResidual")
    if residual_model is not None:
        try:
            from .monitor_view_response import apply_output_code_spatial_residual
        except ImportError:  # pragma: no cover
            from monitor_view_response import apply_output_code_spatial_residual
        rendered = apply_output_code_spatial_residual(
            rendered, map_x, map_y, angle_x, angle_y, source.shape[1::-1], residual_model)
    return rendered.astype(np.float32)


def decode_yuv420_zlib(path, max_frames=12):
    """Yield at most max_frames evenly spaced Y planes plus timestamp/layout metadata."""
    if isinstance(max_frames,bool) or int(max_frames)!=max_frames or int(max_frames)<=0:
        raise ValueError("max_frames must be a positive integer.")
    max_frames=int(max_frames)
    raw = zlib.decompress(Path(path).read_bytes())
    if len(raw) < 12:
        raise ValueError("YUV stream is shorter than its header.")
    magic, width, height = struct.unpack_from(">III", raw, 0)
    if magic != 0x59555631:
        raise ValueError("Bad YUV1 magic.")
    if not (0 < width <= 8192 and 0 < height <= 8192):
        raise ValueError(f"Invalid YUV dimensions {width}x{height}.")
    frames, offset, previous_timestamp = [], 12, -1
    while offset < len(raw):
        if len(raw)-offset < 12:
            raise ValueError("Truncated YUV frame header.")
        timestamp, planes = struct.unpack_from(">QI", raw, offset)
        offset += 12
        if timestamp <= previous_timestamp:
            raise ValueError("YUV sensor timestamps are not strictly increasing.")
        previous_timestamp = timestamp
        if planes != 3:
            raise ValueError(f"Expected 3 YUV_420_888 planes, found {planes}.")
        y_plane = None
        descriptors = []
        for plane_index in range(planes):
            if len(raw)-offset < 12:
                raise ValueError("Truncated YUV plane header.")
            row_stride, pixel_stride, size = struct.unpack_from(">III", raw, offset)
            offset += 12
            if row_stride <= 0 or pixel_stride <= 0 or size <= 0 or size > len(raw)-offset:
                raise ValueError("Invalid YUV plane strides or byte length.")
            data = memoryview(raw)[offset:offset+size]
            offset += size
            plane_width=width if plane_index==0 else (width+1)//2
            plane_height=height if plane_index==0 else (height+1)//2
            required_row_bytes=(plane_width-1)*pixel_stride+1
            required_bytes=(plane_height-1)*row_stride+required_row_bytes
            if row_stride<required_row_bytes or size<required_bytes:
                label="Luma" if plane_index==0 else f"Chroma plane {plane_index}"
                raise ValueError(f"{label} buffer does not cover its declared dimensions and strides.")
            samples=np.ndarray((plane_height,plane_width),dtype=np.uint8,buffer=data,
                               strides=(row_stride,pixel_stride)).copy()
            descriptors.append({"rowStride":row_stride,"pixelStride":pixel_stride,"byteLength":size,
                                "data":data.tobytes(),"samples":samples})
            if plane_index==0:
                y_plane=samples
        frames.append({"timestampNs":int(timestamp), "y":y_plane, "planes":descriptors})
    if not frames:
        raise ValueError("YUV stream contains no frames.")
    indices = np.unique(np.linspace(0, len(frames)-1, min(max_frames, len(frames))).round().astype(int))
    return {"width":width, "height":height, "frameCount":len(frames),
            "frames": [frames[int(index)] for index in indices]}


def decode_video_luma(path, max_frames=12):
    """Decode representative luma frames from the recorded production video path."""
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f"Could not open video capture {path}.")
    try:
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if width <= 0 or height <= 0 or count <= 0:
            raise ValueError("Video decoder did not report valid dimensions and frame count.")
        indices = np.unique(np.linspace(0, count-1, min(max_frames, count)).round().astype(int))
        frames = []
        for index in indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(index))
            ok, bgr = capture.read()
            if not ok:
                continue
            y = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            frames.append({"timestampNs":int(round(index*1e9/max(capture.get(cv2.CAP_PROP_FPS), 1))),
                           "y":y, "frameIndex":int(index)})
        if not frames:
            raise ValueError("Video contains no decodable frames.")
        return {"width":width, "height":height, "frameCount":count, "frames":frames}
    finally:
        capture.release()


def _ray_maps(view, camera_matrix, distortion, display, size, include_pose=False):
    """Map camera pixels to the curved/flat monitor using saved PnP correspondences."""
    width, height = map(int, size)
    object_points = np.asarray(view["object"], np.float32).reshape(-1, 3)
    image_points = np.asarray(view["image"], np.float32).reshape(-1, 2)
    ok, rvec, tvec = cv2.solvePnP(object_points, image_points, camera_matrix, distortion,
                                  flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError("Could not recover camera pose from saved marker corners.")
    rmat = cv2.Rodrigues(rvec)[0]
    h, w = height, width
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    pixels = np.column_stack((xx.ravel(), yy.ravel())).reshape(-1, 1, 2)
    normalized = cv2.undistortPoints(pixels, camera_matrix, distortion).reshape(-1, 2)
    rays_camera = np.column_stack((normalized, np.ones(len(normalized))))
    rays_object = rays_camera @ rmat
    origin = (-rmat.T @ np.asarray(tvec, dtype=np.float64).reshape(3))
    direction = rays_object
    radius = float(display.get("radiusMm", 0) or 0)
    if radius > 0:
        # The display cylinder axis is Y and its circle center is (0,0,-R).
        a = direction[:, 0]**2 + direction[:, 2]**2
        b = 2*(origin[0]*direction[:, 0] + (origin[2]+radius)*direction[:, 2])
        c = origin[0]**2 + (origin[2]+radius)**2 - radius**2
        disc = b*b-4*a*c
        root = np.sqrt(np.maximum(disc, 0))
        t1, t2 = (-b-root)/(2*a), (-b+root)/(2*a)
        t = np.where((t1 > 0) & (disc >= 0), t1, t2)
        valid = (disc >= 0) & (t > 0)
        hit = origin + direction*t[:, None]
        screen_x = radius*np.arctan2(hit[:, 0], hit[:, 2]+radius)
        screen_y = hit[:, 1]
    else:
        denom = direction[:, 2]
        t = np.divide(-origin[2], denom, out=np.full_like(denom, -1.), where=np.abs(denom)>1e-10)
        valid = t > 0
        hit = origin + direction*t[:, None]
        screen_x, screen_y = hit[:, 0], hit[:, 1]
    mm = np.asarray(display["mm"], dtype=np.float64)
    display_w, display_h = map(int, display["geometry"][:2])
    map_x = ((screen_x/mm[0]+.5)*display_w-.5).reshape(h, w).astype(np.float32)
    # surface_points stores screen Y in the same down-positive convention as
    # display/image pixels; invert that mapping with the matching sign.
    map_y = ((screen_y/mm[1]+.5)*display_h-.5).reshape(h, w).astype(np.float32)
    valid = valid.reshape(h, w)
    valid &= (map_x >= 0) & (map_x < display_w-1) & (map_y >= 0) & (map_y < display_h-1)
    if include_pose:
        return map_x, map_y, valid, rvec.reshape(3), np.asarray(tvec).reshape(3)
    return map_x, map_y, valid


def _slanted_edge_profile_mtf(distance_px, intensity, oversampling=8, minimum_samples=200):
    """Estimate normalized oversampled ESF/LSF/MTF from camera-pixel distances."""
    distance=np.asarray(distance_px,dtype=np.float64).ravel()
    intensity=np.asarray(intensity,dtype=np.float64).ravel()
    good=np.isfinite(distance)&np.isfinite(intensity)&(np.abs(distance)<8.)
    distance,intensity=distance[good],intensity[good]
    if len(distance)<minimum_samples:
        return {"status":"unavailable","reason":"Too few valid edge samples.","samples":int(len(distance))}
    phase=((distance+.5)%1.)
    phase_coverage=int(np.count_nonzero(np.histogram(phase,bins=oversampling,range=(0,1))[0]))/oversampling
    if phase_coverage<.5:
        return {"status":"unavailable","reason":"Edge slant provides insufficient subpixel-phase coverage.",
                "samples":int(len(distance)),"subpixelPhaseCoverage":float(phase_coverage)}
    step=1./oversampling
    edges=np.arange(-8.,8.+step,step)
    bin_id=np.floor((distance+8.)/step).astype(np.int32)
    bin_id=np.clip(bin_id,0,len(edges)-2)
    counts=np.bincount(bin_id,minlength=len(edges)-1)
    sums=np.bincount(bin_id,weights=intensity,minlength=len(edges)-1)
    centers=(edges[:-1]+edges[1:])/2
    populated=counts>0
    if np.count_nonzero(populated)<int(.65*len(centers)):
        return {"status":"unavailable","reason":"Insufficient oversampled edge-distance coverage.",
                "samples":int(len(distance)),"subpixelPhaseCoverage":phase_coverage}
    esf=np.interp(centers,centers[populated],sums[populated]/counts[populated])
    left=intensity[distance<-5.]
    right=intensity[distance>5.]
    if min(len(left),len(right))<20:
        return {"status":"unavailable","reason":"Both edge plateaus are not sufficiently sampled.",
                "samples":int(len(distance)),"subpixelPhaseCoverage":phase_coverage}
    low,high=float(np.median(left)),float(np.median(right))
    contrast=high-low
    if abs(contrast)<8.:
        return {"status":"unavailable","reason":"Edge contrast is too small after decoding.",
                "samples":int(len(distance)),"subpixelPhaseCoverage":phase_coverage}
    normalized=(esf-low)/contrast
    # A short smoothing kernel limits derivative noise without changing edge position.
    normalized=cv2.GaussianBlur(normalized.astype(np.float32).reshape(1,-1),(0,0),.55).ravel().astype(np.float64)
    lsf=np.gradient(normalized,step)
    window=np.ones_like(lsf)
    taper=max(2,int(round(.12*len(window))))
    ramp=.5-.5*np.cos(np.linspace(0,np.pi,taper))
    window[:taper]=ramp
    window[-taper:]=ramp[::-1]
    spectrum=np.abs(np.fft.rfft(lsf*window))
    if spectrum[0]<=1e-10:
        return {"status":"unavailable","reason":"Edge-spread derivative has no stable DC component.",
                "samples":int(len(distance)),"subpixelPhaseCoverage":phase_coverage}
    mtf=spectrum/spectrum[0]
    frequency=np.fft.rfftfreq(len(lsf),d=step)
    def crossing(value):
        below=np.flatnonzero(mtf<=value)
        if not len(below): return None
        index=int(below[0])
        if index==0:return float(frequency[0])
        x0,x1=frequency[index-1:index+1]
        y0,y1=mtf[index-1:index+1]
        if abs(y1-y0)<1e-12:return float(x1)
        return float(x0+(value-y0)*(x1-x0)/(y1-y0))
    support=(centers>=-3.)&(centers<=3.)
    valid_support=np.count_nonzero(populated&support)/max(np.count_nonzero(support),1)
    return {"status":"estimated","samples":int(len(distance)),"oversampling":oversampling,
            "subpixelPhaseCoverage":float(phase_coverage),"centralBinCoverage":float(valid_support),
            "edgeContrastCode":float(abs(contrast)),"mtf50CyclesPerPixel":crossing(.5),
            "mtf10CyclesPerPixel":crossing(.1),"overshootFraction":float(max(0.,-np.min(normalized),np.max(normalized)-1.)),
            "frequencyCyclesPerPixel":frequency.tolist(),"mtf":mtf.tolist(),
            "esfDistancePx":centers.tolist(),"normalizedEsf":normalized.tolist(),
            "method":"bin edge samples by local signed camera-pixel distance, interpolate empty bins, differentiate normalized ESF, window LSF tails and normalize Fourier magnitude at zero frequency"}


def _oriented_edge_specs(width,height):
    columns,rows=4,3
    tile_w,tile_h=width//columns,height//rows
    specs=[]
    for index in range(columns*rows):
        row,column=divmod(index,columns)
        x0,y0=column*tile_w,row*tile_h
        x1=width if column==columns-1 else (column+1)*tile_w
        y1=height if row==rows-1 else (row+1)*tile_h
        direction=index%3
        if direction==0:
            point=np.asarray([x0+tile_w/2.,y0],dtype=np.float64)
            tangent=np.asarray([0.,1.])
            normal=np.asarray([1.,0.])
            name="vertical"
        elif direction==1:
            point=np.asarray([x0,y0+tile_h/2.],dtype=np.float64)
            tangent=np.asarray([1.,0.])
            normal=np.asarray([0.,1.])
            name="horizontal"
        else:
            point=np.asarray([x0+tile_w/2.,y0],dtype=np.float64)
            tangent=np.asarray([tile_w/2.,tile_h],dtype=np.float64)
            tangent/=np.linalg.norm(tangent)
            normal=np.asarray([-tangent[1],tangent[0]])
            name="diagonal"
        length=(tile_h if direction==0 else tile_w if direction==1 else
                np.linalg.norm(np.asarray([x1-(x0+tile_w/2.),y1-y0],dtype=np.float64)))
        specs.append({"index":index,"orientation":name,"point":point,"tangent":tangent,
                      "normal":normal,"length":float(length),"tileBoundsPx":[x0,y0,x1,y1]})
    return specs


def _projected_edge_samples(spec,map_x,map_y,valid):
    point,tangent,normal=spec["point"],spec["tangent"],spec["normal"]
    signed_screen=(map_x-point[0])*normal[0]+(map_y-point[1])*normal[1]
    along=(map_x-point[0])*tangent[0]+(map_y-point[1])*tangent[1]
    deriv_u=cv2.Sobel(signed_screen,cv2.CV_32F,1,0,ksize=3,scale=1/8)
    deriv_v=cv2.Sobel(signed_screen,cv2.CV_32F,0,1,ksize=3,scale=1/8)
    pixels_per_camera_pixel=np.hypot(deriv_u,deriv_v)
    distance=np.divide(signed_screen,pixels_per_camera_pixel,
                       out=np.full_like(signed_screen,np.nan,dtype=np.float32),
                       where=pixels_per_camera_pixel>1e-5)
    x0,y0,x1,y1=spec["tileBoundsPx"]
    padding=max(8.,.06*spec["length"])
    in_tile=(map_x>=x0+padding)&(map_x<x1-padding)&(map_y>=y0+padding)&(map_y<y1-padding)
    selected=valid&in_tile&(along>=padding)&(along<=spec["length"]-padding)&(np.abs(distance)<8.)
    return distance[selected].astype(np.float64),selected


def estimate_oriented_edge_mtf(views,camera_solution,display):
    """Fit per-edge MTF from saved multilevel edge-chart production clips."""
    if not camera_solution or "cameraMatrix" not in camera_solution:
        return {"status":"unavailable","reason":"No fitted 720p240 camera model."}
    matrix=np.asarray(camera_solution["cameraMatrix"],dtype=np.float64)
    distortion=np.asarray(camera_solution["distortionOpenCV"],dtype=np.float64)
    by_pose={}
    capture_errors=[]
    for view,capture,path,capture_profile in _sequence_records(views):
        if not capture_profile.startswith("high-speed-h264|") or not capture.get("target","").startswith("oriented-edges"):
            continue
        target_path=Path(capture.get("targetPath", ""))
        target=cv2.imread(str(target_path),cv2.IMREAD_GRAYSCALE) if target_path.is_file() else None
        if target is None:
            capture_errors.append({"pose":int(view.get("pose",-1)),"path":str(path),"reason":"Saved oriented-edge target is missing or undecodable."})
            continue
        try:
            decoded=decode_video_luma(path,max_frames=8)
            if target.shape!=(int(display["geometry"][1]),int(display["geometry"][0])):
                raise ValueError("Oriented-edge target dimensions do not match the saved display geometry.")
            mx,my,valid=_ray_maps(view,matrix,distortion,display,(decoded["width"],decoded["height"]))
        except (ValueError,OSError,KeyError,cv2.error) as error:
            capture_errors.append({"pose":int(view.get("pose",-1)),"path":str(path),"reason":str(error)})
            continue
        observed_frames=[frame["y"].astype(np.float32) for frame in decoded["frames"]]
        median_image=np.median(np.stack(observed_frames),axis=0).astype(np.float32)
        edge_results=[]
        for spec in _oriented_edge_specs(target.shape[1],target.shape[0]):
            try:
                distance,selected=_projected_edge_samples(spec,mx,my,valid)
                if len(distance)<200:
                    edge_results.append({"edgeIndex":spec["index"],"orientation":spec["orientation"],
                                         "status":"unavailable","reason":"Too few mapped pixels near this edge."})
                    continue
                temporal=_slanted_edge_profile_mtf(distance,median_image[selected])
                per_frame=[_slanted_edge_profile_mtf(distance,frame[selected]) for frame in observed_frames]
                scored=[item["mtf50CyclesPerPixel"] for item in per_frame
                        if item.get("status")=="estimated" and item.get("mtf50CyclesPerPixel") is not None]
                edge_results.append({"edgeIndex":spec["index"],"orientation":spec["orientation"],
                                     "status":temporal.get("status","unavailable"),
                                     "temporalMedian":temporal,
                                     "individualFrameMtf50P10P90CyclesPerPixel":np.quantile(scored,[.1,.9]).tolist() if scored else None,
                                     "individualFrameCount":len(scored)})
            except (ValueError,cv2.error,FloatingPointError) as error:
                edge_results.append({"edgeIndex":spec["index"],"orientation":spec["orientation"],
                                     "status":"unavailable","reason":str(error)})
        good=[edge["temporalMedian"] for edge in edge_results
              if edge.get("temporalMedian",{}).get("status")=="estimated"
              and edge["temporalMedian"].get("mtf50CyclesPerPixel") is not None]
        by_pose.setdefault(int(view["pose"]),[]).append({"target":capture.get("target"),
            "path":str(path),"sourceDatasetId":_source_dataset_id(path),
            "decodedFrames":len(observed_frames),"edges":edge_results,
            "medianMtf50CyclesPerPixel":float(np.median([edge["mtf50CyclesPerPixel"] for edge in good])) if good else None,
            "successfulEdges":len(good)})
    pose_results=[]
    for pose,captures in sorted(by_pose.items()):
        values=[capture["medianMtf50CyclesPerPixel"] for capture in captures
                if capture["medianMtf50CyclesPerPixel"] is not None]
        if values:
            pose_results.append({"pose":pose,"medianMtf50CyclesPerPixel":float(np.median(values)),
                                 "captures":len(values),"successfulEdges":int(sum(
                                     capture["successfulEdges"] for capture in captures))})
    pose_values=np.asarray([item["medianMtf50CyclesPerPixel"] for item in pose_results],dtype=np.float64)
    if not len(pose_values):
        return {"status":"unavailable","reason":"No oriented-edge clips yielded a supported oversampled edge profile.",
                "captureErrors":capture_errors,"coordinateDomain":"undistorted 720p240 image pixels"}
    source_paths=sorted({capture["path"] for items in by_pose.values() for capture in items})
    source_dataset_ids=sorted({capture["sourceDatasetId"] for items in by_pose.values() for capture in items})
    interval=None
    if len(pose_values)>=3:
        rng=np.random.default_rng(20261202)
        bootstrap=np.median(rng.choice(pose_values,(4000,len(pose_values)),replace=True),axis=1)
        interval=np.quantile(bootstrap,[.025,.975]).tolist()
    status="estimated" if len(pose_values)>=3 and camera_solution.get("meetsTarget") else "provisional"
    return {"status":status,"model":"slanted-edge-oversampled-esf-lsf-mtf",
            "units":{"frequency":"cycles per undistorted output pixel","intensity":"normalized decoded luma code"},
            "scope":"effective display-to-H.264 capture-chain spatial response; not camera-only optical MTF",
            "coordinateDomain":"undistorted 720p240 image pixels; local scale derived from curved/flat monitor ray map",
            "intensityDomain":"decoded 8-bit luma code normalized between local edge plateaus; not relative linear light",
            "captureMode":"1280x720-constrained-high-speed-240fps H.264",
            "views":len(pose_results),"sourceCaptures":int(sum(len(items) for items in by_pose.values())),
            "sourceClipCount":len(source_paths),"sourceClipPaths":source_paths,
            "sourceDatasetIds":source_dataset_ids,
            "sourceFrames":int(sum(capture["decodedFrames"] for items in by_pose.values() for capture in items)),
            "medianMtf50CyclesPerPixel":float(np.median(pose_values)),
            "medianMtf50PoseBootstrap95PercentInterval":interval,
            "poseResults":pose_results,"captures":[capture for items in by_pose.values() for capture in items],
            "captureErrors":capture_errors,
            "limitations":["Geometry validity remains conditional on the fitted 720p240 model and monitor surface calibration.",
                           "The effective response includes display pixel structure, display blur, camera sampling, ISP and H.264 encoding.",
                           "Frame-level results use sampled decoded frames and do not establish temporal stationarity.",
                           "The ESF is in recorded luma-code units; no inverse camera response is applied."]}


def _sequence_records(views):
    for view in views:
        for capture in view.get("photometricCaptures") or []:
            target_name = capture.get("target", "")
            if not target_name.startswith(("flat-", "oriented-edges")):
                continue
            video_path = capture.get("videoPath")
            is_high_speed = capture.get("captureMode") == "constrained-high-speed-240fps"
            if is_high_speed and video_path and Path(video_path).is_file():
                yield view, capture, Path(video_path), _processing_profile_id("high-speed-h264",capture)
            yuv_path = capture.get("losslessYuvPath")
            if yuv_path and Path(yuv_path).is_file():
                profile = "lossless-yuv420-diagnostic" if is_high_speed else "legacy-yuv420"
                profile = _processing_profile_id(profile,capture,diagnostic=is_high_speed)
                yield view, capture, Path(yuv_path), profile


def _applied_profile_fields(capture,diagnostic=False):
    settings=(capture.get("diagnosticProfile") if diagnostic else capture.get("profile")) or {}
    exposure=settings.get("exposureTimeNs")
    iso=settings.get("iso")
    focus=settings.get("focusDistanceDiopters")
    return {"exposureTimeNs":int(exposure) if exposure is not None else None,
            "iso":int(iso) if iso is not None else None,
            "focusDistanceDiopters":round(float(focus),4) if focus is not None else None,
            "cropRegion":settings.get("cropRegion"),
            "videoStabilizationMode":settings.get("videoStabilizationMode"),
            "opticalStabilizationMode":settings.get("opticalStabilizationMode"),
            "distortionCorrectionMode":settings.get("distortionCorrectionMode"),
            "rotateAndCrop":settings.get("rotateAndCrop")}


def _processing_profile_id(processing_profile,capture,diagnostic=False):
    return processing_profile+"|"+json.dumps(_applied_profile_fields(capture,diagnostic),sort_keys=True,separators=(",",":"))


def _flat_observations(views, camera_solution, display, requested_profile=None):
    if not camera_solution or "cameraMatrix" not in camera_solution:
        raise ValueError("No solved 720p240 intrinsics are available.")
    k = np.asarray(camera_solution["cameraMatrix"], np.float64)
    d = np.asarray(camera_solution["distortionOpenCV"], np.float64)
    records, failures = [], []
    ray_cache = {}
    for view, capture, path, capture_profile in _sequence_records(views):
        if requested_profile is not None and capture_profile != requested_profile:
            continue
        name = capture.get("target", "")
        if not name.startswith("flat-"):
            continue
        try:
            level = int(name.split("-", 1)[1])
            decoded = (decode_video_luma(path, max_frames=8) if capture_profile.startswith("high-speed-h264|")
                       else decode_yuv420_zlib(path, max_frames=8))
            if decoded["width"] != 1280 or decoded["height"] != 720:
                raise ValueError(f"YUV dimensions {decoded['width']}x{decoded['height']} are not 1280x720.")
            pose = int(view["pose"])
            if pose not in ray_cache:
                ray_cache[pose] = _ray_maps(view, k, d, display,
                                            (decoded["width"], decoded["height"]),
                                            include_pose=True)
            mx, my, valid, rvec, tvec = ray_cache[pose]
            h, w = decoded["height"], decoded["width"]
            # Keep camera and monitor coordinates paired while limiting solve size.
            step = 16
            yy, xx = np.mgrid[0:h:step, 0:w:step]
            use = valid[::step, ::step]
            sx = mx[::step, ::step][use]
            sy = my[::step, ::step][use]
            cx, cy = xx[use], yy[use]
            if len(sx) < 500:
                raise ValueError("Fewer than 500 valid screen-to-camera samples.")
            try:
                from .monitor_view_response import local_surface_view_angles
            except ImportError:  # pragma: no cover
                from monitor_view_response import local_surface_view_angles
            angle_x, angle_y, angle_valid = local_surface_view_angles(
                sx, sy, rvec, tvec, display["geometry"][:2], display["mm"],
                float(display.get("radiusMm", 0) or 0))
            if not np.all(angle_valid):
                raise ValueError("Local viewing-angle map contains invalid monitor coordinates.")
            sbin = np.minimum(63, np.maximum(0, (sx/float(display["geometry"][0])*64).astype(int)))
            sbiny = np.minimum(35, np.maximum(0, (sy/float(display["geometry"][1])*36).astype(int)))
            cbinx = np.minimum(63, (cx*64//w).astype(int))
            cbiny = np.minimum(35, (cy*36//h).astype(int))
            sindex = sbiny*64+sbin
            cindex = cbiny*64+cbinx
            frames = decoded["frames"]
            # Subsample repeated frames deterministically to bound memory and temporal weighting.
            repeat_index=int(capture.get("repeatIndex",1))
            for frame in frames:
                y = frame["y"][::step, ::step][use].astype(np.float32)
                records.append({"level":level, "y":y, "screenBin":sindex,
                                "cameraBin":cindex, "pose":pose,
                                "angleX":angle_x.astype(np.float32),
                                "angleY":angle_y.astype(np.float32),
                                "timestampNs":frame["timestampNs"],
                                "capture":f"{name}-repeat-{repeat_index:02d}",
                                "sourceClipPath":str(path),"sourceDatasetId":_source_dataset_id(path)})
        except (ValueError, OSError, zlib.error, KeyError, cv2.error) as error:
            failures.append({"pose":int(view.get("pose", -1)), "target":name,
                             "path":str(path), "reason":str(error)})
    return records, failures, ray_cache


def _shading_overlap_diagnostics(records):
    """Measure screen/sensor map overlap without treating smoothness as data."""
    n_screen=n_camera=64*36
    pose_values=[]
    pair_parts=[]
    for record in records:
        screen=np.asarray(record["screenBin"],dtype=np.int32).ravel()
        camera=np.asarray(record["cameraBin"],dtype=np.int32).ravel()
        if len(screen)!=len(camera):
            continue
        pose=int(record["pose"])
        valid=(screen>=0)&(screen<n_screen)&(camera>=0)&(camera<n_camera)
        if np.any(valid):
            pose_values.append(pose)
            repeated=np.full(int(valid.sum()),pose,dtype=np.int32)
            pair_parts.append(np.unique(np.column_stack((screen[valid],camera[valid],repeated)),axis=0))
    if not pair_parts:
        return {"status":"unavailable","reason":"No valid screen-to-camera bin pairs were observed."}
    pairs=np.unique(np.vstack(pair_parts),axis=0)
    poses=sorted(set(map(int,pose_values)))
    # Treat occupied screen and camera bins as the vertices of a bipartite graph.
    # More than one component leaves an independent additive map ambiguity per component.
    parent=np.arange(n_screen+n_camera,dtype=np.int32)
    def find(node):
        while parent[node]!=node:
            parent[node]=parent[parent[node]]
            node=int(parent[node])
        return node
    def union(a,b):
        ra,rb=find(int(a)),find(int(b))
        if ra!=rb: parent[rb]=ra
    for screen,camera in np.unique(pairs[:,:2],axis=0):
        union(screen,n_screen+camera)
    screen_neighbors=np.bincount(pairs[:,0],minlength=n_screen)
    camera_neighbors=np.bincount(pairs[:,1],minlength=n_camera)
    screen_pose=np.unique(pairs[:,[0,2]],axis=0)
    camera_pose=np.unique(pairs[:,[1,2]],axis=0)
    screen_pose_count=np.bincount(screen_pose[:,0],minlength=n_screen)
    camera_pose_count=np.bincount(camera_pose[:,0],minlength=n_camera)
    screen_cross=(screen_pose_count>=2)&(screen_neighbors>=2)
    camera_cross=(camera_pose_count>=2)&(camera_neighbors>=2)
    occupied_screen=np.flatnonzero(screen_neighbors)
    occupied_camera=np.flatnonzero(camera_neighbors)
    active=np.concatenate((occupied_screen,n_screen+occupied_camera))
    components=len({find(node) for node in active})
    graph_connected=bool(len(active) and components==1)
    candidate=(len(poses)>=2 and bool(np.any(screen_cross)) and bool(np.any(camera_cross)) and graph_connected)
    screen_coverage=float(len(occupied_screen)/n_screen)
    camera_coverage=float(len(occupied_camera)/n_camera)
    coverage_adequate=screen_coverage>=.6 and camera_coverage>=.6
    if len(poses)<2:
        status="not-identifiable-one-pose"
    elif candidate:
        status="overlap-supports-candidate-decomposition"
    else:
        status="insufficient-or-disconnected-overlap"
    return {"status":status,"physicalPoseCount":len(poses),"uniqueScreenCameraPosePairs":int(len(pairs)),
            "occupiedScreenBins":int(len(occupied_screen)),"occupiedCameraBins":int(len(occupied_camera)),
            "screenMapCoverageFraction":screen_coverage,"cameraMapCoverageFraction":camera_coverage,
            "estimatedStatusCoverageThresholdFraction":.6,"mapCoverageAdequate":bool(coverage_adequate),
            "screenBinsObservedAtMultiplePoses":int(np.count_nonzero(screen_pose_count>=2)),
            "cameraBinsObservedAtMultiplePoses":int(np.count_nonzero(camera_pose_count>=2)),
            "screenBinsMappingToMultipleCameraBinsAcrossObservedPoses":int(np.count_nonzero(screen_cross)),
            "cameraBinsMappingToMultipleScreenBinsAcrossObservedPoses":int(np.count_nonzero(camera_cross)),
            "activeBipartiteGraphComponents":int(components),"activeBipartiteGraphConnected":graph_connected,
            "separationCandidate":bool(candidate),
            "interpretation":"A connected cross-pose overlap graph is necessary evidence for a screen/camera decomposition; it does not prove the physical maps are uniquely recoverable. Smoothness regularization is not counted as observational overlap."}


def _shading_prediction_error(records, model):
    black=float(model["blackCode"])
    screen=np.asarray(model["screenMap"],dtype=np.float64).ravel()
    camera=np.asarray(model["cameraMap"],dtype=np.float64).ravel()
    response=model["response"]
    errors=[]
    for record in records:
        level=int(record["level"])
        level_response=float(response.get(level,response.get(str(level),0.)))
        observed=np.asarray(record["y"],dtype=np.float64)
        screen_bin=np.asarray(record["screenBin"],dtype=np.int32)
        camera_bin=np.asarray(record["cameraBin"],dtype=np.int32)
        valid=(observed>black+1)&(screen_bin>=0)&(screen_bin<len(screen))&(camera_bin>=0)&(camera_bin<len(camera))
        if level_response<=0 or not np.any(valid):
            continue
        predicted=(math.log(level_response)+np.log(screen[screen_bin[valid]])+
                   np.log(camera[camera_bin[valid]]))
        errors.extend((np.log(observed[valid]-black)-predicted).tolist())
    if not errors:
        return {"samples":0,"logLumaRms":None,"logLumaBias":None}
    values=np.asarray(errors,dtype=np.float64)
    return {"samples":int(len(values)),"logLumaRms":float(np.sqrt(np.mean(values*values))),
            "logLumaBias":float(np.mean(values)),"p95AbsLogLuma":float(np.quantile(np.abs(values),.95))}


def _validate_shading_by_pose(records, black_candidates=(0.,8.,16.,24.,32.), iteration_limit=70):
    poses=sorted({int(record["pose"]) for record in records})
    if len(poses)<3:
        return {"status":"unavailable","reason":"At least three physical poses are required for held-out shading validation.",
                "poses":[]}
    folds=[]
    for held_pose in poses:
        training=[record for record in records if int(record["pose"])!=held_pose]
        held=[record for record in records if int(record["pose"])==held_pose]
        candidates=[]
        for black in black_candidates:
            try:
                model=_fit_shading(training,black,iteration_limit=iteration_limit)
            except (ValueError,np.linalg.LinAlgError):
                continue
            candidates.append((model["logResidualRms"],black,model))
        if not candidates:
            folds.append({"heldOutPose":held_pose,"status":"unavailable",
                          "reason":"Could not fit shading maps on the remaining poses."})
            continue
        _,selected_black,model=min(candidates,key=lambda item:item[0])
        score=_shading_prediction_error(held,model)
        folds.append({"heldOutPose":held_pose,"status":"scored" if score["samples"] else "unavailable",
                      "selectedBlackCodeFromTraining":float(selected_black),"trainLogLumaRms":float(model["logResidualRms"]),
                      "heldOut":score})
    scored=[fold for fold in folds if fold.get("heldOut",{}).get("samples",0)>0]
    total=sum(fold["heldOut"]["samples"] for fold in scored)
    if not total:
        return {"status":"unavailable","reason":"No held-out poses could be scored.","poses":folds}
    pooled_squared=sum(fold["heldOut"]["logLumaRms"]**2*fold["heldOut"]["samples"] for fold in scored)
    pooled_bias=sum(fold["heldOut"]["logLumaBias"]*fold["heldOut"]["samples"] for fold in scored)/total
    all_scored=len(scored)==len(poses)
    return {"status":"estimated" if all_scored else "provisional","split":"leave-one-physical-pose-out",
            "poseCount":len(poses),"scoredPoseCount":len(scored),"samples":int(total),
            "pooledLogLumaRms":float(np.sqrt(pooled_squared/total)),"pooledLogLumaBias":float(pooled_bias),
            "poseResults":folds,
            "reason":None if all_scored else "One or more physical poses lacked enough supported held-out samples.",
            "limitation":"Black level and maps are selected using training poses only; interval uncertainty is not yet bootstrapped by pose."}


def _fit_shading(records, black, iteration_limit=180, black_level=0):
    from scipy.sparse import coo_matrix, vstack
    from scipy.sparse.linalg import lsqr
    # Black fields are an additive anchor and are handled by local-angle
    # response fitting; they are not a positive multiplicative gray level.
    black_level = int(black_level)
    levels = sorted({int(record["level"]) for record in records
                     if int(record["level"]) > black_level})
    if len(levels) < 4:
        raise ValueError("At least four distinct full-field levels are required.")
    n_screen, n_camera, n_levels = 64*36, 64*36, len(levels)
    level_index = {level:index for index, level in enumerate(levels)}
    n_params = n_levels+n_screen+n_camera
    row_parts, col_parts, target_parts = [], [], []
    obs_row = 0
    for record in records:
        if int(record["level"]) <= black_level:
            continue
        y = record["y"]
        keep = y > black+1
        y = y[keep]
        si, ci = record["screenBin"][keep], record["cameraBin"][keep]
        n = len(y)
        row_parts.append(np.repeat(np.arange(obs_row, obs_row+n, dtype=np.int32), 3))
        col_parts.append(np.column_stack((np.full(n, level_index[record["level"]], np.int32),
                                          n_levels+si, n_levels+n_screen+ci)).ravel())
        target_parts.append(np.log(y-black))
        obs_row += n
    if obs_row < 5000:
        raise ValueError(f"Only {obs_row} usable flat-field samples; need at least 5000.")
    rows = np.concatenate(row_parts)
    cols = np.concatenate(col_parts)
    b = np.concatenate(target_parts).astype(np.float64,copy=False)
    a = coo_matrix((np.ones(len(rows),np.float64), (rows, cols)), shape=(obs_row, n_params)).tocsr()
    # Smooth each map with a weak Laplacian penalty; fix map scale with zero-mean constraints.
    reg_rows, reg_cols, reg_vals = [], [], []
    rr = 0
    for offset in (n_levels, n_levels+n_screen):
        for y in range(36):
            for x in range(64):
                idx = offset+y*64+x
                neighbors = ([idx-1, idx+1] if 0 < x < 63 else
                             ([idx+1] if x == 0 else [idx-1]))
                neighbors += ([idx-64, idx+64] if 0 < y < 35 else
                              ([idx+64] if y == 0 else [idx-64]))
                reg_rows.extend([rr]*(len(neighbors)+1))
                reg_cols.extend([idx]+neighbors)
                reg_vals.extend([float(len(neighbors))]+[-1.]*len(neighbors))
                rr += 1
    smooth = coo_matrix((reg_vals,(reg_rows,reg_cols)),shape=(rr,n_params)).tocsr()
    # Gentle smoothness: residual equation rows are in log-code units.
    a = vstack((a, smooth*0.08), format="csr")
    b = np.concatenate((b, np.zeros(rr)))
    # Normalize screen and camera maps by mean log gain so level response carries the global scale.
    constraints = []
    for offset in (n_levels, n_levels+n_screen):
        indices = np.arange(offset, offset+n_screen)
        constraints.append(coo_matrix((np.ones(n_screen)/math.sqrt(n_screen),
                                       (np.zeros(n_screen), indices)), shape=(1,n_params)))
    a = vstack((a, *constraints), format="csr")
    b = np.concatenate((b, np.zeros(2)))
    fit = lsqr(a, b, atol=2e-5, btol=2e-5, iter_lim=iteration_limit)[0]
    residual = np.asarray(a[:obs_row]@fit-b[:obs_row])
    response = {level:float(np.exp(fit[level_index[level]])) for level in levels}
    screen = np.exp(fit[n_levels:n_levels+n_screen]).reshape(36,64)
    camera = np.exp(fit[n_levels+n_screen:]).reshape(36,64)
    return {"levels":levels, "response":response, "screenMap":screen,
            "cameraMap":camera, "logResidualRms":float(np.sqrt(np.mean(residual**2))),
            "sampleCount":int(obs_row), "blackCode":float(black),
            "blackLevel":black_level,
            "screenGridShape":[36,64], "cameraGridShape":[36,64],
            "screenMapNormalization":"mean(log(map)) = 0",
            "cameraMapNormalization":"mean(log(map)) = 0"}


def fit_shading(views, camera_solution, display, _capture_profile=None):
    profiles = sorted({profile for _,_,_,profile in _sequence_records(views)})
    if _capture_profile is None and len(profiles) > 1:
        return {"status":"separate-profiles", "byProcessingProfile":{
            profile:fit_shading(views,camera_solution,display,profile) for profile in profiles}}
    _capture_profile = _capture_profile or (profiles[0] if profiles else None)
    records, failures, _ = _flat_observations(views, camera_solution, display, _capture_profile)
    if not records:
        return {"status":"unavailable", "reason":"No decodable full-field captures for this processing profile.",
                "captureErrors":failures}
    # Search the additive black level jointly with the multiplicative log maps.
    candidates = (0., 8., 16., 24., 32.)
    best = None
    for black in candidates:
        try:
            fit = _fit_shading(records, black)
        except (ValueError, np.linalg.LinAlgError):
            continue
        score = fit["logResidualRms"]
        if best is None or score < best[0]:
            best = (score, fit)
    if best is None:
        return {"status":"unavailable", "reason":"Could not fit flat-field response and shading maps.",
                "captureErrors":failures}
    result = best[1]
    poses = sorted({int(record["pose"]) for record in records})
    result["screenMap"] = result["screenMap"].tolist()
    result["cameraMap"] = result["cameraMap"].tolist()
    overlap=_shading_overlap_diagnostics(records)
    validation=_validate_shading_by_pose(records)
    is_estimated=bool(validation.get("status")=="estimated" and overlap.get("separationCandidate")
                      and overlap.get("mapCoverageAdequate"))
    result.update({"status":"estimated" if is_estimated else "provisional", "captureProfile":_capture_profile,
                   "model":"additive-black-times-level-response-times-screen-and-camera-shading",
                   "units":"relative multiplicative map; input/output luma code 0-255",
                   "poses":len(poses),
                   "sourceCaptures":len({(int(record["pose"]),record["capture"]) for record in records}),
                   "sourceClipCount":len({record["sourceClipPath"] for record in records}),
                   "sourceClipPaths":sorted({record["sourceClipPath"] for record in records}),
                   "sourceDatasetIds":sorted({record["sourceDatasetId"] for record in records}),
                   "sourceFrames":len(records),
                   "heldOutValidation":validation,
                   "identifiability":overlap,
                   "mapNormalization":"both maps use mean(log(map)) = 0; this fixes global multiplicative gauge only",
                   "captureErrors":failures})
    return result


def _shading_expected_codes(records, model):
    black = float(model["blackCode"])
    black_level = int(model.get("blackLevel", 0))
    screen = np.asarray(model["screenMap"], dtype=np.float64).ravel()
    camera = np.asarray(model["cameraMap"], dtype=np.float64).ravel()
    response = model["response"]
    expected = []
    for record in records:
        n = len(record["y"])
        level = int(record["level"])
        # A black field is the angular black anchor. Its baseline is the fitted
        # additive black code; no arbitrary level-zero multiplicative response
        # is inferred from the log-domain shading fit.
        if level <= black_level:
            expected.append(np.full(n, black, dtype=np.float64))
            continue
        value = float(response.get(level, response.get(str(level), 0.)))
        si = np.asarray(record["screenBin"], dtype=np.int32)
        ci = np.asarray(record["cameraBin"], dtype=np.int32)
        expected.append(black + value * screen[si] * camera[ci])
    return expected


def _shading_signal_and_camera_gain(records, model):
    """Return pre-camera-map display signal and per-sample camera gain."""
    screen = np.asarray(model["screenMap"], dtype=np.float64).ravel()
    camera = np.asarray(model["cameraMap"], dtype=np.float64).ravel()
    response = model["response"]
    black_level = int(model.get("blackLevel", 0))
    signals, camera_gains = [], []
    for record in records:
        level = int(record["level"])
        si = np.asarray(record["screenBin"], dtype=np.int32)
        ci = np.asarray(record["cameraBin"], dtype=np.int32)
        value = 0. if level <= black_level else float(response.get(level,response.get(str(level),0.)))
        signals.append(value*screen[si])
        camera_gains.append(camera[ci])
    return signals, camera_gains


def _fit_angle_and_shading_records(records, iterations=3, iteration_limit=100):
    """Alternate local response before camera shading with shared flat fields."""
    try:
        from .monitor_view_response import (apply_local_angle_response,
                                            fit_local_angle_response as fit_angle,
                                            remove_local_angle_response)
    except ImportError:  # pragma: no cover
        from monitor_view_response import (apply_local_angle_response,
                                           fit_local_angle_response as fit_angle,
                                           remove_local_angle_response)
    black_level = min(int(record["level"]) for record in records)
    black_samples = [np.asarray(record["y"], dtype=np.float64)
                     for record in records if int(record["level"]) == black_level]
    if not black_samples:
        raise ValueError("No black-field samples support the local-angle anchor.")
    black_code = float(np.median(np.concatenate(black_samples)))
    angle_model = None
    shading = _fit_shading(records, black_code, iteration_limit=iteration_limit,
                            black_level=black_level)
    black_fit_rms = float("inf")
    for _ in range(max(1, int(iterations))):
        signals, camera_gains = _shading_signal_and_camera_gain(records, shading)
        expected_parts, observed_parts, ax_parts, ay_parts = [], [], [], []
        for record, signal, camera_gain in zip(records, signals, camera_gains):
            observed = np.asarray(record["y"], dtype=np.float64)
            normalized = (observed-black_code)/camera_gain
            ax = np.asarray(record["angleX"], dtype=np.float64)
            ay = np.asarray(record["angleY"], dtype=np.float64)
            valid = (np.isfinite(normalized) & np.isfinite(signal) &
                     np.isfinite(ax) & np.isfinite(ay) &
                     (observed > 0.) & (observed < 255.) &
                     (signal >= 0.) & (signal < 255.))
            if np.any(valid):
                expected_parts.append(signal[valid]); observed_parts.append(normalized[valid])
                ax_parts.append(ax[valid]); ay_parts.append(ay[valid])
        if not expected_parts:
            raise ValueError("No unclipped black/gray samples support local-angle fitting.")
        expected = np.concatenate(expected_parts)
        observed = np.concatenate(observed_parts)
        ax = np.concatenate(ax_parts); ay = np.concatenate(ay_parts)
        angle_model = fit_angle(expected, observed, ax, ay)

        # Refine the additive camera black anchor after removing the fitted
        # local panel response from each black field sample.
        black_signal_predictions = []
        for record, camera_gain in zip(records, camera_gains):
            if int(record["level"]) != black_level:
                continue
            observed_black = np.asarray(record["y"], dtype=np.float64)
            ax_black = np.asarray(record["angleX"], dtype=np.float32)
            ay_black = np.asarray(record["angleY"], dtype=np.float32)
            black_emission = apply_local_angle_response(
                np.zeros_like(observed_black,dtype=np.float32),ax_black,ay_black,angle_model)
            finite = np.isfinite(observed_black) & np.isfinite(camera_gain)
            black_signal_predictions.append(
                observed_black[finite]-camera_gain[finite]*black_emission[finite])
        if black_signal_predictions:
            black_code = float(np.median(np.concatenate(black_signal_predictions)))

        corrected = []
        for record, camera_gain in zip(records, camera_gains):
            fixed = dict(record)
            normalized = (np.asarray(record["y"],dtype=np.float64)-black_code)/camera_gain
            signal = remove_local_angle_response(
                normalized,record["angleX"],record["angleY"],angle_model)
            fixed["y"] = (black_code+camera_gain*signal).astype(np.float32)
            corrected.append(fixed)
        shading = _fit_shading(corrected,black_code,iteration_limit=iteration_limit,
                                black_level=black_level)

    # Report the black-field fit under the final camera map and fitted response.
    _, camera_gains = _shading_signal_and_camera_gain(records,shading)
    black_values=[]
    for record,camera_gain in zip(records,camera_gains):
        if int(record["level"])!=black_level:
            continue
        observed=np.asarray(record["y"],dtype=np.float64)
        emission=apply_local_angle_response(np.zeros_like(observed,dtype=np.float32),
                                            record["angleX"],record["angleY"],angle_model)
        black_values.extend((observed-(black_code+camera_gain*emission)).tolist())
    black_fit_rms=float(np.sqrt(np.mean(np.square(black_values)))) if black_values else None
    # Keep a separate residual summary for the non-black gray fields.  The
    # public calibration result exports this in ``fitDiagnostics``; computing
    # it here also makes the value describe the final, alternating angle and
    # shading solution rather than an intermediate angle-only least-squares
    # fit.
    predicted = _angle_prediction_codes(records, shading, angle_model)
    contrast_residuals = []
    contrast_sample_count = 0
    for record, prediction in zip(records, predicted):
        if int(record["level"]) == black_level:
            continue
        observed = np.asarray(record["y"], dtype=np.float64)
        prediction = np.asarray(prediction, dtype=np.float64)
        valid = (np.isfinite(observed) & np.isfinite(prediction) &
                 (observed > 0.0) & (observed < 255.0))
        if np.any(valid):
            contrast_residuals.append(observed[valid] - prediction[valid])
            contrast_sample_count += int(valid.sum())
    contrast_fit_rms = (float(np.sqrt(np.mean(np.square(np.concatenate(contrast_residuals)))))
                        if contrast_residuals else None)
    angle_model["blackFieldSampleCount"]=int(sum(len(values) for values in black_samples))
    angle_model["blackFieldInputLevel"]=black_level
    angle_model["blackFieldFitRmsCodes"]=black_fit_rms
    angle_model["contrastFitRmsCodes"]=contrast_fit_rms
    angle_model["contrastSampleCount"]=contrast_sample_count
    angle_model["normalIncidenceBlackCode"]=black_code
    return angle_model,shading


def _angle_prediction_codes(records, shading, angle_model):
    try:
        from .monitor_view_response import apply_local_angle_response
    except ImportError:  # pragma: no cover
        from monitor_view_response import apply_local_angle_response
    signals,camera_gains = _shading_signal_and_camera_gain(records,shading)
    black=float(shading["blackCode"])
    return [black+camera_gain*apply_local_angle_response(
                signal,record["angleX"],record["angleY"],angle_model)
            for record,signal,camera_gain in zip(records,signals,camera_gains)]


def _angle_holdout_summary(records, shading, angle_model=None):
    expected = _shading_expected_codes(records, shading)
    predicted = (expected if angle_model is None else
                 _angle_prediction_codes(records, shading, angle_model))
    residuals = []
    for record, prediction in zip(records, predicted):
        observed = np.asarray(record["y"], dtype=np.float64)
        valid = np.isfinite(observed) & np.isfinite(prediction) & (observed > 0.) & (observed < 255.)
        if np.any(valid):
            residuals.append(observed[valid] - np.asarray(prediction)[valid])
    if not residuals:
        return {"samples":0,"rmsCode":None,"biasCode":None,"p95AbsCode":None}
    values = np.concatenate(residuals)
    return {"samples":int(len(values)),"rmsCode":float(np.sqrt(np.mean(values*values))),
            "biasCode":float(np.mean(values)),"p95AbsCode":float(np.quantile(np.abs(values),.95))}


def _validate_local_angle_by_pose(records, iteration_limit=70):
    poses = sorted({int(record["pose"]) for record in records})
    if len(poses) < 3:
        return {"status":"unavailable",
                "reason":"At least three physical poses are required for held-out local-angle validation.",
                "poses":[]}
    folds = []
    for held_pose in poses:
        training = [record for record in records if int(record["pose"]) != held_pose]
        held = [record for record in records if int(record["pose"]) == held_pose]
        try:
            angle, shading = _fit_angle_and_shading_records(
                training, iterations=2, iteration_limit=iteration_limit)
            baseline = _angle_holdout_summary(held, shading)
            corrected = _angle_holdout_summary(held, shading, angle)
            folds.append({"heldOutPose":held_pose,"status":"scored",
                          "baseline":baseline,"localAngle":corrected,
                          "designConditionNumber":angle["designConditionNumber"]})
        except (ValueError, np.linalg.LinAlgError) as error:
            folds.append({"heldOutPose":held_pose,"status":"unavailable","reason":str(error)})
    scored = [fold for fold in folds if fold.get("status") == "scored" and
              fold["baseline"]["samples"] and fold["localAngle"]["samples"]]
    if not scored:
        return {"status":"unavailable","reason":"No held-out poses could be scored.","poses":folds}
    def pooled(key):
        count = sum(fold[key]["samples"] for fold in scored)
        squared = sum(fold[key]["rmsCode"]**2*fold[key]["samples"] for fold in scored)
        bias = sum(fold[key]["biasCode"]*fold[key]["samples"] for fold in scored)/count
        return {"samples":int(count),"rmsCode":float(np.sqrt(squared/count)),"biasCode":float(bias)}
    baseline, corrected = pooled("baseline"), pooled("localAngle")
    all_scored = len(scored) == len(poses)
    improves = corrected["rmsCode"] < baseline["rmsCode"]
    return {"status":"estimated" if all_scored and improves else "provisional",
            "split":"leave-one-physical-pose-out","poseCount":len(poses),
            "scoredPoseCount":len(scored),"baseline":baseline,"localAngle":corrected,
            "relativeRmsChange":float(corrected["rmsCode"]/baseline["rmsCode"]-1.)
                if baseline["rmsCode"] else None,
            "poses":folds,
            "reason":None if all_scored and improves else
                ("Local-angle response did not improve pooled held-out prediction."
                 if all_scored else "One or more physical-pose folds could not be scored."),
            "limitation":"Validation is conditional on the marker-derived ray map and fixed camera intrinsics."}


def fit_local_angle_response_from_captures(views, camera_solution, display,
                                           _capture_profile=None):
    """Fit anchored local-angle response from captured black and gray fields."""
    profiles = sorted({profile for _,_,_,profile in _sequence_records(views)})
    if _capture_profile is None and len(profiles) > 1:
        by_profile = {profile:fit_local_angle_response_from_captures(
            views,camera_solution,display,profile) for profile in profiles}
        return {"status":"separate-profiles","byProcessingProfile":by_profile}
    profile = _capture_profile or (profiles[0] if profiles else None)
    try:
        records, failures, _ = _flat_observations(views,camera_solution,display,profile)
    except (ValueError,OSError,KeyError,TypeError,cv2.error) as error:
        return {"status":"unavailable","reason":str(error),"captureProfile":profile,
                "captureErrors":[{"reason":str(error)}]}
    if not records:
        return {"status":"unavailable","reason":"No decodable black/gray full-field captures for this processing profile.",
                "captureProfile":profile,"captureErrors":failures}
    levels = sorted({int(record["level"]) for record in records})
    if 0 not in levels or len([level for level in levels if level > 0]) < 4:
        return {"status":"unavailable","reason":"Local-angle fitting needs a black field and at least four gray levels.",
                "captureProfile":profile,"levels":levels,"captureErrors":failures}
    try:
        angle, shading = _fit_angle_and_shading_records(records)
    except (ValueError, np.linalg.LinAlgError) as error:
        return {"status":"unavailable","reason":str(error),"captureProfile":profile,
                "levels":levels,"captureErrors":failures}
    validation = _validate_local_angle_by_pose(records)
    angle["status"] = validation["status"]
    angle.update({"model":"anchored-local-black-shift-and-contrast-gain",
                  "units":{"angle":"radians","blackShift":"luma codes before camera shading",
                           "contrastGainDelta":"dimensionless"},
                  "scope":"local monitor-surface response before camera spatial shading; effective recorded-luma units",
                  "captureProfile":profile,"capturedLevels":levels,
                  "physicalPoseCount":len({int(record["pose"]) for record in records}),
                  "sourceCaptureCount":len({(int(record["pose"]),record["capture"]) for record in records}),
                  "sourceClipCount":len({record["sourceClipPath"] for record in records}),
                  "sourceFrameCount":len(records),
                  "sourceClipPaths":sorted({record["sourceClipPath"] for record in records}),
                  "sourceDatasetIds":sorted({record["sourceDatasetId"] for record in records}),
                  "fitDiagnostics":{"blackFieldFitRmsCodes":angle["blackFieldFitRmsCodes"],
                                    "contrastFitRmsCodes":angle["contrastFitRmsCodes"],
                                    "blackFieldSampleCount":angle["blackFieldSampleCount"],
                                    "designConditionNumber":angle["designConditionNumber"]},
                  "heldOutValidation":validation,
                  "captureErrors":failures,
                  "limitations":["Angle estimates depend on the marker-derived camera pose and monitor surface geometry.",
                                  "Screen and sensor shading are alternating nuisance estimates; correlated residual structure can remain.",
                                  "The model is not a physical panel response estimate unless held-out pose validation succeeds."]})
    shading["screenMap"] = np.asarray(shading["screenMap"]).tolist()
    shading["cameraMap"] = np.asarray(shading["cameraMap"]).tolist()
    return {"localAngleResponseModel":angle,"shadingCalibration":shading}


def _fit_ggd_cells(features, residuals, minimum=500, quantization_step=None):
    from scipy.optimize import minimize
    result = np.full((6,3,3,3), np.nan, np.float32)
    features=np.asarray(features,dtype=np.int32)
    residuals=np.asarray(residuals,dtype=np.float64)
    cells,inverse=np.unique(features,axis=0,return_inverse=True)
    order=np.argsort(inverse,kind="stable")
    counts=np.bincount(inverse,minlength=len(cells))
    starts=np.concatenate(([0],np.cumsum(counts)))
    for cell_index,cell in enumerate(cells):
        key = tuple(map(int, cell))
        indexes=order[starts[cell_index]:starts[cell_index+1]]
        r = residuals[indexes]
        if len(r) < minimum:
            continue
        center = float(np.median(r))
        spread = max(float(np.std(r)), .25)
        def objective(p):
            mu, log_alpha, log_beta = p
            alpha, beta = np.exp(log_alpha), np.exp(log_beta)
            likelihood=quantized_ggd_nll if quantization_step is not None else normalized_ggd_nll
            if quantization_step is None:return likelihood(r,mu,alpha,beta)
            return likelihood(r,mu,alpha,beta,quantization_step)
        fit = minimize(objective, [center, math.log(spread), 0.], method="L-BFGS-B",
                       bounds=[(center-4*spread,center+4*spread),
                               (math.log(.03),math.log(80)),(math.log(.25),math.log(8))])
        if fit.success and np.isfinite(fit.x).all():
            result[key] = (fit.x[0], np.exp(fit.x[1]), np.exp(fit.x[2]))
    return result


def _fit_ggd_group_model(keys, residuals, minimum=500, maximum_per_group=2000,
                         quantization_step=None):
    keys=np.asarray(keys,dtype=np.int32)
    if keys.ndim==1:
        keys=keys[:,None]
    padded=np.zeros((len(keys),3),dtype=np.int32)
    padded[:,:keys.shape[1]]=keys
    residuals=np.asarray(residuals,dtype=np.float64)
    cells,inverse=np.unique(padded,axis=0,return_inverse=True)
    order=np.argsort(inverse,kind="stable")
    counts=np.bincount(inverse,minlength=len(cells))
    starts=np.concatenate(([0],np.cumsum(counts)))
    keep=np.zeros(len(padded),dtype=bool)
    for cell_index in range(len(cells)):
        indexes=order[starts[cell_index]:starts[cell_index+1]]
        if len(indexes)>maximum_per_group:
            indexes=indexes[np.linspace(0,len(indexes)-1,maximum_per_group,dtype=np.int64)]
        keep[indexes]=True
    return _fit_ggd_cells(padded[keep],residuals[keep],minimum,quantization_step),padded


def _fit_directional_gaussian(features, gradient_x, gradient_y, residuals, minimum=500):
    """Fit V=f(I)+g'Qg with PSD Q and a Gaussian residual likelihood."""
    from scipy.optimize import minimize
    features=np.asarray(features,dtype=np.int32)
    gx=np.asarray(gradient_x,dtype=np.float64)
    gy=np.asarray(gradient_y,dtype=np.float64)
    residuals=np.asarray(residuals,dtype=np.float64)
    counts=np.bincount(features[:,0],minlength=6)
    supported=counts>=minimum
    if not np.any(supported):
        return None
    location=np.zeros(6,dtype=np.float64)
    base_variance=np.full(6,4.,dtype=np.float64)
    for level in np.flatnonzero(supported):
        selected=features[:,0]==level
        values=residuals[selected]
        location[level]=np.median(values)
        base_variance[level]=max(float(np.mean((values-location[level])**2)),.05)
    selected=np.isin(features[:,0],np.flatnonzero(supported))
    indexes=np.flatnonzero(selected)
    if len(indexes)>50000:
        indexes=indexes[np.linspace(0,len(indexes)-1,50000,dtype=np.int64)]
    intensity=features[indexes,0]
    x,y=gx[indexes],gy[indexes]
    values=residuals[indexes]-location[intensity]
    initial=np.zeros(9,dtype=np.float64)
    initial[:6]=np.log(base_variance)
    initial[6]=initial[8]=-7.
    bounds=[(math.log(.01),math.log(10000.))]*6+ [(-10.,8.),(-100.,100.),(-10.,8.)]
    def objective(parameters):
        l11,l21,l22=np.exp(parameters[6]),parameters[7],np.exp(parameters[8])
        qxx=l11*l11; qxy=l11*l21; qyy=l21*l21+l22*l22
        variance=(np.exp(parameters[intensity])+qxx*x*x+2*qxy*x*y+qyy*y*y)
        if not np.isfinite(variance).all() or np.any(variance<=0):
            return 1e100
        return float(.5*np.mean(np.log(variance)+(values*values)/variance))
    result=minimize(objective,initial,method="L-BFGS-B",bounds=bounds,
                    options={"maxiter":300,"ftol":1e-9})
    if not np.isfinite(result.x).all() or not np.isfinite(result.fun):
        return None
    parameters=result.x
    l11,l21,l22=np.exp(parameters[6]),parameters[7],np.exp(parameters[8])
    q=np.asarray([[l11*l11,l11*l21],[l11*l21,l21*l21+l22*l22]])
    return {"locationByIntensity":location.tolist(),"baseVarianceByIntensity":np.exp(parameters[:6]).tolist(),
            "gradientCovariance":q.tolist(),"supportedIntensityBins":supported.tolist(),
            "optimizerSuccess":bool(result.success),"optimizerMessage":str(result.message)}


def _predict_directional_gaussian(model, intensity_bin, gradient_x, gradient_y):
    intensity_bin=np.asarray(intensity_bin,dtype=np.int32)
    gx,gy=np.asarray(gradient_x,dtype=np.float64),np.asarray(gradient_y,dtype=np.float64)
    q=np.asarray(model["gradientCovariance"],dtype=np.float64)
    variance=(np.asarray(model["baseVarianceByIntensity"],dtype=np.float64)[intensity_bin]
              +q[0,0]*gx*gx+2*q[0,1]*gx*gy+q[1,1]*gy*gy)
    location=np.asarray(model["locationByIntensity"],dtype=np.float64)[intensity_bin]
    return location,np.sqrt(2*np.maximum(variance,.01)),np.full(len(intensity_bin),2.),\
           np.asarray(model["supportedIntensityBins"],dtype=bool)[intensity_bin]


def _score_distribution_parameters(residuals, mu, alpha, beta, quantization_step=None):
    from scipy.special import gammaln, gammaincinv
    residuals=np.asarray(residuals,dtype=np.float64)
    mu,alpha,beta=np.asarray(mu),np.asarray(alpha),np.asarray(beta)
    if quantization_step is None:
        nll=(math.log(2.)+np.log(alpha)+gammaln(1./beta)-np.log(beta)
             +(np.abs(residuals-mu)/alpha)**beta)
    else:
        nll=quantized_ggd_nll(residuals,mu,alpha,beta,quantization_step,reduction="none")
    coverage={}
    for level in (50,90,95):
        radius=alpha*np.power(gammaincinv(1./beta,level/100.),1./beta)
        coverage[str(level/100)]=float(np.mean(np.abs(residuals-mu)<=radius)) if len(residuals) else None
    return float(np.mean(nll)) if len(nll) else None,coverage


def _spline_design_matrix(values, low, high, basis_count, degree):
    """Return a clamped B-spline design matrix over a finite feature domain."""
    from scipy.interpolate import BSpline
    basis_count = int(basis_count)
    degree = min(int(degree), basis_count - 1)
    if basis_count < 2 or not low < high:
        raise ValueError("Spline basis needs at least two coefficients and a nonempty domain.")
    interior_count = basis_count - degree - 1
    interior = (np.linspace(low, high, interior_count + 2)[1:-1]
                if interior_count else np.empty(0, dtype=np.float64))
    knots = np.r_[np.repeat(low, degree + 1), interior,
                  np.repeat(high, degree + 1)].astype(np.float64)
    values = np.clip(np.asarray(values, dtype=np.float64), low, high)
    return BSpline.design_matrix(values, knots, degree, extrapolate=False).toarray(), knots, degree


def _fit_smooth_ggd_table(table, counts, *, intensity_bins=6,
                          gradient_edges=(-.02, .02), smoothness=.05):
    """Smooth fitted GGD cells with a shrinkage tensor-product B-spline.

    Cell parameters come from maximum-likelihood fits using the complete,
    quantized GGD code-bin likelihood. This stage projects those estimates into
    a lower-dimensional spline with sample-count weighting and curvature
    shrinkage. Model selection still uses held-out-pose NLL; this remains an
    exploratory candidate and does not replace the production table.
    """
    table = np.asarray(table, dtype=np.float64)
    counts = np.asarray(counts, dtype=np.float64)
    edges = np.asarray(gradient_edges, dtype=np.float64)
    if (table.shape != (intensity_bins, 3, 3, 3) or
            counts.shape != (intensity_bins, 3, 3) or edges.shape != (2,) or
            not np.isfinite(edges).all() or edges[0] >= edges[1] or
            not np.isfinite(smoothness) or smoothness < 0):
        raise ValueError("Smooth GGD fit table, counts, edges, or penalty are invalid.")
    populated = np.isfinite(table[..., 1]) & (counts > 0)
    if np.count_nonzero(populated) < 8:
        return None
    intensity_centers = (np.arange(intensity_bins, dtype=np.float64) + .5) * 256. / intensity_bins
    gradient_centers = np.asarray([(edges[0] - 1.) / 2., edges.mean(),
                                   (edges[1] + 1.) / 2.])
    i_grid, x_grid, y_grid = np.meshgrid(intensity_centers, gradient_centers,
                                         gradient_centers, indexing="ij")
    basis_counts = (max(3, intensity_bins - 1), 3, 3)
    basis_degrees = (min(3, basis_counts[0] - 1), 2, 2)
    design_axes = (
        _spline_design_matrix(i_grid[populated] / 255., 0., 1., basis_counts[0], basis_degrees[0]),
        _spline_design_matrix(x_grid[populated], -1., 1., basis_counts[1], basis_degrees[1]),
        _spline_design_matrix(y_grid[populated], -1., 1., basis_counts[2], basis_degrees[2]),
    )
    design = np.einsum("ni,nj,nk->nijk", design_axes[0][0], design_axes[1][0],
                       design_axes[2][0]).reshape(np.count_nonzero(populated), -1)
    basis_shape = basis_counts

    def second_difference(count):
        matrix = np.zeros((max(0, count - 2), count), dtype=np.float64)
        for index in range(count - 2):
            matrix[index, index:index + 3] = (1., -2., 1.)
        return matrix

    penalties = []
    for axis, size in enumerate(basis_shape):
        difference = second_difference(size)
        if not len(difference):
            continue
        factors = [np.eye(item, dtype=np.float64) for item in basis_shape]
        factors[axis] = difference
        operator = factors[0]
        for factor in factors[1:]:
            operator = np.kron(operator, factor)
        penalties.append(operator.T @ operator)
    penalty = sum(penalties, np.zeros((design.shape[1], design.shape[1]), dtype=np.float64))
    weights = np.maximum(counts[populated], 1.)
    normal = design.T @ (weights[:, None] * design)
    normal += (float(smoothness) * float(np.median(weights)) * penalty +
               np.eye(design.shape[1]) * 1e-9)
    targets = table[populated].copy()
    targets[:, 1:] = np.log(np.maximum(targets[:, 1:], 1e-12))
    coefficients = []
    for column in range(3):
        rhs = design.T @ (weights * targets[:, column])
        coefficients.append(np.linalg.solve(normal, rhs).reshape(basis_shape))
    return {"representation": "tensor-product-bspline-ggd/v1",
            "conditioning": {"intensityBins": int(intensity_bins),
                             "gradientBinEdgesNormalized": edges.tolist(),
                             "gradientCentersNormalized": gradient_centers.tolist(),
                             "intensityCentersCode": intensity_centers.tolist()},
            "basis": {"domains": [[0., 1.], [-1., 1.], [-1., 1.]],
                      "counts": list(basis_counts), "degrees": list(basis_degrees),
                      "knots": [axis[1].tolist() for axis in design_axes],
                      "coefficientOrder": ["mu", "logAlpha", "logBeta"],
                      "coefficients": [item.tolist() for item in coefficients]},
            "fitDiagnostics": {"method": "count-weighted curvature-penalized projection of quantized-GGD per-cell MLEs",
                               "smoothness": float(smoothness),
                               "fittedCells": int(np.count_nonzero(populated)),
                               "sampleCount": int(np.sum(counts[populated]))}}


def _evaluate_smooth_ggd_table(model, expected_intensity, gradient_x, gradient_y):
    """Evaluate a smooth tensor B-spline GGD model at vector-valued predictors."""
    if model.get("representation") != "tensor-product-bspline-ggd/v1":
        raise ValueError("Unsupported smooth GGD representation.")
    intensity, gx, gy = np.broadcast_arrays(
        np.asarray(expected_intensity, dtype=np.float64),
        np.asarray(gradient_x, dtype=np.float64), np.asarray(gradient_y, dtype=np.float64))
    if not (np.isfinite(intensity).all() and np.isfinite(gx).all() and np.isfinite(gy).all()):
        raise ValueError("Smooth GGD evaluator inputs must be finite.")
    basis = model["basis"]
    flattened = (np.clip(intensity, 0., 255.).ravel() / 255.,
                 np.clip(gx, -1., 1.).ravel(), np.clip(gy, -1., 1.).ravel())
    axes = []
    for index, values in enumerate(flattened):
        axes.append(_spline_design_matrix(values, *basis["domains"][index],
                                          basis["counts"][index],
                                          basis["degrees"][index])[0])
    result = np.empty((len(flattened[0]), 3), dtype=np.float64)
    for column, coefficients in enumerate(basis["coefficients"]):
        coefficient_array = np.asarray(coefficients, dtype=np.float64)
        intermediate = np.einsum("nj,nk,ijk->ni", axes[1], axes[2], coefficient_array,
                                 optimize=True)
        result[:, column] = np.einsum("ni,ni->n", axes[0], intermediate,
                                      optimize=True)
    result[:, 0] = np.clip(result[:, 0], -100., 100.)
    result[:, 1] = np.exp(np.clip(result[:, 1], np.log(.03), np.log(80.)))
    result[:, 2] = np.clip(np.exp(np.clip(result[:, 2], np.log(.25), np.log(8.))), .25, 8.)
    return tuple(result[:, column].reshape(intensity.shape) for column in range(3))


def _joint_smooth_ggd_objective(parameters, design, residual, coefficient_shape,
                               penalty, smoothness, quantization_step=None):
    """Return normalized continuous or quantized GGD NLL and its gradient."""
    from scipy.special import digamma, gammaln

    coefficient_count = int(np.prod(coefficient_shape))
    parameter_grid = np.asarray(parameters, dtype=np.float64).reshape(3, coefficient_count)
    mu, log_alpha, log_beta = (design @ parameter_grid[index] for index in range(3))
    alpha, beta = np.exp(log_alpha), np.exp(log_beta)
    if quantization_step is None:
        delta = residual - mu
        absolute = np.abs(delta)
        ratio = absolute / alpha
        safe_ratio = np.maximum(ratio, 1e-12)
        log_ratio = np.log(safe_ratio)
        power = np.exp(np.clip(beta * log_ratio, -700., 700.))
        nll = np.log(2.) + log_alpha + gammaln(1. / beta) - log_beta + power

        gradient_mu = np.zeros_like(delta)
        nonzero = absolute > 1e-12
        gradient_mu[nonzero] = (-beta[nonzero] / alpha[nonzero] *
                                 np.sign(delta[nonzero]) *
                                 np.exp(np.clip((beta[nonzero] - 1.) *
                                                log_ratio[nonzero], -700., 700.)))
        gradient_log_alpha = 1. - beta * power
        gradient_log_beta = (-digamma(1. / beta) / beta - 1. +
                             beta * power * log_ratio)
    else:
        # A quantized residual represents a whole code interval. Fit the exact
        # interval probability and integrate its score over that interval.
        # Fixed Gauss-Legendre nodes make the score deterministic and cheap to
        # differentiate; the likelihood itself uses the exact GGD CDF routine.
        quantization_step = float(quantization_step)
        if not np.isfinite(quantization_step) or quantization_step <= 0:
            raise ValueError("Quantization step must be positive and finite.")
        from scipy.special import logsumexp
        nodes, node_weights = np.polynomial.legendre.leggauss(32)
        nll = quantized_ggd_nll(residual, mu, alpha, beta,
                                quantization_step, reduction="none")
        lower = residual - .5 * quantization_step
        upper = residual + .5 * quantization_step
        split = np.clip(mu, lower, upper)
        left_half = .5 * (split - lower)
        right_half = .5 * (upper - split)
        left_center = lower + left_half
        right_center = split + right_half
        sample_points = np.concatenate((
            left_center[:, None] + left_half[:, None] * nodes[None, :],
            right_center[:, None] + right_half[:, None] * nodes[None, :]), axis=1)
        delta = sample_points - mu[:, None]
        absolute = np.abs(delta)
        log_ratio = np.log(np.maximum(absolute / alpha[:, None], 1e-300))
        power = np.exp(np.clip(beta[:, None] * log_ratio, -700., 700.))
        log_density = (log_beta[:, None] - np.log(2.) - log_alpha[:, None] -
                       gammaln(1. / beta[:, None]) - power)
        log_half_width = np.log(np.maximum(
            np.concatenate((left_half, right_half)), 1e-300)).reshape(2, -1).T
        log_integral_weights = np.concatenate((
            np.log(node_weights[None, :]) + log_half_width[:, 0:1],
            np.log(node_weights[None, :]) + log_half_width[:, 1:2]), axis=1) + log_density
        normalized_weights = np.exp(
            log_integral_weights - logsumexp(log_integral_weights, axis=1)[:, None])
        score_log_alpha = -1. + beta[:, None] * power
        score_log_beta = (1. + digamma(1. / beta[:, None]) / beta[:, None] -
                          beta[:, None] * power * log_ratio)
        # Translation differentiates the interval probability exactly at its
        # boundaries; using it here avoids quadrature error near the GGD cusp.
        lower_delta = (residual - .5 * quantization_step - mu) / alpha
        upper_delta = (residual + .5 * quantization_step - mu) / alpha
        log_normalizer = (log_beta - np.log(2.) - log_alpha -
                          gammaln(1. / beta))
        lower_log_pdf = (log_normalizer -
                         np.abs(lower_delta) ** beta)
        upper_log_pdf = (log_normalizer -
                         np.abs(upper_delta) ** beta)
        log_probability = -nll
        gradient_mu = -(np.exp(np.clip(lower_log_pdf - log_probability, -700., 700.)) -
                        np.exp(np.clip(upper_log_pdf - log_probability, -700., 700.)))
        gradient_log_alpha = -np.sum(normalized_weights * score_log_alpha, axis=1)
        gradient_log_beta = -np.sum(normalized_weights * score_log_beta, axis=1)
    penalty_value = .5 * float(smoothness) * sum(
        float(parameter_grid[index] @ penalty @ parameter_grid[index])
        for index in range(3))

    per_parameter = (gradient_mu, gradient_log_alpha, gradient_log_beta)
    gradient = np.concatenate([
        (design.T @ derivative) / len(residual) +
        float(smoothness) * (penalty @ parameter_grid[index])
        for index, derivative in enumerate(per_parameter)])
    return float(np.mean(nll) + penalty_value), gradient


def _fit_joint_smooth_ggd_table(expected_intensity, gradient_x, gradient_y, residuals,
                                initial_model, *, smoothness=.005, max_iterations=200,
                                max_fit_samples=50_000, quantization_step=None):
    """Fit tensor-spline GGD parameters to continuous or quantized sample NLL.

    Without a quantization step this uses the normalized continuous density.
    With a step it optimizes exact quantized-bin NLL, including gradients for
    location, log scale, and log shape.
    ``expected_intensity`` is in 8-bit luma codes and gradients are normalized
    predicted-luma Sobel gradients per pixel.
    """
    from scipy.optimize import minimize

    intensity, gx, gy, residual = np.broadcast_arrays(
        np.asarray(expected_intensity, dtype=np.float64),
        np.asarray(gradient_x, dtype=np.float64),
        np.asarray(gradient_y, dtype=np.float64),
        np.asarray(residuals, dtype=np.float64))
    if (not len(residual) or not np.isfinite(intensity).all() or
            not np.isfinite(gx).all() or not np.isfinite(gy).all() or
            not np.isfinite(residual).all() or smoothness < 0 or
            not np.isfinite(smoothness) or int(max_fit_samples) < 1):
        raise ValueError("Joint smooth GGD inputs or penalty are invalid.")
    available_training_samples = int(residual.size)
    if available_training_samples > int(max_fit_samples):
        # A fixed seed and sorted indices make the capped fit repeatable while
        # preventing raster-order or pose-order segments from dominating it.
        rng = np.random.default_rng(20261205)
        selected = np.sort(rng.choice(available_training_samples,
                                      size=int(max_fit_samples), replace=False))
        intensity, gx, gy, residual = (value.ravel()[selected]
                                       for value in (intensity, gx, gy, residual))
    basis = initial_model["basis"]
    axes = []
    for index, values in enumerate((np.clip(intensity, 0., 255.).ravel() / 255.,
                                    np.clip(gx, -1., 1.).ravel(),
                                    np.clip(gy, -1., 1.).ravel())):
        axes.append(_spline_design_matrix(values, *basis["domains"][index],
                                          basis["counts"][index],
                                          basis["degrees"][index])[0])
    design = np.einsum("ni,nj,nk->nijk", axes[0], axes[1], axes[2],
                       optimize=True).reshape(len(residual), -1)
    coefficient_shape = tuple(basis["counts"])
    coefficient_count = int(np.prod(coefficient_shape))

    def second_difference(count):
        matrix = np.zeros((max(0, count - 2), count), dtype=np.float64)
        for index in range(count - 2):
            matrix[index, index:index + 3] = (1., -2., 1.)
        return matrix

    penalty = np.zeros((coefficient_count, coefficient_count), dtype=np.float64)
    for axis, size in enumerate(coefficient_shape):
        difference = second_difference(size)
        if not len(difference):
            continue
        factors = [np.eye(item, dtype=np.float64) for item in coefficient_shape]
        factors[axis] = difference
        operator = factors[0]
        for factor in factors[1:]:
            operator = np.kron(operator, factor)
        penalty += operator.T @ operator
    coefficients = np.asarray(basis["coefficients"], dtype=np.float64).reshape(3, -1)
    initial = coefficients.ravel()
    bounds = ([(-100., 100.)] * coefficient_count +
              [(np.log(.03), np.log(80.))] * coefficient_count +
              [(np.log(.25), np.log(8.))] * coefficient_count)
    residual = residual.ravel()

    def objective(parameters):
        return _joint_smooth_ggd_objective(
            parameters, design, residual, coefficient_shape, penalty, smoothness,
            quantization_step)

    result = minimize(objective, initial, jac=True, method="L-BFGS-B", bounds=bounds,
                      options={"maxiter": int(max_iterations), "ftol": 1e-10,
                               "maxls": 30})
    if not np.isfinite(result.x).all() or not np.isfinite(result.fun):
        return None
    fitted = result.x.reshape(3, *coefficient_shape)
    output = dict(initial_model)
    output["basis"] = dict(basis, coefficients=fitted.tolist())
    output["fitDiagnostics"] = dict(initial_model.get("fitDiagnostics", {}),
                                    method=("joint normalized quantized-GGD bin NLL with tensor-spline curvature penalty"
                                            if quantization_step is not None else
                                            "joint normalized continuous-GGD NLL with tensor-spline curvature penalty"),
                                    smoothness=float(smoothness),
                                    quantizationStep=(float(quantization_step)
                                                      if quantization_step is not None else None),
                                    objectiveNll=float(result.fun),
                                    optimizerSuccess=bool(result.success),
                                    optimizerMessage=str(result.message),
                                    iterations=int(result.nit),
                                    trainingSamples=int(len(residual)),
                                    availableTrainingSamples=available_training_samples,
                                    maxFitSamples=int(max_fit_samples))
    return output


def compare_noise_conditioning_models(features, gradient_x, gradient_y, residuals, poses, minimum=500,
                                      quantization_step=None, expected_intensity=None,
                                      max_joint_fit_samples=50_000,
                                      joint_max_iterations=200):
    """Compare nested GGD predictors and a PSD directional Gaussian by held-out pose.

    Every model in a fold is scored on the same intersection of samples for which
    all fitted predictors have support. The directional baseline uses a Gaussian
    (GGD beta=2) with V=f(I)+a*gx^2+2*b*gx*gy+c*gy^2 and PSD Q.
    """
    features=np.asarray(features,dtype=np.int32)
    gx,gy=np.asarray(gradient_x,dtype=np.float64),np.asarray(gradient_y,dtype=np.float64)
    residuals=np.asarray(residuals,dtype=np.float64)
    poses=np.asarray(poses,dtype=np.int32)
    if features.ndim!=2 or features.shape[1]!=3 or not (len(features)==len(gx)==len(gy)==len(residuals)==len(poses)):
        raise ValueError("Noise model comparison inputs must have one aligned row per residual sample.")
    intensity = ((features[:, 0] + .5) * 256. / 6. if expected_intensity is None else
                 np.asarray(expected_intensity, dtype=np.float64))
    if intensity.shape != residuals.shape or not np.isfinite(intensity).all():
        raise ValueError("Expected intensity must be one finite luma-code value per residual sample.")
    pose_ids=np.unique(poses)
    if len(pose_ids)<3:
        return {"status":"unavailable","reason":"At least three physical poses are required for held-out model comparison."}
    magnitude_bin=np.digitize(np.hypot(gx,gy),[.02,.08]).astype(np.int32)
    keys={"constant-GGD":np.zeros((len(features),1),np.int32),
          "intensity-only-GGD":features[:,0:1],
          "intensity-gradient-magnitude-GGD":np.column_stack((features[:,0],magnitude_bin)),
          "conditional-signed-gradient-GGD":features}
    fold_results=[]
    scores={name:[] for name in (*keys,"directional-gradient-covariance-Gaussian",
                                "smooth-tensor-spline-GGD",
                                "joint-smooth-tensor-spline-GGD")}
    individual_support={name:0 for name in scores}
    common_total=0;candidate_total=0
    for held_pose in pose_ids:
        train,test=poses!=held_pose,poses==held_pose
        candidate_total+=int(test.sum())
        fitted={}
        supported={}
        test_keys={}
        parameter_grids={}
        for name,all_keys in keys.items():
            grid,padded_train=_fit_ggd_group_model(
                all_keys[train],residuals[train],minimum,quantization_step=quantization_step)
            parameter_grids[name]=grid
            padded_test=np.zeros((int(test.sum()),3),dtype=np.int32)
            current=all_keys[test]
            if current.ndim==1: current=current[:,None]
            padded_test[:,:current.shape[1]]=current
            parameters=grid[padded_test[:,0],padded_test[:,1],padded_test[:,2]]
            fitted[name]=parameters
            supported[name]=np.isfinite(parameters).all(axis=1)
            test_keys[name]=padded_test
        directional=_fit_directional_gaussian(features[train],gx[train],gy[train],residuals[train],minimum)
        if directional is None:
            supported["directional-gradient-covariance-Gaussian"]=np.zeros(int(test.sum()),dtype=bool)
            fitted["directional-gradient-covariance-Gaussian"]=None
        else:
            mu,alpha,beta,ok=_predict_directional_gaussian(
                directional,features[test,0],gx[test],gy[test])
            fitted["directional-gradient-covariance-Gaussian"]=(mu,alpha,beta)
            supported["directional-gradient-covariance-Gaussian"]=ok
        conditional_grid=parameter_grids["conditional-signed-gradient-GGD"]
        conditional_counts=np.zeros(conditional_grid.shape[:3],dtype=np.int64)
        np.add.at(conditional_counts,tuple(features[train].T),1)
        smooth_model=_fit_smooth_ggd_table(
            conditional_grid,conditional_counts,intensity_bins=conditional_grid.shape[0],
            smoothness=.05)
        if smooth_model is None:
            fitted["smooth-tensor-spline-GGD"]=None
            supported["smooth-tensor-spline-GGD"]=np.zeros(int(test.sum()),dtype=bool)
        else:
            test_intensity=(features[test,0]+.5)*256./conditional_grid.shape[0]
            mu,alpha,beta=_evaluate_smooth_ggd_table(
                smooth_model,test_intensity,gx[test],gy[test])
            fitted["smooth-tensor-spline-GGD"]=(mu,alpha,beta)
            supported["smooth-tensor-spline-GGD"]=(
                np.isfinite(mu)&np.isfinite(alpha)&np.isfinite(beta)&(alpha>0)&(beta>0))
        joint_smooth_model = (_fit_joint_smooth_ggd_table(
            intensity[train], gx[train], gy[train], residuals[train], smooth_model,
            smoothness=.005, max_iterations=joint_max_iterations,
            max_fit_samples=(min(max_joint_fit_samples, 20_000)
                             if quantization_step is not None else
                             max_joint_fit_samples),
            quantization_step=quantization_step)
            if smooth_model is not None else None)
        if joint_smooth_model is None:
            fitted["joint-smooth-tensor-spline-GGD"]=None
            supported["joint-smooth-tensor-spline-GGD"]=np.zeros(int(test.sum()),dtype=bool)
        else:
            mu,alpha,beta=_evaluate_smooth_ggd_table(
                joint_smooth_model,intensity[test],gx[test],gy[test])
            fitted["joint-smooth-tensor-spline-GGD"]=(mu,alpha,beta)
            supported["joint-smooth-tensor-spline-GGD"]=(
                np.isfinite(mu)&np.isfinite(alpha)&np.isfinite(beta)&(alpha>0)&(beta>0))
        common=np.ones(int(test.sum()),dtype=bool)
        for status in supported.values(): common &= status
        common_total+=int(common.sum())
        fold={"heldOutPose":int(held_pose),"candidateSamples":int(test.sum()),
              "commonSupportedSamples":int(common.sum()),"models":{},
              "smoothSplineFitDiagnostics":(smooth_model.get("fitDiagnostics")
                                             if smooth_model else None),
              "jointSmoothSplineFitDiagnostics":(joint_smooth_model.get("fitDiagnostics")
                                                  if joint_smooth_model else None),
              "directionalFitParameters":({"gradientCovariance":directional["gradientCovariance"],
                                            "baseVarianceByIntensity":directional["baseVarianceByIntensity"],
                                            "locationByIntensity":directional["locationByIntensity"],
                                            "supportedIntensityBins":directional["supportedIntensityBins"],
                                            "optimizerSuccess":directional["optimizerSuccess"],
                                            "optimizerMessage":directional["optimizerMessage"]}
                                           if directional is not None else None)}
        held_residuals=residuals[test][common]
        for name in scores:
            individual_support[name] += int(supported[name].sum())
            if name=="directional-gradient-covariance-Gaussian":
                if fitted[name] is None or not np.any(common):
                    fold["models"][name]={"nllNatsPerPixel":None,"samples":0,
                                           "supportedSamples":int(supported[name].sum()),
                                           "centralIntervalCoverage":{}}
                    continue
                mu,alpha,beta=(part[common] for part in fitted[name])
            elif name=="smooth-tensor-spline-GGD":
                if fitted[name] is None or not np.any(common):
                    fold["models"][name]={"nllNatsPerPixel":None,"samples":0,
                                           "supportedSamples":int(supported[name].sum()),
                                           "centralIntervalCoverage":{}}
                    continue
                mu,alpha,beta=(part[common] for part in fitted[name])
            elif name=="joint-smooth-tensor-spline-GGD":
                if fitted[name] is None or not np.any(common):
                    fold["models"][name]={"nllNatsPerPixel":None,"samples":0,"centralIntervalCoverage":{}}
                    continue
                mu,alpha,beta=(part[common] for part in fitted[name])
            else:
                parameters=fitted[name][common]
                mu,alpha,beta=parameters.T
            nll,coverage=_score_distribution_parameters(
                held_residuals,mu,alpha,beta,quantization_step)
            result={"nllNatsPerPixel":nll,"samples":int(common.sum()),
                    "supportedSamples":int(supported[name].sum()),
                    "centralIntervalCoverage":coverage}
            fold["models"][name]=result
            if nll is not None: scores[name].append((nll,int(common.sum()),coverage))
        fold_results.append(fold)
    summaries={}
    for name,items in scores.items():
        total=sum(count for _,count,_ in items)
        summaries[name]={"meanNllNatsPerPixel":float(sum(nll*count for nll,count,_ in items)/total) if total else None,
                         "samples":total,"individuallySupportedSamples":individual_support[name],
                         "centralIntervalCoverage":({str(level/100):float(sum(
                             coverage[str(level/100)]*count for _,count,coverage in items)/total)
                             for level in (50,90,95)} if total else {}),
                         "foldsScored":len(items)}
    eligible={name:value["meanNllNatsPerPixel"] for name,value in summaries.items()
              if value["meanNllNatsPerPixel"] is not None}
    return {"status":"exploratory","split":"leave-one-physical-pose-out",
            "modelNames":list(scores),"minimumSamplesPerFittedCell":minimum,
            "maximumFitSamplesPerGroupedCell":2000,
            "maximumJointSmoothFitSamples":int(max_joint_fit_samples),
            "effectiveMaximumJointSmoothFitSamples":int(
                min(max_joint_fit_samples, 20_000)
                if quantization_step is not None else max_joint_fit_samples),
            "jointSmoothMaxIterations":int(joint_max_iterations),
            "sharedHeldOutSupport":{"samples":common_total,"candidateSamples":candidate_total,
                                     "fraction":float(common_total/max(candidate_total,1))},
            "models":summaries,"bestMeanHeldOutNllModel":min(eligible,key=eligible.get) if eligible else None,
            "gradientMagnitudeBinEdgesNormalized":[.02,.08],
            "directionalModel":{"equation":"V=f(I)+a*gx^2+2*b*gx*gy+c*gy^2",
                                "covarianceConstraint":"Q is parameterized as L*L^T",
                                "shape":"fixed GGD beta=2"},
            "poseFolds":fold_results}


def _grouped_ggd_validation(features, residuals, poses, minimum=500, quantization_step=None):
    """Leave one physical pose out, including GGD coverage and support diagnostics."""
    features = np.asarray(features, dtype=np.int32)
    residuals = np.asarray(residuals, dtype=np.float64)
    poses = np.asarray(poses, dtype=np.int32)
    heldout = []
    for held_pose in np.unique(poses):
        train, test = poses != held_pose, poses == held_pose
        validation_grid = _fit_ggd_cells(
            features[train], residuals[train], minimum, quantization_step=quantization_step)
        loss, covered, valid_values = [], {50: [], 90: [], 95: []}, []
        valid_count = 0
        for cell in np.unique(features[test], axis=0):
            key = tuple(map(int, cell))
            params = validation_grid[key]
            selected = np.all(features[test] == cell, axis=1)
            values = residuals[test][selected]
            if not np.isfinite(params).all():
                continue
            mu, alpha, beta = map(float, params)
            likelihood=quantized_ggd_nll if quantization_step is not None else normalized_ggd_nll
            if quantization_step is None:
                loss.extend(likelihood(values,mu,alpha,beta,reduction="none").tolist())
            else:
                loss.extend(likelihood(values,mu,alpha,beta,quantization_step,reduction="none").tolist())
            valid_values.extend(values.tolist())
            for coverage in covered:
                tail = (1.-coverage/100.)/2.
                lo, hi = ggd_quantile([tail, 1.-tail], mu, alpha, beta)
                covered[coverage].extend(((values >= lo) & (values <= hi)).tolist())
            valid_count += len(values)
        if valid_count:
            heldout.append({"pose": int(held_pose), "nllNatsPerPixel": float(np.mean(loss)),
                            "samples": valid_count,
                            "conditioningCellCoverage": float(valid_count/max(int(np.count_nonzero(test)),1)),
                            "residualMeanCode": float(np.mean(valid_values)),
                            "centralIntervalCoverage": {str(key/100): float(np.mean(value))
                                                         for key,value in covered.items()}})
        else:
            heldout.append({"pose": int(held_pose), "nllNatsPerPixel": None, "samples": 0,
                            "conditioningCellCoverage": 0., "residualMeanCode": None,
                            "centralIntervalCoverage": {str(key/100): None for key in covered}})
    scored = [item for item in heldout if item["samples"]]
    total = sum(item["samples"] for item in scored)
    if not total:
        return {"poses": heldout, "meanNllNatsPerPixel": None, "conditioningCellCoverage": 0.}
    return {"poses": heldout,
            "meanNllNatsPerPixel": float(np.average([item["nllNatsPerPixel"] for item in scored],
                                                     weights=[item["samples"] for item in scored])),
            "conditioningCellCoverage": float(total/len(residuals)),
            "centralIntervalCoverage": {str(key/100): float(np.average(
                [item["centralIntervalCoverage"][str(key/100)] for item in scored],
                weights=[item["samples"] for item in scored])) for key in (50,90,95)}}


def _independent_repeat_reference_diagnostics(reference_samples):
    """Measure same-pose repeat-median disagreement without treating drift as noise."""
    groups={}
    for item in reference_samples:
        key=(int(item["pose"]),str(item["target"]),str(item["captureProfile"]))
        groups.setdefault(key,[]).append(item)
    pair_results=[]
    all_absolute_differences=[]
    for (pose,target,profile),items in sorted(groups.items()):
        items=sorted(items,key=lambda item:(int(item["repeatIndex"]),str(item["sourceClipPath"])))
        for first_index in range(len(items)):
            for second_index in range(first_index+1,len(items)):
                first,second=items[first_index],items[second_index]
                if int(first["repeatIndex"])==int(second["repeatIndex"]):
                    continue
                first_positions=np.asarray(first["positions"],dtype=np.int64)
                second_positions=np.asarray(second["positions"],dtype=np.int64)
                _,first_rows,second_rows=np.intersect1d(
                    first_positions,second_positions,assume_unique=True,return_indices=True)
                if not len(first_rows):
                    continue
                residual=(np.asarray(first["medianValues"],dtype=np.float64)[first_rows]-
                          np.asarray(second["medianValues"],dtype=np.float64)[second_rows])
                features=np.asarray(first["features"],dtype=np.int32)[first_rows]
                finite=np.isfinite(residual)
                residual,features=residual[finite],features[finite]
                if not len(residual):
                    continue
                absolute=np.abs(residual)
                all_absolute_differences.append(absolute)
                by_intensity=[]
                for intensity_bin in np.unique(features[:,0]):
                    selected=features[:,0]==intensity_bin
                    values=residual[selected]
                    by_intensity.append({"intensityBin":int(intensity_bin),"samples":int(len(values)),
                                         "biasCode":float(np.mean(values)),
                                         "rmsCode":float(np.sqrt(np.mean(values*values)))})
                pair_results.append({"pose":pose,"target":target,"captureProfile":profile,
                                     "repeatIndices":[int(first["repeatIndex"]),int(second["repeatIndex"])],
                                     "sourceClipPaths":[str(first["sourceClipPath"]),str(second["sourceClipPath"])],
                                     "samples":int(len(residual)),"biasCode":float(np.mean(residual)),
                                     "maeCode":float(np.mean(absolute)),
                                     "rmsCode":float(np.sqrt(np.mean(residual*residual))),
                                     "absoluteDifferenceP50P90P95Code":np.quantile(absolute,[.5,.9,.95]).tolist(),
                                     "conditioningIntensityBins":by_intensity})
    if not pair_results:
        return {"status":"unavailable",
                "reason":"No same-pose, same-target, same-profile captures with distinct repeatIndex values were available.",
                "repeatPairs":0,"samples":0}
    total=sum(item["samples"] for item in pair_results)
    pooled_bias=sum(item["biasCode"]*item["samples"] for item in pair_results)/total
    pooled_mse=sum(item["rmsCode"]**2*item["samples"] for item in pair_results)/total
    pooled_mae=sum(item["maeCode"]*item["samples"] for item in pair_results)/total
    return {"status":"estimated",
            "method":"paired differences between independent repeat temporal-median images at common valid target pixels",
            "repeatPairs":len(pair_results),"poseCount":len({item["pose"] for item in pair_results}),
            "samples":int(total),"biasCode":float(pooled_bias),"maeCode":float(pooled_mae),
            "rmsCode":float(np.sqrt(pooled_mse)),
            "absoluteDifferenceP50P90P95Code":np.quantile(
                np.concatenate(all_absolute_differences),[.5,.9,.95]).tolist(),
            "byRepeatPair":pair_results,
            "interpretation":"Observed repeat-reference disagreement includes temporal noise, display/ISP drift, residual motion, and registration error; it is not deconvolved into per-reference sensor-noise variance."}


def _noise_capture_samples(views, camera_solution, display, shading, psf_sigma,
                           requested_profile=None, local_angle_model=None):
    k = np.asarray(camera_solution["cameraMatrix"], np.float64)
    d = np.asarray(camera_solution["distortionOpenCV"], np.float64)
    ray_cache = {}
    output = []
    errors = []
    reference_diagnostics = []
    independent_repeat_samples=[]
    source_frames = 0
    for view, capture, path, capture_profile in _sequence_records(views):
        if requested_profile is not None and capture_profile != requested_profile:
            continue
        target_path = Path(capture.get("targetPath", ""))
        try:
            if not target_path.is_file():
                raise ValueError("Displayed target PNG is missing.")
            target = cv2.imread(str(target_path), cv2.IMREAD_GRAYSCALE)
            decoded = (decode_video_luma(path, max_frames=8) if capture_profile.startswith("high-speed-h264|")
                       else decode_yuv420_zlib(path, max_frames=8))
            h, w = decoded["height"], decoded["width"]
            if (w, h) != (1280,720):
                raise ValueError(f"YUV dimensions {w}x{h} are not 1280x720.")
            pose = int(view["pose"])
            if pose not in ray_cache:
                ray_cache[pose] = _ray_maps(view, k, d, display, (w,h),
                                            include_pose=local_angle_model is not None)
            if local_angle_model is None:
                mx, my, valid = ray_cache[pose]
                angle_x = angle_y = None
            else:
                mx, my, valid, rvec, tvec = ray_cache[pose]
                try:
                    from .monitor_view_response import (apply_local_angle_response,
                                                        local_surface_view_angles)
                except ImportError:  # pragma: no cover
                    from monitor_view_response import (apply_local_angle_response,
                                                       local_surface_view_angles)
                angle_x, angle_y, _ = local_surface_view_angles(
                    mx,my,rvec,tvec,display["geometry"][:2],display["mm"],
                    float(display.get("radiusMm",0) or 0))
            target_code = cv2.remap(target, mx, my, cv2.INTER_LINEAR,
                                    borderMode=cv2.BORDER_CONSTANT, borderValue=16).astype(np.float32)
            levels = np.asarray(shading["levels"], np.float32)
            response = np.asarray([shading["response"][str(int(level))]
                                   if str(int(level)) in shading["response"] else shading["response"][int(level)]
                                   for level in levels], np.float32)
            radiance = np.interp(target_code, levels, response).astype(np.float32)
            screen_grid = np.asarray(shading["screenMap"], np.float32)
            camera_grid = np.asarray(shading["cameraMap"], np.float32)
            screen_gain = cv2.remap(screen_grid, mx*64/target.shape[1], my*36/target.shape[0],
                                    cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=1)
            camera_gain = cv2.resize(camera_grid, (w,h), interpolation=cv2.INTER_LINEAR)
            signal = radiance*screen_gain
            if local_angle_model is not None:
                signal = apply_local_angle_response(signal,angle_x,angle_y,local_angle_model)
            predicted = float(shading["blackCode"]) + signal*camera_gain
            if psf_sigma and psf_sigma > .05:
                predicted = cv2.GaussianBlur(predicted, (0,0), float(psf_sigma),
                                             borderType=cv2.BORDER_REPLICATE)
            gx = cv2.Sobel(predicted, cv2.CV_32F, 1, 0, ksize=3, scale=1/8)/255.
            gy = cv2.Sobel(predicted, cv2.CV_32F, 0, 1, ksize=3, scale=1/8)/255.
            features = noise_feature_bins(predicted,gx,gy,intensity_bins=6,
                                          gradient_edges=(-.02,.02))
            frames = [frame["y"].astype(np.float32) for frame in decoded["frames"]]
            stack = np.stack(frames)
            median_image=np.median(stack,axis=0).astype(np.float32)
            step = 8
            unsaturated = np.all((stack > 0) & (stack < 255), axis=0)
            registered_stack,compensated_stack,registered_valid,compensation = _register_and_compensate_stack(
                stack,predicted,valid,step)
            gradient_valid = valid.copy()
            gradient_valid[:1, :] = False
            gradient_valid[-1:, :] = False
            gradient_valid[:, :1] = False
            gradient_valid[:, -1:] = False
            mask = (gradient_valid[::step,::step] & (predicted[::step,::step] > 4)
                    & (predicted[::step,::step] < 250) & unsaturated[::step,::step])
            feature_grid = features[::step,::step][mask]
            gradient_x_grid=gx[::step,::step][mask]
            gradient_y_grid=gy[::step,::step][mask]
            if len(feature_grid) < 500:
                raise ValueError("Fewer than 500 valid samples remain after excluding predicted and observed clipping.")
            independent_repeat_samples.append({
                "pose":pose,"target":capture.get("target","unknown"),
                "repeatIndex":int(capture.get("repeatIndex",1)),"captureProfile":capture_profile,
                "sourceClipPath":str(path),"positions":np.flatnonzero(mask),
                "medianValues":median_image[::step,::step][mask],"features":feature_grid.copy(),
            })
            residual_samples, block_samples, reference_summary = _temporal_residuals(stack, step, mask)
            compensation["summary"]["residualCorrelationBeforeCompensation"] = _residual_correlation_diagnostics(
                stack,predicted,registered_valid,step)
            compensation["summary"]["residualCorrelationAfterCompensation"] = _residual_correlation_diagnostics(
                compensated_stack,predicted,registered_valid,step)
            reference_diagnostics.append({"pose":pose, "target":capture.get("target", "unknown"),
                                          "captureProfile":capture_profile,
                                          "sourceClipPath":str(path),
                                          "sourceDatasetId":_source_dataset_id(path),
                                          "systematicCompensation":compensation,
                                          **reference_summary})
            repeat_label=f"{capture.get('target','unknown')}-repeat-{int(capture.get('repeatIndex',1)):02d}"
            # Keep every selected frame. The old loop retained only its final
            # iteration, silently throwing away all other repeat measurements.
            for frame_index, (residual, block_residual) in enumerate(zip(residual_samples, block_samples)):
                output.append({"features":feature_grid.copy(),"residuals":residual,
                               "gradientX":gradient_x_grid.copy(),"gradientY":gradient_y_grid.copy(),
                               "blockResiduals":block_residual,
                               "pose":np.full(len(residual),pose,np.int32),
                               "capture":repeat_label,
                               "sourceClipPath":str(path),
                               "sourceDatasetId":_source_dataset_id(path),
                               "appliedProfile":_applied_profile_fields(capture,capture_profile.startswith(("lossless-yuv420-diagnostic|","legacy-yuv420|"))),
                               "frameIndex":int(decoded["frames"][frame_index].get("frameIndex", frame_index)),
                               "captureProfile":capture_profile})
            source_frames += len(frames)
        except (ValueError,OSError,zlib.error,KeyError,cv2.error) as error:
            errors.append({"pose":int(view.get("pose",-1)),"target":capture.get("target"),
                           "path":str(path),"reason":str(error)})
    return output, errors, source_frames, reference_diagnostics, independent_repeat_samples


def fit_noise_ggd(views, camera_solution, display, shading=None, psf=None,
                  _capture_profile=None, local_angle_model=None):
    """Fit per-luma GGD residual distributions conditioned on intensity and signed gradients."""
    if not camera_solution or "cameraMatrix" not in camera_solution:
        return {"status":"unavailable", "reason":"No solved 720p240 intrinsics are available."}
    if not shading or "screenMap" not in shading:
        return {"status":"unavailable", "reason":"A fitted flat-field response and shading model is required first."}
    profiles = sorted({profile for _,_,_,profile in _sequence_records(views)})
    if _capture_profile is None and len(profiles) > 1:
        return {"status":"separate-profiles", "byProcessingProfile":{
            profile:fit_noise_ggd(views,camera_solution,display,shading,psf,profile,
                                  local_angle_model)
            for profile in profiles}}
    _capture_profile = _capture_profile or (profiles[0] if profiles else None)
    try:
        samples, failures, source_frames, reference_diagnostics, independent_repeat_samples = _noise_capture_samples(
            views,camera_solution,display,shading,float((psf or {}).get("sigmaPx") or 0),
            _capture_profile,local_angle_model)
    except (ValueError,KeyError,TypeError) as error:
        return {"status":"unavailable", "reason":str(error)}
    if not samples:
        return {"status":"unavailable", "reason":"No decodable photometric captures for this processing profile.",
                "captureErrors":failures}
    features = np.concatenate([item["features"] for item in samples])
    gradient_x=np.concatenate([item["gradientX"] for item in samples])
    gradient_y=np.concatenate([item["gradientY"] for item in samples])
    residuals = np.concatenate([item["residuals"] for item in samples])
    block_residuals = np.concatenate([item["blockResiduals"] for item in samples])
    poses = np.concatenate([item["pose"] for item in samples])
    code_quantization_step=1.0
    grid = _fit_ggd_cells(features,residuals,minimum=500,quantization_step=code_quantization_step)
    block_grid = _fit_ggd_cells(features,block_residuals,minimum=500,quantization_step=code_quantization_step)
    populated = int(np.isfinite(grid[...,1]).sum())
    if populated == 0:
        return {"status":"unavailable", "reason":"Not enough repeated flat-field residuals to fit GGD parameters.",
                "captureErrors":failures}
    nll, count = 0., 0
    for cell in np.unique(features,axis=0):
        key=tuple(map(int,cell)); params=grid[key]
        if not np.isfinite(params).all(): continue
        selected=np.all(features==cell,axis=1); r=residuals[selected]
        alpha,beta=map(float,params[1:])
        nll += quantized_ggd_nll(r,params[0],alpha,beta,code_quantization_step,reduction="sum")
        count += len(r)
    heldout = (_grouped_ggd_validation(features,residuals,poses,minimum=500,
                                       quantization_step=code_quantization_step)
               if len(np.unique(poses))>=3 else None)
    heldout_blocks = (_grouped_ggd_validation(features,block_residuals,poses,minimum=500,
                                               quantization_step=code_quantization_step)
                      if len(np.unique(poses))>=3 else None)
    model_comparison=compare_noise_conditioning_models(
        features,gradient_x,gradient_y,residuals,poses,minimum=500,
        quantization_step=code_quantization_step)
    def training_nll(model_grid, model_residuals):
        total, used = 0., 0
        for cell in np.unique(features,axis=0):
            params=model_grid[tuple(map(int,cell))]
            if not np.isfinite(params).all(): continue
            selected=np.all(features==cell,axis=1)
            total+=quantized_ggd_nll(model_residuals[selected],params[0],params[1],params[2],
                                     code_quantization_step,reduction="sum")
            used+=int(selected.sum())
        return {"nllNatsPerPixel":float(total/max(used,1)),"samples":used,
                "conditioningCellCoverage":float(used/max(len(model_residuals),1))}
    block_training = training_nll(block_grid,block_residuals)
    safe_grid=grid.astype(object)
    safe_grid[~np.isfinite(grid)]=None
    fitted_profiles = sorted({item["captureProfile"] for item in samples})
    production = bool(fitted_profiles) and all(profile.startswith("high-speed-h264|") for profile in fitted_profiles)
    has_heldout = bool(heldout and heldout["meanNllNatsPerPixel"] is not None)
    compensation_frames=[frame for capture in reference_diagnostics
                        for frame in (capture.get("systematicCompensation") or {}).get("perFrame",[])]
    shifts=np.asarray([frame["alignmentWarpTranslationPx"] for frame in compensation_frames
                       if frame.get("alignmentWarpTranslationPx") is not None],dtype=np.float64).reshape(-1,2)
    gains=np.asarray([frame["fittedGain"] for frame in compensation_frames
                      if frame.get("brightnessStatus")=="estimated"],dtype=np.float64)
    offsets=np.asarray([frame["fittedOffsetCode"] for frame in compensation_frames
                        if frame.get("brightnessStatus")=="estimated"],dtype=np.float64)
    residual_spreads={}
    for key in ("rawResidual","registeredResidual","registeredAndBrightnessCompensatedResidual"):
        values=[frame[key]["stdCode"] for frame in compensation_frames if frame.get(key)]
        residual_spreads[key]={"medianPerFrameStdCode":float(np.median(values)) if values else None,
                               "frameCount":len(values)}
    systematic_summary={"captureCount":len(reference_diagnostics),"frameCount":len(compensation_frames),
                        "registrationSuccessFrames":sum(frame.get("registrationStatus")=="estimated"
                                                         for frame in compensation_frames),
                        "estimatedAlignmentMedianAbsPx":np.median(np.abs(shifts),axis=0).tolist() if len(shifts) else None,
                        "estimatedGlobalGainP10P50P90":np.quantile(gains,[.1,.5,.9]).tolist() if len(gains) else None,
                        "estimatedGlobalOffsetCodeP10P50P90":np.quantile(offsets,[.1,.5,.9]).tolist() if len(offsets) else None,
                        "residualSpreadBeforeAfter":residual_spreads}
    source_clip_paths=sorted({item["sourceClipPath"] for item in samples})
    source_dataset_ids=sorted({item["sourceDatasetId"] for item in samples})
    independent_repeat_reference=_independent_repeat_reference_diagnostics(independent_repeat_samples)
    return {"status":"estimated" if has_heldout else "provisional", "model":"conditional-generalized-gaussian-marginal-luma",
            "captureMode":"1280x720-constrained-high-speed-240fps" if production else "legacy-diagnostic-profile",
            "processingProfile":{"decoder":"OpenCV VideoCapture BGR-to-grayscale" if production else "profile-specific decoder",
                                 "separateAppliedProfiles":fitted_profiles,
                                 "settingsByProfile":{item["captureProfile"]:item["appliedProfile"] for item in samples}},
            "localAngleResponseApplied":bool(local_angle_model is not None),
            "distribution":"generalized-gaussian", "units":{"alpha":"Y luma code value 0-255","beta":"dimensionless"},
            "conditioning":{"intensityBins":6,"signedGxBins":3,"signedGyBins":3,
                            "gradientBinEdgesNormalized":[-0.02,0.02],
                            "gradientState":"signed X and Y Sobel gradients of predicted luma",
                            "gradientOperator":{"stencil":"3x3 Sobel","scale":"1/8 then divide by 255",
                                                 "units":"normalized luma code per pixel",
                                                 "coordinates":"upright decoded camera luma pixels",
                                                 "border":"OpenCV Sobel default reflect-101; outer image row and column are excluded"},
                            "referenceConstruction":"leave-one-decoded-frame-out temporal median of original decoded frames; at least two other frames required",
                            "coordinates":"predicted/captured YUV luma; ISO and exposure are held at the base profile"},
            "parameters":{"gridOrder":["intensityBin","gxBin","gyBin","muAlphaBeta"],
                          "values":safe_grid.tolist(),"populatedCells":populated,
                          "intensityBinRange":"six equal-width bins on predicted Y code 0-255; evaluator interpolates between bin centers and clamps at end centers",
                          "gradientBinOrder":["negative","near-zero","positive"],
                          "evaluator":"tools.monitor_photometric_models.evaluate_noise_model",
                          "outOfRange":"clip intensity to 0..255 and normalized gradients to -1..1; interpolate mu linearly and alpha/beta in log space between supported bin centers; renormalize weights over populated neighbors; use deterministic nearest populated cell when no interpolation neighbor is populated"},
            "fitDiagnostics":{"method":"per-cell maximum likelihood with full normalized GGD code-bin probabilities on original decoded samples",
                              "likelihood":"quantized code-bin probability mass with a 1-code observation interval; clipped luma observations are excluded",
                              "minimumSamplesPerCell":500,"scaleFloorCode":0.03,
                              "shapeBounds":[0.25,8.0],"likelihoodUnits":"nats per scalar luma residual code value",
                              "samples":count,"trainingNllNatsPerPixel":float(nll/max(count,1)),
                              "heldOutNllNatsPerPixel":heldout["meanNllNatsPerPixel"] if heldout else None,
                              "heldOutPoses":heldout["poses"] if heldout else [],
                              "heldOutSummary":{"centralIntervalCoverage":heldout["centralIntervalCoverage"],
                                                "conditioningCellCoverage":heldout["conditioningCellCoverage"]} if heldout else None,
                              "blockReferenceTraining":block_training,
                              "blockReferenceHeldOut":heldout_blocks,
                              "conditioningModelComparison":model_comparison,
                              "systematicMotionBrightnessSummary":systematic_summary,
                              "centralIntervalCoverageUnits":"fraction of held-out samples inside the nominal central interval",
                              "referenceComparisons":reference_diagnostics,
                              "independentRepeatReference":independent_repeat_reference},
            "sourceCaptures":len({(int(item["pose"][0]),item["capture"]) for item in samples}),
            "sourceClipCount":len(source_clip_paths),"sourceClipPaths":source_clip_paths,
            "sourceDatasetIds":source_dataset_ids,
            "sourceFrames":source_frames,
            "captureErrors":failures,
            "limitations":["This is a scalar luma marginal; temporal dependence and cross-channel covariance are not modeled.",
                            "The held-out fit is pose-level; captures from a held-out pose are excluded from parameter fitting.",
                            "Video samples are decoded from the recorded H.264 path; legacy lossless YUV samples remain a separate processing profile.",
                            "The reference evaluator interpolates mu linearly and alpha/beta in log space between supported bin centers, renormalizes weights over populated neighbors, and uses nearest-populated-cell fallback only when no interpolation neighbor is supported.",
                            "Per-frame translation and global gain/offset are diagnostic corrections estimated from each expected target; the GGD fit uses unwarped original samples because resampling changes pixel-noise statistics. Corrected residual summaries are also exported, and may remove true scene-level motion or illumination variation.",
                            "Observed luma values equal to 0 or 255 are excluded as clipped; the fitted likelihood assigns probability to each 1-code observation interval, while the portable PDF evaluator remains available for continuous-valued use."]}


def fit_photometric_models(views, camera_solution, display, psf=None):
    angle_fit = fit_local_angle_response_from_captures(views,camera_solution,display)
    if angle_fit.get("status") == "separate-profiles":
        profiles = angle_fit["byProcessingProfile"]
        shading_by_profile = {}
        noise_by_profile = {}
        for profile, result in profiles.items():
            shading = result.get("shadingCalibration")
            if shading is None:
                shading = fit_shading(views,camera_solution,display,profile)
            shading_by_profile[profile] = shading
            angle_model=result.get("localAngleResponseModel")
            noise_by_profile[profile] = fit_noise_ggd(
                views,camera_solution,display,shading,psf,profile,angle_model)
        shading = {"status":"separate-profiles","byProcessingProfile":shading_by_profile}
        noise = {"status":"separate-profiles","byProcessingProfile":noise_by_profile}
    else:
        shading = angle_fit.get("shadingCalibration")
        if shading is None:
            shading = fit_shading(views, camera_solution, display)
        angle_model=angle_fit.get("localAngleResponseModel")
        if angle_model and angle_model.get("status") in ("unavailable","pending"):
            angle_model=None
        noise = fit_noise_ggd(views, camera_solution, display, shading, psf,
                              local_angle_model=angle_model)
    return {"shadingCalibration":shading,
            "localAngleResponseModel":angle_fit.get("localAngleResponseModel",angle_fit),
            "noiseModel":noise}
