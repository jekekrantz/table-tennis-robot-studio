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
