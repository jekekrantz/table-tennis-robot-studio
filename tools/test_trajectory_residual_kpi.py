import unittest
import csv
import tempfile
from pathlib import Path
import numpy as np
from tools.trajectory_residual_kpi import score,compare
from tools.ball_image_model import render
from tools.local_background_inpainting import protected_masks
from tools.evaluate_trajectory_residual_kpi import write_outputs


class ResidualKpiTests(unittest.TestCase):
    def test_absolute_sum_does_not_cancel(self):
        result=score(np.array([[-2.,2.]]),np.zeros((1,2)),np.ones((1,2),bool))
        self.assertEqual(result['sumAbsY'],4);self.assertEqual(result['maeY'],2)

    def test_matched_noise_zero_excess(self):
        mask=np.ones((8,8),bool);prediction=np.ones((8,8))*70;image=prediction+.5
        result=score(prediction,image,mask);comparison=compare(result,[result.copy() for _ in range(4)])
        self.assertEqual(comparison['excessSumAbsY'],0);self.assertEqual(comparison['ratioToNoise'],1)

    def test_mask_ignores_outside_and_covers_dragged_ball(self):
        alpha,_=render([[x,32,10] for x in np.linspace(20,44,64)],(0,0,64,64))
        mask,_=protected_masks(alpha>.005,margin_px=6)
        self.assertTrue(mask[32,14]);self.assertTrue(mask[32,50])
        prediction=np.zeros((64,64));image=prediction.copy();image[~mask]=100
        self.assertEqual(score(prediction,image,mask)['sumAbsY'],0)
        # Both the missing real ball and the falsely rendered ball contribute.
        prediction[30:34,20:24]=10;image[30:34,38:42]=10
        self.assertEqual(score(prediction,image,mask)['sumAbsY'],320)

    def test_invalid_controls_and_zero_noise(self):
        s=score(np.ones((2,2)),np.zeros((2,2)),np.ones((2,2),bool))
        with self.assertRaises(ValueError):compare(s,[{**s,'pixels':3},s])
        zero={**s,'sumAbsY':0,'maeY':0};self.assertIsNone(compare(s,[zero,zero])['ratioToNoise'])
        with self.assertRaises(ValueError):score(np.zeros((2,2)),np.zeros((2,2)),np.zeros((2,2),bool))

    def test_export_preserves_absolute_sum_and_matched_noise_columns(self):
        value=score(np.ones((2,2)),np.zeros((2,2)),np.ones((2,2),bool));noise=compare(value,[value,value])
        row={'dataset':'test','frame':12,'timeSeconds':.05,'mainEvaluation':True,'heldOutFitSupport':True,'maskClippedByImage':False,
             'before':value,'after':value,'afterMatchedNoise':noise}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);write_outputs(root,[row])
            with (root/'frame-metrics.csv').open() as file:saved=list(csv.DictReader(file))[0]
            self.assertEqual(float(saved['afterSumAbsY']),4);self.assertEqual(float(saved['noiseMeanSumAbsY']),4)
            self.assertEqual(float(saved['ratioToNoise']),1);self.assertEqual(float(saved['excessSumAbsY']),0)


if __name__=='__main__':unittest.main()
