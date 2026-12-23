"""Post hoc bounds. Only the six already measured treatments and old summary rows."""
import csv
import json

from summarize import HERE, INITIALS, WORLDS, CASES, parse, read_csv, check, case_id, letter


def review(data):
    with (HERE.parent / "01_timing" / "settle.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    previous = {("JL"[int(x["key"])-1], int(x["i"]), int(x["s"])): x for x in rows}
    check(len(rows) == len(previous) == 24, "previous cohort")
    out = {}
    union = set()
    for b in "JL":
        def score(i, s, a):
            return data[b, i, s, a]["physical"]

        # Keep the real policy input in BOTH worlds. Only the pulse sign is fixed.
        tables = {str(i): [sum(score(i, s, "S" + letter(s, c)) for s in WORLDS)
                           for c in (-1, 0, 1)] for i in INITIALS}
        # The selector sees the answers in advance. No online features or policy learned here.
        need, harmed, tied, unresolved = [], [], [], []
        gains, losses = [], []
        for i, s in CASES:
            old = previous[b, i, s]
            label = case_id(i, s)
            base, on = score(i, s, "S0"), score(i, s, "SS")
            check(int(old["requery"]) == base, "old control")
            {(0, 1): need, (1, 0): harmed, (1, 1): tied, (0, 0): unresolved}[base, on].append(label)
            if on > int(old["rgb"]):
                gains.append(label)
            if on < int(old["rgb"]):
                losses.append(label)
        out[b] = dict(fixed_left_off_right=tables, fixed_limit=sum(map(max, tables.values())),
                      need=need, harmed=harmed, both_win=tied, neither=unresolved,
                      oracle=sum(max(score(i, s, a) for a in ("S0", "SS")) for i, s in CASES),
                      min_pulses=len(need), old_rgb_gains=gains, old_rgb_losses=losses)
        union.update(need)
    # Same on/off assignment in J and L, even if the assignment can use the case ID.
    both = {case_id(i, s): [sum(data[b, i, s, a]["physical"] for b in "JL")
                             for a in ("S0", "SS")] for i, s in CASES}
    unique = {k for k, (off, on) in both.items() if on > off}
    out["shared"] = dict(min_pulses_for_max_sum=len(unique), chosen=sorted(unique),
                         union_of_rescues=sorted(union),
                         no_pulse=sorted(set(both) - unique),
                         outputs={b: sum(data[b, i, s, "SS" if case_id(i, s) in unique else "S0"]
                                         ["physical"] for i, s in CASES) for b in "JL"})
    return out


if __name__ == "__main__":
    print(json.dumps(review(parse(read_csv())), indent=2))
