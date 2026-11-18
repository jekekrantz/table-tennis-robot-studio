"""Compatibility checks for the prepared-bracket adapter's optional pixel mask."""
import sys
import tempfile
import unittest
from pathlib import Path
import cv2
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parent))
from table_camera_calibration_prototype import load_feature_map, score_projected_groups, project_camera_groups, camera_from_table_parameters
import pycolmap

class PreparedFitterTest(unittest.TestCase):
    def test_side_view_prior_is_soft_symmetric_and_favors_center(self):
        from pyramid_direct_autocalibration_experiment import side_view_prior
        p=np.array([.5,.5,.5,0])
        self.assertLess(side_view_prior([0,2,.5],p),side_view_prior([2,0,.5],p))
        self.assertEqual(side_view_prior([0,2,.5],p),side_view_prior([0,-2,.5],p))
        self.assertLess(side_view_prior([0,2,.5],p),side_view_prior([0,2,.5],[.8,.8,.5,0]))

    def test_eroded_surface_mask_does_not_disable_real_stripes(self):
        from table_camera_calibration_prototype import dense_feature_lines,project_opencv
        camera=pycolmap.Camera(model='OPENCV',width=640,height=360,params=[500,500,320,180,0,0,0,0])
        up=np.array([0,-.97,-.24]);up/=np.linalg.norm(up)
        r,t,_=camera_from_table_parameters([0,-3,.9,0],up)
        image=np.full((360,640,3),35,np.uint8)
        corners=np.array([[-1.37,-.7625,0],[1.37,-.7625,0],[1.37,.7625,0],[-1.37,.7625,0]])
        uv,_=project_opencv(corners@r.T+t,camera,1)
        cv2.fillConvexPoly(image,np.int32(uv),(85,85,85))
        for name,lines in dense_feature_lines(0).items():
            if name in ('net tape','net posts'):continue
            for points in lines:
                uv,_=project_opencv(points@r.T+t,camera,1)
                cv2.polylines(image,[np.int32(uv)],False,(235,235,235),2,cv2.LINE_AA)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'stripes.png';cv2.imwrite(str(path),image)
            fmap=load_feature_map(path,640)
            fmap.surface_clear[:]=0
            score,parts=score_projected_groups(project_camera_groups(r,t,camera,fmap),fmap)
            self.assertGreater(parts['border_paired_edge'],0)
            self.assertGreater(parts['border_stripe_response'],0)
            rr,tt,_=camera_from_table_parameters([3.4,1.39,1.7,4.23],up)
            wrong,_=score_projected_groups(project_camera_groups(rr,tt,camera,fmap),fmap)
            self.assertGreater(score,wrong+.2)

    def test_net_seeds_recover_a_metric_pose_within_height_bounds(self):
        from pyramid_direct_autocalibration_experiment import net_endpoint_pose_seeds
        from table_camera_calibration_prototype import project_opencv
        camera=pycolmap.Camera(model='OPENCV',width=640,height=360,params=[500,500,320,180,0,0,0,0])
        up=np.array([0,-.97,-.24]);up/=np.linalg.norm(up)
        r,t,_=camera_from_table_parameters([.5,-2,.6,0],up)
        points=np.array([[0,-.7625,.15],[0,.7625,.15]])
        uv,_=project_opencv(points@r.T+t,camera,1)
        image=np.full((360,640,3),70,np.uint8)
        cv2.line(image,tuple(np.int32(uv[0])),tuple(np.int32(uv[1])),(240,240,240),3,cv2.LINE_AA)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'net.png';cv2.imwrite(str(path),image)
            fmap=load_feature_map(path,640)
            seeds=net_endpoint_pose_seeds(fmap,up,camera)
            self.assertTrue(seeds)
            self.assertTrue(all(.13 <= seed[2] <= 1.2 for seed in seeds))
            self.assertLess(min(abs(seed[2]-.6) for seed in seeds),.1)

    def test_net_tape_evidence_prefers_aligned_tape(self):
        from pyramid_direct_autocalibration_experiment import net_tape_evidence
        from table_camera_calibration_prototype import project_opencv
        camera=pycolmap.Camera(model='OPENCV',width=640,height=360,params=[500,500,320,180,0,0,0,0])
        up=np.array([0,-.97,-.24]);up/=np.linalg.norm(up)
        r,t,_=camera_from_table_parameters([.5,-2,.6,0],up)
        corners=np.array([[0,-.7625,.15],[0,.7625,.15],[0,.7625,.135],[0,-.7625,.135]])
        uv,_=project_opencv(corners@r.T+t,camera,1)
        image=np.full((360,640,3),70,np.uint8)
        cv2.fillConvexPoly(image,np.int32(uv),(240,240,240),cv2.LINE_AA)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'tape.png';cv2.imwrite(str(path),image)
            fmap=load_feature_map(path,640)
            correct=net_tape_evidence({'rotation':r,'translation':t},camera,fmap)
            wrong=net_tape_evidence({'rotation':r,'translation':t+[.5,0,0]},camera,fmap)
            self.assertGreater(correct,wrong)
            self.assertGreater(correct,.1)

    def test_partial_line_initialization_recovers_height_without_four_corners(self):
        from pyramid_direct_autocalibration_experiment import partial_table_line_seeds
        from table_camera_calibration_prototype import project_opencv
        camera=pycolmap.Camera(model='OPENCV',width=640,height=360,params=[500,500,320,180,0,0,0,0])
        up=np.array([0,-.97,-.24]);up/=np.linalg.norm(up)
        r,t,_=camera_from_table_parameters([.5,-3,.9,0],up)
        image=np.full((360,640,3),35,np.uint8)
        def paint(points,color):
            uv,_=project_opencv(np.array(points)@r.T+t,camera,1)
            cv2.fillConvexPoly(image,np.int32(uv),color,cv2.LINE_AA)
        paint([[-1.37,-.7625,0],[1.37,-.7625,0],[1.37,.7625,0],[-1.37,.7625,0]],(85,85,85))
        for y in (-.7625,.7425):
            paint([[-1.37,y,0],[1.37,y,0],[1.37,y+.02,0],[-1.37,y+.02,0]],(240,240,240))
        paint([[0,-.7625,.15],[0,.7625,.15],[0,.7625,.135],[0,-.7625,.135]],(240,240,240))
        net,_=project_opencv(np.array([[0,-.7625,.15],[0,.7625,.15]])@r.T+t,camera,1)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'partial.png';cv2.imwrite(str(path),image)
            fmap=load_feature_map(path,640)
            seeds=partial_table_line_seeds(fmap,up,camera,net/[640,360])
            self.assertTrue(seeds)
            self.assertTrue(all(.13<=seed[2]<=1.2 for seed in seeds))
            expected,_=project_opencv(t[None,:],camera,1)
            self.assertTrue(any(abs(seed[2]-.9)<.1 and np.linalg.norm(seed[:2]-expected[0]/[640,360])<.03 for seed in seeds))

    def test_optional_valid_mask_preserves_old_score_and_excludes_missing_pixels(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'image.png'
            rng=np.random.default_rng(2)
            image=np.uint8(rng.integers(50,120,(360,640,3)))
            cv2.line(image,(0,250),(639,300),(240,240,240),8)
            cv2.imwrite(str(path),image)
            fmap=load_feature_map(path,640)
            camera=pycolmap.Camera(model='OPENCV',width=640,height=360,params=[500,500,320,180,0,0,0,0])
            up=np.array([0,-.97,-.24]);up/=np.linalg.norm(up)
            rotation,translation,_=camera_from_table_parameters([.3,-2,.8,0],up)
            projected=project_camera_groups(rotation,translation,camera,fmap)
            old=score_projected_groups(projected,fmap)
            fmap.valid_mask=np.ones((fmap.height,fmap.width),np.float32)
            new=score_projected_groups(projected,fmap)
            self.assertEqual(old,new)
            fmap.valid_mask[:]=0
            _,parts=score_projected_groups(projected,fmap)
            self.assertEqual(parts['visible'],0)

if __name__=='__main__':
    cv2.setNumThreads(1)
    unittest.main()
