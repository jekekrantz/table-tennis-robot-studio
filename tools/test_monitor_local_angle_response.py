import numpy as np

try:
    from .monitor_camera_calibration import look_at
    from .synthetic_monitor_alignment_dataset import make_dataset
    from .fit_synthetic_monitor_alignment import fit
    from .monitor_view_response import (
        apply_local_angle_response,
        fit_local_angle_response,
        local_surface_view_angles,
        remove_local_angle_response,
    )
except ImportError:  # pragma: no cover
    from monitor_camera_calibration import look_at
    from synthetic_monitor_alignment_dataset import make_dataset
    from fit_synthetic_monitor_alignment import fit
    from monitor_view_response import (
        apply_local_angle_response,
        fit_local_angle_response,
        local_surface_view_angles,
        remove_local_angle_response,
    )


def test_local_angle_response_recovers_black_shift_and_contrast_gain():
    rng = np.random.default_rng(20261204)
    angle_x = rng.uniform(-0.45, 0.45, 3000)
    angle_y = rng.uniform(-0.3, 0.3, 3000)
    expected = rng.choice([0.0, 24.0, 64.0, 128.0, 210.0], size=len(angle_x))
    basis = np.column_stack((angle_x, angle_y, angle_x**2, angle_y**2,
                             angle_x*angle_y))
    black_coefficients = np.array([4.0, -2.0, 3.0, -1.5, 0.8])
    gain_delta = np.array([0.12, -0.07, 0.08, 0.04, -0.03])
    observed = expected + basis @ black_coefficients + expected * (basis @ gain_delta)

    model = fit_local_angle_response(expected, observed, angle_x, angle_y)

    np.testing.assert_allclose(model["blackShiftCoefficients"], black_coefficients,
                               atol=1e-10)
    np.testing.assert_allclose(model["contrastGainDeltaCoefficients"], gain_delta,
                               atol=1e-10)
    np.testing.assert_allclose(model["fitRmsCodes"], 0.0, atol=1e-10)
    probe = np.full((20, 30), 128.0, np.float32)
    ax = np.broadcast_to(np.linspace(-0.4, 0.4, 30), probe.shape)
    ay = np.broadcast_to(np.linspace(-0.2, 0.2, 20)[:, None], probe.shape)
    corrected = apply_local_angle_response(probe, ax, ay, model)
    assert corrected.shape == probe.shape
    assert np.ptp(corrected) > 0.0


def test_local_angle_response_inverse_recovers_pre_angle_codes():
    model={"blackShiftCoefficients":[.7,-.3,.12,.08,.04],
           "contrastGainDeltaCoefficients":[.03,-.02,.01,-.006,.004]}
    yy,xx=np.mgrid[-.25:.26:.1,-.35:.36:.1]
    expected=80.+40.*xx-15.*yy
    observed=apply_local_angle_response(expected,xx,yy,model)
    restored=remove_local_angle_response(observed,xx,yy,model)
    np.testing.assert_allclose(restored,expected,atol=1e-5)


def test_curved_surface_angles_are_local_and_signed():
    rvec, tvec = look_at(np.array([0.0, 0.0, -500.0]), np.zeros(3))
    x = np.array([[0.0, 49.5, 99.0]], dtype=np.float32)
    y = np.full_like(x, 49.5)
    angle_x, angle_y, valid = local_surface_view_angles(
        x, y, rvec, tvec, (100, 100), (800.0, 300.0), 3800.0)
    assert valid.all()
    assert abs(float(angle_x[0, 1])) < 1e-6
    assert angle_x[0, 0] > 0
    assert angle_x[0, 2] < 0
    assert np.max(np.abs(angle_y)) < 1e-6


def test_synthetic_local_angle_response_runs_through_direct_optimizer(tmp_path):
    model = {"schema": "monitor-local-angle-response/v1",
             "angleUnits": "radians",
             "basis": ["horizontalRad", "verticalRad", "horizontalSquaredRad2",
                       "verticalSquaredRad2", "horizontalVerticalRad2"],
             "blackShiftCoefficients": [4.0, -1.0, 0.0, 0.0, 0.0],
             "contrastGainDeltaCoefficients": [0.12, -0.02, 0.0, 0.0, 0.0],
             "normalIncidenceBlackShift": 0.0, "normalIncidenceGain": 1.0}
    dataset = tmp_path / "local-angle-dataset"
    make_dataset(dataset, display_size=(240, 100), camera_size=(160, 90),
                 positions=4, frames=2, seed=20261204, sigma_px=0.4,
                 frame_noise_sigma=0.0, pose_error_scale=0.0,
                 camera_error_scale=0.3, local_angle_model=model)

    report = fit(dataset, tmp_path / "fit", bands=(1,), stride=8, max_nfev=3,
                 training_poses=(1, 2, 3), evaluate_holdout_local=False,
                 optimizer_backend="scipy", local_angle_response_model=model)
    baseline = fit(dataset, tmp_path / "baseline", bands=(1,), stride=8, max_nfev=3,
                   training_poses=(1, 2, 3), evaluate_holdout_local=False,
                   optimizer_backend="scipy")

    assert report["optimizerBackend"] == "scipy"
    assert report["localAngleResponseModel"] == model
    assert report["finalRmsCode"] < report["initialRmsCode"]
    assert report["finalHeldOutPoseRmsCode"] < baseline["finalHeldOutPoseRmsCode"]


def test_native_ceres_applies_local_angle_response(tmp_path):
    from tools.monitor_direct_cpp.backend import load_native_backend

    try:
        load_native_backend()
    except RuntimeError as error:
        import pytest
        pytest.skip(str(error))
    model = {"schema": "monitor-local-angle-response/v1",
             "angleUnits": "radians",
             "basis": ["horizontalRad", "verticalRad", "horizontalSquaredRad2",
                       "verticalSquaredRad2", "horizontalVerticalRad2"],
             "blackShiftCoefficients": [4.0, -1.0, 0.0, 0.0, 0.0],
             "contrastGainDeltaCoefficients": [0.12, -0.02, 0.0, 0.0, 0.0],
             "normalIncidenceBlackShift": 0.0, "normalIncidenceGain": 1.0}
    dataset = tmp_path / "native-local-angle-dataset"
    make_dataset(dataset, display_size=(240, 100), camera_size=(160, 90),
                 positions=4, frames=2, seed=20261204, sigma_px=0.4,
                 frame_noise_sigma=0.0, pose_error_scale=0.0,
                 camera_error_scale=0.3, local_angle_model=model)

    report = fit(dataset, tmp_path / "native-fit", bands=(1,), stride=8,
                 max_nfev=3, training_poses=(1, 2, 3),
                 evaluate_holdout_local=False, optimizer_backend="cpp",
                 num_threads=2, local_angle_response_model=model)
    baseline = fit(dataset, tmp_path / "native-baseline", bands=(1,), stride=8,
                   max_nfev=3, training_poses=(1, 2, 3),
                   evaluate_holdout_local=False, optimizer_backend="cpp",
                   num_threads=2)

    assert report["optimizerBackend"] == "cpp"
    assert report["nativeOptimizer"]["usable"]
    assert report["nativeOptimizer"]["numThreads"] == 2
    assert report["localAngleResponseModel"] == model
    assert report["finalRmsCode"] < report["initialRmsCode"]
    assert report["finalHeldOutPoseRmsCode"] < baseline["finalHeldOutPoseRmsCode"]


def test_native_local_angle_response_transfers_to_noisy_supersampled_captures(tmp_path):
    from tools.monitor_direct_cpp.backend import load_native_backend

    try:
        load_native_backend()
    except RuntimeError as error:
        import pytest
        pytest.skip(str(error))
    model = {"schema": "monitor-local-angle-response/v1",
             "angleUnits": "radians",
             "basis": ["horizontalRad", "verticalRad", "horizontalSquaredRad2",
                       "verticalSquaredRad2", "horizontalVerticalRad2"],
             "blackShiftCoefficients": [4.0, -1.0, 0.0, 0.0, 0.0],
             "contrastGainDeltaCoefficients": [0.12, -0.02, 0.0, 0.0, 0.0],
             "normalIncidenceBlackShift": 0.0, "normalIncidenceGain": 1.0}
    dataset = tmp_path / "supersampled-local-angle-dataset"
    make_dataset(dataset, display_size=(240, 100), camera_size=(160, 90),
                 positions=4, frames=8, seed=20261205, sigma_px=0.4,
                 frame_noise_sigma=2.0, pose_error_scale=0.0,
                 camera_error_scale=0.3, capture_renderer="supersampled-2x",
                 local_angle_model=model)

    common = dict(bands=(1,), stride=8, max_nfev=5,
                  training_poses=(1, 2, 3), evaluate_holdout_local=False,
                  optimizer_backend="cpp", num_threads=2)
    report = fit(dataset, tmp_path / "native-angle-fit",
                 local_angle_response_model=model, **common)
    baseline = fit(dataset, tmp_path / "native-identity-fit", **common)

    assert report["nativeOptimizer"]["termination"] == "CONVERGENCE"
    assert report["finalHeldOutPoseRmsCode"] < 1.0
    assert report["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"] < 0.01
    assert report["finalHeldOutPoseRmsCode"] < 0.3 * baseline["finalHeldOutPoseRmsCode"]
    assert (report["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"] <
            0.4 * baseline["finalHeldOutPoseOverlayGridError"]["pooledRmsPx"])
