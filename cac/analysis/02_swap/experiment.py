"""One 2 x 3 cell. Swap observations at a single query, never world states."""
import gzip
import json
from unittest.mock import patch

import numpy as np

import scene
from scene import HALF, C, locate
from trajectory import HOME_CENTER, Ramp
from motion import command, observed
from trial import inputs, h
from metrics import assess, read
from source import (ARMS, OUT, FIELDS, VIEWS, check, name, pair, prior, query,
                    tail_path, seed, digest, write)


def signature(e, obs, action):
    d = e.sim.data
    b = e.env.robots[0]
    return h(d.qpos, d.qvel, d.ctrl, d.qacc_warmstart, b.controller.goal_pos,
             b.controller.goal_ori, b.gripper.current_action, obs["agentview_image"],
             obs["robot0_eye_in_hand_image"], np.asarray(action))


def match(x, saved):
    check(tuple(x) == FIELDS and all(np.array_equal(x[k], saved[k]) for k in x), "input drift")


def episode(task, policy):
    b, i, s, arm = task
    check(arm in ARMS, "arm")
    own, other = pair(b, i, s)
    path = OUT / name(*task)
    path.mkdir(exist_ok=True)
    C[:] = HOME_CENTER

    def saved_state(index):
        check(index == i, "wrong initial")
        return np.array(own.c["initial"])

    # Reconstruct from a single episode. scene.raw_state would load a pooled archive.
    with patch.object(scene, "raw_state", saved_state):
        env, _ = scene.make(i, .210)
    try:
        with gzip.open(path / "steps.jsonl.gz", "wt", compresslevel=2) as f:
            result = roll(env, task, own, other, path, f, policy)
    finally:
        C[:] = HOME_CENTER
        env.close()
    result["steps_sha"] = digest(path / "steps.jsonl.gz")
    write(path / "result.json", result)
    return result["reason"], result["physical"], result["new_calls"]


def roll(env, task, own, other, path, log, policy):
    b, i, s, arm = task
    same = arm == "S0"
    sim = env.sim
    w = Ramp(sim, s)
    entry = own.e
    check(w.groups == own.c["roles"] and w.names == own.c["names"], "geometry")
    check(np.array_equal(sim.get_state().flatten(), own.c["initial"]), "reset")
    held_in = None
    pose = None
    first = None
    trace = []
    obs = None

    def advance(n, action):
        nonlocal obs, held_in, pose
        w.number = n
        t = sim.data.time
        check(abs(t - (n + 9) * .05) < 1.e-7, "clock")
        obs, _, goal, info = env.step(action.tolist())
        check(np.allclose(env.env.robots[0].controller.action_scale, 2.), "action scale")
        ticks = w.finish(t)
        check(not info["cost"] and np.isfinite(sim.data.qpos).all()
              and np.isfinite(sim.data.qvel).all(), "simulator")
        if w.seen and held_in is None:
            held_in = len(w.grip) == 2
        sig = signature(env, obs, action)
        trace.append(sig)
        if n == entry + 4:
            _, book, rot = w.box()
            pose = dict(book=book.tolist(), rot=rot.tolist(), hand=obs["robot0_eef_pos"].tolist())
        if n <= entry + 3 or (same and n <= own.r["step"]):
            old = own.lines[n + 9]
            check(sig == old["hash"] and bool(goal) == old["done"] and w.grip == old["pads"]
                  and json.loads(json.dumps(ticks)) == old["ticks"], (task, n, "replay"))
        item = dict(step=n, action=action.tolist(), ticks=ticks, goal=bool(goal), hash=sig,
                    cost=bool(info["cost"]), gap=float(abs(np.diff(obs["robot0_gripper_qpos"])[0])))
        if n > entry + 3:
            log.write(json.dumps(item, allow_nan=False) + "\n")
        return item

    for step in own.lines[:entry + 13]:
        n = step["step"]
        item = advance(n, np.array(step["a"]))
        check(not (w.hit or w.bypass or item["goal"]), "invalid prefix")
        if n == entry:
            rob = env.env.robots[0]
            d = sim.data
            prefix = h(sim.get_state().flatten(), d.ctrl, d.qacc_warmstart, rob.controller.goal_pos,
                       rob.controller.goal_ori, rob.gripper.current_action,
                       sim.model.body_pos, sim.model.body_quat, *trace)
            check(prefix == own.r["prefix"] and not w.seen, "grasp")
            obs = locate(env, .210)
            w.begin = n
            first = inputs(obs, env.language_instruction)
            match(first, own.x0)
    check(n == entry + 3, "intervention time")
    actual = inputs(obs, env.language_instruction)
    match(actual, own.x3)
    # Give each consumer its assigned view. State, prompt and key always belong to the receiver.
    provider = own if arm[0] == "S" else other
    x = dict(actual)
    for view in VIEWS:
        x[view] = provider.x3[view] if arm[0] == "X" else actual[view]
    match(x, provider.x3)
    cue = 0
    if arm[1] != "0":
        image = (actual if arm[1] == "S" else other.x3)[VIEWS[0]]
        cue = observed(first[VIEWS[0]], image)
    idx = own.idx
    a = provider.a3
    check(h(*x.values(), a) == provider.r["queries"][idx]["digest"], "paired cache")
    key = seed(b, i)
    active = [command(u, j, 3, 2 * cue) for j, u in enumerate(a[:7], start=4)]
    queries = [dict(step=n, key=[key, idx], digest=h(*x.values(), a), source="paired")]
    np.savez(path / f"q{idx:03d}.npz", **x, actions=a)
    idx += 1
    reason = None
    goal_at = None
    tail = []
    live = 0
    old_meta, old_tail = (read(tail_path(b, i, s)) if same and own.r["reason"] == "success"
                          else (None, None))
    while reason is None:
        if goal_at is None and (n >= 400 or (not active and idx >= 80)):
            reason = "timeout"
            break
        if not active:
            check(n >= entry + 10 and (n - entry) % 5 == 0, "query clock")
            x = inputs(obs, env.language_instruction)
            if same:
                if goal_at is None:
                    folder = own.path
                    q = own.r["queries"][idx]
                    check(n == q["step"], "archived query")
                else:
                    folder = tail_path(b, i, s)
                    q = old_meta["queries"][idx - len(own.r["queries"])]
                    check(q["j"] == len(tail), "tail query")
                check(q["key"] == [key, idx], "sampling key")
                old_x, a = query(folder, idx, q["digest"])
                match(x, old_x)
            else:
                a = policy(x, key, idx)
                live += 1
            check(a.shape == (10, 7) and np.isfinite(a).all(), "output")
            np.savez(path / f"q{idx:03d}.npz", **x, actions=a)
            queries.append(dict(step=n, key=[key, idx], digest=h(*x.values(), a),
                                source="verified" if same else "live"))
            idx += 1
            active = list(a[:5])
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
            if held_in and w.crossed and w.box()[0][:, 0].min() > HALF:
                goal_at = n
            else:
                reason = "invalid_route"
    scores = assess(own.c, tail, 40) if tail else {}
    physical = scores.get("physical", 0)
    if same:
        check((goal_at or n) == own.r["step"] and (goal_at is not None) ==
              (own.r["reason"] == "success"), "control endpoint")
        check(physical == prior(b, i, s), "control placement")
        check(json.loads(json.dumps(w.first)) == own.r["hit"], "control contact")
        if goal_at is not None:
            projected = [{k: line[k] for k in old_tail[0]} for line in tail]
            check(json.loads(json.dumps(projected)) == old_tail, "tail mismatch")
    hit_ms = ((w.first[0] - entry - 1) * 50 + w.first[1] * 2) if w.first else None
    return dict(batch=b, initial=i, world=s, arm=arm, entry=entry, cue=cue,
                model_view=s if arm[0] == "S" else -s, prefix_hash=h(*trace[:entry + 13]),
                receiver=h(*actual.values()), provider=h(*(provider.x3[k] for k in FIELDS)),
                base=h(provider.a3), pose=pose, queries=queries, new_calls=live, total_calls=idx,
                goal_at=goal_at, goal=int(goal_at is not None), physical=physical, scores=scores,
                reason=reason, hit=w.first, hit_ms=hit_ms, stop=n, trace=h(*trace))
