"""D07 장면 v2 스크린샷 3장 (docs/scene.md 4절).

    uv run --with pillow python src/checks/render_scene_v2.py

  docs/img/scene_v2_overview.png  비스듬히 본 장면 전체 (팔은 크래들에 접은 자세 STOW_WIDE)
  docs/img/scene_v2_top.png       위에서 본 장면 + 표시(쓰레기 묶음, 충전 자리, 커버리지 격자 범위, 정지 거리)
  docs/img/scene_v2_robot.png     로봇 가까이(판정 영역 보이게) + 앞 기둥 깊이 카메라(depth_cam) 화면

장면 파일은 고치지 않는다. 그림 위 표시는 PIL로 덧그린 것이고 장면에는 없다.
"""
import sys
from pathlib import Path

import mujoco
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, "scripts")
from build_robot_v2 import STOW_WIDE  # noqa: E402

SCENE = "scenes/gym_v2.xml"
OUT = Path("docs/img")
ARM = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll"]
DOCK = (-0.6, 0.2)   # 충전 자리 = 시작 자리 (src/checks/sweep_measure.py DOCK, 장면에는 표시 없음 — 가정)
FONT_PATHS = ["/System/Library/Fonts/AppleSDGothicNeo.ttc", "/System/Library/Fonts/Supplemental/AppleGothic.ttf"]


def font(sz):
    for p in FONT_PATHS:
        if Path(p).exists():
            return ImageFont.truetype(p, sz)
    return ImageFont.load_default()


def load():
    m = mujoco.MjModel.from_xml_path(SCENE)
    d = mujoco.MjData(m)
    for n, v in zip(ARM, STOW_WIDE):
        d.qpos[m.jnt_qposadr[m.joint("arm_" + n).id]] = v
        d.ctrl[m.actuator("arm_" + n).id] = v
    mujoco.mj_forward(m, d)
    for _ in range(300):   # 0.6 s 안정화
        mujoco.mj_step(m, d)
    return m, d


def render(m, d, w, h, cam, sites=True):
    opt = mujoco.MjvOption()
    opt.sitegroup[:] = 1 if sites else 0
    opt.frame = mujoco.mjtFrame.mjFRAME_NONE
    r = mujoco.Renderer(m, h, w)
    r.update_scene(d, cam, opt)
    return Image.fromarray(r.render())


def free_cam(lookat, dist, az, el):
    c = mujoco.MjvCamera()
    c.lookat[:] = lookat; c.distance = dist; c.azimuth = az; c.elevation = el
    return c


def tag(dr, xy, text, f, fill=(255, 255, 255), bg=(0, 0, 0, 160)):
    bb = dr.textbbox(xy, text, font=f)
    dr.rounded_rectangle((bb[0] - 6, bb[1] - 4, bb[2] + 6, bb[3] + 4), 6, fill=bg)
    dr.text(xy, text, font=f, fill=fill)


def overview(m, d):
    im = render(m, d, 1600, 1000, free_cam([0.0, 0.3, 0.4], 5.4, 62, -32), sites=False)
    dr = ImageDraw.Draw(im, "RGBA")
    tag(dr, (20, 16), "장면 v2 (scenes/gym_v2.xml) — 코트 일부 5 m × 3 m + robot_v2 (wide_side)", font(30))
    im.save(OUT / "scene_v2_overview.png")


def top(m, d):
    W, H, EXT = 1600, 1000, 3.3          # 세로 3.3 m가 화면 높이 (바닥 z = 0 기준)
    fovy = m.vis.global_.fovy            # 자유 카메라 세로 시야각 (deg)
    dist = EXT / 2 / np.tan(np.deg2rad(fovy) / 2)
    cx, cy = 0.0, 0.0
    im = render(m, d, W, H, free_cam([cx, cy, 0.0], dist, 90, -90), sites=True)
    # 자유 카메라 azimuth 90 · elevation −90: 화면 위 = +y, 오른쪽 = +x. 바닥 점만 이 비율로 맞는다(벽 윗부분은 원근으로 커짐)
    s = H / EXT                          # px / m (바닥)
    px = lambda x, y: (W / 2 + (x - cx) * s, H / 2 - (y - cy) * s)  # noqa: E731
    dr = ImageDraw.Draw(im, "RGBA")
    f, fs = font(26), font(22)
    # 커버리지 격자 범위 (바닥 5 m × 3 m, 5 cm 칸 6,000)
    dr.rectangle((*px(-2.5, 1.5), *px(2.5, -1.5)), outline=(40, 40, 40, 255), width=3)
    # 쓰레기 묶음 (장면 배치로 본 범위, 핫스폿 좌표는 아직 정하지 않음)
    groups = {"벤치 구역 쓰레기 5": ["litter_bottle1", "litter_bottle2", "litter_can1", "litter_bottle3", "litter_cup1"],
              "코트 구석 쓰레기 3": ["litter_can2", "litter_bottle4", "litter_cup2"],
              "창문틀 2 (R-05 빠짐)": ["litter_ledge_can", "litter_ledge_bottle"],
              "코트 안 1": ["litter_stray_can"]}
    for k, (label, names) in enumerate(groups.items()):
        P = np.array([d.xpos[m.body(n).id][:2] for n in names])
        lo, hi = P.min(0) - 0.12, P.max(0) + 0.12
        col = [(230, 120, 0, 255), (230, 120, 0, 255), (120, 120, 120, 255), (230, 120, 0, 255)][k]
        dr.rectangle((*px(lo[0], hi[1]), *px(hi[0], lo[1])), outline=col, width=4)
        a = px(lo[0], hi[1]) if k != 1 else px(lo[0] - 1.05, hi[1])   # 구석 묶음은 오른쪽 끝이라 왼쪽에 적음
        tag(dr, (a[0] + 8, a[1] + 8), label, fs)
    # 충전 자리 (반경 0.1 m, 가정) — 시작 자리와 같음
    a, b = px(DOCK[0] - 0.1, DOCK[1] + 0.1), px(DOCK[0] + 0.1, DOCK[1] - 0.1)
    dr.ellipse((*a, *b), outline=(0, 120, 255, 255), width=4)
    q = px(DOCK[0] - 1.6, DOCK[1] - 0.25)
    tag(dr, q, "충전 자리 = 시작 자리 (반경 0.1 m, 가정)", fs)
    # 사람 정지 영역: 앞쪽 ±60°, 1 m (R-09) / 장애물 정지 명령 0.50 m (C-23) — 로봇 원점 기준 그림
    rx, ry = d.xpos[m.body("robot").id][:2]
    for rad, col, txt in ((1.0, (220, 30, 30, 255), "사람 정지 ±60°·1 m (R-09)"),
                          (0.5, (240, 200, 0, 255), "정지 명령 0.50 m (C-23·C-32)")):
        a, b = px(rx - rad, ry + rad), px(rx + rad, ry - rad)
        dr.pieslice((*a, *b), -60, 60, outline=col, width=4)   # PIL 각도: 화면 오른쪽(+x)에서 시계 방향
        e = px(rx + rad * 0.5, ry - rad * 0.87) if rad < 1 else px(rx - 0.75, ry - 0.95)
        tag(dr, (e[0] + 10, e[1] - 10), txt, fs)
    tag(dr, (20, 16), "위에서 본 장면 v2 — 오른쪽 = +x(끝 벽), 위 = +y(벤치·옆 벽), 덧그린 표시는 장면에 없음", f)
    im.save(OUT / "scene_v2_top.png")


def robot(m, d):
    left = render(m, d, 900, 700, free_cam(list(d.xpos[m.body("robot").id][:2]) + [0.12], 1.0, 215, -32), sites=True)
    r = mujoco.Renderer(m, 700, 900)
    r.update_scene(d, "depth_cam")
    right = Image.fromarray(r.render())
    canvas = Image.new("RGB", (1800, 700), "white")
    canvas.paste(left, (0, 0)); canvas.paste(right, (900, 0))
    dr = ImageDraw.Draw(canvas, "RGBA")
    fs = font(22)
    tag(dr, (16, 14), "robot_v2 시작 자리, 팔 접음 — 옆솔(주황)·뒤 패드(초록)·옆 통(노랑)", fs)
    tag(dr, (916, 14), "depth_cam 화면 (앞 기둥 0.25 m, 아래로 35°, 세로 시야 58°)", fs)
    canvas.save(OUT / "scene_v2_robot.png")


if __name__ == "__main__":
    m, d = load()
    overview(m, d); top(m, d); robot(m, d)
    print("saved", *(OUT / f"scene_v2_{k}.png" for k in ("overview", "top", "robot")))
