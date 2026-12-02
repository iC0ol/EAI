"""Block-start oracle inputs, fixed-grasp FK and sampled local geometry."""

from dataclasses import dataclass
from itertools import permutations, product
from math import pi

import numpy as np
from scipy.spatial.transform import Rotation

from cac_geometry.certificates import Envelope, Halfspaces, Status, containment
from cac_geometry.relative_pose import ApproachChart, box_plane_gap, relative_transform, transform


ARM_ACTIONS = {"left": slice(0, 6), "right": slice(7, 13)}
GRIPPER_ACTIONS = {"left": 6, "right": 13}
AXES = np.eye(3)


def cube_symmetries():
    yield np.eye(3)
    for permutation, signs in product(permutations(range(3)), product((1, -1), repeat=3)):
        symmetry = np.eye(3)[:, permutation] * np.array(signs)
        if np.linalg.det(symmetry) > 0 and not np.array_equal(symmetry, np.eye(3)):
            yield symmetry


SYMMETRIES = np.stack(list(cube_symmetries()))


def pose_matrix(pose):
    """Convert xyz+wxyz logs to homogeneous transforms; also accepts a batch."""
    pose = np.asarray(pose, dtype=float)
    if pose.shape[-1] != 7 or not np.isfinite(pose).all():
        raise ValueError("expected finite pose in xyz+wxyz convention")
    length = np.linalg.norm(pose[..., 3:], axis=-1)
    if np.any(abs(length - 1) > 1e-4):
        raise ValueError("non-unit pose quaternion")
    matrix = np.tile(np.eye(4), (*(pose.shape[:-1]), 1, 1))
    matrix[..., :3, :3] = Rotation.from_quat(pose[..., [4, 5, 6, 3]]).as_matrix()
    matrix[..., :3, 3] = pose[..., :3]
    return matrix


def reexpress(reference, other):
    """Batched T_reference^-1 T_other; inputs are already rigid transforms."""
    reference_rotation = reference[..., :3, :3].swapaxes(-1, -2)
    result = np.empty_like(other)
    result[..., :3, :3] = reference_rotation @ other[..., :3, :3]
    result[..., :3, 3] = (
        reference_rotation @ (other[..., :3, 3] - reference[..., :3, 3])[..., None]
    )[..., 0]
    result[..., 3, :] = (0, 0, 0, 1)
    return result


def closest_symmetry(rotation):
    index = int(np.argmax(np.einsum("ij,kji->k", rotation, SYMMETRIES)))
    return index, transform(SYMMETRIES[index], np.zeros(3))


def relative_angles(reference, other):
    rotation = reference[..., :3, :3].swapaxes(-1, -2) @ other[..., :3, :3]
    return Rotation.from_matrix(rotation).magnitude()


def active_points(contact, rules):
    limit = rules["contact_impulse_min_ns"]
    return [point for point in contact["points"]
            if np.linalg.norm(point["impulse"]) >= limit]


def contact_roles(contact):
    return {body["role"] for body in contact["bodies"]}


def bilateral_support(state, side, rules):
    fingers = set()
    for contact in state["contacts"]:
        roles = contact_roles(contact)
        if "green" in roles and active_points(contact, rules):
            fingers |= roles
    return {f"{side}_finger_0", f"{side}_finger_1"} <= fingers


@dataclass(frozen=True)
class Assets:
    red_half: np.ndarray
    green_half: np.ndarray
    red_shape: np.ndarray
    green_shape: np.ndarray
    table_z: float
    arm_indices: dict

    @classmethod
    def from_metadata(cls, metadata, kinematics):
        def checked_cube(color):
            shape = metadata["block_geometry"][color]
            half = np.asarray(shape["half_size"], dtype=float)
            if (half.shape != (3,) or not np.isfinite(half).all() or not (half > 0).all()
                    or not np.allclose(half, half[0], rtol=0, atol=1e-8)):
                raise ValueError(f"{color} shape is outside the cube symmetry model")
            return half, pose_matrix(shape["local_pose"])

        arm_indices = {}
        for side in ARM_ACTIONS:
            layout = metadata["joint_layout"][side]
            indices = layout["arm_indices"]
            if len(indices) != 6 or len(set(indices)) != 6 or min(indices) < 0:
                raise ValueError(f"invalid recorded {side} joint layout")
            names = layout.get("active_joint_names", layout.get("joint_names"))
            if names is not None and tuple(names[i] for i in indices) != getattr(kinematics, side).joint_names:
                raise ValueError(f"{side} native and CPU FK joint names differ")
            arm_indices[side] = indices
        red_half, red_shape = checked_cube("red")
        green_half, green_shape = checked_cube("green")
        table_z = float(metadata["table_top_z"])
        if not np.isfinite(table_z):
            raise ValueError("missing finite table height")
        return cls(red_half, green_half, red_shape, green_shape, table_z, arm_indices)


@dataclass(frozen=True)
class Start:
    side: str
    qpos: np.ndarray
    red_sym: np.ndarray
    green_sym: np.ndarray
    red: np.ndarray
    green: np.ndarray
    tcp: np.ndarray
    fk: np.ndarray
    chart: ApproachChart
    chart_id: tuple[int, int]
    bilateral_samples: int
    fk_error_m: float
    fk_error_rad: float


def start_geometry(state, past, assets, kinematics, rules):
    """Screen a start using its oracle state and strictly preceding physical samples."""
    if state.get("contacts") is None:
        return None, "start_contact_log_unknown"
    red_actor = pose_matrix(state["block_poses"]["red"]) @ assets.red_shape
    green_actor = pose_matrix(state["block_poses"]["green"]) @ assets.green_shape
    if np.linalg.norm(red_actor[:3, 3] - green_actor[:3, 3]) > rules["approach_radius_m"]:
        return None, "outside_registered_approach_radius"
    if len(past) < rules["history_substeps"]:
        return None, "insufficient_prequery_history"

    red_index, red_sym = closest_symmetry(red_actor[:3, :3])
    red = red_actor @ red_sym
    if red[2, 2] < np.cos(rules["max_red_tilt_rad"]):
        return None, "red_top_not_near_horizontal"
    green_index, green_sym = closest_symmetry(relative_transform(red, green_actor)[:3, :3])
    green = green_actor @ green_sym
    world_floor = transform(np.eye(3), [0, 0, assets.table_z])
    if box_plane_gap(relative_transform(world_floor, green), assets.green_half) < rules["minimum_lift_m"]:
        return None, "green_not_lifted"
    for contact in state["contacts"]:
        if contact_roles(contact) == {"red", "green"} and active_points(contact, rules):
            return None, "red_green_already_in_contact"

    candidates = []
    for side in ARM_ACTIONS:
        if state["gripper"][side]["command"] > rules["max_closed_gripper_command"]:
            continue
        tcp = pose_matrix(state["tcp"][side])
        if np.linalg.norm(tcp[:3, 3] - green[:3, 3]) > rules["max_grasp_tcp_offset_m"]:
            continue
        support = sum(bilateral_support(row, side, rules) for row in past)
        if support >= rules["bilateral_history_min_samples"]:
            candidates.append((side, tcp, support))
    if not candidates:
        return None, "bilateral_green_grasp_unverified"
    if len(candidates) > 1:
        return None, "green_grasp_side_ambiguous"

    side, tcp, count = candidates[0]
    holder_from_green = relative_transform(tcp, green)
    historic_green = (pose_matrix([row["block_poses"]["green"] for row in past])
                      @ assets.green_shape @ green_sym)
    historic_red = pose_matrix([row["block_poses"]["red"] for row in past]) @ assets.red_shape @ red_sym
    historic_tcp = pose_matrix([row["tcp"][side] for row in past])
    historic_grasp = reexpress(historic_tcp, historic_green)
    if (np.max(np.linalg.norm(historic_grasp[:, :3, 3] - holder_from_green[:3, 3], axis=1))
            > rules["max_start_grasp_change_m"]
            or np.max(relative_angles(holder_from_green, historic_grasp)) > rules["max_start_grasp_change_rad"]):
        return None, "grasp_changed_in_prequery_history"
    if (np.max(np.linalg.norm(historic_red[:, :3, 3] - red[:3, 3], axis=1))
            > rules["max_start_target_change_m"]
            or np.max(relative_angles(red, historic_red)) > rules["max_start_target_change_rad"]):
        return None, "red_moved_in_prequery_history"

    q = np.asarray(state["qpos"][side], dtype=float)[assets.arm_indices[side]]
    position, rotation = getattr(kinematics, side).forward(q)
    fk = transform(rotation, position)
    error_m = float(np.linalg.norm(fk[:3, 3] - tcp[:3, 3]))
    error_rad = float(relative_angles(tcp, fk))
    if (error_m > rules["fk_start_position_tolerance_m"]
            or error_rad > rules["fk_start_rotation_tolerance_rad"]):
        return None, "native_tcp_fk_mismatch"

    chart = ApproachChart(
        name=f"red_top_{red_index}_green_face_{green_index}",
        axis=AXES[2], lateral_basis=AXES[:2].T,
        mover_feature=AXES[2] * -assets.green_half[2],
        target_feature=AXES[2] * assets.red_half[2],
        reference_rotation=AXES, rotation_scale=2 * assets.green_half[2],
        branch_guard=rules["chart_rotation_guard_rad"],
    )
    return Start(side, q, red_sym, green_sym, red, green, tcp, fk, chart,
                 (red_index, green_index), count, error_m, error_rad), None


def chart_samples(red_from_green, chart):
    """Batch evaluation of the same fixed chart as ApproachChart.coordinates."""
    rotation = red_from_green[..., :3, :3]
    feature = rotation @ chart.mover_feature + red_from_green[..., :3, 3] - chart.target_feature
    rotvec = Rotation.from_matrix(rotation).as_rotvec()
    invalid = np.linalg.norm(rotvec, axis=-1) >= pi - chart.branch_guard
    z = np.concatenate((feature[..., [2, 0, 1]], chart.rotation_scale * rotvec), axis=-1)
    return z, invalid


def normalized_axes(axes):
    lengths = np.linalg.norm(axes, axis=-1, keepdims=True)
    usable = lengths[..., 0] > 1e-12
    return np.divide(axes, lengths, out=np.zeros_like(axes), where=usable[..., None]), usable


def separation_axes(relative, red_half, green_half, *, horizontal=False):
    """Signed separation along fixed nominal SAT axes for a pair of finite boxes."""
    rotations = relative[:, :3, :3]
    green_axes = rotations.transpose(0, 2, 1)
    red_axes = np.broadcast_to(AXES, green_axes.shape)
    if horizontal:
        edges = np.cross(AXES[2], green_axes)
        axes = np.concatenate((red_axes[:, :2], edges), axis=1)
    else:
        cross = np.cross(red_axes[:, :, None], green_axes[:, None, :])
        axes = np.concatenate((red_axes, green_axes, cross.reshape(-1, 9, 3)), axis=1)
    axes, usable = normalized_axes(axes)
    red_support = abs(axes) @ red_half
    green_support = abs(axes @ rotations) @ green_half
    center = relative[:, :3, 3]
    margin = abs((axes @ center[..., None])[..., 0]) - red_support - green_support
    margin[~usable] = -np.inf
    return axes, margin


@dataclass(frozen=True)
class Forecast:
    start: Start
    q_nodes: np.ndarray
    z: np.ndarray
    chart_invalid: np.ndarray
    nominal_relative: np.ndarray
    gap: np.ndarray
    distance: np.ndarray
    axes: np.ndarray
    sat: np.ndarray
    xy_axes: np.ndarray
    xy_sat: np.ndarray
    release: np.ndarray
    arm_target_outside_limits: np.ndarray
    subdivisions: int


def forecast(start, raw_commands, assets, kinematics, rules):
    """Use the untouched raw chunk, initial actual q and a fixed oracle grasp."""
    chunk = np.asarray(raw_commands, dtype=float)
    if chunk.shape != (rules["chunk_steps"], 14) or not np.isfinite(chunk).all():
        raise ValueError("expected one finite raw chunk")
    carrying_arm = getattr(kinematics, start.side)
    commands = chunk[:, ARM_ACTIONS[start.side]]
    targets = np.vstack((start.qpos, commands))
    subdivisions = rules["nominal_subdivisions"]
    fractions = np.arange(1, subdivisions + 1, dtype=float) / subdivisions
    q = (targets[:-1, None, :] + np.diff(targets, axis=0)[:, None, :] * fractions[None, :, None])
    q = np.vstack((start.qpos, q.reshape(-1, 6)))
    world = np.stack([transform(rotation, position)
                      for position, rotation in (carrying_arm.forward(node) for node in q)])
    fk_from_green = relative_transform(start.fk, start.green)
    red_from_green = reexpress(np.broadcast_to(start.red, world.shape), world @ fk_from_green)
    z, invalid = chart_samples(red_from_green, start.chart)
    np.testing.assert_allclose(z[0], start.chart.coordinates(red_from_green[0]), atol=1e-12, rtol=0)
    gap = (red_from_green[:, 2, 3] - assets.red_half[2]
           - abs(red_from_green[:, 2, :3]) @ assets.green_half)
    axes, sat = separation_axes(red_from_green, assets.red_half, assets.green_half)
    xy_axes, xy_sat = separation_axes(red_from_green, assets.red_half, assets.green_half, horizontal=True)
    outside = ((commands < carrying_arm.lower - 1e-6)
               | (commands > carrying_arm.upper + 1e-6)).any(axis=1)
    return Forecast(start, targets, z, invalid, red_from_green, gap,
                    np.linalg.norm(red_from_green[:, :3, 3], axis=1),
                    axes, sat, xy_axes, xy_sat,
                    chunk[:, GRIPPER_ACTIONS[start.side]] > rules["release_gripper_command"],
                    outside, subdivisions)


def band_index(step, rules):
    return next(i for i, upper in enumerate(rules["calibration_bands_last_step"]) if step <= upper)


def node_slice(step, prediction):
    first = (step - 1) * prediction.subdivisions
    return slice(first, first + prediction.subdivisions + 1)


def center_horizon(prediction, threshold):
    """First sampled center-distance crossing, using the same raw FK path."""
    for step in range(1, len(prediction.q_nodes)):
        nodes = node_slice(step, prediction)
        if prediction.distance[nodes].min() <= threshold:
            return step - 1
    return len(prediction.q_nodes) - 1


def geometric_steps(prediction, assets, radii, rules):
    """Sampled model checks. An empirical envelope supports no strict PASS."""
    depth = rules["capture_depth_m"]
    reserve = rules["finite_clearance_reserve_m"]
    xy_faces = np.concatenate((np.eye(2), -np.eye(2)))
    limits = np.tile(assets.red_half[:2] - rules["lateral_inset_m"], 2)
    face_to_corner = float(np.linalg.norm(assets.green_half * [1, 1, 2]))
    initially_outside_capture = prediction.z[0, 0] > depth
    records = []
    for step in range(1, len(prediction.q_nodes)):
        nodes = node_slice(step, prediction)
        sat = prediction.sat[nodes]
        xy_sat = prediction.xy_sat[nodes]
        relative = prediction.nominal_relative[nodes]
        z = prediction.z[nodes]
        max_sat = sat.max(axis=1)
        xy_margin = assets.red_half[:2] - rules["lateral_inset_m"] - abs(relative[:, :2, 3])
        radius = radii[band_index(step, rules)]
        row = {
            "step": step, "reasons": [], "capture_entry": False,
            "min_nominal_lower_corner_gap_m": float(prediction.gap[nodes].min()),
            "min_nominal_finite_separation_m": float(max_sat.min()),
            "min_center_distance_m": float(prediction.distance[nodes].min()),
            "min_nominal_lateral_margin_m": float(xy_margin.min()),
            "min_empirical_finite_separation_m": None,
            "min_empirical_lower_corner_gap_m": None,
            "min_empirical_lateral_margin_m": None,
        }
        reasons = row["reasons"]
        if prediction.release[step - 1]:
            reasons.append("gripper_open_command")
        if prediction.arm_target_outside_limits[step - 1]:
            reasons.append("carrying_arm_target_outside_urdf_limits")
        if radius is None:
            reasons.append("no_development_band_envelope")
        else:
            radius = np.asarray(radius)
            angular = float(np.linalg.norm(radius[3:]) / prediction.start.chart.rotation_scale)
            if prediction.chart_invalid[nodes].any() or (
                np.linalg.norm(z[:, 3:], axis=1).max() / prediction.start.chart.rotation_scale + angular
                >= pi - prediction.start.chart.branch_guard
            ):
                reasons.append("rotation_chart_boundary")
            # The exponential's differential has norm at most one. A change
            # of angle <= angular moves a vertex at radius r by <= r * min(2, angular).
            shape_displacement = face_to_corner * min(2.0, angular)
            xyz = radius[[1, 2, 0]]
            sat_lower = sat - abs(prediction.axes[nodes]) @ xyz - shape_displacement
            xy_lower = xy_sat - abs(prediction.xy_axes[nodes]) @ xyz - shape_displacement
            row["min_empirical_finite_separation_m"] = float(sat_lower.max(axis=1).min())
            row["min_empirical_lower_corner_gap_m"] = float(
                prediction.gap[nodes].min() - xyz[2] - shape_displacement
            )
            if row["min_empirical_finite_separation_m"] <= reserve:
                reasons.append("possible_finite_box_contact")
            in_capture = z[:, 0] - radius[0] <= depth
            row["capture_entry"] = bool(initially_outside_capture and in_capture.any())
            active = in_capture & (xy_lower.max(axis=1) <= reserve)
            if active.any():
                center = relative[active, :2, 3]
                lower, upper = center.min(axis=0), center.max(axis=0)
                com_rotation_error = assets.green_half[2] * min(2.0, angular)
                bound = (upper - lower) / 2 + xyz[:2] + com_rotation_error
                check = containment(Envelope((lower + upper) / 2, np.empty((2, 0)), bound),
                                    Halfspaces(xy_faces, limits))
                row["min_empirical_lateral_margin_m"] = min(check.margins)
                if check.status is not Status.PASS:
                    reasons.append("near_top_center_outside_lateral_inset")
        records.append(row)
    return records


def prefix_horizon(records, *, capture):
    """Largest contiguous prefix preceding any sampled stop or unknown."""
    for row in records:
        if row["reasons"] or (capture and row["capture_entry"]):
            return row["step"] - 1
    return len(records)
