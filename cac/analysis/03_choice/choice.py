"""Paired interventions at 150 ms. No policy call in C, P or E."""
from pathlib import Path
import gzip
import json
import math
from unittest.mock import patch

import numpy as np

import scene
from scene import C, HALF, SIDE, locate
from trajectory import HOME_CENTER, Ramp
from motion import observed, pixel
from metrics import assess
from trial import inputs, h
from experiment import signature, match
from source import (OUT as PRIOR, VIEWS, check, name as old_name, branch, digest,
                    load, query, seed, write)

HERE = Path(__file__).resolve().parent
OUT = HERE / "local"
SIGNS = (-1, 0, 1)
CASES = [(b, i, g, d) for b in "JL" for i in range(36, 42) for g in SIGNS for d in SIGNS]
ARMS = "CRPBE"


def tag(b, i, g, d, a):
    return f"{b}{i}_g{g:+d}_d{d:+d}_{a}"


def previous(case, arm):
    b, i, g, d = case
    if not d and g and arm in "RB":
        return PRIOR / old_name(b, i, g, {"R": "S0", "B": "SS"}[arm])


def control_for(a, cue, err):
    z = err if abs(err) >= .010 else 0.
    if a == "E":
        return max(-.010, min(.010, .010 * cue - z / 4))
    return .010 * cue if a in "PB" else 0.


def select(cue, err):
    z = err if abs(err) >= .010 else 0.
    if cue == 0:
        return "R" if z else "C"
    return "C" if cue * z > 0 else "P"


def source_for(case, a, base):
    # Alias only if the plan, subsequent keys, and correction are exactly the same.
    if base["early"]:
        return "C"
    amount = control_for(a, base["cue"], base["err"])
    if not amount:
        return "R" if a in "RB" else "C"
    if a == "E" and amount == .010 * base["cue"]:
        return "P"
    return a


def perturbed(u, delta):
    if not delta:
        return u
    v = u.copy()
    v[:3] += delta * SIDE
    check(np.max(np.abs(v[:3])) < 1, "translation clipping")
    return v


def episode(task, policy):
    b, i, g, d, a = task
    check(task[:4] in CASES and a in ARMS and not previous(task[:4], a), "development only")
    own = branch(b, i, g or 1)
    folder = OUT / tag(*task)
    folder.mkdir(exist_ok=True)
    C[:] = HOME_CENTER

    def single(index):
        check(i == index, "reset")
        return np.array(own.c["initial"])

    with patch.object(scene, "raw_state", single):
        env, _ = scene.make(i, .210)
    try:
        with gzip.open(folder / "steps.jsonl.gz", "wt", compresslevel=2) as log:
            result = simulate(env, task, own, policy, folder, log)
    finally:
        C[:] = HOME_CENTER
        env.close()
    result["steps_sha"] = digest(folder / "steps.jsonl.gz")
    write(folder / "result.json", result)
    return result["reason"], result["physical"], len(result["queries"])


def simulate(env, task, own, policy, folder, log):
    b, i, g, d, arm = task
    sim = env.sim
    entry = own.e
    w = Ramp(sim, g)
    check(np.array_equal(sim.get_state().flatten(), own.c["initial"]), "reset mismatch")
    check(w.groups == own.c["roles"] and w.names == own.c["names"], "scene mismatch")
    first_q = own.r["queries"][own.idx-1]
    x0, plan = query(own.path, own.idx-1, first_q["digest"])
    trace = []
    held = None
    obs = None

    def advance(n, u):
        nonlocal held, obs
        t = sim.data.time
        w.number = n
        check(abs(t - (n + 9)*.05) < 1.e-7, "clock")
        obs, _, goal, info = env.step(u.tolist())
        ticks = w.finish(t)
        check(not info["cost"] and np.isfinite(sim.data.qpos).all()
              and np.isfinite(sim.data.qvel).all(), "physics")
        check(np.allclose(env.env.robots[0].controller.action_scale, 2.), "controller")
        if w.seen and held is None:
            held = len(w.grip) == 2
        sig = signature(env, obs, u)
        trace.append(sig)
        if n <= entry or (not d and g and n <= entry + 3):
            old = own.lines[n + 9]
            check(old["hash"] == sig and old["done"] == bool(goal), (task, n, "replay"))
        item = dict(step=n, action=u.tolist(), goal=bool(goal), ticks=ticks, hash=sig,
                    cost=False, gap=float(abs(np.diff(obs["robot0_gripper_qpos"])[0])))
        if n > entry:
            log.write(json.dumps(item, allow_nan=False) + "\n")
        return item

    for line in own.lines[:entry + 10]:
        n = line["step"]
        item = advance(n, np.asarray(line["a"]))
        check(not w.hit and not w.bypass and not item["goal"], "grasp")
    check(n == entry and not w.seen, "entry")
    rob = env.env.robots[0]
    data = sim.data
    check(h(sim.get_state().flatten(), data.ctrl, data.qacc_warmstart, rob.controller.goal_pos,
            rob.controller.goal_ori, rob.gripper.current_action, sim.model.body_pos,
            sim.model.body_quat, *trace) == own.r["prefix"], "start")
    obs = locate(env, .210)
    w.begin = entry
    match(inputs(obs, env.language_instruction), x0)
    reason = None
    for u in plan[:3]:
        n += 1
        item = advance(n, perturbed(u, d * (.040 / 3)))
        if w.hit or w.bypass or item["goal"]:
            reason = "collision" if w.hit else "bypass" if w.bypass else "invalid_route"
            break
    x = inputs(obs, env.language_instruction)
    before, now = x0[VIEWS[0]], x[VIEWS[0]]
    err = float((x["observation/state"][:3] - x0["observation/state"][:3]
                 - plan[:3, :3].sum(axis=0)) @ SIDE)
    cue = observed(before, now)
    if not d and g:
        match(x, own.x3)
    meta = dict(batch=b, initial=i, gate=g, bias=d, arm=arm, entry=entry, early=int(bool(reason)),
                prefix_hash=h(*trace), receiver=h(*x.values()), cue=cue, err=err,
                pixel0=pixel(before), pixel3=pixel(now), plan=h(plan), queries=[])
    if arm == "C":
        np.savez(folder / "obs.npz", **x)
    else:
        ref = load(OUT / tag(b, i, g, d, "C") / "result.json")
        check(all(meta[k] == ref[k] for k in ("prefix_hash", "receiver", "cue", "err", "plan")),
              (task, "prefix mismatch"))
    delta = control_for(arm, cue, err)
    meta["delta"] = delta

    def ask(x, idx):
        key = seed(b, i)
        chunk, dt = policy(x, key, idx)
        check(chunk.shape == (10, 7) and np.isfinite(chunk).all() and math.isfinite(dt), "model")
        np.savez(folder / f"q{idx:03d}.npz", **x, actions=chunk)
        meta["queries"].append(dict(key=[key, idx], step=n, digest=h(*x.values(), chunk), seconds=dt))
        return chunk

    if not reason:
        basis = ask(x, own.idx)[:7] if arm in "RB" else plan[3:]
        active = [perturbed(u, delta if j < 4 else 0) for j, u in enumerate(basis)]
    idx = own.idx + 1   # reserve the query key even when continuing
    goal_at = None
    tail = []
    while not reason:
        if goal_at is None and (n >= 400 or (not active and idx >= 80)):
            reason = "timeout"
            break
        if not active:
            check(n >= entry + 10 and (n-entry) % 5 == 0, "clock")
            active = list(ask(inputs(obs, env.language_instruction), idx)[:5])
            idx += 1
        n += 1
        item = advance(n, active.pop(0))
        if goal_at is not None:
            tail.append(item)
            if w.hit or len(tail) == 40:
                reason = "post_collision" if w.hit else "complete"
        elif w.hit:
            reason = "collision"
        elif w.bypass:
            reason = "bypass"
        elif item["goal"]:
            if held and w.crossed and w.box()[0][:, 0].min() > HALF:
                goal_at = n
            else:
                reason = "invalid_route"
    scores = assess(own.c, tail, 40) if tail else {}
    ms = (w.first[0]-entry-1)*50 + w.first[1]*2 if w.first else None
    return dict(**meta, goal_at=goal_at, goal=int(goal_at is not None), scores=scores,
                physical=scores.get("physical", 0), stop=n, reason=reason, hit=w.first, hit_ms=ms,
                trace=h(*trace), total_calls=own.idx + len(meta["queries"]))
