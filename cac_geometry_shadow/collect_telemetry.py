"""Read native RoboTwin telemetry immediately after each SAPIEN Scene.step."""

from contextlib import contextmanager
import json

import numpy as np
from sapien.physx import PhysxCollisionShapeBox, PhysxRigidBaseComponent, PhysxRigidDynamicComponent


SIDES = ("left", "right")
COLORS = ("red", "green", "blue")


def pose_vector(pose):
    return pose.p.tolist() + pose.q.tolist()


def rigid_body(entity, kind=PhysxRigidBaseComponent):
    bodies = [component for component in entity.get_components() if isinstance(component, kind)]
    if len(bodies) != 1:
        raise ValueError(f"Expected one native rigid body for {entity.get_name()}")
    return bodies[0]


class PhysicsRecorder:
    def __init__(self, env, stream, identity):
        self.env = env
        self.stream = stream
        self.scene = env.scene
        self.robot = env.robot
        self.query = None
        self.physics = 0
        self.substep = 0
        self.active_step = None
        self.blocks = {color: getattr(env, f"block{i + 1}").actor for i, color in enumerate(COLORS)}
        self.block_bodies = {color: rigid_body(entity, PhysxRigidDynamicComponent)
                             for color, entity in self.blocks.items()}
        self.block_ids = {entity.get_per_scene_id() for entity in self.blocks.values()}
        if len(self.block_ids) != 3:
            raise ValueError("Expected distinct native identities for the three colored cubes")
        self.articulations = {side: getattr(self.robot, f"{side}_entity") for side in SIDES}
        self.joints = {side: articulation.get_active_joints() for side, articulation in self.articulations.items()}
        self.gripper = {side: getattr(self.robot, f"{side}_gripper") for side in SIDES}
        self.gripper_scales = {side: getattr(self.robot, f"{side}_gripper_scale") for side in SIDES}
        self.native_tcp = {side: getattr(self.robot, f"get_{side}_tcp_pose") for side in SIDES}
        self.native_gripper = {side: getattr(self.robot, f"get_{side}_gripper_val") for side in SIDES}

        self.entities = {}
        for side in SIDES:
            for link in self.articulations[side].get_links():
                self.add_entity(link.entity, "robot")
        for side, fingers in self.gripper.items():
            if len(fingers) != 2:
                raise ValueError(f"Expected two native {side} finger links")
            for finger, (joint, _, _) in enumerate(fingers):
                self.add_entity(joint.child_link.entity, f"{side}_finger_{finger}")
        for color, entity in self.blocks.items():
            self.add_entity(entity, color)
        self.add_entity(env.table, "table")
        self.add_entity(env.wall.actor, "wall")

        self.layout = {}
        for side in SIDES:
            names = [joint.get_name() for joint in self.joints[side]]
            arm = [joint.get_name() for joint in getattr(self.robot, f"{side}_arm_joints")]
            fingers = [joint.get_name() for joint, _, _ in self.gripper[side]]
            self.layout[side] = {"joint_names": names, "arm_indices": [names.index(name) for name in arm],
                                 "finger_indices": [names.index(name) for name in fingers],
                                 "gripper_qpos_scale": list(self.gripper_scales[side])}
        self.timestep = float(self.scene.get_timestep())
        if abs(self.timestep - 1 / 250) > 1e-8:
            raise ValueError(f"Unexpected native simulation timestep {self.timestep}")
        self.emit("metadata", **identity, step_limit=int(env.step_lim), physics_dt=self.timestep,
                  pose_layout="world_xyz_quat_wxyz", contact_scope="all native manifolds touching any of the three blocks",
                  contact_vector_order="native PhysX body order and world vectors",
                  joint_layout=self.layout, block_geometry=self.geometry(),
                  body_registry=sorted(self.entities.values(), key=lambda entry: entry["id"]),
                  table_top_z=float(rigid_body(env.table).compute_global_aabb_tight()[1][2]))

    def add_entity(self, entity, role):
        entity_id = entity.get_per_scene_id()
        self.entities[entity_id] = {"id": entity_id, "name": entity.get_name(), "role": role}

    def geometry(self):
        output = {}
        for color, body in self.block_bodies.items():
            shapes = body.get_collision_shapes()
            if len(shapes) != 1 or not isinstance(shapes[0], PhysxCollisionShapeBox):
                raise ValueError(f"Expected one native collision box for {color}")
            shape = shapes[0]
            output[color] = {"entity_id": self.blocks[color].get_per_scene_id(),
                             "half_size": shape.get_half_size().tolist(),
                             "local_pose": pose_vector(shape.get_local_pose())}
        return output

    def contacts(self):
        output = []
        for contact in self.scene.get_contacts():
            entities = [body.entity for body in contact.bodies]
            ids = [entity.get_per_scene_id() for entity in entities]
            if self.block_ids.isdisjoint(ids):
                continue
            for entity, entity_id in zip(entities, ids):
                if entity_id not in self.entities:
                    self.add_entity(entity, "other")
            output.append({"bodies": [self.entities[entity_id] for entity_id in ids],
                           "points": [{"position": point.position.tolist(), "normal": point.normal.tolist(),
                                       "impulse": point.impulse.tolist(), "separation": float(point.separation)}
                                      for point in contact.points]})
        return output

    def snapshot(self):
        qpos = {side: articulation.get_qpos().tolist() for side, articulation in self.articulations.items()}
        qvel = {side: articulation.get_qvel().tolist() for side, articulation in self.articulations.items()}
        drive_qpos = {side: [float(joint.get_drive_target()[0]) for joint in joints]
                      for side, joints in self.joints.items()}
        drive_qvel = {side: [float(joint.get_drive_velocity_target()[0]) for joint in joints]
                      for side, joints in self.joints.items()}
        gripper = {}
        for side in SIDES:
            indices = self.layout[side]["finger_indices"]
            fingers = [qpos[side][index] for index in indices]
            low, high = self.gripper_scales[side]
            gripper[side] = {"command": float(self.native_gripper[side]()),
                             "drive": float(np.clip((drive_qpos[side][indices[0]] - low) / (high - low), 0, 1)),
                             "actual": float((fingers[0] - low) / (high - low)), "finger_qpos": fingers}
        return {"block_poses": {color: pose_vector(entity.get_pose()) for color, entity in self.blocks.items()},
                "block_velocity": {color: {"linear": body.get_linear_velocity().tolist(),
                                           "angular": body.get_angular_velocity().tolist()}
                                   for color, body in self.block_bodies.items()},
                "tcp": {side: getter() for side, getter in self.native_tcp.items()},
                "qpos": qpos, "qvel": qvel, "drive_position": drive_qpos, "drive_velocity": drive_qvel,
                "gripper": gripper, "contacts": self.contacts()}

    def emit(self, kind, **payload):
        self.stream.write(json.dumps({"type": kind, **payload}, separators=(",", ":"), allow_nan=False))
        self.stream.write("\n")

    @contextmanager
    def native_physics_hook(self):
        if "step" in vars(self.scene):
            raise ValueError("Expected the pristine scene.step entry point")
        native = self.scene.step

        def recorded_step():
            if self.active_step is None or self.env.take_action_cnt != self.active_step:
                raise ValueError("Unaccounted native physics step")
            result = native()
            self.physics += 1
            self.substep += 1
            self.emit("physics_step", index=self.query["index"], step=self.active_step,
                      substep=self.substep, physics=self.physics, state=self.snapshot())
            return result

        self.scene.step = recorded_step
        try:
            yield
        finally:
            del self.scene.step

    def begin_chunk(self, query):
        if query["step"] != self.env.take_action_cnt or self.active_step is not None:
            raise ValueError("Policy query did not start at the current native action boundary")
        if self.query is not None and query["step"] - self.query["step"] != self.query["h"]:
            raise ValueError("Policy queried before its previous issued horizon ended")
        self.query = query
        query["physics"] = self.physics
        self.emit("block_start", index=query["index"], step=query["step"], physics=self.physics,
                  h=query["h"], pace_h=query["pace_h"], state=self.snapshot())

    @contextmanager
    def action(self):
        self.active_step = self.env.take_action_cnt + 1
        ordinal = self.active_step - self.query["step"] - 1
        if not 0 <= ordinal < self.query["h"]:
            raise ValueError("Issued action falls outside its planned block")
        self.substep = 0
        try:
            yield
            if self.env.take_action_cnt != self.active_step or self.substep < 1:
                raise ValueError("Native action and physics counts did not align")
            reason = "command_completed"
            if self.env.eval_success:
                reason = "native_success"
            elif self.env.take_action_cnt == self.env.step_lim:
                reason = "step_limit"
            self.emit("action_end", index=self.query["index"], step=self.active_step, offset=ordinal,
                      physics=self.physics, substeps=self.substep, native_success=bool(self.env.eval_success),
                      reason=reason)
        finally:
            self.active_step = None
