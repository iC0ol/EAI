"""Synthetic native-stop, retry and audit bookkeeping for the mathematical core."""

from dataclasses import dataclass, field, replace
from typing import Callable, Dict, Iterable, Mapping, Optional, Sequence, Tuple

import numpy as np

from .certificates import Status, _nonnegative, _real_array
from .prefix import DecisionStatus, GeometryKey, PrefixDecision


@dataclass(frozen=True)
class ExecutionReport:
    observation_id: str
    episode_id: str
    candidate_h: int
    issued_steps: Tuple[int, ...]
    status: DecisionStatus
    stop_reason: str

    @property
    def actual_h(self) -> int:
        return len(self.issued_steps)


def execute_prefix(decision: PrefixDecision, issue: Callable[[Tuple[float, ...]], bool],
                   *, remaining_steps: int, already_successful: bool = False) -> ExecutionReport:
    """Issue whole actions in order. The callback returns the native success flag."""
    if type(remaining_steps) is not int or remaining_steps < 0:
        raise ValueError("remaining native steps must be a nonnegative integer")
    issued = []

    def report(status: DecisionStatus, reason: str) -> ExecutionReport:
        return ExecutionReport(decision.observation_id, decision.episode_id, decision.h,
                               tuple(issued), status, reason)

    if already_successful:
        return report(DecisionStatus.NATIVE_STOP, "native_success")
    if remaining_steps == 0:
        return report(DecisionStatus.NATIVE_STOP, "native_step_limit")
    if decision.status is not DecisionStatus.EXECUTE:
        return report(decision.status, decision.stop_reason)
    for step, action in enumerate(decision.actions, start=1):
        success = issue(action)
        issued.append(step)
        if success:
            return report(DecisionStatus.NATIVE_STOP, "native_success")
        if step == remaining_steps:
            return report(DecisionStatus.NATIVE_STOP, "native_step_limit")
    return report(DecisionStatus.NEEDS_OBSERVATION, decision.stop_reason)


@dataclass
class RetryLedger:
    episode_id: str
    max_retries: int
    queries: int = field(init=False, default=0)
    total_cost: float = field(init=False, default=0.0)
    consecutive_zero: int = field(init=False, default=0)
    _blocked: Optional[PrefixDecision] = field(init=False, default=None)
    _observations: set = field(init=False, default_factory=set)
    _pending: Optional[Tuple[str, int]] = field(init=False, default=None)

    def __post_init__(self):
        if not self.episode_id or type(self.max_retries) is not int or self.max_retries < 0:
            raise ValueError("retries require an episode and a nonnegative integer limit")

    def record_query(self, decision: PrefixDecision, *, cost: float) -> PrefixDecision:
        if decision.episode_id != self.episode_id:
            raise ValueError("query belongs to a different episode")
        if self._blocked is not None:
            return self._blocked
        self.total_cost += _nonnegative(cost, "query cost")
        self.queries += 1
        self._pending = None
        if decision.observation_id in self._observations:
            decision = replace(decision, actions=(), status=DecisionStatus.NEEDS_OBSERVATION,
                               stop_reason="stale_observation", certificate_status=Status.UNKNOWN,
                               event=None, post_observe=False, steps=(), first_rejected_step=None)
        self._observations.add(decision.observation_id)
        if decision.h and decision.status is DecisionStatus.EXECUTE:
            self._pending = (decision.observation_id, decision.h)
            return decision
        if decision.status is not DecisionStatus.NEEDS_OBSERVATION:
            return decision
        self.consecutive_zero += 1
        if self.consecutive_zero > self.max_retries:
            self._blocked = replace(decision, status=DecisionStatus.BLOCKED,
                                    stop_reason="retry_exhausted:" + decision.stop_reason)
            return self._blocked
        return decision

    def record_execution(self, outcome: ExecutionReport) -> bool:
        if outcome.episode_id != self.episode_id:
            raise ValueError("execution belongs to a different episode")
        if (self._pending != (outcome.observation_id, outcome.candidate_h)
                or outcome.actual_h > outcome.candidate_h
                or outcome.issued_steps != tuple(range(1, outcome.actual_h + 1))):
            return False
        self._pending = None
        if outcome.actual_h > 0:
            self.consecutive_zero = 0
        return True


@dataclass(frozen=True)
class SampleKey:
    observation_id: str
    episode_id: str
    step: int
    progress: float
    geometry: GeometryKey

    def __post_init__(self):
        progress = _nonnegative(self.progress, "native progress")
        if (not self.observation_id or not self.episode_id or type(self.step) is not int
                or self.step < 1 or progress > 1):
            raise ValueError("invalid native exposure key")
        object.__setattr__(self, "progress", progress)


@dataclass(frozen=True)
class AuditView:
    episode_id: str
    actual_states: Mapping[SampleKey, Sequence[float]]
    simulator_object_truth: Optional[Mapping[str, Sequence[float]]] = None
    expert_stage: Optional[str] = None


@dataclass(frozen=True)
class Residual:
    episode_id: str
    sample: SampleKey
    error: Tuple[float, ...]


def exposed_residuals(predictions: Mapping[SampleKey, Sequence[float]],
                      audit: AuditView, report: ExecutionReport) -> Tuple[Residual, ...]:
    """Match actual exposures by observation, step, local time and geometry."""
    if report.episode_id != audit.episode_id:
        raise ValueError("audit and execution must belong to the same episode")
    issued_steps = set(report.issued_steps)
    residuals = []
    for key, expected in predictions.items():
        if (key.episode_id != report.episode_id or key.observation_id != report.observation_id
                or key.step not in issued_steps
                or key not in audit.actual_states):
            continue
        expected = _real_array(expected, "predicted relative state")
        actual = _real_array(audit.actual_states[key], "actual relative state")
        if expected.shape != (6,) or actual.shape != (6,):
            raise ValueError("residuals require coordinates from the same six-dimensional chart")
        with np.errstate(over="raise", invalid="raise"):
            error = actual - expected
        residuals.append(Residual(audit.episode_id, key, tuple(float(value) for value in error)))
    return tuple(residuals)


def scene_maxima(scores: Iterable[Tuple[str, float]]) -> Dict[str, float]:
    """Aggregate predeclared within-scene exposures into one score per scene."""
    maxima = {}
    for scene_id, score in scores:
        if not scene_id:
            raise ValueError("calibration score requires a scene identifier")
        score = _nonnegative(score, "calibration score")
        maxima[scene_id] = max(score, maxima.get(scene_id, 0.0))
    return maxima
