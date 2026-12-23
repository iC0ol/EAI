"""Exploratory diagnostic. Reverse only the moving gate at fixed tracking disturbance."""
import json
from score import CASES, INITS, check, parse, read_csv


def evaluate(cells, menu, target):
    cases = []
    excluded = []
    for i in INITS:
        for d in (-1, 1):
            # Same direction as the prefix displacement, then opposite direction.
            x, y = (cells[i, g, d] for g in (d, -d))
            u, v = x["C"], y["C"]
            label = f"{i}/d{d:+d}"
            if not (u["eligible"] and v["eligible"]):
                excluded.append(label)
                continue
            check(u["error_m"] == v["error_m"] and u["state"] == v["state"], "proprioception")
            check(u["cue"] == -v["cue"] != 0 and u["edge0"] == v["edge0"] and
                  float(u["edge3"]) + float(v["edge3"]) == 2*float(u["edge0"]), "edge magnitude")
            left, right = ["".join(a for a in menu if case[a][target]) for case in (x,y)]
            shared = max(x[a][target] + y[a][target] for a in menu)
            free = int(bool(left)) + int(bool(right))
            check(free - shared == int(bool(left and right) and not set(left) & set(right)), "bound")
            cases.append(dict(case=label, aligned=left, opposed=right, common=shared, free=free,
                              strict=free > shared))
    deficits = [r["case"] for r in cases if r["strict"]]
    return dict(n=len(cases), excluded=excluded, common=sum(r["common"] for r in cases),
                free=sum(r["free"] for r in cases), strict=deficits,
                omit_one=[sum(not s.startswith(str(i)+"/") for s in deficits) for i in INITS],
                cases=cases)


def matched(data):
    return {b:{target:{m:evaluate(data[b], m, target) for m in ("CP", "CRP", "CRPB", "CRPBE")}
               for target in ("goal", "physical")} for b in "JL"}


if __name__ == "__main__":
    print(json.dumps(matched(parse(read_csv())), indent=1))
