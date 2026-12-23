"""Local audit. Read recorded steps independently of the simulation driver."""
import csv
import gzip
import json
import sys

import numpy as np
from audit_ramp import extrema
from metrics import assess
from trial import h
from source import (ARMS, CASES, OUT, check, pair, query, seed, name, digest, load, prior)
from run import config


def physical_trace(own, steps, r):
    cfg = own.c
    roles = cfg["roles"]
    pads = {int(i): v for i, v in cfg["pads"].items()}
    center = np.asarray(cfg["center"])
    axis = np.asarray(cfg["basis"][1])
    post_offsets = np.outer([-.117, .117], axis) + [0., 0., 1.112]
    first_hit = first_in = goal = None
    held = False
    valid = True
    for n, item in enumerate(steps, own.e + 4):
        check(n == item["step"] and len(item["ticks"]) == 25 and not item["cost"], n)
        for t, (clock, contacts, p, rot, rails) in enumerate(item["ticks"], 1):
            check(abs(clock - ((n + 9) * 25 + t) * .002) < 1.e-7, "clock")
            tick = (n - own.e - 1) * 25 + t
            # Sum the prescribed piecewise-linear velocities in tick units.
            u = min(200, max(0, tick - 50))
            area = .5 * min(u, 25)**2 + 25 * max(0, u - 25) - .5 * max(0, u - 175)**2
            now = center + axis * (r["world"] * area * .05 / 4375)
            check(np.max(np.abs(now + post_offsets - rails)) < 1.e-9, ("walls", n, t))
            grip, hits = set(), set()
            for a, b, _, efc in contacts:
                if efc < 0:
                    continue
                if roles[a] == "book" and b in pads:
                    grip.add(pads[b])
                if roles[b] == "book" and a in pads:
                    grip.add(pads[a])
                if any(roles[k].startswith("rail_") for k in (a, b)):
                    part, rail = sorted((a, b), key=lambda k: roles[k].startswith("rail_"))
                    hits.add(roles[part] + "-" + roles[rail])
            if hits and not first_hit:
                first_hit = [n, t, sorted(hits)]
            if goal is None:
                state, gaps = extrema((p, rot), dict(cfg, center=now))
                if state == "inside":
                    if first_in is None:
                        first_in = n
                    valid &= min(gaps) >= -1.e-8
        if n == first_in:
            held = len(grip) == 2
        if item["goal"] and goal is None and not first_hit and held and valid and state == "past":
            goal = n
    check(r["goal_at"] == goal and r["goal"] == int(goal is not None), "route")
    check(first_hit == r["hit"], "first contact")
    ms = (first_hit[0] - own.e - 1) * 50 + 2 * first_hit[1] if first_hit else None
    check(ms == r["hit_ms"] and (not first_hit or n == first_hit[0]), "contact time")
    if goal is not None:
        tail = [v for v in steps if v["step"] > goal]
        check(len(tail) == 40 or first_hit, "tail length")
        score = assess(cfg, tail, 40)
        check(score == r["scores"] and score["physical"] == r["physical"], "placement")
        check(r["reason"] == ("post_collision" if first_hit else "complete"), "post")
    else:
        check(not r["scores"] and not r["physical"], "unqualified")
        check((r["reason"] == "collision") == bool(first_hit), "collision")


def audit(task, own, other, root):
    b, i, s, arm = task
    d = OUT / name(*task)
    tag = d.name
    check(digest(d / "result.json") == root[tag], tag)
    r = load(d / "result.json")
    check([r[k] for k in ("batch", "initial", "world", "arm")] == list(task), tag)
    check(digest(d / "steps.jsonl.gz") == r["steps_sha"], "log")
    with gzip.open(d / "steps.jsonl.gz") as f:
        steps = [json.loads(line) for line in f]
    check(own.e == r["entry"] and r["stop"] == steps[-1]["step"], "range")
    p = own.r["trace"][:own.e + 13]
    check(h(*p) == r["prefix_hash"] and
          h(*p, *(v["hash"] for v in steps)) == r["trace"], "trajectory")
    model = own if arm[0] == "S" else other
    cue = {"S": own.cue, "X": other.cue, "0": 0}[arm[1]]
    check(r["receiver"] == h(*own.x3.values()) and r["provider"] == h(*model.x3.values()), tag)
    check(r["model_view"] == model.c["sign"] and r["cue"] == cue and r["base"] == h(model.a3), tag)
    check(r["total_calls"] == own.idx + len(r["queries"]), tag)
    check(r["new_calls"] == (0 if arm == "S0" else len(r["queries"]) - 1), tag)
    actions = []
    for j, q in enumerate(r["queries"]):
        idx = own.idx + j
        check(q["key"] == [seed(b, i), idx] and q["step"] == own.e + 3 + len(actions), "key")
        check(q["source"] == ("paired" if not j else "verified" if arm == "S0" else "live"), tag)
        x, a = query(d, idx, q["digest"])
        if not j:
            check(np.array_equal(model.a3, a) and h(*x.values()) == r["provider"], "input")
            a[:4, :3] += .010 * cue * np.asarray(own.c["basis"][1])
        actions.extend(a[:5 if j else 7])
    check(len(actions) - (5 if len(r["queries"]) > 1 else 7) < len(steps) <= len(actions), "extra")
    check(np.array_equal(actions[:len(steps)], [v["action"] for v in steps]), "command")
    if arm == "S0":
        check(r["physical"] == prior(b, i, s) and r["goal"] == int(own.row["success"]), tag)
    check(r["pose"]["book"] == steps[0]["ticks"][-1][2], tag)
    check(np.array_equal(np.ravel(r["pose"]["rot"]), steps[0]["ticks"][-1][3]), tag)
    physical_trace(own, steps, r)
    result = {k: r[k] for k in ("batch", "initial", "world", "arm", "model_view", "cue",
                                "entry", "stop", "goal_at", "goal", "physical", "reason",
                                "hit_ms", "total_calls", "new_calls")}
    result["contact"] = ",".join(r["hit"][2]) if r["hit"] else ""
    for k in ("drift", "angle", "support", "released", "floor", "section", "settled", "margin"):
        result[k] = r["scores"].get(k)
    for k, data in (("a", actions[0]), ("book", r["pose"]["book"]),
                    ("hand", r["pose"]["hand"]), ("rot", np.ravel(r["pose"]["rot"]))):
        result.update({k + str(j): value for j, value in enumerate(data)})
    return result


def main():
    root = load(OUT / "complete.json")
    check(load(OUT / "manifest.json") == config(), "freeze")
    check(root["manifest"] == digest(OUT / "manifest.json"), "manifest")
    check(load(OUT / "model_check.json") == {"manifest": root["manifest"], "matched": 24}, "policy")
    check(len(root["results"]) == 144, "schedule")
    rows = []
    for case in CASES:
        own, other = pair(*case)
        for arm in ARMS:
            rows.append(audit((*case, arm), own, other, root["results"]))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
