import unittest
from types import SimpleNamespace
from tools.fit_physics_ball_trajectory import first_table_interval,over_table,Fitter


class TableSupportTests(unittest.TestCase):
    def test_exit_then_catch_net_return_is_excluded(self):
        xs=[-.2,.1,1,2.7,2.9,2.6,1.5]
        observations=[SimpleNamespace(frame=i,time=i*.01) for i in range(len(xs))]
        samples=[{'position':{'x':x,'y':0,'z':.2}} for x in xs]
        kept,excluded=first_table_interval(observations,samples,{'length':2.74,'width':1.525},.02)
        self.assertEqual([v.frame for v in kept],[1,2,3])
        self.assertEqual([v['frame'] for v in excluded],[0,4,5,6])
        self.assertEqual(excluded[-1]['reason'],'after-first-table-exit')

    def test_side_exit_and_missing_samples(self):
        observations=[SimpleNamespace(frame=i,time=i*.01) for i in range(4)]
        samples=[None,{'position':{'x':1,'y':0}}, {'position':{'x':1,'y':.8}}, {'position':{'x':1,'y':0}}]
        kept,_=first_table_interval(observations,samples,{'length':2.74,'width':1.525})
        self.assertEqual([v.frame for v in kept],[1])
        self.assertFalse(over_table({'x':3,'y':0},{'length':2.74,'width':1.525}))
        with self.assertRaises(ValueError):first_table_interval(observations,[],{})

    def test_direct_trial_cannot_escape_table(self):
        fitter=Fitter.__new__(Fitter)
        fitter.config={'enforceTableFootprint':True,'calibration':{'table':{'length':2.74,'width':1.525}}}
        fitter.simulate=lambda *args,**kwargs:{'samples':[{'position':{'x':3,'y':0,'z':.2}}]}
        self.assertEqual(fitter.direct_cost([]),1e6)
        self.assertEqual(fitter.direct_cost([],True)[1]['reason'],'outside-table-footprint')


if __name__=='__main__':unittest.main()
