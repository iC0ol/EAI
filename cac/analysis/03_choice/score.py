"""Portable, paired reanalysis of stage 03. Standard library only."""
from collections import Counter
import csv
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
INITS = tuple(range(36, 42))
S = (-1, 0, 1)
ARMS = "CRPBE"
MENU = "CRP"
NAMES = ("quiet", "gate", "self", "aligned", "opposed")
CASES = [(i, g, d) for i in INITS for g in S for d in S]
INTS = ("initial", "gate", "bias", "eligible", "replan", "entry", "stop", "goal", "physical",
        "total_calls")
PAIRS = ["R-C", "P-C", "P-R", "B-R", "B-P", "E-P", "E-R", "E-C", "B-E", "T-C", "T-R",
         "T-P", "T-B", "T-E"]


def check(condition, note):
    if not condition:
        raise ValueError(note)


def group(g, d):
    if not g:
        return "self" if d else "quiet"
    return "gate" if not d else "aligned" if d == g else "opposed"


def code(key):
    i, g, d = key
    return f"{i}/g{g:+d}/d{d:+d}"


def decision(ref):
    if not ref["eligible"]:
        return "C"
    if not ref["cue"]:
        return "C" if abs(ref["error_m"]) < .010 else "R"
    return "C" if ref["cue"] * ref["error_m"] >= .010 else "P"


def read_csv():
    with (HERE / "runs.csv").open(newline="") as f:
        return list(csv.DictReader(f))


def parse(raw):
    data = {b: {k: {} for k in CASES} for b in "JL"}
    for item in raw:
        r = dict(item)
        for k in INTS:
            r[k] = int(r[k])
        b, a = r["batch"], r["arm"]
        key = (r["initial"], r["gate"], r["bias"])
        check(b in data and key in data[b] and a in tuple(ARMS) and a not in data[b][key], "key")
        check(r["eligible"] in (0, 1) and 0 <= r["physical"] <= r["goal"] <= r["eligible"], key)
        check(bool(r["goal"]) == bool(r["goal_at"]) == (r["reason"] in ("complete", "post_collision")), key)
        check(bool(r["contact"]) == bool(r["hit_ms"]) == ("collision" in r["reason"]), key)
        r["correction"] = float(r["correction"])
        r["hit_ms"] = int(r["hit_ms"]) if r["hit_ms"] else None
        r["query_ms"] = float(r["query_ms"]) if r["query_ms"] else None
        n = r["stop"] - r["entry"]
        if r["hit_ms"]:
            check((n-1)*50 < r["hit_ms"] <= n*50 and not r["physical"], "collision")
        check(r["eligible"] == int(n > 3), "timing")
        if r["goal"]:
            check(r["stop"] == int(r["goal_at"]) + 40, "tail")
            check(r["physical"] == int(all(int(r[k]) for k in ("released","floor","section","settled"))
                                       and int(r["support"]) == 10), "placement")
        if r["eligible"]:
            r["cue"] = int(r["cue"])
            r["error_m"] = float(r["error_m"])
            check(math.isfinite(r["error_m"]), "nonfinite signal")
            p = float(r["edge3"]) - float(r["edge0"])
            check(r["cue"] == int(p >= 1) - int(p <= -1), "cue")
            z = r["error_m"] if abs(r["error_m"]) >= .010 else 0
            v = r["cue"] * .010
            if a == "E":
                v = max(-.01, min(.01, v-z/4))
            check(r["correction"] == (v if a in "PBE" else 0), "correction")
            r["observed"] = group(r["cue"], int(z > 0) - int(z < 0))
        else:
            check(not any(r[k] for k in ("edge3","error_m","cue","correction","physical")), "censoring")
            r["observed"] = "early"
        check(r["replan"] == int(a in "RB" and r["eligible"]), "query decision")
        check(bool(r["query_ms"]) == bool(r["replan"]) and
              (not r["query_ms"] or 0 < r["query_ms"] < math.inf), "duration")
        check(r["total_calls"] == r["entry"]//5 + 1 + r["replan"] + max(0,(n-6)//5), "budget")
        archive = not key[2] and key[1] != 0 and a in "RB"
        check((r["source"] == "02") == bool(archive), "archive")
        data[b][key][a] = r

    for key in CASES:
        fingerprints = set()
        for b in "JL":
            cells = data[b][key]
            check(set(cells) == set(ARMS), ("incomplete", b, key))
            for a, v in cells.items():
                fingerprints.add(tuple(v[k] for k in ("prefix","obs","state","eligible","cue","error_m","entry")))
                source = v["source"]
                if source.startswith("same_"):
                    ref = source[5:]
                    check(ref in cells and ref != a and not cells[ref]["source"].startswith("same_"), "alias")
                    check(all(v[k] == cells[ref][k] for k in v if k not in ("arm","source")), "alias data")
                else:
                    check(source in ("02","03"), "source")
            cells["T"] = cells[decision(cells["C"])]
        check(len(fingerprints) == 1, ("prefix mismatch", key))
    return data


def tally(cells, keys, a):
    rows = [cells[k][a] for k in keys]
    return dict(n=len(keys), goal=sum(x["goal"] for x in rows),
                physical=sum(x["physical"] for x in rows),
                post_fail=sum(x["goal"] - x["physical"] for x in rows),
                hit500=sum(0 < (x["hit_ms"] or 0) <= 500 for x in rows),
                query=sum(x["replan"] for x in rows),
                calls=sum(x["total_calls"] for x in rows),
                changed=sum(x["correction"] != 0 for x in rows))


def delta(cells, keys, a, b, target="physical"):
    return {k: cells[k][a][target] - cells[k][b][target] for k in keys}


def paired(cells, keys, a, b):
    v = delta(cells, keys, a, b)
    total = sum(v.values())
    return dict(net=total, wins=[code(k) for k in keys if v[k] == 1],
                losses=[code(k) for k in keys if v[k] == -1],
                omit=[total - sum(x for k, x in v.items() if k[0] == i) for i in INITS],
                goal_net=sum(delta(cells, keys, a, b, "goal").values()))


def frontier(cells, keys, menu):
    free = sum(any(cells[k][a]["physical"] and not cells[k][a]["replan"] for a in menu) for k in keys)
    full = sum(any(cells[k][a]["physical"] for a in menu) for k in keys)
    return dict(free=free, best=full, min_queries=full-free,
                scores=[min(free + q, full) for q in range(1 + sum(cells[k]["C"]["eligible"] for k in keys))])


def report_group(cells, keys):
    counts = {a:tally(cells, keys, a) for a in ARMS+"T"}
    return dict(arms=counts, eligible=sum(cells[k]["C"]["eligible"] for k in keys),
                solo={a:[code(k) for k in keys if [u for u in MENU if cells[k][u]["physical"]] == [a]]
                      for a in MENU},
                none=[code(k) for k in keys if not any(cells[k][a]["physical"] for a in MENU)],
                interaction=counts["B"]["physical"] - counts["P"]["physical"]
                            - counts["R"]["physical"] + counts["C"]["physical"],
                oracle={m:frontier(cells, keys, m) for m in (MENU, ARMS)},
                contrasts={pair:paired(cells, keys, *pair.split("-")) for pair in PAIRS})


def pool(cells, label):
    return [k for k in CASES if label == "all" or group(*k[1:]) == label]


def batch(cells):
    out = {g:report_group(cells, pool(cells, g)) for g in ("all", *NAMES)}
    out["observed"] = {label:{a:tally(cells,[k for k in CASES if cells[k]["C"]["observed"] == label],a)
                             for a in ARMS+"T"} for label in NAMES}
    out["by_direction"] = {f"g{g:+d}/d{d:+d}": {a:tally(cells,[(i,g,d) for i in INITS],a)
                           for a in ARMS+"T"} for g in S for d in S}
    out["by_initial"] = {str(i): {a:tally(cells, [k for k in CASES if k[0] == i],a)
                           for a in ARMS+"T"} for i in INITS}
    out["early"] = {code(k):cells[k]["C"]["hit_ms"] for k in CASES if not cells[k]["C"]["eligible"]}
    reached = [k for k in CASES if cells[k]["C"]["eligible"]]
    out["signal"] = dict(n=len(reached), gate=sum(cells[k]["C"]["cue"] == k[1] for k in reached),
                         bias=sum((int(cells[k]["C"]["error_m"] >= .010) -
                                   int(cells[k]["C"]["error_m"] <= -.010)) == k[2] for k in reached))
    return out


def summarize(data):
    result = {b:batch(data[b]) for b in "JL"}
    result["stable"] = {}
    for label in NAMES:
        result["stable"][label] = [a for a in MENU if all(
            min(paired(data[b],pool(data[b],label),a,other)["omit"]) > 0
            and sum(delta(data[b],pool(data[b],label),a,other).values()) > 0
            for other in MENU if other != a for b in "JL")]
    result["repeated_unique"] = {}
    for a in MENU:
        result["repeated_unique"][a] = [
            dict(case=code(k), covered={b:[v for v in "BE" if data[b][k][v]["physical"]] for b in "JL"})
            for k in CASES if all([v for v in MENU if data[b][k][v]["physical"]] == [a] for b in "JL")]
    result["five_unique"] = {
        b: {a: [code(k) for k in CASES if [v for v in ARMS if data[b][k][v]["physical"]] == [a]]
            for a in ARMS} for b in "JL"}
    result["both_keys_five_unique"] = {
        a: sorted(set(result["five_unique"]["J"][a]) & set(result["five_unique"]["L"][a]))
        for a in ARMS}
    result["both_keys_replan_helped_or_hurt_after_pulse"] = {
        label: [code(k) for k in CASES if all(
            data[b][k]["B"]["physical"] - data[b][k]["P"]["physical"] == sign for b in "JL")]
        for label, sign in [("helped", 1), ("hurt", -1)]}
    result["sources"] = dict(Counter(data[b][k][a]["source"] for b in "JL" for k in CASES for a in ARMS))
    return result


if __name__ == "__main__":
    print(json.dumps(summarize(parse(read_csv())), indent=1, allow_nan=False))
