"""Shared scene roster and atomic local evidence checks for shadow collection."""

import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
RAW = ROOT / "raw"
LOGS = ROOT / "logs"
PACE_ROOT = ROOT.parent / "pace_robotwin"
sys.path.insert(0, str(PACE_ROOT))
from design import CACHE_SHA, SIM, UPSTREAM, file_hash, read_json, write_json


TASK = "stack_blocks_three"
CACHE_BATCH = 2
STEP_LIMIT = 1200
PORT = 14827
SCHEMA = 1
STAGES = {"smoke": range(1, 2), "development": range(2, 14), "validation": range(14, 26)}
EVIDENCE = {"record.json", "chunks.npz", "events.jsonl.gz"}


def method_order(index):
    return ("pace", "fixed50") if index % 2 == 0 else ("fixed50", "pace")


def scene_dir(stage, index):
    if index not in STAGES[stage]:
        raise ValueError(f"Index {index} is outside the {stage} roster")
    return RAW / stage / f"scene_{index:03d}"


def scene_roster():
    release = UPSTREAM / "pace/configs/expert_scenes.json"
    installed = SIM / "pace/configs/expert_scenes.json"
    if any(file_hash(path) != CACHE_SHA for path in (release, installed)):
        raise ValueError("Frozen RoboTwin scene cache digest changed")
    batches = read_json(release)["tasks"][TASK]
    historic = {row["scene_seed"] for batch in ("0", "1") for row in batches[batch]}
    for line in (PACE_ROOT / "results/episodes.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["task"] == TASK:
            historic.add(row["scene_seed"])
    for pattern in (f"engineering_*/engineering/{TASK}/scene_*/*/record.json",
                    f"formal/*/{TASK}/scene_*/*/record.json"):
        for previous in (PACE_ROOT / "runs").glob(pattern):
            historic.add(read_json(previous)["scene_seed"])
    # The historical engineering scene is excluded even if only published evidence survives.
    batch = batches[str(CACHE_BATCH)]
    historic.add(batch[0]["scene_seed"])
    result = {stage: {index: batch[index] for index in indices} for stage, indices in STAGES.items()}
    seeds = [item["scene_seed"] for group in result.values() for item in group.values()]
    if len(seeds) != len(set(seeds)) or set(seeds) & historic:
        raise ValueError("New scene roster overlaps itself or historical execution")
    return result


def identity(stage, index, method, scene):
    return {"schema": SCHEMA, "task": TASK, "stage": stage, "index": index, "method": method,
            "cache_batch": CACHE_BATCH, "cache_sha256": CACHE_SHA, "scene_seed": scene["scene_seed"]}


def verified_record(stage, index, method, scene):
    cell = scene_dir(stage, index) / method
    if not cell.exists():
        return None
    manifest = read_json(cell / "sha256.json")
    if set(manifest) != EVIDENCE or any(file_hash(cell / name) != digest for name, digest in manifest.items()):
        raise ValueError(f"Evidence digest mismatch at {cell}")
    record = read_json(cell / "record.json")
    if any(record[key] != value for key, value in identity(stage, index, method, scene).items()):
        raise ValueError(f"Episode identity mismatch at {cell}")
    if record["initial_sha256"] != file_hash(cell.parent / "initial.npz"):
        raise ValueError(f"Pair anchor digest mismatch at {cell}")
    return record
