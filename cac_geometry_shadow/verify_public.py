"""Recompute pilot counts, development calibration, and validation gates from public rows."""
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from math import isclose
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"


def read(name):
    return json.loads((RESULTS / name).read_text())


def check(condition, message):
    if not condition:
        raise ValueError(message)


def macro(scene_values):
    return mean(mean(group) for group in scene_values.values() if group)


def verify_stage(stage, calibration, freeze_sha, rules):
    rows = read(f"{stage}_blocks.json")
    summary = read(f"{stage}_summary.json")
    audited = read(f"audit_{stage}.json")
    paired = defaultdict(list)
    for row in rows:
        paired[row["scene"], row["method"]].append(row)
    cases = {(pair["index"], cell["method"]): cell for pair in audited for cell in pair["cells"]}
    low, high = rules["stages"][stage]
    expected = {(idx, method) for idx in range(low, high + 1) for method in rules["methods"]}
    check(set(cases) == set(paired) == expected, stage + " roster")
    check(freeze_sha == summary["calibration_sha256"], stage + " calibration hash")
    check(datetime.fromisoformat(summary["started_utc"]) >= datetime.fromisoformat(calibration["frozen_utc"]),
          stage + " evaluation preceded freeze")

    for key, named in paired.items():
        cell = cases[key]
        check([row["query"] for row in named] == list(range(cell["queries"])), f"{key} query series")
        check(sum(row["commands_issued"] for row in named) == cell["native_steps"], f"{key} native steps")
        check(sum(row["physics_recorded"] for row in named) == cell["physics_steps"], f"{key} physics steps")
    for episode in summary["episodes"]:
        cell = cases[episode["index"], episode["method"]]
        check(episode["raw_sha256"] == cell["raw_sha256"], "audited raw hashes differ")

    scopes = summary["metrics_by_observed_execution_method"]
    for scope, reported in scopes.items():
        relevant = [row for row in rows if scope == "pooled" or scope == row["method"]]
        eligible = [row for row in relevant if row["eligible"]]
        check(len(eligible) == reported["eligible_queries"] and len(relevant) == reported["query_count_all_phases"],
              f"{stage} {scope} entry counts")
        counters = Counter(r["first_barrier"]["label"] if r["first_barrier"] else "no_barrier_before_exposure_end"
                           for r in eligible)
        check(counters == reported["first_barriers"], "first barrier counts")
        covered = defaultdict(int)
        scorable = defaultdict(int)
        for row in eligible:
            idx = row["scene"]
            limits = {k: row["horizons"][k] for k in ("geometry", "cert", "pace")}
            stop = next((s["step"] - 1 for s in row["geometry_by_step"] if s["capture_entry"] or s["reasons"]), 50)
            check(stop == limits["geometry"] and limits["cert"] == 0, "first stopping position")
            covered[idx] += row["coverage"]["covered"]
            scorable[idx] += row["coverage"]["scorable"]
        fractions = [covered[i]/n for i, n in scorable.items() if n]
        comparison = reported["coverage"]["macro_scene_substep_coverage"]
        check(isclose(mean(fractions), comparison) if fractions else comparison is None, "scene-weighted coverage")
        check(sorted(scorable) == reported["entered_scenes"], "eligible scene IDs")
        check(sum(covered.values()) == reported["coverage"]["substep_totals"].get("covered", 0), "covered substeps")
    return rows, summary


def check_fitted_boxes(dev, freeze, rules):
    bands = freeze["bands"]
    prior = [rules["calibration_coordinate_floor_m"]] * 6
    for i, band in enumerate(bands):
        by_scene = defaultdict(list)
        for row in dev:
            if row["eligible"]:
                values = row["bands"][i]["abs_max"]
                if values is not None:
                    by_scene[row["scene"]].append(values)
        check(sorted(by_scene) == band["development_scenes"], "development exposure")
        if len(by_scene) < rules["calibration_min_development_scenes_per_band"]:
            check(band["radius_m"] is None, "undersampled band must be unknown")
        else:
            for samples in by_scene.values():
                for values in samples:
                    prior = [max(p, v) for p, v in zip(prior, values)]
            check(prior == band["radius_m"], "development error envelope")
    eligible = [row for row in dev if row["eligible"]]
    if not eligible:
        check(freeze["comparators"]["center_distance_threshold_m"] is None, "empty calibration")
        return
    baseline = defaultdict(list)
    for row in eligible:
        baseline[row["scene"]].append(row["horizons"]["geometry"])
    target = macro(baseline)
    low, high, stride = rules["center_threshold_grid_mm"]
    costs = []
    for mm in range(low, high + 1, stride):
        by_scene = defaultdict(list)
        for row in eligible:
            h = next((s["step"]-1 for s in row["geometry_by_step"] if s["min_center_distance_m"] <= mm/1000), 50)
            by_scene[row["scene"]].append(h)
        costs.append((abs(macro(by_scene) - target), mm/1000))
    best, fitted = min(costs)[0], freeze["comparators"]["center_distance_threshold_m"]
    check(any(t == fitted and isclose(cost, best, abs_tol=1e-10) for cost,t in costs), "budget match")


def main():
    rules = json.loads((HERE / "analysis_rules.json").read_text())
    freeze = read("calibration.json")
    freeze_sha = hashlib.sha256((RESULTS / "calibration.json").read_bytes()).hexdigest()
    dev, _ = verify_stage("development", freeze, freeze_sha, rules)
    check_fitted_boxes(dev, freeze, rules)
    val, summary = verify_stage("validation", freeze, freeze_sha, rules)
    check({r["scene_seed"] for r in dev}.isdisjoint(r["scene_seed"] for r in val), "development/validation overlap")
    eligible = [r for r in val if r["eligible"]]
    forbidden = [r for r in eligible if r["first_barrier"] and r["first_barrier"]["label"] == "forbidden"]
    cov = summary["metrics_by_observed_execution_method"]["pooled"]["coverage"]["macro_scene_substep_coverage"]
    groups = {method: defaultdict(list) for method in ("geometry", "center")}
    for row in eligible:
        for method in groups:
            if method in row["horizons"]:
                groups[method][row["scene"]].append(row["horizons"][method])
    early = {method: sum(r["horizons"][method] < r["first_barrier"]["step"] for r in forbidden
                         if method in r["horizons"]) for method in groups}
    gates = {
        "eligible_scenes": len({r["scene"] for r in eligible}) >= rules["diagnostic_min_validation_eligible_scenes"],
        "forbidden_event_scenes": len({r["scene"] for r in forbidden}) >= rules["diagnostic_min_validation_forbidden_event_scenes"],
        "geometry_h_varies": len({r["horizons"]["geometry"] for r in eligible}) > 1,
        "budget_close_within_one_command": bool(groups["center"]) and abs(macro(groups["center"]) - macro(groups["geometry"])) <= 1,
        "macro_scene_substep_coverage_target": cov is not None and cov >= rules["diagnostic_min_validation_macro_scene_coverage"],
        "geometry_warns_before_more_forbidden_events_than_center": early["geometry"] > early["center"],
    }
    check(gates == summary["diagnostic"]["criteria"] and all(gates.values()) == summary["diagnostic"]["all_empirical_criteria_met"],
          "validation diagnostic gates")
    print(f"Verified 48 study rollouts, {len(dev)} development queries, {len(val)} validation queries; "
          f"{len(eligible)} eligible validation queries. Gates passed: {sum(gates.values())}/{len(gates)}.")


if __name__ == "__main__":
    main()
