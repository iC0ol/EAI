"""Independent chronological checks for finalized native event streams."""

import gzip
import json

from collect_design import scene_dir, verified_record


def check_episode(stage, index, method, scene):
    record = verified_record(stage, index, method, scene)
    if record is None:
        raise ValueError(f"Missing {stage}/{index}/{method}")
    source = scene_dir(stage, index) / method / "events.jsonl.gz"
    query = None
    query_count = step = physics = substep = 0
    last_state = None
    completed = False
    support_normal_positive = support_normal_negative = 0
    with gzip.open(source, "rt", encoding="utf-8") as stream:
        metadata = json.loads(next(stream))
        if metadata["type"] != "metadata" or (metadata["stage"], metadata["index"], metadata["method"]) != (
                stage, index, method):
            raise ValueError(f"Invalid initial metadata in {source}")
        blocks = {value["entity_id"]: color for color, value in metadata["block_geometry"].items()}
        fingers = {entry["role"] for entry in metadata["body_registry"] if "_finger_" in entry["role"]}
        if len(blocks) != 3 or len(fingers) != 4 or abs(metadata["table_top_z"] - .74) > 1e-4:
            raise ValueError(f"Native objects, grippers or tabletop are ambiguous in {source}")
        for line_number, line in enumerate(stream, start=2):
            row = json.loads(line)
            kind = row["type"]
            valid = False
            if completed:
                raise ValueError(f"Events follow episode termination in {source}")
            if kind == "block_start" and query is None and substep == 0 and query_count < record["queries"]:
                query = record["query_log"][query_count]
                valid = all(row[key] == query[key] for key in ("index", "h", "pace_h", "step", "physics"))
                valid &= row["index"] == query_count and row["step"] == step and row["physics"] == physics
                if last_state is not None:
                    valid &= all(row["state"][key] == last_state[key] for key in ("block_poses", "qpos", "qvel", "tcp"))
                query_count += 1
            elif kind == "physics_step" and query is not None:
                valid = (row["index"] == query["index"] and row["step"] == step + 1 and
                         row["substep"] == substep + 1 and row["physics"] == physics + 1)
                substep += 1
                physics += 1
                last_state = row["state"]
                for contact in last_state["contacts"]:
                    a, b = contact["bodies"]
                    if not any(body["id"] in blocks for body in (a, b)) or any(
                            body["id"] in blocks and blocks[body["id"]] != body["role"] for body in (a, b)):
                        raise ValueError(f"Contact color identity changed in {source}")
                    if physics <= 40 and "table" in (a["role"], b["role"]):
                        factor = 1 if a["id"] in blocks else -1
                        support_normal_positive += sum(factor * point["normal"][2] > .9 for point in contact["points"])
                        support_normal_negative += sum(factor * point["normal"][2] < -.9 for point in contact["points"])
            elif kind == "action_end" and query is not None and substep > 0:
                valid = (row["index"] == query["index"] and row["step"] == step + 1 and row["offset"] == step - query["step"] and
                         row["substeps"] == substep and row["physics"] == physics and row["offset"] < query["executed"])
                step += 1
                substep = 0
                expected_reason = "command_completed" if step < record["steps"] else record["termination_reason"]
                valid &= row["reason"] == expected_reason and row["native_success"] == (expected_reason == "native_success")
                if step - query["step"] == query["executed"]:
                    query = None
            elif kind == "episode_end" and query is None and substep == 0:
                valid = (row["steps"] == record["steps"] == step and row["queries"] == record["queries"] == query_count and
                         row["physics"] == record["physics"] == physics and row["success"] == record["success"] and
                         row["reason"] == record["termination_reason"])
                completed = True
            if not valid:
                raise ValueError(f"Misaligned {kind} at {source}:{line_number}")
    if not completed:
        raise ValueError(f"Incomplete event stream at {source}")
    return {"steps": step, "queries": query_count, "physics": physics, "success": record["success"],
            "positive_support_normals_toward_body0": support_normal_positive,
            "negative_support_normals_toward_body0": support_normal_negative}
