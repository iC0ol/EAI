"""Resumable, single-GPU collection of the frozen paired scene roster."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import socket
import statistics
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from collect_design import (
    CACHE_BATCH, CACHE_SHA, LOGS, PACE_ROOT, PORT, RAW, ROOT, SIM, TASK, UPSTREAM, file_hash,
    method_order, read_json, scene_dir, scene_roster, verified_record, write_json,
)
from collect_verify import check_episode
from manifest import checked_files, git_fingerprint


POLICY_UNIT = "eai-cac-shadow-policy.service"
SMOKE_UNIT = "eai-cac-shadow-smoke.service"
BEIJING = timezone(timedelta(hours=8))
LOCAL_HTTP = build_opener(ProxyHandler({}))


def time_stamp():
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def status(roster, state, active=None, error=None):
    stages = {}
    for stage, scenes in roster.items():
        records = []
        pairs = 0
        for index in scenes:
            present = []
            for method in method_order(index):
                source = scene_dir(stage, index) / method / "record.json"
                if source.is_file():
                    present.append(read_json(source))
            records.extend(present)
            pairs += len(present) == 2
        stages[stage] = {
            "pairs_done": pairs, "pairs_expected": len(scenes), "cells_done": len(records),
            "cells_expected": len(scenes) * 2, "native_commands": sum(row["steps"] for row in records),
            "physical_steps": sum(row["physics"] for row in records),
            "mean_cell_seconds": round(statistics.mean(row["attempt_s"] for row in records), 2) if records else None,
        }
    write_json(RAW / "STATUS.json", {"state": state, "updated_beijing": time_stamp(), "active": active,
                                     "error": error, "stages": stages})


def registration(roster):
    run_receipt = read_json(PACE_ROOT / "runs/ACCEPTED.json")
    frozen_path = PACE_ROOT / run_receipt["engineering"] / "MANIFEST.json"
    if file_hash(frozen_path) != run_receipt["manifest_sha256"]:
        raise ValueError("Frozen PACE run manifest digest changed")
    frozen = read_json(frozen_path)
    assets = PACE_ROOT / "assets/policy"
    policy_manifest = assets / "manifest.json"
    if file_hash(policy_manifest) != frozen["official_policy_manifest_sha256"]:
        raise ValueError("Frozen policy release manifest digest changed")
    model_ledger = read_json(policy_manifest)
    checkpoint = next(model for model in model_ledger["models"] if model["task"] == TASK)
    policy_hashes = checked_files(assets, [model_ledger["tokenizer"], *checkpoint["files"]])
    if any(frozen["policy_files"].get(name) != digest for name, digest in policy_hashes.items()):
        raise ValueError("Live stack model differs from the previously verified weight files")
    for name, source in (("simulation", SIM), ("pace", UPSTREAM), ("openpi", PACE_ROOT / "vendor/Openpi-PACE")):
        if git_fingerprint(source, frozen[name]["commit"]) != frozen[name]:
            raise ValueError(f"Frozen {name} checkout has changed")
    sim_assets = PACE_ROOT / "assets/sim/robotwin"
    if (SIM / "assets/embodiments").resolve() != (sim_assets / "embodiments").resolve():
        raise ValueError("The simulator is using unexpected embodiment assets")
    embodiment = {name: digest for name, digest in frozen["simulation_assets"].items()
                  if name.startswith("embodiments/aloha-agilex/")}
    if not embodiment or any(file_hash(sim_assets / name) != digest for name, digest in embodiment.items()):
        raise ValueError("The active ALOHA embodiment differs from previously verified assets")
    adapters = {name: frozen["adapters"][name] for name in
                ("design.py", "trial.py", "sim/runtime.sh", "policy/env.sh", "policy/serve_policy.py")}
    if any(file_hash(PACE_ROOT / name) != digest for name, digest in adapters.items()):
        raise ValueError("The native PACE adapters differ from the frozen run")
    return {"task": TASK, "cache_batch": CACHE_BATCH, "scene_cache_sha256": CACHE_SHA,
            "roster": {stage: {str(index): row["scene_seed"] for index, row in scenes.items()}
                       for stage, scenes in roster.items()},
            "methods": ["pace", "fixed50"], "frozen_pace_manifest_sha256": run_receipt["manifest_sha256"],
            "policy_files": policy_hashes, "embodiment_files": embodiment, "native_adapters": adapters,
            "collector_files": {path.name: file_hash(path) for path in [ROOT / "run.sh", *sorted(ROOT.glob("collect*.py"))]}}


def unit_active(unit):
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], check=False).returncode == 0


def stop_child(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=18)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


@contextmanager
def policy_service():
    if unit_active(POLICY_UNIT):
        # Reuse the separately started engineering service so the loaded model remains warm.
        try:
            yield lambda: unit_active(POLICY_UNIT)
        finally:
            subprocess.run(["systemctl", "--user", "stop", POLICY_UNIT], check=False)
        return
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", PORT))
    with (LOGS / "policy.log").open("ab", buffering=0) as output:
        child = subprocess.Popen(["/bin/bash", str(ROOT / "run.sh"), "policy", "--port", str(PORT)],
                                 stdout=output, stderr=subprocess.STDOUT)
        try:
            yield lambda: child.poll() is None
        finally:
            stop_child(child)


def wait_for_policy(alive):
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline and alive():
        try:
            with LOCAL_HTTP.open(f"http://127.0.0.1:{PORT}/healthz", timeout=3) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError, ConnectionError):
            pass
        time.sleep(2)
    raise RuntimeError(f"The frozen stack policy did not become healthy. See {LOGS / 'policy.log'}")


def run_scenes(roster, stage, start, stop, alive):
    command = ["/bin/bash", str(ROOT / "run.sh"), "sim", stage, str(start), str(stop)]
    with (LOGS / f"{stage}_{start:03}-{stop - 1:03}.log").open("ab", buffering=0) as log:
        child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
        try:
            while child.poll() is None:
                status(roster, "RUNNING", {"stage": stage, "start": start, "stop_exclusive": stop})
                if not alive():
                    raise RuntimeError("The frozen stack policy stopped during collection")
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    pass
            if child.returncode != 0:
                raise RuntimeError(f"Native collector exited with code {child.returncode}. See {log.name}")
        finally:
            stop_child(child)


def check_pair(stage, index, scene):
    records = [verified_record(stage, index, method, scene) for method in method_order(index)]
    if None in records:
        return False
    first, second = records
    shared = ("initial_sha256", "first_raw_sha256", "instruction")
    if any(first[key] != second[key] for key in shared):
        raise ValueError(f"Pair anchor or first raw chunk differs at {stage}/{index}")
    return True


def check_smoke(roster):
    scene = roster["smoke"][1]
    if not check_pair("smoke", 1, scene):
        raise ValueError("The smoke pair is incomplete")
    methods = {}
    for method in method_order(1):
        methods[method] = check_episode("smoke", 1, method, scene)
        for moment in verified_record("smoke", 1, method, scene)["native_fk"].values():
            for result in moment.values():
                if result["position_error_m"] > .0005 or result["rotation_error_deg"] > .5:
                    raise ValueError(f"Smoke {method} disagrees with the frozen ALOHA FK")
    write_json(RAW / "SMOKE.json", {"status": "passed", "checked_beijing": time_stamp(),
                                     "scene_seed": scene["scene_seed"], "index": 1, "methods": methods})


def collect(roster):
    frozen = registration(roster)
    manifest_path = RAW / "COLLECTION_MANIFEST.json"
    if manifest_path.exists():
        if read_json(manifest_path) != frozen:
            raise ValueError("Live inputs differ from the established collection manifest")
    else:
        write_json(manifest_path, frozen)
    while unit_active(SMOKE_UNIT):
        status(roster, "RUNNING", {"stage": "smoke", "start": 1, "stop_exclusive": 2})
        time.sleep(10)
    pending = {stage: [index for index, scene in scenes.items() if not check_pair(stage, index, scene)]
               for stage, scenes in roster.items()}
    if any(pending.values()):
        with policy_service() as alive:
            status(roster, "WAITING_FOR_POLICY")
            wait_for_policy(alive)
            if pending["smoke"]:
                run_scenes(roster, "smoke", 1, 2, alive)
            check_smoke(roster)
            for stage in ("development", "validation"):
                indices = sorted(roster[stage])
                for offset in range(0, len(indices), 4):
                    start = indices[offset]
                    stop = min(start + 4, indices[-1] + 1)
                    if any(start <= index < stop for index in pending[stage]):
                        run_scenes(roster, stage, start, stop, alive)
    else:
        check_smoke(roster)
    if not all(check_pair(stage, index, scene) for stage, scenes in roster.items() for index, scene in scenes.items()):
        raise ValueError("Collection stopped without every registered pair")


def main():
    RAW.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    with (RAW / "collection.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        roster = scene_roster()
        status(roster, "CHECKING_FROZEN_INPUTS")
        try:
            collect(roster)
        except BaseException as error:
            status(roster, "INTERRUPTED", error=repr(error))
            raise
        status(roster, "COMPLETE")


if __name__ == "__main__":
    import signal

    signal.signal(signal.SIGTERM, lambda *_args: sys.exit(143))
    main()
