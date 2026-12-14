"""离线 Mock 手绘线稿生成器：
在无需任何 API Key 的情况下，生成结构清晰、带 3 个独立手绘色块与黑线轮廓的暖纸风分镜图，
用于快速验证端到端动态手绘渲染、分区微调与音视频合成效果。
"""
from __future__ import annotations

import hashlib
import math
import random

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import (
    ImageGenerator,
    ImageGenRequest,
    ImageGenResult,
    resolve_dimensions,
)


def _find_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wobbly_line(img: np.ndarray, p1: tuple[int, int], p2: tuple[int, int], color: tuple[int, int, int], thickness: int, rng: random.Random) -> None:
    steps = max(4, int(math.hypot(p2[0] - p1[0], p2[1] - p1[1]) / 18))
    pts = []
    for i in range(steps + 1):
        t = i / steps
        jitter = 0 if i in (0, steps) else rng.randint(-3, 3)
        x = int(p1[0] + (p2[0] - p1[0]) * t + jitter)
        y = int(p1[1] + (p2[1] - p1[1]) * t + rng.randint(-2, 2) if 0 < i < steps else p1[1] + (p2[1] - p1[1]) * t)
        pts.append((x, y))
    for i in range(len(pts) - 1):
        cv2.line(img, pts[i], pts[i + 1], color, thickness, cv2.LINE_AA)


def _draw_sketch_icon(img: np.ndarray, cx: int, cy: int, radius: int, kind: int, fill_bgr: tuple[int, int, int], ink: tuple[int, int, int], rng: random.Random) -> None:
    if kind % 3 == 0:
        # 灯泡/创意图标
        cv2.circle(img, (cx, cy - radius // 6), int(radius * 0.65), fill_bgr, -1, cv2.LINE_AA)
        cv2.circle(img, (cx, cy - radius // 6), int(radius * 0.65), ink, 5, cv2.LINE_AA)
        bw, bh = int(radius * 0.44), int(radius * 0.32)
        cv2.rectangle(img, (cx - bw // 2, cy + radius // 2), (cx + bw // 2, cy + radius // 2 + bh), (210, 215, 220), -1)
        cv2.rectangle(img, (cx - bw // 2, cy + radius // 2), (cx + bw // 2, cy + radius // 2 + bh), ink, 4, cv2.LINE_AA)
        for deg in range(-150, -20, 30):
            rad = math.radians(deg)
            p1 = (int(cx + math.cos(rad) * radius * 0.85), int(cy - radius // 6 + math.sin(rad) * radius * 0.85))
            p2 = (int(cx + math.cos(rad) * radius * 1.12), int(cy - radius // 6 + math.sin(rad) * radius * 1.12))
            _wobbly_line(img, p1, p2, ink, 4, rng)
    elif kind % 3 == 1:
        # 柱状图/流程卡片
        bar_w = int(radius * 0.36)
        heights = [int(radius * 0.65), int(radius * 1.05), int(radius * 1.45)]
        base_y = cy + int(radius * 0.72)
        start_x = cx - int(radius * 0.82)
        for bi, bh in enumerate(heights):
            x0 = start_x + bi * int(bar_w * 1.45)
            y0 = base_y - bh
            cv2.rectangle(img, (x0, y0), (x0 + bar_w, base_y), fill_bgr, -1)
            cv2.rectangle(img, (x0, y0), (x0 + bar_w, base_y), ink, 4, cv2.LINE_AA)
        _wobbly_line(img, (start_x - 18, base_y), (start_x + int(bar_w * 4.4), base_y), ink, 5, rng)
    else:
        # 人物简笔 + 对话气泡
        head_r = int(radius * 0.34)
        hy = cy - int(radius * 0.35)
        cv2.circle(img, (cx, hy), head_r, fill_bgr, -1, cv2.LINE_AA)
        cv2.circle(img, (cx, hy), head_r, ink, 5, cv2.LINE_AA)
        cv2.circle(img, (cx - head_r // 3, hy - 4), 5, ink, -1, cv2.LINE_AA)
        cv2.circle(img, (cx + head_r // 3, hy - 4), 5, ink, -1, cv2.LINE_AA)
        cv2.ellipse(img, (cx, hy + 8), (head_r // 3, head_r // 5), 0, 15, 165, ink, 4, cv2.LINE_AA)
        body_pts = np.array(
            [
                [cx - int(radius * 0.55), cy + int(radius * 0.75)],
                [cx - int(radius * 0.42), cy + int(radius * 0.08)],
                [cx + int(radius * 0.42), cy + int(radius * 0.08)],
                [cx + int(radius * 0.55), cy + int(radius * 0.75)],
            ],
            dtype=np.int32,
        )
        cv2.fillPoly(img, [body_pts], fill_bgr, cv2.LINE_AA)
        cv2.polylines(img, [body_pts], True, ink, 5, cv2.LINE_AA)


class MockSketchImageGenerator(ImageGenerator):
    provider_name = "mock"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        w, h = resolve_dimensions(request.aspect_ratio)
        seed_val = int(hashlib.md5((request.scene_text or request.prompt_zh).encode("utf-8")).hexdigest()[:8], 16)
        rng = random.Random(seed_val)

        # 暖米黄纸张底色 (#F6F1E3 -> BGR: 227, 241, 246)
        canvas = np.full((h, w, 3), (227, 241, 246), dtype=np.uint8)
        ink = (28, 30, 36)
        palettes = [
            [(145, 206, 247), (156, 220, 182), (242, 186, 152)],
            [(168, 224, 248), (180, 198, 245), (170, 230, 210)],
            [(154, 192, 246), (246, 208, 156), (178, 222, 164)],
        ]
        colors = palettes[seed_val % len(palettes)]

        # 根据横竖屏排布 3 个独立的手绘分镜卡片区域
        is_portrait = h > w
        boxes: list[tuple[int, int, int, int]] = []
        if is_portrait:
            margin_x = int(w * 0.10)
            card_w = w - margin_x * 2
            card_h = int(h * 0.25)
            gap = int(h * 0.04)
            top0 = int(h * 0.12)
            for i in range(3):
                y0 = top0 + i * (card_h + gap)
                boxes.append((margin_x, y0, margin_x + card_w, y0 + card_h))
        else:
            margin_x = int(w * 0.05)
            gap = int(w * 0.04)
            card_w = (w - margin_x * 2 - gap * 2) // 3
            card_h = int(h * 0.56)
            y0 = int(h * 0.24)
            for i in range(3):
                x0 = margin_x + i * (card_w + gap)
                boxes.append((x0, y0, x0 + card_w, y0 + card_h))

        # 绘制每个卡片外框 + 内部手绘图形
        for i, (x0, y0, x1, y1) in enumerate(boxes):
            pad = 16
            cv2.rectangle(canvas, (x0 + 6, y0 + 6), (x1 - 6, y1 - 6), (240, 247, 250), -1)
            _wobbly_line(canvas, (x0, y0), (x1, y0), ink, 5, rng)
            _wobbly_line(canvas, (x1, y0), (x1, y1), ink, 5, rng)
            _wobbly_line(canvas, (x1, y1), (x0, y1), ink, 5, rng)
            _wobbly_line(canvas, (x0, y1), (x0, y0), ink, 5, rng)

            cx = (x0 + x1) // 2
            cy = (y0 + y1) // 2 - int((y1 - y0) * 0.06)
            radius = int(min(x1 - x0, y1 - y0) * 0.26)
            _draw_sketch_icon(canvas, cx, cy, radius, seed_val + i, colors[i], ink, rng)

            # 箭头连接相邻卡片
            if i < len(boxes) - 1 and not is_portrait:
                ax0, ay0 = x1 + 8, (y0 + y1) // 2
                ax1 = boxes[i + 1][0] - 8
                _wobbly_line(canvas, (ax0, ay0), (ax1, ay0), ink, 4, rng)
                _wobbly_line(canvas, (ax1 - 16, ay0 - 12), (ax1, ay0), ink, 4, rng)
                _wobbly_line(canvas, (ax1 - 16, ay0 + 12), (ax1, ay0), ink, 4, rng)

        # 用 Pillow 补上清晰手绘风格标题与模块短标签
        pil_img = Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(pil_img)
        title_font = _find_cjk_font(max(24, min(w, h) // 22))
        label_font = _find_cjk_font(max(18, min(w, h) // 32))

        header = f"{request.scene_title or 'Scene'}  [{request.style_id or 'MOCK'}]"
        draw.text((int(w * 0.05), int(h * 0.06)), header, fill=(32, 34, 40), font=title_font)

        snippet = (request.scene_text or "").strip()
        chunk_len = max(6, len(snippet) // 3) if snippet else 0
        for i, (x0, y0, x1, y1) in enumerate(boxes):
            sub = snippet[i * chunk_len : (i + 1) * chunk_len] if chunk_len else f"Step {i + 1}"
            sub = (sub[:12] + "…") if len(sub) > 12 else (sub or f"Step {i + 1}")
            draw.text((x0 + 24, y1 - int((y1 - y0) * 0.16)), f"0{i + 1} · {sub}", fill=(32, 34, 40), font=label_font)

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        pil_img.save(request.output_path, format="PNG")
        return ImageGenResult(
            image_path=request.output_path,
            provider=self.provider_name,
            width=w,
            height=h,
            metadata={"mode": "offline-mock-sketch"},
        )
