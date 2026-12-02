"""Freeze and score the CPU-only CAC oracle shadow pilot by registered scene."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import os
import tempfile
import time

import numpy as np

from pace_robotwin.controller.kinematics import AlohaKinematics

from .shadow_audit import CACHE_SHA, TASK, audit_block, band_sample_counts, iter_blocks, load_cell, read_json, require, sha256
from .shadow_model import Assets, band_index, center_horizon, forecast, geometric_steps, node_slice, prefix_horizon, start_geometry


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RAW = HERE / "raw"
RESULTS = HERE / "results"
RULES_FILE = HERE / "analysis_rules.json"
PACE = ROOT / "pace_robotwin"
CACHE = PACE / "vendor/PACE/pace/configs/expert_scenes.json"
EMBODIMENT = PACE / "vendor/RoboTwin-PACE/assets/embodiments/aloha-agilex"
SPEC_SHA = "77289b61c0e34dbd81251ce50ea3fbca3a84d213f127914d05f29a2cd2bdfa7d"
STRICT_REASONS = [
    "no_verified_native_continuous_motion_bound",
    "no_full_robot_and_scene_clearance_certificate",
    "no_cross_contact_dynamics_certificate",
]


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, value, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if exclusive:
            os.link(tmp, path)
        else:
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def source_fingerprints():
    paths = [
        RULES_FILE, HERE / "analysis.py", HERE / "shadow_audit.py", HERE / "shadow_model.py",
        HERE / "collect_telemetry.py", HERE / "collect_rollout.py", HERE / "collect_design.py",
        HERE / "PROTOCOL.md", ROOT / "cac_geometry/certificates.py", ROOT / "cac_geometry/relative_pose.py",
        PACE / "controller/kinematics.py", EMBODIMENT / "config.yml",
        EMBODIMENT / "urdf/arx5_description_isaac.urdf",
    ]
    return {str(path.relative_to(ROOT)): sha256(path) for path in paths}


def verified_pairs(stage, rules):
    """Resolve a single stage. Validation calls this only after loading a valid freeze."""
    lower, upper = rules["stages"][stage]
    paths = [(i, m, RAW / stage / f"scene_{i:03d}" / m)
             for i in range(lower, upper + 1) for m in rules["methods"]]
    missing = [str(path.relative_to(HERE)) for _, _, path in paths if not (path / "sha256.json").is_file()]
    require(not missing, f"Incomplete {stage} collection: {', '.join(missing)}")
    require(sha256(CACHE) == CACHE_SHA, "Official scene cache does not match the frozen digest")
    roster = read_json(CACHE)["tasks"][TASK][str(rules["scene_cache_batch"])]
    seeds = [roster[index]["scene_seed"] for index in range(lower, upper + 1)]
    require(len(set(seeds)) == len(seeds), "Duplicate scene seeds in registered stage")
    cells = [load_cell(path, stage, index, method, roster[index]["scene_seed"], rules)
             for index, method, path in paths]
    by_scene = defaultdict(list)
    for cell in cells:
        by_scene[cell.record["index"]].append(cell.record)
    for index, pair in by_scene.items():
        for field in ("initial_sha256", "first_raw_sha256", "instruction"):
            require(len({row[field] for row in pair}) == 1, f"Paired {field} mismatch in scene {index}")
    return cells


def scan(cells, rules, kinematics, consume):
    summaries = []
    for cell in cells:
        print(f"{cell.record['stage']} scene {cell.record['index']:03d} {cell.record['method']}", flush=True)
        assets = None
        episode = {
            key: cell.record[key] for key in ("stage", "index", "method", "scene_seed", "success", "steps",
                                               "queries", "physics", "termination_reason")
        }
        episode["raw_sha256"] = cell.digests
        episode["eligible_queries"] = 0
        for metadata, block in iter_blocks(cell, rules):
            if assets is None:
                assets = Assets.from_metadata(metadata, kinematics)
            started = time.perf_counter()
            start, reason = start_geometry(block.start["state"], block.past, assets, kinematics, rules)
            prediction = forecast(start, block.raw, assets, kinematics, rules) if start is not None else None
            nominal_seconds = time.perf_counter() - started
            episode["eligible_queries"] += int(start is not None)
            consume(episode, metadata, block, assets, prediction, reason, nominal_seconds)
        summaries.append(episode)
    return summaries


def macro_mean(values):
    """Mean within each scene first, then equal weight across contributing scenes."""
    return float(np.mean([np.mean(v, axis=0) for v in values.values()])) if values else None


def fit_bands(residual_max, rules):
    count_bands = len(rules["calibration_bands_last_step"])
    monotonic = np.full(6, rules["calibration_coordinate_floor_m"])
    output = []
    previous = 0
    for band in range(count_bands):
        available = residual_max[band]
        next_upper = rules["calibration_bands_last_step"][band]
        radius = None
        if len(available) >= rules["calibration_min_development_scenes_per_band"]:
            monotonic = np.maximum(monotonic, np.max(list(available.values()), axis=0))
            radius = monotonic.tolist()
        output.append({"first_step": previous + 1, "last_step": next_upper,
                       "development_scenes": sorted(available),
                       "absolute_max_by_scene": {i: sample.tolist() for i, sample in available.items()},
                       "radius_m": radius})
        previous = next_upper
    return output


def fit_comparators(predictions, bands, rules):
    begin, end, stride = rules["center_threshold_grid_mm"]
    thresholds = np.arange(begin, end + 1, stride) / 1000
    radius = [band["radius_m"] for band in bands]
    geometric = defaultdict(list)
    center = defaultdict(list)
    for index, assets, prediction in predictions:
        h = prefix_horizon(geometric_steps(prediction, assets, radius, rules), capture=True)
        geometric[index].append(h)
        distances = [prediction.distance[node_slice(step, prediction)].min()
                     for step in range(1, rules["chunk_steps"] + 1)]
        crosses = np.array(distances)[None, :] <= thresholds[:, None]
        center[index].append(np.where(crosses.any(axis=1), crosses.argmax(axis=1), rules["chunk_steps"]))
    target = macro_mean(geometric)
    if target is None:
        return {"center_distance_threshold_m": None, "matched_constant_h": None,
                "geometric_mean_h": None, "center_mean_h": None}
    macro_centers = np.mean([np.mean(values, axis=0) for values in center.values()], axis=0)
    index = int(np.argmin(abs(target - macro_centers)))
    return {"center_distance_threshold_m": float(thresholds[index]), "matched_constant_h": int(target + 0.5),
            "geometric_mean_h": target, "center_mean_h": float(macro_centers[index])}


def freeze_development(rules, kinematics):
    path = RESULTS / "calibration.json"
    require(not path.exists(), f"Immutable development freeze already exists at {path}")
    started = utc_now()
    sources_before = source_fingerprints()
    cells = verified_pairs("development", rules)
    max_residual = defaultdict(dict)
    predictions = []
    no_radii = [None] * len(rules["calibration_bands_last_step"])

    def collect(episode, _metadata, block, assets, prediction, _reason, _seconds):
        if prediction is None:
            return
        audit = audit_block(block, prediction, assets, rules)
        bands, _, _ = band_sample_counts(audit, no_radii, rules)
        index = episode["index"]
        for i, band in enumerate(bands):
            maximum = band["abs_max"]
            if maximum is not None:
                max_residual[i][index] = np.maximum(max_residual[i].get(index, 0), maximum)
        predictions.append((index, assets, prediction))

    episodes = scan(cells, rules, kinematics, collect)
    bands = fit_bands(max_residual, rules)
    comparators = fit_comparators(predictions, bands, rules)
    require(sources_before == source_fingerprints(), "Code or fixed analysis rules changed during development fit")
    freeze = {
        "version": rules["version"], "fit_stage": "development", "started_utc": started, "frozen_utc": utc_now(),
        "spec_v1_1_sha256": SPEC_SHA, "source_sha256": sources_before, "scene_cache_sha256": CACHE_SHA,
        "calibration_scope": "sampled precontact physics substeps of fully executed original actions",
        "fitted_quantity": "six-coordinate absolute error boxes with per-band development scene maxima",
        "coverage_claim": "empirical diagnostic; no distribution or continuous-time guarantee",
        "development_episodes": episodes, "bands": bands, "comparators": comparators,
    }
    write_json(path, freeze, exclusive=True)
    print(f"FROZEN {path} {sha256(path)}", flush=True)


def load_freeze(rules):
    path = RESULTS / "calibration.json"
    require(path.is_file(), "Development freeze is required before scoring")
    freeze = read_json(path)
    require(freeze["version"] == rules["version"] and freeze["fit_stage"] == "development"
            and freeze["scene_cache_sha256"] == CACHE_SHA and freeze["source_sha256"] == source_fingerprints(),
            "Frozen calibration, rules, source, assets or scene cache differ")
    expected = {(i, m) for i in range(rules["stages"]["development"][0], rules["stages"]["development"][1] + 1)
                for m in rules["methods"]}
    require({(e["index"], e["method"]) for e in freeze["development_episodes"]} == expected,
            "Calibration source is not the complete registered development roster")
    return freeze, sha256(path)


def scored_prefix(h, audit, dt, scorable, covered):
    first = audit.first
    barrier = first is not None and first["step"] <= h
    if h == 0:
        outcome = "zero_actions"
    elif barrier:
        outcome = f"{first['label']}_barrier_inside"
    elif h <= audit.full_commands:
        outcome = "no_barrier_observed_full_prefix"
    else:
        outcome = "right_censored_before_prefix_end"
    samples = audit.local_steps <= h
    # Include the classified barrier contact in exposure, never post-event rows.
    if first is not None:
        boundary_index = np.searchsorted(audit.physics_at_end, first["physics"]) - 1
        count_at_event = int(np.sum(audit.local_steps <= boundary_index)) + first["substep"]
        samples &= np.arange(audit.count_physics) < count_at_event
    lead_native = None if first is None or first["label"] == "unknown" else first["step"] - h
    lead_s = (float((first["physics"] - audit.physics_at_end[h]) * dt)
              if lead_native is not None and lead_native > 0 else None)
    return {
        "outcome": outcome, "observed_scoped_physics_substeps": int(samples.sum()),
        "observed_lateral_policy_outside_samples": int((samples & audit.near_lateral_outside).sum()),
        "out_of_envelope_physics_substeps": int((samples & scorable & ~covered).sum()),
        "scorable_coverage_physics_substeps": int((samples & scorable).sum()),
        "event_step_minus_h": lead_native,
        "lead_after_suggested_boundary_physics_s": lead_s,
    }


def compare_horizons(h, other, audit):
    if h == other:
        return "equal"
    low, high = sorted((h, other))
    if audit.first is not None and audit.first["step"] <= high:
        if audit.first["label"] == "unknown":
            return "unresolved_contact_or_mode_before_longer_end"
        where = "in_difference" if low < audit.first["step"] else "inside_both"
        return f"{audit.first['label']}_event_{where}"
    if high <= audit.full_commands:
        return "difference_fully_observed_without_event"
    return "difference_right_censored"


def summarize_scope(episodes, eligible, rules, total_queries):
    covering = defaultdict(list)
    both_events = defaultdict(set)
    for row in eligible:
        covering[row["scene"]].append(row["coverage"])
        if row["first_barrier"] is not None:
            both_events[row["first_barrier"]["label"]].add(row["scene"])
    counts = Counter()
    band_totals = [Counter() for _ in rules["calibration_bands_last_step"]]
    for row in eligible:
        for metric in ("candidates", "valid", "scorable", "covered", "endpoint_candidates", "endpoint_scorable",
                       "endpoint_covered"):
            counts[metric] += row["coverage"][metric]
        for i, band in enumerate(row["bands"]):
            for key in ("candidates", "valid", "scorable", "covered"):
                band_totals[i][key] += band[key]
    each_scene = {}
    for index, rows in sorted(covering.items()):
        c = {key: sum(row[key] for row in rows) for key in ("candidates", "valid", "scorable", "covered")}
        c["state"] = ("observed_miss" if c["covered"] < c["scorable"] else
                      "all_candidate_substeps_covered" if c["candidates"] == c["scorable"] and c["scorable"] else
                      "unknown_or_no_scorable_observation")
        each_scene[index] = c
    conclusive_scenes = [v for v in each_scene.values() if v["state"] != "unknown_or_no_scorable_observation"]
    coverage = {
        "substep_totals": counts,
        "band_substep_totals": band_totals,
        "unscorable_candidate_substeps": counts["candidates"] - counts["scorable"],
        "substep_observed_misses": counts["scorable"] - counts["covered"],
        "substep_coverage": counts["covered"] / counts["scorable"] if counts["scorable"] else None,
        "simultaneous_by_scene": each_scene,
        "simultaneous_scene_conclusive": len(conclusive_scenes),
        "simultaneous_scene_covered": sum(v["state"] == "all_candidate_substeps_covered" for v in conclusive_scenes),
        "eligible_scene_count": len(each_scene),
        "macro_scene_substep_coverage": (
            float(np.mean([row["covered"] / row["scorable"] for row in each_scene.values() if row["scorable"]]))
            if counts["scorable"] else None
        ),
    }
    comparators = {}
    for method in ("pace", "center", "fixed50", "matched_constant"):
        rows = [r for r in eligible if method in r["comparison"]]
        signed = [r["comparison"][method]["h_delta_geometry_minus_baseline"] for r in rows]
        reason_counts = Counter(r["comparison"][method]["outcome"] for r in rows)
        h_geo_by_scene = defaultdict(list)
        h_other_by_scene = defaultdict(list)
        for r in rows:
            h_geo_by_scene[r["scene"]].append(r["horizons"]["geometry"])
            h_other_by_scene[r["scene"]].append(r["horizons"][method])
        informative = sorted({r["scene"] for r in rows
                              if r["comparison"][method]["outcome"] == "forbidden_event_in_difference"})
        comparators[method] = {
            "eligible_query_pairs": len(rows), "paired_scenes": len(h_geo_by_scene),
            "geometry_shorter": sum(h < 0 for h in signed),
            "geometry_longer": sum(h > 0 for h in signed),
            "different_query_pairs": sum(h != 0 for h in signed),
            "scene_ids_with_different_h": sorted({r["scene"] for r, h in zip(rows, signed) if h != 0}),
            "geometry_mean_h_equal_scene_weight": macro_mean(h_geo_by_scene),
            "baseline_mean_h_equal_scene_weight": macro_mean(h_other_by_scene),
            "observability_counts": reason_counts,
            "forbidden_disagreement_scene_ids": informative,
        }

    horizon_stats = {}
    for name in ("geometry", "without_capture", "nominal", "pace", "fixed50", "center", "matched_constant"):
        rows = [r for r in eligible if name in r["prefix_scores"]]
        hs = [r["horizons"][name] for r in rows]
        event_scores = {}
        for label in ("forbidden", "allowed"):
            events = [r for r in rows if r["first_barrier"] is not None and r["first_barrier"]["label"] == label]
            lead = [r["prefix_scores"][name]["event_step_minus_h"] for r in events]
            seconds = [r["prefix_scores"][name]["lead_after_suggested_boundary_physics_s"] for r in events]
            seconds = [s for s in seconds if s is not None]
            event_scores[label] = {
                "scenes": sorted({r["scene"] for r in events}), "observed_events": len(lead),
                "stops_before_event": sum(k > 0 for k in lead), "includes_event": sum(k <= 0 for k in lead),
                "median_event_step_minus_h": float(np.median(lead)) if lead else None,
                "early_stop_time_count": len(seconds),
                "median_physics_s_lead_for_early_stops": float(np.median(seconds)) if seconds else None,
            }
        outcomes = Counter(r["prefix_scores"][name]["outcome"] for r in rows)
        horizon_stats[name] = {
            "eligible_queries": len(rows), "observed_outcomes": outcomes, "deduced_h_counts": Counter(hs),
            "known_positive_length_prefix_through_first_barrier_or_end": sum(outcomes[k] for k in (
                "forbidden_barrier_inside", "allowed_barrier_inside", "no_barrier_observed_full_prefix")),
            "scoped_physics_substeps": sum(r["prefix_scores"][name]["observed_scoped_physics_substeps"] for r in rows),
            "scorable_coverage_physics_substeps": sum(
                r["prefix_scores"][name]["scorable_coverage_physics_substeps"] for r in rows),
            "out_of_envelope_physics_substeps": sum(
                r["prefix_scores"][name]["out_of_envelope_physics_substeps"] for r in rows),
            "lateral_policy_outside_sampled_substeps": sum(
                r["prefix_scores"][name]["observed_lateral_policy_outside_samples"] for r in rows),
            "event_warning": event_scores,
        }
    return {
        "registered_scene_count": len({episode["index"] for episode in episodes}), "native_episodes": len(episodes),
        "native_successes_descriptive": sum(episode["success"] for episode in episodes),
        "entered_scenes": sorted(covering), "query_count_all_phases": total_queries,
        "native_commands_all_phases": sum(episode["steps"] for episode in episodes),
        "physics_substeps_all_phases": sum(episode["physics"] for episode in episodes),
        "eligible_queries": len(eligible),
        "eligible_query_exposure_native_commands": sum(row["commands_issued"] for row in eligible),
        "eligible_query_full_native_commands": sum(row["commands_complete"] for row in eligible),
        "eligible_query_issued_physics_substeps": sum(row["physics_recorded"] for row in eligible),
        "eligible_relations_with_50_complete_commands": sum(
            row["commands_complete"] == rules["chunk_steps"] for row in eligible),
        "first_barriers": Counter(row["first_barrier"]["label"] if row["first_barrier"] else
                                  "no_barrier_before_exposure_end" for row in eligible),
        "barrier_scenes": {label: sorted(indices) for label, indices in both_events.items()},
        "physics_samples_after_first_barrier_or_terminal_partial_action": sum(
            row["physics_recorded"] - row["coverage"]["candidates"] for row in eligible),
        "exposure_ends": Counter(row["exposure_end"] for row in eligible),
        "same_chunk_unissued_native_commands": sum(rules["chunk_steps"] - row["commands_issued"] for row in eligible),
        "strict_v1_1": {"unknown_queries": len(eligible), "h_cert": 0, "reasons": STRICT_REASONS},
        "empirical_first_stop": Counter(tag for row in eligible for tag in row["first_geometry_stop"]),
        "coverage": coverage,
        "horizon_metrics": horizon_stats,
        "paired_horizon_comparisons": comparators,
    }


def diagnostic_result(stage, all_metrics, rules):
    coverage = all_metrics["coverage"]["macro_scene_substep_coverage"]
    center = all_metrics["paired_horizon_comparisons"]["center"]
    geometry = all_metrics["horizon_metrics"]["geometry"]
    geom_forbidden = geometry["event_warning"]["forbidden"]
    center_forbidden = all_metrics["horizon_metrics"]["center"]["event_warning"]["forbidden"]
    baseline_h = center["baseline_mean_h_equal_scene_weight"]
    actual_h = center["geometry_mean_h_equal_scene_weight"]
    enough = {
        "eligible_scenes": len(all_metrics["entered_scenes"]) >= rules["diagnostic_min_validation_eligible_scenes"],
        "forbidden_event_scenes": len(geom_forbidden["scenes"]) >= rules["diagnostic_min_validation_forbidden_event_scenes"],
        "geometry_h_varies": len(geometry["deduced_h_counts"]) > 1,
        "budget_close_within_one_command": baseline_h is not None and abs(actual_h - baseline_h) <= 1,
        "macro_scene_substep_coverage_target": coverage is not None
        and coverage >= rules["diagnostic_min_validation_macro_scene_coverage"],
        "geometry_warns_before_more_forbidden_events_than_center": geom_forbidden["stops_before_event"]
        > center_forbidden["stops_before_event"],
    }
    return {"stage": stage, "criteria": enough, "all_empirical_criteria_met": all(enough.values()),
            "scope": "mechanism diagnostic on observed exposure only"}


def trace_example(row, prediction, audit, radii, scorable, rules):
    first = audit.first
    trace_mask = audit.candidate_residual
    norm = np.full(len(audit.progress), np.nan)
    for step in range(1, audit.count_commands + 1):
        bounds = radii[band_index(step, rules)]
        if bounds is not None:
            ids = scorable & (audit.local_steps == step)
            norm[ids] = (abs(audit.residual[ids]) / bounds).max(axis=1)
    slope = np.arange(len(prediction.z)) / prediction.subdivisions
    return {
        "index": [row["scene"], row["method"], row["query"]],
        "nominal_x": slope, "corner_gap": prediction.gap, "center_gap": prediction.z[:, 0],
        "finite_gap": prediction.sat.max(axis=1), "horizons": row["horizons"],
        "robust_gap": [r["min_empirical_finite_separation_m"] for r in row["geometry_by_step"]],
        "robust_lateral": [r["min_empirical_lateral_margin_m"] for r in row["geometry_by_step"]],
        "obs_x": audit.progress[trace_mask], "obs_corner": audit.lower_corner_gap[trace_mask],
        "obs_finite": audit.finite_separation[trace_mask], "obs_lateral": audit.lateral_margin[trace_mask],
        "residual": norm[scorable], "residual_x": audit.progress[scorable],
        "first": first, "end": audit.full_commands,
    }


def plot_selected(examples, destination):
    if not examples:
        return
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axes = plt.subplots(3, len(examples), figsize=(5.5 * len(examples), 8), squeeze=False,
                                layout="constrained", sharex="col")
    for column, (label, t) in enumerate(examples.items()):
        index, method, query = t["index"]
        top, middle, bottom = axes[:, column]
        top.set_title(f"{label}\nScene {index:03d}, {method}, query {query}")
        top.plot(t["nominal_x"], 1000 * t["center_gap"], label="nominal face depth", color="#a05c92")
        top.plot(t["nominal_x"], 1000 * t["corner_gap"], label="nominal corner gap", color="#dd8137")
        top.plot(t["obs_x"], 1000 * t["obs_corner"], label="observed corner gap", color="#9c2927")
        middle.plot(t["nominal_x"], 1000 * t["finite_gap"], label="nominal finite SAT", color="#96b5ce")
        middle.plot(t["obs_x"], 1000 * t["obs_finite"], label="observed finite SAT", color="#006589")
        middle.plot(np.arange(1, 1 + len(t["robust_gap"])), 1000 * np.array(t["robust_gap"], dtype=float),
                    label="empirical SAT lower bound", color="#03172a")
        bottom.scatter(t["residual_x"], t["residual"], label="max coordinate error / radius",
                       s=5, color="#00857d", alpha=0.7)
        for ax in (top, middle, bottom):
            ax.axvline(t["end"], color="#555", linestyle=":", linewidth=1, label="last complete action")
            ax.axvline(t["horizons"]["geometry"], color="#348932", linewidth=1, label="geometry stop")
            for baseline, color in (("pace", "#3e6bee"), ("center", "#996800")):
                if baseline in t["horizons"]:
                    ax.axvline(t["horizons"][baseline], color=color, alpha=0.8, linestyle="--",
                               linewidth=1, label=f"{baseline} stop")
            if t["first"] is not None:
                ax.axvline(t["first"]["step"], color="#c22", linestyle="--", linewidth=1,
                           label=f"{t['first']['label']} event action")
        top.axhline(0, color="#999", linewidth=0.8)
        middle.axhline(0, color="#999", linewidth=0.8)
        bottom.axhline(1, color="#999", linewidth=0.8)
        top.set_ylabel("Height (mm)")
        middle.set_ylabel("Finite gap (mm)")
        bottom.set_ylabel("Normalized error")
        bottom.set_xlabel("Original native action progress")
        top.legend(handles=top.get_lines()[:3], fontsize=7, loc="best")
        middle.legend(handles=middle.get_lines()[:3], fontsize=7, loc="best")
        bottom.legend(fontsize=7, loc="best")
    figure.savefig(destination, dpi=160)
    plt.close(figure)


def evaluate(stage, rules, kinematics):
    entered_utc = utc_now()
    freeze, freeze_hash = (None, None) if stage == "smoke" else load_freeze(rules)
    cells = verified_pairs(stage, rules)
    bands_count = len(rules["calibration_bands_last_step"])
    radii = [band["radius_m"] for band in freeze["bands"]] if freeze else [None] * bands_count
    nominal_radii = np.zeros((bands_count, 6))
    candidates = []
    examples = {}
    strict_miss_ids = []
    if freeze and stage == "development":
        require({(episode["index"], episode["method"]): episode["raw_sha256"]
                 for episode in freeze["development_episodes"]}
                == {(cell.record["index"], cell.record["method"]): cell.digests for cell in cells},
                "Development raw evidence differs from the calibrated set")

    def add(episode, metadata, block, assets, prediction, exclusion, nominal_seconds):
        row = {"scene": episode["index"], "scene_seed": episode["scene_seed"], "method": episode["method"],
               "query": block.start["index"], "native_step": block.start["step"],
               "physics_start": block.start["physics"], "eligible": prediction is not None,
               "exclusion": exclusion, "commands_issued": len(block.actions),
               "commands_complete": sum(action.full for action in block.actions),
               "physics_recorded": sum(len(action.samples) for action in block.actions)}
        candidates.append(row)
        if prediction is None:
            return
        tick = time.perf_counter()
        empirical = geometric_steps(prediction, assets, radii, rules)
        nominal = geometric_steps(prediction, assets, nominal_radii, rules)
        horizons = {"geometry": prefix_horizon(empirical, capture=True),
                    "without_capture": prefix_horizon(empirical, capture=False),
                    "nominal": prefix_horizon(nominal, capture=True),
                    "pace": block.start["pace_h"], "fixed50": rules["chunk_steps"], "cert": 0}
        if freeze is not None and freeze["comparators"]["center_distance_threshold_m"] is not None:
            horizons["center"] = center_horizon(prediction, freeze["comparators"]["center_distance_threshold_m"])
            horizons["matched_constant"] = freeze["comparators"]["matched_constant_h"]
        geometry_seconds = time.perf_counter() - tick

        audit = audit_block(block, prediction, assets, rules)
        bands, scorable, covered = band_sample_counts(audit, radii, rules)
        ends = np.cumsum([len(action.samples) for action in block.actions]) - 1
        coverage = {key: sum(b[key] for b in bands) for key in ("candidates", "valid", "scorable", "covered")}
        coverage.update(endpoint_candidates=int(audit.candidate_residual[ends].sum()),
                        endpoint_scorable=int(scorable[ends].sum()), endpoint_covered=int(covered[ends].sum()))
        head = empirical[horizons["geometry"]] if horizons["geometry"] < rules["chunk_steps"] else None
        first_stop = (head["reasons"] + (["unconfirmed_capture_entry"] if head["capture_entry"] else [])
                      if head else ["all_sampled_actions_pass_empirical_rules"])
        scores = {name: scored_prefix(h, audit, metadata["physics_dt"], scorable, covered)
                  for name, h in horizons.items() if name != "cert"}
        comparisons = {name: {"h_delta_geometry_minus_baseline": horizons["geometry"] - horizons[name],
                              "outcome": compare_horizons(horizons["geometry"], horizons[name], audit)}
                       for name in ("pace", "center", "fixed50", "matched_constant") if name in horizons}
        row.update(
            carrying_arm=prediction.start.side, chart_id=prediction.start.chart_id,
            bilateral_contact_history_samples=prediction.start.bilateral_samples,
            fk_at_start_error_m=prediction.start.fk_error_m,
            fk_at_start_error_rad=prediction.start.fk_error_rad,
            first_barrier=audit.first, coverage=coverage, bands=bands,
            likely_intra_action_termination=audit.last_reason == "native_success",
            exposure_end=("same_chunk_native_success_tail" if audit.last_reason == "native_success" else
                          "native_step_limit" if audit.last_reason == "step_limit" else "requery"),
            geometry_by_step=empirical, first_geometry_stop=first_stop, horizons=horizons,
            comparison=comparisons, prefix_scores=scores, strict_unknown_reasons=STRICT_REASONS,
            cpu_timing_s={"start_screen_and_nominal_fk": nominal_seconds, "sampled_geometry_and_baselines": geometry_seconds},
        )
        before = audit.candidate_residual
        row["error_diagnostics_precontact"] = {
            key: float(value[before].max()) if before.any() else None
            for key, value in (
                ("target_drift_m", audit.red_motion_m), ("target_drift_rad", audit.red_motion_rad),
                ("grasp_drift_m", audit.grasp_slip_m), ("grasp_drift_rad", audit.grasp_slip_rad),
                ("max_actual_minus_native_drive_rad", audit.native_tracking_rad),
                ("max_actual_minus_linear_nominal_rad", audit.nominal_q_error_rad),
            )
        }
        labels = []
        if audit.first is not None and audit.first["label"] in ("allowed", "forbidden"):
            labels.append(f"First {audit.first['label']} event")
        if (scorable & ~covered).any():
            labels.append("First envelope miss")
        if any(value["outcome"] == "forbidden_event_in_difference" for value in comparisons.values()):
            labels.append("First forbidden event in a disagreement")
        if any(value["outcome"] == "difference_fully_observed_without_event" for value in comparisons.values()):
            labels.append("First disagreement observed without event")
        if not examples:
            labels.append("First eligible query")
        for label in labels:
            if label not in examples:
                examples[label] = trace_example(row, prediction, audit, radii, scorable, rules)

    episodes = scan(cells, rules, kinematics, add)
    eligible = [row for row in candidates if row["eligible"]]
    scope = {"pooled": summarize_scope(episodes, eligible, rules, len(candidates))}
    for method in rules["methods"]:
        selected = [row for row in candidates if row["method"] == method]
        scoped_episodes = [row for row in episodes if row["method"] == method]
        scope[method] = summarize_scope(scoped_episodes, [row for row in selected if row["eligible"]],
                                       rules, len(selected))
    exclusions = {method: Counter(r["exclusion"] for r in candidates if r["method"] == method and not r["eligible"])
                  for method in rules["methods"]}
    selection_priority = ("First allowed event", "First forbidden event", "First envelope miss",
                          "First forbidden event in a disagreement", "First disagreement observed without event",
                          "First eligible query")
    chosen = {}
    seen = set()
    for label in selection_priority:
        if label in examples and tuple(examples[label]["index"]) not in seen:
            chosen[label] = examples[label]
            seen.add(tuple(examples[label]["index"]))
    summary = {"stage": stage, "started_utc": entered_utc, "finished_utc": utc_now(), "calibration_sha256": freeze_hash,
               "rule_source_sha256": source_fingerprints(), "release_scene_cache_sha256": CACHE_SHA,
               "available_frozen_bands": sum(radius is not None for radius in radii),
               "exclusion_reasons_by_execution_method": exclusions,
               "metrics_by_observed_execution_method": scope, "episodes": episodes,
               "diagnostic": diagnostic_result(stage, scope["pooled"], rules) if stage == "validation" else None,
               "chosen_examples": {label: sample["index"] for label, sample in chosen.items()},
               "cpu_timing_median_s": {
                   key: float(np.median([row["cpu_timing_s"][key] for row in eligible])) if eligible else None
                   for key in ("start_screen_and_nominal_fk", "sampled_geometry_and_baselines")
               },
               "strict_note": "This is oracle input and sampled local geometry. All strict prefix decisions are UNKNOWN."}
    write_json(RESULTS / f"{stage}_blocks.json", candidates)
    plot_selected(chosen, RESULTS / f"{stage}_examples.png")
    write_json(RESULTS / f"{stage}_summary.json", summary)
    print(f"WRITTEN {RESULTS / f'{stage}_summary.json'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("smoke", "calibrate", "development", "validation"))
    args = parser.parse_args()
    rules = read_json(RULES_FILE)
    kinematics = AlohaKinematics.from_embodiment(EMBODIMENT)
    if args.command == "calibrate":
        freeze_development(rules, kinematics)
    else:
        evaluate(args.command, rules, kinematics)


if __name__ == "__main__":
    main()
