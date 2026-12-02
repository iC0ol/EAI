"""Exploratory matched-state description, separate from the frozen diagnostic gates."""

from itertools import combinations
from pathlib import Path
import gzip
import json

import numpy as np
from scipy.spatial.transform import Rotation

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"


def pose(row):
    return np.asarray(row[:3]), Rotation.from_quat(np.asarray(row)[[4, 5, 6, 3]]).as_matrix()


def features(first_rows):
    info = []
    by_cell = {}
    for r in first_rows:
        if r["eligible"]:
            by_cell.setdefault((r["scene"], r["method"]), {})[r["query"]] = r
    for (scene, method), queries in sorted(by_cell.items()):
        cell = HERE / "raw" / "validation" / f"scene_{scene:03d}" / method
        with np.load(cell / "chunks.npz", allow_pickle=False) as archive:
            raw = archive["raw"]
        with gzip.open(cell / "events.jsonl.gz", "rb") as stream:
            meta = json.loads(next(stream))
            shapes = meta["block_geometry"]
            for line in stream:
                if not line.startswith(b'{"type":"block_start",'):
                    continue
                block = json.loads(line)
                q = block["index"]
                if q not in queries:
                    continue
                r = queries[q]
                actor = block["state"]["block_poses"]
                red, green = (pose(actor[k]) for k in ("red", "green"))
                red_shape, green_shape = (pose(shapes[k]["local_pose"]) for k in ("red", "green"))
                p_r, p_g = red[0] + red[1] @ red_shape[0], green[0] + green[1] @ green_shape[0]
                Rr, Rg = red[1] @ red_shape[1], green[1] @ green_shape[1]
                axis = Rr[:, np.argmax(abs(Rr[2, :]))]
                half = np.array(shapes["green"]["half_size"])
                # Extra extent of the oriented cube along the support normal.
                corner_extra = np.abs(axis @ Rg) @ half - half[2]
                arm = slice(0, 6) if r["carrying_arm"] == "left" else slice(7, 13)
                speed = np.linalg.norm(np.diff(raw[q, :6, arm].astype(float), axis=0), axis=1).mean() * 50
                info.append({
                    "scene": scene, "method": method, "query": q, "side": r["carrying_arm"],
                    "center_mm": float(np.linalg.norm(p_g-p_r)*1000), "speed_rad_s": float(speed),
                    "tilt_extra_mm": float(corner_extra*1000), "h_empirical": r["horizons"]["geometry"],
                    "h_pace": r["horizons"]["pace"], "h_center": r["horizons"]["center"],
                    "first_observed_barrier": r["first_barrier"], "complete_actions": r["commands_complete"],
                })
    if len(info) != sum(len(group) for group in by_cell.values()):
        raise ValueError("a registered eligible start could not be recovered")
    return info


def main():
    starts = features(json.loads((RESULTS / "validation_blocks.json").read_text()))
    candidates = []
    for a, b in combinations(range(len(starts)), 2):
        x, y = starts[a], starts[b]
        if x["scene"] == y["scene"] or x["method"] != y["method"] or x["side"] != y["side"]:
            continue
        dist = abs(x["center_mm"] - y["center_mm"])
        speed = abs(x["speed_rad_s"] - y["speed_rad_s"])
        if dist <= 10 and speed <= 0.1:
            candidates.append(((dist/10)**2 + (speed/0.1)**2, a, b))
    selected = []
    used_scenes = set()
    for _, a, b in sorted(candidates):
        x, y = sorted([starts[a], starts[b]], key=lambda row: row["tilt_extra_mm"])
        if x["scene"] in used_scenes or y["scene"] in used_scenes:
            continue
        selected.append({"less_tilted": x, "more_tilted": y})
        used_scenes.update((x["scene"], y["scene"]))
    result = {"scope": "exploratory description of eligible validation starts; no tuning or causal comparison",
              "same_execution_method_and_carrying_side": True, "center_caliper_mm": 10, "speed_caliper_rad_s": 0.1,
              "speed": "mean joint-vector speed of carrying arm across first five command differences at PACE 50 Hz",
              "tilt_measure": "extra downward half-extent of green cube along actual red top normal, millimetres",
              "eligible_starts": len(starts), "candidate_cross_scene_pairs": len(candidates),
              "selected_scene_disjoint_pairs": selected}
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
