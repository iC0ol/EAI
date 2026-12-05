"""Recompute first-action diagnostics from the public derived rows."""
from collections import Counter
from pathlib import Path
import json

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
BASE = HERE.parent / "cac_geometry_shadow" / "results"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def key(row):
    return row["scene"], row["method"], row["query"]


def summarize(rows):
    result = {}
    for start in ("measured_q", "previous_drive_control"):
        branches = Counter()
        mismatches = Counter()
        counts = Counter()
        errors = []
        q_max = dq_max = 0.0
        for row in rows:
            out = row["outcomes"][start]
            error = out["tick_error"]
            if error is not None:
                errors.append(error)
            for arm in out["arms"].values():
                known = arm["known_ticks"]
                require(known <= min(out["predicted_ticks"], row["observed_ticks"]), "invalid tick coverage")
                require(known == arm["q_matching_ticks"]+arm["q_mismatching_ticks"]
                        == arm["dq_matching_ticks"]+arm["dq_mismatching_ticks"], "target accounting")
                branches[arm["branch"]] += 1
                counts.update({"observed":row["observed_ticks"], "known":known})
                mismatches.update({"q":arm["q_mismatching_ticks"], "dq":arm["dq_mismatching_ticks"]})
                q_max=max(q_max,arm["q_max_abs_rad"] or 0)
                dq_max=max(dq_max,arm["dq_max_abs_rad_s"] or 0)
        result[start]=dict(branches=branches,arm_tick_counts=counts,mismatched_arm_ticks=mismatches,
            exact_tick_count_actions=sum(e==0 for e in errors),uncensored_actions=len(errors),
            tick_error_range=[min(errors),max(errors)] if errors else None,
            q_peak_abs_rad=q_max,dq_peak_abs_rad_s=dq_max)
    geom={}
    for row in rows:
        for name,m in row["geometric_coverage"].get("methods",{}).items():
            require(0 <= m["covered"] <= m["scored"] and m["scored"]+m["skipped"]==row["observed_ticks"],
                    "geometry coverage accounting")
            geom.setdefault(name,Counter()).update(m)
    result["local_geometry"]=geom
    return result


def main():
    protocol=read(HERE/"PROTOCOL.json")
    expected={
        "development":{key(r) for r in read(BASE/"development_blocks.json") if r["eligible"]},
        "diagnostic":{key(r) for r in protocol["diagnostic_cases"]},
    }
    report={"first_action_only":True,"independent_validation":"not performed; no suitable reserved scenes"}
    for stage, roster in expected.items():
        rows=read(RESULTS/f"{stage}_summary.json")
        require({key(row) for row in rows}==roster and len(rows)==len(roster), "query roster differs")
        report[stage]=summarize(rows)
    require(report == read(RESULTS/"aggregate.json"), "Published aggregate mismatch")
    for stage in ("development", "diagnostic"):
        rows=read(RESULTS/f"{stage}_summary.json")
        counts={}
        for name in ("measured_q","previous_drive_control"):
            def passed(row):
                outcome=row["outcomes"][name]
                return outcome["tick_error"] == 0 and all(
                    arm["known_ticks"] == row["observed_ticks"] and
                    arm["q_mismatching_ticks"] == arm["dq_mismatching_ticks"] == 0
                    for arm in outcome["arms"].values())
            counts[name]=sum(passed(row) for row in rows)
        print(f"{stage}: {len(rows)} queries; full matches {counts}")
    print("Public aggregate verified. Raw-drive reconstruction requires the original local inputs.")


if __name__=="__main__":
    main()
