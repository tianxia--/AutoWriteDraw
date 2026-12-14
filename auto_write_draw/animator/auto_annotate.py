"""自动语义分区与时间轴标注器：
1. 默认使用本地 CV 视觉前景聚类 + 智能网格回退，自动识别画面中的 2~6 个独立视觉区块；
2. 若配置了 LLM_API_KEY，则可选调用多模态视觉模型按字幕语义精准输出区域框与顺序；
3. 输出完全兼容 srt-whiteboard-animation 的 `<scene>.annotation.json` 格式，可在 Web 预览台随时拖拽精修。
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np

from auto_write_draw.animator.strokes import detect_background_bgr, imread_any
from auto_write_draw.config import AppConfig
from auto_write_draw.models import SceneSpec


def _detect_visual_boxes_cv(image_bgr: np.ndarray, target_count: int = 3) -> list[tuple[int, int, int, int]]:
    """通过背景差分 + 形态学膨胀聚类提取视觉模块外接框 (x, y, w, h)。"""
    h, w = image_bgr.shape[:2]
    bg = detect_background_bgr(image_bgr)
    diff = np.abs(image_bgr.astype(np.int16) - bg.astype(np.int16)).sum(axis=2)
    fg = (diff > 36).astype(np.uint8) * 255

    # 适度膨胀，把同一元素的线条/文字/色块粘合成整体，同时保留区块间缝隙
    k_w = max(9, int(w * 0.022)) | 1
    k_h = max(9, int(h * 0.022)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k_w, k_h))
    dilated = cv2.dilate(fg, kernel, iterations=1)

    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = w * h * 0.015
    raw_boxes: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        bx, by, bw, bh = cv2.boundingRect(cnt)
        if bw * bh >= min_area:
            raw_boxes.append((bx, by, bw, bh))

    # 若单个框几乎覆盖整张画布（如画面连成一片），按长边切分成 target_count 个均衡面板
    if len(raw_boxes) < 2 or any(bw * bh > w * h * 0.72 for _, _, bw, bh in raw_boxes):
        return _fallback_panel_boxes(w, h, count=max(2, min(4, target_count)))

    # 若碎片过多（> 6），合并面积最小者到最近的邻居
    while len(raw_boxes) > 6:
        raw_boxes.sort(key=lambda b: b[2] * b[3])
        small = raw_boxes.pop(0)
        scx, scy = small[0] + small[2] / 2, small[1] + small[3] / 2
        best_i = min(
            range(len(raw_boxes)),
            key=lambda i: (raw_boxes[i][0] + raw_boxes[i][2] / 2 - scx) ** 2
            + (raw_boxes[i][1] + raw_boxes[i][3] / 2 - scy) ** 2,
        )
        t = raw_boxes[best_i]
        nx0 = min(t[0], small[0])
        ny0 = min(t[1], small[1])
        nx1 = max(t[0] + t[2], small[0] + small[2])
        ny1 = max(t[1] + t[3], small[1] + small[3])
        raw_boxes[best_i] = (nx0, ny0, nx1 - nx0, ny1 - ny0)

    # 适当扩边 12px 避免切到描边边缘
    pad = max(8, min(w, h) // 90)
    padded: list[tuple[int, int, int, int]] = []
    for bx, by, bw, bh in raw_boxes:
        x0 = max(0, bx - pad)
        y0 = max(0, by - pad)
        x1 = min(w, bx + bw + pad)
        y1 = min(h, by + bh + pad)
        padded.append((x0, y0, x1 - x0, y1 - y0))

    # 按自然阅读顺序排序：先按行带（每行带占画布高度约 35%），行内从左到右
    band_h = max(1, int(h * 0.35))
    padded.sort(key=lambda b: ((b[1] + b[3] // 2) // band_h, b[0]))
    return padded


def _fallback_panel_boxes(w: int, h: int, count: int = 3) -> list[tuple[int, int, int, int]]:
    boxes: list[tuple[int, int, int, int]] = []
    if h > w:
        # 竖屏：自上而下分区
        step = h // count
        for i in range(count):
            y0 = i * step
            y1 = h if i == count - 1 else (i + 1) * step
            boxes.append((0, y0, w, y1 - y0))
    else:
        # 横屏：从左到右分区
        step = w // count
        for i in range(count):
            x0 = i * step
            x1 = w if i == count - 1 else (i + 1) * step
            boxes.append((x0, 0, x1 - x0, h))
    return boxes


def _try_vlm_annotate(
    image_path: Path,
    w: int,
    h: int,
    scene: SceneSpec,
    cfg: AppConfig,
) -> list[dict[str, Any]] | None:
    """可选：当用户配置了 LLM_API_KEY 时，用视觉大模型识别语义区域与对应字幕。"""
    if not cfg.llm_api_key:
        return None
    try:
        # 压缩到长边 1024 再传给视觉模型，节省 token 且加快响应
        img = imread_any(image_path)
        if img is None:
            return None
        scale = min(1.0, 1024.0 / max(w, h))
        small = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            return None
        b64 = base64.b64encode(buf.tobytes()).decode("ascii")

        cues_desc = "\n".join(
            f"- [{c.start_ms - scene.start_ms}ms ~ {c.end_ms - scene.start_ms}ms] {c.text}"
            for c in scene.cues
        )
        prompt = (
            f"这是一张 {w}x{h} 的手绘分镜插画（总时长 {scene.duration_ms}ms）。\n"
            f"对应口播字幕：\n{cues_desc or scene.text}\n\n"
            "请按叙事先后顺序把画面拆分为 2 到 5 个核心绘制区域，输出纯 JSON 数组，不要包含 markdown 代码块。\n"
            "每项字段：label(中文短名), subtitle(对应的字幕句), x, y, width, height（像素坐标基于原图宽高），"
            "direction(top_to_bottom 或 left_to_right)。"
        )

        payload = {
            "model": cfg.llm_model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                }
            ],
        }
        headers = {"Authorization": f"Bearer {cfg.llm_api_key}"}
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(f"{cfg.llm_base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]

        match = re.search(r"\[[\s\S]*\]", content)
        if not match:
            return None
        items = json.loads(match.group(0))
        if not isinstance(items, list) or not items:
            return None
        return items
    except Exception:
        return None


def _assign_timings_and_subtitles(
    raw_regions: list[dict[str, Any]],
    scene: SceneSpec,
    w: int,
    h: int,
) -> list[dict[str, Any]]:
    """把分幕内的字幕起止时间均匀/语义对齐地分配到每个区域元素。"""
    n = len(raw_regions)
    total_ms = max(1500, scene.duration_ms)
    # 末段保留约 8%（至少 350ms、最多 1200ms）作为完整画面凝视停留，确保与音频总长严丝合缝
    gaze_ms = min(1200, max(350, int(total_ms * 0.08)))
    lead_in_ms = min(200, int(total_ms * 0.02))
    usable_ms = max(800, total_ms - lead_in_ms - gaze_ms)

    cues = scene.cues
    elements: list[dict[str, Any]] = []

    for i, item in enumerate(raw_regions):
        rx = max(0, min(w - 20, int(round(item["x"]))))
        ry = max(0, min(h - 20, int(round(item["y"]))))
        rw = max(20, min(w - rx, int(round(item["width"]))))
        rh = max(20, min(h - ry, int(round(item["height"]))))

        # 对应子字幕切片
        sub_text = str(item.get("subtitle", "")).strip()
        if cues:
            c_start_idx = (i * len(cues)) // n
            c_end_idx = ((i + 1) * len(cues)) // n
            slice_cues = cues[c_start_idx : max(c_start_idx + 1, c_end_idx)]
            if not sub_text:
                sub_text = " ".join(c.text for c in slice_cues).strip()
            # 优先参考字幕相对时间
            rel_start = max(0, slice_cues[0].start_ms - scene.start_ms)
            rel_end = max(rel_start + 500, slice_cues[-1].end_ms - scene.start_ms)
            # 限制在安全区间内，保证顺序严格递增且不越界
            slot_start = lead_in_ms + int(usable_ms * i / n)
            slot_end = lead_in_ms + int(usable_ms * (i + 1) / n)
            start_ms = int(0.55 * rel_start + 0.45 * slot_start)
            end_ms = int(0.55 * min(rel_end, total_ms - gaze_ms) + 0.45 * slot_end)
            if elements:
                prev_end = elements[-1]["reveal"]["startMs"] + elements[-1]["reveal"]["durationMs"]
                start_ms = max(start_ms, prev_end)
            dur_ms = max(450, min(end_ms - start_ms, total_ms - gaze_ms - start_ms))
        else:
            start_ms = lead_in_ms + int(usable_ms * i / n)
            end_ms = lead_in_ms + int(usable_ms * (i + 1) / n)
            dur_ms = max(450, end_ms - start_ms)
            if not sub_text:
                sub_text = scene.text

        direction = item.get("direction") or ("left_to_right" if rw > rh * 1.4 else "top_to_bottom")
        if direction == "left_to_right":
            hand_start, hand_end = [rx, ry + rh // 2], [rx + rw, ry + rh // 2]
        else:
            hand_start, hand_end = [rx + rw // 2, ry], [rx + rw // 2, ry + rh]

        elements.append(
            {
                "id": f"region_{i + 1}",
                "label": str(item.get("label") or f"模块 {i + 1}"),
                "sequence": i + 1,
                "narrativeRole": item.get("narrativeRole", f"叙事节点 {i + 1}"),
                "subtitle": sub_text,
                "type": item.get("type", "structure"),
                "region": {"x": rx, "y": ry, "width": rw, "height": rh},
                "reveal": {
                    "direction": direction,
                    "startMs": int(start_ms),
                    "durationMs": int(dur_ms),
                    "maskPaddingPx": 20,
                    "protectedRegions": [],
                },
                "handPath": {
                    "start": hand_start,
                    "end": hand_end,
                    "easing": "easeInOut",
                },
            }
        )

    return elements


def auto_annotate_scene(
    image_path: Path,
    scene: SceneSpec,
    annotation_out: Path,
    cfg: AppConfig,
    use_vlm: bool = True,
) -> dict[str, Any]:
    """为单幕图片自动生成 `.annotation.json` 并落盘。"""
    img = imread_any(image_path)
    if img is None:
        raise FileNotFoundError(f"无法读取场景图片: {image_path}")
    h, w = img.shape[:2]

    raw_regions: list[dict[str, Any]] | None = None
    if use_vlm and cfg.llm_api_key:
        raw_regions = _try_vlm_annotate(image_path, w, h, scene, cfg)

    if not raw_regions:
        target_count = max(2, min(4, len(scene.cues) or 3))
        boxes = _detect_visual_boxes_cv(img, target_count=target_count)
        raw_regions = [
            {
                "label": f"区域 {i + 1}",
                "x": bx,
                "y": by,
                "width": bw,
                "height": bh,
            }
            for i, (bx, by, bw, bh) in enumerate(boxes)
        ]

    elements = _assign_timings_and_subtitles(raw_regions, scene, w, h)
    doc: dict[str, Any] = {
        "sceneId": scene.scene_id,
        "canvas": {"width": w, "height": h},
        "storyBasis": scene.text,
        "sceneDurationMs": scene.duration_ms,
        "elements": elements,
    }
    annotation_out.parent.mkdir(parents=True, exist_ok=True)
    annotation_out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc
