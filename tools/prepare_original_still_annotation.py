"""Create an annotation workspace from an untouched 4K JPEG and its camera model."""
import argparse
import json
import shutil
from pathlib import Path

import cv2
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('camera', type=Path, help='Pixel-space still camera JSON with fx, fy, cx, cy and OpenCV distortion')
    parser.add_argument('extrinsics', type=Path, help='Seed pose JSON with rotation and positionM in shot table coordinates')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    camera = json.loads(args.camera.read_text())
    extrinsics = json.loads(args.extrinsics.read_text())
    image = cv2.imread(str(args.image), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None or image.shape[:2] != (2160, 3840):
        parser.error('Expected an original native 3840 × 2160 image')
    if (camera['referenceWidth'], camera['referenceHeight']) != (3840, 2160):
        parser.error('Expected intrinsics for the 3840 × 2160 still mode')
    distortion = camera['distortion']
    if len(distortion) != 5:
        parser.error('Expected OpenCV [k1, k2, p1, p2, k3] distortion coefficients')
    rotation = np.asarray(extrinsics['rotation'])
    center = np.asarray(extrinsics['positionM']) - [1.37, 0, 0]
    name = args.image.name
    pose = {
        'table_to_camera_rotation': rotation.tolist(),
        'table_to_camera_translation_metres': (-rotation @ center).tolist(),
        'camera_center_in_table_metres': center.tolist(),
        'estimated_net_centre_sag_m': 0.,
    }
    summary = {
        'dataset': {'image_size': [3840, 2160]},
        'sfm': {
            'camera_model': 'FULL_OPENCV',
            'camera_parameters': [camera[key] for key in ('fx', 'fy', 'cx', 'cy')]
                                 + distortion + [0., 0., 0.],
        },
        'originalStill': True,
    }
    (args.output / 'images').mkdir(parents=True, exist_ok=False)
    shutil.copyfile(args.image, args.output / 'images' / name)
    for filename, value in (
        ('summary.json', summary),
        ('refined_camera_to_table_poses.json', {name: pose}),
        ('sfm_camera_poses.json', {}),
    ):
        (args.output / filename).write_text(json.dumps(value, indent=2) + '\n')


if __name__ == '__main__':
    main()
