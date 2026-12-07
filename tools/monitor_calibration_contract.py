"""Portable reference evaluators and machine-readable contract for calibration exports.

This module intentionally has no UI, Android companion, OpenCV, or Studio imports.
It evaluates the small scalar response LUTs carried in a calibration JSON file.
Conditional-noise reference evaluation is defined by the standalone
``monitor_photometric_models.evaluate_noise_model`` implementation.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from typing import Any


def _interpolate_uniform_lut(values, query, axis_min, axis_max, *, outside="error", support=None):
    values = [float(value) for value in values]
    query = float(query)
    axis_min, axis_max = float(axis_min), float(axis_max)
    if len(values) < 2 or not all(math.isfinite(value) for value in values):
        raise ValueError("A LUT needs at least two finite values.")
    if not (math.isfinite(query) and math.isfinite(axis_min) and math.isfinite(axis_max)
            and axis_max > axis_min):
        raise ValueError("LUT query and axis bounds must be finite and increasing.")
    if any(right < left for left, right in zip(values, values[1:])):
        raise ValueError("LUT output values must be monotone nondecreasing.")
    valid_min, valid_max = support or (axis_min, axis_max)
    valid_min, valid_max = float(valid_min), float(valid_max)
    if not (axis_min <= valid_min <= valid_max <= axis_max):
        raise ValueError("LUT support must be inside its encoded axis.")
    if outside not in ("error", "clip", "invalid"):
        raise ValueError("outside must be 'error', 'clip', or 'invalid'.")
    unsupported = query < valid_min or query > valid_max
    if unsupported:
        if outside == "error":
            raise ValueError(f"LUT input {query:g} is outside supported range [{valid_min:g}, {valid_max:g}].")
        if outside == "invalid":
            return {"value": None, "outsideSupport": True, "clipped": False}
        query = min(valid_max, max(valid_min, query))
    index = (query - axis_min) * (len(values) - 1) / (axis_max - axis_min)
    lower = min(len(values) - 2, max(0, int(math.floor(index))))
    fraction = index - lower
    result = values[lower] * (1.0 - fraction) + values[lower + 1] * fraction
    return {"value": result, "outsideSupport": unsupported, "clipped": unsupported and outside == "clip"}


def encode_relative_linear(channel_curve: dict[str, Any], value: float, *, outside="error"):
    """Map relative linear input in [0,1] through an exported channel response LUT."""
    return _interpolate_uniform_lut(
        channel_curve["forwardLinearToRecordedCode"], value, 0.0, 1.0, outside=outside)


def decode_recorded_code(channel_curve: dict[str, Any], value: float, *, outside="error"):
    """Map a recorded 8-bit code through its exported inverse response LUT."""
    support = channel_curve.get("validRecordedCodeRange", [0.0, 255.0])
    return _interpolate_uniform_lut(
        channel_curve["inverseRecordedCodeToRelativeLinear"], value, 0.0, 255.0,
        outside=outside, support=support)


def _interpolate_exposure_transfer(channel_curve: dict[str, Any], value: float,
                                   *, inverse: bool, outside="error"):
    forward=channel_curve.get("forward") or {}
    inverse_curve=channel_curve.get("inverse") or {}
    x=(inverse_curve.get("relativeResponse") if inverse else forward.get("exposureTimeRatios"))
    y=(inverse_curve.get("exposureTimeRatios") if inverse else forward.get("relativeResponse"))
    if not isinstance(x,list) or not isinstance(y,list) or len(x)<2 or len(x)!=len(y):
        raise ValueError("Exposure-response evaluator needs paired forward and inverse LUT axes.")
    x=[float(item) for item in x];y=[float(item) for item in y];query=float(value)
    if (not all(math.isfinite(item) for item in (*x,*y,query)) or query<=0
            or any(item<=0 for item in x+y)):
        raise ValueError("Exposure-response axes and query must be finite and positive.")
    if any(right<=left for left,right in zip(x,x[1:])) or any(right<left for left,right in zip(y,y[1:])):
        raise ValueError("Exposure-response axes must be ordered and the transfer must be monotone.")
    if outside not in ("error","clip","invalid"):
        raise ValueError("outside must be 'error', 'clip', or 'invalid'.")
    unsupported=query<x[0] or query>x[-1]
    if unsupported:
        if outside=="error":
            raise ValueError(f"Exposure-response input {query:g} is outside supported range [{x[0]:g}, {x[-1]:g}].")
        if outside=="invalid":return {"value":None,"outsideSupport":True,"clipped":False}
        query=min(x[-1],max(x[0],query))
    if inverse:
        # Forward interpolation is linear in log exposure. Inverting it uses the
        # relative recorded response as the independent axis.
        index=min(len(x)-2,max(0,bisect_right(x,query)-1))
        fraction=(query-x[index])/(x[index+1]-x[index])
        result=math.exp(math.log(y[index])*(1-fraction)+math.log(y[index+1])*fraction)
    else:
        log_x=[math.log(item) for item in x];log_query=math.log(query)
        index=min(len(x)-2,max(0,bisect_right(log_x,log_query)-1))
        fraction=(log_query-log_x[index])/(log_x[index+1]-log_x[index])
        result=y[index]*(1-fraction)+y[index+1]*fraction
    return {"value":result,"outsideSupport":unsupported,"clipped":unsupported and outside=="clip"}


def encode_relative_exposure(channel_curve: dict[str, Any], exposure_time_ratio: float, *, outside="error"):
    """Evaluate measured relative exposure transfer at fixed ISO/profile."""
    return _interpolate_exposure_transfer(channel_curve,exposure_time_ratio,inverse=False,outside=outside)


def decode_relative_response(channel_curve: dict[str, Any], relative_response: float, *, outside="error"):
    """Invert measured relative recorded response to its exposure-time ratio."""
    return _interpolate_exposure_transfer(channel_curve,relative_response,inverse=True,outside=outside)


def generalized_gaussian_pdf(value: float, mu: float, alpha: float, beta: float) -> float:
    """Evaluate the normalized generalized-Gaussian density in the exported convention."""
    value, mu, alpha, beta = map(float, (value, mu, alpha, beta))
    if not all(math.isfinite(item) for item in (value, mu, alpha, beta)) or alpha <= 0 or beta <= 0:
        raise ValueError("GGD value/location must be finite and scale/shape must be positive finite values.")
    exponent = (abs(value - mu) / alpha) ** beta
    return beta / (2.0 * alpha * math.gamma(1.0 / beta)) * math.exp(-exponent)


def build_evaluator_contract() -> dict[str, Any]:
    """Return a versioned contract plus deterministic, calibration-independent vectors."""
    sparse_grid = [[[[None, None, None] for _ in range(3)] for _ in range(3)] for _ in range(6)]
    sparse_grid[2][1][1] = [0.25, 2.0, 1.5]
    channel = {
        "forwardLinearToRecordedCode": [10.0, 15.0, 20.0],
        "inverseRecordedCodeToRelativeLinear": [0.0, 0.5, 1.0],
        "validRecordedCodeRange": [10.0, 245.0],
    }
    return {
        "schema": "monitor-camera-evaluator-contract/v1",
        "bundleSchema": "monitor-camera-calibration/v1",
        "status": "complete",
        "modelRecordRequiredFields": [
            "status", "model", "units", "scope", "sourceDatasetIds",
            "sourceClipCount", "sourceFrameCount", "fitDiagnostics", "validation",
        ],
        "coordinateConventions": {
            "imagePixels": "top-left origin; pixel centers; first pixel center is (0,0)",
            "displayPixels": "top-left origin; down-positive Y; pixel centers",
            "cameraGeometry": "OpenCV camera coordinates and distortionOpenCV coefficient order; native distorted image pixels",
            "curvedDisplay": "cylindrical surface with Y axis; radiusMm is horizontal radius; saved display coordinates remain down-positive",
        },
        "intensityConventions": {
            "decodedChannels": "8-bit decoded code values 0..255; channel order and range metadata are recorded per model/profile",
            "conditionalNoise": "scalar decoded luma residual in code units; alpha and mu use code units; beta is dimensionless",
            "linearResponse": "relative scale only; absolute radiometric scale is not identified",
        },
        "referenceEvaluators": {
            "responseForward": "tools.monitor_calibration_contract.encode_relative_linear",
            "responseInverse": "tools.monitor_calibration_contract.decode_recorded_code",
            "exposureTransferForward": "tools.monitor_calibration_contract.encode_relative_exposure",
            "exposureTransferInverse": "tools.monitor_calibration_contract.decode_relative_response",
            "ggdPdf": "tools.monitor_calibration_contract.generalized_gaussian_pdf",
            "quantizedGgdNll": "tools.monitor_photometric_models.quantized_ggd_nll",
            "conditionalNoise": "tools.monitor_photometric_models.evaluate_noise_model",
            "ggdCdfAndQuantile": "tools.monitor_photometric_models.ggd_cdf and ggd_quantile",
            "cameraProjection": "OpenCV calib3d projectPoints using each mode's cameraMatrix and distortionOpenCV",
        },
        "supportPolicies": {
            "responseDefault": "error outside the declared supported range; callers may explicitly request clip or invalid",
            "responseExtrapolation": "unsupported; no extrapolated values are calibrated",
            "noiseDefault": "conditioning values are clipped to declared feature ranges; interpolate supported cells and use deterministic nearest-populated-cell fallback only when no interpolation neighbor is populated",
            "missingModel": "status and reason remain explicit; missing model values are not synthesized",
        },
        "responseLutConvention": {
            "forward": "forwardLinearToRecordedCode contains uniformly spaced samples including relative-linear endpoints 0 and 1",
            "inverse": "inverseRecordedCodeToRelativeLinear contains uniformly spaced samples including recorded-code endpoints 0 and 255",
            "interpolation": "piecewise linear between adjacent LUT samples",
            "inverseSupportedRange": "validRecordedCodeRange; values outside it are rejected unless clipping or invalid output is explicitly requested",
        },
        "noiseParameterization": {
            "density": "beta / (2 * alpha * Gamma(1/beta)) * exp(-(abs(residual - mu)/alpha)^beta)",
            "likelihood": "fitted 8-bit residual codes use a 1-code bin probability; continuous PDF remains a separate evaluator; clipping policy is declared by each fitted model",
            "gradientFeature": "signed X/Y 3x3 Sobel, scale 1/8 then divide by 255, upright camera coordinates",
        },
        "timingConvention": {
            "timestampIntervals": "next timestamp minus previous timestamp in the same recorded clock",
            "exposureReference": "start, midpoint, and end are unavailable unless a validated sensor-to-encoded-frame join exists",
            "rowTiming": "rolling-shutter skew is retained as metadata and is not divided by output height",
        },
        "modelSemantics": {
            "effectivePsf": "locally rectified effective monitor-camera blur, including display structure, sampling, ISP, and codec; not camera-only optical PSF",
            "orientedEdgeMtf": "effective display-to-video edge response in decoded luma-code units, cycles per undistorted output pixel",
            "displayedCodeResponse": "end-to-end displayed-code-to-decoded-code map; not camera radiance linearization",
            "cameraResponse": "per-channel relative exposure-time transfer at fixed applied ISO and processing profile; free stationary-patch amplitudes absorb unknown radiance, so this is not absolute scene radiance",
            "exposureResponse": "fixed-applied-ISO exposure-time transfer with free stationary-patch amplitude; equal-product ISO diagnostics stay separate",
            "spatialShading": "relative screen and camera gain maps with mean(log(map))=0; a connected multi-pose overlap graph is necessary but does not prove physical uniqueness",
            "conditionalNoise": "full normalized scalar generalized-Gaussian marginal on original decoded luma residuals; temporal and cross-channel independence are not asserted",
            "timing": "sensor and encoded presentation clocks are separate until a validated sensor-to-encoded-frame join and row mapping exist",
        },
        "numericalTestVectors": {
            "responseForward": {
                "channelCurve": channel, "relativeLinearInput": 0.25,
                "expectedRecordedCode": 12.5,
            },
            "responseInverse": {
                "channelCurve": channel, "recordedCodeInput": 127.5,
                "expectedRelativeLinear": 0.5,
            },
            "generalizedGaussian": {
                "value": 0.0, "mu": 0.0, "alpha": 1.0, "beta": 2.0,
                "expectedPdf": 1.0 / math.sqrt(math.pi), "expectedCdf": 0.5,
                "expectedNllNats": 0.5 * math.log(math.pi),
            },
            "quantizedGeneralizedGaussian": {
                "residualCode":0.0,"quantizationStepCode":1.0,
                "mu":0.0,"alpha":1.0,"beta":2.0,
                "expectedProbabilityMass":math.erf(.5),
                "expectedNllNats":-math.log(math.erf(.5)),
            },
            "exposureTransferForward": {
                "channelCurve":{"forward":{"exposureTimeRatios":[.0625,.25,1.],
                                              "relativeResponse":[.25,.5,1.]},
                                "inverse":{"relativeResponse":[.25,.5,1.],
                                              "exposureTimeRatios":[.0625,.25,1.]},
                                "validExposureTimeRatioRange":[.0625,1.],
                                "validRelativeResponseRange":[.25,1.]},
                "exposureTimeRatio":.25,"expectedRelativeResponse":.5,
            },
            "exposureTransferInverse": {
                "channelCurve":{"forward":{"exposureTimeRatios":[.0625,.25,1.],
                                              "relativeResponse":[.25,.5,1.]},
                                "inverse":{"relativeResponse":[.25,.5,1.],
                                              "exposureTimeRatios":[.0625,.25,1.]},
                                "validExposureTimeRatioRange":[.0625,1.],
                                "validRelativeResponseRange":[.25,1.]},
                "relativeResponse":.5,"expectedExposureTimeRatio":.25,
            },
            "conditionalNoise": {
                "model": {
                    "status": "provisional",
                    "conditioning": {"intensityBins": 6, "gradientBinEdgesNormalized": [-0.02, 0.02]},
                    "parameters": {"values": sparse_grid},
                },
                "expectedIntensity": 106.66666666666667,
                "gradientX": 0.0, "gradientY": 0.0,
                "expected": {"mu": 0.25, "alpha": 2.0, "beta": 1.5,
                             "cell": [2, 1, 1], "fallback": "none"},
            },
        },
    }
