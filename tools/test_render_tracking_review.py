import math
import unittest
import numpy as np
from types import SimpleNamespace
from tools.render_tracking_review import audio_interval,impact_countdown,state_lines,measurement,properly_tracked,exposure_ticks


class ReviewTests(unittest.TestCase):
    def test_audio_bins_are_contiguous_not_overlapping(self):
        pcm=np.arange(1000,dtype=np.float32)
        first,a=audio_interval(pcm,48000,-.0005,0,1/240)
        second,b=audio_interval(pcm,48000,-.0005,1/240,2/240)
        self.assertEqual(a['startSample'],24)
        self.assertEqual(a['endSample'],b['startSample'])
        self.assertEqual(len(first),200);self.assertEqual(len(second),200)
        np.testing.assert_array_equal(first,pcm[24:224])
        unavailable,info=audio_interval(pcm,48000,.1,0,.004)
        self.assertEqual(len(unavailable),0);self.assertFalse(info['complete'])

    def test_impact_uses_pts_and_supported_future(self):
        times=np.array([0,.004,.012,.016])
        impact=impact_countdown(.004,1,[{'t':.008}],times,.014)
        self.assertAlmostEqual(impact['framesRemaining'],.5)
        self.assertAlmostEqual(impact['secondsRemaining'],.004)
        self.assertIsNone(impact_countdown(.012,2,[{'t':.008}],times,.016))
        self.assertIsNone(impact_countdown(.004,1,[{'t':.015}],times,.014))

    def test_spin_is_signed_table_coordinate_rps(self):
        state={'position':dict(x=1,y=2,z=3),'velocity':dict(x=4,y=5,z=6),
               'omega':dict(x=0,y=-2*math.pi,z=4*math.pi)}
        text=' '.join(state_lines('ROBOT',state,None))
        self.assertIn('(+0.00, -1.00, +2.00)',text)
        self.assertIn('none within supported interval',text)

    def test_measurement_gate_and_perpendicular_exposure_ticks(self):
        projector=SimpleNamespace(project=lambda p:(p['x'],p['y'],4,1))
        state={'position':{'x':10,'y':15}}
        observation=SimpleNamespace(x=7,y=15,diameter=4,center_sigma=1,diameter_sigma_log=.2)
        self.assertTrue(properly_tracked(measurement(state,observation,projector)))
        observation.x=6
        self.assertFalse(properly_tracked(measurement(state,observation,projector)))
        self.assertFalse(properly_tracked(None))
        image=np.zeros((30,30,3),np.uint8)
        exposure_ticks(image,projector,[state,{'position':{'x':20,'y':15}}],(255,0,0))
        self.assertTrue(image[12,10].any());self.assertTrue(image[18,20].any())
        self.assertFalse(image[15,15].any())
        image[:]=0
        exposure_ticks(image,projector,[
            {'position':{'x':10,'y':15,'z':0},'velocity':{'x':1,'y':0,'z':0}},
            {'position':{'x':20,'y':15,'z':0},'velocity':{'x':0,'y':1,'z':0}}],(255,0,0))
        self.assertTrue(image[12,10].any());self.assertTrue(image[15,23].any())
        self.assertFalse(image[12,20].any())


if __name__=='__main__':unittest.main()
