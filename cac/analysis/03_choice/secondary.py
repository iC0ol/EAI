"""Exploratory checks announced in SECONDARY.md. No simulation or model fitting."""
from collections import Counter
import json
import math
from statistics import median

from score import CASES, INITS, MENU, ARMS, NAMES, parse, read_csv, code


def delay(cells):
    result = {}
    for source in ("02", "03"):
        cases = [k for k in CASES if cells[k]["R"]["source"] == source and cells[k]["R"]["replan"]]
        times = [cells[k]["R"]["query_ms"] for k in cases]
        rows = {}
        for k in cases:
            c, r = cells[k]["C"], cells[k]["R"]
            if not c["hit_ms"] or not r["physical"]:
                continue
            margin = c["hit_ms"] - 150
            boundary = 50 * math.ceil(r["query_ms"] / 50)
            rows[code(k)] = dict(left_ms=margin, model_ms=r["query_ms"],
                                 too_late=margin <= r["query_ms"], by_boundary=margin <= boundary)
        result[source] = dict(queries=len(times), median_ms=median(times) if times else None,
                              opportunities=len(rows), details=rows,
                              too_late=sum(x["too_late"] for x in rows.values()),
                              by_boundary=sum(x["by_boundary"] for x in rows.values()))
    return result


def table(data, menu):
    order = [a for a in "CPERB" if a in menu]
    rules = {}
    for omit in INITS:
        rules[str(omit)] = {}
        for label in ("fixed", *NAMES):
            train = [k for k in CASES if k[0] != omit and data["J"][k]["C"]["eligible"]
                     and (label == "fixed" or data["J"][k]["C"]["observed"] == label)]
            # Stable tie order chooses the cheapest action; an empty training set gives C.
            rules[str(omit)][label] = max(order, key=lambda a: sum(
                data["J"][k][a]["physical"] for k in train))
    result = dict(folds=rules)
    for b in "JL":
        cells = data[b]
        result[b] = {}
        for mode in ("fixed", "grouped"):
            selected = {}
            for k in CASES:
                label = cells[k]["C"]["observed"]
                a = "C" if label == "early" else rules[str(k[0])]["fixed" if mode == "fixed" else label]
                selected[k] = cells[k][a]
            result[b][mode] = dict(physical=sum(r["physical"] for r in selected.values()),
                                   goal=sum(r["goal"] for r in selected.values()),
                                   queries=sum(r["replan"] for r in selected.values()),
                                   calls=sum(r["total_calls"] for r in selected.values()),
                                   choices=dict(Counter(r["arm"] for r in selected.values() if r["eligible"])))
        result[b]["difference"] = result[b]["grouped"]["physical"] - result[b]["fixed"]["physical"]
    return result


def common_limit(data, menu):
    both, separate = 0, 0
    conflict = []
    for k in CASES:
        j, l = [{a for a in menu if data[b][k][a]["physical"]} for b in "JL"]
        separate += int(bool(j)) + int(bool(l))
        both += max(int(a in j) + int(a in l) for a in menu)
        if j and l and not j & l:
            conflict.append(code(k))
    assert separate - both == len(conflict)
    return dict(shared=both, separate=separate, conflicts=conflict)


def secondary(data):
    return dict(delay={b:delay(data[b]) for b in "JL"},
                selection={m:table(data, m) for m in (MENU, ARMS)},
                matched={m:common_limit(data, m) for m in (MENU, ARMS)})


if __name__ == "__main__":
    print(json.dumps(secondary(parse(read_csv())), indent=2, allow_nan=False))
