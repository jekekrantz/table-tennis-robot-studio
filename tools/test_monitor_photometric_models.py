"""Synthetic acceptance checks for portable monitor-camera calibration models."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path
import struct
import zlib
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from scipy.stats import gennorm

from tools.monitor_camera_calibration import (
    Capture,
    CaptureMotionRejected,
    Guide,
    _fit_marker_psf,
    _fit_marker_psf_covariance,
    _summarize_psf_views,
    _exposure_repeatability,
    estimate_effective_psf,
    _gaussian_covariance_kernel,
    fit_fixed_iso_exposure_powerlaw,
    fit_exposure_response_model_comparison,
    displayed_code_response_luts,
    powerlaw_response_luts,
    write_capture_integrity,
    refresh_dataset_integrity,
    surface_points,
    _audit_capture_timing,
    calibration_bundle,
    photometric_capture_plan,
    direct_alignment_capture_plan,
    probe_video,
    externalize_calibration_model_sidecars,
    _renderer_contract_record,
)
from tools.monitor_calibration_contract import (
    build_evaluator_contract,
    decode_recorded_code,
    decode_relative_response,
    encode_relative_linear,
    encode_relative_exposure,
    generalized_gaussian_pdf,
)
from tools.monitor_photometric_models import (
    _fit_ggd_cells,
    _temporal_residuals,
    _independent_repeat_reference_diagnostics,
    _register_and_compensate_stack,
    compare_noise_conditioning_models,
    _shading_overlap_diagnostics,
    _fit_shading,
    _validate_local_angle_by_pose,
    _validate_shading_by_pose,
    _flat_observations,
    _slanted_edge_profile_mtf,
    _ray_maps,
    _processing_profile_id,
    decode_yuv420_zlib,
    render_monitor_target,
    fit_noise_ggd,
    evaluate_noise_model,
    evaluate_noise_model_arrays,
    ggd_cdf,
    ggd_quantile,
    _grouped_ggd_validation,
    noise_feature_bins,
    normalized_ggd_nll,
    quantized_ggd_nll,
)
from tools.combine_monitor_calibrations import (
    combine,
    load_dataset,
    require_compatible,
    verify_dataset_integrity,
)
from tools.diagnose_monitor_calibration import MODELS, independent_final_validation, main as diagnose_main


def _write_yuv420_fixture(path, width, height, frames, magic=0x59555631):
    payload=bytearray(struct.pack(">III",magic,width,height))
    for timestamp,planes in frames:
        payload.extend(struct.pack(">QI",timestamp,len(planes)))
        for row_stride,pixel_stride,data in planes:
            data=bytes(data)
            payload.extend(struct.pack(">III",row_stride,pixel_stride,len(data)))
            payload.extend(data)
    path.write_bytes(zlib.compress(payload))
    return path


def _simulated_photometric_guide(folder, fail_prefix=None):
    folder.mkdir(parents=True,exist_ok=True)
    calls=[]
    restored=[]
    class Root:
        def after(self,_delay,callback):callback()
    class CaptureStub:
        def _tracking_clip(self,prefix,capture_folder,focus,exposure_us,iso,*,duration,high_speed,
                           lossless_yuv=False):
            calls.append({"prefix":prefix,"focus":focus,"exposureUs":exposure_us,"iso":iso,
                          "duration":duration,"highSpeed":high_speed,"losslessYuv":lossless_yuv})
            if high_speed and prefix==fail_prefix:
                raise RuntimeError("synthetic production clip failure")
            video_path=capture_folder/f"{prefix}.mp4"
            video_path.write_bytes(prefix.encode())
            profile={"focusDistanceDiopters":focus,"exposureTimeNs":int(exposure_us*1000),"iso":iso}
            result={"videoPath":str(video_path),"profile":profile,
                    "record":{"frameMetadata":{"frames":[]}},"videoMetadata":{"status":"available"}}
            if lossless_yuv:
                yuv_path=capture_folder/f"{prefix}.yuvz"
                yuv_path.write_bytes(b"synthetic-yuv")
                frames=5 if ("flat-048" in prefix or "band-01-texture-01" in prefix) else 12
                result.update({"yuvPath":str(yuv_path),"losslessYuv":{"frames":frames,"error":None}})
            return result
        def status(self,*_args):pass
    guide=Guide.__new__(Guide)
    guide.size=(128,72)
    guide.args=SimpleNamespace(video_focus=None)
    guide.capture=CaptureStub()
    guide.root=Root()
    guide.finish_requested=False
    guide.draw=lambda pattern:restored.append(pattern)
    guide.show_photometric_target=lambda *_args:None
    return guide,calls,restored


def _padded_yuv420_planes():
    y_rows=((10,11,12,13,240,241),(20,21,22,23,242,243),
            (30,31,32,33,244,245),(40,41,42,43,246,247))
    u_rows=((50,250,51,251),(60,252,61,253))
    v_rows=((70,248,71,249),(80,246,81,247))
    return [
        (6,1,bytes(value for row in y_rows for value in row)),
        (4,2,bytes(value for row in u_rows for value in row)),
        (4,2,bytes(value for row in v_rows for value in row)),
    ]


def _synthetic_geometry_views(pose_ids,camera_matrix,distortion):
    marker_centers=[(column*85.-127.5,row*85.-42.5)
                    for row in range(2) for column in range(4)]
    marker_corners=np.asarray([[-10.,-10.,0.],[10.,-10.,0.],[10.,10.,0.],[-10.,10.,0.]],
                              dtype=np.float32)
    objects=np.concatenate([marker_corners+np.asarray([x,y,0.],dtype=np.float32)
                            for x,y in marker_centers])
    views=[]
    for pose in pose_ids:
        local=int(pose)%11
        rotation=np.asarray([-.08+.016*local,.07-.013*local,.012*local],dtype=np.float64)
        translation=np.asarray([((local%3)-1)*18.,((local%4)-1.5)*12.,760.+local*9.],dtype=np.float64)
        image=cv2.projectPoints(objects,rotation,translation,camera_matrix,distortion)[0].reshape(-1,2)
        views.append({"pose":int(pose),"object":objects.copy(),"image":image.astype(np.float32),
                      "size":(1280,720)})
    return views


def test_yuv420_decoder_preserves_padded_y_and_interleaved_chroma_planes(tmp_path):
    planes=_padded_yuv420_planes()
    path=_write_yuv420_fixture(tmp_path/"planes.yuvz",4,4,[(123456,planes)])
    decoded=decode_yuv420_zlib(path)

    assert (decoded["width"],decoded["height"],decoded["frameCount"])==(4,4,1)
    frame=decoded["frames"][0]
    assert frame["timestampNs"]==123456
    np.testing.assert_array_equal(frame["y"],[[10,11,12,13],[20,21,22,23],
                                               [30,31,32,33],[40,41,42,43]])
    np.testing.assert_array_equal(frame["planes"][1]["samples"],[[50,51],[60,61]])
    np.testing.assert_array_equal(frame["planes"][2]["samples"],[[70,71],[80,81]])
    for descriptor,(_,_,raw_data) in zip(frame["planes"],planes):
        assert descriptor["data"]==raw_data
        assert descriptor["byteLength"]==len(raw_data)
    assert [(plane["rowStride"],plane["pixelStride"]) for plane in frame["planes"]]==[
        (6,1),(4,2),(4,2)]


def test_yuv420_decoder_rejects_bad_magic_truncated_header_and_duplicate_timestamps(tmp_path):
    planes=_padded_yuv420_planes()
    bad_magic=_write_yuv420_fixture(tmp_path/"bad-magic.yuvz",4,4,[(1,planes)],magic=0)
    with pytest.raises(ValueError,match="Bad YUV1 magic"):
        decode_yuv420_zlib(bad_magic)

    truncated=tmp_path/"truncated.yuvz"
    truncated.write_bytes(zlib.compress(struct.pack(">III",0x59555631,4,4)+b"\x00"*8))
    with pytest.raises(ValueError,match="Truncated YUV frame header"):
        decode_yuv420_zlib(truncated)

    duplicate=_write_yuv420_fixture(tmp_path/"duplicate.yuvz",4,4,
                                    [(9,planes),(9,planes)])
    with pytest.raises(ValueError,match="strictly increasing"):
        decode_yuv420_zlib(duplicate)


def test_yuv420_decoder_handles_odd_dimensions_and_rejects_invalid_frame_options(tmp_path):
    planes=[(4,1,bytes([1,2,3,240,4,5,6,241,7,8,9,242])),
            (3,2,bytes([10,250,11,12,251,13])),
            (3,2,bytes([20,240,21,22,241,23]))]
    path=_write_yuv420_fixture(tmp_path/"odd-size.yuvz",3,3,[(10,planes)])
    decoded=decode_yuv420_zlib(path)
    np.testing.assert_array_equal(decoded["frames"][0]["y"],[[1,2,3],[4,5,6],[7,8,9]])
    np.testing.assert_array_equal(decoded["frames"][0]["planes"][1]["samples"],[[10,11],[12,13]])
    for max_frames in (0,-1,1.5,True):
        with pytest.raises(ValueError,match="max_frames"):
            decode_yuv420_zlib(path,max_frames=max_frames)


@pytest.mark.parametrize("bad_planes",[
    [(3,1,b"\x00"*24),(4,2,b"\x00"*8),(4,2,b"\x00"*8)],
    [(6,1,b"\x00"*21),(4,2,b"\x00"*8),(4,2,b"\x00"*8)],
    [(6,1,b"\x00"*24),(4,2,b"\x00"*6),(4,2,b"\x00"*8)],
])
def test_yuv420_decoder_rejects_invalid_plane_strides_and_short_buffers(tmp_path,bad_planes):
    path=_write_yuv420_fixture(tmp_path/"invalid-plane.yuvz",4,4,[(1,bad_planes)])
    with pytest.raises(ValueError,match="plane|buffer"):
        decode_yuv420_zlib(path)


def test_curved_screen_ray_map_preserves_top_left_display_coordinates():
    camera_size=(1280,720)
    display_size=(3440,1440)
    display_mm=(798.,335.)
    points=np.asarray([[1720,240],[1720,1200],[860,240],[2580,1200],
                       [1200,700],[2240,700],[1200,740],[2240,740]],dtype=np.float64)
    object_points=surface_points(points,display_size,display_mm,3800.)
    camera_matrix=np.asarray([[900.,0.,639.5],[0.,900.,359.5],[0.,0.,1.]])
    distortion=np.zeros(5,dtype=np.float64)
    image_points=cv2.projectPoints(object_points,np.zeros(3),np.asarray([0.,0.,500.]),
                                   camera_matrix,distortion)[0].reshape(-1,2)
    view={"object":object_points,"image":image_points,"size":camera_size,"pose":0}

    map_x,map_y,valid=_ray_maps(view,camera_matrix,distortion,
                                {"radiusMm":3800.,"mm":display_mm,
                                 "geometry":[*display_size,0,0]},camera_size)

    sampled=[]
    for (expected_x,expected_y),(camera_x,camera_y) in zip(points,image_points):
        x,y=np.rint([camera_x,camera_y]).astype(int)
        assert valid[y,x]
        sampled.append([map_x[y,x],map_y[y,x]])
    np.testing.assert_allclose(sampled,points,atol=4.)


def test_normalized_ggd_nll_matches_scipy_density():
    residuals = np.asarray([-3.2, -0.5, 0.0, 0.75, 4.1])
    mu, alpha, beta = 0.3, 1.7, 1.35
    expected = -gennorm.logpdf(residuals, beta, loc=mu, scale=alpha)
    np.testing.assert_allclose(normalized_ggd_nll(residuals,mu,alpha,beta,"none"),expected,rtol=1e-12)


def test_quantized_ggd_nll_matches_probability_mass_and_broadcasts_parameters():
    residuals=np.asarray([-1.,0.,1.])
    mu=np.asarray([-.2,0.,.3])
    alpha=np.asarray([.8,1.1,1.4])
    beta=np.asarray([1.2,2.,.75])
    losses=quantized_ggd_nll(residuals,mu,alpha,beta,1.,reduction="none")
    expected=[]
    for value,location,scale,shape in zip(residuals,mu,alpha,beta):
        mass=(gennorm.cdf(value+.5,shape,loc=location,scale=scale)
              -gennorm.cdf(value-.5,shape,loc=location,scale=scale))
        expected.append(-np.log(mass))
    np.testing.assert_allclose(losses,expected,rtol=1e-11,atol=1e-11)
    assert np.isfinite(quantized_ggd_nll(np.asarray([-1000.,0.,1000.]),0.,1.,2.,1.,"none")).all()
    with pytest.raises(ValueError,match="finite with positive"):
        quantized_ggd_nll([0.],0.,0.,2.)


def test_exposure_transfer_reference_evaluators_respect_measured_support():
    contract=build_evaluator_contract()["numericalTestVectors"]
    forward=contract["exposureTransferForward"]
    curve=forward["channelCurve"]
    result=encode_relative_exposure(curve,forward["exposureTimeRatio"])
    assert result["value"]==pytest.approx(forward["expectedRelativeResponse"])
    inverse=contract["exposureTransferInverse"]
    decoded=decode_relative_response(inverse["channelCurve"],inverse["relativeResponse"])
    assert decoded["value"]==pytest.approx(inverse["expectedExposureTimeRatio"])
    assert encode_relative_exposure(curve,.01,outside="clip")["clipped"] is True
    assert encode_relative_exposure(curve,.01,outside="invalid")["value"] is None
    with pytest.raises(ValueError,match="outside supported range"):
        encode_relative_exposure(curve,.01)


def test_ggd_cdf_and_quantile_are_consistent_and_normalized():
    mu, alpha, beta = -.3, 1.7, 1.25
    probabilities = np.asarray([.001,.05,.25,.5,.75,.95,.999])
    quantiles = ggd_quantile(probabilities,mu,alpha,beta)
    np.testing.assert_allclose(ggd_cdf(quantiles,mu,alpha,beta),probabilities,atol=1e-11)
    assert float(ggd_cdf(np.asarray([np.inf]),mu,alpha,beta)[0]) == pytest.approx(1.)
    assert float(ggd_cdf(np.asarray([-np.inf]),mu,alpha,beta)[0]) == pytest.approx(0.)


def test_temporal_noise_reference_uses_every_frame_and_compares_blocks():
    offsets=np.asarray([0.,1.,-1.,2.,-2.,.5],dtype=np.float32)
    stack=np.asarray([np.full((8,8),20.+value,dtype=np.float32) for value in offsets])
    residuals,block_residuals,diagnostics=_temporal_residuals(stack,2,np.ones((4,4),dtype=bool),blocks=3)
    assert len(residuals)==len(stack)
    assert len(block_residuals)==len(stack)
    assert all(len(frame)==16 for frame in residuals)
    assert all(len(frame)==16 for frame in block_residuals)
    assert diagnostics["leaveOneFrameOut"]["samples"]==len(stack)*16
    assert diagnostics["leaveOneTemporalBlockOut"]["samples"]==len(stack)*16
    assert diagnostics["temporalBlocks"]==3


def test_independent_repeat_reference_reports_same_pose_target_disagreement():
    features=np.asarray([[2,1,1],[2,1,1],[2,2,1]],dtype=np.int32)
    common={"pose":3,"target":"flat-096","captureProfile":"high-speed-h264|base",
            "positions":np.asarray([10,11,12]),"features":features}
    first={**common,"repeatIndex":1,"sourceClipPath":"first.mp4",
           "medianValues":np.asarray([10.,20.,30.])}
    second={**common,"repeatIndex":2,"sourceClipPath":"second.mp4",
            "medianValues":np.asarray([12.,22.,29.])}
    result=_independent_repeat_reference_diagnostics([first,second])
    assert result["status"]=="estimated"
    assert result["repeatPairs"]==1 and result["samples"]==3
    assert result["biasCode"]==pytest.approx(-1.)
    assert result["maeCode"]==pytest.approx(5./3.)
    assert result["rmsCode"]==pytest.approx(np.sqrt(3.))
    assert result["byRepeatPair"][0]["conditioningIntensityBins"][0]["intensityBin"]==2
    missing=_independent_repeat_reference_diagnostics([first])
    assert missing["status"]=="unavailable" and missing["repeatPairs"]==0


def test_motion_brightness_diagnostic_recovers_global_shift_and_gain_without_fitting_them_as_noise():
    height,width=160,192
    expected=np.full((height,width),48,dtype=np.float32)
    for index,value in enumerate((32,72,112,152,192,232)):
        expected[:,index*width//6:(index+1)*width//6]=value
    cv2.line(expected,(20,20),(175,140),100,4)
    shift=np.asarray([[1,0,1.25],[0,1,-.75]],dtype=np.float32)
    observed=cv2.warpAffine(expected,shift,(width,height),flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REFLECT)
    observed=1.08*observed+5.
    stack=np.stack([observed.copy() for _ in range(5)])
    valid=np.ones((height,width),dtype=bool)
    valid[:8]=False;valid[-8:]=False;valid[:,:8]=False;valid[:,-8:]=False

    _,compensated,_,diagnostics=_register_and_compensate_stack(stack,expected,valid,step=2)
    frame=diagnostics["perFrame"][0]
    assert frame["registrationStatus"]=="estimated"
    np.testing.assert_allclose(np.abs(frame["alignmentWarpTranslationPx"]),[1.25,.75],atol=.12)
    assert frame["fittedGain"]==pytest.approx(1.08,abs=.02)
    assert frame["fittedOffsetCode"]==pytest.approx(5.,abs=1.)
    assert frame["registeredAndBrightnessCompensatedResidual"]["stdCode"] < \
        frame["rawResidual"]["stdCode"]*.5
    assert diagnostics["trainingUses"].startswith("diagnostic comparison only")
    assert diagnostics["summary"]["residualCorrelationBeforeCompensation"][
        "temporalLagCorrelationBySampledFrame"]["1"] is not None


def test_global_translation_is_reported_unavailable_for_a_uniform_field():
    expected=np.full((64,80),96,dtype=np.float32)
    stack=np.stack([expected,expected,expected])
    registered,compensated,valid,diagnostics=_register_and_compensate_stack(
        stack,expected,np.ones_like(expected,dtype=bool),step=4)
    assert all(item["registrationStatus"]=="unavailable-flat-target" for item in diagnostics["perFrame"])
    assert diagnostics["summary"]["alignmentWarpTranslationMedianAbsPx"] is None
    assert np.isfinite(registered).all() and np.isfinite(compensated).all() and valid.all()


def test_direct_target_renderer_applies_calibrated_response_and_shading_maps():
    source = np.tile(np.asarray([0, 16, 128, 255], dtype=np.float32), (4, 1))
    yy, xx = np.mgrid[:4, :4].astype(np.float32)
    model = {"levels": [16, 128, 232], "response": {"16": 8, "128": 80, "232": 200},
             "blackCode": 7, "screenMap": [[2, 2], [2, 2]],
             "cameraMap": [[0.5, 0.5], [0.5, 0.5]]}
    rendered = render_monitor_target(source, xx, yy, (4, 4), photometric_model=model)
    expected = np.tile(np.asarray([7, 15, 87, 207], dtype=np.float32), (4, 1))
    assert np.allclose(rendered, expected)


def test_shading_overlap_marks_single_pose_nonidentifiable_and_cross_pose_overlap_candidate():
    screen=np.arange(100,dtype=np.int32)
    single=_shading_overlap_diagnostics([{"pose":0,"screenBin":screen,"cameraBin":screen.copy()}])
    assert single["status"]=="not-identifiable-one-pose"
    assert single["activeBipartiteGraphComponents"]==100
    assert single["separationCandidate"] is False

    multiple=_shading_overlap_diagnostics([
        {"pose":0,"screenBin":screen,"cameraBin":screen.copy()},
        {"pose":1,"screenBin":screen,"cameraBin":(screen+1)%len(screen)},
    ])
    assert multiple["status"]=="overlap-supports-candidate-decomposition"
    assert multiple["activeBipartiteGraphComponents"]==1
    assert multiple["separationCandidate"] is True
    assert multiple["mapCoverageAdequate"] is False


def test_synthetic_shading_maps_recover_with_cross_pose_overlap_and_hold_out_pose():
    count=64*36
    index=np.arange(count,dtype=np.int32)
    x,y=index%64,index//64
    screen_log=.10*np.sin(2*np.pi*x/64)+.08*np.cos(2*np.pi*y/36)
    screen_log-=np.mean(screen_log)
    camera_log=.08*np.sin(2*np.pi*(x+3)/64)+.06*np.sin(2*np.pi*y/36)
    camera_log-=np.mean(camera_log)
    screen_map=np.exp(screen_log)
    camera_map=np.exp(camera_log)
    levels=(16,48,96,144,192,232)
    records=[]
    for pose,offset in enumerate((0,1,77)):
        camera_bins=(index+offset)%count
        for level in levels:
            records.append({"pose":pose,"level":level,"screenBin":index,
                            "cameraBin":camera_bins,
                            "y":8.+level*.55*screen_map[index]*camera_map[camera_bins],
                            "capture":f"pose-{pose}-level-{level}"})

    fitted=_fit_shading(records,8.,iteration_limit=120)
    assert fitted["logResidualRms"]<.002
    assert np.corrcoef(screen_log,np.log(fitted["screenMap"].ravel()))[0,1]>.99
    assert np.corrcoef(camera_log,np.log(fitted["cameraMap"].ravel()))[0,1]>.99
    validation=_validate_shading_by_pose(records,black_candidates=(8.,),iteration_limit=70)
    assert validation["status"]=="estimated"
    assert validation["scoredPoseCount"]==3
    assert validation["pooledLogLumaRms"]<.02
    overlap=_shading_overlap_diagnostics(records)
    assert overlap["mapCoverageAdequate"] is True


def test_synthetic_capture_local_angle_fit_improves_held_out_pose_prediction():
    from tools.monitor_view_response import apply_local_angle_response
    from tools.monitor_photometric_models import _fit_angle_and_shading_records

    count=64*36
    index=np.arange(count,dtype=np.int32)
    x=(index%64)/63.-.5
    y=(index//64)/35.-.5
    screen=np.exp(.025*np.sin(2*np.pi*x)+.018*np.cos(2*np.pi*y))
    camera=np.exp(.02*np.sin(2*np.pi*y)+.01*np.cos(2*np.pi*x))
    response={"blackShiftCoefficients":[3.,-2.,1.5,1.,.8],
              "contrastGainDeltaCoefficients":[.12,-.07,.08,.04,-.03]}
    levels=(0,16,48,96,144,192,232)
    shifts=((-0.18,-0.12),(0.18,0.12),(-0.18,0.12),(0.18,-0.12))
    rng=np.random.default_rng(16)
    records=[]
    for pose,(dx,dy) in enumerate(shifts):
        angle_x=.42*x+dx+.05*y
        angle_y=.32*y+dy-.03*x
        camera_bins=np.roll(index,pose*173)
        for level in levels:
            signal=(np.zeros(count,dtype=np.float32) if level==0 else
                    (level*.55*screen).astype(np.float32))
            observed=8.+camera[camera_bins]*apply_local_angle_response(
                signal,angle_x,angle_y,response)
            observed=(observed+rng.normal(0.,.03,count)).astype(np.float32)
            records.append({"pose":pose,"level":level,"screenBin":index,
                            "cameraBin":camera_bins,"y":observed,
                            "angleX":angle_x.astype(np.float32),"angleY":angle_y.astype(np.float32),
                            "capture":f"pose-{pose}-level-{level}"})

    validation=_validate_local_angle_by_pose(records,iteration_limit=70)
    assert validation["status"]=="estimated"
    assert validation["scoredPoseCount"]==4
    assert validation["localAngle"]["rmsCode"] < .95*validation["baseline"]["rmsCode"]
    assert abs(validation["localAngle"]["biasCode"]) < abs(validation["baseline"]["biasCode"])
    improving=sum(fold["localAngle"]["rmsCode"] < fold["baseline"]["rmsCode"]
                  for fold in validation["poses"] if fold["status"]=="scored")
    assert improving>=3
    fitted_angle, _ = _fit_angle_and_shading_records(records, iteration_limit=70)
    assert fitted_angle["contrastSampleCount"] > 0
    assert np.isfinite(fitted_angle["contrastFitRmsCodes"])


def test_synthetic_capture_local_angle_uses_nonzero_floor_code_as_black_anchor():
    from tools.monitor_view_response import apply_local_angle_response
    from tools.monitor_photometric_models import _fit_angle_and_shading_records

    count = 64 * 36
    index = np.arange(count, dtype=np.int32)
    x = (index % 64) / 63. - .5
    y = (index // 64) / 35. - .5
    screen = np.exp(.018 * np.sin(2 * np.pi * x) + .014 * np.cos(2 * np.pi * y))
    camera = np.exp(.015 * np.sin(2 * np.pi * y) + .01 * np.cos(2 * np.pi * x))
    response = {"blackShiftCoefficients": [2., -1., .8, .4, .3],
                "contrastGainDeltaCoefficients": [.08, -.04, .05, .02, -.02]}
    levels = (16, 32, 64, 112, 160, 208, 240)
    shifts = ((-.16, -.11), (.16, .11), (-.16, .11), (.16, -.11))
    rng = np.random.default_rng(23)
    records = []
    for pose, (dx, dy) in enumerate(shifts):
        angle_x = .4 * x + dx + .04 * y
        angle_y = .3 * y + dy - .03 * x
        camera_bins = np.roll(index, pose * 173)
        for level in levels:
            signal = ((level - 16) * .55 * screen).astype(np.float32)
            observed = 8. + camera[camera_bins] * apply_local_angle_response(
                signal, angle_x, angle_y, response)
            observed = (observed + rng.normal(0., .03, count)).astype(np.float32)
            records.append({"pose": pose, "level": level, "screenBin": index,
                            "cameraBin": camera_bins, "y": observed,
                            "angleX": angle_x.astype(np.float32),
                            "angleY": angle_y.astype(np.float32),
                            "capture": f"pose-{pose}-level-{level}"})

    fitted_angle, shading = _fit_angle_and_shading_records(records, iteration_limit=70)
    assert shading["blackLevel"] == 16
    assert fitted_angle["blackFieldInputLevel"] == 16
    assert fitted_angle["blackFieldSampleCount"] > 0
    assert np.isfinite(fitted_angle["contrastFitRmsCodes"])


def test_flat_capture_adapter_attaches_signed_surface_angles(tmp_path,monkeypatch):
    import tools.monitor_photometric_models as photometric

    clip=tmp_path/"flat.mp4"
    clip.write_bytes(b"synthetic-placeholder")
    capture={"target":"flat-048","captureMode":"constrained-high-speed-240fps",
             "videoPath":str(clip),"repeatIndex":1,"profile":{"exposureTimeNs":4_000_000,"iso":100}}
    view={"pose":3,"object":np.zeros((4,3),np.float32),"image":np.zeros((4,2),np.float32),
          "photometricCaptures":[capture]}
    width,height=1280,720
    map_x=np.broadcast_to(np.linspace(1.,62.,width,dtype=np.float32),(height,width)).copy()
    map_y=np.broadcast_to(np.linspace(1.,34.,height,dtype=np.float32)[:,None],(height,width)).copy()
    valid=np.ones((height,width),dtype=bool)
    monkeypatch.setattr(photometric,"decode_video_luma",lambda *_args,**_kwargs:{
        "width":width,"height":height,"frameCount":1,
        "frames":[{"timestampNs":10,"y":np.full((height,width),48,np.uint8),"frameIndex":0}]})
    monkeypatch.setattr(photometric,"_ray_maps",lambda *_args,**kwargs:
                        (map_x,map_y,valid,np.zeros(3),np.asarray([0.,0.,500.])))
    records,failures,_=_flat_observations(
        [view],{"cameraMatrix":np.eye(3).tolist(),"distortionOpenCV":[0,0,0,0,0]},
        {"geometry":[64,36],"mm":[800.,300.],"radiusMm":3800.})
    assert not failures
    assert len(records)==1
    record=records[0]
    assert len(record["angleX"])==len(record["angleY"])==len(record["y"])
    assert np.all(np.isfinite(record["angleX"])) and np.all(np.isfinite(record["angleY"]))
    assert np.min(record["angleX"])<0<np.max(record["angleX"])


def test_slanted_edge_mtf_recovers_gaussian_blur_and_rejects_missing_phase_coverage():
    height,width=240,320
    yy,xx=np.mgrid[:height,:width].astype(np.float32)
    theta=np.deg2rad(5.)
    distance=np.cos(theta)*(xx-width/2)+np.sin(theta)*(yy-height/2)
    sigma=.9
    sharp=np.where(distance>=0,210.,30.).astype(np.float32)
    observed=cv2.GaussianBlur(sharp,(0,0),sigma,borderType=cv2.BORDER_REPLICATE)
    selected=np.abs(distance)<8
    result=_slanted_edge_profile_mtf(distance[selected],observed[selected])
    expected_mtf50=np.sqrt(np.log(2))/(np.sqrt(2)*np.pi*sigma)
    assert result["status"]=="estimated"
    assert result["mtf50CyclesPerPixel"]==pytest.approx(expected_mtf50,abs=.015)
    assert result["subpixelPhaseCoverage"]==1.

    axis_distance=(xx-width/2)
    axis_selected=np.abs(axis_distance)<8
    unsupported=_slanted_edge_profile_mtf(axis_distance[axis_selected],sharp[axis_selected])
    assert unsupported["status"]=="unavailable"
    assert "subpixel-phase" in unsupported["reason"]


def test_sensor_and_encoded_clock_audit_keeps_frame_correspondence_unestablished():
    layout=["sensorTimestampNs","exposureTimeNs","frameDurationNs","rollingShutterSkewNs"]
    rows=[]
    for index,timestamp in enumerate((0,16_666_667,33_333_334,50_000_001)):
        rows.append([timestamp,4_000_000,4_166_667,8_000_000])
    capture={"pose":7,"target":"oriented-edges","captureMode":"constrained-high-speed-240fps",
             "frameMetadata":{"layout":layout,"frames":rows,"captureResultSamplingStride":4},
             "videoMetadata":{"status":"available","durationSeconds":.1,"decodedFrameCount":24,
                              "frameTimestampsSeconds":[index/240. for index in range(24)],
                              "timeBase":"1/24000","streamStartPts":"0",
                              "frameBestEffortPts":[index*100 for index in range(24)],
                              "timestampIntervalSeconds":{"median":1/240.,"duplicateOrReorderedCount":0}}}
    audit=_audit_capture_timing(capture)
    assert audit["sensorTimestampIntervalNs"]["medianPositive"]==pytest.approx(16_666_667.)
    assert audit["sensorFpsFromTimestampStride"]==pytest.approx(240.,rel=1e-5)
    assert audit["encoded"]["observedEncodedFpsFromPts"]==pytest.approx(240.)
    assert audit["encoded"]["decodedToSensorRateCountRatioApproximate"]==pytest.approx(1.)
    assert audit["encoded"]["streamTimeBase"]=="1/24000"
    assert audit["encoded"]["presentationPts"]==[index*100 for index in range(24)]
    assert audit["sensorToEncodedCorrespondence"]=="not-established"
    assert "not a dropped-frame rate" in audit["countComparisonMeaning"]

    capture["frameMetadata"]["frames"][2][0]=15_000_000
    reordered=_audit_capture_timing(capture)
    assert reordered["sensorTimestampSequenceMonotonic"] is False
    assert reordered["sensorTimestampSpanNs"] is None
    assert reordered["estimatedSensorFramesOverMetadataSpan"] is None


def test_ffprobe_metadata_retains_raw_pts_timebase_and_frame_order(tmp_path,monkeypatch):
    payload={"streams":[{"codec_name":"h264","width":1280,"height":720,
                         "pix_fmt":"yuv420p","time_base":"1/24000","start_pts":0,
                         "start_time":"0.000000","duration_ts":3000,
                         "r_frame_rate":"240/1","avg_frame_rate":"240/1",
                         "bit_rate":"2000000"}],
             "format":{"duration":"0.125000","start_time":"0.000000","bit_rate":"2000000"},
             "frames":[{"pts":0,"best_effort_timestamp":0,"best_effort_timestamp_time":"0.000000",
                        "pkt_dts":-200,"pkt_duration":100,"pkt_duration_time":"0.004167","pict_type":"B"},
                       {"pts":100,"best_effort_timestamp":100,"best_effort_timestamp_time":"0.004167",
                        "pkt_dts":-100,"pkt_duration":100,"pkt_duration_time":"0.004167","pict_type":"P"},
                       {"pts":100,"best_effort_timestamp":100,"best_effort_timestamp_time":"0.004167",
                        "pkt_dts":0,"pkt_duration":100,"pkt_duration_time":"0.004167","pict_type":"I"}]}
    monkeypatch.setattr("tools.monitor_camera_calibration.shutil.which",lambda _name:"/usr/bin/ffprobe")
    monkeypatch.setattr("tools.monitor_camera_calibration.subprocess.run",
                        lambda *_args,**_kwargs:SimpleNamespace(stdout=json.dumps(payload)))
    result=probe_video(tmp_path/"synthetic.mp4")
    assert result["timeBase"]=="1/24000"
    assert result["streamStartPts"]==0
    assert result["frameBestEffortPts"]==[0,100,100]
    assert result["framePts"]==[0,100,100]
    assert result["frameDts"]==[-200,-100,0]
    assert result["frameTypeCounts"]=={"B":1,"P":1,"I":1}
    assert result["timestampIntervalSeconds"]["duplicateCount"]==1


def test_pose_heldout_noise_comparison_favors_signed_conditional_ggd_on_gradient_fixture():
    rng=np.random.default_rng(20261202)
    feature_rows=[];gradient_x=[];gradient_y=[];residuals=[];poses=[]
    gradient_values=(-.45,0.,.45)
    intensity_bins=(0,2,5)
    for pose in range(3):
        for intensity in intensity_bins:
            for gx_bin,gx in enumerate(gradient_values):
                for gy_bin,gy in enumerate(gradient_values):
                    count=60
                    alpha=.6+2.1*abs(gx)+1.3*abs(gy)+.7*gx*gy
                    residual=gennorm.rvs(1.45,loc=.15+pose*.01,scale=alpha,size=count,random_state=rng)
                    feature_rows.extend([[intensity,gx_bin,gy_bin]]*count)
                    gradient_x.extend([gx]*count);gradient_y.extend([gy]*count)
                    residuals.extend(residual);poses.extend([pose]*count)
    comparison=compare_noise_conditioning_models(
        np.asarray(feature_rows),np.asarray(gradient_x),np.asarray(gradient_y),
        np.asarray(residuals),np.asarray(poses),minimum=40)
    models=comparison["models"]
    assert comparison["status"]=="exploratory"
    assert comparison["sharedHeldOutSupport"]["samples"]==comparison["sharedHeldOutSupport"]["candidateSamples"]
    assert models["conditional-signed-gradient-GGD"]["samples"]==models["intensity-only-GGD"]["samples"]
    assert models["conditional-signed-gradient-GGD"]["meanNllNatsPerPixel"] < \
        models["intensity-only-GGD"]["meanNllNatsPerPixel"]
    assert np.isfinite(models["directional-gradient-covariance-Gaussian"]["meanNllNatsPerPixel"])
    for fold in comparison["poseFolds"]:
        covariance=np.asarray(fold["directionalFitParameters"]["gradientCovariance"])
        assert np.min(np.linalg.eigvalsh(covariance)) >= -1e-10


def test_independent_final_geometry_validation_fits_only_development_views():
    camera_matrix=np.asarray([[900.,0.,639.5],[0.,900.,359.5],[0.,0.,1.]],dtype=np.float64)
    distortion=np.asarray([.004,-.001,0.,0.,0.],dtype=np.float64)
    training=_synthetic_geometry_views(range(8),camera_matrix,distortion)
    final=_synthetic_geometry_views(range(8,12),camera_matrix,distortion)
    result=independent_final_validation(training,final,MODELS["baseline_fix_k3"],
                                        target=.5,initial=camera_matrix)
    assert result["status"]=="passed"
    assert result["trainingPoseCount"]==8 and result["finalPoseCount"]==4
    assert result["meetsTarget"] is True
    assert result["worstFinalPoseRmsPx"]<.05
    provisional=independent_final_validation(training,final[:3],MODELS["baseline_fix_k3"],
                                              target=.5,initial=camera_matrix)
    assert provisional["status"]=="provisional"
    with pytest.raises(ValueError,match="appears in both"):
        independent_final_validation(training,[training[0]],MODELS["baseline_fix_k3"],
                                     target=.5,initial=camera_matrix)


def test_independent_final_validation_cli_loads_disjoint_sessions_and_writes_report(tmp_path,monkeypatch):
    camera_matrix=np.asarray([[900.,0.,639.5],[0.,900.,359.5],[0.,0.,1.]],dtype=np.float64)
    distortion=np.asarray([.004,-.001,0.,0.,0.],dtype=np.float64)
    camera_metadata={"cameraId":"0","pixelArraySize":[4000,3000]}
    display={"name":"Acer X34A","geometry":[3440,1440],"mm":[798,335],"radiusMm":3800}
    profile={"focusDistanceDiopters":2.5,"cropRegion":[0,0,4000,3000]}

    def write_session(root,pose_ids):
        root.mkdir()
        report={"schema":"monitor-camera-calibration/v1","cameraId":"0",
                "cameraMetadata":camera_metadata,"display":display,
                "modes":{"720p240":{"imageSize":[1280,720],"profile":profile}}}
        (root/"calibration.json").write_text(json.dumps(report))
        for capture_index,view in enumerate(_synthetic_geometry_views(pose_ids,camera_matrix,distortion),1):
            folder=root/f"position-{capture_index:02d}-capture-{capture_index:02d}"
            folder.mkdir()
            np.savez_compressed(folder/"720p240-points.npz",object=view["object"],
                                image=view["image"],size=np.asarray(view["size"]),
                                pose=np.asarray([view["pose"]]))

    training=tmp_path/"training-session"
    final_test=tmp_path/"final-session"
    write_session(training,range(8))
    write_session(final_test,range(4))
    output=tmp_path/"validation-output"
    monkeypatch.setattr("sys.argv",[
        "diagnose_monitor_calibration.py","--training-session",str(training),
        "--final-test-session",str(final_test),"--model","baseline_fix_k3",
        "--target","0.5","--output",str(output),
    ])

    diagnose_main()

    result=json.loads((output/"independent_final_validation.json").read_text())
    entry=result["modes"]["720p240"]
    assert result["schema"]=="monitor-camera-independent-final-validation/v1"
    assert entry["status"]=="passed"
    assert entry["trainingPoseCount"]==8 and entry["finalPoseCount"]==4
    assert entry["worstFinalPoseRmsPx"]<.05


def test_processing_profiles_split_applied_exposure_iso_focus_and_diagnostic_settings():
    first={"profile":{"exposureTimeNs":4_000_000,"iso":800,"focusDistanceDiopters":2.54,
                       "cropRegion":[0,0,4000,3000],"videoStabilizationMode":0},
           "diagnosticProfile":{"exposureTimeNs":8_000_000,"iso":800,"focusDistanceDiopters":2.54,
                                "cropRegion":[0,0,4000,3000],"videoStabilizationMode":0}}
    second={"profile":{**first["profile"],"iso":1000}}
    assert _processing_profile_id("high-speed-h264",first)!=_processing_profile_id("high-speed-h264",second)
    assert _processing_profile_id("high-speed-h264",first)!=_processing_profile_id("lossless-yuv420-diagnostic",first,True)


def test_grouped_ggd_validation_reports_pose_holdouts_and_interval_coverage():
    rng=np.random.default_rng(20261202)
    pose_ids=np.repeat(np.arange(4,dtype=np.int32),400)
    features=np.tile(np.asarray([[2,1,1]],dtype=np.int32),(len(pose_ids),1))
    residuals=np.concatenate([gennorm.rvs(1.5,loc=.2+pose*.03,scale=1.8,
                                          size=400,random_state=rng) for pose in range(4)])
    result=_grouped_ggd_validation(features,residuals,pose_ids,minimum=100)
    assert len(result["poses"])==4
    assert result["conditioningCellCoverage"]==pytest.approx(1.)
    assert np.isfinite(result["meanNllNatsPerPixel"])
    assert set(result["centralIntervalCoverage"])=={"0.5","0.9","0.95"}
    assert all(0<=value<=1 for value in result["centralIntervalCoverage"].values())


def test_conditional_ggd_recovers_synthetic_parameters():
    rng = np.random.default_rng(4138)
    mu, alpha, beta = -0.45, 2.2, 1.55
    residuals = gennorm.rvs(beta,loc=mu,scale=alpha,size=9000,random_state=rng)
    features = np.tile(np.asarray([[2,1,1]],dtype=np.int32),(len(residuals),1))
    grid = _fit_ggd_cells(features,residuals,minimum=500)
    fitted = grid[2,1,1]
    assert np.isfinite(fitted).all()
    assert abs(float(fitted[0])-mu) < .12
    assert abs(float(fitted[1])-alpha) < .15
    assert abs(float(fitted[2])-beta) < .15
    assert float(fitted[1]) > 0 and .25 <= float(fitted[2]) <= 8


def test_quantized_ggd_fit_uses_subcode_truth_phase():
    rng = np.random.default_rng(20261210)
    count = 30000
    expected = rng.uniform(96.0, 136.0, size=count)
    truth_alpha, truth_beta = 1.5, 0.8
    noise = gennorm.rvs(truth_beta, loc=0.0, scale=truth_alpha,
                        size=count, random_state=rng)
    observed_codes = np.rint(expected + noise)
    residuals = observed_codes - expected
    features = np.tile(np.asarray([[2, 1, 1]], dtype=np.int32), (count, 1))

    fitted_grid = _fit_ggd_cells(features, residuals, minimum=500,
                                 quantization_step=1.0)
    fitted_mu, fitted_alpha, fitted_beta = fitted_grid[2, 1, 1]

    assert abs(float(fitted_mu)) < 0.04
    assert abs(float(fitted_alpha) - truth_alpha) < 0.08
    assert abs(float(fitted_beta) - truth_beta) < 0.06


def test_conditional_ggd_recovers_intensity_and_signed_xy_gradient_scale_and_shape():
    rng = np.random.default_rng(20261205)
    intensity_bins = (0, 2, 4, 5)
    gradient_values = (-0.5, 0.0, 0.5)
    feature_rows, gradient_x, gradient_y, residuals, pose_ids = [], [], [], [], []
    truth = {}
    for intensity in intensity_bins:
        for gx_bin, gx in enumerate(gradient_values):
            for gy_bin, gy in enumerate(gradient_values):
                alpha = 1.0 + 0.6*intensity + 0.6*abs(gx) + 0.4*abs(gy) + 0.4*gx*gy
                beta = 0.9 + 0.18*intensity + 0.35*gx - 0.25*gy + 0.25*gx*gy
                truth[(intensity, gx_bin, gy_bin)] = (alpha, beta)
                for pose in range(4):
                    count = 300
                    samples = gennorm.rvs(beta, loc=0.1, scale=alpha, size=count,
                                          random_state=rng)
                    feature_rows.extend([[intensity, gx_bin, gy_bin]] * count)
                    gradient_x.extend([gx] * count)
                    gradient_y.extend([gy] * count)
                    residuals.extend(samples)
                    pose_ids.extend([pose] * count)

    features = np.asarray(feature_rows, dtype=np.int32)
    gx_values = np.asarray(gradient_x, dtype=np.float64)
    gy_values = np.asarray(gradient_y, dtype=np.float64)
    residual_values = np.asarray(residuals, dtype=np.float64)
    poses = np.asarray(pose_ids, dtype=np.int32)
    fitted_grid = _fit_ggd_cells(features, residual_values, minimum=500)
    alpha_errors, beta_errors = [], []
    for cell, (expected_alpha, expected_beta) in truth.items():
        fitted_mu, fitted_alpha, fitted_beta = fitted_grid[cell]
        assert np.isfinite([fitted_mu, fitted_alpha, fitted_beta]).all()
        alpha_errors.append(abs(float(fitted_alpha) - expected_alpha))
        beta_errors.append(abs(float(fitted_beta) - expected_beta))

    # Model comparison fits every conditioning model on three poses and scores
    # the fourth, using common support so missing bins cannot favor the GGD.
    comparison = compare_noise_conditioning_models(
        features, gx_values, gy_values, residual_values, poses, minimum=100)
    models = comparison["models"]
    conditional = models["conditional-signed-gradient-GGD"]
    intensity_only = models["intensity-only-GGD"]
    smooth_spline = models["smooth-tensor-spline-GGD"]
    assert comparison["sharedHeldOutSupport"]["fraction"] >= 0.95
    assert np.quantile(alpha_errors, 0.95) < 0.35
    assert np.quantile(beta_errors, 0.95) < 0.15
    assert conditional["meanNllNatsPerPixel"] < intensity_only["meanNllNatsPerPixel"] - 0.02
    assert smooth_spline["meanNllNatsPerPixel"] < intensity_only["meanNllNatsPerPixel"] - 0.02
    assert smooth_spline["meanNllNatsPerPixel"] <= conditional["meanNllNatsPerPixel"] + 0.01
    assert smooth_spline["samples"] == conditional["samples"]
    assert smooth_spline["centralIntervalCoverage"]["0.9"] == pytest.approx(0.9, abs=0.04)
    assert conditional["centralIntervalCoverage"]["0.5"] == pytest.approx(0.5, abs=0.04)
    assert conditional["centralIntervalCoverage"]["0.9"] == pytest.approx(0.9, abs=0.04)
    assert conditional["centralIntervalCoverage"]["0.95"] == pytest.approx(0.95, abs=0.04)


def _noise_table(populated):
    values = np.empty((6,3,3,3),dtype=object)
    values.fill(None)
    for cell,parameters in populated.items():
        values[cell] = list(parameters)
    return {"status":"provisional",
            "conditioning":{"intensityBins":6,"gradientBinEdgesNormalized":[-.02,.02]},
            "parameters":{"values":values.tolist()}}


def test_noise_evaluator_clips_out_of_range_inputs():
    model = _noise_table({(5,2,0):(1.25,2.4,1.6)})
    result = evaluate_noise_model(model,300.,2.,-3.)
    assert result["cell"] == [5,2,0]
    assert result["fallback"] == "none"
    assert result["conditioningClipped"] is True
    assert (result["mu"],result["alpha"],result["beta"]) == (1.25,2.4,1.6)


def test_noise_evaluator_uses_deterministic_nearest_populated_cell():
    model = _noise_table({(0,0,0):(0.,1.,1.),(5,2,2):(4.,3.,2.)})
    result = evaluate_noise_model(model,200.,0.,0.)
    assert result["cell"] == [5,2,2]
    assert result["fallback"] == "nearest-populated-cell"


def test_noise_evaluator_interpolates_between_supported_cells_in_log_scale():
    model=_noise_table({(2,1,1):(0.,1.,1.),(3,1,1):(2.,4.,4.)})
    result=evaluate_noise_model(model,128.,0.,0.)
    assert result["fallback"]=="interpolated"
    assert result["mu"]==pytest.approx(1.)
    assert result["alpha"]==pytest.approx(2.)
    assert result["beta"]==pytest.approx(2.)


def test_vector_noise_evaluator_matches_scalar_reference_with_sparse_cells():
    model = _noise_table({(0,0,0):(0.2,0.8,1.1),(2,1,1):(1.3,1.7,1.8),
                          (3,1,1):(2.1,3.2,2.4),(5,2,2):(-0.4,4.1,3.0)})
    intensity = np.asarray([0., 64., 128., 156., 255., 300.])
    gx = np.asarray([-.08, -.02, 0., .01, .04, 1.8])
    gy = np.asarray([.09, .03, 0., -.01, -.04, -1.7])
    vector = evaluate_noise_model_arrays(model, intensity, gx, gy)
    scalar = np.asarray([[evaluate_noise_model(model, i, x, y)[key]
                          for i, x, y in zip(intensity, gx, gy)]
                         for key in ("mu", "alpha", "beta")])
    np.testing.assert_allclose(np.asarray(vector), scalar, rtol=1e-12, atol=1e-12)


def test_smooth_ggd_tensor_spline_preserves_signed_xy_effects_and_is_continuous():
    from tools.monitor_photometric_models import (
        _evaluate_smooth_ggd_table,
        _fit_smooth_ggd_table,
    )
    grid = np.empty((6, 3, 3, 3), dtype=np.float64)
    gx_centers = np.asarray([-.51, 0., .51])
    gy_centers = gx_centers.copy()
    intensity_centers = (np.arange(6) + .5) * 256. / 6
    for i, intensity in enumerate(intensity_centers):
        for x, gx in enumerate(gx_centers):
            for y, gy in enumerate(gy_centers):
                grid[i, x, y] = (
                    .1 + .02 * gx - .01 * gy,
                    2. + .3 * gx + .5 * gy + .4 * gx * gy + .001 * intensity,
                    1.4 + .2 * gx - .15 * gy + .1 * gx * gy)
    model = _fit_smooth_ggd_table(grid, np.full((6, 3, 3), 1000), smoothness=.05)
    assert model is not None
    _, alpha, beta = _evaluate_smooth_ggd_table(
        model, np.asarray([128., 128., 128., 128.]),
        np.asarray([-.1, .1, 0., 0.]), np.asarray([0., 0., -.1, .1]))
    assert abs(alpha[1] - alpha[0]) > 0.05
    assert abs(alpha[3] - alpha[2]) > 0.05
    assert abs(beta[1] - beta[0]) > 0.02
    assert abs(beta[3] - beta[2]) > 0.02
    _, alpha_at_zero, _ = _evaluate_smooth_ggd_table(
        model, 128., np.asarray([0., 1e-6]), np.asarray([0., 0.]))
    assert abs(float(alpha_at_zero[1] - alpha_at_zero[0])) < 1e-4


def test_joint_smooth_ggd_analytic_gradient_matches_finite_differences():
    from tools.monitor_photometric_models import _joint_smooth_ggd_objective

    rng = np.random.default_rng(20261205)
    design = rng.uniform(0., 1., size=(37, 2))
    design /= design.sum(axis=1, keepdims=True)
    residuals = np.asarray([.0, -.2, .5] * 12 + [.3])
    residuals += rng.normal(0., .2, size=len(residuals))
    penalty = np.asarray([[1., -1.], [-1., 1.]])
    parameters = np.asarray([.08, .12, np.log(1.6), np.log(1.8),
                             np.log(1.25), np.log(1.45)])
    value, gradient = _joint_smooth_ggd_objective(
        parameters, design, residuals, (2, 1, 1), penalty, .01)
    assert np.isfinite(value)
    numerical = np.empty_like(parameters)
    step = 1e-6
    for index in range(len(parameters)):
        plus, minus = parameters.copy(), parameters.copy()
        plus[index] += step
        minus[index] -= step
        numerical[index] = (
            _joint_smooth_ggd_objective(plus, design, residuals, (2, 1, 1),
                                        penalty, .01)[0] -
            _joint_smooth_ggd_objective(minus, design, residuals, (2, 1, 1),
                                        penalty, .01)[0]) / (2 * step)
    np.testing.assert_allclose(gradient, numerical, rtol=2e-5, atol=2e-6)

    quantized_parameters = parameters.copy()
    quantized_parameters[0:2] = [.08, .12]
    quantized_value, quantized_gradient = _joint_smooth_ggd_objective(
        quantized_parameters, design, np.round(residuals), (2, 1, 1),
        penalty, .01, quantization_step=1.)
    quantized_numerical = np.empty_like(quantized_parameters)
    for index in range(len(quantized_parameters)):
        plus, minus = quantized_parameters.copy(), quantized_parameters.copy()
        plus[index] += step
        minus[index] -= step
        quantized_numerical[index] = (
            _joint_smooth_ggd_objective(
                plus, design, np.round(residuals), (2, 1, 1), penalty, .01,
                quantization_step=1.)[0] -
            _joint_smooth_ggd_objective(
                minus, design, np.round(residuals), (2, 1, 1), penalty, .01,
                quantization_step=1.)[0]) / (2 * step)
    assert np.isfinite(quantized_value)
    np.testing.assert_allclose(quantized_gradient, quantized_numerical,
                               rtol=5e-4, atol=2e-5)


def test_quantized_joint_ggd_gradient_handles_subunit_shape_and_scale():
    from tools.monitor_photometric_models import _joint_smooth_ggd_objective

    design = np.ones((101, 1), dtype=np.float64)
    residuals = np.tile(np.arange(-4., 5.), 12)[:len(design)]
    penalty = np.zeros((1, 1), dtype=np.float64)
    step = 1e-6
    for alpha in (.35, .6, 1.2, 3.):
        for beta in (.45, .7, 1., 1.4, 2.4):
            parameters = np.asarray([.23, np.log(alpha), np.log(beta)])
            _, gradient = _joint_smooth_ggd_objective(
                parameters, design, residuals, (1, 1, 1), penalty, 0.,
                quantization_step=1.)
            numerical = np.asarray([
                (_joint_smooth_ggd_objective(
                    parameters + np.eye(3)[index] * step, design, residuals,
                    (1, 1, 1), penalty, 0., quantization_step=1.)[0] -
                 _joint_smooth_ggd_objective(
                    parameters - np.eye(3)[index] * step, design, residuals,
                    (1, 1, 1), penalty, 0., quantization_step=1.)[0]) /
                (2 * step) for index in range(3)])
            np.testing.assert_allclose(gradient, numerical, rtol=1e-5, atol=2e-6)


def test_noise_feature_binning_has_consistent_code_and_signed_gradient_edges():
    bins=noise_feature_bins(np.asarray([0.,42.,85.,128.,255.]),
                            np.asarray([-.5,-.02,0.,.02,.5]),
                            np.asarray([.5,.02,0.,-.02,-.5]))
    np.testing.assert_array_equal(bins[:,0],[0,0,1,3,5])
    np.testing.assert_array_equal(bins[:,1],[0,1,1,2,2])
    np.testing.assert_array_equal(bins[:,2],[2,2,1,1,0])
    with pytest.raises(ValueError,match="finite"):
        noise_feature_bins(float("nan"),0.,0.)


def test_fixed_iso_exposure_fit_recovers_powerlaw_and_reports_iso_difference():
    black, exponent = 11., .68
    measurements = {}
    for patch in range(40):
        amplitude = 45.+patch*2.7
        group=[]
        for exposure in (.0625,.125,.25,.5,1.):
            value = black+amplitude*exposure**exponent
            group.append({"exposureRatio":exposure,"exposureTimeRatio":exposure,"isoRatio":1.,
                          "rgb":[value,value+1.,value-1.],"label":str(exposure)})
        # Same nominal exposure product as the base exposure, but higher ISO
        # changes the image response and must not enter the fixed-ISO fit.
        high_iso_value = black+amplitude+9.
        group.append({"exposureRatio":1.,"exposureTimeRatio":.5,"isoRatio":2.,
                      "rgb":[high_iso_value,high_iso_value+1.,high_iso_value-1.],"label":"high-iso"})
        measurements[patch]=group
    fitted,equal_ev = fit_fixed_iso_exposure_powerlaw(measurements,min_patch_groups=20)
    for channel in ("red","green","blue"):
        assert abs(fitted[channel]["exponent"]-exponent) < .03
        assert abs(fitted[channel]["blackCode"]-black) < 2.
        assert fitted[channel]["patchGroups"] == 40
        assert equal_ev[channel] > 6.


def test_exposure_transfer_compares_linear_power_and_monotone_lut_with_heldout_levels():
    black,gamma=9.,.73
    measurements={}
    for patch in range(32):
        amplitude=42.+patch*2.1
        measurements[patch]=[
            {"exposureTimeRatio":exposure,"isoRatio":1.,
             "rgb":[black+amplitude*exposure**gamma]*3}
            for exposure in (.0625,.125,.25,.5,1.)]
        measurements[patch].append({"exposureTimeRatio":.5,"isoRatio":2.,
                                    "rgb":[black+amplitude*.5**gamma+12.]*3})
    fit=fit_exposure_response_model_comparison(measurements,0,min_patch_groups=20)
    assert fit["status"]=="provisional"
    assert fit["excludedSamples"]["isoMismatch"]==32
    assert set(fit["models"])=={"linear-with-offset","power-law-with-offset","monotone-response-LUT"}
    for model in fit["models"].values():
        assert model["heldOutExposureTransfer"]["samples"]>0
        assert np.isfinite(model["heldOutExposureTransfer"]["rmsCode"])
    lut=fit["models"]["monotone-response-LUT"]["fullFit"]["responseCurve"]
    assert np.all(np.diff(lut["relativeResponse"])>=-1e-8)
    anchor=int(np.argmin(np.abs(np.asarray(lut["exposureTimeRatios"])-1.)))
    assert lut["relativeResponse"][anchor]==pytest.approx(1.,abs=1e-8)
    assert len(fit["models"]["monotone-response-LUT"]["notScoredOutOfSupportLevels"])>=2


def test_exposure_transfer_holds_out_complete_poses_and_exports_selected_curve():
    black,gamma=8.,.71
    measurements={};groups={}
    for pose in range(4):
        for patch in range(24):
            key=(pose,patch);groups[key]=pose
            amplitude=55.+patch*2.4+pose*.2
            measurements[key]=[
                {"exposureTimeRatio":exposure,"isoRatio":1.,
                 "rgb":[black+amplitude*exposure**gamma]*3}
                for exposure in (.0625,.125,.25,.5,1.)]
    result=fit_exposure_response_model_comparison(
        measurements,0,min_patch_groups=20,group_labels=groups)
    assert result["poseGroupedSelectionEligible"] is True
    assert result["poseGroupedValidationPoseCount"]==4
    selected=result["selectedModel"]
    assert selected in {"linear-with-offset","power-law-with-offset","monotone-response-LUT"}
    chosen=result["models"][selected]
    assert chosen["heldOutPoseTransfer"]["samples"]==4*24*4
    assert chosen["heldOutPoseTransfer"]["rmsCode"]<.1
    assert len(chosen["heldOutPoseFolds"])==4
    for fold in chosen["heldOutPoseFolds"]:
        assert fold["heldOutPose"] not in fold["trainingPoseIds"]
        assert fold["patchGroupsScored"]==24
    assert _exposure_repeatability({(0,0):[
        {"repeatIndex":0,"exposureTimeRatio":1.,"isoRatio":1.,"rgb":[40.,41.,42.]},
        {"repeatIndex":1,"exposureTimeRatio":.25,"isoRatio":1.,"rgb":[30.,31.,32.]},
        {"repeatIndex":2,"exposureTimeRatio":.25,"isoRatio":1.,"rgb":[32.,30.,35.]},
        {"repeatIndex":1,"exposureTimeRatio":1.,"isoRatio":1.,"rgb":[80.,81.,82.]},
        {"repeatIndex":2,"exposureTimeRatio":1.,"isoRatio":1.,"rgb":[78.,84.,80.]},
    ]})["byChannel"]["red"]["rmsCode"]==pytest.approx(np.sqrt(4.))
    curve=chosen["fullFit"]["responseCurve"]
    assert curve["exposureTimeRatios"][0]==pytest.approx(.0625)
    assert curve["exposureTimeRatios"][-1]==pytest.approx(1.)
    assert np.all(np.diff(curve["relativeResponse"])>0)
    assert curve["relativeResponse"][-1]==pytest.approx(1.)


def test_exposure_response_excludes_missing_applied_exposure_and_iso():
    measurements={index:[
        {"exposureTimeRatio":None,"isoRatio":1.,"rgb":[40.,40.,40.]},
        {"exposureTimeRatio":.5,"isoRatio":None,"rgb":[60.,60.,60.]},
        {"exposureTimeRatio":1.,"isoRatio":1.,"rgb":[80.,80.,80.]},
    ] for index in range(24)}
    result=fit_exposure_response_model_comparison(measurements,0,min_patch_groups=20)
    assert result["status"]=="unavailable"
    assert result["excludedSamples"]["missingAppliedExposureTime"]==24
    assert result["excludedSamples"]["missingAppliedIso"]==24


def test_photometric_capture_plan_repeats_full_target_pass_in_order():
    plan=photometric_capture_plan((128,72))
    target_order=["flat-000","flat-016","flat-048","flat-096","flat-144","flat-192","flat-232",
                  "oriented-edges"]
    assert [item["target"] for item in plan]==target_order*2
    assert [item["repeatIndex"] for item in plan]==[1]*8+[2]*8
    assert len({item["fileTag"] for item in plan})==16
    assert len({item["image"].tobytes() for item in plan[:8]})==8
    with pytest.raises(ValueError,match="positive integer"):
        photometric_capture_plan((128,72),repeats=0)


def test_direct_alignment_capture_plan_orders_six_scales_then_inversions_and_sharp_textures():
    plan=direct_alignment_capture_plan((128,72))
    assert len(plan)==33
    smooth=[item for item in plan if item["family"]=="smooth" and not item["inverted"]]
    inverted=[item for item in plan if item["inverted"]]
    sharp=[item for item in plan if item["family"]=="sharp"]
    boundary=[item for item in plan if item["family"]=="boundary"]
    assert len(smooth)==18 and len(inverted)==3 and len(sharp)==9
    assert [item["boundaryPattern"] for item in boundary] == [
        "black-field", "white-field", "color-coded-perimeter"]
    assert all(item["image"].shape == (72,128,3) for item in boundary)
    assert [item["band"] for item in smooth]==[band for band in range(1,7) for _ in range(3)]
    assert [item["variant"] for item in smooth]==[1,2,3]*6
    assert [item["band"] for item in inverted]==[1,3,5]
    assert [item["band"] for item in sharp]==[band for band in (4,5,6) for _ in range(3)]
    assert len({item["image"].tobytes() for item in plan})==33
    assert all(item["image"].shape==(72,128) for item in plan[:30])


def test_direct_alignment_capture_manifest_preserves_targets_and_falls_back_to_h264(tmp_path):
    folder=tmp_path/"position-01-capture-01"
    guide,calls,restored=_simulated_photometric_guide(folder)
    view={"pose":0,"profile":{"focusDistanceDiopters":2.5,
                                  "exposureTimeNs":4_000_000,"iso":800}}
    guide.capture_direct_alignment_sequence(view,"marker-pattern",folder)

    manifest=json.loads((folder/"direct-alignment-captures.json").read_text())
    assert manifest["status"]=="captured"
    assert len(manifest["captures"])==33
    first=manifest["captures"][0]
    assert first["family"]=="smooth" and first["band"]==1
    assert first["losslessYuvEligibility"]=="rejected"
    assert first["losslessYuvPath"] is None
    assert first["rejectedYuvPath"] is not None
    assert Path(first["videoPath"]).is_file()
    assert Path(first["targetPath"]).is_file()
    assert first["targetSha256"]==hashlib.sha256(Path(first["targetPath"]).read_bytes()).hexdigest()
    patterns=json.loads(Path(manifest["targetManifestPath"]).read_text())["patterns"]
    assert [item["id"] for item in patterns]==[item["target"] for item in manifest["captures"]]
    assert [item["family"] for item in manifest["captures"][-3:]] == ["boundary"] * 3
    color_target = cv2.imread(manifest["captures"][-1]["targetPath"], cv2.IMREAD_COLOR)
    assert color_target.shape == (72,128,3)
    assert len(np.unique(color_target.reshape(-1,3), axis=0)) >= 4
    assert calls[0]["highSpeed"] is True
    assert calls[0]["duration"]==pytest.approx(.75)
    assert calls[1]["highSpeed"] is False and calls[1]["losslessYuv"] is True
    assert calls[1]["duration"]==pytest.approx(.7)
    assert all(call["focus"]==2.5 and call["exposureUs"]==4000 and call["iso"]==800 for call in calls)
    assert restored==["marker-pattern"]


def test_direct_alignment_capture_failure_keeps_partial_manifest_and_restores_target(tmp_path):
    folder=tmp_path/"position-01-capture-01"
    guide,calls,restored=_simulated_photometric_guide(
        folder,fail_prefix="direct-01-band-01-texture-02")
    view={"pose":0,"profile":{"focusDistanceDiopters":2.5,
                                  "exposureTimeNs":4_000_000,"iso":800}}
    with pytest.raises(RuntimeError,match="synthetic production clip failure"):
        guide.capture_direct_alignment_sequence(view,"marker-pattern",folder)
    manifest=json.loads((folder/"direct-alignment-captures.json").read_text())
    assert manifest["status"]=="partial"
    assert len(manifest["captures"])==1
    assert len(calls)==3
    assert restored==["marker-pattern"]


def test_exposure_bracket_captures_two_fixed_iso_passes_and_separate_equal_ev(tmp_path):
    capture=Capture.__new__(Capture)
    capture.camera=SimpleNamespace(get=lambda key:{"upper":3200} if key=="sensitivityIsoRange" else {})
    capture.focus=2.5
    calls=[]
    def tracking_clip(prefix,folder,focus,exposure_us,iso,*,duration):
        calls.append((prefix,exposure_us,iso,duration))
        path=folder/f"{prefix}.mp4"
        path.write_bytes(b"synthetic")
        profile={"focusDistanceDiopters":focus,"exposureTimeNs":exposure_us*1000,"iso":iso}
        return {"videoPath":str(path),"profile":profile}
    capture._tracking_clip=tracking_clip
    base_path=tmp_path/"base.mp4";base_path.write_bytes(b"base")
    view={"profile":{"exposureTimeNs":4_000_000,"iso":1000,"focusDistanceDiopters":2.5},
          "videoPath":str(base_path),"capturePrefix":"synthetic","pose":0}

    brackets=capture.photometric_bracket(view,tmp_path)

    repeated=[item for item in brackets if item["repeatIndex"]>0]
    assert len(repeated)==12
    assert [item["repeatIndex"] for item in repeated]==[1]*6+[2]*6
    assert {item["exposureTimeNs"]//1000 for item in repeated if item["iso"]==1000}=={
        250,500,1000,2000,4000}
    assert {item["exposureTimeNs"]//1000 for item in repeated if item["iso"]==3200}=={1250}
    assert len(calls)==12 and all(item[3]==.45 for item in calls)


def test_capture_motion_guard_ignores_tripod_acceleration_bias_and_rejects_movement(monkeypatch):
    def batch(milliseconds, x):
        samples = [[10, stamp * 1_000_000, 0, 0, 0, x, 0, -.05] for stamp in milliseconds]
        return {"elapsedRealtimeNs": samples[-1][1], "droppedSamples": 0, "samples": samples}

    capture = Capture.__new__(Capture)
    batches = iter([
        batch(range(5, 200, 8), .20),
        batch(range(200, 240, 8), .22),
        batch([240, 248], .45),
        batch([256, 264], .45),
        batch([272], .20),
    ])
    capture.read = lambda method, *args: ({"startElapsedRealtimeNs": 0}
                                           if method == "startMotion" else next(batches))
    monkeypatch.setattr("tools.monitor_camera_calibration.time.sleep", lambda _: None)
    capture.start_motion_guard()
    capture.check_motion()
    capture.check_motion()
    with pytest.raises(CaptureMotionRejected, match="phone moved"):
        capture.check_motion()
    with pytest.raises(CaptureMotionRejected, match="phone moved"):
        capture.check_motion(stop=True)
    assert capture.motion is None


def test_photometric_capture_manifest_keeps_h264_when_yuv_is_low_frame_and_restores_target(tmp_path):
    folder=tmp_path/"position-01-capture-01"
    guide,calls,restored=_simulated_photometric_guide(folder)
    view={"pose":0,"profile":{"focusDistanceDiopters":2.5,
                                 "exposureTimeNs":4_000_000,"iso":800}}
    guide.capture_photometric_sequence(view,"marker-pattern",folder)

    manifest=json.loads((folder/"photometric-captures.json").read_text())
    target_order=["flat-000","flat-016","flat-048","flat-096","flat-144","flat-192","flat-232",
                  "oriented-edges"]
    captures=manifest["captures"]
    assert manifest["status"]=="captured"
    assert [item["target"] for item in captures]==target_order*2
    assert [item["repeatIndex"] for item in captures]==[1]*8+[2]*8
    assert len({item["videoPath"] for item in captures})==16
    assert all(item["captureMode"]=="constrained-high-speed-240fps" for item in captures)
    assert all(Path(item["videoPath"]).is_file() for item in captures)
    assert captures[0]["losslessYuvEligibility"]=="eligible"
    assert Path(captures[0]["losslessYuvPath"]).is_file()
    low_frame=captures[2]
    assert low_frame["losslessYuvEligibility"]=="rejected"
    assert low_frame["losslessYuvPath"] is None
    assert Path(low_frame["rejectedYuvPath"]).is_file()
    assert "no lossless YUV frames" in low_frame["diagnosticCaptureError"]
    assert calls[0]["highSpeed"] is True and calls[1]["highSpeed"] is False
    assert all(call["focus"]==2.5 and call["exposureUs"]==4000 and call["iso"]==800 for call in calls)
    assert restored==["marker-pattern"]


def test_photometric_capture_failure_preserves_partial_manifest_and_restores_target(tmp_path):
    folder=tmp_path/"position-01-capture-01"
    failure="photo-01-flat-096-repeat-01"
    guide,calls,restored=_simulated_photometric_guide(folder,fail_prefix=failure)
    view={"pose":0,"profile":{"focusDistanceDiopters":2.5,
                                 "exposureTimeNs":4_000_000,"iso":800}}
    with pytest.raises(RuntimeError,match="synthetic production clip failure"):
        guide.capture_photometric_sequence(view,"marker-pattern",folder)

    manifest=json.loads((folder/"photometric-captures.json").read_text())
    assert manifest["status"]=="partial"
    assert manifest["error"]=="synthetic production clip failure"
    assert [item["target"] for item in manifest["captures"]]==[
        "flat-000","flat-016","flat-048"]
    assert len(calls)==7
    assert restored==["marker-pattern"]


def test_camera_response_luts_round_trip_relative_linear_values():
    luts=powerlaw_response_luts(black_code=12.,exponent=.72)
    forward=np.asarray(luts["forwardLinearToRecordedCode"])
    inverse=np.asarray(luts["inverseRecordedCodeToRelativeLinear"])
    assert len(forward)==len(inverse)==256
    assert np.all(np.diff(forward)>0)
    code=np.rint(forward).astype(int)
    recovered=inverse[code]
    expected=np.linspace(0.,1.,256)
    np.testing.assert_allclose(recovered,expected,atol=.006)


def test_display_code_response_exports_separate_monotone_forward_inverse_luts():
    result=displayed_code_response_luts(offset_code=9.,gain_code=180.,gamma=.73)
    forward=np.asarray(result["forwardDisplayedCodeToCapturedCode"])
    inverse=np.asarray(result["inverseCapturedCodeToDisplayedRelativeCode"])
    assert len(forward)==len(inverse)==256
    assert np.all(np.diff(forward)>0)
    recovered=inverse[np.clip(np.rint(forward).astype(int),0,255)]
    np.testing.assert_allclose(recovered,np.linspace(0.,1.,256),atol=.025)
    assert result["validInputCodeRange"]==[0.,255.]


def test_isotropic_effective_psf_recovers_synthetic_blur():
    expected=np.zeros((96,96),dtype=np.float32)
    expected[:,48:]=255.
    sigma=.85
    observed=cv2.GaussianBlur(expected,(0,0),sigma,borderType=cv2.BORDER_REPLICATE)
    fitted,residual=_fit_marker_psf(observed,expected)
    assert abs(float(fitted[0])-sigma)<.12
    assert residual<.03


def test_anisotropic_effective_psf_recovers_covariance_orientation():
    expected=np.zeros((112,112),dtype=np.float32)
    for y in range(0,112,16):
        for x in range(0,112,16):
            if (x//16+y//16)%2==0:
                cv2.rectangle(expected,(x,y),(x+15,y+15),255.,-1)
    cv2.line(expected,(8,100),(102,6),180.,5,cv2.LINE_AA)
    major,minor,angle=1.1,.55,.38
    observed=cv2.filter2D(expected,-1,_gaussian_covariance_kernel(major,minor,angle),
                          borderType=cv2.BORDER_REPLICATE)
    fitted,residual=_fit_marker_psf_covariance(observed,expected)
    assert abs(float(fitted[0])-major)<.18
    assert abs(float(fitted[1])-minor)<.18
    angle_error=min(abs(float(fitted[2])-angle),abs(abs(float(fitted[2])-angle)-np.pi))
    assert angle_error<.2
    assert residual<.03


def test_anisotropic_psf_fit_handles_subpixel_geometry_and_brightness_changes():
    dictionary=cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    expected=cv2.aruco.generateImageMarker(dictionary,93,112,borderBits=1).astype(np.float32)
    major,minor,angle=1.1,.55,.38
    center=(112-1)/2
    transform=np.asarray([[1.025,0.,center*(1-1.025)+.65],
                          [0.,1.025,center*(1-1.025)-.55]],dtype=np.float32)
    moved=cv2.warpAffine(expected,transform,(112,112),flags=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REPLICATE)
    blurred=cv2.filter2D(moved,-1,_gaussian_covariance_kernel(major,minor,angle),
                         borderType=cv2.BORDER_REPLICATE)
    observed=.78*blurred+24.

    fitted,residual=_fit_marker_psf_covariance(observed,expected)
    np.testing.assert_allclose(sorted(fitted[:2]),[minor,major],atol=.2)
    assert residual<.03


def test_end_to_end_marker_psf_includes_projective_sampling_floor(tmp_path, monkeypatch):
    import tools.monitor_camera_calibration as calibration_module

    target = np.full((560, 900), 255, dtype=np.uint8)
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    side = 76
    for row in range(3):
        for column in range(5):
            marker_id = row * 5 + column
            marker = cv2.aruco.generateImageMarker(
                dictionary, marker_id, side, borderBits=1)
            x, y = 85 + column * 155, 65 + row * 155
            target[y:y + side, x:x + side] = marker

    homography = np.asarray([
        [.66, .018, 22.], [-.012, .65, 36.], [1.5e-5, -2.5e-5, 1.]
    ], dtype=np.float64)
    sharp_capture = cv2.warpPerspective(
        target, homography, (640, 480), flags=cv2.INTER_LINEAR, borderValue=255)
    target_path = tmp_path / "target.png"
    video_path = tmp_path / "capture.mp4"
    assert cv2.imwrite(str(target_path), target)
    video_path.write_bytes(b"synthetic video placeholder")
    view = {"pose": 1, "targetPath": str(target_path),
            "videoPath": str(video_path)}
    solution = {"cameraMatrix": np.eye(3).tolist(),
                "distortionOpenCV": [0, 0, 0, 0, 0]}

    def estimate(capture):
        bgr = cv2.cvtColor(capture, cv2.COLOR_GRAY2BGR)
        monkeypatch.setattr(
            calibration_module, "_calibration_video_median",
            lambda *_args, **_kwargs: bgr)
        return estimate_effective_psf([view], solution)

    sharp_result = estimate(sharp_capture)
    blurred_capture = cv2.GaussianBlur(
        sharp_capture, (0, 0), .6, borderType=cv2.BORDER_REPLICATE)
    blurred_result = estimate(blurred_capture)

    assert sharp_result["status"] == blurred_result["status"] == "estimated"
    assert sharp_result["features"] >= 8
    # Perspective rasterization, subpixel marker detection, and the expected
    # patch warp create a nonzero floor even when the synthetic optics are sharp.
    assert .30 < sharp_result["sigmaPx"] < .50
    assert blurred_result["sigmaPx"] == pytest.approx(.6, abs=.08)


def test_sharp_psf_is_near_zero_and_missing_marker_features_are_unavailable():
    dictionary=cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_5X5_250)
    expected=cv2.aruco.generateImageMarker(dictionary,93,96,borderBits=1).astype(np.float32)
    sharp,residual=_fit_marker_psf_covariance(expected,expected)
    assert max(sharp[0],sharp[1])<.25
    assert residual<.005
    result=estimate_effective_psf([],{"cameraMatrix":np.eye(3).tolist(),
                                     "distortionOpenCV":[0,0,0,0,0]})
    assert result["status"]=="unavailable"
    assert "enough matched" in result["reason"]


def test_effective_psf_aggregate_bootstraps_physical_poses_not_repeated_clips():
    views = []
    for pose, sigmas in ((1, (.9, 1.0, 1.1)), (2, (2.0,))):
        for clip_index, sigma in enumerate(sigmas):
            views.append({
                "pose": pose,
                "sigmaPx": sigma,
                "covariancePx2": [[sigma**2, 0.0], [0.0, sigma**2]],
                "sourceClipPath": f"/dataset/pose-{pose}/clip-{clip_index}.mp4",
                "features": 8,
                "medianResidualFraction": .02,
            })

    result = _summarize_psf_views(views, bootstrap_samples=1000, seed=7)

    # Three repeated clips from pose 1 are one group, so pose 2 receives equal
    # weight in the pooled median and confidence interval.
    assert result["viewMedianSigmaPx"] == pytest.approx(1.05)
    assert result["sigmaPx"] == pytest.approx(1.5)
    assert result["poseCount"] == 2
    assert result["sourceClipCount"] == 4
    assert result["poseBootstrap95PercentIntervalSigmaPx"] == pytest.approx([1.0, 2.0])
    assert result["poseBootstrap95PercentIntervalFwhmPx"] == pytest.approx(
        [2.35482, 4.70964], rel=1e-5)
    assert result["poseEstimates"][0]["clipCount"] == 3


def test_capture_integrity_manifest_detects_change_without_touching_source(tmp_path):
    root=tmp_path/"session"
    capture=root/"position-01-capture-01"
    capture.mkdir(parents=True)
    media=capture/"clip.mp4"
    media.write_bytes(b"synthetic camera clip")
    target=root/"target-01.png"
    target.write_bytes(b"synthetic target")
    calibration=root/"calibration.json"
    calibration.write_text('{"fit":"initial"}')
    (root/"preview-position-01-tracked.png").write_bytes(b"synthetic preview")
    write_capture_integrity(capture,root,target)
    verified=verify_dataset_integrity(root)
    assert verified["status"]=="verified" and verified["filesChecked"]==4
    sidecar=root/"shading-map.npz"
    sidecar.write_bytes(b"synthetic model sidecar")
    calibration.write_text('{"fit":"finalized"}')
    (root/"preview-position-02-untracked.json").write_text('{"markers":2}')
    with pytest.raises(ValueError,match="integrity check failed"):
        verify_dataset_integrity(root)
    refresh_dataset_integrity(root)
    verified=verify_dataset_integrity(root)
    assert verified["status"]=="verified" and verified["filesChecked"]==6
    before=(media.read_bytes(),target.read_bytes(),sidecar.read_bytes())
    unindexed=root/"unindexed.txt"
    unindexed.write_text("new source input")
    with pytest.raises(ValueError,match="unindexed input"):
        verify_dataset_integrity(root)
    unindexed.unlink()
    media.write_bytes(b"changed")
    with pytest.raises(ValueError,match="integrity check failed"):
        verify_dataset_integrity(root)
    assert (target.read_bytes(),sidecar.read_bytes())==before[1:]
    assert media.read_bytes()==b"changed"


def test_exported_shading_maps_use_typed_sidecar_and_integrity_index(tmp_path):
    root=tmp_path/"calibration-output"
    screen=np.linspace(.8,1.2,36*64,dtype=np.float32).reshape(36,64)
    camera=np.linspace(1.2,.8,36*64,dtype=np.float32).reshape(36,64)
    report={"modes":{"720p240":{"shadingCalibration":{
        "status":"provisional","screenMap":screen,"cameraMap":camera,
        "screenMapNormalization":"mean(log(map)) = 0",
        "cameraMapNormalization":"mean(log(map)) = 0",
    }}}}

    result=externalize_calibration_model_sidecars(report,root)

    path=root/"photometric-maps-720p240.npz"
    assert result["arrayCount"]==2 and path.is_file()
    shading=report["modes"]["720p240"]["shadingCalibration"]
    assert "screenMap" not in shading and "cameraMap" not in shading
    assert shading["mapSidecar"]["metadata"]["screenMap"]["shape"]==[36,64]
    with np.load(path,allow_pickle=False) as data:
        np.testing.assert_array_equal(data[shading["mapSidecar"]["arrays"]["screenMap"]],screen)
        np.testing.assert_array_equal(data[shading["mapSidecar"]["arrays"]["cameraMap"]],camera)
    (root/"calibration.json").write_text(json.dumps(report))
    refresh_dataset_integrity(root)
    assert verify_dataset_integrity(root)["status"]=="verified"


def test_failed_capture_transfer_keeps_phone_source_and_never_promotes_partial(tmp_path,monkeypatch):
    phone_source=tmp_path/"phone-clip.mp4"
    original=b"phone original capture bytes"
    phone_source.write_bytes(original)
    output=tmp_path/"session"
    folder=output/"position-01-capture-01"
    folder.mkdir(parents=True)
    destination=folder/"clip.mp4"
    partial=folder/"clip.mp4.partial"

    class FakeController:
        serial="test-device"
        adb="adb"
        def __init__(self):self.delete_called=False
        def evaluate(self,script):
            if script.startswith("MonitorCamera.sha256("):
                return "0"*64
            if script.startswith("MonitorCamera.delete("):
                self.delete_called=True
                return True
            raise AssertionError(f"Unexpected companion command: {script}")

    def fake_run(_command,stdout,**_kwargs):
        stdout.write(original)

    monkeypatch.setattr("tools.monitor_camera_calibration.subprocess.run",fake_run)
    capture=Capture.__new__(Capture)
    capture.controller=FakeController()
    capture.args=SimpleNamespace(output=output)
    with pytest.raises(RuntimeError,match="phone source was retained"):
        capture.pull("clip.mp4",folder)
    assert phone_source.read_bytes()==original
    assert not capture.controller.delete_called
    assert not destination.exists() and not partial.exists()


def test_portable_evaluator_contract_vectors_and_out_of_range_policy():
    contract=build_evaluator_contract()
    vectors=contract["numericalTestVectors"]
    forward=vectors["responseForward"]
    channel=forward["channelCurve"]
    assert encode_relative_linear(channel,forward["relativeLinearInput"])["value"]==pytest.approx(
        forward["expectedRecordedCode"])
    inverse=vectors["responseInverse"]
    assert decode_recorded_code(inverse["channelCurve"],inverse["recordedCodeInput"])["value"]==pytest.approx(
        inverse["expectedRelativeLinear"])
    clipped=decode_recorded_code(channel,0.,outside="clip")
    assert clipped["value"]==pytest.approx(10./255.)
    assert clipped["outsideSupport"] is True and clipped["clipped"] is True
    with pytest.raises(ValueError,match="outside supported range"):
        decode_recorded_code(channel,0.)
    ggd=vectors["generalizedGaussian"]
    assert generalized_gaussian_pdf(ggd["value"],ggd["mu"],ggd["alpha"],ggd["beta"])==pytest.approx(
        ggd["expectedPdf"])
    assert normalized_ggd_nll([ggd["value"]],ggd["mu"],ggd["alpha"],ggd["beta"])==pytest.approx(
        ggd["expectedNllNats"])
    quantized=vectors["quantizedGeneralizedGaussian"]
    assert quantized_ggd_nll([quantized["residualCode"]],quantized["mu"],quantized["alpha"],
                             quantized["beta"],quantized["quantizationStepCode"])==pytest.approx(
        quantized["expectedNllNats"])
    noise=vectors["conditionalNoise"]
    evaluated=evaluate_noise_model(noise["model"],noise["expectedIntensity"],
                                   noise["gradientX"],noise["gradientY"])
    for key,value in noise["expected"].items():
        assert evaluated[key]==pytest.approx(value) if isinstance(value,float) else evaluated[key]==value


def test_calibration_export_has_complete_model_records_and_keeps_unavailable_explicit():
    view={"pose":0,"size":(1280,720),"object":np.zeros((4,3),np.float32),
          "image":np.zeros((4,2),np.float32),"profile":{}}
    report=calibration_bundle(
        {"720p240":[view]}, {"cameraId":"synthetic-camera"}, {},
        SimpleNamespace(photo_target=.5,video_target=.5,radius_check=None,
                        source_dataset_ids=["synthetic-session"]), include_psf=True)
    renderer=report["rendererModels"]
    assert renderer["evaluatorContract"]["schema"]=="monitor-camera-evaluator-contract/v1"
    assert renderer["evaluatorContract"]["status"]=="complete"
    required=set(renderer["evaluatorContract"]["modelRecordRequiredFields"])
    for model in renderer["models"].values():
        assert required.issubset(model)
        assert model["sourceDatasetIds"]==["synthetic-session"]
    assert renderer["models"]["cameraGeometry"]["status"]=="unavailable"
    assert renderer["models"]["cameraGeometry"]["reason"]
    assert renderer["models"]["exposureTiming"]["status"]=="unavailable"
    assert renderer["models"]["localAngleResponse"]["status"]=="unavailable"
    assert renderer["models"]["localAngleResponse"]["jsonPointer"]=="/modes/720p240/localAngleResponseModel"


def test_combiner_resolves_all_photometric_references_without_mutating_sources(tmp_path):
    root=tmp_path/"source-session"
    folder=root/"position-01-capture-01"
    folder.mkdir(parents=True)
    root_target=root/"target-01.png"
    cv2.imwrite(str(root_target),np.zeros((16,16),np.uint8))
    points=folder/"720p240-points.npz"
    np.savez_compressed(points,object=np.zeros((4,3),np.float32),image=np.zeros((4,2),np.float32),
                        size=np.asarray([1280,720]),pose=np.asarray([0]))
    main_video=folder/"monitor-001-720p240.mp4"
    main_video.write_bytes(b"marker-video")
    sidecar={"recordingState":{"appliedSettings":{"highSpeedRecording":True,"fpsRange":[240,240],
              "focusDistanceDiopters":2.5,"cropRegion":[0,0,4000,3000]}},
             "frameMetadata":{"layout":["sensorTimestampNs","frameDurationNs"],
                              "frames":[[index*16_666_667,4_000_000] for index in range(5)],
                              "captureResultSamplingStride":4}}
    main_video.with_suffix(".json").write_text(json.dumps(sidecar))
    photo_video=folder/"edge-capture.mp4"
    photo_target=folder/"edge-target.png"
    diagnostic=folder/"edge-diagnostic.mp4"
    yuv=folder/"edge-yuv420.zlib"
    rejected_yuv=folder/"edge-yuv-rejected.zlib"
    for path in (photo_video,diagnostic,yuv,rejected_yuv):path.write_bytes(path.name.encode())
    cv2.imwrite(str(photo_target),np.zeros((16,16),np.uint8))
    (folder/"photometric-captures.json").write_text(json.dumps({"captures":[{
        "target":"oriented-edges","captureMode":"constrained-high-speed-240fps",
        "videoPath":photo_video.name,"targetPath":photo_target.name,
        "diagnosticVideoPath":diagnostic.name,"losslessYuvPath":yuv.name,
        "rejectedYuvPath":rejected_yuv.name,"losslessYuvEligibility":"rejected"}]}))
    direct_target_dir=folder/"direct-alignment-targets"
    direct_target_dir.mkdir()
    direct_target=direct_target_dir/"band-01-texture-01.png"
    cv2.imwrite(str(direct_target),np.full((16,16),96,np.uint8))
    direct_video=folder/"direct-01-band-01-texture-01.mp4"
    direct_yuv=folder/"direct-01-band-01-texture-01-yuv.zlib"
    direct_diagnostic=folder/"direct-01-band-01-texture-01-yuv-diagnostic.mp4"
    for path in (direct_video,direct_yuv,direct_diagnostic):path.write_bytes(path.name.encode())
    (direct_target_dir/"patterns.json").write_text(json.dumps({"schema":"monitor-alignment-patterns/v1",
        "patterns":[{"id":"band-01-texture-01","sha256":"expected-target-hash"}]}))
    (folder/"direct-alignment-captures.json").write_text(json.dumps({"status":"captured","pose":0,
        "targetManifestPath":str((direct_target_dir/"patterns.json").resolve()),"captures":[{
            "target":"band-01-texture-01","targetPath":str(direct_target.resolve()),
            "videoPath":str(direct_video.resolve()),"diagnosticVideoPath":str(direct_diagnostic.resolve()),
            "losslessYuvPath":str(direct_yuv.resolve()),"losslessYuvEligibility":"eligible"}]}))
    report={"modes":{"720p240":{"profile":{"focusDistanceDiopters":2.5}}}}
    before={path.relative_to(root).as_posix():path.read_bytes()
            for path in root.rglob("*") if path.is_file()}

    loaded=load_dataset(root,report,pose_offset=3)["720p240"][0]
    capture=loaded["photometricCaptures"][0]
    assert loaded["pose"]==3 and Path(loaded["videoPath"]).is_file()
    assert Path(loaded["targetPath"]).is_file()
    for key in ("videoPath","targetPath","diagnosticVideoPath","losslessYuvPath","rejectedYuvPath"):
        assert Path(capture[key]).is_file()
    assert capture["losslessYuvEligibility"]=="rejected"
    direct=loaded["directAlignmentCaptures"][0]
    for key in ("videoPath","targetPath","diagnosticVideoPath","losslessYuvPath"):
        assert Path(direct[key]).is_file()
    assert loaded["directAlignmentTargetManifest"]["patterns"][0]["id"]=="band-01-texture-01"
    after={path.relative_to(root).as_posix():path.read_bytes()
           for path in root.rglob("*") if path.is_file()}
    assert after==before


def test_combiner_round_trips_photometric_sources_through_nested_lineage(tmp_path):
    camera_matrix=np.asarray([[900.,0.,639.5],[0.,900.,359.5],[0.,0.,1.]],dtype=np.float64)
    distortion=np.asarray([.004,-.001,0.,0.,0.],dtype=np.float64)
    profile={"focusDistanceDiopters":2.5,"cropRegion":[0,0,4000,3000],
             "videoStabilizationMode":0}
    camera_metadata={"cameraId":"0","pixelArraySize":[4000,3000]}
    display={"name":"Acer X34A","geometry":[3440,1440,0,0],"mm":[798,335],"radiusMm":3800}

    def write_session(root,marker):
        root.mkdir()
        report={"schema":"monitor-camera-calibration/v1","cameraId":"0",
                "cameraMetadata":camera_metadata,"display":display,
                "modes":{"720p240":{"imageSize":[1280,720],"profile":profile}}}
        (root/"calibration.json").write_text(json.dumps(report))
        for capture_index,view in enumerate(_synthetic_geometry_views(range(4),camera_matrix,distortion),1):
            folder=root/f"position-{capture_index:02d}-capture-{capture_index:02d}"
            folder.mkdir()
            np.savez_compressed(folder/"720p240-points.npz",object=view["object"],
                                image=view["image"],size=np.asarray(view["size"]),
                                pose=np.asarray([view["pose"]]))
            (folder/f"marker-{capture_index}-720p240.mp4").write_bytes(f"marker-{marker}-{capture_index}".encode())
            cv2.imwrite(str(root/f"target-{capture_index:02d}.png"),np.zeros((16,16),np.uint8))
            if capture_index==1:
                for name in ("photo-production.mp4","photo-diagnostic.mp4","photo-yuv420.zlib",
                             "photo-target.png"):
                    path=folder/name
                    if name.endswith(".png"):
                        cv2.imwrite(str(path),np.full((16,16),32,np.uint8))
                    else:path.write_bytes(f"{marker}-{name}".encode())
                (folder/"photometric-captures.json").write_text(json.dumps({"status":"captured","pose":0,
                    "captures":[{"target":"flat-016","targetPath":"photo-target.png",
                                 "videoPath":"photo-production.mp4","diagnosticVideoPath":"photo-diagnostic.mp4",
                                 "losslessYuvPath":"photo-yuv420.zlib","losslessYuvEligibility":"eligible",
                                 "captureMode":"constrained-high-speed-240fps"}]}))

    first=tmp_path/"source-one";second=tmp_path/"source-two"
    write_session(first,"one");write_session(second,"two")
    source_bytes={str(path):path.read_bytes() for root in (first,second) for path in root.rglob("*") if path.is_file()}
    combined_one,_=combine([first],tmp_path/"combined-one")
    combined_two,report_two=combine([combined_one,second],tmp_path/"combined-two")

    assert [Path(item["path"]).resolve() for item in report_two["combinedFrom"]]==[first.resolve(),second.resolve()]
    sequences=report_two["modes"]["720p240"]["photometricCaptureSequences"]
    assert len(sequences)==2
    for sequence in sequences:
        capture=sequence["captures"][0]
        for key in ("targetPath","videoPath","diagnosticVideoPath","losslessYuvPath"):
            assert Path(capture[key]).is_file()
    assert (combined_two/"calibration.json").is_file()
    assert {str(path):path.read_bytes() for root in (first,second) for path in root.rglob("*") if path.is_file()}==source_bytes


def test_synthetic_manifest_decode_fit_export_evaluate_and_combine(tmp_path):
    root=tmp_path/"raw-session"
    root.mkdir()
    folder_names=[f"position-{index+1:02d}-capture-{index+1:02d}" for index in range(4)]
    camera_matrix=np.asarray([[900.,0.,639.5],[0.,900.,359.5],[0.,0.,1.]],dtype=np.float64)
    distortion=np.zeros(5,dtype=np.float64)
    profile={"focusDistanceDiopters":2.5,"cropRegion":[0,0,4000,3000],
             "videoStabilizationMode":0,"exposureTimeNs":4_000_000,"iso":1000}
    camera_metadata={"cameraId":"0","pixelArraySize":[4000,3000],
                     "activeArray":[0,0,4000,3000],"physicalSizeMm":[5.76,4.29],
                     "focalLengthsMm":[4.65],"sensorOrientationDeg":90}
    display={"name":"synthetic-flat-display","geometry":[3440,1440,0,0],
             "mm":[798.,335.],"radiusMm":0.}
    report={"schema":"monitor-camera-calibration/v1","cameraId":"0",
            "cameraMetadata":camera_metadata,"display":display,
            "modes":{"720p240":{"imageSize":[1280,720],"profile":profile}}}
    (root/"calibration.json").write_text(json.dumps(report))
    cv2.imwrite(str(root/"target-01.png"),np.full((1440,3440),96,np.uint8))

    production=root/folder_names[0]/"flat-noise.mp4"
    production.parent.mkdir(parents=True)
    writer=cv2.VideoWriter(str(production),cv2.VideoWriter_fourcc(*"mp4v"),30,(1280,720),True)
    if not writer.isOpened():
        pytest.skip("OpenCV does not provide an MP4V encoder in this environment.")
    rng=np.random.default_rng(42)
    for _ in range(8):
        frame=np.clip(96+rng.normal(0.,3.,(720,1280)),0,255).astype(np.uint8)
        writer.write(cv2.cvtColor(frame,cv2.COLOR_GRAY2BGR))
    writer.release()
    for index,name in enumerate(folder_names):
        folder=root/name
        folder.mkdir(parents=True,exist_ok=True)
        view=_synthetic_geometry_views([index],camera_matrix,distortion)[0]
        np.savez_compressed(folder/"720p240-points.npz",object=view["object"],image=view["image"],
                            size=np.asarray([1280,720]),pose=np.asarray([index]))
        main_clip=folder/f"marker-{index+1:02d}-720p240.mp4"
        main_clip.write_bytes(production.read_bytes())
        if index==0:
            cv2.imwrite(str(folder/"photometric-target.png"),np.full((1440,3440),96,np.uint8))
            (folder/"photometric-captures.json").write_text(json.dumps({"status":"captured","pose":0,
                "captures":[{"target":"flat-096","targetPath":"photometric-target.png",
                             "videoPath":"flat-noise.mp4","repeatIndex":1,
                             "captureMode":"constrained-high-speed-240fps",
                             "profile":profile,"processingProfile":"camera2-isp-h264-mp4-1280x720"}]}))

    observations=load_dataset(root,report,pose_offset=0)["720p240"]
    assert len(observations)==4
    assert len(observations[0]["photometricCaptures"])==1
    shading={"status":"estimated","levels":[16,48,96,144,192,232],
             "response":{"16":0.,"48":32.,"96":80.,"144":128.,"192":176.,"232":216.},
             "blackCode":16.,"screenMap":np.ones((36,64),np.float32),
             "cameraMap":np.ones((36,64),np.float32)}
    solution={"cameraMatrix":camera_matrix,"distortionOpenCV":distortion,"meetsTarget":False}
    fitted=fit_noise_ggd(observations[:1],solution,display,shading,{"sigmaPx":0.})
    assert fitted["status"]=="provisional"
    estimate=evaluate_noise_model(fitted,96.,0.,0.)
    assert np.isfinite([estimate["mu"],estimate["alpha"],estimate["beta"]]).all()
    assert estimate["alpha"]>0 and estimate["beta"]>0

    portable={"schema":"monitor-camera-calibration/v1","cameraId":"0",
              "cameraMetadata":camera_metadata,"display":display,
              "sourceDatasetIds":[str(root)],
              "modes":{"720p240":{"noiseModel":fitted}},
              "rendererModels":{"schema":"monitor-camera-renderer-models/v1",
                                "evaluatorContract":build_evaluator_contract(),
                                "models":{"conditionalNoise":_renderer_contract_record(
                                    "conditionalNoise","/modes/720p240/noiseModel",fitted,[str(root)])}}}
    export_path=root/"synthetic-model-bundle.json"
    export_path.write_text(json.dumps(portable))
    exported=json.loads(export_path.read_text())
    assert exported["rendererModels"]["models"]["conditionalNoise"]["status"]=="provisional"
    reevaluated=evaluate_noise_model(exported["modes"]["720p240"]["noiseModel"],96.,0.,0.)
    assert reevaluated==estimate

    combined_root=tmp_path/"combined-session"
    # Keep the exported model outside the raw source session so integrity and combination
    # see only capture inputs and the original session report.
    export_path.unlink()
    combined_path,combined=combine([root],combined_root)
    sequence=combined["modes"]["720p240"]["photometricCaptureSequences"][0]
    assert sequence["captures"][0]["target"]=="flat-096"
    assert Path(sequence["captures"][0]["videoPath"]).is_file()
    assert (combined_path/"calibration.json").is_file()


def test_combiner_rejects_broken_lineage_cycles_and_incompatible_profiles(tmp_path):
    first=tmp_path/"first"
    second=tmp_path/"second"
    first.mkdir();second.mkdir()
    (first/"calibration.json").write_text(json.dumps({"combinedFrom":[{"path":"../second"}]}))
    (second/"calibration.json").write_text(json.dumps({"combinedFrom":[{"path":"../first"}]}))
    with pytest.raises(ValueError,match="lineage contains a cycle"):
        combine([first],tmp_path/"output")

    broken=tmp_path/"broken"
    broken.mkdir()
    (broken/"calibration.json").write_text(json.dumps({"combinedFrom":[{"path":"../missing-source"}]}))
    with pytest.raises(ValueError,match="No calibration.json found"):
        combine([broken],tmp_path/"output-broken")

    camera={"cameraId":"camera","cameraMetadata":{"cameraId":"camera"}}
    display={"name":"display","geometry":[3440,1440],"mm":[798,335],"radiusMm":3800}
    profile={"cropRegion":[0,0,4000,3000],"focusDistanceDiopters":2.5}
    base={"schema":"monitor-camera-calibration/v1","cameraId":"camera",
          "cameraMetadata":camera["cameraMetadata"],"display":display,
          "modes":{"720p240":{"imageSize":[1280,720],"profile":profile}}}
    changed=json.loads(json.dumps(base))
    changed["modes"]["720p240"]["profile"]["focusDistanceDiopters"]=2.7
    with pytest.raises(ValueError,match="Focus differs"):
        require_compatible([base,changed],[tmp_path/"a",tmp_path/"b"])
