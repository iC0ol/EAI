"""Independent CPU checks of V1.1 containment, complete motion, and event handling."""

from dataclasses import replace
import unittest

import numpy as np

from cac_geometry.certificates import (
    Check, Clearance, ContinuousBudget, DepthSlab, Envelope, Halfspaces, Status, TubePath,
    robust_containment, slab_containment,
)
from cac_geometry.prefix import (
    ControllerObservation, CrossingPhase, Event, EventCandidate,
    GeometryDescriptor, GeometryKey, NamedClearance, NativeSegment, RelationDomain, RelationPath,
    confirm_event, select_prefix,
)


class IndependentReview(unittest.TestCase):
    def test_correlated_support_against_known_factor(self):
        rng = np.random.default_rng(20261202)
        beta = 1.75
        for rank in (0, 1, 3, 6):
            for _ in range(16):
                # Integer factors keep the input covariance exactly representable.
                factor = rng.integers(-3, 4, (6, rank)).astype(float)
                covariance = factor @ factor.T
                center = rng.integers(-8, 9, 6) / 8
                normal = rng.integers(-4, 5, 6).astype(float)
                normal[0] = 1
                support = normal @ center + beta * np.linalg.norm(factor.T @ normal)
                for scale in (0.5, 8.0):
                    for offset, expected in [(-0.03125, "FAIL"), (0.03125, "PASS")]:
                        with self.subTest(rank=rank, scale=scale, expected=expected):
                            result = robust_containment(
                                center, covariance, (scale * normal)[None, :],
                                np.array([scale * (support + offset)]), beta,
                                psd_atol=1e-12, cert_margin=1e-8 * scale,
                            )
                            self.assertEqual(result.status.value, expected)

    def test_underflow_cannot_certify_oversized_ellipsoid(self):
        result = robust_containment([0], [[1e-120]], [[1e-120]], [5e-181], 1)
        self.assertIn(result.status.value, ("FAIL", "UNKNOWN"))

    def test_missing_or_overconservative_depth_certificate(self):
        factor = np.array([[1], [1], [0], [0], [0], [0]])
        tube = Envelope(np.zeros(6), factor)
        wide = Halfspaces.unrestricted(5)
        narrow = Halfspaces([[1, 0, 0, 0, 0]], [0.125])
        left = DepthSlab(-2, 0, narrow, "left")
        right = DepthSlab(0, 2, wide, "right")
        # This rank-one tube has x=rho, so every point in the left slab
        # satisfies x<=0.125. Its full lateral projection reaches x=1.
        self.assertIn(slab_containment(tube, [left, right]).status.value, ("PASS", "UNKNOWN"))
        gap = [DepthSlab(-2, -0.03, wide, "left"), DepthSlab(0.03, 2, wide, "right")]
        self.assertEqual(slab_containment(tube, gap).status.value, "UNKNOWN")
        whole = DepthSlab(-2, 2, wide, "whole")
        self.assertEqual(slab_containment(tube, [whole]).status.value, "PASS")

    def test_eighth_step_off_center_collision(self):
        key = GeometryKey("held_object", "box", "local", "approach")
        slab = DepthSlab(-2, 2, Halfspaces.unrestricted(5), "known")
        descriptor = GeometryDescriptor((RelationDomain(key, (slab,)),), ("obstacle",))
        observation = ControllerObservation("frame0", (key,), True, "scene")
        relative = RelationPath(key, TubePath(lambda _: Envelope.point(np.zeros(6)), 0))
        budget = ContinuousBudget(max_intervals=64, max_depth=8)

        def evaluate(obstacle_present):
            chunk = []
            for step in range(1, 11):
                if obstacle_present and step == 8:
                    # Positive at s=0, s=0.5 and s=1. Negative at s=3/8.
                    gap = Clearance(lambda s: abs(s - 0.375) - 0.0625, rate=1)
                else:
                    gap = Clearance(lambda _: 0.25, rate=0)
                bounds = (NamedClearance("obstacle", gap),)
                chunk.append(NativeSegment((step,), (relative,), bounds, ()))
            return select_prefix(observation, chunk, descriptor, budget=budget)

        blocked = evaluate(True)
        self.assertEqual((blocked.h, blocked.first_rejected_step), (7, 8))
        self.assertEqual(blocked.steps[-1].safety.status.value, "FAIL")
        self.assertEqual(evaluate(False).h, 10)

    def test_confirmation_requires_applicable_post_event_certificate(self):
        approach = GeometryKey("object", "box", "local", "approach")
        contact = replace(approach, mode="contact")
        slab = DepthSlab(-1, 1, Halfspaces.unrestricted(5), "known")
        domain_before = RelationDomain(approach, (slab,))
        domain_after = RelationDomain(contact, (slab,))
        descriptor = GeometryDescriptor((domain_before, domain_after), ())
        old = ControllerObservation("before", (approach,), True, "scene")
        fresh = replace(old, observation_id="fresh")
        path = TubePath(lambda _: Envelope.point(np.zeros(6)), 0)
        evidence = Check(Status.PASS, "synthetic_confirmation")
        candidate = EventCandidate(
            Event("contact", approach, contact), evidence,
            (CrossingPhase(0, 0.5, approach, path, ()), CrossingPhase(0.5, 1, contact, path, ())),
        )
        segment = NativeSegment((1,), (RelationPath(approach, path),), (), (candidate,))
        budget = ContinuousBudget(16, 3)
        first = select_prefix(old, [segment], descriptor, budget=budget)
        self.assertEqual(first.h, 0)
        token = confirm_event(first, fresh, segment, evidence)
        self.assertIsNotNone(token)

        def rerun(observation=fresh, action=segment, geometry=descriptor):
            return select_prefix(observation, [action, action], geometry, budget=budget, token=token)

        allowed = rerun()
        self.assertEqual(allowed.h, 1)
        self.assertTrue(allowed.post_observe)
        self.assertEqual(rerun(observation=old).h, 0)
        self.assertEqual(rerun(observation=replace(fresh, episode_id="different")).h, 0)
        self.assertEqual(rerun(action=replace(segment, action=(2,))).h, 0)
        missing = rerun(geometry=GeometryDescriptor((domain_before,), ()))
        self.assertEqual((missing.h, missing.certificate_status), (0, Status.UNKNOWN))
        invalid_after = replace(domain_after, constraints=Halfspaces([[1, 0, 0, 0, 0, 0]], [-1]))
        rejected = rerun(geometry=GeometryDescriptor((domain_before, invalid_after), ()))
        self.assertEqual((rejected.h, rejected.certificate_status), (0, Status.FAIL))


if __name__ == "__main__":
    unittest.main()
