"""Verify native exposure, then label contacts and residuals on recorded substeps."""

from collections import deque
from dataclasses import dataclass, field
import gzip
import hashlib
import json
from pathlib import Path

import numpy as np

from .shadow_model import (
    GRIPPER_ACTIONS, active_points, band_index, chart_samples, contact_roles, pose_matrix,
    reexpress, relative_angles, separation_axes,
)


TASK = "stack_blocks_three"
CACHE_SHA = "12ac49e3913308901113cc8ddd9f71f0987ce8c9ebd83f03c308c759bdbeb939"
EVIDENCE_FILES = {"record.json", "chunks.npz", "events.jsonl.gz"}


def sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1 << 20), b""):
            digest.update(data)
    return digest.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Cell:
    path: Path
    record: dict
    digests: dict


def load_cell(path, stage, index, method, seed, rules):
    """Read only the identified cell and verify the files before opening events."""
    path = Path(path)
    digests = read_json(path / "sha256.json")
    require(set(digests) == EVIDENCE_FILES and all(
        sha256(path / name) == digest for name, digest in digests.items()
    ), f"Raw evidence integrity failure at {path}")
    record = read_json(path / "record.json")
    identity = dict(schema=1, task=TASK, stage=stage, index=index, method=method,
                    cache_batch=rules["scene_cache_batch"], cache_sha256=CACHE_SHA, scene_seed=seed)
    require(all(record[key] == value for key, value in identity.items()), f"Identity mismatch at {path}")
    require(record["initial_sha256"] == sha256(path.parent / "initial.npz"),
            f"Paired reset anchor mismatch at {path}")
    require(record["steps"] > 0 and record["queries"] > 0 and
            (record["success"] or record["steps"] == record["step_limit"]), f"Incomplete native episode at {path}")
    return Cell(path, record, digests)


@dataclass
class Action:
    end: dict
    samples: list

    @property
    def full(self):
        # Native success is checked inside the substep loop, before the planned
        # step would necessarily finish. Discovering the last emitted index
        # does not reveal the intended remainder's duration.
        return not self.end["native_success"]


@dataclass
class Block:
    start: dict
    raw: np.ndarray
    past: tuple
    actions: list[Action] = field(default_factory=list)


def iter_blocks(cell, rules):
    """Yield verified blocks with their same-command exposure and prequery history."""
    with np.load(cell.path / "chunks.npz", allow_pickle=False) as archive:
        raw = archive["raw"]
        issued = archive["issued"]
    record = cell.record
    require(raw.shape == (record["queries"], rules["chunk_steps"], 14)
            and issued.shape == (record["steps"], 14)
            and np.isfinite(raw).all() and np.isfinite(issued).all(),
            f"Invalid chunk arrays at {cell.path}")
    past = deque(maxlen=rules["history_substeps"])
    block = None
    samples = []
    step = physics = queries = 0
    terminal = False
    with gzip.open(cell.path / "events.jsonl.gz", "rt", encoding="utf-8") as stream:
        metadata = json.loads(next(stream))
        identity = ("schema", "task", "stage", "index", "method", "cache_batch", "cache_sha256", "scene_seed")
        require(metadata["type"] == "metadata" and all(metadata[key] == record[key] for key in identity)
                and metadata["pose_layout"] == "world_xyz_quat_wxyz"
                and abs(metadata["physics_dt"] - 1 / 250) < 1e-8,
                f"Invalid event metadata at {cell.path}")
        for line in stream:
            row = json.loads(line)
            require(not terminal, f"Data after terminal row at {cell.path}")
            kind = row["type"]
            if kind == "block_start":
                require(not samples and queries < len(raw) and
                        (row["index"], row["step"], row["physics"]) == (queries, step, physics),
                        f"Nonmonotonic query at {cell.path}")
                if block is not None:
                    require(len(block.actions) == block.start["h"] and block.actions[-1].full,
                            f"New query interrupts previous command prefix at {cell.path}")
                    yield metadata, block
                planned = rules["chunk_steps"] if record["method"] == "fixed50" else row["pace_h"]
                query = record["query_log"][queries]
                require(1 <= row["pace_h"] <= rules["chunk_steps"] and row["h"] == planned
                        and all(query[k] == row[k] for k in ("index", "step", "physics", "h", "pace_h")),
                        f"Query record mismatch at {cell.path}")
                block = Block(row, raw[queries], tuple(past))
                queries += 1
            elif kind == "physics_step":
                require(block is not None and (row["index"], row["step"], row["physics"], row["substep"])
                        == (queries - 1, step + 1, physics + 1, len(samples) + 1),
                        f"Nonmonotonic physics exposure at {cell.path}")
                physics += 1
                samples.append(row)
                past.append(row["state"])
            elif kind == "action_end":
                offset = len(block.actions)
                require(samples and (row["index"], row["step"], row["physics"], row["substeps"], row["offset"])
                        == (queries - 1, step + 1, physics, len(samples), offset)
                        and offset < block.start["h"] and np.array_equal(issued[step], block.raw[offset]),
                        f"Actual command differs from the same original block at {cell.path}")
                expected_reason = ("native_success" if row["native_success"] else
                                   "step_limit" if step + 1 == record["step_limit"] else "command_completed")
                require(row["reason"] == expected_reason and (not row["native_success"] or
                        (record["success"] and step + 1 == record["steps"])), f"Native stop mismatch at {cell.path}")
                step += 1
                block.actions.append(Action(row, samples))
                samples = []
            elif kind == "episode_end":
                require(block is not None and block.actions and not samples
                        and (row["steps"], row["physics"], row["queries"]) == (step, physics, queries)
                        == (record["steps"], record["physics"], record["queries"])
                        and row["success"] == record["success"]
                        and row["success"] == block.actions[-1].end["native_success"]
                        and row["reason"] == record["termination_reason"],
                        f"Episode terminal mismatch at {cell.path}")
                terminal = True
                yield metadata, block
            else:
                raise ValueError(f"Unknown {kind} event at {cell.path}")
    require(terminal, f"No terminal event at {cell.path}")


def finite_contact_label(contacts, red, green, assets, carry_side, rules, nominal_separation):
    """Label the current recorded sample in the green-carry / red-top relation."""
    if contacts is None:
        return "unknown", "contact_snapshot_unavailable"
    tolerance = rules["contact_surface_tolerance_m"]
    allowed_fingers = {f"{carry_side}_finger_0", f"{carry_side}_finger_1"}
    unknown = set()
    allowed = False
    for contact in contacts:
        roles = contact_roles(contact)
        if "green" not in roles or (roles - {"green"}) <= allowed_fingers:
            continue
        active = active_points(contact, rules)
        if roles == {"red", "green"}:
            if not active:
                continue
            top_interior = False
            disputed_geometry = False
            for point in active:
                position = np.asarray(point["position"])
                normal = np.asarray(point["normal"])
                nr = red[:3, :3].T @ normal
                normal_length = np.linalg.norm(nr)
                if not np.isfinite(normal_length) or normal_length < 1e-8:
                    disputed_geometry = True
                    continue
                vertical = abs(nr[2]) / normal_length
                pr = red[:3, :3].T @ (position - red[:3, 3])
                pg = green[:3, :3].T @ (position - green[:3, 3])
                red_box = abs(pr) <= assets.red_half + tolerance
                green_box = abs(pg) <= assets.green_half + tolerance
                if red_box.all() and green_box.all():
                    if point["separation"] < -rules["contact_definite_overlap_m"]:
                        return "forbidden", "red_green_deep_active_contact"
                    side = np.any(abs(abs(pr[:2]) - assets.red_half[:2]) <= tolerance)
                    bottom = abs(pr[2] + assets.red_half[2]) <= tolerance
                    if ((side and pr[2] < assets.red_half[2] - tolerance
                         and vertical <= rules["contact_max_side_normal_cos"])
                            or (bottom and vertical >= rules["contact_min_top_normal_cos"])):
                        return "forbidden", "red_side_or_bottom_active_contact"
                    top_face = abs(pr[2] - assets.red_half[2]) <= tolerance
                    green_bottom = abs(pg[2] + assets.green_half[2]) <= tolerance
                    if top_face and green_bottom and vertical >= rules["contact_min_top_normal_cos"]:
                        inset = float(np.min(assets.red_half[:2] - abs(pr[:2])))
                        top_interior |= inset >= rules["contact_top_edge_inset_m"]
                        continue
                disputed_geometry = True
            if top_interior and not disputed_geometry:
                allowed = True
            else:
                unknown.add("red_green_active_contact_surface_ambiguous")
        elif active and roles & {"table", "wall", "blue"}:
            other = sorted(roles - {"green"})[0]
            return "forbidden", f"green_{other}_active_contact_during_carry"
        elif active:
            unknown.add("green_unregistered_body_active_contact")
    if unknown:
        return "unknown", sorted(unknown)[0]
    if allowed:
        return "allowed", "green_bottom_on_red_top_interior"
    # Bounded shapes with a sampled disagreement merit censorship. The
    # positive-contact label still requires a corroborating native manifold.
    if nominal_separation < -rules["contact_definite_overlap_m"]:
        return "unknown", "finite_overlap_without_active_manifold"
    return None, None


def earliest_event(samples, local_steps, world_red, world_green, assets, prediction, rules,
                   actual_separation, grasp_slip_m, grasp_slip_rad):
    outside_for = 0
    for i, row in enumerate(samples):
        state = row["state"]
        status, reason = finite_contact_label(state.get("contacts"), world_red[i], world_green[i],
                                              assets, prediction.start.side, rules, actual_separation[i])
        if status is None:
            if state["gripper"][prediction.start.side]["command"] > rules["release_gripper_command"]:
                status, reason = "unknown", "native_gripper_open_before_resolved_contact"
            if (grasp_slip_m[i] > rules["audit_grasp_loss_m"]
                    or grasp_slip_rad[i] > rules["audit_grasp_loss_rad"]):
                outside_for += 1
            else:
                outside_for = 0
            if status is None and outside_for >= rules["audit_loss_persistence_substeps"]:
                # Backdate the whole sustained departure for audit only.
                i -= outside_for - 1
                row = samples[i]
                status, reason = "unknown", "sustained_fixed_grasp_loss_before_contact"
        if status is not None:
            return i, {
                "label": status, "reason": reason, "step": int(local_steps[i]),
                "native_step": row["step"], "substep": row["substep"], "physics": row["physics"],
            }
    return len(samples), None


@dataclass(frozen=True)
class Audit:
    count_commands: int
    count_physics: int
    full_commands: int
    last_reason: str
    first: dict | None
    physics_at_end: np.ndarray
    progress: np.ndarray
    local_steps: np.ndarray
    z: np.ndarray
    finite_separation: np.ndarray
    lower_corner_gap: np.ndarray
    lateral_margin: np.ndarray
    near_lateral_outside: np.ndarray
    red_motion_m: np.ndarray
    red_motion_rad: np.ndarray
    grasp_slip_m: np.ndarray
    grasp_slip_rad: np.ndarray
    native_tracking_rad: np.ndarray
    nominal_q_error_rad: np.ndarray
    candidate_residual: np.ndarray
    valid_residual: np.ndarray
    residual: np.ndarray


def audit_block(block, prediction, assets, rules):
    """Score the original block's observed samples; discard no-op/counterfactual tails."""
    actions = block.actions
    side = prediction.start.side
    samples = [row for action in actions for row in action.samples]
    states = [row["state"] for row in samples]
    counts = np.array([len(action.samples) for action in actions])
    local_steps = np.repeat(np.arange(1, len(actions) + 1), counts)
    full = np.repeat([action.full for action in actions], counts)
    within_step = np.concatenate([np.arange(1, count + 1) / count for count in counts])
    progress = local_steps - 1 + within_step
    physics_end = np.array([block.start["physics"], *(a.end["physics"] for a in actions)])

    world_red = (pose_matrix([row["block_poses"]["red"] for row in states])
                 @ assets.red_shape @ prediction.start.red_sym)
    world_green = (pose_matrix([row["block_poses"]["green"] for row in states])
                   @ assets.green_shape @ prediction.start.green_sym)
    world_tcp = pose_matrix([row["tcp"][side] for row in states])
    red_from_green = reexpress(world_red, world_green)
    actual_z, actual_bad_chart = chart_samples(red_from_green, prediction.start.chart)
    actual_gap = (red_from_green[:, 2, 3] - assets.red_half[2]
                  - abs(red_from_green[:, 2, :3]) @ assets.green_half)
    _, sat = separation_axes(red_from_green, assets.red_half, assets.green_half)
    _, xy_sat = separation_axes(red_from_green, assets.red_half, assets.green_half, horizontal=True)
    actual_separation = sat.max(axis=1)
    actual_lateral = (assets.red_half[:2] - rules["lateral_inset_m"]
                      - abs(red_from_green[:, :2, 3])).min(axis=1)
    near_lateral_outside = ((actual_z[:, 0] <= rules["capture_depth_m"])
                            & (xy_sat.max(axis=1) <= rules["finite_clearance_reserve_m"])
                            & (actual_lateral < 0))

    initial_grasp = reexpress(prediction.start.tcp, prediction.start.green)
    grasp = reexpress(world_tcp, world_green)
    grasp_slip_m = np.linalg.norm(grasp[:, :3, 3] - initial_grasp[:3, 3], axis=1)
    grasp_slip_rad = relative_angles(initial_grasp, grasp)
    red_motion_m = np.linalg.norm(world_red[:, :3, 3] - prediction.start.red[:3, 3], axis=1)
    red_motion_rad = relative_angles(prediction.start.red, world_red)
    boundary, first = earliest_event(samples, local_steps, world_red, world_green, assets, prediction, rules,
                                     actual_separation, grasp_slip_m, grasp_slip_rad)

    grid = np.arange(len(prediction.z), dtype=float) / prediction.subdivisions
    nominal_z = np.column_stack([np.interp(progress, grid, values) for values in prediction.z.T])
    lo = np.floor(progress * prediction.subdivisions).astype(int)
    hi = np.ceil(progress * prediction.subdivisions).astype(int)
    candidate_residual = (np.arange(len(samples)) < boundary) & full
    valid_residual = candidate_residual & ~actual_bad_chart & ~prediction.chart_invalid[lo] & ~prediction.chart_invalid[hi]
    residual = actual_z - nominal_z
    actual_q = np.asarray([row["qpos"][side] for row in states])[:, assets.arm_indices[side]]
    drive_q = np.asarray([row["drive_position"][side] for row in states])[:, assets.arm_indices[side]]
    nominal_q = (prediction.q_nodes[local_steps - 1]
                 + (prediction.q_nodes[local_steps] - prediction.q_nodes[local_steps - 1])
                 * within_step[:, None])
    return Audit(len(actions), len(samples), sum(action.full for action in actions),
                 actions[-1].end["reason"], first, physics_end, progress, local_steps, actual_z,
                 actual_separation, actual_gap, actual_lateral, near_lateral_outside,
                 red_motion_m, red_motion_rad, grasp_slip_m, grasp_slip_rad,
                 np.max(abs(actual_q - drive_q), axis=1), np.max(abs(actual_q - nominal_q), axis=1),
                 candidate_residual, valid_residual, residual)


def band_sample_counts(audit, radii, rules):
    bands = np.array([band_index(step, rules) for step in range(1, audit.count_commands + 1)])
    selected = bands[audit.local_steps - 1]
    scores = []
    abs_residual = abs(audit.residual)
    within = np.zeros(len(selected), dtype=bool)
    scorable = np.zeros(len(selected), dtype=bool)
    for band, box in enumerate(radii):
        band_mask = selected == band
        valid = audit.valid_residual & band_mask
        if box is not None:
            within[valid] = np.all(abs_residual[valid] <= box, axis=1)
            scorable[valid] = True
        scores.append({
            "candidates": int((audit.candidate_residual & band_mask).sum()),
            "valid": int(valid.sum()),
            "scorable": int((band_mask & scorable).sum()),
            "covered": int((band_mask & within).sum()),
            "abs_max": abs_residual[valid].max(axis=0).tolist() if valid.any() else None,
        })
    return scores, scorable, within
