"""Read six frozen result files only. No simulator, model imports or file writes."""
import csv
import hashlib
import json
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ARCHIVE = ROOT / "cac/archive"
B1 = ROOT / "gate_b_v2/reports/b1_full_episodes.jsonl"
STATIC = ARCHIVE / "cac_timing_20261215/tables/outcomes.csv"
MOVING = ARCHIVE / "cac_reactivity_20261215/branches.csv"
SETTLE = HERE / "settle.csv"
MIRROR = HERE / "mirror.csv"
INITIALS = range(36, 42)
SIDES = (-1, 1)
K = (2, 5, 8)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def verify_inputs():
    lines = (HERE / "SHA256SUMS").read_text(encoding="utf8").splitlines()
    files = (B1, STATIC, MOVING, SETTLE, MIRROR, HERE / "response.csv")
    check(len(lines) == len(files), "wrong manifest size")
    for path, line in zip(files, lines):
        digest, name = line.split("  ", 1)
        check((HERE / name).resolve() == path, "unexpected input path")
        check(hashlib.sha256(path.read_bytes()).hexdigest() == digest, str(path))


def read_csv(path):
    with path.open(encoding="utf8", newline="") as source:
        return list(csv.DictReader(source))


def index(rows, key, expected):
    """Require every planned cell exactly once, including failed episodes."""
    table = {}
    for row in rows:
        cell = key(row)
        check(cell not in table, f"duplicate {cell}")
        table[cell] = row
    check(set(table) == set(expected), "missing or unexpected condition")
    return table


def scores(rows):
    """Columns = alternatives. Rows = matched scenarios, same order per column."""
    check(rows and rows[0], "empty matrix")
    for row in rows:
        check(len(row) == len(rows[0]), "incomplete comparison")
        check(all(v in (0, 1) for v in row), "invalid outcome")
    fixed = [sum(column) for column in zip(*rows)]
    best = max(fixed)
    hindsight = sum(max(row) for row in rows)
    return dict(count=len(rows), fixed=fixed, best=best,
                hindsight=hindsight, extra=hindsight - best)


def paired(rows, baseline, candidate):
    return dict(rescued=[label for label, row in rows.items()
                         if row[candidate] > row[baseline]],
                lost=[label for label, row in rows.items()
                      if row[candidate] < row[baseline]])


def square():
    horizons = (1, 2, 4, 8, 15)
    seeds = range(200020, 200120)
    with B1.open(encoding="utf8") as source:
        cells = index(map(json.loads, source), lambda r: (r["seed"], r["horizon"]),
                      product(seeds, horizons))
    calls = [(500 + h - 1) // h for h in horizons]
    hashes, rows = set(), {}
    for seed in seeds:
        records = [cells[seed, h] for h in horizons]
        state = records[0]["initial_state_sha256"]
        check(state and state not in hashes, "duplicated initial state")
        hashes.add(state)
        for r, cost in zip(records, calls):
            check(r["paired_initial_state_verified"] and r["initial_state_sha256"] == state,
                  f"initial state mismatch {seed}")
            check(r["policy_seed"] == seed + 700000 and type(r["success"]) is bool,
                  f"policy seed or outcome mismatch {seed}")
            check(r["steps"] == 500 and r["policy_calls"] == cost, f"cost mismatch {seed}")
        rows[seed] = [int(r["success"]) for r in records]
    result = scores(list(rows.values()))
    check(result["fixed"][-1] == result["best"], "recheck the h=15 reference")
    # h=15 has the fewest calls. Keep this baseline whenever it already wins.
    failures = []
    for seed, row in rows.items():
        if not row[-1]:
            winning = [h for h, ok in zip(horizons, row) if ok]
            delta = min((c - calls[-1] for c, ok in zip(calls, row) if ok), default=None)
            failures.append(dict(seed=seed, winning_h=winning, extra_calls=delta))
    return dict(**result, h=horizons, calls_per_episode=calls, failures=failures,
                min_extra_calls=sum(f["extra_calls"] or 0 for f in failures),
                h8_to_h15=paired(rows, 3, 4))


def passage(cells, sides, moving):
    outcome, calls, window = (("outcome", "queries", "window") if moving else
                              ("reason", "calls", "window_calls"))
    rows = {}
    for i, side in product(INITIALS, sides):
        records = [cells[i, side, k] for k in K]
        check(all(r[outcome] in {"success", "collision", "bypass"} for r in records),
              "unknown outcome")
        rows[i, side] = [int(r[outcome] == "success") for r in records]

    def totals(field):
        return [sum(int(cells[i, s, k][field]) for i, s in rows) for k in K]

    result = scores(list(rows.values()))
    result.update(k=K, window_calls=totals(window), total_calls=totals(calls),
                  extra_without_each_initial=[
                      scores([v for (j, _), v in rows.items() if j != i])["extra"]
                      for i in INITIALS])
    if moving:
        result["shared_before_direction"] = shared_limit(rows)
    return result


def shared_limit(rows):
    """The same timing must be used for the two initially invisible futures."""
    return sum(max(a + b for a, b in zip(rows[i, -1], rows[i, 1])) for i in INITIALS)


def passages():
    groups = {}
    static = read_csv(STATIC)
    for stage, width, sides in [("observed", 150, (0,)), ("observed", 210, (0,)),
                                ("matched", 150, SIDES)]:
        subset = [r for r in static if r["stage"] == stage and int(r["width_mm"]) == width]
        cells = index(subset, lambda r: (int(r["initial"]), int(r["near_side"] or 0),
                                         int(r["k"])), product(INITIALS, sides, K))
        groups[f"{stage}_{width}"] = passage(cells, sides, False)
    native = [r for r in read_csv(MOVING) if r["p"] == "0"]
    cells = index(native, lambda r: (int(r["i"]), int(r["s"]), int(r["k"])),
                  product(INITIALS, SIDES, K))
    groups["moving_210"] = passage(cells, SIDES, True)
    return groups


def placement():
    table = index(read_csv(SETTLE), lambda r: (int(r["key"]), int(r["i"]), int(r["s"])),
                  product((1, 2), INITIALS, SIDES))
    results = {}
    for key in (1, 2):
        rows = {(i, s): [int(table[key, i, s][name]) for name in ("native", "requery", "rgb")]
                for i, s in product(INITIALS, SIDES)}
        scores(list(rows.values()))  # validate all three columns
        # The third column changes commands. Never include it in the timing menu.
        timing = {label: row[:2] for label, row in rows.items()}
        results[key] = dict(**scores(list(timing.values())), k=[2, 3],
                            shared_before_direction=shared_limit(timing),
                            requery_vs_native=paired(rows, 0, 1),
                            corrected=sum(row[2] for row in rows.values()),
                            corrected_vs_native=paired(rows, 0, 2))
    return results


def mirror():
    table = index(read_csv(MIRROR), lambda r: (int(r["i"]), int(r["side"])),
                  product(INITIALS, SIDES))
    arms = ["natural", "zero", "fixed", "wrist", "shuffle"]
    rows = {}
    for (i, side), r in table.items():
        label = str(i) + ("m" if side == -1 else "p")
        check(label == r["id"], "mirror side mismatch")
        rows[label] = [int(r[name]) for name in arms]
    return dict(**scores(list(rows.values())), arms=arms,
                wrist_vs_natural=paired(rows, 0, 3),
                all_failed=[name for name, row in rows.items() if not any(row)])


def response():
    table = index(read_csv(HERE / "response.csv"),
                  lambda r: (r["batch"], int(r["initial"]), int(r["query_ms"])),
                  product(("J", "L"), INITIALS, (100, 150)))
    summary = {}
    for batch in ("J", "L"):
        first, rescued, lost = {}, [], []
        for i in INITIALS:
            early, late = [table[batch, i, t] for t in (100, 150)]
            check(all(float(early[c]) == 0 for c in (
                "external_changed_pixels", "wrist_changed_pixels", "first_lateral_difference",
                "planned_four_mean_difference", "left_cue", "right_cue")), "100 ms control")
            check(late["left_cue"] == "-1" and late["right_cue"] == "1", "150 ms cue")
            first[i] = float(late["first_lateral_difference"])
            for side in ("left", "right"):
                key = side + "_goal"
                check({early[key], late[key]} <= {"0", "1"}, "goal code")
                if early[key] != late[key]:
                    (rescued if late[key] == "1" else lost).append([i, side])
        summary[batch] = dict(positive=[i for i in first if first[i] > 0],
                              max_abs=max(map(abs, first.values())),
                              goal_rescued=rescued, goal_lost=lost)
    return summary


def audit():
    verify_inputs()
    return dict(square=square(), passage=passages(), settle=placement(), mirror=mirror(),
                response=response())


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2))
