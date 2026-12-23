"""Validate only the 24 saved development episodes. No initial-state bank."""
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from trial import h
from motion import observed, verify_env
from scene import SIDE

HERE = Path(__file__).resolve().parent
RAW = Path(os.environ["CONFLICT"])
OUT = HERE / "local"
VIEWS = ("observation/image", "observation/wrist_image")
FIELDS = (*VIEWS, "observation/state", "prompt")
BATCHES = {"J": "trials.csv", "L": "trials_L.csv"}
CASES = [(b, i, s) for b in BATCHES for i in range(36, 42) for s in (-1, 1)]
ARMS = ("S0", "X0", "SS", "SX", "XS", "XX")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text())


def write(path, obj):
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(data + "\n")
    tmp.replace(path)


def name(b, i, s, arm):
    return f"{b}{i}{s:+d}_{arm}"


def seed(b, i):
    return 20261215 + i + 1000 * int(b == "L")


def query(path, idx, expected):
    with np.load(path / f"q{idx:03d}.npz", allow_pickle=False) as z:
        check(set(z.files) == {*FIELDS, "actions"}, path)
        x = {k: z[k] for k in FIELDS}
        a = z["actions"]
    check(a.shape == (10, 7) and np.isfinite(a).all(), path)
    check(h(*x.values(), a) == expected, (path, idx, "digest"))
    return x, a


def branch(b, i, s):
    check((b, i, s) in CASES, "development only")
    with (RAW / BATCHES[b]).open() as f:
        row, = [x for x in csv.DictReader(f) if (x["i"], x["s"], x["action"]) ==
                (str(i), str(s), "requery")]
    path = RAW / "local" / b / f"{i}_{s:+d}_requery"
    check(digest(path / "result.json") == row["sha256"], path)
    check(digest(path / "steps.jsonl.gz") == row["log"], path)
    r = load(path / "result.json")
    c = load(path / "scene.json")
    check((r["i"], r["sign"], r["k"], r["start"], r["reason"]) ==
          (i, s, 3, r["entry"], row["outcome"]), path)
    check((c["index"], c["sign"], c["width"], c["k"]) == (i, s, 210, 3), path)
    check(np.array_equal(c["basis"][1], SIDE), "axis")
    with gzip.open(path / "steps.jsonl.gz") as f:
        lines = [json.loads(line) for line in f]
    check([v["hash"] for v in lines] == r["trace"], path)
    check([v["step"] for v in lines] == list(range(-9, r["step"] + 1)), path)
    e = r["entry"]
    idx = e // 5 + 1
    q0, q3 = r["queries"][idx - 1:idx + 1]
    check([q0["step"], q0["key"], q0["h"]] == [e, [20261215 + i, idx - 1], 3], path)
    check([q3["step"], q3["key"], q3["h"]] == [e + 3, [seed(b, i), idx], 7], path)
    x0, a0 = query(path, idx - 1, q0["digest"])
    x3, a3 = query(path, idx, q3["digest"])
    actual = [v["a"] for v in lines if e < v["step"] <= e + 10]
    check(np.array_equal(actual, np.vstack((a0[:3], a3[:7]))[:len(actual)]), path)
    return SimpleNamespace(path=path, r=r, c=c, lines=lines, e=e, idx=idx, x0=x0, x3=x3,
                           a3=a3, cue=observed(x0[VIEWS[0]], x3[VIEWS[0]]), row=row)


def pair(b, i, s):
    own, other = (branch(b, i, t) for t in (s, -s))
    check(own.e == other.e and own.r["prefix"] == other.r["prefix"], "origin")
    check(own.c["initial"] == other.c["initial"], "start")
    check(all(np.array_equal(own.x0[k], other.x0[k]) for k in FIELDS), "first observation")
    for k in FIELDS:
        check(np.array_equal(own.x3[k], other.x3[k]) == (k not in VIEWS), ("input", k))
    n = own.e + 13
    check([v["a"] for v in own.lines[:n]] == [v["a"] for v in other.lines[:n]], "prefix")
    check(own.r["queries"][:own.idx][-1]["digest"] ==
          other.r["queries"][:other.idx][-1]["digest"], "entry query")
    return own, other


def prior(b, i, s):
    with (HERE.parent / "01_timing" / "settle.csv").open() as f:
        item, = [x for x in csv.DictReader(f) if
                 (x["key"], x["i"], x["s"]) == (str(1 + int(b == "L")), str(i), str(s))]
    return int(item["requery"])


def tail_path(b, i, s):
    sub = {"J": "continuation", "L": "sample2"}[b]
    return Path(os.environ["SETTLE"]) / "local" / sub / f"requery_{i}_{s:+d}_requery"


def preflight():
    check(__debug__, "do not run optimized Python")
    check(digest(HERE / "PLAN.md") == (HERE / "PLAN.sha256").read_text().split()[0], "plan")
    verify_env()
    records = {}
    for b, i, s in CASES:
        a, z = pair(b, i, s)
        item = dict(result=a.row["sha256"], steps=a.row["log"], scene=digest(a.path / "scene.json"),
                    entry=a.e, key=a.r["queries"][a.idx]["key"], common=h(*a.x0.values()),
                    self_obs=h(*a.x3.values()), other_obs=h(*z.x3.values()),
                    cue=a.cue, opposite=z.cue, physical=prior(b, i, s))
        if a.r["reason"] == "success":
            d = tail_path(b, i, s)
            check(load(d / "meta.json")["digest"] == item["result"], d)
            item.update(tail=digest(d / "tail.json.gz"), meta=digest(d / "meta.json"))
        records[name(b, i, s, "S0")] = item
    return records


if __name__ == "__main__":
    data = preflight()
    print("verified", len(data), "sources,", sum("tail" in r for r in data.values()), "post-goal logs")
