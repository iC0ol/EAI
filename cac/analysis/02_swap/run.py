"""Run all natural controls first. Single GPU server, four independent simulators."""
import multiprocessing as mp
from multiprocessing.connection import wait
import os
import random
import time
import traceback
from pathlib import Path

import numpy as np

from source import (HERE, OUT, CASES, ARMS, check, pair, name, load, write, digest, preflight)
from experiment import episode
from trial import L, Policy
import trajectory
import scene
import motion
import metrics
import trial


def schedule():
    control = [(*k, "S0") for k in CASES]
    tests = [(*k, a) for k in CASES for a in ARMS if a != "S0"]
    random.Random(20261223).shuffle(tests)
    return control, tests


def config():
    files = [HERE / f for f in ("PLAN.md", "source.py", "experiment.py", "run.py")]
    files += [Path(x.__file__) for x in (scene, motion, trajectory, metrics, trial)]
    files += [L.parent / "policy_worker.py", scene.HERE / "passage.bddl",
              HERE.parent / "01_timing" / "settle.csv"]
    return dict(files={str(f.relative_to(HERE.parents[2])): digest(f) for f in files},
                schedule=[list(t) for group in schedule() for t in group], sources=preflight())


def worker(pipe):
    def policy(x, seed, idx):
        pipe.send(("infer", x, seed, idx))
        return pipe.recv()
    try:
        while (task := pipe.recv()) is not None:
            data = episode(task, policy)
            pipe.send(("done", task, data))
    except BaseException:
        pipe.send(("error", traceback.format_exc()))
    finally:
        pipe.close()


def run(tasks, agent):
    todo = []
    for task in tasks:
        d = OUT / name(*task)
        if (d / "result.json").exists():
            r = load(d / "result.json")
            check(r["steps_sha"] == digest(d / "steps.jsonl.gz"), task)
            check([r[k] for k in ("batch", "initial", "world", "arm")] == list(task), task)
        else:
            todo.append(task)
    if not todo:
        return
    queue = iter(todo)
    ctx = mp.get_context("spawn")
    active, jobs = [], []
    count = len(tasks) - len(todo)
    try:
        for _ in range(min(len(todo), 4)):
            parent, child = ctx.Pipe()
            proc = ctx.Process(target=worker, args=(child,))
            proc.start()
            child.close()
            active.append(parent)
            jobs.append(proc)
            parent.send(next(queue))
        while active:
            for conn in wait(active, timeout=90):
                msg = conn.recv()
                if msg[0] == "infer":
                    check(agent is not None, "unexpected control inference")
                    conn.send(agent(*msg[1:])[0])
                elif msg[0] == "done":
                    count += 1
                    print(time.strftime("%T"), count, "/", len(tasks), name(*msg[1]), *msg[2], flush=True)
                    job = next(queue, None)
                    conn.send(job)
                    if job is None:
                        active.remove(conn)
                else:
                    raise RuntimeError(msg[1])
            check(all(p.exitcode in (None, 0) for p in jobs), "worker failed")
        for p in jobs:
            p.join()
            check(p.exitcode == 0, "simulator exit")
        check(count == len(tasks), "missing branches")
    finally:
        for p in jobs:
            if p.is_alive():
                p.terminate()
            p.join()


def main():
    OUT.mkdir(exist_ok=True)
    control, tests = schedule()
    cfg = config()
    lock = OUT / "manifest.json"
    if not lock.exists():
        write(lock, cfg)
    check(load(lock) == cfg, "archive, code or plan changed")
    run(control, None)
    print(time.strftime("%T"), "24 original controls verified", flush=True)
    if not all((OUT / name(*t) / "result.json").exists() for t in tests):
        os.chdir(L.parent)
        policy = Policy()
        try:
            # Verify the live worker reproduces every saved treatment exactly before testing.
            for b, i, s in CASES:
                a, _ = pair(b, i, s)
                actual, _ = policy(a.x3, *a.r["queries"][a.idx]["key"])
                check(np.array_equal(actual, a.a3), (b, i, s, "model output drift"))
            print(time.strftime("%T"), "24 paired policy outputs reproduced", flush=True)
            write(OUT / "model_check.json", dict(manifest=digest(lock), matched=len(CASES)))
            run(tests, policy)
        finally:
            policy.close()
    check(cfg == config(), "final consistency")
    result = {name(*t): digest(OUT / name(*t) / "result.json") for t in control + tests}
    write(OUT / "complete.json", dict(manifest=digest(lock), results=result))
    print(time.strftime("%T"), len(result), "complete", flush=True)


if __name__ == "__main__":
    main()
