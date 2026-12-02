"""Read-only, independent checks of the paired pilot's executed exposure."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import sys

import numpy as np


HERE = Path(__file__).resolve().parent
PACE = HERE.parent / "pace_robotwin"
UPSTREAM = PACE / "vendor" / "PACE"
sys.path.insert(0, str(UPSTREAM / "pace" / "src"))
from pace import select_horizon


def read_json(path):
    return json.loads(path.read_text())


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_chunks(cell, episode, starts):
    with np.load(cell / "chunks.npz", allow_pickle=False) as archive:
        predicted = archive["raw"]
        issued = archive["issued"]
        require(predicted.shape == (len(starts), 50, 14), f"raw shape at {cell}")
        require(issued.ndim == 2 and issued.shape[1] == 14, f"issued shape at {cell}")
        threshold = read_json(UPSTREAM / "pace/configs/calibration/stack_blocks_three.json")["threshold"]
        for i, row in enumerate(starts):
            start = row["step"]
            end = starts[i + 1]["step"] if i + 1 < len(starts) else len(issued)
            h_pace = select_horizon(predicted[i], threshold)
            h = 50 if cell.name == "fixed50" else h_pace
            require(row["index"] == i and row["pace_h"] == h_pace and row["h"] == h,
                    f"query selection at {cell}/{i}")
            require(0 < end - start <= h, f"exposure length at {cell}/{i}")
            if i < len(starts) - 1:
                require(end - start == h, f"nonterminal truncation at {cell}/{i}")
            np.testing.assert_array_equal(issued[start:end], predicted[i, :end-start])
        require(len(issued) == episode["steps"], f"terminal step count at {cell}")
        return hashlib.sha256(predicted[0].tobytes()).hexdigest()


def audit_cell(cell):
    episode = read_json(cell / "record.json")
    files = read_json(cell / "sha256.json")
    require(set(files) == {"record.json", "events.jsonl.gz", "chunks.npz"}, f"file set at {cell}")
    for name, expected in files.items():
        require(sha256(cell / name) == expected, f"file hash at {cell}/{name}")
    starts = []
    physics = step = substep = contact_frames = 0
    seen_types = Counter()
    registry = {}
    with gzip.open(cell / "events.jsonl.gz", "rt") as stream:
        for line in stream:
            row = json.loads(line)
            kind = row["type"]
            seen_types[kind] += 1
            if kind == "metadata":
                for k in ("red", "green", "blue"):
                    obj = row["block_geometry"][k]
                    registry[obj["entity_id"]] = k
                    np.testing.assert_allclose(obj["half_size"], [0.025] * 3, atol=1e-8)
                require(len(registry) == 3, f"block identities at {cell}")
            elif kind == "block_start":
                require(substep == 0 and row["physics"] == physics and row["step"] == step,
                        f"query alignment at {cell}")
                starts.append({k: row[k] for k in ("step", "index", "h", "pace_h")})
            elif kind == "physics_step":
                physics += 1
                substep += 1
                require((row["index"], row["step"], row["physics"], row["substep"])
                        == (len(starts) - 1, step + 1, physics, substep), f"physics index at {cell}")
                red_green = False
                for contact in row["state"]["contacts"]:
                    bodies = contact["bodies"]
                    for body in bodies:
                        if body["id"] in registry:
                            require(body["role"] == registry[body["id"]], f"role mismatch at {cell}")
                    if {body["role"] for body in bodies} == {"red", "green"} and contact["points"]:
                        red_green = True
                contact_frames += red_green
            elif kind == "action_end":
                step += 1
                require(substep > 0 and row["substeps"] == substep and row["physics"] == physics
                        and row["step"] == step and row["index"] == len(starts)-1,
                        f"action alignment at {cell}")
                substep = 0
            elif kind != "episode_end":
                raise ValueError(f"Unexpected row type {kind!r}")
    require(substep == 0 and starts and starts[0]["step"] == 0, f"trajectory edges at {cell}")
    require(seen_types["metadata"] == seen_types["episode_end"] == 1, f"episode bounds at {cell}")
    first_raw_hash = check_chunks(cell, episode, starts)
    require(step == episode["steps"] and (episode["success"] or step == 1200), f"stop at {cell}")
    return {
        "method": cell.name, "seed": episode["scene_seed"], "success": episode["success"],
        "queries": len(starts), "native_steps": step, "physics_steps": physics,
        "first_chunk_bytes_sha256": first_raw_hash, "initial_sha256": episode["initial_sha256"],
        "red_green_contact_manifold_substeps": contact_frames,
        "raw_sha256": files,
    }


def initial_block_trajectory(cell):
    # Compare physical states only while both rollouts are issuing their
    # identical first block, before either policy takes a new observation.
    poses = []
    with gzip.open(cell / "events.jsonl.gz", "rt") as stream:
        for line in stream:
            row = json.loads(line)
            if row["type"] == "block_start" and row["index"] != 0:
                break
            if row["type"] == "physics_step":
                poses.append([row["state"]["block_poses"][color] for color in ("red", "green", "blue")])
    return np.asarray(poses)


def compare_paired_start(scene):
    fixed = initial_block_trajectory(scene / "fixed50")
    pace = initial_block_trajectory(scene / "pace")
    length = min(len(fixed), len(pace))
    require(length > 0, f"empty first physics trajectory at {scene}")
    fixed, pace = fixed[:length], pace[:length]
    pos = np.linalg.norm(fixed[:, :, :3] - pace[:, :, :3], axis=2)
    # Quaternion signs can differ for the same orientation.
    qa, qb = fixed[:, :, 3:], pace[:, :, 3:]
    qa = qa / np.linalg.norm(qa, axis=2, keepdims=True)
    qb = qb / np.linalg.norm(qb, axis=2, keepdims=True)
    angle = 2 * np.arccos(np.clip(np.abs(np.sum(qa * qb, axis=2)), 0, 1))
    return {"shared_first_block_physics_rows": length, "max_block_position_difference_m": float(pos.max()),
            "max_block_angle_difference_rad": float(angle.max())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("smoke", "development", "validation", "all"), default="all")
    args = parser.parse_args()
    roster = read_json(UPSTREAM / "pace/configs/expert_scenes.json")["tasks"]["stack_blocks_three"]["2"]
    history = {
        row["scene_seed"] for row in map(json.loads, (PACE / "results/episodes.jsonl").read_text().splitlines())
        if row["task"] == "stack_blocks_three"
    }
    history.add(roster[0]["scene_seed"])
    seen = set()
    results = []
    for stage, indices in [("smoke", range(1, 2)), ("development", range(2, 14)), ("validation", range(14, 26))]:
        if args.stage not in ("all", stage):
            continue
        for idx in indices:
            scene = HERE / "raw" / stage / f"scene_{idx:03}"
            anchor = sha256(scene / "initial.npz")
            cells = [audit_cell(scene / method) for method in ("fixed50", "pace")]
            seed = roster[idx]["scene_seed"]
            require(seed not in history | seen, f"reused seed at {scene}")
            seen.add(seed)
            require(all(c["seed"] == seed and c["initial_sha256"] == anchor for c in cells), f"pair at {scene}")
            require(cells[0]["first_chunk_bytes_sha256"] == cells[1]["first_chunk_bytes_sha256"],
                    f"first raw mismatch at {scene}")
            results.append({"stage": stage, "index": idx, "cells": cells,
                            "first_block_physics": compare_paired_start(scene)})
    print(json.dumps(results, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
