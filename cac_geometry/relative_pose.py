"""Target-relative SE(3) coordinates and analytic synthetic contact geometry."""

from dataclasses import dataclass
from math import atan2, pi

import numpy as np

from .certificates import Check, Status, _nonnegative, _real_array


_ROTATION_ATOL = 1e-12


class ChartBoundaryError(ValueError):
    """A rotation or its uncertainty can reach the local log branch boundary."""


def _rotation(value) -> np.ndarray:
    rotation = _real_array(value, "rotation")
    if (rotation.shape != (3, 3)
            or not np.allclose(rotation.T @ rotation, np.eye(3), atol=_ROTATION_ATOL, rtol=0)
            or not np.isclose(np.linalg.det(rotation), 1.0, atol=_ROTATION_ATOL, rtol=0)):
        raise ValueError("expected a right-handed rotation matrix")
    return rotation


def _vector(value, size: int, name: str) -> np.ndarray:
    vector = _real_array(value, name)
    if vector.shape != (size,):
        raise ValueError(f"{name} must have {size} coordinates")
    return vector


def transform(rotation, translation) -> np.ndarray:
    """Create T_AB, the right-handed transform from coordinates B to A."""
    matrix = np.eye(4)
    matrix[:3, :3] = _rotation(rotation)
    matrix[:3, 3] = _vector(translation, 3, "translation")
    return matrix


def _transform(value) -> np.ndarray:
    matrix = _real_array(value, "rigid transform")
    if matrix.shape != (4, 4) or not np.array_equal(matrix[3], [0, 0, 0, 1]):
        raise ValueError("expected a 4x4 homogeneous rigid transform")
    _rotation(matrix[:3, :3])
    return matrix


def relative_transform(world_from_target, world_from_mover) -> np.ndarray:
    target = _transform(world_from_target)
    mover = _transform(world_from_mover)
    inverse_rotation = target[:3, :3].T
    return transform(
        inverse_rotation @ mover[:3, :3],
        inverse_rotation @ (mover[:3, 3] - target[:3, 3]),
    )


def rotation_log(rotation, *, branch_guard: float, angular_error: float = 0.0) -> np.ndarray:
    """Principal SO(3) log in radians, valid away from the branch at pi."""
    rotation = _rotation(rotation)
    branch_guard = _nonnegative(branch_guard, "rotation log guard")
    angular_error = _nonnegative(angular_error, "angular error bound")
    if not 0.0 < branch_guard < pi:
        raise ValueError("rotation log guard must be in (0, pi)")
    skew = 0.5 * np.array([
        rotation[2, 1] - rotation[1, 2],
        rotation[0, 2] - rotation[2, 0],
        rotation[1, 0] - rotation[0, 1],
    ])
    sine = float(np.linalg.norm(skew))
    cosine = float((np.trace(rotation) - 1.0) / 2.0)
    angle = atan2(sine, cosine)
    if angle + angular_error >= pi - branch_guard:
        raise ChartBoundaryError("rotation uncertainty reaches the log branch boundary")
    if sine == 0.0:
        return skew
    return skew * (angle / sine)


@dataclass(frozen=True)
class ApproachChart:
    name: str
    axis: np.ndarray
    lateral_basis: np.ndarray
    mover_feature: np.ndarray
    target_feature: np.ndarray
    reference_rotation: np.ndarray
    rotation_scale: float
    branch_guard: float

    def __post_init__(self):
        axis = _vector(self.axis, 3, "approach axis")
        basis = _real_array(self.lateral_basis, "lateral basis")
        if basis.shape != (3, 2) or not self.name:
            raise ValueError("a chart requires a name and two lateral basis vectors")
        axes = np.column_stack((axis, basis))
        if not np.allclose(axes.T @ axes, np.eye(3), atol=_ROTATION_ATOL, rtol=0):
            raise ValueError("approach and lateral axes must be orthonormal")
        scale = _nonnegative(self.rotation_scale, "rotation scale")
        guard = _nonnegative(self.branch_guard, "rotation log guard")
        if scale == 0 or not 0 < guard < pi:
            raise ValueError("rotation scale and branch guard must be positive")
        object.__setattr__(self, "axis", axis)
        object.__setattr__(self, "lateral_basis", basis)
        object.__setattr__(self, "mover_feature", _vector(self.mover_feature, 3, "mover feature"))
        object.__setattr__(self, "target_feature", _vector(self.target_feature, 3, "target feature"))
        object.__setattr__(self, "reference_rotation", _rotation(self.reference_rotation))
        object.__setattr__(self, "rotation_scale", scale)
        object.__setattr__(self, "branch_guard", guard)

    def coordinates(self, target_from_mover, *, angular_error: float = 0.0) -> np.ndarray:
        """Return [depth, lateral position, scaled rotation log] in metres."""
        pose = _transform(target_from_mover)
        rotation = pose[:3, :3]
        offset = rotation @ self.mover_feature + pose[:3, 3] - self.target_feature
        log = rotation_log(self.reference_rotation.T @ rotation,
                           branch_guard=self.branch_guard, angular_error=angular_error)
        return np.concatenate(([self.axis @ offset], self.lateral_basis.T @ offset,
                               self.rotation_scale * log))


def box_plane_gap(plane_from_box, half_sizes) -> float:
    """Minimum signed box height relative to the infinite plane z=0."""
    pose = _transform(plane_from_box)
    half_sizes = _vector(half_sizes, 3, "box half sizes")
    if np.any(half_sizes <= 0):
        raise ValueError("box half sizes must be positive")
    return float(pose[2, 3] - np.abs(pose[2, :3]) @ half_sizes)


def rectangular_support(mover_lower, mover_upper, support_lower, support_upper,
                        projected_com, minimum_margin: float, *, in_contact: bool) -> Check:
    """Check the necessary COM margin for two coplanar rectangular contact faces."""
    if in_contact is not True:
        return Check(Status.UNKNOWN, "contact_mode_unverified")
    try:
        mover_lower = _vector(mover_lower, 2, "mover lower")
        mover_upper = _vector(mover_upper, 2, "mover upper")
        support_lower = _vector(support_lower, 2, "support lower")
        support_upper = _vector(support_upper, 2, "support upper")
        com = _vector(projected_com, 2, "projected COM")
        minimum_margin = _nonnegative(minimum_margin, "minimum support margin")
    except (ValueError, TypeError, OverflowError):
        return Check(Status.UNKNOWN, "invalid_support_geometry")
    if np.any(mover_lower > mover_upper) or np.any(support_lower > support_upper):
        return Check(Status.UNKNOWN, "invalid_support_bounds")
    lower = np.maximum(mover_lower, support_lower)
    upper = np.minimum(mover_upper, support_upper)
    if np.any(lower >= upper):
        return Check(Status.FAIL, "support_region_degenerate")
    margin = float(np.min(np.concatenate((com - lower, upper - com)))) - minimum_margin
    status = Status.PASS if margin >= 0.0 else Status.FAIL
    return Check(status, "support_margin", (margin,))
