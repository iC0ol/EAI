"""Select complete native actions from typed controller observations and certificates."""

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Sequence, Tuple

import numpy as np

from .certificates import (
    Check, Clearance, ContinuousBudget, DepthSlab, Halfspaces, Status, TubePath,
    _real_array, certify_tube, combine, containment, slab_containment,
)


@dataclass(frozen=True)
class GeometryKey:
    relation: str
    asset: str
    chart: str
    mode: str

    def __post_init__(self):
        values = (self.relation, self.asset, self.chart, self.mode)
        if any(not isinstance(value, str) or not value for value in values):
            raise ValueError("geometry keys require relation, asset, chart and mode")


@dataclass(frozen=True)
class ControllerObservation:
    observation_id: str
    hypotheses: Tuple[GeometryKey, ...]
    reliable: bool
    episode_id: str


@dataclass(frozen=True)
class RelationDomain:
    key: GeometryKey
    slabs: Tuple[DepthSlab, ...]
    constraints: Optional[Halfspaces] = None

    def check(self, envelope) -> Check:
        depth = slab_containment(envelope, self.slabs)
        if self.constraints is None:
            return depth
        return combine("relative_geometry", (depth, containment(envelope, self.constraints)))


@dataclass(frozen=True)
class GeometryDescriptor:
    domains: Tuple[RelationDomain, ...]
    required_clearances: Tuple[str, ...]

    def __post_init__(self):
        keys = [domain.key for domain in self.domains]
        if len(keys) != len(set(keys)):
            raise ValueError("relative certificate keys must be unique")
        if len(self.required_clearances) != len(set(self.required_clearances)):
            raise ValueError("required clearance names must be unique")


@dataclass(frozen=True)
class RelationPath:
    key: GeometryKey
    path: TubePath


@dataclass(frozen=True)
class NamedClearance:
    name: str
    bound: Clearance


@dataclass(frozen=True)
class Event:
    kind: str
    key: GeometryKey
    after_key: GeometryKey

    def __post_init__(self):
        if (not isinstance(self.kind, str) or not self.kind
                or not isinstance(self.key, GeometryKey)
                or not isinstance(self.after_key, GeometryKey)):
            raise ValueError("an event requires a kind and before/after geometry keys")


@dataclass(frozen=True)
class CrossingPhase:
    """One mode of an event crossing with local progress normalized to [0, 1]."""

    start: float
    end: float
    key: GeometryKey
    path: TubePath
    clearances: Tuple[NamedClearance, ...]


@dataclass(frozen=True)
class EventCandidate:
    event: Event
    prerequisite: Check
    crossing: Optional[Tuple[CrossingPhase, ...]] = None


def depth_event_candidates(path: TubePath, level: float,
                           candidate: EventCandidate) -> Optional[Tuple[EventCandidate, ...]]:
    """Screen a plane using the full axial interval. None means unavailable."""
    try:
        level = _real_array(level, "event depth")
        if level.ndim != 0:
            return None
        lower, upper = path.enclose(0.0, 1.0).axis_interval()
    except (TypeError, ValueError, OverflowError, FloatingPointError, np.linalg.LinAlgError):
        return None
    if lower <= level <= upper:
        return (candidate,)
    return ()


@dataclass(frozen=True)
class NativeSegment:
    action: Tuple[float, ...]
    relative_paths: Tuple[RelationPath, ...]
    clearances: Tuple[NamedClearance, ...]
    events: Optional[Tuple[EventCandidate, ...]]

    def __post_init__(self):
        action = _real_array(self.action, "native action")
        if action.ndim != 1 or not action.size:
            raise ValueError("native action must be a nonempty vector")
        object.__setattr__(self, "action", tuple(float(value) for value in action))


class DecisionStatus(str, Enum):
    EXECUTE = "EXECUTE"
    NEEDS_OBSERVATION = "NEEDS_OBSERVATION"
    BLOCKED = "BLOCKED"
    NATIVE_STOP = "NATIVE_STOP"


@dataclass(frozen=True)
class StepCertificate:
    step: int
    event: Check
    safety: Optional[Check] = None
    geometry: Optional[Check] = None


@dataclass(frozen=True)
class PrefixDecision:
    observation_id: str
    episode_id: str
    actions: Tuple[Tuple[float, ...], ...]
    status: DecisionStatus
    stop_reason: str
    certificate_status: Status
    first_rejected_step: Optional[int] = None
    event: Optional[Event] = None
    post_observe: bool = False
    steps: Tuple[StepCertificate, ...] = ()

    @property
    def h(self) -> int:
        return len(self.actions)


@dataclass(frozen=True)
class EventToken:
    event: Event
    episode_id: str
    prior_observation_id: str
    observation_id: str
    action: Tuple[float, ...]

    def matches(self, observation: ControllerObservation, step: int,
                segment: NativeSegment, event: Event) -> bool:
        return (step == 1 and self.episode_id == observation.episode_id
                and self.prior_observation_id != self.observation_id
                and observation.observation_id == self.observation_id
                and self.action == segment.action and self.event == event)


def confirm_event(previous: PrefixDecision, observation: ControllerObservation,
                  next_segment: NativeSegment, evidence: Check) -> Optional[EventToken]:
    """Bind fresh confirmation to the same event and the next native action."""
    if (type(observation) is not ControllerObservation or observation.reliable is not True
            or not observation.observation_id or previous.observation_id == observation.observation_id
            or not observation.episode_id or previous.episode_id != observation.episode_id
            or previous.stop_reason != "unconfirmed_event" or previous.event is None
            or previous.event.key not in observation.hypotheses or evidence.status is not Status.PASS
            or not next_segment.events or len(next_segment.events) != 1):
        return None
    candidate = next_segment.events[0]
    if candidate.event != previous.event or candidate.prerequisite.status is not Status.PASS:
        return None
    return EventToken(previous.event, observation.episode_id, previous.observation_id,
                      observation.observation_id, next_segment.action)


def _event_check(segment: NativeSegment, observation: ControllerObservation, step: int,
                 token: Optional[EventToken]) -> Tuple[Check, Optional[EventCandidate]]:
    if segment.events is None:
        return Check(Status.UNKNOWN, "event_classification_missing"), None
    if not segment.events:
        return Check(Status.PASS, "no_event"), None
    if len(segment.events) != 1:
        return Check(Status.UNKNOWN, "ambiguous_events"), None
    candidate = segment.events[0]
    event = candidate.event
    if event.key not in observation.hypotheses:
        return Check(Status.UNKNOWN, "event_geometry_mismatch"), candidate
    if candidate.prerequisite.status is not Status.PASS:
        status = candidate.prerequisite.status
        if status is not Status.FAIL:
            status = Status.UNKNOWN
        return Check(status, "event_precondition", children=(candidate.prerequisite,)), candidate
    if token is None or not token.matches(observation, step, segment, event):
        return Check(Status.UNKNOWN, "unconfirmed_event"), candidate
    return Check(Status.PASS, "confirmed_event"), candidate


def _global_check(clearances: Sequence[NamedClearance], required: Sequence[str],
                  budget: ContinuousBudget) -> Check:
    checks = []
    for item in clearances:
        result = item.bound.check(budget=budget)
        checks.append(Check(result.status, item.name, children=(result,)))
    names = {item.name for item in clearances}
    missing = set(required) - names
    checks.extend(Check(Status.UNKNOWN, name + ":missing_clearance") for name in sorted(missing))
    return combine("global_swept_safety", checks)


def _relation_check(key: GeometryKey, path: TubePath, descriptor: GeometryDescriptor,
                    budget: ContinuousBudget) -> Check:
    label = "/".join((key.relation, key.asset, key.chart, key.mode))
    for domain in descriptor.domains:
        if domain.key == key:
            result = certify_tube(path, domain.check, budget=budget)
            return Check(result.status, label, children=(result,))
    return Check(Status.UNKNOWN, label + ":missing_matching_geometry")


def _geometry_check(segment: NativeSegment, observation: ControllerObservation,
                    descriptor: GeometryDescriptor, budget: ContinuousBudget,
                    transitioning: Optional[GeometryKey] = None) -> Check:
    observed = set(observation.hypotheses)
    predicted = {relation.key: relation.path for relation in segment.relative_paths}
    if len(predicted) != len(segment.relative_paths) or observed != predicted.keys():
        return Check(Status.UNKNOWN, "prediction_hypotheses_mismatch")
    checks = tuple(
        _relation_check(key, predicted[key], descriptor, budget)
        for key in observation.hypotheses if key != transitioning
    )
    return combine("relative_tube", checks)


def _crossing_check(candidate: EventCandidate, descriptor: GeometryDescriptor,
                    budget: ContinuousBudget) -> Tuple[Check, Check]:
    phases = candidate.crossing
    event = candidate.event
    status = Check(Status.UNKNOWN, "crossing_certificate_missing_or_incomplete")
    if not phases or phases[0].key != event.key or phases[-1].key != event.after_key:
        return status, status
    cursor = 0.0
    active_mode = event.key
    for phase in phases:
        if not cursor == phase.start < phase.end <= 1.0:
            return status, status
        if phase.key != active_mode:
            if active_mode != event.key or phase.key != event.after_key:
                return status, status
            active_mode = phase.key
        cursor = phase.end
    if cursor != 1.0:
        return status, status

    safety = []
    geometry = []
    for phase in phases:
        interval = (phase.start, phase.end)
        phase_safety = _global_check(phase.clearances, descriptor.required_clearances, budget)
        phase_geometry = _relation_check(phase.key, phase.path, descriptor, budget)
        safety.append(Check(phase_safety.status, "crossing_phase", children=(phase_safety,),
                            interval=interval))
        geometry.append(Check(phase_geometry.status, "crossing_phase", children=(phase_geometry,),
                              interval=interval))
    return combine("crossing_safety", safety), combine("crossing_geometry", geometry)


def select_prefix(observation: ControllerObservation, chunk: Sequence[NativeSegment],
                  descriptor: GeometryDescriptor, *, budget: ContinuousBudget,
                  token: Optional[EventToken] = None) -> PrefixDecision:
    """Find the maximal consecutive sequence satisfying all three checks."""
    if type(observation) is not ControllerObservation:
        raise TypeError("the prefix selector requires a controller observation")
    actions = []
    certificates = []

    def stop(reason: str, status: Status, *, rejected=None, event=None, post_observe=False):
        decision = DecisionStatus.EXECUTE if actions else DecisionStatus.NEEDS_OBSERVATION
        return PrefixDecision(observation.observation_id, observation.episode_id, tuple(actions),
                              decision, reason, status, rejected, event, post_observe,
                              tuple(certificates))

    hypotheses = observation.hypotheses
    if (observation.reliable is not True or not observation.observation_id
            or not observation.episode_id or not hypotheses
            or not all(isinstance(key, GeometryKey) for key in hypotheses)
            or len(hypotheses) != len(set(hypotheses))):
        return stop("invalid_observation", Status.UNKNOWN)
    if not chunk:
        return stop("empty_action_chunk", Status.UNKNOWN)
    for step, segment in enumerate(chunk, start=1):
        event_check, candidate = _event_check(segment, observation, step, token)
        event = candidate.event if candidate is not None else None
        if event_check.status is not Status.PASS:
            certificates.append(StepCertificate(step, event_check))
            return stop(event_check.reason, event_check.status, rejected=step, event=event)
        if candidate is None:
            safety = _global_check(segment.clearances, descriptor.required_clearances, budget)
            geometry = _geometry_check(segment, observation, descriptor, budget)
        else:
            crossing_safety, crossing = _crossing_check(candidate, descriptor, budget)
            whole_safety = _global_check(segment.clearances, (), budget)
            safety = combine("event_safety", (crossing_safety, whole_safety))
            other_relations = _geometry_check(segment, observation, descriptor, budget,
                                             transitioning=candidate.event.key)
            geometry = combine("event_relative_tubes", (crossing, other_relations))
        certificates.append(StepCertificate(step, event_check, safety, geometry))
        result = combine("action_segment", (safety, geometry))
        if result.status is not Status.PASS:
            return stop("segment_unproved", result.status, rejected=step, event=event)
        actions.append(segment.action)
        if event is not None:
            return stop("confirmed_event_completed", Status.PASS, event=event, post_observe=True)
    return stop("full_chunk_certified", Status.PASS)
