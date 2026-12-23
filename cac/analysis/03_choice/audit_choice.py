"""Independently rebuild commands, geometries and scores from the actual logged trajectories."""
import csv
import gzip
import json
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from audit_ramp import extrema
from metrics import assess
from trial import h
from motion import observed, pixel
from choice import HERE, OUT, CASES, ARMS, tag, previous, source_for
from source import (OUT as PRIOR, check, digest, branch, load, seed, query, FIELDS, VIEWS)
from run_choice import config


# Extended from the stage 02 independent geometry audit to include all three injected commands.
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
    for n, item in enumerate(steps, steps[0]["step"]):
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



def prefix(case, own, plan, base):
    b, i, g, d = case
    folder = OUT / tag(*case, "C")
    with np.load(folder / "obs.npz", allow_pickle=False) as f:
        x = {k:f[k] for k in FIELDS}
    check(h(*x.values()) == base["receiver"], "prefix observations")
    first, third = own.x0[VIEWS[0]], x[VIEWS[0]]
    check((pixel(first), pixel(third), observed(first, third)) ==
          (base["pixel0"], base["pixel3"], base["cue"]), "visual signal")
    axis = np.asarray(own.c["basis"][1])
    e = (x["observation/state"][:3] - own.x0["observation/state"][:3]) @ axis
    e -= sum(a[:3] @ axis for a in plan[:3])
    check(abs(e - base["err"]) < 1.e-13, "prefix error")
    check(bool(base["early"]) == (base["stop"] <= own.e + 3), "eligibility")
    return axis, h(x["observation/state"])


def inspect(case, a, own, plan, base, axis, hashes, old_hashes):
    b, i, g, d = case
    old = previous(case, a)
    folder = old or OUT / tag(*case, a)
    check(digest(folder / "result.json") == (old_hashes if old else hashes)[folder.name], folder)
    r = load(folder / "result.json")
    check(digest(folder / "steps.jsonl.gz") == r["steps_sha"], "raw log")
    with gzip.open(folder / "steps.jsonl.gz") as f:
        steps = [json.loads(x) for x in f]
    check(r["prefix_hash"] == base["prefix_hash"] and r["receiver"] == base["receiver"], folder)
    check(r["entry"] == own.e and r["stop"] == steps[-1]["step"], "range")
    if old:
        check(r["world"] == g and r["arm"] == ("S0" if a == "R" else "SS"), folder)
        check(r["provider"] == r["receiver"] and r["model_view"] == g, folder)
        check(r["cue"] == (base["cue"] if a == "B" else 0), folder)
        check(steps[0]["step"] == own.e + 4, folder)
        trace = own.r["trace"][:own.e + 13]
    else:
        check([r[k] for k in ("batch","initial","gate","bias","arm")] == [b,i,g,d,a], folder)
        check([r[k] for k in ("cue","err","plan","early")] ==
              [base["cue"],base["err"],h(plan),base["early"]], "signals")
        trace = own.r["trace"][:own.e + 10]
        check(steps[0]["step"] == own.e + 1, folder)
        check(h(*trace, *(step["hash"] for step in steps[:3])) == r["prefix_hash"], "shared state")
    check(h(*trace, *(step["hash"] for step in steps)) == r["trace"], "trace")

    v = base["cue"] * .010
    if a == "E" and abs(base["err"]) >= .010:
        v = float(np.clip(v - base["err"] * .25, -.010, .010))
    if a in "CR":
        v = 0.
    check(old or r["delta"] == v, "residual")
    actions = plan[:3].copy()
    actions[:, :3] += d * (.040 / 3) * axis
    commands = [] if old else list(actions)
    need = a in "RB"
    first_action = plan[3:].copy()
    follow = []
    dt_ms = None
    for j, q in enumerate(r["queries"]):
        offset = j + int(not need)
        idx = own.idx + offset
        check(q["key"] == [seed(b, i), idx], (folder, "key"))
        n = own.e + (3 if not offset else 10 + 5 * (offset - 1))
        check(q["step"] == n and n < r["stop"], (folder, "query clock"))
        x, u = query(folder, idx, q["digest"])
        if offset == 0:
            check(h(*x.values()) == r["receiver"], "query input")
            first_action = u[:7].copy()
            dt_ms = 1000 * (own.r["queries"][idx]["seconds"] if old else q["seconds"])
            check(dt_ms > 0 and np.isfinite(dt_ms), "query duration")
        else:
            follow.extend(u[:5])
    check((dt_ms is not None) == need, "unexpected 150 ms query")
    first_action[:4, :3] += v * axis
    commands.extend(first_action)
    commands.extend(follow)
    check(len(steps) <= len(commands) and
          np.array_equal(commands[:len(steps)], [z["action"] for z in steps]), (folder, "actions"))
    check(own.idx + len(r["queries"]) == r["total_calls"], "calls")
    physical_trace(own, steps, dict(r, world=g))
    reachable = not base["early"]
    check(reachable or (a == "C" and not r["queries"] and not r["goal"]), "pre-decision")
    return dict(batch=b, initial=i, gate=g, bias=d, arm=a, source="02" if old else "03",
                eligible=int(reachable), prefix=base["prefix_hash"], obs=base["receiver"],
                edge0=base["pixel0"], edge3=base["pixel3"] if reachable else None,
                cue=base["cue"] if reachable else None, error_m=base["err"] if reachable else None,
                correction=v,
                replan=int(need), query_ms=dt_ms, entry=r["entry"], stop=r["stop"],
                goal_at=r["goal_at"], hit_ms=r["hit_ms"],
                contact=",".join(r["hit"][2]) if r["hit"] else "", reason=r["reason"],
                goal=r["goal"], physical=r["physical"], total_calls=r["total_calls"],
                **{k:r["scores"].get(k) for k in
                   ("drift","angle","released","support","settled","floor","section","margin")})


def case_rows(case):
    b, i, g, d = case
    hashes = load(OUT / "complete.json")["results"]
    old_hashes = load(PRIOR / "complete.json")["results"]
    own = branch(b, i, g or 1)
    _, plan = query(own.path, own.idx-1, own.r["queries"][own.idx-1]["digest"])
    base = load(OUT / tag(*case, "C") / "result.json")
    axis, state = prefix(case, own, plan, base)
    if not base["early"]:
        # R and B must have exactly the same uncorrected plan before adding the pulse.
        plans = []
        for letter in "RB":
            use = source_for(case, letter, base)
            src = previous(case, use) or OUT / tag(*case, use)
            plans.append(load(src / "result.json")["queries"][0]["digest"])
        check(plans[0] == plans[1], ("unmatched replans", case))
    result = {}
    for a in ARMS:
        use = source_for(case, a, base)
        if use != a:
            result[a] = dict(result[use], arm=a, source="same_"+use)
        else:
            result[a] = dict(inspect(case, a, own, plan, base, axis, hashes, old_hashes), state=state)
    return list(result.values())


def main():
    root = load(OUT / "complete.json")
    check(config() == load(OUT / "manifest.json") and
          root["manifest"] == digest(OUT / "manifest.json"), "lock")
    check(root["order"] == digest(OUT / "order.json"), "execution order")
    with ProcessPoolExecutor(max_workers=4) as pool:
        rows = [row for group in pool.map(case_rows, CASES) for row in group]
    check(sum(x["source"] == "02" for x in rows) == 48, "historical count")
    check(sum(x["source"] == "03" for x in rows) == len(root["results"]), "new count")
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
