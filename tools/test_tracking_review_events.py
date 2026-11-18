import json
import unittest
from types import SimpleNamespace
import numpy as np
from tools.tracking_review_events import first_visible,table_exit,kinematic_loss,review_events


class EventTests(unittest.TestCase):
    def test_visibility_and_table_exit_interpolate_between_frames(self):
        projector=SimpleNamespace(project=lambda p:(p['x'],50,10,1))
        samples=[{'position':{'x':-20,'y':0}}, {'position':{'x':20,'y':0}}]
        self.assertAlmostEqual(first_visible([0,1],samples,projector,100,100),.375)
        samples=[{'position':{'x':0,'y':0}}, {'position':{'x':2,'y':0}}]
        self.assertAlmostEqual(table_exit([0,1],samples,{'length':1,'width':1}),.5)

    def test_unexplained_velocity_reversal_and_smooth_control(self):
        times=np.arange(240)/240
        samples=[{'position':{'x':1000*t,'y':0}} for t in times]
        projector=SimpleNamespace(project=lambda p:(p['x'],100,10,1))
        smooth={i:SimpleNamespace(x=1000*t,y=100) for i,t in enumerate(times)}
        self.assertIsNone(kinematic_loss(times,smooth,samples,projector,[],True))
        collided={i:SimpleNamespace(x=1000*t if t<=.5 else 500-500*(t-.5),y=100) for i,t in enumerate(times)}
        event=kinematic_loss(times,collided,samples,projector,[],True)
        self.assertIsNotNone(event);self.assertLess(abs(event['timeSeconds']-.5),.04)

    def test_fit_end_is_not_reported_as_a_collision(self):
        times=np.arange(50)/100
        samples=[{'position':{'x':2*t,'y':0}} for t in times]
        projector=SimpleNamespace(project=lambda p:(p['x'],50,10,1))
        observations={i:SimpleNamespace(x=2*t,y=50) for i,t in enumerate(times)}
        result=review_events(times,{'samples':samples,'bounces':[]},observations,projector,{'length':.8,'width':1},100,100,.1,np.float64(.3),True)
        self.assertIsNone(result['physicalTrackabilityLoss'])
        self.assertAlmostEqual(next(e['timeSeconds'] for e in result['events'] if e['kind']=='table_exit'),.4)
        json.dumps(result)


if __name__=='__main__':unittest.main()
