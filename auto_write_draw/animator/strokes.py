"""笔迹提取、聚类排序、骨架追踪与笔尖叠加核心算法。
融合改进自 geeklee/srt-whiteboard-animation/scripts/stream_render.py。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

_SKEL_NEIGHBORS_8 = [
    (-1, -1), (0, -1), (1, -1),
    (-1, 0),           (1, 0),
    (-1, 1),  (0, 1),  (1, 1),
]


def imread_any(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """读取图片，兼容包含中文/空格的路径。"""
    raw = np.fromfile(str(path), dtype=np.uint8)
    if raw.size == 0:
        return None
    return cv2.imdecode(raw, flags)


def hex_to_bgr(hex_color: str) -> np.ndarray:
    digits = hex_color.lstrip("#")
    if len(digits) != 6:
        raise ValueError(f"非法十六进制颜色值: {hex_color}")
    r = int(digits[0:2], 16)
    g = int(digits[2:4], 16)
    b = int(digits[4:6], 16)
    return np.array([b, g, r], dtype=np.uint8)


def detect_background_bgr(image_bgr: np.ndarray) -> np.ndarray:
    """采样图像四角与边缘中位数，自动识别画布纸张底色（支持任意 handraw-style 底色）。"""
    h, w = image_bgr.shape[:2]
    margin = max(4, min(h, w) // 45)
    patches = [
        image_bgr[:margin, :margin],
        image_bgr[:margin, -margin:],
        image_bgr[-margin:, :margin],
        image_bgr[-margin:, -margin:],
    ]
    med = np.median(np.concatenate([p.reshape(-1, 3) for p in patches], axis=0), axis=0)
    return np.clip(np.round(med), 0, 255).astype(np.uint8)


def bounding_box(mask: np.ndarray) -> tuple[tuple[int, int], tuple[int, int]]:
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return (0, 0), (0, 0)
    return (int(xs.min()), int(ys.min())), (int(xs.max()), int(ys.max()))


# ──────────────────────────────────────────────────────────────
# 网格分块与墨迹流聚类
# ──────────────────────────────────────────────────────────────
def to_grid_blocks(image: np.ndarray, edge: int) -> np.ndarray:
    image = np.ascontiguousarray(image)
    h, w = image.shape[:2]
    if h % edge or w % edge:
        raise ValueError(f"图像尺寸 {w}x{h} 必须是 {edge} 的整数倍")
    rows, cols = h // edge, w // edge
    if image.ndim == 2:
        return image.reshape(rows, edge, cols, edge).transpose(0, 2, 1, 3)
    return image.reshape(rows, edge, cols, edge, image.shape[2]).transpose(0, 2, 1, 3, 4)


def active_grid_mask(threshold_map: np.ndarray, edge: int, threshold: int) -> np.ndarray:
    blocks = to_grid_blocks(threshold_map, edge)
    return np.any(blocks < threshold, axis=(2, 3))


def _bounds(cells: Sequence[tuple[int, int]]) -> tuple[int, int, int, int]:
    rows = [r for r, _ in cells]
    cols = [c for _, c in cells]
    return min(rows), min(cols), max(rows), max(cols)


def _merge_small_components(
    components: list[list[tuple[int, int]]],
    merge_threshold: int,
) -> list[list[tuple[int, int]]]:
    if not components:
        return components
    big = [c for c in components if len(c) > merge_threshold]
    small = [c for c in components if len(c) <= merge_threshold]
    if not small or not big:
        return components

    centroids = [
        (sum(r for r, _ in cells) / len(cells), sum(c for _, c in cells) / len(cells))
        for cells in big
    ]
    merged = [list(cells) for cells in big]
    for cells in small:
        cr = sum(r for r, _ in cells) / len(cells)
        cc = sum(c for _, c in cells) / len(cells)
        best = min(range(len(big)), key=lambda i: (centroids[i][0] - cr) ** 2 + (centroids[i][1] - cc) ** 2)
        merged[best].extend(cells)
    return merged


def _split_bridge_component(cells: list[tuple[int, int]], min_side_cells: int = 20) -> list[list[tuple[int, int]]]:
    if len(cells) < min_side_cells * 2:
        return [cells]
    min_r, min_c, max_r, max_c = _bounds(cells)
    h, w = max_r - min_r + 1, max_c - min_c + 1
    if w < 16 or h < 10:
        return [cells]

    counts = {col: 0 for col in range(min_c, max_c + 1)}
    for _, col in cells:
        counts[col] += 1
    valley_limit = max(3, int(np.ceil(h * 0.30)))
    edge_guard = 4
    valleys: list[tuple[int, int]] = []
    start: int | None = None
    for col in range(min_c, max_c + 2):
        low = col <= max_c and counts[col] <= valley_limit
        if low and start is None:
            start = col
        elif not low and start is not None:
            end = col - 1
            if end - start + 1 >= 2 and start > min_c + edge_guard and end < max_c - edge_guard:
                valleys.append((start, end))
            start = None
    if not valleys:
        return [cells]

    start, end = max(valleys, key=lambda band: (band[1] - band[0], -band[0]))
    cut = (start + end) // 2
    left = [c for c in cells if c[1] <= cut]
    right = [c for c in cells if c[1] > cut]
    if len(left) < min_side_cells or len(right) < min_side_cells:
        return [cells]
    return _split_bridge_component(left, min_side_cells) + _split_bridge_component(right, min_side_cells)


def _boxes_touch(a: tuple[int, int, int, int], b: tuple[int, int, int, int], margin: int = 2) -> bool:
    return not (
        a[3] + margin < b[1]
        or b[3] + margin < a[1]
        or a[2] + margin < b[0]
        or b[2] + margin < a[0]
    )


def _density_seed(cells: Sequence[tuple[int, int]], radius: int = 2) -> tuple[int, int]:
    cell_set = set(cells)
    best = cells[0]
    best_score = -1
    for r, c in cells:
        score = sum(
            1
            for dr in range(-radius, radius + 1)
            for dc in range(-radius, radius + 1)
            if (r + dr, c + dc) in cell_set
        )
        if score > best_score:
            best_score = score
            best = (r, c)
    return best


def _gradient_walk(cells: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    if not cells:
        return []
    cell_set = set(cells)
    seed = _density_seed(cells)
    visited: set[tuple[int, int]] = {seed}
    path: list[tuple[int, int]] = [seed]
    current = seed
    prev_dir = (0, 0)

    while len(visited) < len(cells):
        neighbors = [
            (r, c)
            for dr in (-1, 0, 1)
            for dc in (-1, 0, 1)
            if (dr or dc)
            and (r := current[0] + dr, c := current[1] + dc) in cell_set
            and (r, c) not in visited
        ]
        if neighbors:
            def cost(cell: tuple[int, int]) -> tuple:
                local = sum(
                    1
                    for dr in (-1, 0, 1)
                    for dc in (-1, 0, 1)
                    if (cell[0] + dr, cell[1] + dc) in cell_set
                    and (cell[0] + dr, cell[1] + dc) not in visited
                )
                step = (cell[0] - current[0], cell[1] - current[1])
                turn = (step[0] - prev_dir[0]) ** 2 + (step[1] - prev_dir[1]) ** 2
                return (-local, turn, cell[0], cell[1])

            nxt = min(neighbors, key=cost)
        else:
            unvisited = [c for c in cells if c not in visited]
            nxt = min(
                unvisited,
                key=lambda c: ((c[0] - current[0]) ** 2 + (c[1] - current[1]) ** 2, c[0], c[1]),
            )

        prev_dir = (nxt[0] - current[0], nxt[1] - current[1])
        path.append(nxt)
        visited.add(nxt)
        current = nxt
    return path


def _nearest_neighbor_order(cells: Sequence[tuple[int, int]], seed: tuple[int, int]) -> list[tuple[int, int]]:
    if not cells:
        return []
    remaining = list(cells)
    ordered: list[tuple[int, int]] = []
    current = seed if seed in remaining else remaining[0]
    while remaining:
        ordered.append(current)
        remaining.remove(current)
        if not remaining:
            break
        last = ordered[-1]
        current = min(remaining, key=lambda c: (c[0] - last[0]) ** 2 + (c[1] - last[1]) ** 2)
    return ordered


def _text_scan_order(cells: Sequence[tuple[int, int]], segment_cols: int = 4) -> list[tuple[int, int]]:
    if not cells:
        return []
    segment_cols = max(1, segment_cols)
    left_col = min(c for _, c in cells)
    buckets: dict[int, list[tuple[int, int]]] = {}
    for cell in cells:
        buckets.setdefault((cell[1] - left_col) // segment_cols, []).append(cell)

    ordered: list[tuple[int, int]] = []
    prev_tail: tuple[int, int] | None = None
    for key in sorted(buckets):
        seg = buckets[key]
        if prev_tail is not None:
            seed = min(seg, key=lambda c: (c[0] - prev_tail[0]) ** 2 + (c[1] - prev_tail[1]) ** 2)
        else:
            seed = min(seg, key=lambda c: (c[0], c[1]))
        seg_order = _nearest_neighbor_order(seg, seed)
        ordered.extend(seg_order)
        prev_tail = seg_order[-1]
    return ordered


def cluster_ink_streams(active: np.ndarray) -> list[list[tuple[int, int]]]:
    """把墨迹格按主体/文字/轮廓聚类，并串联为低跳笔连续笔迹流。"""
    if not active.any():
        return []
    n_labels, labels = cv2.connectedComponents(active.astype(np.uint8), connectivity=8)
    components = [
        [(int(r), int(c)) for r, c in np.argwhere(labels == lbl)]
        for lbl in range(1, n_labels)
    ]
    components = [c for c in components if c]
    if not components:
        return []

    components = [piece for c in components for piece in _split_bridge_component(c)]
    total_cells = sum(len(c) for c in components)
    components = _merge_small_components(components, max(3, int(total_cells * 0.005)))

    subject_idx = max(range(len(components)), key=lambda i: len(components[i]))
    classified: list[tuple[str, list[tuple[int, int]], tuple[int, int, int]]] = []
    for idx, cells in enumerate(components):
        min_r, min_c, max_r, max_c = _bounds(cells)
        h, w = max_r - min_r + 1, max_c - min_c + 1
        density = len(cells) / (h * w)
        if idx == subject_idx:
            kind, rank = "subject", 0
        elif h >= 2 and w / h >= 2.2 and density >= 0.5:
            kind, rank = "text", 1
        else:
            kind, rank = "contour", 2
        classified.append((kind, cells, (rank, min_r, min_c)))
    classified.sort(key=lambda g: g[2])

    # 相邻组归入同一视觉区
    regions: list[list[tuple[str, list[tuple[int, int]]]]] = []
    boxes: list[tuple[int, int, int, int]] = []
    for kind, cells, _ in classified:
        gbox = _bounds(cells)
        touching = [i for i, b in enumerate(boxes) if _boxes_touch(gbox, b)]
        if not touching:
            regions.append([(kind, cells)])
            boxes.append(gbox)
            continue
        tgt = touching[0]
        regions[tgt].append((kind, cells))
        b = boxes[tgt]
        boxes[tgt] = (min(b[0], gbox[0]), min(b[1], gbox[1]), max(b[2], gbox[2]), max(b[3], gbox[3]))
        for idx in reversed(touching[1:]):
            regions[tgt].extend(regions.pop(idx))
            o = boxes.pop(idx)
            b = boxes[tgt]
            boxes[tgt] = (min(b[0], o[0]), min(b[1], o[1]), max(b[2], o[2]), max(b[3], o[3]))

    # 每个区域内部串联
    streams: list[list[tuple[int, int]]] = []
    for region in regions:
        paths = [(_text_scan_order(c) if k == "text" else _gradient_walk(c)) for k, c in region]
        rem = [p for p in paths if p]
        chained: list[tuple[int, int]] = []
        tail: tuple[int, int] | None = None
        while rem:
            if tail is None:
                pick_i = 0
            else:
                pick_i = min(
                    range(len(rem)),
                    key=lambda i: min(
                        (rem[i][0][0] - tail[0]) ** 2 + (rem[i][0][1] - tail[1]) ** 2,
                        (rem[i][-1][0] - tail[0]) ** 2 + (rem[i][-1][1] - tail[1]) ** 2,
                    ),
                )
            p = rem.pop(pick_i)
            if tail is not None and len(p) > 1:
                if (p[-1][0] - tail[0]) ** 2 + (p[-1][1] - tail[1]) ** 2 < (p[0][0] - tail[0]) ** 2 + (p[0][1] - tail[1]) ** 2:
                    p.reverse()
            chained.extend(p)
            tail = p[-1]
        if chained:
            streams.append(chained)

    # 区域间串联
    ordered: list[list[tuple[int, int]]] = []
    rem_streams = list(streams)
    tail = None
    while rem_streams:
        if tail is None:
            pick_i = 0
        else:
            pick_i = min(
                range(len(rem_streams)),
                key=lambda i: (rem_streams[i][0][0] - tail[0]) ** 2 + (rem_streams[i][0][1] - tail[1]) ** 2,
            )
        pick = rem_streams.pop(pick_i)
        if tail is not None and len(pick) > 1:
            d_end = (pick[-1][0] - tail[0]) ** 2 + (pick[-1][1] - tail[1]) ** 2
            d_head = (pick[0][0] - tail[0]) ** 2 + (pick[0][1] - tail[1]) ** 2
            if d_end < d_head:
                pick = pick[::-1]
        ordered.append(pick)
        tail = pick[-1]
    return ordered


# ──────────────────────────────────────────────────────────────
# Zhang-Suen 骨架细化与像素级 8-邻接追踪
# ──────────────────────────────────────────────────────────────
def zhang_suen_skeleton(mask: np.ndarray, max_iterations: int = 160) -> np.ndarray:
    img = np.pad(mask.astype(np.uint8), 1, mode="constant")
    for _ in range(max_iterations):
        changed = False
        for step in (0, 1):
            p2, p3, p4 = img[:-2, 1:-1], img[:-2, 2:], img[1:-1, 2:]
            p5, p6, p7 = img[2:, 2:], img[2:, 1:-1], img[2:, :-2]
            p8, p9 = img[1:-1, :-2], img[:-2, :-2]
            center = img[1:-1, 1:-1]
            neighbors = [p2, p3, p4, p5, p6, p7, p8, p9]
            transitions = sum((neighbors[i] == 0) & (neighbors[(i + 1) % 8] == 1) for i in range(8))
            count = sum(neighbors)
            if step == 0:
                marker = (
                    (center == 1) & (count >= 2) & (count <= 6) & (transitions == 1)
                    & ((p2 * p4 * p6) == 0) & ((p4 * p6 * p8) == 0)
                )
            else:
                marker = (
                    (center == 1) & (count >= 2) & (count <= 6) & (transitions == 1)
                    & ((p2 * p4 * p8) == 0) & ((p2 * p6 * p8) == 0)
                )
            if np.any(marker):
                center[marker] = 0
                changed = True
        if not changed:
            break
    return img[1:-1, 1:-1].astype(bool)


def _skel_neighbors(skel: np.ndarray, pt: tuple[int, int]) -> list[tuple[int, int]]:
    x, y = pt
    h, w = skel.shape
    out: list[tuple[int, int]] = []
    for dx, dy in _SKEL_NEIGHBORS_8:
        nx, ny = x + dx, y + dy
        if not (0 <= nx < w and 0 <= ny < h and skel[ny, nx]):
            continue
        if dx != 0 and dy != 0 and (skel[y, nx] or skel[ny, x]):
            continue
        out.append((nx, ny))
    return out


def _edge_key(a: tuple[int, int], b: tuple[int, int]) -> tuple[tuple[int, int], tuple[int, int]]:
    return (a, b) if a <= b else (b, a)


def trace_skeleton_strokes(
    mask: np.ndarray,
    min_points: int = 8,
    resample_spacing: float = 2.5,
) -> list[list[tuple[int, int]]]:
    skel = zhang_suen_skeleton(mask)
    ys, xs = np.nonzero(skel)
    points = [(int(x), int(y)) for x, y in zip(xs, ys)]
    if not points:
        return []

    degrees = {p: len(_skel_neighbors(skel, p)) for p in points}
    starts = [p for p in points if degrees[p] == 1] + [p for p in points if degrees[p] > 2] + points
    visited_edges: set = set()
    raw_strokes: list[list[tuple[int, int]]] = []

    for start in starts:
        for nb in _skel_neighbors(skel, start):
            ek = _edge_key(start, nb)
            if ek in visited_edges:
                continue
            path = [start]
            prev, cur = start, nb
            visited_edges.add(ek)
            while True:
                path.append(cur)
                fresh = [p for p in _skel_neighbors(skel, cur) if _edge_key(cur, p) not in visited_edges and p != prev]
                if not fresh:
                    break
                vx, vy = cur[0] - prev[0], cur[1] - prev[1]
                vlen = math.hypot(vx, vy) or 1.0
                nxt = max(
                    fresh,
                    key=lambda p: (vx * (p[0] - cur[0]) + vy * (p[1] - cur[1])) / (vlen * (math.hypot(p[0] - cur[0], p[1] - cur[1]) or 1.0)),
                )
                visited_edges.add(_edge_key(cur, nxt))
                prev, cur = cur, nxt
            if len(path) >= min_points:
                raw_strokes.append(path)

    if not raw_strokes:
        return []

    smoothed: list[list[tuple[int, int]]] = []
    for stroke in raw_strokes:
        pts = [(float(x), float(y)) for x, y in stroke]
        pts = _resample_points(pts, resample_spacing)
        pts = _chaikin_smooth(pts, iterations=1)
        pts = _resample_points(pts, resample_spacing)
        if len(pts) >= 2 and _cumulative_length(pts)[-1] > 2.0:
            smoothed.append([(int(round(x)), int(round(y))) for x, y in pts])

    smoothed.sort(
        key=lambda s: (
            min(p[1] for p in s) // 12,
            min(p[0] for p in s),
            min(p[1] for p in s),
            -_cumulative_length([(float(x), float(y)) for x, y in s])[-1],
        )
    )
    return smoothed


def _cumulative_length(pts: list[tuple[float, float]]) -> list[float]:
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    return cum


def _resample_points(pts: list[tuple[float, float]], spacing: float) -> list[tuple[float, float]]:
    if len(pts) < 2:
        return list(pts)
    cum = _cumulative_length(pts)
    total = cum[-1]
    if total < spacing:
        return [pts[0], pts[-1]]
    n = max(2, int(round(total / spacing)))
    out: list[tuple[float, float]] = []
    for i in range(n + 1):
        target = total * i / n
        lo, hi = 0, len(cum) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if cum[mid] < target:
                lo = mid + 1
            else:
                hi = mid
        if lo == 0:
            out.append(pts[0])
            continue
        seg = cum[lo] - cum[lo - 1]
        t = (target - cum[lo - 1]) / seg if seg > 0 else 0.0
        ax, ay = pts[lo - 1]
        bx, by = pts[lo]
        out.append((ax + (bx - ax) * t, ay + (by - ay) * t))
    return out


def _chaikin_smooth(pts: list[tuple[float, float]], iterations: int = 1) -> list[tuple[float, float]]:
    cur = list(pts)
    for _ in range(iterations):
        if len(cur) < 3:
            break
        nxt = [cur[0]]
        for a, b in zip(cur, cur[1:]):
            nxt.append((a[0] * 0.75 + b[0] * 0.25, a[1] * 0.75 + b[1] * 0.25))
            nxt.append((a[0] * 0.25 + b[0] * 0.75, a[1] * 0.25 + b[1] * 0.75))
        nxt.append(cur[-1])
        cur = nxt
    return cur


# ──────────────────────────────────────────────────────────────
# 笔尖 / 手部图层 + 墨刷 + 缓动工具
# ──────────────────────────────────────────────────────────────
def feathered_disk(radius: int) -> np.ndarray:
    y, x = np.ogrid[-radius : radius + 1, -radius : radius + 1]
    dist = np.sqrt(x * x + y * y).astype(np.float32)
    return np.clip(1.0 - (dist - radius * 0.75) / max(1.0, radius * 0.25), 0.0, 1.0)


def ease_in_out_sine(t: float | np.ndarray) -> float | np.ndarray:
    return -(np.cos(np.pi * t) - 1.0) / 2.0


def build_wipe_wave(width: int) -> np.ndarray:
    wave_px1 = max(24.0, width / 20.0)
    wave_px2 = max(8.0, width / 72.0)
    xs = np.arange(width, dtype=np.float32)
    return np.sin(xs / wave_px1) + 0.35 * np.sin(xs / wave_px2 + 1.7)


def _rotate_hand_rgba(
    hand: np.ndarray,
    mask: np.ndarray,
    angle_deg: float,
    tip_is_right: bool = False,
) -> tuple[np.ndarray, np.ndarray, float, float]:
    """按指定角度无裁切旋转手部素材（正数顺时针），紧裁切并重新自动定位笔尖锚点。"""
    h, w = hand.shape[:2]
    if abs(angle_deg) > 0.1:
        cx, cy = w / 2.0, h / 2.0
        # OpenCV 旋转正角为逆时针，因此顺时针旋转取 -angle_deg
        mat = cv2.getRotationMatrix2D((cx, cy), -angle_deg, 1.0)
        cos_a, sin_a = abs(mat[0, 0]), abs(mat[0, 1])
        new_w = int(math.ceil(h * sin_a + w * cos_a))
        new_h = int(math.ceil(h * cos_a + w * sin_a))
        mat[0, 2] += (new_w / 2.0) - cx
        mat[1, 2] += (new_h / 2.0) - cy
        hand = cv2.warpAffine(hand, mat, (new_w, new_h), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0))
        mask = cv2.warpAffine(mask, mat, (new_w, new_h), flags=cv2.INTER_LINEAR, borderValue=0.0)
        ys, xs = np.where(mask > 0.08)
        if ys.size > 0:
            y0, y1 = int(ys.min()), int(ys.max())
            x0, x1 = int(xs.min()), int(xs.max())
            hand = hand[y0 : y1 + 1, x0 : x1 + 1]
            mask = mask[y0 : y1 + 1, x0 : x1 + 1]

    rh, rw = hand.shape[:2]
    hand = hand.copy()
    hand[mask <= 0.02] = 0
    # 自动定位笔尖（右手在最左端，左手镜像后在最右端）
    edge_slice = mask[:, max(0, rw - 4) :] if tip_is_right else mask[:, : min(4, rw)]
    tip_ys = np.where(edge_slice.max(axis=1) > 0.35)[0]
    anchor_y = float(tip_ys.mean()) / max(1, rh - 1) if tip_ys.size > 0 else 0.0
    anchor_x = 1.0 if tip_is_right else 0.0
    return hand, mask, anchor_x, anchor_y


def load_hand_overlay(
    path: Path | None,
    target_h: int,
    *,
    angle_deg: float = 0.0,
    flip_horizontal: bool = False,
) -> tuple[np.ndarray, np.ndarray, float, float]:
    """加载手部 PNG（支持旋转角度与左右手镜像），返回 (hand_bgr, alpha_mask, anchor_x, anchor_y)。"""
    if path and path.is_file():
        raw = imread_any(path, cv2.IMREAD_UNCHANGED)
        if raw is not None:
            if raw.ndim == 3 and raw.shape[2] == 4:
                hand, mask = raw[:, :, :3], raw[:, :, 3]
            else:
                hand = raw
                gray = cv2.cvtColor(hand, cv2.COLOR_BGR2GRAY)
                _, mask = cv2.threshold(gray, 250, 255, cv2.THRESH_BINARY_INV)
            (x0, y0), (x1, y1) = bounding_box(mask)
            if x1 > x0 and y1 > y0:
                hand = hand[y0 : y1 + 1, x0 : x1 + 1]
                mask = mask[y0 : y1 + 1, x0 : x1 + 1]
                scale = target_h / hand.shape[0]
                new_w = max(1, int(round(hand.shape[1] * scale)))
                interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
                hand = cv2.resize(hand, (new_w, target_h), interpolation=interp)
                mask_f = cv2.resize(mask, (new_w, target_h), interpolation=interp).astype(np.float32) / 255.0
                if flip_horizontal:
                    hand = cv2.flip(hand, 1)
                    mask_f = cv2.flip(mask_f, 1)
                # 手腕最底端 12% 做柔和透明渐隐，在画布上方作画时不会出现生硬水平切边
                fade_h = max(4, int(target_h * 0.12))
                fade_ramp = np.linspace(1.0, 0.0, fade_h, dtype=np.float32)[:, None]
                mask_f[-fade_h:, :] *= fade_ramp
                return _rotate_hand_rgba(hand, mask_f, angle_deg, tip_is_right=flip_horizontal)

    # 程序化兜底记号笔
    w = max(1, int(target_h * 0.34))
    h = target_h
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    shadow = np.zeros((h, w), dtype=np.uint8)
    cv2.rectangle(shadow, (3, int(h * 0.06)), (w - 2, int(h * 0.62)), 90, thickness=-1)
    rgba[:, :, 3] = cv2.GaussianBlur(shadow, (15, 15), 0)
    for y in range(h):
        shade = int(220 - 130 * (y / max(1, h - 1)))
        rgba[y, :, 0:3] = (shade, shade, shade + 10)
    tip_cy = int(h * 0.70)
    cv2.circle(rgba, (w // 2, tip_cy), max(3, w // 4), (70, 90, 230), thickness=-1)
    body = np.zeros((h, w), dtype=np.uint8)
    cv2.rectangle(body, (3, int(h * 0.04)), (w - 3, tip_cy), 255, thickness=-1)
    cv2.circle(body, (w // 2, tip_cy), max(3, w // 4), 255, thickness=-1)
    body = cv2.GaussianBlur(body, (7, 7), 0)
    hand = rgba[:, :, :3]
    mask_f = np.maximum(rgba[:, :, 3], body).astype(np.float32) / 255.0
    hand[mask_f <= 0] = 0
    return hand, mask_f, 0.5, 0.70


class TipOverlay:
    """将手部/笔尖按锚点 alpha 混合贴图到当前帧。"""

    def __init__(self, hand: np.ndarray, mask: np.ndarray, anchor_x: float = 0.0, anchor_y: float = 0.0) -> None:
        self.hand = hand
        self.mask = mask
        self.mask_inv = 1.0 - mask
        self.h, self.w = hand.shape[:2]
        self.tip_px = int(round((self.w - 1) * float(np.clip(anchor_x, 0.0, 1.0))))
        self.tip_py = int(round((self.h - 1) * float(np.clip(anchor_y, 0.0, 1.0))))

    def stamp(self, canvas: np.ndarray, x: int, y: int) -> np.ndarray:
        ax = x - self.tip_px
        ay = y - self.tip_py
        hc, wc = canvas.shape[:2]
        x0, y0 = max(0, ax), max(0, ay)
        x1, y1 = min(wc, ax + self.w), min(hc, ay + self.h)
        if x1 <= x0 or y1 <= y0:
            return canvas
        sx0, sy0 = x0 - ax, y0 - ay
        sx1, sy1 = sx0 + (x1 - x0), sy0 + (y1 - y0)
        region = canvas[y0:y1, x0:x1]
        h_reg = self.hand[sy0:sy1, sx0:sx1]
        m_reg = self.mask[sy0:sy1, sx0:sx1]
        inv_reg = self.mask_inv[sy0:sy1, sx0:sx1]
        for c in range(3):
            region[:, :, c] = region[:, :, c] * inv_reg + h_reg[:, :, c] * m_reg
        canvas[y0:y1, x0:x1] = region
        return canvas


class DynamicTipOverlay:
    """支持基础角度 + 运笔动态微摆的手部贴图器（预缓存离散旋转帧，零实时开销）。"""

    def __init__(
        self,
        path: Path | None,
        target_h: int,
        *,
        base_angle_deg: float = 0.0,
        flip_horizontal: bool = False,
        sway_deg: float = 6.0,
    ) -> None:
        self.sway_deg = max(0.0, min(18.0, float(sway_deg)))
        self.flip_horizontal = flip_horizontal
        self._last_pos: tuple[int, int] | None = None
        self._smooth_tilt: float = 0.0

        # 预缓存离散倾角（如 -6, -3, 0, +3, +6）
        if self.sway_deg >= 1.5 and path and path.is_file():
            offsets = np.linspace(-self.sway_deg, self.sway_deg, 7)
        else:
            offsets = np.array([0.0])

        self._angles = [float(a) for a in offsets]
        self._overlays: list[TipOverlay] = []
        for off in self._angles:
            hand, mask, ax, ay = load_hand_overlay(
                path,
                target_h,
                angle_deg=base_angle_deg + off,
                flip_horizontal=flip_horizontal,
            )
            self._overlays.append(TipOverlay(hand, mask, anchor_x=ax, anchor_y=ay))

    def stamp(self, canvas: np.ndarray, x: int, y: int) -> np.ndarray:
        if len(self._overlays) == 1:
            return self._overlays[0].stamp(canvas, x, y)

        if self._last_pos is not None:
            dx = x - self._last_pos[0]
            dy = y - self._last_pos[1]
            # 横向运笔驱动手腕自然微倾，平滑滤波防止抖动
            raw_tilt = float(np.clip((dx * 0.14 - dy * 0.05), -self.sway_deg, self.sway_deg))
            if self.flip_horizontal:
                raw_tilt = -raw_tilt
            self._smooth_tilt = self._smooth_tilt * 0.72 + raw_tilt * 0.28
        self._last_pos = (x, y)

        best_i = min(range(len(self._angles)), key=lambda i: abs(self._angles[i] - self._smooth_tilt))
        return self._overlays[best_i].stamp(canvas, x, y)
