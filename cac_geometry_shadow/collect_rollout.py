"""Collect real PACE and Fixed50 rollouts through the frozen native entry point."""

import argparse
import contextlib
import gzip
import os
import random
import tempfile
import time
from pathlib import Path

import numpy as np

from collect_design import (
    CACHE_BATCH, CACHE_SHA, EVIDENCE, PORT, SIM, STAGES, STEP_LIMIT, TASK, file_hash, identity,
    method_order, read_json, scene_dir, scene_roster, verified_record, write_json,
)
from collect_telemetry import PhysicsRecorder
from trial import RecordedPolicy, TimedEnv, array_hash, save_npz, success_snapshot, verify_server

from openpi_client.websocket_client_policy import WebsocketClientPolicy
from pace import select_horizon
from pace.robotwin import load_cached_scenes, load_environment, restore_cached_scene_state, sample_instruction
from pace.rollout import run_episode


class ShadowPolicy(RecordedPolicy):
    def infer(self, request):
        reply = super().infer(request)
        query = self.queries[-1]
        query["pace_h"] = query["h"] if self.method == "pace" else select_horizon(self.raw[-1], self.threshold)
        return reply


class ShadowEnv(TimedEnv):
    def __init__(self, env, recorder):
        super().__init__(env)
        self.recorder = recorder

    def take_action(self, action):
        with self.recorder.action():
            super().take_action(action)


def check_actions(env, policy, outcome):
    if outcome["steps"] != len(env.applied) or outcome["queries"] != len(policy.queries):
        raise ValueError("Native rollout counts disagree with the recorded commands")
    if not outcome["success"] and outcome["steps"] != STEP_LIMIT:
        raise ValueError("Incomplete episode cannot be counted as failure")
    cursor = 0
    for query, original in zip(policy.queries, policy.raw):
        count = min(query["h"], outcome["steps"] - cursor)
        if (query["step"] != cursor or count < 1 or
                not np.array_equal(np.asarray(env.applied[cursor:cursor + count]), original[:count])):
            raise ValueError("Native commands differ from the issued prefix of the original policy chunk")
        query["executed"] = count
        cursor += count
    if cursor != outcome["steps"]:
        raise ValueError("Execution lengths disagree with the native outcome")


def collect_trial(stage, index, method, cached, threshold, client, metadata, env, config, partial):
    seed = int(cached["scene_seed"])
    cell_identity = identity(stage, index, method, cached)
    anchor = partial.parent / "initial.npz"
    started = time.perf_counter()
    random.seed(seed)
    env.setup_demo(now_ep_num=index, seed=seed, is_test=True, **config)
    try:
        restore_cached_scene_state(TASK, env, cached["episode_info"])
        random.seed(seed)
        instruction = sample_instruction(TASK, {"info": cached["episode_info"]}, 100, "unseen")
        env.set_instruction(instruction)
        if env.take_action_cnt != 0 or env.eval_success or env.step_lim != STEP_LIMIT:
            raise ValueError("Native initial action count, success flag or limit changed")
        initial_success = success_snapshot(env, TASK)
        if initial_success["native_predicate"]:
            raise ValueError("Initial state already meets the native success predicate")
        policy = ShadowPolicy(client, env, method, seed, threshold, TASK, anchor)
        setup_s = time.perf_counter() - started
        fk = {}
        if stage == "smoke":
            from pace_robotwin.controller.validation import compare_native_fk
            fk["initial"] = compare_native_fk(env.robot)
        events = partial / "events.jsonl.gz"
        with gzip.open(events, "wt", compresslevel=1, encoding="utf-8") as stream:
            recorder = PhysicsRecorder(env, stream, {**cell_identity, "pace_threshold": threshold,
                                                       "instruction": instruction, "episode_info": cached["episode_info"]})
            shadow_env = ShadowEnv(env, recorder)

            def on_query(_step, _actions, _horizon):
                recorder.begin_chunk(policy.queries[-1])

            tick = time.perf_counter()
            # The upstream loop prints ANSI messages once per command. Evidence is in its event trace.
            with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), recorder.native_physics_hook():
                outcome = run_episode(shadow_env, policy, policy.chosen_horizon, on_query=on_query)
            rollout_s = time.perf_counter() - tick
            check_actions(shadow_env, policy, outcome)
            terminal_success = success_snapshot(env, TASK)
            if terminal_success["native_predicate"] != outcome["success"]:
                raise ValueError("Native terminal predicate disagrees with the episode flag")
            if stage == "smoke":
                fk["terminal"] = compare_native_fk(env.robot)
            reason = "native_success" if outcome["success"] else "step_limit"
            recorder.emit("episode_end", **outcome, physics=recorder.physics, reason=reason)
        with events.open("rb") as stream:
            os.fsync(stream.fileno())
        save_npz(partial / "chunks.npz", {"raw": policy.raw, "issued": shadow_env.applied, "states": policy.states})
        record = {
            **cell_identity, **outcome, "step_limit": STEP_LIMIT, "physics": recorder.physics,
            "termination_reason": reason, "policy_metadata": metadata, "instruction": instruction,
            "initial_sha256": file_hash(anchor), "native_reset": policy.reset_check,
            "first_raw_sha256": array_hash(policy.raw[0]), "predicate_initial": initial_success,
            "predicate_terminal": terminal_success, "native_fk": fk,
            "query_log": policy.queries, "setup_s": setup_s, "rollout_s": rollout_s,
            "observation_s": shadow_env.observation_s, "action_s": shadow_env.action_s,
            "attempt_s": time.perf_counter() - started,
        }
        write_json(partial / "record.json", record)
        write_json(partial / "sha256.json", {name: file_hash(partial / name) for name in EVIDENCE})
        return record
    finally:
        env.close_env(clear_cache=((index + 2) % config["clear_cache_freq"] == 0))


def run_cell(stage, index, method, cached, threshold, client, metadata, env, config):
    previous = verified_record(stage, index, method, cached)
    if previous is not None:
        return previous
    scene = scene_dir(stage, index)
    scene.mkdir(parents=True, exist_ok=True)
    target = scene / method
    print(f"BEGIN {stage} / {index:03d} / {method}", flush=True)
    with tempfile.TemporaryDirectory(prefix=f".{method}-", dir=scene) as path:
        partial = Path(path)
        record = collect_trial(stage, index, method, cached, threshold, client, metadata, env, config, partial)
        if target.exists():
            raise FileExistsError(target)
        partial.rename(target)
        scene_fd = os.open(scene, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(scene_fd)
        finally:
            os.close(scene_fd)
    print(f"COMMITTED {stage} / {index:03d} / {method} ({record['steps']} commands, "
          f"{record['physics']} physics steps, {record['attempt_s']:.1f} s)", flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("start", type=int)
    parser.add_argument("stop", type=int)
    args = parser.parse_args()
    if not args.start < args.stop or not set(range(args.start, args.stop)) <= set(STAGES[args.stage]):
        parser.error("Requested scene indices fall outside the frozen stage")
    if Path.cwd().resolve() != SIM.resolve():
        raise ValueError("RoboTwin worker must run from the frozen simulator checkout")
    roster = scene_roster()
    cached, cache_meta = load_cached_scenes(TASK, CACHE_BATCH, 100)
    if cache_meta["sha256"] != CACHE_SHA:
        raise ValueError("Upstream compatible scene cache digest differs")
    threshold = float(read_json(SIM / "pace/configs/calibration" / f"{TASK}.json")["threshold"])
    client = WebsocketClientPolicy("127.0.0.1", PORT)
    metadata = verify_server(client, TASK)
    env, config = load_environment(TASK)
    env.suc = env.test_num = 0
    for index in range(args.start, args.stop):
        if cached[index] != roster[args.stage][index]:
            raise ValueError("Registered scene does not match the live upstream cache")
        results = [run_cell(args.stage, index, method, cached[index], threshold, client, metadata, env, config)
                   for method in method_order(index)]
        first, second = results
        keys = ("first_raw_sha256", "initial_sha256", "instruction")
        if any(first[key] != second[key] for key in keys):
            raise ValueError(f"Pairing failed for native scene {index}")


if __name__ == "__main__":
    main()
