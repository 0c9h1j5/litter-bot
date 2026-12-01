"""Run ten continuous gym_v2 episodes and print the judge inputs as JSON.

From the repository root: uv run python -m src.sim.run_full_mode
"""

import argparse
import heapq
import json
import sys
from pathlib import Path

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / path) for path in ("src", "src/checks", "scripts")]

from build_robot_v2 import STOW_WIDE
from judge import RUNS, judge_full_mode, judge_ten_runs
from mecanum_so101_measure import BEST, cap_geometry, pick_at_pose
from robot_v1_util import ids
from sweep_measure import CELL, FX, FY, PAINT_EVERY, V, obstacle_cells

STOP_DIST = 0.50
# 회전 중 옆 통까지 포함한 수평 반경의 보수적 근사.
CLEARANCE = 0.30
LOW = np.array([-FX + 0.21, -FY + 0.11])
HIGH = np.array([FX - CLEARANCE, FY - CLEARANCE])
STOW = np.asarray(STOW_WIDE)


def make_scene(seed):
    """요구사항 ①의 5+3+2 대상. 두 봉지 중 하나씩 벤치와 구석에 둔다."""
    spec = mujoco.MjSpec.from_file(str(ROOT / "scenes/gym_v2.xml"))
    rng = np.random.default_rng(seed)
    # 배치 중심은 gym_v0, 봉지 크기와 질량은 R-19의 가정.
    targets = [
        ("litter_bottle1", (0.10, 0.80)),
        ("litter_bottle2", (0.90, 0.78)),
        ("litter_can1", (1.30, 1.10)),
        ("litter_bottle3", (0.40, 1.12)),
        ("litter_cup1", (-0.20, 0.85)),
        ("litter_bottle4", (2.35, 0.95)),
        ("litter_can2", (2.30, 1.30)),
        ("litter_cup2", (2.25, 0.70)),
    ]
    for name in ("litter_ledge_can", "litter_ledge_bottle", "litter_stray_can"):
        spec.delete(spec.body(name))
    for name, xy in (("litter_wrapper1", (0.60, 0.73)), ("litter_wrapper2", (2.30, 0.42))):
        body = spec.worldbody.add_body(name=name, pos=[*xy, 0.02])
        body.add_freejoint()
        body.add_geom(type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.04, 0.03, 0.02],
                      mass=0.005, rgba=[0.9, 0.45, 0.05, 1])
        targets.append((name, xy))
    for name, xy in targets:
        body = spec.body(name)
        if "bottle" in name:
            cap_geometry(body)
        body.pos[:2] = rng.uniform(-0.03, 0.03, 2) + xy
    order = sorted(targets, key=lambda t: (t[1][0] >= 2.0, t[1][0]))
    return spec.compile(), [name for name, _ in order]


def entry(a, b, box):
    """선분이 장애물 직사각형 내부에 들어가는 첫 비율. 교차하지 않으면 inf."""
    lo, hi = box
    start, end = 0.0, 1.0
    for pos, delta, lower, upper in zip(a, b - a, lo, hi):
        if abs(delta) < 1e-9:
            if pos <= lower or pos >= upper:
                return np.inf
            continue
        near, far = sorted(((lower - pos) / delta, (upper - pos) / delta))
        start, end = max(start, near), min(end, far)
        if start >= end:
            return np.inf
    return start


class Episode:
    def __init__(self, seed):
        self.m, self.targets = make_scene(seed)
        m = self.m
        self.d = d = mujoco.MjData(m)
        self.i = ids(m)
        self.dock = m.body("robot").pos[:2].copy()
        d.qpos[self.i["qadr"]] = d.ctrl[self.i["act"]] = STOW
        mujoco.mj_forward(m, d)
        xs = np.arange(-FX + CELL / 2, FX, CELL)
        ys = np.arange(-FY + CELL / 2, FY, CELL)
        self.x, self.y = np.meshgrid(xs, ys, indexing="ij")
        self.obstacles = obstacle_cells(m, d, xs, ys)
        self.covered = np.zeros_like(self.obstacles)
        self.pads = [m.geom(f"pad_{side}").id for side in ("left", "right")]
        self.pad_r = m.geom_size[self.pads[0], 0]
        body_names = [m.body(b).name for b in m.geom_bodyid]
        self.base_geom = {g for g, name in enumerate(body_names) if name in ("robot", "bin")}
        self.fixed_geom = {
            g: name if name.startswith("obstacle_") else m.geom(g).name
            for g, name in enumerate(body_names)
            if name.startswith("obstacle_") or m.geom(g).name.startswith("wall_")
        }
        self.boxes = []
        for name in sorted(set(self.fixed_geom.values())):
            if not name.startswith("obstacle_"):
                continue
            geoms = [g for g, obj in self.fixed_geom.items() if obj == name]
            centers = d.geom_xpos[geoms, :2]
            sizes = m.geom_size[geoms, :2].copy()
            round_geoms = m.geom_type[geoms] != mujoco.mjtGeom.mjGEOM_BOX
            sizes[round_geoms, 1] = sizes[round_geoms, 0]
            self.boxes.append((np.min(centers - sizes, axis=0) - CLEARANCE,
                               np.max(centers + sizes, axis=0) + CLEARANCE))
        self.corners = [point for lo, hi in self.boxes
                        for x in (lo[0] - 0.01, hi[0] + 0.01)
                        for y in (lo[1] - 0.01, hi[1] + 0.01)
                        if self.valid(point := np.array([x, y]))]
        self.contacts = set()
        self.base_collisions = self.zone_exits = self.stops = 0
        self.outside = False
        self.steps = 0

    def pose(self):
        x, y, yaw = self.d.qpos[self.i["base_q"]]
        return self.dock + [x, y], yaw

    def observe(self, d, paint=False):
        touching = set()
        for c in d.contact[:d.ncon]:
            a, b = c.geom
            if b in self.base_geom:
                a, b = b, a
            if a in self.base_geom and b in self.fixed_geom and c.dist <= 0:
                touching.add(self.fixed_geom[b])
        self.base_collisions += len(touching - self.contacts)
        self.contacts = touching
        xy, _ = self.pose()
        outside = bool(np.any(np.abs(xy) > [FX, FY]))
        self.zone_exits += outside and not self.outside
        self.outside = outside
        self.steps += 1
        if paint and self.steps % PAINT_EVERY == 0:
            for g in self.pads:
                x, y = d.geom_xpos[g, :2]
                self.covered |= (self.x - x) ** 2 + (self.y - y) ** 2 <= self.pad_r ** 2

    def step(self, paint=False):
        mujoco.mj_step(self.m, self.d)
        self.observe(self.d, paint)

    def stop(self, paint=False):
        self.d.ctrl[self.i["drive"]] = 0
        for _ in range(100):
            self.step(paint)

    def move(self, goal, yaw, paint=False):
        d = self.d
        deadline = d.time + 30
        while d.time < deadline:
            xy, heading = self.pose()
            error = goal - xy
            distance = np.linalg.norm(error)
            angle = (yaw - heading + np.pi) % (2 * np.pi) - np.pi
            if distance < 0.002 and abs(angle) < 0.002:
                return True
            velocity = error * min(V / max(distance, 1e-9), 25.0)
            d.ctrl[self.i["drive"]] = [*velocity, np.clip(15 * angle, -3.92, 3.92)]
            self.step(paint)
        self.stop(paint)
        return False

    def valid(self, point):
        return (np.all(point >= LOW) and np.all(point <= HIGH)
                and not any(np.all(point > lo) and np.all(point < hi) for lo, hi in self.boxes))

    def route(self, goal, yaw):
        """정답 위치로 만든 장애물 외곽 경유점 중 최단 경로로 이동한다."""
        if not self.valid(goal):
            return False
        start, _ = self.pose()
        nodes = [start, goal, *self.corners]
        queue = [(0.0, (0,))]
        visited = set()
        while queue:
            length, path = heapq.heappop(queue)
            index = path[-1]
            if index in visited:
                continue
            if index == 1:
                return all(self.move(nodes[i], yaw) for i in path[1:])
            visited.add(index)
            for i, point in enumerate(nodes):
                if i not in visited and all(np.isinf(entry(nodes[index], point, box)) for box in self.boxes):
                    heapq.heappush(queue, (length + np.linalg.norm(nodes[index] - point), (*path, i)))
        return False

    def sweep_leg(self, goal, yaw):
        """0.50 m 앞 정지 후 막힌 구간을 건너뛴다. 분모에는 그대로 남는다."""
        start, _ = self.pose()
        delta = goal - start
        length = np.linalg.norm(delta)
        if length < 0.002:
            return True
        ahead = goal + delta * STOP_DIST / length
        hit = min(entry(start, ahead, box) for box in self.boxes)
        if np.isinf(hit):
            return self.move(goal, yaw, True)
        safe = max(0.0, hit * (length + STOP_DIST) - STOP_DIST)
        self.move(start + delta * safe / length, yaw, True)
        self.stop(True)
        self.stops += 1
        return False

    def pick(self, name, seed):
        m, d = self.m, self.d
        target = m.body(name).id
        point = d.xpos[target].copy()
        cap = "bottle" in name
        # 병은 검증된 목 잡기, 다른 품목은 위쪽을 같은 궤적으로 잡는 가정.
        params = dict(BEST["cap" if cap else "plan"])
        params["zg"] = point[2] + (0.09 if cap else 0.012)
        for yaw in (np.pi / 2, 0.0, np.pi / 4, np.pi, -np.pi / 2):
            goal = point[:2] - 0.40 * np.array([np.cos(yaw), np.sin(yaw)])
            if self.route(goal, yaw):
                self.stop()
                result = pick_at_pose(m, d, self.i, target, **params, zone="bin_zone",
                                      smooth_arc=True, seed=seed, roll_pref=-np.pi / 2,
                                      observe=self.observe, rest=STOW, max_ik_error=0.025)
                if result.get("skipped_ik"):
                    return "ik"
                return "placed" if result["inside"] else "miss"
        return "approach"

    def sweep(self):
        width = 4 * self.pad_r
        lanes = [*np.arange(LOW[1], HIGH[1], width * 0.9), HIGH[1]]
        fill = 0.39 + 2 * self.pad_r - 0.02
        for index, y in enumerate(lanes):
            left_to_right = index % 2 == 0
            start, end = (LOW[0], HIGH[0]) if left_to_right else (HIGH[0], LOW[0])
            yaw = 0.0 if left_to_right else np.pi
            if not self.route(np.array([start, y]), yaw):
                continue
            tip = np.array([end, y])
            if self.sweep_leg(tip, yaw):
                self.move(tip, yaw + np.pi, True)
                if self.sweep_leg(np.array([end + np.sign(start - end) * fill, y]), yaw + np.pi):
                    self.sweep_leg(tip, yaw + np.pi)

    def run(self, seed):
        for _ in range(250):
            self.step()
        initial_positions = {name: self.m.body(name).pos.tolist() for name in self.targets}
        attempts = {name: self.pick(name, seed) for name in self.targets}
        mode1 = self.d.time
        self.sweep()
        mode2 = self.d.time - mode1
        self.route(self.dock, 0.0)
        self.stop()
        mujoco.mj_forward(self.m, self.d)
        zone = self.d.site("bin_zone")
        half = self.m.site("bin_zone").size
        collected = []
        for name in self.targets:
            rel = zone.xmat.reshape(3, 3).T @ (self.d.body(name).xpos - zone.xpos)
            # 곧게 선 병 중심은 통 가장자리보다 높을 수 있다. 기존 집기 판정과 같은 여유.
            upright_bottle = "bottle" in name and self.d.body(name).xmat.reshape(3, 3)[2, 2] > 0.7
            top = half[2] + 0.06 if upright_bottle else half[2]
            if np.all(np.abs(rel[:2]) <= half[:2]) and -half[2] <= rel[2] <= top:
                collected.append(name)
        result = dict(
            seed=seed, targets=len(self.targets), collected=len(collected),
            grid_cells=int(self.obstacles.size), obstacle_cells=int(self.obstacles.sum()),
            covered_cells=int((self.covered & ~self.obstacles).sum()),
            elapsed_s=self.d.time, mode1_elapsed_s=mode1, mode2_elapsed_s=mode2,
            dock_dist_m=float(np.linalg.norm(self.pose()[0] - self.dock)),
            base_collisions=self.base_collisions, zone_exits=self.zone_exits,
            person_stop_s=[], forbidden_picks=0, lost_items_seen=0, lost_items_photographed=0,
            obstacle_stops=self.stops, initial_positions=initial_positions,
            attempts=attempts, collected_names=collected,
        )
        result["passed"] = judge_full_mode(result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, help="한 판만 실행")
    args = parser.parse_args()
    seeds = range(RUNS) if args.seed is None else [args.seed]
    results = [Episode(seed).run(seed) for seed in seeds]
    output = {"runs": results}
    if len(results) == RUNS:
        output["passed"] = judge_ten_runs(results)
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
