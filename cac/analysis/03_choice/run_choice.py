"""Two passes. Log C at every prefix, then run only distinct, nonarchived cells."""
import multiprocessing as mp
from multiprocessing.connection import wait
import os
import random
import time
import traceback

import numpy as np

from source import (check, load, write, digest, pair, preflight, HERE as OLD, OUT as PRIOR)
from choice import HERE, OUT, ARMS, CASES, tag, previous, episode, source_for
from trial import Policy, L


def config():
    check(digest(HERE / "PLAN.md") == (HERE / "PLAN.sha256").read_text().split()[0], "study")
    for manifest in ("SHA256SUMS", "LOCAL.sha256"):
        for line in (OLD / manifest).read_text().splitlines():
            code, relative = line.split()
            check(code == digest(OLD / relative), relative)
    cfg = load(PRIOR / "manifest.json")
    check(preflight() == cfg["sources"], "prior data")
    for path, code in cfg["files"].items():
        check(digest(HERE.parents[2] / path) == code, path)
    return dict(files={f:digest(HERE / f) for f in ("PLAN.md","choice.py","run_choice.py")},
                prior=digest(PRIOR / "complete.json"), order=20261223,
                cases=[list(case) for case in CASES], arms=ARMS)


def todo():
    tests = []
    for case in CASES:
        ref = load(OUT / tag(*case, "C") / "result.json")
        for a in ARMS[1:]:
            if not previous(case, a) and source_for(case, a, ref) == a:
                tests.append((*case, a))
    random.Random(20261224).shuffle(tests)
    return tests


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
        d = OUT / tag(*task)
        if (d / "result.json").exists():
            r = load(d / "result.json")
            check(r["steps_sha"] == digest(d / "steps.jsonl.gz"), task)
            check([r[k] for k in ("batch", "initial", "gate", "bias", "arm")] == list(task), task)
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
                    conn.send(agent(*msg[1:]))
                elif msg[0] == "done":
                    count += 1
                    print(time.strftime("%T"), count, "/", len(tasks), tag(*msg[1]), *msg[2], flush=True)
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
    cfg = config()
    lock = OUT / "manifest.json"
    if not lock.exists():
        write(lock, cfg)
    check(load(lock) == cfg, "changed sources")
    cases = [(*case, "C") for case in CASES]
    random.Random(cfg["order"]).shuffle(cases)
    if (OUT / "complete.json").exists():
        print("already complete")
        return
    os.chdir(L.parent)
    agent = Policy()
    try:
        for b in "JL":
            own, _ = pair(b, 39, 1)
            u, _ = agent(own.x3, *own.r["queries"][own.idx]["key"])
            check(np.array_equal(u, own.a3), "reference output")
        print(time.strftime("%T"), "model verified", flush=True)
        run(cases, agent)
        more = todo()
        write(OUT / "order.json", dict(first=cases, next=more))
        print(time.strftime("%T"), "distinct new interventions", len(more), flush=True)
        run(more, agent)
    finally:
        agent.close()
    check(config() == cfg, "changed inputs")
    outputs = {tag(*t): digest(OUT/tag(*t)/"result.json") for t in cases+more}
    write(OUT / "complete.json", dict(results=outputs, manifest=digest(lock),
                                      order=digest(OUT / "order.json")))
    print(time.strftime("%T"), len(outputs), "complete", flush=True)


if __name__ == "__main__":
    main()
