"""Optional workstation-only diagnostic from saved J/L queries, never call a policy.

For each sampling key and initial condition compare left/right futures at a
fixed query time. Positive lateral differences agree with the gate motion.
"""
import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parents[3] / "cac_conflict_20261215"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_branch(batch, row):
    i, side, action = int(row["i"]), int(row["s"]), row["action"]
    d = BASE / "local" / batch / f"{i}_{side:+d}_{action}"
    raw = (d / "result.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == row["sha256"], d)
    r = json.loads(raw)
    k = {"native": 2, "requery": 3}[action]
    require((r["i"], r["sign"], r["k"], r["reason"]) ==
            (i, side, k, row["outcome"]), d)
    axis = json.loads((d / "scene.json").read_text())["basis"][1]
    n = r["entry"] + k
    (idx, q), = [(idx, q) for idx, q in enumerate(r["queries"]) if q["step"] == n]
    with np.load(d / f"q{idx:03d}.npz", allow_pickle=False) as f:
        data = {key: f[key] for key in f.files}
    payload = b"".join(np.ascontiguousarray(x).tobytes() for x in data.values())
    require(hashlib.sha256(payload).hexdigest() == q["digest"], d)
    a = data["actions"]
    require(a.shape == (10, 7) and np.isfinite(a).all(), d)
    blob = (d / "steps.jsonl.gz").read_bytes()
    require(hashlib.sha256(blob).hexdigest() == row["log"], d)
    steps = [json.loads(line) for line in gzip.decompress(blob).splitlines()]
    require([item["hash"] for item in steps] == r["trace"], d)
    executed = [x["a"] for x in steps if n < x["step"] <= n + 4]
    require(executed and np.array_equal(a[:len(executed)], executed), d)
    prefix = [x["a"] for x in steps if x["step"] <= n]
    return r, q, data, axis, prefix, len(executed)


def contrast(batch, rows, i, action):
    left, right = [read_branch(batch, rows[i, s, action]) for s in (-1, 1)]
    l, ql, x, axis, pre, nl = left
    r, qr, y, other, post, nr = right
    require(ql["key"] == qr["key"] and l["entry"] == r["entry"], "query alignment")
    require(l["prefix"] == r["prefix"] and pre == post and axis == other, "prefix")
    require(np.isclose(np.linalg.norm(axis), 1.0), "lateral axis")
    for name in ("prompt", "observation/state"):
        require(np.array_equal(x[name], y[name]), name)
    if l["k"] == 2:
        require(ql["digest"] == qr["digest"], "100 ms control")
    diffs = (y["actions"][:4, :3] - x["actions"][:4, :3]) @ axis
    # First command is executed in both futures. Four-step mean is planned only.
    def changed(view):
        return np.any(x[view] != y[view], axis=-1).sum()
    return [batch, i, 50 * l["k"], changed("observation/image"),
            changed("observation/wrist_image"), l["cue"], r["cue"],
            f"{diffs[0]:.10f}", f"{diffs.mean():.10f}", nl, nr,
            rows[i, -1, action]["success"], rows[i, 1, action]["success"]]


def main():
    output = []
    for batch, filename in [("J", "trials.csv"), ("L", "trials_L.csv")]:
        with (BASE / filename).open(newline="") as f:
            rows = {}
            for row in csv.DictReader(f):
                if row["action"] in ("native", "requery"):
                    key = (int(row["i"]), int(row["s"]), row["action"])
                    require(key not in rows, "duplicate")
                    rows[key] = row
        require(len(rows) == 24, "expected 24 development branches")
        for i in range(36, 42):
            for action in ("native", "requery"):
                output.append(contrast(batch, rows, i, action))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["batch", "initial", "query_ms", "external_changed_pixels",
                     "wrist_changed_pixels", "left_cue", "right_cue",
                     "first_lateral_difference", "planned_four_mean_difference",
                     "left_executed_of_four", "right_executed_of_four",
                     "left_goal", "right_goal"])
    writer.writerows(output)


if __name__ == "__main__":
    main()
