"""Recompute published CAC 2.1 diagnostics from derived rows only."""

from collections import Counter
from hashlib import sha256
import json
from math import fsum, isclose
from pathlib import Path


HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
BASELINE = HERE.parent / "cac_geometry_shadow" / "results"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def keyed(rows):
    rows = list(rows)
    result = {(row["scene"], row["method"], row["query"]): row for row in rows}
    require(len(result) == len(rows), "Duplicate queries found")
    return result


def verify_contacts(baseline, summary):
    rows = keyed(read(RESULTS / "contact_events.json"))
    expected = {key for key, row in baseline.items()
                if (row["first_barrier"] or {}).get("reason") == "red_green_active_contact_surface_ambiguous"}
    require(len(rows) == 9 and set(rows) == expected, "Contact roster differs from original validation")
    warnings = Counter()
    for key, row in rows.items():
        original = baseline[key]
        event = row["original_event"]
        require(event == original["first_barrier"], f"{key}: changed event")
        points = row["first_point_metrics"]
        require(len(points) == 1, f"{key}: unexpected point count")
        p = points[0]
        edge_consistent = (
            abs(p["red_top_delta_mm"]) <= 3 and abs(p["green_bottom_delta_mm"]) <= 3
            and -3 <= p["red_side_inset_mm"] < 1 and p["normal_z_toward_red"] <= -0.9
            and abs(p["separation_mm"]) <= 6 and p["impulse_ns"] >= 1e-7
        )
        require(edge_consistent and row["first_frame_label"] == "top_edge_consistent",
                f"{key}: first-point scalars disagree with edge diagnosis")
        counts = row["later_counts_by_label"]
        locations = row["later_first_physics_by_label"]
        require(sum(counts.values()) == row["substeps_available_after_first"] == 125
                and counts.keys() == locations.keys(), f"{key}: follow-up counts differ")
        require(all(event["physics"] < i <= event["physics"] + 125 for i in locations.values()),
                f"{key}: noncausal follow-up label")
        for method in ("geometry", "center"):
            warned = original["horizons"][method] < event["step"]
            require(row[f"{method}_warned"] == warned, f"{key}: warning differs")
            warnings[method] += warned
    aggregate = summary["contact_counts"]
    require(Counter(row["first_frame_label"] for row in rows.values()) == aggregate["per_first_label"]
            and aggregate["original_time_if_count_clear_side_as_forbidden"] == {"geometry": 0, "center": 0},
            "Contact aggregate differs")
    require(warnings == {"geometry": 9, "center": 9}, "Warning counts differ")
    print("Contacts: 9 top-edge-consistent first events; both rules warned before all 9.")


def verify_zero(baseline, calibration, summary):
    rows = keyed(read(RESULTS / "zero_queries.json"))
    expected = {key for key, row in baseline.items() if row["horizons"]["geometry"] == 0}
    require(len(rows) == 10 and set(rows) == expected, "Zero-length query roster differs")
    positives = {}
    for key, row in rows.items():
        original = baseline[key]
        require(all(h == original["horizons"][name] for name, h in row["horizons"].items()),
                f"{key}: archived horizons differ")
        require(row["box_step1_m"] == calibration["bands"][0]["radius_m"],
                f"{key}: frozen uncertainty differs")
        variants = row["variants"]
        require(set(variants) == {"frozen", "neither", "no_capture", "no_lateral", "zero_inset", "zero_uncertainty"},
                f"{key}: variants differ")
        require(variants["frozen"]["h"] == 0 and variants["zero_uncertainty"]["h"] == row["horizons"]["nominal"],
                f"{key}: frozen or nominal decision differs")
        require(all(v == original["geometry_by_step"][0][k] for k, v in variants["frozen"]["step1"].items()),
                f"{key}: archived first-step evidence differs")
        for name, variant in variants.items():
            require(type(variant["h"]) is int and 0 <= variant["h"] <= 50, f"{key}: invalid horizon")
            positives[name] = positives.get(name, 0) + (variant["h"] > 0)
    require(positives == summary["zero_ablation_positive_queries"], "Ablation aggregate differs")
    print("Zero-length queries: 10; removing lateral criterion restores positive length in 6.")


def verify_residuals(baseline, summary):
    rows = keyed(read(RESULTS / "residual_queries.json"))
    require(len(rows) == 20 and rows.keys() == baseline.keys(), "Residual query roster differs")
    total = misses = 0
    miss_rows = []
    substitutions = {}
    for key, row in rows.items():
        published = baseline[key]
        prefix = published["prefix_scores"]["geometry"]
        n, rejected = row["scorable_prefix"], row["misses_prefix"]
        require(row["h"] == published["horizons"]["geometry"]
                and (n, rejected) == (prefix["scorable_coverage_physics_substeps"],
                                       prefix["out_of_envelope_physics_substeps"]),
                f"{key}: original prefix counts differ")
        total += n
        misses += rejected
        if rejected:
            miss_rows.append(dict(scene=key[0], method=key[1], query=key[2], n=n, misses=rejected))
        for name, counts in row["prefix_variants"].items():
            require(counts["n"] == n and 0 <= counts["misses"] <= n, f"{key}: variant exposure differs")
            coords = counts["misses_per_coordinate"]
            require(len(coords) == 6 and max(coords) <= counts["misses"] <= sum(coords),
                    f"{key}: invalid coordinate-wise missed coverage")
            acc = substitutions.setdefault(name, dict(scored_substeps=0, misses=0))
            acc["scored_substeps"] += counts["n"]
            acc["misses"] += counts["misses"]
    measured = summary["validation_prefix"]
    require((misses, total) == (456, 6871) == (measured["misses"], measured["scored_substeps"])
            and isclose(1 - misses / total, measured["coverage"])
            and miss_rows == measured["miss_queries"], "Prefix aggregate differs")
    require(substitutions == summary["same_prefix_pose_substitution"], "Variant aggregate differs")
    drive = substitutions["recorded_drive_fk"]["misses"]
    print(f"Prefix coverage: {misses}/{total} misses; recorded-drive substitution: {drive}/{total} misses.")


def verify_development(summary):
    diagnostic = summary["development_predictor_diagnostic"]
    for name, model in diagnostic["features"].items():
        folds = list(model["by_scene"].values())
        require(len(folds) == diagnostic["independent_scenes"] == 12
                and isclose(fsum(folds) / len(folds), model["scene_equal_mae_log1p"]),
                f"{name}: published fold mean differs")
    print("Development: 12 published held-scene folds per feature; aggregate losses agree.")


def main():
    summary = read(RESULTS / "summary.json")
    calibration_path = BASELINE / "calibration.json"
    require(sha256(calibration_path.read_bytes()).hexdigest() == summary["calibration_sha256"],
            "Experiment 2 calibration identity differs")
    baseline = keyed(row for row in read(BASELINE / "validation_blocks.json") if row["eligible"])
    verify_contacts(baseline, summary)
    verify_zero(baseline, read(calibration_path), summary)
    verify_residuals(baseline, summary)
    verify_development(summary)
    print("Public derived-data checks passed. Raw-physics reconstruction is outside this bundle.")


if __name__ == "__main__":
    main()
