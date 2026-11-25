"""D07 장면 구성표 확인 코드 — scenes/gym_v2.xml 이 docs/scene.md 표와 같은지 숫자로 본다.

    uv run python src/checks/scene_v2_check.py            # 기본 scenes/gym_v2.xml
    uv run python src/checks/scene_v2_check.py scenes/gym_v2.xml

출력 첫 줄이 교안 p15 형식의 요약('쓰레기 개수 질량합')이고, 그 아래가 묶음별 개수·질량,
1 s(500 스텝) 뒤 움직인 물체(겹쳐 튀는 물체 찾기), 요구사항에는 있으나 장면에 아직 없는 요소다.
장면은 고치지 않는다(읽기만).
"""
import sys

import mujoco
import numpy as np

sys.path.insert(0, "src/checks")
from sweep_measure import obstacle_cells  # noqa: E402  (커버리지 분모에서 빼는 장애물 칸, C-18)

path = sys.argv[1] if len(sys.argv) > 1 else "scenes/gym_v2.xml"
m = mujoco.MjModel.from_xml_path(path)
d = mujoco.MjData(m)
mujoco.mj_forward(m, d)

bodies = {m.body(i).name: i for i in range(m.nbody)}
mass = lambda n: float(m.body_subtreemass[bodies[n]])  # noqa: E731

GROUPS = {  # docs/scene.md 표 2와 같은 묶음
    "벤치 구역": ["litter_bottle1", "litter_bottle2", "litter_can1", "litter_bottle3", "litter_cup1"],
    "코트 구석": ["litter_can2", "litter_bottle4", "litter_cup2"],
    "코트 안 떨어진 것": ["litter_stray_can"],
    "창문틀 (R-05 빠짐)": ["litter_ledge_can", "litter_ledge_bottle"],
}
litter = [n for n in bodies if n.startswith("litter_")]
grouped = [n for g in GROUPS.values() for n in g]
assert sorted(litter) == sorted(grouped), f"묶음에 없는 쓰레기: {set(litter) ^ set(grouped)}"

total = sum(mass(n) for n in litter)
print(f"{len(litter)} {round(total, 3)}")  # 교안 p15 형식 — 기대 '11 0.2'
for g, names in GROUPS.items():
    print(f"  {g}: {len(names)}개, 질량 합 {sum(mass(n) for n in names):.3f} kg")
print(f"  가장 무거운 쓰레기 {max(mass(n) for n in litter):.3f} kg (물이 남은 병 문턱 0.1 kg, R-11)")

obst = [n for n in bodies if n.startswith("obstacle_")]
free = [n for n in obst if m.jnt_type[m.body_jntadr[bodies[n]]] == mujoco.mjtJoint.mjJNT_FREE
        if m.body_jntnum[bodies[n]] > 0]
print(f"장애물 {len(obst)}개: {', '.join(obst)} (움직이는 것: {', '.join(free) or '없음'})")
print(f"로봇 질량 {mass('robot'):.3f} kg, 옆 통 {mass('bin'):.3f} kg")
print("판정 영역 site:", ", ".join(m.site(i).name for i in range(m.nsite)))
print("판정 영역 geom (충돌 없음):", ", ".join(
    m.geom(g).name for g in range(m.ngeom)
    if m.geom(g).name.startswith(("pad_", "brush_")) and m.geom_contype[g] == 0))
print("카메라:", ", ".join(m.camera(i).name for i in range(m.ncam)), f"/ 센서 {m.nsensor}개")
print("액추에이터:", ", ".join(m.actuator(i).name for i in range(m.nu)))

# 커버리지 격자 (5 cm, 장면 5 m × 3 m)
xs = np.arange(-2.5 + 0.025, 2.5, 0.05)
ys = np.arange(-1.5 + 0.025, 1.5, 0.05)
oc = int(obstacle_cells(m, d, xs, ys).sum())
print(f"커버리지 격자 {len(xs)} × {len(ys)} = {len(xs) * len(ys)}칸, 장애물 칸 {oc}, 분모 {len(xs) * len(ys) - oc}칸")

# 1 s 놓아 두고 움직인 것 — 겹쳐 튀는 물체는 오류 없이 일어나므로 숫자로 본다
p0 = {n: d.xpos[bodies[n]].copy() for n in litter + obst + ["robot"]}
for _ in range(500):
    mujoco.mj_step(m, d)
moved = {n: float(np.linalg.norm(d.xpos[bodies[n]] - p0[n])) for n in p0}
over = {n: round(v, 4) for n, v in moved.items() if v > 0.01}
print(f"1 s 뒤 1 cm 넘게 움직인 것: {over or '없음'} (가장 큰 이동 {max(moved.values()) * 1000:.1f} mm)")

# 요구사항에는 있으나 장면에 아직 없는 요소 (docs/scene.md 5절)
want = {
    "구겨진 봉지 (R-19, 장면 v1 예정)": lambda n: "bag" in n and n.startswith("litter_"),
    "납작한 큰 봉지 (R-19)": lambda n: "flat" in n,
    "사람 대역 (R-01·R-09)": lambda n: n.startswith("person"),
    "분실물 대역 (R-17)": lambda n: n.startswith("lost"),
    "물이 남은 병 (R-11)": lambda n: n.startswith("litter_") and mass(n) > 0.1,
}
for k, f in want.items():
    print(f"  없음 확인 — {k}: {sum(1 for n in bodies if f(n))}개")
sites = [m.site(i).name for i in range(m.nsite)]
print(f"  없음 확인 — 충전 자리 site: {'있음' if any('dock' in s for s in sites) else '없음'}"
      f", 운행 구역 site: {'있음' if any('zone_drive' in s for s in sites) else '없음'}")
