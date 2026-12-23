"""Portable audit of the 144 exported rows. Python standard library only."""
from collections import Counter
import csv
import json
import math
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
INITIALS = tuple(range(36, 42))
WORLDS = (-1, 1)
ARMS = ("S0", "X0", "SS", "SX", "XS", "XX")
CONTRASTS = ("S0-X0", "SS-SX", "XS-XX", "SS-S0", "SS-XS", "SX-XX", "SS-XX")
CASES = [(i, s) for i in INITIALS for s in WORLDS]
SIDE = (.267 / math.hypot(.372, .267), -.372 / math.hypot(.372, .267), 0.)
INTS = ("initial", "world", "cue", "model_view", "entry", "stop", "goal", "physical",
        "total_calls", "new_calls")
ALL = {(b, i, s, a) for b in "JL" for i, s in CASES for a in ARMS}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def parse(rows):
    data = {}
    for raw in rows:
        r = dict(raw)
        for k in INTS:
            r[k] = int(r[k])
        b, i, s, a = key = tuple(r[k] for k in ("batch", "initial", "world", "arm"))
        check(key in ALL and key not in data, key)
        check(r["model_view"] == (s if a[0] == "S" else -s), "model view")
        check(r["cue"] in (-1, 0, 1) and (a[1] != "0" or r["cue"] == 0), "cue")
        check(0 <= r["physical"] <= r["goal"] <= 1, "endpoint")
        check(r["goal"] == bool(r["goal_at"]) == (r["reason"] in ("complete", "post_collision")), key)
        check(bool(r["hit_ms"]) == bool(r["contact"]) == ("collision" in r["reason"]), key)
        r["hit_ms"] = int(r["hit_ms"]) if r["hit_ms"] else None
        end = r["stop"] - r["entry"]
        if r["hit_ms"] is not None:
            check((end - 1)*50 < r["hit_ms"] <= end*50 and not r["physical"], key)
        if r["reason"] == "complete":
            check(r["stop"] == int(r["goal_at"]) + 40, "placement duration")
            check(r["physical"] == int(all(int(r[k]) for k in ("released", "floor", "section", "settled"))
                                       and int(r["support"]) == 10), "physical components")
        expected = max(0, (end - 10 + 4) // 5)
        check(r["total_calls"] == r["entry"] // 5 + 2 + expected, "budget")
        check(r["new_calls"] == (0 if a == "S0" else expected), "live calls")
        for k, n in (("a", 7), ("hand", 3), ("book", 3), ("rot", 9)):
            r[k] = [float(r[k + str(j)]) for j in range(n)]
            check(all(map(math.isfinite, r[k])), k)
        data[key] = r
    check(data.keys() == ALL, "missing branches")
    for (b, i, s, a), r in data.items():
        base = data[b, i, s, a[0] + "0"]
        check(r["entry"] == base["entry"], "timing")
        expected = [v + .01 * r["cue"] * axis for v, axis in zip(base["a"], SIDE)] + base["a"][3:]
        check(math.dist(expected, r["a"]) < 1e-13, "correction")
        if a[1] != "0":
            donor = s if a[1] == "S" else -s
            check(r["cue"] == data[b, i, donor, "SS"]["cue"], "rule view")
    return data


def describe(v):
    if not v:
        return None
    return dict(n=len(v), positive=sum(x > 0 for x in v), median=median(v),
                median_abs=median(map(abs, v)), max_abs=max(map(abs, v)))


def shift(x, y):
    s = x["world"]
    def lateral(k):
        return 1000 * s * sum((a - b) * axis for a, b, axis in zip(x[k], y[k], SIDE))
    # Frobenius distance of two rotation matrices gives 2 sqrt(2) sin(theta/2).
    angle = 2 * math.asin(min(1, math.dist(x["rot"], y["rot"]) / math.sqrt(8)))
    return dict(book_mm=lateral("book"), hand_mm=lateral("hand"),
                book_deg=math.degrees(angle), translate=math.dist(x["a"][:3], y["a"][:3]),
                rotate=math.dist(x["a"][3:6], y["a"][3:6]),
                gripper=abs(x["a"][6] - y["a"][6]))


def case_id(i, s):
    return str(i) + ("R" if s == 1 else "L")


def contrast(rows, pair):
    a, b = pair.split("-")
    output = {}
    for target in ("goal", "physical"):
        delta = {(i, s): rows[i, s, a][target] - rows[i, s, b][target] for i, s in CASES}
        total = sum(delta.values())
        output[target] = dict(wins=[case_id(*k) for k, v in delta.items() if v == 1],
                              losses=[case_id(*k) for k, v in delta.items() if v == -1],
                              net=total, omit_one=[total - sum(delta[i, s] for s in WORLDS)
                                                   for i in INITIALS])
    effects = {}
    for i, s in CASES:
        x, y = rows[i, s, a], rows[i, s, b]
        if all((r["hit_ms"] or math.inf) > 200 for r in [x, y]):
            effects[case_id(i, s)] = shift(x, y)
    output["excluded"] = [case_id(*k) for k in CASES if case_id(*k) not in effects]
    output["motion"] = {k: describe([v[k] for v in effects.values()])
                        for k in next(iter(effects.values()), {})}
    return output


def letter(world, donor):
    if not donor:
        return "0"
    return "S" if world == donor else "X"


def matrix(rows, target, columns, aligned, flipped):
    # Same absolute donor in BOTH worlds. Using the same relative S/X label would leak direction.
    by_init = {}
    for i in INITIALS:
        mat = [[rows[i, s, letter(s, m) + letter(s, c)][target] for m, c in columns]
               for s in WORLDS]
        u = max(sum(column) for column in zip(*mat))
        v = sum(map(max, mat))
        d, f = [sum(rows[i, s, arm][target] for s in WORLDS) for arm in (aligned, flipped)]
        by_init[str(i)] = dict(rows=mat, D=d, F=f, U=u, V=v)
    result = {k: sum(x[k] for x in by_init.values()) for k in ("D", "F", "U", "V")}
    result["omit_one_D_minus_U"] = [result["D"] - result["U"] - x["D"] + x["U"]
                                    for x in by_init.values()]
    return dict(**result, columns=columns, by_initial=by_init)


def batch(rows):
    arms = {}
    for a in ARMS:
        group = [rows[i, s, a] for i, s in CASES]
        counts = {k: sum(x[k] for x in group) for k in
                  ("goal", "physical", "total_calls", "new_calls")}
        counts["early_hits"] = sum(0 < (x["hit_ms"] or 0) <= 500 for x in group)
        counts["reasons"] = dict(Counter(x["reason"] for x in group))
        counts["not_placed"] = [case_id(i, s) for i, s in CASES
                                if rows[i, s, a]["goal"] > rows[i, s, a]["physical"]]
        arms[a] = counts
    menus = dict(model=([(-1, 0), (1, 0)], "S0", "X0"),
                 coupled=([(-1, -1), (1, 1)], "SS", "XX"),
                 crossed=([(m, c) for m in WORLDS for c in WORLDS], "SS", "XX"))
    limits = {target: {k: matrix(rows, target, *args) for k, args in menus.items()}
              for target in ("goal", "physical")}
    return dict(arms=arms, contrasts={p: contrast(rows, p) for p in CONTRASTS}, limits=limits,
                cue_matches=sum(rows[i, s, "SS"]["cue"] == s for i, s in CASES))


def summarize(data):
    return {b: batch({(i, s, a): data[b, i, s, a] for i, s in CASES for a in ARMS}) for b in "JL"}


def read_csv():
    with (HERE / "runs.csv").open(newline="") as f:
        return list(csv.DictReader(f))


if __name__ == "__main__":
    print(json.dumps(summarize(parse(read_csv())), indent=2, allow_nan=False))
