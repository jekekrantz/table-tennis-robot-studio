"""Explicit recorded-mode camera geometry for the offline calibration pipeline."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path
import cv2
import numpy as np


def metadata_model(camera, profile):
    """Initial fixed K from Camera2 and the output's centered aspect crop.

    This metadata model is provisional until the mode-transfer checks validate it.
    The current capture path has unrotated JPEG pixels (JPEG_ORIENTATION=0).
    """
    if profile.get('jpegOrientationDeg') != 0:
        raise ValueError('This adapter requires unrotated JPEG pixels; preserve and validate other orientations separately')
    intrinsics = camera.get('intrinsicCalibration')
    if not intrinsics or len(intrinsics) != 5:
        raise ValueError('Camera2 intrinsics unavailable; no fixed focal-length fallback')
    crop = profile.get('cropRegion')
    if not crop or len(crop) != 4:
        raise ValueError('An explicit sensor crop is required')
    left,top,right,bottom = map(float,crop)
    width,height = profile['width'],profile['height']
    sensor_width,sensor_height = right-left,bottom-top
    if sensor_width/sensor_height > width/height:
        cropped_width = sensor_height*width/height
        left += (sensor_width-cropped_width)/2
        sensor_width = cropped_width
    else:
        cropped_height = sensor_width*height/width
        top += (sensor_height-cropped_height)/2
        sensor_height = cropped_height
    sx,sy = width/sensor_width,height/sensor_height
    # Camera2 intrinsic centres use pixel-corner coordinates; OpenCV centres
    # use integer coordinates. Subsequent image-to-image resize uses +.5/- .5.
    sensor_to_pixel = np.array([[sx,0,-left*sx-.5],[0,sy,-top*sy-.5],[0,0,1]],float)
    fx,fy,cx,cy,skew = intrinsics
    sensor_k = np.array([[fx,skew,cx],[0,fy,cy],[0,0,1]],float)
    distortion = camera.get('distortion')
    if distortion is None:
        coefficients = [0,0,0,0]
        distortion_status = 'not-reported; zero coefficients are provisional'
    elif len(distortion) == 5 and abs(distortion[2]) < 1e-12:
        coefficients = [distortion[0],distortion[1],distortion[3],distortion[4]]
        distortion_status = 'Camera2 coefficients; k3 fixed zero'
    else:
        raise ValueError('Nonzero/unknown k3 needs explicit intrinsic validation')
    return {'schema':'table-tennis-robot-studio/camera-model/v1',
            'width':width,'height':height,'pixelOrigin':'top-left pixel center (0,0)',
            'K':(sensor_to_pixel@sensor_k).tolist(),
            'distortionModel':'brown' if any(coefficients) else 'none','distortion':coefficients,
            'pixelToSensor':np.linalg.inv(sensor_to_pixel).tolist(),'displayRotationDeg':0,
            'configurationHash':profile['configurationHash'],'focusDiopters':profile['focusDistanceDiopters'],
            'validity':'provisional metadata model; M3 held-out mode checks pending',
            'provenance':{'intrinsics':'Camera2 LENS_INTRINSIC_CALIBRATION','distortion':distortion_status,
                          'outputCrop':'centered output aspect crop within applied SCALER_CROP_REGION'}}


def compare_mode_intrinsics(camera, profile, fitted_matrix, mode):
    """Compare fitted mode K to Camera2's centered-crop K and infer an equivalent crop.

    The crop inferred from K is only a scale/offset interpretation. It is not a
    Camera2 measurement of sensor readout, binning, or ISP stabilization.
    """
    adapter_profile=dict(profile)
    output_size=profile.get('recordingSize') or profile.get('previewSize') or {}
    adapter_profile.setdefault('width',output_size.get('width'))
    adapter_profile.setdefault('height',output_size.get('height'))
    adapter_profile.setdefault('jpegOrientationDeg',0)
    adapter_profile.setdefault('configurationHash',profile.get('configurationSignature','diagnostic'))
    adapter_profile.setdefault('focusDistanceDiopters',profile.get('focusDistanceDiopters'))
    expected=np.asarray(metadata_model(camera,adapter_profile)['K'],dtype=float)
    fitted=np.asarray(fitted_matrix,dtype=float)
    intrinsics=np.asarray(camera.get('intrinsicCalibration'),dtype=float)
    fx,fy,cx,cy=intrinsics[:4]
    sx,sy=fitted[0,0]/fx,fitted[1,1]/fy
    width,height=float(adapter_profile['width']),float(adapter_profile['height'])
    implied={'left':float(cx-(fitted[0,2]+.5)/sx),
             'top':float(cy-(fitted[1,2]+.5)/sy),
             'width':float(width/sx),'height':float(height/sy)}
    return {'status':'comparison under centered-aspect-crop hypothesis; sensor readout mapping is not independently verified',
            'camera2CenteredCropMatrix':expected.tolist(),'fitMatrix':fitted.tolist(),
            'focalLengthPercentDifferenceFxFy':[float((fitted[i,i]/expected[i,i]-1)*100) for i in (0,1)],
            'principalPointOffsetPx':[float(fitted[i,2]-expected[i,2]) for i in (0,1)],
            'impliedEquivalentSensorWindowPx':implied,
            'impliedWindowMeaning':'equivalent output scale and offset from Camera2 intrinsic coordinates; not measured sensor crop',
            'mode':mode}


def project(points_camera, model):
    points = np.asarray(points_camera,float).reshape(-1,3)
    valid = np.isfinite(points).all(axis=1) & (points[:,2] > 0)
    uv = np.full((len(points),2),np.nan)
    if np.any(valid):
        uv[valid] = cv2.projectPoints(points[valid],np.zeros(3),np.zeros(3),np.asarray(model['K']),np.asarray(model['distortion'],float))[0].reshape(-1,2)
    return uv,valid


def unproject(pixels, model):
    pixels = np.asarray(pixels,float).reshape(-1,1,2)
    normalized = cv2.undistortPoints(pixels,np.asarray(model['K']),np.asarray(model['distortion'],float)).reshape(-1,2)
    return np.column_stack((normalized,np.ones(len(normalized))))


def gravity_prior(sidecar, motion):
    """Use the deployed JS frame convention; retain measured gravity covariance."""
    profile = sidecar['operation']['captures'][0]['captureProfile']
    screen_angle = (profile['sensorOrientationDeg'] - profile['jpegOrientationDeg']) % 360
    # Keep the existing JS camera/device frame adapter authoritative.
    program = "const fs=require('fs');const c=require('./camera-extrinsic-calibration.js');const p=JSON.parse(fs.readFileSync(0,'utf8'));process.stdout.write(JSON.stringify(c.gravityOrientation(p.samples,[],p.angle)));"
    result = subprocess.run(['node','-e',program],input=json.dumps({'samples':motion['samples'],'angle':screen_angle}),
                            cwd=Path(__file__).resolve().parent.parent,text=True,capture_output=True,check=True)
    orientation = json.loads(result.stdout)
    if not orientation:
        raise ValueError('Gravity samples unavailable')
    device = np.array([sample[5:8] for sample in motion['samples'] if sample[0] == 9],float)
    transforms = {
        0:[[1,0,0],[0,-1,0],[0,0,1]], 90:[[0,1,0],[1,0,0],[0,0,1]],
        180:[[-1,0,0],[0,1,0],[0,0,1]], 270:[[0,-1,0],[-1,0,0],[0,0,1]],
    }
    transform = np.array(transforms[screen_angle],float)
    normalized = device @ transform.T
    normalized /= np.linalg.norm(normalized,axis=1)[:,None]
    # The shared projector now uses the physical right/down/forward frame.
    table_up=-np.asarray(orientation['cameraGravity'],float)
    return {'tableUpCamera':table_up.tolist(),
            'gravityCovariance':np.cov(normalized,rowvar=False).tolist(),
            'sampleCount':len(device),'orientation':orientation}


def table_origin_pose(rotation, translation, length=2.74):
    """Convert the prototype's table-center origin to x=0 at the table end."""
    rotation = np.asarray(rotation,float)
    return rotation,np.asarray(translation,float)-rotation@np.array([length/2,0,0])
