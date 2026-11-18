#!/usr/bin/env python3
"""Prepare immutable calibration JPEG brackets for table fitting.

Example: python tools/prepare_table_calibration.py capture.json --output artifacts/camera-pipeline/run/calibration
Geometry evidence is computed from separate exposures, never from the fused preview.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import warnings
from pathlib import Path

import cv2
import numpy as np

try:
    from capture_calibration import sift_sanity
except ModuleNotFoundError:
    from tools.capture_calibration import sift_sanity


def linearize(rgb):
    value = np.asarray(rgb, np.float32) / 255
    return np.where(value <= .04045, value / 12.92, ((value + .055) / 1.055) ** 2.4)


def encode(linear):
    value = np.clip(linear, 0, 1)
    srgb = np.where(value <= .0031308, 12.92 * value, 1.055 * value ** (1/2.4) - .055)
    return np.uint8(np.clip(np.rint(srgb * 255), 0, 255))


def luminance(rgb):
    return np.asarray(rgb @ np.array([.2126, .7152, .0722], np.float32), np.float32)


def repeat_median(images, masks=None, dilation_px=5, registration_sigma_px=0):
    """Median in approximate linear RGB; unsupported pixels remain invalid."""
    stack = np.stack([linearize(image) for image in images])
    usable = np.ones(stack.shape[:3], bool) if masks is None else np.stack(masks).astype(bool)
    y = luminance(stack)
    # Remove a global lighting change before finding local transient outliers.
    levels = np.array([np.median(frame[mask]) if np.any(mask) else 0 for frame,mask in zip(y,usable)])
    target = float(np.median(levels))
    gains = np.clip(target / np.maximum(levels, 1e-6), .5, 2)
    stack *= gains[:,None,None,None]
    y *= gains[:,None,None]
    center = np.median(y, axis=0)
    deviation = np.abs(y - center)
    sigma = 1.4826 * np.median(deviation, axis=0)
    # Three samples give a noisy per-pixel MAD (often zero after JPEG
    # quantization). Pool repeat differences by brightness to estimate the
    # exposure's noise rather than dilating ordinary sensor noise into holes.
    noise = np.zeros_like(center)
    differences = np.diff(y,axis=0)
    for lo,hi in zip((0,.03,.1,.3,.6),(.03,.1,.3,.6,np.inf)):
        selected = (center >= lo) & (center < hi)
        values = differences[:,selected]
        if values.size:
            deviation_from_median = np.abs(values-np.median(values))
            noise[selected] = 1.4826 * np.median(deviation_from_median) / np.sqrt(2)
    # First-order image warp uncertainty: Var(Y) = sensor noise +
    # |gradient(Y)|^2 * Var(subpixel registration). Strong static edges are
    # expected to vary more than flat paint under the same small alignment error.
    gx = cv2.Sobel(center,cv2.CV_32F,1,0,ksize=3,scale=1/8)
    gy = cv2.Sobel(center,cv2.CV_32F,0,1,ksize=3,scale=1/8)
    edge_sigma = cv2.magnitude(gx,gy) * registration_sigma_px
    sigma = np.sqrt(np.maximum(sigma,noise)**2 + edge_sigma**2)
    if len(images) == 2:
        pair_sigma = np.sqrt(noise**2 + edge_sigma**2)
        transient = np.broadcast_to(np.abs(y[0]-y[1]) > 3*np.sqrt(2)*pair_sigma + .03, usable.shape).copy()
    else:
        transient = deviation > 3 * sigma + .01
    kernel = np.ones((2*dilation_px+1, 2*dilation_px+1), np.uint8)
    for index in range(len(images)):
        transient[index] = cv2.dilate(transient[index].astype(np.uint8), kernel).astype(bool)
    usable &= ~transient
    support = usable.sum(axis=0).astype(np.uint16)
    valid = support >= 2
    rgb = np.zeros(stack.shape[1:], np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)  # All-masked pixels stay invalid.
        for channel in range(3):
            rgb[:,:,channel] = np.nan_to_num(np.nanmedian(np.where(usable,stack[:,:,:,channel],np.nan),axis=0))
    rgb[~valid] = 0
    variance = np.sum(np.where(usable, (y-luminance(rgb))**2, 0),axis=0) / np.maximum(support,1)
    return rgb, {'support':support, 'valid':valid, 'varianceY':variance.astype(np.float32),
                 'transient':np.any(transient,axis=0), 'lightingGains':gains.tolist(), 'noiseSigmaMedian':float(np.median(noise)), 'registrationSigmaPx':float(registration_sigma_px)}


def fuse_preview(images, valid_masks):
    """Standard OpenCV Mertens exposure fusion, for inspection only.

    All RGB samples remain real image data. Support masks are reported
    separately; no black placeholders or custom local weight handling.
    """
    bgr = [cv2.cvtColor(image,cv2.COLOR_RGB2BGR) for image in images]
    result = cv2.createMergeMertens().process(bgr)
    rgb = cv2.cvtColor(np.uint8(np.clip(np.rint(result*255),0,255)),cv2.COLOR_BGR2RGB)
    return rgb,np.any(valid_masks,axis=0)


def evidence(images, masks):
    """Keep per-exposure gradients and require two-exposure edge agreement."""
    gradients, validities, distances = [], [], []
    for image,mask in zip(images,masks):
        gray = luminance(linearize(image))
        gx = cv2.Sobel(gray,cv2.CV_32F,1,0,ksize=3)
        gy = cv2.Sobel(gray,cv2.CV_32F,0,1,ksize=3)
        strength = cv2.magnitude(gx,gy)
        # Mask boundaries must not become artificial stripe edges.
        valid = cv2.erode(mask.astype(np.uint8),np.ones((5,5),np.uint8)).astype(bool)
        scale = float(np.percentile(strength[valid],95)) if np.any(valid) else 1
        strength = np.clip(strength/max(scale,1e-4),0,1)
        strength[~valid] = 0
        edge = (strength >= .5) & valid
        distance = cv2.distanceTransform((~edge).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE) if edge.any() else np.full(edge.shape,np.inf,np.float32)
        gradients.append(strength)
        validities.append(valid)
        distances.append(distance)
    gradients = np.stack(gradients)
    validities = np.stack(validities)
    support = np.sum((np.stack(distances) <= 1) & validities,axis=0)
    valid = (support >= 2) & (validities.sum(axis=0) >= 2)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        combined = np.nan_to_num(np.nanmedian(np.where(validities,gradients,np.nan),axis=0))
    combined[~valid] = 0
    return {'perExposureGradient':gradients, 'perExposureValid':validities,
            'gradient':combined, 'valid':valid, 'edgeSupport':support.astype(np.uint8)}


def prepare(sidecar: Path, output: Path, width=2048):
    began = time.monotonic()
    source = json.loads(sidecar.read_text())
    captures = source['operation']['captures']
    if source['operation']['status'] != 'complete' or any(not c.get('controlsApplied') or not c.get('matchedTimestamp') for c in captures):
        raise ValueError('A completed, matched-control bracket is required')
    profiles = {c['captureProfile']['configurationHash'] for c in captures}
    if len(profiles) != 1:
        raise ValueError('Cannot combine captures with different geometry profiles')
    sanity = source.get('sanityChecks') or {}
    if not sanity.get('imu',{}).get('stable'):
        raise ValueError('IMU motion sanity check has not passed')
    registration = sanity.get('sift') or sift_sanity(captures,sidecar.parent)
    if registration.get('status') != 'pass':
        raise ValueError('SIFT motion sanity check has not passed')
    transforms = {c['captureId']:np.array(c['similarity'],np.float64) for c in registration['captures']}
    groups = {}
    for capture in captures:
        groups.setdefault((capture['appliedExposureTimeNs'],capture['appliedIso']),[]).append(capture)
    if len(groups) < 2 or any(len(group) < 2 for group in groups.values()):
        raise ValueError('Need two distinct exposures with at least two repeats each')
    output.mkdir(parents=True,exist_ok=False)
    previews, masks, records = [], [], []
    for index,((exposure,iso),group) in enumerate(sorted(groups.items())):
        images, geometric_masks = [], []
        for capture in group:
            image = cv2.imread(str(sidecar.parent/capture['localFile']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
            if image is None:
                raise ValueError(f"Cannot decode {capture['localFile']}")
            image = cv2.cvtColor(image,cv2.COLOR_BGR2RGB)
            height,original_width = image.shape[:2]
            # Calibrations operate in unrotated JPEG pixel coordinates.
            transform = transforms.get(capture['captureId'],np.float64([[1,0,0],[0,1,0]])).copy()
            transform[:,2] *= original_width/registration['width']
            mask = np.ones((height,original_width),np.uint8)
            image = cv2.warpAffine(image,transform,(original_width,height),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP)
            mask = cv2.warpAffine(mask,transform,(original_width,height),flags=cv2.INTER_NEAREST|cv2.WARP_INVERSE_MAP)
            images.append(image)
            geometric_masks.append(mask)
        residuals = {row['captureId']:row['p95ResidualPx'] for row in registration['captures']}
        # SIFT point-localization residual is a conservative uncertainty proxy,
        # not measured camera motion. Rayleigh p95 converts to per-axis sigma.
        registration_sigma = max((residuals.get(c['captureId'],0) for c in group),default=0) / 2.448 * original_width/registration['width']
        rgb, stats = repeat_median(images,geometric_masks,registration_sigma_px=registration_sigma)
        reference_image = images[0]
        del images
        stem = f'exposure-{index:02d}'
        denoised = encode(rgb)
        # Keep display/storage RGB meaningful at unsupported locations. The
        # separate valid mask excludes these reference pixels from fitting.
        denoised[~stats['valid']] = reference_image[~stats['valid']]
        cv2.imwrite(str(output/(stem+'.png')),cv2.cvtColor(denoised,cv2.COLOR_RGB2BGR))
        np.savez_compressed(output/(stem+'-masks.npz'),**{k:v for k,v in stats.items() if k not in ('lightingGains','noiseSigmaMedian','registrationSigmaPx')})
        processing_width = min(width,original_width)
        size = (processing_width,round(height*processing_width/original_width))
        previews.append(cv2.resize(denoised,size,interpolation=cv2.INTER_AREA))
        masks.append(cv2.resize(stats['valid'].astype(np.uint8),size,interpolation=cv2.INTER_AREA) == 1)
        records.append({'exposureTimeNs':exposure,'iso':iso,'repeats':len(group),'denoised':stem+'.png',
                        'masks':stem+'-masks.npz','lightingGains':stats['lightingGains'],'noiseSigmaMedian':stats['noiseSigmaMedian'],'registrationSigmaPx':stats['registrationSigmaPx'],
                        'sourceDimensions':[original_width,height],'validFraction':float(stats['valid'].mean())})
        del rgb,stats,denoised,reference_image
    fused, fused_valid = fuse_preview(previews,masks)
    cv2.imwrite(str(output/'fused-preview.png'),cv2.cvtColor(fused,cv2.COLOR_RGB2BGR))
    cv2.imwrite(str(output/'fused-valid.png'),fused_valid.astype(np.uint8)*255)
    # Six relative levels; the coarse level is <=256 and final <=2048 pixels.
    widths = [max(32,round(processing_width*f)) for f in (1/8,3/16,1/4,3/8,2/3,1)]
    pyramid = []
    for level,w in enumerate(widths):
        size = (w,round(previews[0].shape[0]*w/processing_width))
        images = [cv2.resize(cv2.GaussianBlur(image,(0,0),max(.5,processing_width/w*.4)),size,interpolation=cv2.INTER_AREA) for image in previews]
        valid = [cv2.resize(mask.astype(np.float32),size,interpolation=cv2.INTER_AREA) > .999 for mask in masks]
        maps = evidence(images,valid)
        filename = f'level-{level:02d}-evidence.npz'
        np.savez_compressed(output/filename,**maps)
        cv2.imwrite(str(output/f'level-{level:02d}-gradient.png'),np.uint8(maps['gradient']*255))
        pyramid.append({'width':w,'height':size[1],'evidence':filename,'validFraction':float(maps['valid'].mean())})
    manifest = {'schema':'table-tennis-robot-studio/calibration-preparation/v1','status':'prepared',
                'input':str(sidecar.resolve()),'inputHash':hashlib.sha256(sidecar.read_bytes()).hexdigest(),
                'configurationHash':next(iter(profiles)),'pixelConvention':'unrotated JPEG pixel centers; RGB full-range 8-bit sRGB',
                'linearization':'approximate sRGB inverse; vendor ISP tone mapping unknown',
                'registration':registration,'exposures':records,'pyramid':pyramid,
                'displayFallback':'unsupported RGB uses a real reference pixel; valid masks remain false and fitting excludes it',
                'fusedPreview':'fused-preview.png','elapsedSeconds':time.monotonic()-began,
                'qualityNote':'Repeat support and transient masks do not identify occlusion persistent in every source image; table fitting must retain robust visibility masks.'}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    return manifest


def reference_preview(sidecar: Path, output: Path):
    """Unwarped same-exposure reference for checking rendering artifacts."""
    source = json.loads(sidecar.read_text())
    captures = source['operation']['captures']
    exposures = sorted({capture['appliedExposureTimeNs'] for capture in captures})
    exposure = exposures[len(exposures)//2]
    selected = [capture for capture in captures if capture['appliedExposureTimeNs'] == exposure]
    if len(selected) < 2:
        raise ValueError('Need repeated frames at the selected exposure')
    if len({capture['captureProfile']['configurationHash'] for capture in selected}) != 1:
        raise ValueError('Reference frames have different geometry profiles')
    images = [cv2.imread(str(sidecar.parent/capture['localFile']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION) for capture in selected]
    if any(image is None for image in images) or any(image.shape != images[0].shape for image in images):
        raise ValueError('Reference JPEG dimensions differ or an image could not be decoded')
    # For three repeats, a channel median commutes with monotonic sRGB
    # linearization. No tone mapping, masking, resampling or local weights.
    median = np.uint8(np.rint(np.median(np.stack(images),axis=0)))
    output.mkdir(parents=True,exist_ok=False)
    cv2.imwrite(str(output/'original-middle-exposure.png'),images[0])
    cv2.imwrite(str(output/'static-median.png'),median)
    height = round(1024*median.shape[0]/median.shape[1])
    panels = []
    for image,label in [(images[0],'Original middle exposure'),(median,f'Median of {len(images)} repeats; no warp / fusion')]:
        resized = cv2.resize(image,(1024,height),interpolation=cv2.INTER_AREA)
        panel = cv2.copyMakeBorder(resized,36,0,0,0,cv2.BORDER_CONSTANT,value=(25,25,25))
        cv2.putText(panel,label,(12,25),cv2.FONT_HERSHEY_SIMPLEX,.6,(255,255,255),1,cv2.LINE_AA)
        panels.append(panel)
    cv2.imwrite(str(output/'comparison.png'),np.concatenate(panels,axis=1))
    report = {'schema':'table-tennis-robot-studio/static-reference-preview/v1',
              'input':str(sidecar.resolve()),'exposureTimeNs':exposure,'iso':[capture['appliedIso'] for capture in selected],
              'sourceFiles':[capture['localFile'] for capture in selected],
              'pixelPolicy':'Every pixel retained; per-channel median across same-exposure repeats; no warping, masking, tone mapping or cross-exposure fusion.',
              'original':'original-middle-exposure.png','median':'static-median.png','comparison':'comparison.png'}
    (output/'manifest.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


def standard_fusion_preview(sidecar: Path, output: Path):
    """Static-bracket baseline using same-exposure medians and stock fusion."""
    source = json.loads(sidecar.read_text())
    captures = source['operation']['captures']
    if len({capture['captureProfile']['configurationHash'] for capture in captures}) != 1:
        raise ValueError('Bracket frames have different geometry profiles')
    groups = {}
    for capture in captures:
        groups.setdefault((capture['appliedExposureTimeNs'],capture['appliedIso']),[]).append(capture)
    if len(groups) < 2:
        raise ValueError('Need distinct exposures for exposure fusion')
    output.mkdir(parents=True,exist_ok=False)
    medians,records = [],[]
    for index,((exposure,iso),group) in enumerate(sorted(groups.items())):
        images = [cv2.imread(str(sidecar.parent/capture['localFile']),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION) for capture in group]
        if len(images) < 2 or any(image is None for image in images):
            raise ValueError('Exposure repeats missing or unreadable')
        median = np.uint8(np.rint(np.median(np.stack(images),axis=0)))
        del images
        filename=f'exposure-{index:02d}-median.png'
        cv2.imwrite(str(output/filename),median)
        medians.append(cv2.cvtColor(median,cv2.COLOR_BGR2RGB))
        records.append({'exposureTimeNs':exposure,'iso':iso,'median':filename,'sourceFiles':[c['localFile'] for c in group]})
    fused,_=fuse_preview(medians,[np.ones(image.shape[:2],bool) for image in medians])
    cv2.imwrite(str(output/'standard-fusion.png'),cv2.cvtColor(fused,cv2.COLOR_RGB2BGR))
    middle=medians[len(medians)//2]
    panels=[]
    for image,label in [(middle,'Middle-exposure median'),(fused,'OpenCV Mertens exposure fusion; stock defaults')]:
        height=round(1024*image.shape[0]/image.shape[1])
        panel=cv2.cvtColor(cv2.resize(image,(1024,height),interpolation=cv2.INTER_AREA),cv2.COLOR_RGB2BGR)
        panel=cv2.copyMakeBorder(panel,36,0,0,0,cv2.BORDER_CONSTANT,value=(25,25,25))
        cv2.putText(panel,label,(12,25),cv2.FONT_HERSHEY_SIMPLEX,.55,(255,255,255),1,cv2.LINE_AA)
        panels.append(panel)
    cv2.imwrite(str(output/'comparison.png'),np.concatenate(panels,axis=1))
    report={'schema':'table-tennis-robot-studio/standard-exposure-fusion/v1','input':str(sidecar.resolve()),
            'method':'cv2.createMergeMertens, installed default weights 1/1/0',
            'preparation':'Unwarped per-channel median at each exposure; all source pixels retained; static bracket assumption',
            'exposures':records,'fused':'standard-fusion.png','comparison':'comparison.png',
            'purpose':'Inspection baseline; table geometry uses separate exposures'}
    (output/'manifest.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sidecar',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--exposure-fusion-only',action='store_true',help='standard Mertens fusion of unwarped same-exposure medians; static bracket inspection')
    parser.add_argument('--reference-preview-only',action='store_true',help='show original beside an unwarped same-exposure median; does not run fusion or fitting')
    parser.add_argument('--width',type=int,default=2048,help='maximum evidence width, 256–2048; denoised outputs retain source dimensions')
    args = parser.parse_args()
    if not 256 <= args.width <= 2048:
        parser.error('--width must be 256–2048')
    cv2.setNumThreads(1)
    if args.reference_preview_only and args.exposure_fusion_only:
        parser.error('choose one inspection mode')
    if args.exposure_fusion_only:
        standard_fusion_preview(args.sidecar,args.output)
        print(json.dumps({'status':'standard-fusion-rendered','output':str(args.output)}))
    elif args.reference_preview_only:
        reference_preview(args.sidecar,args.output)
        print(json.dumps({'status':'reference-rendered','output':str(args.output)}))
    else:
        report = prepare(args.sidecar,args.output,args.width)
        print(json.dumps({'status':report['status'],'elapsedSeconds':report['elapsedSeconds'],'output':str(args.output)}))


if __name__ == '__main__':
    main()
