#!/usr/bin/env python3
"""Regression checks for the table calibration annotation backend."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from table_calibration_annotation_server import AnnotationStore


REPOSITORY = Path(__file__).resolve().parents[1]
ARTIFACTS = REPOSITORY / "artifacts" / "table-camera-calibration-prototype"
IMAGES = Path("/tmp/table-calibration-images")


class AnnotationServerTest(unittest.TestCase):
    def setUp(self):
        if not IMAGES.is_dir():
            self.skipTest(f"source images are unavailable at {IMAGES}")
        self.temporary = tempfile.TemporaryDirectory(prefix="table-annotation-test-")
        self.artifacts = Path(self.temporary.name)
        for name in (
            "summary.json", "refined_camera_to_table_poses.json", "sfm_camera_poses.json"
        ):
            shutil.copy2(ARTIFACTS / name, self.artifacts / name)
        self.store = AnnotationStore(IMAGES, self.artifacts)

    def tearDown(self):
        if hasattr(self, "temporary"):
            self.temporary.cleanup()

    def test_twenty_line_controls_refit_projected_table_lines(self):
        name = self.store.image_names[0]
        frame = self.store.frame(name)
        handles = frame["proposed"]["handles"]

        self.assertEqual({key: len(value) for key, value in handles.items()}, {
            "outer": 4,
            "inner": 4,
            "doubles": 2,
            "seam": 2,
        })
        controls = self.store.initialize_line_controls(
            self.store.validate_points(handles)
        )
        noise_set = {key: [True, True] for key in controls}
        result = self.store.fit_pose(
            name, handles, reviewed=True, line_control_noise_set=noise_set
        )

        self.assertEqual(result["metrics"]["fitMode"], "line_controls")
        self.assertEqual(result["metrics"]["pointCount"], 20)
        self.assertEqual(result["metrics"]["excludedControlCount"], 0)
        self.assertLess(result["metrics"]["afterRmsPx"], 1.5)
        self.assertLess(result["metrics"]["afterRmsPx"], result["metrics"]["beforeRmsPx"])
        self.assertLess(result["metrics"]["cameraCentreDeltaCm"], 2.0)
        saved = json.loads((self.artifacts / "ground_truth_annotations.json").read_text())
        self.assertTrue(saved["frames"][name]["reviewed"])
        self.assertEqual(len(saved["frames"][name]["lineControls"]), 10)
        self.assertEqual(len(saved["frames"][name]["lineReliability"]), 10)
        self.assertEqual(len(saved["frames"][name]["lineControlNoisePx"]), 10)
        self.assertTrue(all(
            all(values)
            for values in saved["frames"][name]["lineControlNoiseSet"].values()
        ))
        self.assertLess(result["metrics"]["afterWeightedRmsSigma"], 1.0)

    def test_fit_pose_excludes_unreliable_controls(self):
        name = self.store.image_names[0]
        frame = self.store.frame(name)
        handles = frame["proposed"]["handles"]
        points = self.store.validate_points(handles)
        controls = self.store.initialize_line_controls(points)
        reliability = {
            key: [True, True]
            for key in controls
        }
        reliability["doubles:0"] = [False, False]
        reliability["outer:0"] = [False, True]
        noise_set = {key: [True, True] for key in controls}
        noise = {key: [4.0, 4.0] for key in controls}
        noise["outer:0"] = [40.0, 12.0]
        noise["inner:0"] = [0.25, 4.0]

        result = self.store.fit_pose(
            name, handles, reviewed=True, line_controls=controls,
            line_reliability=reliability, line_control_noise=noise,
            line_control_noise_set=noise_set,
        )

        self.assertEqual(result["metrics"]["pointCount"], 17)
        self.assertEqual(result["metrics"]["excludedControlCount"], 3)
        self.assertEqual(result["metrics"]["reliableLineCount"], 9)
        saved = json.loads(
            (self.artifacts / "ground_truth_annotations.json").read_text()
        )
        self.assertEqual(
            saved["frames"][name]["lineReliability"]["doubles:0"],
            [False, False],
        )
        self.assertEqual(
            saved["frames"][name]["lineControlNoisePx"]["outer:0"],
            [40.0, 12.0],
        )
        self.assertEqual(
            saved["frames"][name]["lineControlNoisePx"]["inner:0"],
            [1.0, 4.0],
        )

    def test_fit_pose_rejects_too_few_reliable_controls(self):
        name = self.store.image_names[0]
        frame = self.store.frame(name)
        handles = frame["proposed"]["handles"]
        controls = self.store.initialize_line_controls(
            self.store.validate_points(handles)
        )
        reliability = {key: [False, False] for key in controls}
        noise_set = {key: [True, True] for key in controls}
        for key in list(reliability)[:3]:
            reliability[key] = [True, True]

        with self.assertRaisesRegex(ValueError, "At least 8 covariance-set"):
            self.store.fit_pose(
                name, handles, line_reliability=reliability,
                line_control_noise_set=noise_set,
            )

        with self.assertRaisesRegex(ValueError, "At least 8 covariance-set"):
            self.store.fit_pose(name, handles)

    def test_joint_fit_uses_shared_sfm_table_transform(self):
        names = self.store.image_names[:3]
        for name in names:
            frame = self.store.frame(name)
            handles = frame["proposed"]["handles"]
            points = self.store.validate_points(handles)
            controls = self.store.initialize_line_controls(points)
            noise_set = {key: [True, True] for key in controls}
            self.store.save_frame(
                name, handles, reviewed=True, line_controls=controls,
                line_control_noise_set=noise_set,
            )

        result = self.store.fit_all_annotated()

        self.assertEqual(result["summary"]["frameCount"], 3)
        self.assertEqual(set(result["frames"]), set(names))
        self.assertGreater(result["summary"]["worldUnitsPerMetre"], 0)
        self.assertTrue(np.isfinite(result["summary"]["afterWeightedRmsSigma"]))
        saved = json.loads(
            (self.artifacts / "ground_truth_annotations.json").read_text()
        )
        self.assertIn("globalRefit", saved)
        self.assertTrue(all(
            "globalRefitPose" in saved["frames"][name] for name in names
        ))
        unannotated = self.store.frame(self.store.image_names[3])
        self.assertIn("globalRefit", unannotated)
        self.assertIsNone(unannotated["globalRefit"]["metrics"])

        changed = saved["frames"][names[0]]
        changed_noise = changed["lineControlNoisePx"]
        changed_noise["outer:0"][0] = 25.0
        self.store.save_frame(
            names[0], changed["points"], reviewed=True,
            line_controls=changed["lineControls"],
            line_reliability=changed["lineReliability"],
            line_control_noise=changed_noise,
            line_control_noise_set=changed["lineControlNoiseSet"],
        )
        invalidated = json.loads(
            (self.artifacts / "ground_truth_annotations.json").read_text()
        )
        self.assertTrue(invalidated["globalRefit"]["stale"])
        self.assertTrue(all(
            "globalRefitPose" in invalidated["frames"][name] for name in names
        ))

    def test_new_run_archives_then_starts_empty(self):
        name = self.store.image_names[0]
        handles = self.store.frame(name)["proposed"]["handles"]
        self.store.save_frame(name, handles, reviewed=True)

        result = self.store.new_run("Second pass")

        archive = self.artifacts / result["archive"]
        self.assertTrue(archive.is_file())
        archived = json.loads(archive.read_text())
        self.assertIn(name, archived["frames"])
        current = json.loads(
            (self.artifacts / "ground_truth_annotations.json").read_text()
        )
        self.assertEqual(current["runLabel"], "Second pass")
        self.assertEqual(current["frames"], {})
        self.assertEqual(current["previousRunArchive"], result["archive"])


if __name__ == "__main__":
    unittest.main()
