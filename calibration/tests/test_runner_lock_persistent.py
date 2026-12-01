"""Persistent primary-runner gate policy tests (flag-gated, unvalidated heuristic).

Contract: default 'conservative' is byte-identical to the original gate. 'persistent'
only adds a locked-state rescue for a UNIQUE clearly-largest track-consistent match
(e.g. overlapping duplicate detections of the same primary). It must still fail closed
on equal-size ambiguity, never relax the initial dominance gate, and never switch to a
far newcomer. Synthetic model mechanics + real selector/pipeline; NOT accuracy claims.
"""
import os
import unittest
from unittest.mock import patch

from primary_subject import (PrimarySubjectSelector, primary_subject_policy,
                             PRIMARY_GATE_ENV, PERSISTENT_AREA_RATIO)
from single_person import SinglePersonVideoRequired
from calibration.tests.test_primary_subject import (MAIN, SIMILAR, LARGER, result,
                                                    image, analyzer, Capture, run_video)

# Overlapping duplicate detections of the SAME primary: one clearly larger + taller.
DUP_BIG = [38., 18., 142., 282.]    # area 27456, h264
DUP_SMALL = [50., 30., 130., 270.]  # area 19200, h240  (ratio 1.43 >= 1.25)
# Two track-consistent matches where the larger-AREA one is SHORTER (height safety belt).
WIDE = [20., 20., 170., 260.]       # area 36000, h240 (shorter than MAIN h260)


def persistent_env():
    return patch.dict(os.environ, {PRIMARY_GATE_ENV: 'persistent'})


def conservative_env():
    return patch.dict(os.environ, {PRIMARY_GATE_ENV: 'conservative'})


def select(s, boxes, index=0, frame=None):
    r = result(boxes)[0]
    return s.select(image() if frame is None else frame,
                    r.keypoints.xy, r.keypoints.conf, r.boxes.xyxy, index, fps=30.)


class PolicySelectionTests(unittest.TestCase):
    def test_default_policy_is_conservative(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(primary_subject_policy(), 'conservative')
            self.assertEqual(PrimarySubjectSelector().policy, 'conservative')

    def test_invalid_env_falls_back_conservative(self):
        # case/whitespace are normalized (PERSISTENT / 'persistent ' are valid);
        # only genuinely unknown tokens fall back.
        for bad in ('', 'bogus', 'auto', 'persist', 'conservative-ish', '1'):
            with patch.dict(os.environ, {PRIMARY_GATE_ENV: bad}):
                self.assertEqual(primary_subject_policy(), 'conservative')
        for good in ('PERSISTENT', 'persistent ', ' Persistent '):
            with patch.dict(os.environ, {PRIMARY_GATE_ENV: good}):
                self.assertEqual(primary_subject_policy(), 'persistent')

    def test_env_and_explicit_policy_metadata(self):
        with persistent_env():
            self.assertEqual(primary_subject_policy(), 'persistent')
            self.assertEqual(PrimarySubjectSelector().metadata()['selection_policy'], 'persistent')
        # explicit argument overrides env
        with conservative_env():
            self.assertEqual(PrimarySubjectSelector(policy='persistent').policy, 'persistent')
        with persistent_env():
            self.assertEqual(PrimarySubjectSelector(policy='conservative').policy, 'conservative')

    def test_metadata_flags_heuristic_unvalidated(self):
        with persistent_env():
            m = PrimarySubjectSelector().metadata()
            self.assertTrue(m['heuristic_unvalidated'])
            self.assertFalse(m['identity_verified'])
            self.assertFalse(m['automatic_reacquisition'])


class PersistentRescueTests(unittest.TestCase):
    def test_overlapping_duplicate_rescued_only_under_persistent(self):
        # conservative: two overlapping matches -> fail closed (original contract)
        with conservative_env():
            s = PrimarySubjectSelector()
            self.assertEqual(select(s, [MAIN], 0), 0)
            self.assertIsNone(select(s, [DUP_BIG, DUP_SMALL], 1))
            self.assertEqual(s.status, 'primary_subject_lost')
            self.assertEqual(s.reason, 'ambiguous_correspondence')
        # persistent: unique largest+taller match rescued, track continues
        with persistent_env():
            s = PrimarySubjectSelector()
            self.assertEqual(select(s, [MAIN], 0), 0)
            self.assertEqual(select(s, [DUP_BIG, DUP_SMALL], 1), 0)
            self.assertEqual(s.state, 'locked')
            self.assertEqual(s.accepted_frames, 2)
            self.assertEqual(s.metadata()['selection_policy'], 'persistent')

    def test_rescue_retains_competitor_and_masks_overlapping_joints(self):
        with persistent_env():
            s = PrimarySubjectSelector()
            select(s, [MAIN], 0)
            select(s, [DUP_BIG, DUP_SMALL], 1)
            # competitor retained (not merged); overlapping primary joints suppressed
            self.assertGreater(s.suppressed_joint_observations, 0)
            self.assertGreater(s.overlap_frames, 0)

    def test_equal_size_duplicate_still_fails_closed_under_persistent(self):
        with persistent_env():
            s = PrimarySubjectSelector()
            select(s, [MAIN], 0)
            self.assertIsNone(select(s, [MAIN, MAIN], 1))
            self.assertEqual(s.status, 'primary_subject_lost')
            self.assertEqual(s.reason, 'ambiguous_correspondence')

    def test_two_equal_size_plausible_tracks_still_stop_under_persistent(self):
        with persistent_env():
            s = PrimarySubjectSelector()
            select(s, [MAIN], 0)
            select(s, [MAIN], 1)
            self.assertIsNone(select(s, [MAIN, [60., 20., 160., 280.]], 2))
            self.assertEqual(s.reason, 'ambiguous_correspondence')

    def test_height_safety_belt_vetoes_larger_area_but_shorter_match(self):
        # WIDE has larger area than MAIN but is shorter -> no unique dominant -> fail closed
        self.assertGreater((WIDE[2]-WIDE[0])*(WIDE[3]-WIDE[1]),
                           (MAIN[2]-MAIN[0])*(MAIN[3]-MAIN[1]))
        with persistent_env():
            s = PrimarySubjectSelector()
            select(s, [MAIN], 0)
            self.assertIsNone(select(s, [WIDE, MAIN], 1))
            self.assertEqual(s.reason, 'ambiguous_correspondence')

    def test_persistent_never_switches_to_far_larger_newcomer(self):
        with persistent_env():
            s = PrimarySubjectSelector()
            select(s, [MAIN], 0)
            # LARGER is far away -> fails motion continuity -> no match -> terminal loss
            self.assertIsNone(select(s, [LARGER], 1))
            self.assertEqual(s.reason, 'no_continuous_correspondence')

    def test_initial_dominance_gate_unchanged_under_persistent(self):
        # waiting-state equal-size competitors still rejected (rescue is locked-only)
        with persistent_env():
            for boxes in ([MAIN, SIMILAR], [SIMILAR, MAIN]):
                s = PrimarySubjectSelector()
                self.assertIsNone(select(s, boxes))
                self.assertEqual(s.status, 'primary_subject_ambiguous')
                self.assertEqual(s.reason, 'no_clearly_dominant_separable_candidate')


class PersistentPipelineTests(unittest.TestCase):
    def test_pipeline_rescues_duplicate_under_persistent_only(self):
        packets = [result([MAIN]), result([DUP_BIG, DUP_SMALL])]
        with conservative_env():
            a = analyzer(packets); cap = Capture([image()] * 2)
            with self.assertRaises(SinglePersonVideoRequired) as exc:
                run_video(a, cap)
            self.assertEqual(exc.exception.reason, 'ambiguous_correspondence')
            self.assertIsNone(a.last_video_metadata)
        with persistent_env():
            a = analyzer(packets); cap = Capture([image()] * 2)
            rows = run_video(a, cap)
            self.assertTrue(all(r['pose_detected'] for r in rows))
            self.assertEqual(a.last_video_metadata['subject_selection']['selection_policy'],
                             'persistent')
            self.assertEqual(a.last_video_metadata['subject_selection']['selected_frame_count'], 2)

    def test_pipeline_single_subject_byte_identical_across_policies(self):
        # No multi-match ambiguity -> persistent is a no-op; same detection outcome.
        packets = [result([MAIN]), result([MAIN]), result([MAIN])]
        outcomes = {}
        for env in (conservative_env, persistent_env):
            with env():
                a = analyzer(packets); cap = Capture([image()] * 3)
                rows = run_video(a, cap)
                outcomes[env.__name__] = [(r['pose_detected'], r['landmarks'][5].x,
                                           r['landmarks'][5].visibility) for r in rows]
        self.assertEqual(outcomes['conservative_env'], outcomes['persistent_env'])


if __name__ == '__main__':
    unittest.main()
