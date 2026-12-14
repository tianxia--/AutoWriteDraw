"""漫画分格检测与儿童绘本视觉分区检测器：
- comic（漫画模式）：识别画格之间的白色/黑色沟槽（gutter）与画格轮廓，
  支持 LTR（美漫/国漫，从左到右）与 RTL（日漫，从右到左）阅读顺序排序；
- picturebook（儿童绘本模式）：结合背景纸色差分与自然构图（前景聚类 / 左中右叙事切分），
  确保整页插画按视觉焦点自然推进。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from auto_write_draw.animator.strokes import detect_background_bgr, imread_any


@dataclass
class PanelBox:
    index: int
    label: str
    x: int
    y: int
    width: int
    height: int
    direction: str = "top_to_bottom"


def _sort_panels_reading_order(
    boxes: list[tuple[int, int, int, int]],
    canvas_h: int,
    reading_order: str = "ltr",
) -> list[tuple[int, int, int, int]]:
    """
    按漫画/绘本阅读顺序排序画格：
    先按纵坐标聚成行带（row bands），行带自上而下；
    同一行带内按 LTR（x 递增）或 RTL（x 递减）排序。
    """
    if not boxes:
        return []
    # 先按顶边 y 排序，再把纵向重叠度高的格归为同一行带
    by_top = sorted(boxes, key=lambda b: (b[1], b[0]))
    rows: list[list[tuple[int, int, int, int]]] = []
    for box in by_top:
        bx, by, bw, bh = box
        cy = by + bh / 2.0
        placed = False
        for row in rows:
            r_top = min(r[1] for r in row)
            r_bot = max(r[1] + r[3] for r in row)
            # 中心点落入当前行带，或与行带纵向重叠超过 35%
            overlap = min(by + bh, r_bot) - max(by, r_top)
            if (r_top <= cy <= r_bot) or (overlap > min(bh, r_bot - r_top) * 0.35):
                row.append(box)
                placed = True
                break
        if not placed:
            rows.append([box])

    rows.sort(key=lambda row: min(r[1] for r in row))
    reverse_x = reading_order.lower() == "rtl"
    ordered: list[tuple[int, int, int, int]] = []
    for row in rows:
        row.sort(key=lambda b: b[0], reverse=reverse_x)
        ordered.extend(row)
    return ordered


def _filter_nested_boxes(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """去除被其他更大画格完全包含的内部小轮廓（例如画格内的人物或对话气泡）。"""
    kept: list[tuple[int, int, int, int]] = []
    sorted_desc = sorted(boxes, key=lambda b: b[2] * b[3], reverse=True)
    for bx, by, bw, bh in sorted_desc:
        inside = False
        for kx, ky, kw, kh in kept:
            if bx >= kx - 8 and by >= ky - 8 and (bx + bw) <= (kx + kw + 8) and (by + bh) <= (ky + kh + 8):
                inside = True
                break
        if not inside:
            kept.append((bx, by, bw, bh))
    return kept


def _detect_comic_panels(image_bgr: np.ndarray, reading_order: str = "ltr") -> list[tuple[int, int, int, int]]:
    """通过沟槽掩码与外部轮廓检测漫画独立画格。"""
    h, w = image_bgr.shape[:2]
    bg = detect_background_bgr(image_bgr)
    diff = np.abs(image_bgr.astype(np.int16) - bg.astype(np.int16)).sum(axis=2)

    # 非纸面底色区域（含画格边框和格内内容）
    content = (diff > 28).astype(np.uint8) * 255
    # 轻微闭运算连接画格边框的微小断裂，但不跨越画格沟槽
    close_k = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(content, cv2.MORPH_CLOSE, close_k, iterations=1)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = w * h * 0.035
    max_area = w * h * 0.88
    raw: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        bx, by, bw, bh = cv2.boundingRect(cnt)
        area = bw * bh
        if min_area <= area <= max_area and bw >= w * 0.14 and bh >= h * 0.10:
            raw.append((bx, by, bw, bh))

    raw = _filter_nested_boxes(raw)

    # 若轮廓法没检出 >= 2 个画格（例如无白边满出血漫画），尝试基于行列白/黑沟槽投影切分
    if len(raw) < 2:
        raw = _gutter_projection_split(image_bgr)

    if len(raw) < 2:
        return _fallback_story_zones(w, h, reading_order=reading_order)

    # 控制单页最多 8 格（避免过于碎裂）
    if len(raw) > 8:
        raw.sort(key=lambda b: b[2] * b[3], reverse=True)
        raw = raw[:8]

    return _sort_panels_reading_order(raw, h, reading_order=reading_order)


def _gutter_projection_split(image_bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
    """检测整行/整列近均一色沟槽（gutter）来切分漫画分格。"""
    h, w = image_bgr.shape[:2]
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    # 每行标准差很小（说明整行几乎纯白或纯黑，是水平分格沟槽）
    row_std = gray.std(axis=1)
    gutter_rows = row_std < 12.0

    # 找到非沟槽的水平条带
    bands: list[tuple[int, int]] = []
    start: int | None = None
    for y in range(h):
        if not gutter_rows[y] and start is None:
            start = y
        elif gutter_rows[y] and start is not None:
            if y - start >= int(h * 0.12):
                bands.append((start, y))
            start = None
    if start is not None and h - start >= int(h * 0.12):
        bands.append((start, h))

    if len(bands) < 2:
        return []

    boxes: list[tuple[int, int, int, int]] = []
    for y0, y1 in bands:
        strip = gray[y0:y1, :]
        col_std = strip.std(axis=0)
        gutter_cols = col_std < 12.0
        c_start: int | None = None
        sub_cols: list[tuple[int, int]] = []
        for x in range(w):
            if not gutter_cols[x] and c_start is None:
                c_start = x
            elif gutter_cols[x] and c_start is not None:
                if x - c_start >= int(w * 0.16):
                    sub_cols.append((c_start, x))
                c_start = None
        if c_start is not None and w - c_start >= int(w * 0.16):
            sub_cols.append((c_start, w))

        if sub_cols:
            for x0, x1 in sub_cols:
                boxes.append((x0, y0, x1 - x0, y1 - y0))
        else:
            boxes.append((0, y0, w, y1 - y0))
    return boxes


def _detect_picturebook_zones(image_bgr: np.ndarray, reading_order: str = "ltr") -> list[tuple[int, int, int, int]]:
    """
    儿童绘本插画分区策略：
    绘本通常是整幅跨页或带留白的完整插图，优先通过前景团块识别 2~4 个主体区；
    如果是满画幅水彩插画，则按优雅的 2~3 段叙事分区推进。
    """
    h, w = image_bgr.shape[:2]
    bg = detect_background_bgr(image_bgr)
    diff = np.abs(image_bgr.astype(np.int16) - bg.astype(np.int16)).sum(axis=2)
    fg = (diff > 34).astype(np.uint8) * 255

    k_w = max(11, int(w * 0.026)) | 1
    k_h = max(11, int(h * 0.026)) | 1
    dilated = cv2.dilate(fg, cv2.getStructuringElement(cv2.MORPH_RECT, (k_w, k_h)), iterations=1)
    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    min_area = w * h * 0.025
    raw: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        bx, by, bw, bh = cv2.boundingRect(cnt)
        if bw * bh >= min_area:
            raw.append((bx, by, bw, bh))

    raw = _filter_nested_boxes(raw)
    if len(raw) < 2 or any(bw * bh > w * h * 0.72 for _, _, bw, bh in raw):
        return _fallback_story_zones(w, h, reading_order=reading_order)

    if len(raw) > 4:
        raw.sort(key=lambda b: b[2] * b[3], reverse=True)
        raw = raw[:4]

    pad = max(8, min(w, h) // 80)
    padded = [
        (max(0, bx - pad), max(0, by - pad), min(w, bx + bw + pad) - max(0, bx - pad), min(h, by + bh + pad) - max(0, by - pad))
        for bx, by, bw, bh in raw
    ]
    return _sort_panels_reading_order(padded, h, reading_order=reading_order)


def _fallback_story_zones(w: int, h: int, reading_order: str = "ltr") -> list[tuple[int, int, int, int]]:
    """当满画幅插画无法按白边拆出独立区块时的优雅默认分格。"""
    if w >= h:
        # 横版绘本：左 / 中 / 右 3 段叙事推进
        count = 3
        step = w // count
        boxes = [(i * step, 0, (w - i * step) if i == count - 1 else step, h) for i in range(count)]
        if reading_order.lower() == "rtl":
            boxes.reverse()
        return boxes
    # 竖版单页漫画/绘本：上 / 中 / 下 3 段推进
    count = 3
    step = h // count
    return [(0, i * step, w, (h - i * step) if i == count - 1 else step) for i in range(count)]


def detect_page_panels(
    image_path: Path,
    *,
    book_type: str = "picturebook",
    reading_order: str = "ltr",
) -> list[PanelBox]:
    """检测单页漫画/绘本的有序视觉分格列表。"""
    img = imread_any(image_path)
    if img is None:
        raise FileNotFoundError(f"无法读取书籍页面图片: {image_path}")

    if book_type.lower() == "comic":
        boxes = _detect_comic_panels(img, reading_order=reading_order)
        prefix = "画格"
    else:
        boxes = _detect_picturebook_zones(img, reading_order=reading_order)
        prefix = "画面区"

    result: list[PanelBox] = []
    for idx, (bx, by, bw, bh) in enumerate(boxes, start=1):
        direction = "left_to_right" if bw > bh * 1.35 else "top_to_bottom"
        result.append(
            PanelBox(
                index=idx,
                label=f"{prefix} {idx}",
                x=int(bx),
                y=int(by),
                width=int(bw),
                height=int(bh),
                direction=direction,
            )
        )
    return result
