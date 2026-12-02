"""Deterministic CPU fixtures for every V1.1 §16 acceptance case."""

from dataclasses import replace
from hashlib import sha256
import json
from math import cos, pi, sin
from pathlib import Path
import sys
import traceback

import numpy as np

from .accounting import (
    AuditView, RetryLedger, SampleKey, execute_prefix, exposed_residuals, scene_maxima,
)
from .certificates import (
    Check, Clearance, ContinuousBudget, DepthSlab, Envelope, Halfspaces, Status, TubePath,
    containment, nested_shape, robust_containment, slab_containment,
)
from .prefix import (
    ControllerObservation, CrossingPhase, DecisionStatus, Event, EventCandidate,
    GeometryDescriptor, GeometryKey, NamedClearance, NativeSegment, RelationDomain,
    RelationPath, confirm_event, depth_event_candidates, select_prefix,
)
from .relative_pose import (
    ApproachChart, ChartBoundaryError, box_plane_gap, rectangular_support, relative_transform,
    transform,
)


INF = float("inf")
BUDGET = ContinuousBudget(max_intervals=255, max_depth=10)
STACK = GeometryKey("placement", "synthetic-cube-plane", "upright", "approach")
PHONE = GeometryKey("placement", "synthetic-phone-slot", "upright", "approach")
CAPTURED = replace(STACK, mode="captured")
EPISODE = "synthetic-episode"
FULL = DepthSlab(-INF, INF, Halfspaces.unrestricted(5), "unrestricted")
READY = Check(Status.PASS, "synthetic_precondition")


def rx(angle):
    return np.array([[1, 0, 0], [0, cos(angle), -sin(angle)], [0, sin(angle), cos(angle)]])


def rz(angle):
    return np.array([[cos(angle), -sin(angle), 0], [sin(angle), cos(angle), 0], [0, 0, 1]])


def z(depth, x=0.0):
    return np.array([depth, x, 0.0, 0.0, 0.0, 0.0])


def fixed(depth, x=0.0, factor=None):
    center = z(depth, x)
    envelope = Envelope.point(center) if factor is None else Envelope(center, factor)
    return TubePath(lambda _: envelope, center_rate=0.0)


def affine(start, end, factor=None):
    factor = np.zeros((6, 0)) if factor is None else factor
    displacement = end - start
    return TubePath(lambda s: Envelope(start + s * displacement, factor),
                    center_rate=float(np.linalg.norm(displacement)))


def lateral(width, column=0):
    axis = np.eye(5)[column]
    return Halfspaces(np.array([axis, -axis]), [width, width])


def clearance(gap=1.0, name="robot"):
    return NamedClearance(name, Clearance(lambda _: gap, rate=0.0))


def descriptor(key=STACK, slabs=(FULL,), constraints=None, required=("robot",)):
    return GeometryDescriptor((RelationDomain(key, slabs, constraints),), required)


def observation(name="q0", keys=(STACK,), reliable=True, episode=EPISODE):
    return ControllerObservation(name, keys, reliable, episode)


def segment(step, path, *, key=STACK, safety=(clearance(),), events=()):
    action = (step / 1000.0,) + (0.0,) * 13
    return NativeSegment(action, (RelationPath(key, path),), safety, events)


def choose(chunk, geometry=None, obs=None, *, budget=BUDGET, token=None):
    geometry = descriptor() if geometry is None else geometry
    obs = observation() if obs is None else obs
    return select_prefix(obs, chunk, geometry, budget=budget, token=token)


def capture_fixture(x=0.0):
    before = DepthSlab(0.049, INF, Halfspaces.unrestricted(5), "pre_capture")
    after = DepthSlab(0.044, 0.051, lateral(0.004), "inside_capture")
    desc = GeometryDescriptor((RelationDomain(STACK, (before,)),
                               RelationDomain(CAPTURED, (after,))), ("robot",))
    event = Event("capture_entry", STACK, CAPTURED)
    pre_path = affine(z(0.055, x), z(0.050, x))
    post_path = affine(z(0.050, x), z(0.045, x))
    phases = (CrossingPhase(0.0, 0.5, STACK, pre_path, (clearance(),)),
              CrossingPhase(0.5, 1.0, CAPTURED, post_path, (clearance(),)))
    candidate = EventCandidate(event, READY, phases)
    path = affine(z(0.055, x), z(0.045, x))
    action = segment(2, path, events=depth_event_candidates(path, 0.050, candidate))
    return desc, candidate, action


def m01():
    target = transform(rz(0.4), [0.3, -0.1, 0.4])
    camera = transform(rx(-0.2), [0.4, 0.2, 0.5])
    movers = [target @ transform(rx(0.1), [x, 0.001, 0.032]) for x in (0.001, 0.006)]
    ground = np.array([0.0, 0.0, 0.3])
    gravity = np.array([0.0, 0.0, -9.81])
    obstacle = np.array([1.0, 0.3, 0.6])
    chart = ApproachChart("upright", [0, 0, 1], np.eye(3)[:, :2],
                          [0.001, 0, 0], [0, 0, 0], np.eye(3), 0.05, 0.001)
    geometry = descriptor(slabs=(DepthSlab(0.0, 0.05, lateral(0.003), "placement"),))

    def evaluate(world_change):
        R, p = world_change[:3, :3], world_change[:3, 3]
        up = -(R @ gravity) / np.linalg.norm(gravity)
        states = []
        camera_states = []
        safety_gaps = []
        chunk = []
        for index, mover in enumerate(movers, start=1):
            current = world_change @ mover
            states.append(chart.coordinates(relative_transform(world_change @ target, current)))
            camera_states.append(relative_transform(world_change @ camera, current))
            position = current[:3, 3]
            floor_gap = up @ (position - (R @ ground + p)) - 0.02
            obstacle_gap = np.linalg.norm(position - (R @ obstacle + p)) - 0.02
            safety_gaps.append(min(floor_gap, obstacle_gap))
            envelope = Envelope.point(states[-1])
            path = TubePath(lambda _, value=envelope: value, center_rate=0.0)
            chunk.append(segment(index, path, safety=(clearance(safety_gaps[-1]),)))
        return np.array(states), np.array(camera_states), safety_gaps, choose(chunk, geometry).h

    original = evaluate(np.eye(4))
    changed = evaluate(transform(rx(0.7) @ rz(-0.5), [-0.2, 0.8, 0.4]))
    for baseline, transformed in zip(original[:3], changed[:3]):
        np.testing.assert_allclose(baseline, transformed, rtol=0, atol=1e-14)
    assert original[3] == changed[3] == 1
    return {"native_prefix_both_frames": original[3],
            "max_relative_error": float(np.max(np.abs(original[0] - changed[0])))}


def m02():
    terminal = np.diag([1, 2, 3, 4, 5]) * 1e-6
    gap = np.diag([2, 2, 1, 2, 0]) * 1e-6
    gap[0, 1] = gap[1, 0] = 1e-6
    capture = terminal + gap
    commutator = np.linalg.norm(terminal @ capture - capture @ terminal)
    assert commutator > 0
    fractions = np.linspace(0, 1, 9)
    shapes = [nested_shape(terminal, capture, fraction) for fraction in fractions]
    minimum = min(float(np.linalg.eigvalsh(after - before)[0])
                  for before, after in zip(shapes, shapes[1:]))
    assert minimum >= -1e-20
    for left, right in zip(shapes, shapes[1:]):
        assert np.linalg.eigvalsh(np.linalg.inv(left) - np.linalg.inv(right))[0] >= -1e-9
    return {"min_shape_increment_eigenvalue": minimum,
            "noncommuting_matrix_norm": float(commutator), "sections": len(shapes)}


def m03():
    slabs = (DepthSlab(0.0, 0.015, lateral(0.003), "terminal"),
             DepthSlab(0.015, 0.025, lateral(0.001), "lip"),
             DepthSlab(0.025, 0.04, lateral(0.006), "entry"))
    geometry = descriptor(PHONE, slabs)
    path = affine(z(0.04, 0.003), z(0.0, 0.003))
    endpoints = [slab_containment(path.at(s), slabs).status for s in (0.0, 1.0)]
    result = choose((segment(1, path, key=PHONE),), geometry, observation(keys=(PHONE,)))
    naive_radius_mm = float(np.sqrt(nested_shape([[3.0 ** 2]], [[6.0 ** 2]], 0.5)[0, 0]))
    assert endpoints == [Status.PASS, Status.PASS] and naive_radius_mm > 3
    assert result.h == 0 and result.certificate_status is Status.FAIL
    return {"endpoint_certificates": endpoints, "naive_midpoint_radius_mm": naive_radius_mm,
            "lip_limit_mm": 1, "lateral_mm": 3, "h": result.h}


def m04():
    obstacle = NamedClearance("robot", Clearance(lambda s: abs(2 * s - 1) - 0.2, rate=2))
    result = choose((segment(1, fixed(0.1), safety=(obstacle,)),))
    assert obstacle.bound.gap(0) > 0 and obstacle.bound.gap(1) > 0
    assert result.h == 0 and result.steps[0].safety.status is Status.FAIL
    witness = result.steps[0].safety.children[0].children[0]
    assert witness.interval == (0.5, 0.5)
    return {"endpoint_clearance": obstacle.bound.gap(0), "witness_clearance": -0.2,
            "witness_progress": witness.interval[0], "h": result.h}


def m05():
    axis = np.eye(6)[1]
    rows = ((0, 0.5, Status.PASS), (0, 1.0, Status.PASS), (0, 1.5, Status.FAIL),
            (1, 0.5, Status.PASS), (1, 1.0, Status.FAIL))
    outcomes = []
    for center_mm, sigma_mm, expected in rows:
        covariance = np.outer(axis, axis) * (sigma_mm / 1000) ** 2
        result = robust_containment(z(0.01, center_mm / 1000), covariance, [axis, -axis],
                                    [0.002, 0.002], beta=1.96)
        assert result.status is expected
        outcomes.append({"center_mm": center_mm, "sigma_mm": sigma_mm, "status": result.status,
                         "min_margin_mm": 1000 * min(result.margins)})
    wide = fixed(0.01, factor=(axis * 0.0015 * 1.96)[:, None])
    geometry = descriptor(slabs=(DepthSlab(0.0, 0.02, lateral(0.002), "slot"),))
    decision = choose((segment(1, wide),), geometry)
    assert decision.h == 0 and decision.certificate_status is Status.FAIL
    return {"slot_half_width_mm": 2, "betas_for_one_active_axis": 1.96,
            "cases": outcomes, "wide_centered_h": decision.h}


def m06():
    direction = np.eye(6)[1]
    factors = [np.outer(direction, direction) * radius ** 2
               for radius in (0.0005, 0.001, 0.0025, 0.004)]
    assert all(np.linalg.eigvalsh(after - before)[0] >= 0
               for before, after in zip(factors, factors[1:]))
    statuses = [robust_containment(z(0.02), covariance, [direction, -direction],
                                   [0.002, 0.002], 1.0).status for covariance in factors]
    assert statuses == [Status.PASS, Status.PASS, Status.FAIL, Status.FAIL]
    return {"fixed_center_mm": 0, "nested_radii_mm": [0.5, 1, 2.5, 4], "statuses": statuses}


def m07():
    slabs = (DepthSlab(0.0, 0.010, lateral(0.004), "near"),
             DepthSlab(0.010, 0.020, lateral(0.001), "middle"),
             DepthSlab(0.020, 0.040, lateral(0.004), "far"))
    wide = Envelope(z(0.021, 0.003), np.array([[0.012, 0, 0, 0, 0, 0]]).T)
    center_only = slab_containment(Envelope.point(wide.center), slabs)
    checked = slab_containment(wide, slabs)
    assert center_only.status is Status.PASS and checked.status is Status.UNKNOWN
    assert [check.reason for check in checked.children] == ["near", "middle", "far"]
    assert [check.status for check in checked.children] == [Status.PASS, Status.UNKNOWN, Status.PASS]
    return {"axial_interval_mm": [1000 * value for value in checked.interval],
            "slabs": [check.reason for check in checked.children],
            "slab_status": [check.status for check in checked.children]}


def m08():
    geometry, candidate, crossing = capture_fixture()
    earlier = segment(1, affine(z(0.065), z(0.055)))
    result = choose((earlier, crossing), geometry)
    uncertain_path = affine(z(0.058), z(0.052), np.array([[0.003, 0, 0, 0, 0, 0]]).T)
    uncertain_event = depth_event_candidates(uncertain_path, 0.050, candidate)
    assert uncertain_event == (candidate,)
    assert result.h == 1 and result.first_rejected_step == 2
    assert result.stop_reason == "unconfirmed_event" and result.event == candidate.event
    return {"capture_depth_mm": 50, "crossing_step": 2, "h": result.h,
            "uncertainty_detects_event_when_nominal_does_not": bool(uncertain_event)}


def m09():
    geometry, candidate, action = capture_fixture()
    prior = choose((action,), geometry)
    current = observation("q1")
    assert confirm_event(prior, observation(), action, READY) is None
    token = confirm_event(prior, current, action, READY)
    assert token is not None
    following = segment(3, fixed(0.045))
    result = choose((action, following), geometry, current, token=token)
    assert result.h == 1 and result.post_observe and result.certificate_status is Status.PASS
    assert result.stop_reason == "confirmed_event_completed"
    assert choose((action,), geometry, observation("q2"), token=token).h == 0
    upon_observation = choose((segment(3, fixed(0.045), key=CAPTURED),),
                              geometry, observation("q2", keys=(CAPTURED,)))
    assert upon_observation.h == 1
    incomplete = replace(action, events=(replace(candidate, crossing=candidate.crossing[:1]),))
    missing = choose((incomplete,), geometry, current, token=token)
    assert missing.h == 0 and missing.certificate_status is Status.UNKNOWN
    return {"before_confirmation_h": prior.h, "confirmed_h": result.h,
            "post_observe": result.post_observe, "after_observation_h": upon_observation.h,
            "missing_post_crossing_certificate": missing.certificate_status}


def m10():
    half_sizes = [0.025] * 3
    tilt = 20 * pi / 180
    heights = (0.04, 0.028)
    upright = [box_plane_gap(transform(np.eye(3), [0, 0, height]), half_sizes)
               for height in heights]
    tilted = [box_plane_gap(transform(rx(tilt), [0, 0, height]), half_sizes)
              for height in heights]
    event = Event("potential_contact", STACK, replace(STACK, mode="contact"))
    candidate = EventCandidate(event, READY)
    upright_events = depth_event_candidates(affine(z(upright[0]), z(upright[1])), 0, candidate)
    tilted_events = depth_event_candidates(affine(z(tilted[0]), z(tilted[1])), 0, candidate)
    altitude = -box_plane_gap(transform(rx(tilt), [0, 0, 0]), half_sizes)
    np.testing.assert_allclose(altitude, 0.025 * (abs(sin(tilt)) + abs(cos(tilt))))
    assert upright[-1] > 0 > tilted[-1] and upright_events == () and tilted_events == (candidate,)
    result = choose((segment(1, fixed(heights[-1]), events=tilted_events),))
    assert result.h == 0 and result.event == event
    return {"tilt_degrees": 20, "upright_contact_center_mm": 25,
            "tilted_contact_center_mm": 1000 * altitude,
            "tilted_final_gap_mm": 1000 * tilted[-1], "event_h": result.h}


def m11():
    support_bounds = ([-0.025, -0.025], [0.025, 0.025])
    line_contact = rectangular_support([0.025, -0.025], [0.075, 0.025], *support_bounds,
                                       [0.05, 0.0], 0.002, in_contact=True)
    stable_contact = rectangular_support([-0.02, -0.02], [0.03, 0.03], *support_bounds,
                                         [0.005, 0.005], 0.002, in_contact=True)
    mere_overlap = rectangular_support([-0.02, -0.02], [0.03, 0.03], *support_bounds,
                                       [0.005, 0.005], 0.002, in_contact=False)
    assert line_contact.status is Status.FAIL and stable_contact.status is Status.PASS
    assert mere_overlap.status is Status.UNKNOWN
    contact = replace(STACK, mode="contact")
    event = Event("release", contact, replace(contact, mode="released"))
    result = choose((segment(1, fixed(0.0), key=contact,
                             events=(EventCandidate(event, line_contact),)),),
                    descriptor(contact), observation(keys=(contact,)))
    assert result.h == 0 and result.stop_reason == "event_precondition"
    assert result.certificate_status is Status.FAIL
    return {"line_contact": line_contact.status, "plane_support": stable_contact.status,
            "unverified_contact": mere_overlap.status, "release_h": result.h}


def m12():
    contact = replace(STACK, mode="contact_verified")
    axis = np.eye(6)[0]
    constraint = Halfspaces([axis, -axis], [0.0, 0.0])
    top_name, side_name = "top_nonpenetration", "forbidden_side_clearance"
    geometry = descriptor(contact, constraints=constraint, required=(top_name, side_name))
    obs = observation(keys=(contact,))
    top = clearance(0.0, top_name)
    side = clearance(0.005, side_name)
    allowed = segment(1, fixed(0.0), key=contact, safety=(top, side))
    side_hit = replace(allowed, clearances=(top, clearance(-0.001, side_name)))
    top_penetration = replace(allowed, clearances=(clearance(-0.001, top_name), side))
    results = [choose((action,), geometry, obs) for action in (allowed, side_hit, top_penetration)]
    assert [result.h for result in results] == [1, 0, 0]
    assert [result.certificate_status for result in results] == [Status.PASS, Status.FAIL, Status.FAIL]
    unverified = choose((allowed,), descriptor(required=(top_name, side_name)), obs)
    assert unverified.h == 0 and unverified.certificate_status is Status.UNKNOWN
    return {"permitted_surface_h": results[0].h, "forbidden_surface": results[1].certificate_status,
            "top_penetration": results[2].certificate_status,
            "missing_contact_mode": unverified.certificate_status}


def m13():
    depths = (0.038, 0.030, 0.018, 0.008)
    paths = [affine(z(start, 0.002), z(end, 0.002)) for start, end in zip(depths, depths[1:])]
    stack_slabs = (DepthSlab(0, 0.05, Halfspaces.unrestricted(5), "plane_clearance"),)
    phone_slabs = (DepthSlab(0, 0.015, lateral(0.003), "terminal"),
                   DepthSlab(0.015, 0.025, lateral(0.001), "lip"),
                   DepthSlab(0.025, 0.04, lateral(0.006), "entry"))
    results = {}
    for key, slabs in ((STACK, stack_slabs), (PHONE, phone_slabs)):
        chunk = tuple(segment(step, path, key=key) for step, path in enumerate(paths, start=1))
        outcome = choose(chunk, descriptor(key, slabs), observation(keys=(key,)))
        results[key.asset] = outcome.h
    assert results == {STACK.asset: 3, PHONE.asset: 1}
    return {"identical_selector_and_action_vectors": True, "native_prefix_by_descriptor": results}


def m14():
    ledger = RetryLedger(EPISODE, max_retries=2)
    proposed = segment(1, fixed(0.02), safety=())
    results = [ledger.record_query(choose((proposed,), obs=observation(f"q{index}")), cost=1.0)
               for index in range(3)]
    assert [result.h for result in results] == [0, 0, 0]
    assert [result.status for result in results] == [
        DecisionStatus.NEEDS_OBSERVATION, DecisionStatus.NEEDS_OBSERVATION, DecisionStatus.BLOCKED,
    ]
    assert all(result.certificate_status is Status.UNKNOWN for result in results)
    seen = []
    outcome = execute_prefix(results[-1], seen.append, remaining_steps=10)
    assert seen == [] and outcome.actual_h == 0
    return {"h_by_query": [result.h for result in results],
            "terminal_status": results[-1].status, "queries": ledger.queries}


def m15():
    path = fixed(0.02)
    first, last = segment(1, path), segment(3, path)
    crossing = segment(2, path, safety=(clearance(-0.1),))
    result = choose((first, crossing, last))
    assert result.h == 1 and result.first_rejected_step == 2 and len(result.steps) == 2
    assert choose((last,)).h == 1
    return {"h": result.h, "first_rejected_step": result.first_rejected_step,
            "checked_steps": [step.step for step in result.steps], "suffix_independently_safe": True}


def m16():
    path = affine(z(0.012), z(0.018))
    chunk = (segment(1, path),)
    absent = choose(chunk, descriptor(slabs=(DepthSlab(0, 0.03, None, "unverified"),)))
    geometry = descriptor(slabs=(DepthSlab(0, 0.03, lateral(0.002), "verified"),))
    exhausted = choose(chunk, geometry, budget=ContinuousBudget(1, 0))
    adequate = choose(chunk, geometry)
    assert absent.h == exhausted.h == 0
    assert absent.certificate_status is Status.UNKNOWN
    assert exhausted.certificate_status is Status.UNKNOWN
    reason = exhausted.steps[0].geometry.children[0].children[0].reason
    assert reason == "continuous_budget_exhausted" and adequate.h == 1
    axis = np.eye(6)[1][:, None]
    changing_factor = TubePath(
        lambda s: Envelope(z(0.015), axis * (0.003 * (1.0 - abs(2.0 * s - 1.0)))),
        center_rate=0.0, factor_rate=0.006,
    )
    domain = geometry.domains[0]
    assert all(domain.check(changing_factor.at(s)).status is Status.PASS for s in (0.0, 1.0))
    between = choose((segment(1, changing_factor),), geometry)
    assert between.h == 0 and between.certificate_status is Status.FAIL
    return {"missing_slab": absent.certificate_status, "budget_one": exhausted.certificate_status,
            "unresolved_reason": reason, "adequate_budget_h": adequate.h,
            "larger_midsegment_factor": between.certificate_status}


def m17():
    chunk = tuple(segment(step, fixed(0.02)) for step in range(1, 51))
    decision = choose(chunk)
    assert decision.h == 50 and decision.stop_reason == "full_chunk_certified"
    assert decision.status is DecisionStatus.EXECUTE and not decision.post_observe
    return {"K": len(chunk), "h": decision.h, "stop_reason": decision.stop_reason}


def m18():
    def unexpected_call(_):
        raise AssertionError("unreliable observations must stop before prediction")

    mocked_path = TubePath(unexpected_call, center_rate=0)
    chunk = (segment(1, mocked_path),)
    occluded = choose(chunk, obs=observation(reliable=False))
    unknown_identity = choose(chunk, obs=observation(keys=()))
    assert occluded.h == unknown_identity.h == 0
    assert occluded.stop_reason == unknown_identity.stop_reason == "invalid_observation"
    assert occluded.status is unknown_identity.status is DecisionStatus.NEEDS_OBSERVATION
    assert occluded.certificate_status is unknown_identity.certificate_status is Status.UNKNOWN
    return {"occluded": occluded.certificate_status, "unknown_identity": unknown_identity.certificate_status,
            "action_count": 0}


def n01():
    covariance = np.eye(6)
    direction = np.eye(6)[1]
    invalid = {
        "non_psd": (z(0.01), np.diag([1, -1, 1, 1, 1, 1]), [direction], [1], 1),
        "nan": (z(0.01, np.nan), covariance, [direction], [1], 1),
        "covariance_shape": (z(0.01), np.eye(5), [direction], [1], 1),
        "face_shape": (z(0.01), covariance, [1, 0], [1], 1),
        "empty_dimension": ([], np.empty((0, 0)), np.empty((0, 0)), [], 1),
        "negative_beta": (z(0.01), covariance, [direction], [1], -1),
        "infinite_beta": (z(0.01), covariance, [direction], [1], INF),
        "complex_data": (z(0.01), covariance, [direction * 1j], [1], 1),
    }
    statuses = {case: robust_containment(*args).status for case, args in invalid.items()}
    assert all(status is Status.UNKNOWN for status in statuses.values())
    tiny = robust_containment([0], [[1e-120]], [[1e-120]], [5e-181], 1)
    underflow = robust_containment([0], [[1e-300]], [[1e-200]], [0], 1)
    assert tiny.status is Status.FAIL and underflow.status is Status.UNKNOWN
    invalid_path = TubePath(lambda _: Envelope.from_covariance(z(0.01), covariance, -1), 0)
    decision = choose((segment(1, invalid_path),))
    assert decision.h == 0 and decision.certificate_status is Status.UNKNOWN
    return {"invalid_inputs": statuses, "small_nonzero_support": tiny.status,
            "arithmetic_underflow": underflow.status, "invalid_tube_h": decision.h}


def n02():
    v = np.array([0, 2, 0, 1, 0, 0]) * 2 ** -12
    covariance = np.outer(v, v)
    axes = np.eye(6)
    rows = np.array([axes[1] + axes[3], axes[1] - axes[3], axes[0], axes[5]])
    beta = 2
    offsets = np.array([0.002, 0.002, 0, 0])
    theoretical = beta * np.abs(rows @ v)
    result = robust_containment(np.zeros(6), covariance, rows, offsets, beta, psd_atol=1e-20)
    assert np.linalg.matrix_rank(covariance) == 1 and result.status is Status.PASS
    np.testing.assert_allclose(offsets - result.margins, theoretical, rtol=0, atol=1e-12)
    np.testing.assert_allclose(theoretical, [0.00146484375, 0.00048828125, 0, 0])
    return {"rank": 1, "center": "zero", "analytic_support_m": theoretical.tolist(),
            "computed_support_m": list(offsets - result.margins), "certificate": result.status}


def n03():
    slabs = (DepthSlab(0.0, 0.020, lateral(0.003), "first"),
             DepthSlab(0.020, 0.040, lateral(0.002), "second"))
    tube = Envelope(z(0.02), np.diag([0.005, 0.0002, 0, 0, 0, 0]))
    result = slab_containment(tube, slabs)
    assert result.status is Status.PASS and len(result.children) == 2
    assert result.interval[0] < slabs[0].upper < result.interval[1]
    confounded = Envelope(z(0.020, 0.001), np.array([[0.005, 0.001, 0, 0, 0, 0]]).T)
    mixed = slab_containment(confounded, (
        DepthSlab(0, 0.02, lateral(0.0011), "near"),
        DepthSlab(0.02, 0.04, lateral(0.0021), "far"),
    ))
    assert mixed.status is Status.UNKNOWN
    assert mixed.children[0].children[0].reason == "projection_inconclusive"
    return {"overlap_two_passes": result.status, "depth_interval_mm": [1000 * x for x in result.interval],
            "correlated_projection_only": mixed.status}


def n04():
    common = ([0, 0, 1], np.eye(3)[:, :2], np.zeros(3), np.zeros(3))
    aligned = ApproachChart("aligned", *common, np.eye(3), 0.05, 0.001)
    rotated = ApproachChart("rotated", *common, rz(pi), 0.05, 0.001)
    target_from_mover = transform(rz(pi - 0.0015), [0.002, 0, 0.02])
    try:
        aligned.coordinates(target_from_mover, angular_error=0.001)
    except ChartBoundaryError:
        pass
    else:
        raise AssertionError("uncertainty reaches the principal branch boundary")
    coords = rotated.coordinates(target_from_mover, angular_error=0.001)
    np.testing.assert_allclose(coords[-1], -0.05 * 0.0015, atol=1e-15, rtol=0)
    alternate_key = replace(STACK, chart=rotated.name)
    alt_tube = TubePath(lambda _: Envelope.point(coords), 0)
    alt = segment(2, alt_tube, key=alternate_key)
    alternate = descriptor(alternate_key, slabs=(DepthSlab(0, 0.04, lateral(0.002, 4), "rotated"),))
    accepted_alternate = choose((alt,), alternate, observation(keys=(alternate_key,)))
    assert accepted_alternate.h == 1

    other_asset = replace(STACK, asset="second-plausible-shape")
    wide = DepthSlab(0, 0.04, lateral(0.003), "wide")
    narrow = DepthSlab(0, 0.04, lateral(0.001), "narrow")
    geometry = GeometryDescriptor((RelationDomain(STACK, (wide,)),
                                   RelationDomain(other_asset, (narrow,))), ("robot",))
    nominal = fixed(0.02, 0.002)
    first = segment(1, nominal)
    multi = replace(first, relative_paths=(*first.relative_paths, RelationPath(other_asset, nominal)))
    both = choose((multi,), geometry, observation(keys=(STACK, other_asset)))
    missing = choose((first,), geometry, observation(keys=(STACK, other_asset)))
    assert both.h == 0 and both.certificate_status is Status.FAIL
    assert missing.h == 0 and missing.certificate_status is Status.UNKNOWN
    swapped = choose((first, alt), geometry, observation())
    assert swapped.h == 1 and swapped.first_rejected_step == 2
    assert swapped.certificate_status is Status.UNKNOWN
    return {"unsafe_log_branch": "explicit_chart_boundary_error", "valid_alternate_chart_h": 1,
            "two_plausible_identities": both.certificate_status,
            "one_hypothesis_missing": missing.certificate_status,
            "unobserved_chart_switch": swapped.certificate_status}


def n05():
    axis = np.eye(6)[0]
    equality = Halfspaces([axis, -axis], [0, 0])
    full = np.eye(6) * 0.001
    tangent = full.copy()
    tangent[0, 0] = 0
    full_rank = containment(Envelope(z(0), full), equality)
    tangential = containment(Envelope(z(0), tangent), equality)
    assert full_rank.status is Status.FAIL and tangential.status is Status.PASS
    contact = replace(STACK, mode="contact")
    obs = observation(keys=(contact,))
    action = (segment(1, fixed(0, factor=tangent), key=contact),)
    certified = choose(action, descriptor(contact, constraints=equality), obs)
    missing = choose(action, obs=obs)
    assert certified.h == 1 and missing.h == 0 and missing.certificate_status is Status.UNKNOWN
    return {"full_rank_in_exact_equality": full_rank.status,
            "mode_conditioned_tangent": tangential.status, "mode_certificate_h": certified.h}


def n06():
    slabs = (DepthSlab(0, 0.05, lateral(0.002), "fine"),
             DepthSlab(0.05, INF, Halfspaces.unrestricted(5), "coarse"))
    geo = descriptor(slabs=slabs)
    far = choose((segment(1, affine(z(0.08, 0.03), z(0.07, 0.03))),), geo)
    near = choose((segment(1, fixed(0.03, 0.03)),), geo)
    assert far.h == 1 and near.h == 0 and near.certificate_status is Status.FAIL
    return {"lateral_mm": 30, "fine_limit_mm": 2, "far_h": far.h, "near_h": near.h}


def n07():
    geo, bad_event, action = capture_fixture(0.006)
    prior = choose((action,), geo)
    current = observation("q1")
    token = confirm_event(prior, current, action, READY)
    assert token is not None
    conflict = choose((action,), geo, current, token=token)
    assert conflict.h == 0 and conflict.certificate_status is Status.FAIL
    details = conflict.steps[0]
    assert details.event.status is Status.PASS and details.safety.status is Status.PASS
    crossing_phases = details.geometry.children[0].children
    assert [phase.status for phase in crossing_phases] == [Status.PASS, Status.FAIL]

    other_action = replace(action, action=(100.0, *action.action[1:]))
    stale_action = choose((other_action,), geo, current, token=token)
    across_episode = choose((action,), geo, observation("q1", episode="other-episode"), token=token)
    assert stale_action.stop_reason == across_episode.stop_reason == "unconfirmed_event"

    good_geo, good_event, safe_motion = capture_fixture()
    missing_safety = replace(good_event.crossing[1], clearances=())
    partial = replace(good_event, crossing=(good_event.crossing[0], missing_safety))
    no_post_safety = choose((replace(safe_motion, events=(partial,)),),
                            good_geo, current, token=token)
    assert no_post_safety.h == 0 and no_post_safety.certificate_status is Status.UNKNOWN
    assert bad_event.event == good_event.event
    return {"precross_geometry": crossing_phases[0].status, "postcross_geometry": crossing_phases[1].status,
            "h_after_confirmed_conflict": conflict.h, "missing_postcross_safety": no_post_safety.certificate_status,
            "changed_action": stale_action.stop_reason, "other_episode": across_episode.stop_reason}


def n08():
    def gap(left_progress, right_progress):
        x_left = 2 * left_progress - 0.5
        y_right = 2 * right_progress - 1.5
        return float(np.hypot(x_left, y_right)) - 0.2

    nominal = NamedClearance("nominal_pair", Clearance(lambda s: gap(s, s), rate=4))
    desync = NamedClearance("other_admissible_schedule",
                            Clearance(lambda s: gap(s, min(3 * s, 1.0)), rate=8))
    nominal_action = segment(1, fixed(0.02), safety=(nominal,))
    both = replace(nominal_action, clearances=(nominal, desync))
    required = descriptor(required=(nominal.name, desync.name))
    checked_nominal = choose((nominal_action,), descriptor(required=(nominal.name,)))
    omitted = choose((nominal_action,), required)
    collision = choose((both,), required)
    assert checked_nominal.h == 1 and nominal.bound.gap(0.5) > 0
    assert omitted.h == 0 and omitted.certificate_status is Status.UNKNOWN
    assert collision.h == 0 and collision.certificate_status is Status.FAIL
    witness = collision.steps[0].safety.children[1].children[0].interval
    assert witness == (0.25, 0.25)
    return {"nominal_min_gap_m": nominal.bound.gap(0.5), "admissible_gap_m": desync.bound.gap(0.25),
            "witness_progress": witness[0], "required_schedule_missing": omitted.certificate_status,
            "both_schedules_h": collision.h}


def n09():
    full = choose(tuple(segment(step, fixed(0.02)) for step in range(1, 51)))
    outcome = execute_prefix(full, lambda _: False, remaining_steps=15)
    predicted = {SampleKey("q0", EPISODE, step, 1, STACK): z(0.02) for step in range(1, 51)}
    actual = {key: expected + 0.0001 for key, expected in predicted.items()}
    other = SampleKey("q0", "different-episode", 1, 1, STACK)
    actual[other] = z(0.025)
    predicted[other] = z(0.0)
    audit = AuditView(EPISODE, actual)
    residuals = exposed_residuals(predicted, audit, outcome)
    assert outcome.candidate_h == 50 and outcome.actual_h == len(residuals) == 15
    assert [residual.sample.step for residual in residuals] == list(range(1, 16))
    np.testing.assert_allclose(np.array([residual.error for residual in residuals]), 0.0001)
    try:
        exposed_residuals(predicted, replace(audit, episode_id="different-episode"), outcome)
    except ValueError:
        pass
    else:
        raise AssertionError("cross-episode audit rows must be rejected")
    return {"predicted_steps": outcome.candidate_h, "exposed_steps": outcome.actual_h,
            "residual_rows": len(residuals), "unexposed_steps_labeled": 0}


def n10():
    samples = [("scene-a", index / 100) for index in range(250)]
    samples.extend(("scene-b", index / 10) for index in range(10))
    maxima = scene_maxima(samples)
    assert maxima == {"scene-a": 2.49, "scene-b": 0.9}
    return {"sample_rows": len(samples), "calibration_scene_count": len(maxima),
            "per_scene_maxima": maxima}


def n11():
    decision = choose(tuple(segment(step, fixed(0.02)) for step in range(1, 51)))
    issued = []

    def succeed(action):
        issued.append(action)
        return len(issued) == 3

    native_success = execute_prefix(decision, succeed, remaining_steps=5)
    assert native_success.status is DecisionStatus.NATIVE_STOP
    assert native_success.stop_reason == "native_success"
    assert native_success.actual_h == len(issued) == 3 and issued == list(decision.actions[:3])
    issued.clear()
    step_limit = execute_prefix(decision, issued.append, remaining_steps=5)
    assert step_limit.status is DecisionStatus.NATIVE_STOP
    assert step_limit.stop_reason == "native_step_limit"
    assert step_limit.actual_h == len(issued) == 5 and issued == list(decision.actions[:5])
    return {"candidate_h": decision.h, "success_h": native_success.actual_h,
            "success_reason": native_success.stop_reason, "step_limit_h": step_limit.actual_h,
            "step_limit_reason": step_limit.stop_reason}


def n12():
    geometry, _, action = capture_fixture()
    ledger = RetryLedger(EPISODE, max_retries=2)
    queries = []
    for index, cost in enumerate((0.1, 0.2, 0.3)):
        query = choose((action,), geometry, observation(f"q{index}"))
        queries.append(ledger.record_query(query, cost=cost))
    assert [query.h for query in queries] == [0, 0, 0]
    assert queries[-1].status is DecisionStatus.BLOCKED and ledger.queries == 3
    np.testing.assert_allclose(ledger.total_cost, 0.6)
    issued = []
    result = execute_prefix(queries[-1], issued.append, remaining_steps=10)
    assert issued == [] and result.actual_h == 0
    after = ledger.record_query(choose((action,), geometry, observation("q3")), cost=0.4)
    assert after is queries[-1] and ledger.queries == 3

    replay = RetryLedger(EPISODE, max_retries=2)
    replay.record_query(choose((action,), geometry, observation("r0")), cost=1.0)
    valid = choose((segment(1, fixed(0.06)),), geometry, observation("r1"))
    approved = replay.record_query(valid, cost=1.0)
    acknowledged = execute_prefix(approved, lambda _: False, remaining_steps=10)
    assert replay.consecutive_zero == 1 and replay.record_execution(acknowledged)
    assert replay.consecutive_zero == 0 and not replay.record_execution(acknowledged)
    for index in range(2, 5):
        retry = replay.record_query(choose((action,), geometry, observation(f"r{index}")), cost=1.0)
        assert not replay.record_execution(acknowledged)
        assert replay.consecutive_zero == index - 1
    assert retry.status is DecisionStatus.BLOCKED
    return {"queries_including_initial": ledger.queries, "queries_cost_units": ledger.total_cost,
            "status": result.status, "stop_reason": result.stop_reason, "issued": result.actual_h,
            "historical_receipt_replay": retry.status}


def n13():
    audit = AuditView(EPISODE, {}, {"synthetic_object": [99.0, 91.0, -92.0]}, "hidden-stage")
    obs = observation()
    chunk = (segment(1, fixed(0.02)),)
    outcome = choose(chunk, obs=obs)
    assert outcome.h == 1
    assert not hasattr(obs, "simulator_object_truth") and not hasattr(obs, "expert_stage")
    try:
        select_prefix(audit, chunk, descriptor(), budget=BUDGET)
    except TypeError:
        pass
    else:
        raise AssertionError("privileged audit views must be rejected by the selector")
    return {"controller_h": outcome.h, "audit_data_has_ground_truth": True,
            "controller_fields": list(obs.__dataclass_fields__), "audit_rejected": True}


def n14():
    alternate = replace(PHONE, asset="synthetic-phone-open-support", mode="supported")
    slide_active = descriptor(PHONE, (DepthSlab(0, 0.05, lateral(0.003), "paired_slot"),))
    strip = segment(1, fixed(0.02, 0.001), key=PHONE)
    swapped = replace(strip, relative_paths=(RelationPath(alternate, fixed(0.02, 0.001)),))
    stable = rectangular_support([-0.01, -0.02], [0.03, 0.02], [-0.03, -0.03], [0.03, 0.03],
                                 [0.0, 0.0], 0.002, in_contact=True)
    assert stable.status is Status.PASS
    support = descriptor(alternate, (DepthSlab(0.01, 0.03, lateral(0.01), "open_support"),))
    matching = choose((strip,), slide_active, observation(keys=(PHONE,)))
    invalid = choose((swapped,), slide_active, observation(keys=(alternate,)))
    replacement = choose((swapped,), support, observation(keys=(alternate,)))
    assert matching.h == replacement.h == 1
    assert invalid.h == 0 and invalid.certificate_status is Status.UNKNOWN
    return {"slot_descriptor_h": matching.h, "mismatched_open_support": invalid.certificate_status,
            "applicable_open_support_h": replacement.h}


def n15():
    seed = 20261202
    samples = np.sort(np.random.default_rng(seed).uniform(0.01, 0.03, size=256))
    index = int(np.argmax(np.diff(samples)))
    start = samples[index]
    gap = samples[index + 1] - start
    low, high = start + 0.25 * gap, start + 0.75 * gap
    assert all(not low <= sample <= high for sample in samples)
    slabs = (DepthSlab(0, low, lateral(0.002), "starting_domain"),
             DepthSlab(low, high, None, "unsampled_depth"),
             DepthSlab(high, 0.05, lateral(0.002), "ending_domain"))
    path = affine(z(0.01, 0.0015), z(0.03, 0.0015))
    decision = choose((segment(1, path),), descriptor(slabs=slabs))
    assert all(slab_containment(Envelope.point(z(sample, 0.0015)), slabs).status is Status.PASS
               for sample in samples)
    assert decision.h == 0 and decision.certificate_status is Status.UNKNOWN
    return {"seed": seed, "safe_sample_count": len(samples), "missing_depth_mm": [1000 * low, 1000 * high],
            "continuous_certificate": decision.certificate_status, "h": decision.h}


CASES = (
    ("M01", m01), ("M02", m02), ("M03", m03), ("M04", m04), ("M05", m05), ("M06", m06),
    ("M07", m07), ("M08", m08), ("M09", m09), ("M10", m10), ("M11", m11), ("M12", m12),
    ("M13", m13), ("M14", m14), ("M15", m15), ("M16", m16), ("M17", m17), ("M18", m18),
    ("N01", n01), ("N02", n02), ("N03", n03), ("N04", n04), ("N05", n05), ("N06", n06),
    ("N07", n07), ("N08", n08), ("N09", n09), ("N10", n10), ("N11", n11), ("N12", n12),
    ("N13", n13), ("N14", n14), ("N15", n15),
)
SOURCES = ("__init__.py", "acceptance.py", "accounting.py", "certificates.py",
           "prefix.py", "relative_pose.py")


def main():
    if not __debug__:
        raise RuntimeError("V1.1 acceptance requires Python assertions to be enabled")
    expected = {f"M{index:02}" for index in range(1, 19)} | {f"N{index:02}" for index in range(1, 16)}
    actual = {case_id for case_id, _ in CASES}
    if len(CASES) != 33 or actual != expected:
        raise RuntimeError("V1.1 acceptance requires all 33 distinct case IDs")
    results = []
    for case_id, test in CASES:
        try:
            evidence = test()
        except Exception as error:
            traceback.print_exc(file=sys.stderr)
            results.append({"id": case_id, "passed": False, "error": str(error)})
        else:
            results.append({"id": case_id, "passed": True, "evidence": evidence})
    source_directory = Path(__file__).resolve().parent
    hashes = {name: sha256((source_directory / name).read_bytes()).hexdigest() for name in SOURCES}
    passed = sum(result["passed"] for result in results)
    report = {
        "specification": "CAC Geometry Mathematical Spec V1.1 §16",
        "specification_sha256": "77289b61c0e34dbd81251ce50ea3fbca3a84d213f127914d05f29a2cd2bdfa7d",
        "data": "deterministic CPU synthetic fixtures",
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "source_sha256": hashes,
        "passed": passed,
        "total": len(results),
        "cases": results,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    return int(passed != len(results))


if __name__ == "__main__":
    sys.exit(main())
