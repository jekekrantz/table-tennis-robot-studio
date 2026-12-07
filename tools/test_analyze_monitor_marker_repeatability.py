import numpy as np

from tools.analyze_monitor_marker_repeatability import sample_indices, summarize_frames


def test_common_translation_removed_and_object_points_preserved():
    object_corners = {i: np.arange(12, dtype=float).reshape(4, 3) + i * 20
                      for i in range(3)}
    shifts = np.array([[0., 0.], [1., -2.], [3., 1.]])
    frames = [{i: np.arange(8, dtype=float).reshape(4, 2) + i * 15 + shift
               for i in object_corners} for shift in shifts]
    result = summarize_frames(frames, object_corners)
    assert result["cornerCount"] == 12
    assert result["pairCount"] == 36
    assert result["degreesOfFreedom"] == 24
    assert np.allclose(result["translationRemovedCovariancePx2"], 0)
    assert np.trace(result["rawCovariancePx2"]) > 0
    assert np.allclose(result["frames"][2]["globalTranslationPx"],
                       shifts[2] - np.median(shifts, axis=0))
    assert result["corners"][0]["objectPointMm"] == object_corners[0][0].tolist()


def test_missing_detections_and_known_corner_variation():
    obj = {0: np.zeros((4, 3)), 1: np.ones((4, 3))}
    frames = [{0: np.zeros((4, 2)), 1: np.ones((4, 2))} for _ in range(3)]
    frames[1] = {0: frames[1][0].copy(), 1: frames[1][1].copy()}
    frames[1][0][0, 0] = 3
    del frames[2][1]
    result = summarize_frames(frames, obj)
    assert result["cornerCount"] == 8
    assert result["pairCount"] == 16
    assert result["degreesOfFreedom"] == 12
    assert np.allclose(result["corners"][0]["covarianceTranslationRemovedPx2"], [[3, 0], [0, 0]])
    assert np.allclose(result["translationRemovedCovariancePx2"], [[0.5, 0], [0, 0]])
    assert sample_indices(73) == [18, 25, 32, 40, 47, 54, 62]
