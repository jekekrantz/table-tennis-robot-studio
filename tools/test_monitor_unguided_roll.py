import base64
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from tools.monitor_camera_calibration import (
    Capture, Guide, Pattern, UNGUIDED_STILL_SECONDS, same_unguided_position,
    same_unguided_view, target_pose,
)


@pytest.mark.parametrize("roll", [-127, -42, 0, 89, 90, 91, 135, 179])
def test_unguided_pose_keeps_arbitrary_roll_and_groups_same_camera_center(roll):
    pattern = Pattern((1280,720), [798,335], 3800, 0)
    camera = np.array([[650,0,320],[0,650,180],[0,0,1.]], dtype=float)
    center = np.array([12.,15.,-600.])
    axis = np.deg2rad(roll)
    rotation = cv2.Rodrigues(np.array([0.,0.,axis]))[0]
    rvec = np.array([0.,0.,axis])
    markers = dict()
    for identifier, corners in pattern.corners.items():
        points = cv2.projectPoints(corners, rvec, -rotation @ center, camera, None)[0].reshape(4,2)
        if np.all((points>=3) & (points<[637,357])):
            markers[identifier] = points
    recovered = target_pose(pattern, markers, camera)
    assert recovered is not None
    np.testing.assert_allclose(recovered["center"], center, atol=1e-2)
    np.testing.assert_allclose(cv2.Rodrigues(recovered["rotation"])[0], rotation, atol=1e-4)
    base = {"center":center, "rotation":np.zeros(3)}
    assert same_unguided_position(recovered, base)
    assert same_unguided_view(recovered, base) == (abs(roll) < 9)


def test_unguided_preview_retains_native_marker_coordinates():
    pattern = Pattern((640,360), [798,335], 3800, 0)
    sideways = cv2.rotate(pattern.image, cv2.ROTATE_90_CLOCKWISE)
    ok, encoded = cv2.imencode(".png", sideways)
    assert ok
    camera = Capture(SimpleNamespace(unguided=True, photo_focus=None))
    camera.command = lambda _: {"image":base64.b64encode(encoded).decode()}
    image, markers = camera.preview(pattern)
    np.testing.assert_array_equal(image, sideways)
    assert len(markers) >= 8
    edge = next(iter(markers.values()))[1] - next(iter(markers.values()))[0]
    assert abs(edge[0]) < 1 and edge[1] > 0


def test_unguided_countdown_starts_after_one_second(monkeypatch):
    guide = Guide.__new__(Guide)
    guide.args = SimpleNamespace(unguided=True)
    guide.stable_since = None
    guide.message = lambda *args, **kwargs: None
    starts = []
    guide.start = lambda: starts.append(True)
    now = iter([10.,10.99,11.])
    monkeypatch.setattr("tools.monitor_camera_calibration.time.monotonic", lambda: next(now))
    guide.check_steady(True)
    guide.check_steady(True)
    assert not starts
    guide.check_steady(True)
    assert UNGUIDED_STILL_SECONDS == 1 and starts == [True]
