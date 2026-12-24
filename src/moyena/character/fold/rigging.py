"""Puts bones on a frame: her standing pose, a walk, a pause, or a mix. No Qt.

Only what is *wanted* is mixed (places of hands and feet, angles, turns). The
joints are solved afterwards, so a limb keeps its length half-way between two
poses as well.
"""

from __future__ import annotations

import math
from dataclasses import fields, replace

from moyena.character.fold.gait import Gait
from moyena.character.fold.pauses import Hold, applied, mixed
from moyena.character.fold.pose import FoldFrame, FoldPose
from moyena.character.fold.skeleton import FootGoal, Rig, rig_from_pose

__all__ = ["between", "pausing", "turning", "walking"]


def _to(a: float, b: float, w: float) -> float:
    return a + (b - a) * w


def _feet(a: FootGoal, b: FootGoal, w: float) -> FootGoal:
    return FootGoal(
        _to(a.x, b.x, w),
        _to(a.y, b.y, w),
        _to(a.z, b.z, w),
        _to(a.yaw, b.yaw, w),
        _to(a.pitch, b.pitch, w),
        _to(a.toe, b.toe, w),
    )


def _rigs(a: Rig, b: Rig, w: float) -> Rig:
    return Rig(
        x=_to(a.x, b.x, w),
        y=_to(a.y, b.y, w),
        z=_to(a.z, b.z, w),
        yaw=_to(a.yaw, b.yaw, w),
        hips=_to(a.hips, b.hips, w),
        twist=_to(a.twist, b.twist, w),
        lean=_to(a.lean, b.lean, w),
        list=_to(a.list, b.list, w),
        feet=(_feet(a.feet[0], b.feet[0], w), _feet(a.feet[1], b.feet[1], w)),
        arms=(mixed(a.arms[0], b.arms[0], w), mixed(a.arms[1], b.arms[1], w)),
        knees=(_to(a.knees[0], b.knees[0], w), _to(a.knees[1], b.knees[1], w)),
        sit=_to(a.sit, b.sit, w),
    )


def _moved(rig: Rig, by: float) -> Rig:
    feet = tuple(replace(f, x=f.x + by) for f in rig.feet)
    return replace(rig, x=rig.x + by, feet=(feet[0], feet[1]))


def walking(frame: FoldFrame, gait: Gait, off: float) -> FoldFrame:
    """The feet and the pelvis are the walk's from the first moment. Arms, head
    and the lean go over to it as far as ``gait.w`` says."""
    pose, w = frame.pose, gait.w
    own, stay = rig_from_pose(pose), 1.0 - gait.w
    still = 1.0 - gait.legs
    x, y = gait.x + off + pose.x * still, gait.y + pose.y * still
    lean = gait.lean + pose.torso * still
    rig = Rig(
        x=x,
        y=y,
        z=gait.z,
        yaw=gait.yaw,
        hips=gait.hips,
        twist=gait.twist,
        lean=lean,
        list=gait.list,
        feet=_moved(Rig(feet=gait.feet), off).feet,
        arms=(mixed(own.arms[0], gait.arms[0], w), mixed(own.arms[1], gait.arms[1], w)),
        knees=(_to(own.knees[0], 90.0, w), _to(own.knees[1], 90.0, w)),
    )
    body = replace(
        pose,
        x=x,
        y=y,
        torso=lean,
        head=gait.head + pose.head * stay,
        head_x=gait.head_x + pose.head_x * stay,
        head_y=gait.head_y + pose.head_y * stay,
        look=gait.look + pose.look * stay,
        look_y=pose.look_y,
    )
    return replace(frame, pose=body, rig=rig, head_yaw=gait.head_yaw, swing=w)


def turning(frame: FoldFrame) -> FoldFrame:
    """A scene has her turned: the body on its feet, the head on the body."""
    pose = frame.pose
    if abs(pose.yaw) < 0.05 and abs(pose.head_yaw) < 0.05 and abs(pose.step) < 0.002:
        return frame  # square to us, as she is drawn
    rig = rig_from_pose(pose)
    if pose.step:
        feet = tuple(
            replace(f, yaw=f.yaw + (math.copysign(90.0, pose.step) - f.yaw) * abs(pose.step))
            for f in rig.feet
        )
        rig = replace(rig, feet=(feet[0], feet[1]))
    return replace(frame, rig=replace(rig, yaw=pose.yaw), head_yaw=pose.head_yaw)


def pausing(frame: FoldFrame, hold: Hold, x: float) -> FoldFrame:
    pose = frame.pose
    rig = _moved(applied(rig_from_pose(pose), hold), x)
    body = replace(pose, x=pose.x + x)
    return replace(frame, pose=body, rig=rig, head_yaw=hold.head_yaw)


def between(old: FoldFrame, new: FoldFrame, w: float, by: float) -> FoldFrame:
    """``w`` of the way from ``old``, which has moved ``by`` on the screen."""
    a = _moved(rig_from_pose(old.pose) if old.rig is None else old.rig, by)
    b = rig_from_pose(new.pose) if new.rig is None else new.rig
    pose = FoldPose(
        **{
            f.name: _to(
                getattr(old.pose, f.name) + (by if f.name == "x" else 0.0),
                getattr(new.pose, f.name),
                w,
            )
            for f in fields(FoldPose)
        }
    )
    return replace(
        new,
        pose=pose,
        rig=_rigs(a, b, w),
        head_yaw=_to(old.head_yaw, new.head_yaw, w),
        swing=_to(old.swing, new.swing, w),
    )
