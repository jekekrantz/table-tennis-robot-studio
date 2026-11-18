import unittest
import cv2
import numpy as np
from tools.nearest_stripe_initialization import stripe_pose,initialize,project,WIDTH,LENGTH,propagated_marking_sigma,stripe_metric_uncertainty,marking_geometry,image_line


def fixture(height=.6,roll=0,yaw_offset=.5,noise=0):
    w,h=1280,720;k=np.array([[1088.,0,w/2],[0,1088.,h/2],[0,0,1]])
    center=np.array([yaw_offset,-1.8,height])
    forward=-center/np.linalg.norm(center)
    right=np.cross(forward,[0,0,1]);right/=np.linalg.norm(right)
    down=np.cross(forward,right)
    rotation=np.stack((right,down,forward))
    angle=np.deg2rad(roll);rotation=np.array([[np.cos(angle),-np.sin(angle),0],[np.sin(angle),np.cos(angle),0],[0,0,1]])@rotation
    translation=-rotation@center;up=rotation[:,2]
    image=np.full((h,w,3),35,np.uint8)
    def paint(points,value):
        uv,good=project(points,rotation,translation,k)
        if good.all():cv2.fillConvexPoly(image,np.int32(np.rint(uv)),(value,)*3,cv2.LINE_AA)
    paint([[-1.37,-WIDTH/2,0],[1.37,-WIDTH/2,0],[1.37,WIDTH/2,0],[-1.37,WIDTH/2,0]],85)
    for y in (-WIDTH/2,WIDTH/2-.02):
        paint([[-1.37,y,0],[1.37,y,0],[1.37,y+.02,0],[-1.37,y+.02,0]],235)
    paint([[-1.37,-.0015,0],[1.37,-.0015,0],[1.37,.0015,0],[-1.37,.0015,0]],235)
    paint([[0,-WIDTH/2,.150],[0,WIDTH/2,.150],[0,WIDTH/2,.135],[0,-WIDTH/2,.135]],235)
    if noise:
        image=np.uint8(np.clip(image.astype(float)+np.random.default_rng(8).normal(0,noise,image.shape),0,255))
    net,_=project([[0,-WIDTH/2,.150],[0,WIDTH/2,.150]],rotation,translation,k)
    return image,k,up,rotation,translation,net


class NearestStripeTest(unittest.TestCase):
    def test_exact_stripe_geometry_recovers_metric_height_and_side_distance(self):
        for height in (.13,.3,.6,1.2):
            for roll in (-20,0,20):
                with self.subTest(height=height,roll=roll):
                    image,k,n,r,t,net=fixture(height,roll)
                    outer,_=project([[-.8,-WIDTH/2,0],[.8,-WIDTH/2,0]],r,t,k)
                    inner,_=project([[-.8,-WIDTH/2+.02,0],[.8,-WIDTH/2+.02,0]],r,t,k)
                    recovered=stripe_pose(outer,inner,k,n)
                    self.assertIsNotNone(recovered)
                    rr,tt=recovered;c=-rr.T@tt
                    self.assertAlmostEqual(c[2],height,places=8)
                    self.assertAlmostEqual(c[1],-1.8,places=8)

    def test_image_detection_with_roll_noise_and_perspective(self):
        for height,roll,offset in [(.3,0,.5),(.6,15,.5),(1.1,-15,-.5),(.6,0,0)]:
            with self.subTest(height=height,roll=roll):
                image,k,n,r,t,net=fixture(height,roll,offset,noise=1)
                proposals=initialize(image,k,n,net,limit=20)
                self.assertTrue(proposals)
                self.assertTrue(all(.13<=p['heightM']<=1.2 for p in proposals))
                self.assertTrue(any(abs(p['heightM']-height)<.15*height+.025 for p in proposals))
                self.assertTrue(any(p['additionalMarkingSupport'] for p in proposals))

    def test_propagated_gaussian_uncertainty_matches_monte_carlo(self):
        image,k,n,r,t,net=fixture(.6,12)
        outer,_=project([[-.8,-WIDTH/2,0],[.8,-WIDTH/2,0]],r,t,k)
        inner,_=project([[-.8,-WIDTH/2+.02,0],[.8,-WIDTH/2+.02,0]],r,t,k)
        plane=k.T@image_line(net)
        normal=inner.mean(axis=0)-outer.mean(axis=0);normal/=np.linalg.norm(normal)
        points,_=marking_geometry('far')
        predicted=propagated_marking_sigma(outer,inner,k,n,0,plane,'far',.2)
        rr,tt=stripe_pose(outer,inner,k,n)
        along=(-.150*(plane@n)-plane@tt)/(plane@rr[:,0])
        nominal,_=project(points,rr,tt+along*rr[:,0],k)
        tangent=nominal[-1]-nominal[0];cross=np.array([-tangent[1],tangent[0]])/np.linalg.norm(tangent)
        locations=[];heights=[]
        for error in np.random.default_rng(123).normal(0,.2,(600,2)):
            rr,tt=stripe_pose(outer+error[0]*normal,inner+error[1]*normal,k,n)
            heights.append(float((-rr.T@tt)[2]))
            along=(-.150*(plane@n)-plane@tt)/(plane@rr[:,0])
            uv,_=project(points,rr,tt+along*rr[:,0],k)
            locations.append((uv[len(points)//2]-nominal[len(points)//2])@cross)
        index=len(points)//2
        self.assertAlmostEqual(np.std(locations)/predicted[index],1,delta=.12)
        metrics=stripe_metric_uncertainty(outer,inner,k,n,.2)
        self.assertAlmostEqual(np.std(heights)/metrics['heightSigmaM'],1,delta=.12)
        larger=propagated_marking_sigma(outer,inner,k,n,0,plane,'far',.4)
        np.testing.assert_allclose(larger,predicted*2)

    def test_floor_distractor_is_not_a_tabletop_stripe(self):
        image,k,n,r,t,net=fixture()
        cv2.rectangle(image,(180,645),(600,658),(235,235,235),-1)
        proposals=initialize(image,k,n,net)
        self.assertTrue(proposals)
        self.assertTrue(all(np.array(p['outer'])[:,1].mean()<620 for p in proposals))

    def test_width_scan_is_independent_of_pose_height_bounds(self):
        image,k,n,*_=fixture(1.5)
        scans=initialize(image,k,n,scan_only=True)
        self.assertTrue(scans)
        self.assertTrue(all('heightM' not in scan and 'cameraCenter' not in scan for scan in scans))
        for scan in scans:
            np.testing.assert_allclose(np.linalg.norm(np.array(scan['inner'])-scan['outer'],axis=1),scan['widthsPx'],atol=1e-5)

    def test_blank_and_single_edge_do_not_invent_metric_scale(self):
        image,k,n,*_=fixture()
        image[:]=70
        self.assertEqual(initialize(image,k,n),[])
        image[400:]=180
        self.assertEqual(initialize(image,k,n),[])


if __name__=='__main__':
    cv2.setNumThreads(1);unittest.main()
