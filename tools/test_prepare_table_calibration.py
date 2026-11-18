import unittest
import cv2
import numpy as np
from tools.prepare_table_calibration import encode, linearize, repeat_median, fuse_preview, evidence


class CalibrationPreparationTest(unittest.TestCase):
    def scene(self):
        image = np.full((96,160,3), .08, np.float32)
        image[:,70:77] = .55
        return image

    def test_srgb_conversion(self):
        values = np.array([0,8,100,240,255],np.uint8)
        np.testing.assert_array_equal(encode(linearize(values)),values)

    def test_transient_occluder_rejected_with_two_repeat_support(self):
        original = self.scene()
        frames = [encode(original) for _ in range(3)]
        frames[2][30:60,20:50] = 240
        rgb, stats = repeat_median(frames)
        self.assertTrue(stats['transient'][40,35])
        self.assertEqual(stats['support'][40,35],2)
        self.assertTrue(stats['valid'][40,35])
        self.assertAlmostEqual(float(rgb[40,35,0]),.08,delta=.004)
        self.assertFalse(stats['valid'].dtype == np.float32)

    def test_two_conflicting_repeats_remain_invalid(self):
        frames = [encode(self.scene()) for _ in range(2)]
        frames[1][30:60,20:50] = 240
        rgb, stats = repeat_median(frames)
        self.assertFalse(stats['valid'][40,35])
        self.assertEqual(float(rgb[40,35].sum()),0)

    def test_global_lighting_change_does_not_become_local_occlusion(self):
        image = self.scene()
        rgb, stats = repeat_median([encode(image*g) for g in (.8,1,1.1)])
        self.assertGreater(stats['valid'].mean(),.99)
        self.assertAlmostEqual(float(rgb[40,35,0]),.08,delta=.004)

    def test_static_sensor_noise_does_not_erase_the_image(self):
        rng = np.random.default_rng(9)
        image = self.scene()
        frames = [encode(np.clip(image+rng.normal(0,.008,image.shape),0,1)) for _ in range(3)]
        rgb, stats = repeat_median(frames)
        self.assertGreater(stats['valid'].mean(),.95)
        self.assertAlmostEqual(float(np.median(rgb[20:70,20:50,0])),.08,delta=.004)

    def test_expected_subpixel_edge_variance_is_not_a_moving_occluder(self):
        image=encode(self.scene())
        frames=[cv2.warpAffine(image,np.float32([[1,0,shift],[0,1,0]]),(160,96),borderMode=cv2.BORDER_REPLICATE) for shift in (-.35,0,.35)]
        _, stats=repeat_median(frames,registration_sigma_px=.5)
        self.assertTrue(stats['valid'][:,68:79].all())
        self.assertFalse(stats['transient'][:,68:79].any())
        frames[2][30:60,20:50]=240
        _,stats=repeat_median(frames,registration_sigma_px=.5)
        self.assertTrue(stats['transient'][40,35])

    def test_preview_fallback_keeps_mask_invalid_without_black_holes(self):
        images=[encode(self.scene()) for _ in range(3)]
        masks=[np.ones((96,160),bool) for _ in images]
        for mask in masks:mask[20:40,20:40]=False
        preview,valid=fuse_preview(images,masks)
        self.assertFalse(valid[30,30])
        self.assertGreater(preview[30,30].mean(),30)

    def test_geometry_evidence_does_not_use_fusion_seams(self):
        image = self.scene()
        exposures = [encode(np.clip(image*gain,0,1)) for gain in (.5,1,2)]
        masks = [np.ones(image.shape[:2],bool) for _ in exposures]
        fused, valid = fuse_preview(exposures,masks)
        self.assertEqual(fused.shape,image.shape)
        self.assertTrue(valid.all())
        maps = evidence(exposures,masks)
        # White-line evidence exists; no new line appears in the flat tabletop.
        self.assertGreater(maps['gradient'][:,68:79].max(),.2)
        self.assertEqual(float(maps['gradient'][:,20:40].max()),0)
        self.assertTrue(np.all(maps['edgeSupport'][maps['valid']] >= 2))

    def test_invalid_boundaries_do_not_create_evidence(self):
        images = [encode(self.scene()) for _ in range(3)]
        masks = [np.ones((96,160),bool) for _ in images]
        for image,mask in zip(images,masks):
            image[:,20:30] = 0
            mask[:,20:30] = False
        maps = evidence(images,masks)
        self.assertEqual(float(maps['gradient'][:,17:33].max()),0)


if __name__ == '__main__':
    cv2.setNumThreads(1)
    unittest.main()
