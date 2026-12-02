"""Analytic support functions and conservative continuous certificates."""

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Callable, Optional, Sequence, Tuple

import numpy as np


class Status(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class Check:
    status: Status
    reason: str
    margins: Tuple[float, ...] = ()
    children: Tuple["Check", ...] = ()
    interval: Optional[Tuple[float, float]] = None


def combine(reason: str, checks: Sequence[Check]) -> Check:
    """Require all component certificates and retain their individual diagnostics."""
    status = Status.PASS
    if any(check.status is Status.FAIL for check in checks):
        status = Status.FAIL
    elif any(check.status is not Status.PASS for check in checks):
        status = Status.UNKNOWN
    return Check(status, reason, children=tuple(checks))


def _real_array(value, name: str) -> np.ndarray:
    array = np.asarray(value)
    if np.iscomplexobj(array):
        raise ValueError(f"{name} must be real")
    array = np.array(array, dtype=float, copy=True)
    if not np.isfinite(array).all():
        raise ValueError(f"{name} must be finite")
    array.setflags(write=False)
    return array


def _nonnegative(value, name: str) -> float:
    array = _real_array(value, name)
    if array.ndim != 0 or float(array) < 0:
        raise ValueError(f"{name} must be a nonnegative scalar")
    return float(array)


def _validated_covariance(cov, dimension: int, psd_atol: float) -> np.ndarray:
    matrix = _real_array(cov, "covariance")
    if matrix.shape != (dimension, dimension):
        raise ValueError("covariance shape does not match the center")
    if not np.allclose(matrix, matrix.T, atol=psd_atol, rtol=0):
        raise ValueError("covariance must be symmetric")
    return 0.5 * matrix + 0.5 * matrix.T


@dataclass(frozen=True)
class Envelope:
    """Center plus the Minkowski sum of an ellipsoid, box, and Euclidean ball.

    The matrix factor maps the unit ball, so its columns already include beta.
    A zero factor and zero radii represent an exact point. All coordinates use
    the same local chart and units.
    """

    center: np.ndarray
    factor: np.ndarray
    box: Optional[np.ndarray] = None
    ball: float = 0.0

    def __post_init__(self):
        center = _real_array(self.center, "center")
        factor = _real_array(self.factor, "factor")
        box = self.box if self.box is not None else np.zeros(center.shape)
        box = _real_array(box, "box radius")
        if center.ndim != 1 or center.size == 0:
            raise ValueError("center must be a nonempty vector")
        if factor.ndim != 2 or factor.shape[0] != center.size:
            raise ValueError("factor shape does not match the center")
        if box.shape != center.shape or np.any(box < 0):
            raise ValueError("box radii must be nonnegative and match the center")
        object.__setattr__(self, "center", center)
        object.__setattr__(self, "factor", factor)
        object.__setattr__(self, "box", box)
        object.__setattr__(self, "ball", _nonnegative(self.ball, "ball radius"))

    @classmethod
    def from_covariance(cls, center, cov, beta, *, psd_atol: float = 0.0,
                        box=None) -> "Envelope":
        center = _real_array(center, "center")
        if center.ndim != 1 or center.size == 0:
            raise ValueError("center must be a nonempty vector")
        beta = _nonnegative(beta, "beta")
        psd_atol = _nonnegative(psd_atol, "PSD tolerance")
        matrix = _validated_covariance(cov, center.size, psd_atol)
        eigenvalues, eigenvectors = np.linalg.eigh(matrix)
        if eigenvalues[0] < -psd_atol:
            raise ValueError("covariance is not positive semidefinite")
        # The caller's covariance tolerance permits clipping roundoff only.
        radii = beta * np.sqrt(np.maximum(eigenvalues, 0.0))
        return cls(center, eigenvectors * radii, box)

    @classmethod
    def point(cls, center) -> "Envelope":
        center = _real_array(center, "center")
        return cls(center, np.zeros((center.size, 0)))

    def support_radius(self, directions: np.ndarray) -> np.ndarray:
        with np.errstate(over="raise", under="raise", invalid="raise"):
            radii = np.hypot.reduce(directions @ self.factor, axis=1, initial=0.0)
            radii += np.abs(directions) @ self.box
            if self.ball:
                radii += self.ball * np.hypot.reduce(directions, axis=1, initial=0.0)
        return radii

    def support_point(self, direction: np.ndarray) -> np.ndarray:
        """Return one maximizing point of the supplied (exact) envelope."""
        pullback = direction @ self.factor
        norm = np.hypot.reduce(pullback, initial=0.0)
        point = self.center + np.sign(direction) * self.box
        if norm:
            point += self.factor @ (pullback / norm)
        if self.ball and np.any(direction):
            point += self.ball * (direction / np.hypot.reduce(direction, initial=0.0))
        return point

    def axis_interval(self) -> Tuple[float, float]:
        axis = np.zeros((1, self.center.size))
        axis[0, 0] = 1.0
        with np.errstate(over="raise", under="raise", invalid="raise"):
            radius = self.support_radius(axis)[0]
            return float(self.center[0] - radius), float(self.center[0] + radius)


@dataclass(frozen=True)
class Halfspaces:
    A: np.ndarray
    b: np.ndarray
    reserve: float = 0.0

    def __post_init__(self):
        A = _real_array(self.A, "halfspace normals")
        b = _real_array(self.b, "halfspace offsets")
        reserve = _real_array(self.reserve, "certificate reserve")
        if A.ndim != 2 or A.shape[1] == 0 or b.shape != (A.shape[0],):
            raise ValueError("inconsistent halfspace shapes")
        if reserve.ndim == 0:
            reserve = np.full(b.shape, float(reserve))
            reserve.setflags(write=False)
        if reserve.shape != b.shape or np.any(reserve < 0):
            raise ValueError("reserves must be nonnegative and match the faces")
        object.__setattr__(self, "A", A)
        object.__setattr__(self, "b", b)
        object.__setattr__(self, "reserve", reserve)

    @classmethod
    def unrestricted(cls, dimension: int) -> "Halfspaces":
        return cls(np.empty((0, dimension)), np.empty(0))


def containment(envelope: Envelope, faces: Halfspaces) -> Check:
    if faces.A.shape[1] != envelope.center.size:
        return Check(Status.UNKNOWN, "dimension_mismatch")
    try:
        with np.errstate(over="raise", under="raise", invalid="raise"):
            margin = faces.b - faces.A @ envelope.center
            margin -= envelope.support_radius(faces.A)
    except FloatingPointError:
        return Check(Status.UNKNOWN, "numeric_containment_error")
    margins = tuple(float(value) for value in margin)
    if np.any(margin < -faces.reserve):
        return Check(Status.FAIL, "constraint_violated", margins)
    if np.all(margin >= faces.reserve):
        return Check(Status.PASS, "contained", margins)
    return Check(Status.UNKNOWN, "insufficient_numerical_reserve", margins)


def robust_containment(mu, cov, A, b, beta, *, psd_atol: float = 0.0,
                       cert_margin: float = 0.0) -> Check:
    """Validate raw inputs and certify the ellipsoid in the halfspaces."""
    try:
        with np.errstate(over="raise", under="raise", invalid="raise"):
            return containment(
                Envelope.from_covariance(mu, cov, beta, psd_atol=psd_atol),
                Halfspaces(A, b, cert_margin),
            )
    except (TypeError, ValueError, OverflowError, FloatingPointError, np.linalg.LinAlgError):
        return Check(Status.UNKNOWN, "invalid_containment_input")


def nested_shape(terminal, capture, fraction: float) -> np.ndarray:
    """Interpolate same-center positive definite shapes in Loewner order."""
    terminal = _real_array(terminal, "terminal shape")
    capture = _real_array(capture, "capture shape")
    fraction = _nonnegative(fraction, "interpolation fraction")
    if (terminal.ndim != 2 or terminal.shape[0] == 0
            or terminal.shape[0] != terminal.shape[1] or capture.shape != terminal.shape
            or not np.array_equal(terminal, terminal.T)
            or not np.array_equal(capture, capture.T) or fraction > 1):
        raise ValueError("expected two symmetric shapes and a fraction in [0, 1]")
    if np.linalg.eigvalsh(terminal)[0] <= 0 or np.linalg.eigvalsh(capture - terminal)[0] < 0:
        raise ValueError("terminal must be positive definite and capture must dominate it")
    return (1.0 - fraction) * terminal + fraction * capture


@dataclass(frozen=True)
class DepthSlab:
    lower: float
    upper: float
    lateral: Optional[Halfspaces]
    name: str
    _lifted: Optional[Halfspaces] = field(init=False, repr=False, default=None)

    def __post_init__(self):
        if not self.lower < self.upper or not self.name:
            raise ValueError("slab must have ordered endpoints and a name")
        if self.lateral is not None:
            if self.lateral.A.shape[1] != 5:
                raise ValueError("a lateral certificate must have five coordinates")
            axes = np.column_stack((np.zeros(len(self.lateral.b)), self.lateral.A))
            object.__setattr__(self, "_lifted", Halfspaces(axes, self.lateral.b, self.lateral.reserve))

    def check(self, envelope: Envelope) -> Check:
        if self._lifted is None:
            return Check(Status.UNKNOWN, self.name + ":missing_certificate")
        projected = containment(envelope, self._lifted)
        if projected.status is Status.FAIL:
            # A whole lateral projection is sufficient for PASS. An offending
            # projected point proves FAIL only if it also belongs to this slab.
            projected = replace(projected, status=Status.UNKNOWN, reason="projection_inconclusive")
            with np.errstate(over="raise", under="raise", invalid="raise"):
                for index, margin in enumerate(projected.margins):
                    if margin >= -self._lifted.reserve[index]:
                        continue
                    direction = self._lifted.A[index]
                    witness = envelope.support_point(direction)
                    inside = self.lower <= witness[0] <= self.upper
                    gap = self._lifted.b[index] - direction @ witness
                    if inside and gap < -self._lifted.reserve[index]:
                        projected = replace(projected, status=Status.FAIL, reason="witness_in_slab")
                        break
        return Check(projected.status, self.name, children=(projected,))


def slab_containment(envelope: Envelope, slabs: Sequence[DepthSlab]) -> Check:
    """Check every closed slab intersecting the full axial projection."""
    if envelope.center.size != 6:
        return Check(Status.UNKNOWN, "slabs_require_six_coordinates")
    try:
        lower, upper = envelope.axis_interval()
        active = sorted(
            (slab for slab in slabs if slab.lower <= upper and slab.upper >= lower),
            key=lambda slab: slab.lower,
        )
        checks = [slab.check(envelope) for slab in active]
    except FloatingPointError:
        return Check(Status.UNKNOWN, "numeric_slab_error")
    cursor = lower
    covered = bool(active)
    for slab in active:
        if slab.lower > cursor:
            covered = False
        cursor = max(cursor, slab.upper)
    if not covered or cursor < upper:
        checks.append(Check(Status.UNKNOWN, "uncovered_depth"))
    return replace(combine("depth_slabs", checks), interval=(lower, upper))


@dataclass(frozen=True)
class ContinuousBudget:
    max_intervals: int
    max_depth: int

    def __post_init__(self):
        if any(type(limit) is not int or limit < 0
               for limit in (self.max_intervals, self.max_depth)):
            raise ValueError("continuous limits must be nonnegative integers")


def certify_continuous(enclosure: Callable[[float, float], Check],
                       point: Callable[[float], Check],
                       *, budget: ContinuousBudget) -> Check:
    """Prove a whole [0, 1] using enclosures, or fail on a point witness."""
    pending = [(0.0, 1.0, 0)]
    checked = []
    while pending:
        if len(checked) >= budget.max_intervals:
            return Check(Status.UNKNOWN, "continuous_budget_exhausted", children=tuple(checked))
        lower, upper, depth = pending.pop()
        interval = (lower, upper)
        certificate = enclosure(lower, upper)
        if certificate.status is Status.PASS:
            checked.append(replace(certificate, interval=interval))
            continue
        checked.append(Check(Status.UNKNOWN, "enclosure_inconclusive",
                             children=(certificate,), interval=interval))
        middle = (lower + upper) / 2.0
        witness = replace(point(middle), interval=(middle, middle))
        if witness.status is Status.FAIL:
            return Check(Status.FAIL, "continuous_violation",
                         children=(*checked, witness), interval=(middle, middle))
        if depth >= budget.max_depth or middle == lower or middle == upper:
            return Check(Status.UNKNOWN, "continuous_budget_exhausted", children=(*checked, witness))
        pending.extend(((middle, upper, depth + 1), (lower, middle, depth + 1)))
    return Check(Status.PASS, "continuous_certified", children=tuple(checked))


@dataclass(frozen=True)
class TubePath:
    """Pointwise envelopes and explicit norm-rate bounds on [0, 1]."""

    at: Callable[[float], Envelope]
    center_rate: float
    factor_rate: float = 0.0
    box_rate: float = 0.0
    ball_rate: float = 0.0

    def __post_init__(self):
        for name in ("center_rate", "factor_rate", "box_rate", "ball_rate"):
            object.__setattr__(self, name, _nonnegative(getattr(self, name), name))

    def enclose(self, lower: float, upper: float) -> Envelope:
        local = self.at((lower + upper) / 2.0)
        rate = self.center_rate + self.factor_rate + self.box_rate + self.ball_rate
        return replace(local, ball=local.ball + rate * (upper - lower) / 2.0)


def certify_tube(path: TubePath, domain: Callable[[Envelope], Check], *,
                 budget: ContinuousBudget) -> Check:
    def check_enclosure(lower: float, upper: float) -> Check:
        return domain(path.enclose(lower, upper))

    def check_point(progress: float) -> Check:
        return domain(path.at(progress))

    try:
        return certify_continuous(check_enclosure, check_point, budget=budget)
    except (TypeError, ValueError, OverflowError, FloatingPointError, np.linalg.LinAlgError):
        return Check(Status.UNKNOWN, "invalid_trajectory_envelope")


@dataclass(frozen=True)
class Clearance:
    """Signed gap on the complete path, with an absolute error and a rate bound."""

    gap: Callable[[float], float]
    rate: float
    error: float = 0.0
    reserve: float = 0.0

    def __post_init__(self):
        for name in ("rate", "error", "reserve"):
            object.__setattr__(self, name, _nonnegative(getattr(self, name), name))

    def interval(self, lower: float, upper: float) -> Tuple[float, float]:
        middle = (lower + upper) / 2.0
        center = _real_array(self.gap(middle), "signed gap")
        if center.ndim != 0:
            raise ValueError("signed gap must be a scalar")
        uncertainty = self.error + self.rate * (upper - lower) / 2.0
        with np.errstate(over="raise", invalid="raise"):
            return float(center - uncertainty), float(center + uncertainty)

    def check(self, *, budget: ContinuousBudget) -> Check:
        def enclosure(lower: float, upper: float) -> Check:
            low, _ = self.interval(lower, upper)
            status = Status.PASS if low >= self.reserve else Status.UNKNOWN
            return Check(status, "gap_lower_bound", (low,))

        def point(progress: float) -> Check:
            _, high = self.interval(progress, progress)
            status = Status.FAIL if high < -self.reserve else Status.UNKNOWN
            return Check(status, "gap_witness", (high,))

        try:
            return certify_continuous(enclosure, point, budget=budget)
        except (TypeError, ValueError, OverflowError, FloatingPointError):
            return Check(Status.UNKNOWN, "invalid_clearance_bound")
