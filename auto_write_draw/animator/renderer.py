"""动态手绘白板渲染器（mask 分区编排 + stream 连续笔迹渲染）。
在原版 srt-whiteboard-animation/scripts/render_stream_whiteboard.py 基础上增强：
1. 自适应画布纸张底色（canvas_hex="auto" 自动取四角纸色，兼容 handraw-style 全部纸底色）；
2. 精确帧数锁定 sceneDurationMs，解决多幕串联后音画逐渐错位的问题；
3. 修复空墨迹区域时误传参数导致崩溃的问题；
4. 记录逐帧笔尖绘制活跃区间（active_intervals_ms），供下游程序化纸笔音效精确对齐！
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from auto_write_draw.animator import strokes as st
from auto_write_draw.models import RenderOptions


@dataclass
class RenderReport:
    video_path: Path
    width: int
    height: int
    fps: int
    total_frames: int
    duration_ms: int
    active_intervals_ms: list[tuple[int, int]]


def _scaled_rect(region: dict[str, Any], sx: float, sy: float, out_w: int, out_h: int) -> tuple[int, int, int, int]:
    x0 = max(0, min(out_w, int(round(region["x"] * sx))))
    y0 = max(0, min(out_h, int(round(region["y"] * sy))))
    x1 = max(0, min(out_w, int(round((region["x"] + region["width"]) * sx))))
    y1 = max(0, min(out_h, int(round((region["y"] + region["height"]) * sy))))
    return x0, y0, x1, y1


def _frame_progress_indices(n_steps: int, target_frames: int) -> list[int]:
    if n_steps == 0 or target_frames <= 0:
        return []
    if target_frames == 1:
        return [n_steps - 1]
    return [round(f * (n_steps - 1) / (target_frames - 1)) for f in range(target_frames)]


def transcode_h264(src: Path, dst: Path) -> Path:
    """将临时 mp4v 转码为兼容性最好的 H.264 (yuv420p)。优先 ffmpeg，其次 PyAV。"""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is not None:
        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-i", str(src),
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(dst),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            src.unlink(missing_ok=True)
            return dst

    try:
        import av

        with av.open(str(src), mode="r") as in_c:
            in_s = in_c.streams.video[0]
            with av.open(str(dst), mode="w") as out_c:
                out_s = out_c.add_stream("h264", rate=in_s.average_rate)
                out_s.width = in_s.codec_context.width
                out_s.height = in_s.codec_context.height
                out_s.pix_fmt = "yuv420p"
                out_s.options = {"crf": "24", "preset": "medium"}
                for frame in in_c.decode(video=0):
                    for pkt in out_s.encode(frame):
                        out_c.mux(pkt)
                for pkt in out_s.encode(None):
                    out_c.mux(pkt)
        src.unlink(missing_ok=True)
        return dst
    except Exception:
        shutil.move(str(src), str(dst))
        return dst


class WhiteboardSceneRenderer:
    """单幕流式笔迹白板渲染器。"""

    def __init__(
        self,
        image_bgr: np.ndarray,
        annotation: dict[str, Any],
        options: RenderOptions,
        hand_png: Path | None = None,
    ) -> None:
        self.opts = options
        self.ann = annotation
        self.ink_threshold = 10
        self.ink_reveal_radius = 4
        self.sample_step = 2

        # 输出尺寸：长边限到 cap_long_edge，对齐到 grid_edge 的偶数倍
        h0, w0 = image_bgr.shape[:2]
        scale = min(1.0, options.cap_long_edge / max(h0, w0))
        align = options.grid_edge if options.grid_edge % 2 == 0 else options.grid_edge * 2
        self.out_w = max(align, (int(round(w0 * scale)) // align) * align)
        self.out_h = max(align, (int(round(h0 * scale)) // align) * align)

        cw = max(1, int(annotation.get("canvas", {}).get("width", w0)))
        ch = max(1, int(annotation.get("canvas", {}).get("height", h0)))
        self.sx = self.out_w / cw
        self.sy = self.out_h / ch

        self.color_img = cv2.resize(image_bgr, (self.out_w, self.out_h), interpolation=cv2.INTER_AREA)

        # 自适应画布底色：auto 时取原图四角中位数，保持与 handraw-style 纸张质感完全一致
        if not options.canvas_hex or options.canvas_hex.lower() == "auto":
            self.canvas_bgr = st.detect_background_bgr(self.color_img)
        else:
            self.canvas_bgr = st.hex_to_bgr(options.canvas_hex)

        gray = cv2.cvtColor(self.color_img, cv2.COLOR_BGR2GRAY)
        # 保边去噪：去除纸纹/水彩颗粒杂点，保留干净清晰的黑色轮廓与文字笔画（彻底消除“模糊麻点感”）
        smooth_gray = cv2.bilateralFilter(gray, 5, 38, 38)
        raw_thresh = cv2.adaptiveThreshold(
            smooth_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 15, 14
        )
        # 过滤浅色背景区域误检出的噪点
        bg_med = st.detect_background_bgr(self.color_img)
        bg_diff = np.abs(self.color_img.astype(np.int16) - bg_med.astype(np.int16)).sum(axis=2)
        self.fg_pixels = bg_diff > 24
        self.thresh_map = np.where((raw_thresh < self.ink_threshold) & (smooth_gray < 215) & self.fg_pixels, 0, 255).astype(np.uint8)
        self.grid_blocks = st.to_grid_blocks(self.thresh_map, options.grid_edge)
        self.active_all = st.active_grid_mask(self.thresh_map, options.grid_edge, self.ink_threshold)
        self.ink_pixels = self.thresh_map < self.ink_threshold
        # 使用原图柔和灰度作为起笔铅笔/墨水色，避免生硬锯齿感
        ink_gray = np.clip(smooth_gray.astype(np.float32) * 0.72, 18, 120)
        self.ink_paint = np.repeat(ink_gray[:, :, None], 3, axis=2)

        # 把接近原图背景色的像素统一到画布底色，避免上色阶段出现色差接缝
        self.color_img[bg_diff < 24] = self.canvas_bgr

        # 共享持久画布
        self.drawn = np.empty((self.out_h, self.out_w, 3), dtype=np.float32)
        self.drawn[...] = self.canvas_bgr.astype(np.float32)

        # 按输出分辨率 + 用户 hand_scale 等比缩放，支持基础旋转角、左右手镜像与运笔动态微摆
        self.tip: st.DynamicTipOverlay | None = None
        if not options.bare_tip:
            hand_scale = float(np.clip(options.hand_scale, 0.35, 1.5))
            target_hand_h = max(100, int(round(493 * hand_scale * (max(self.out_w, self.out_h) / 1080.0))))
            self.tip = st.DynamicTipOverlay(
                hand_png,
                target_hand_h,
                base_angle_deg=options.hand_angle_deg,
                flip_horizontal=options.hand_flip,
                sway_deg=options.hand_sway_deg,
            )

        self.active_intervals_ms: list[tuple[int, int]] = []
        self._frames_written = 0

    def _cell_center(self, cell: tuple[int, int]) -> tuple[int, int]:
        r, c = cell
        e = self.opts.grid_edge
        return (c * e + e // 2, r * e + e // 2)

    def _snapshot(self, tip_pos: tuple[int, int] | None = None) -> np.ndarray:
        snap = np.clip(self.drawn, 0, 255).astype(np.uint8)
        if tip_pos is not None and self.tip is not None:
            self.tip.stamp(snap, tip_pos[0], tip_pos[1])
        return snap

    def _write_frame(self, writer: cv2.VideoWriter, frame: np.ndarray) -> None:
        writer.write(frame)
        self._frames_written += 1

    def _allowed_mask(self, element: dict[str, Any], later_elements: list[dict[str, Any]]) -> np.ndarray:
        mask = np.zeros((self.out_h, self.out_w), dtype=bool)
        x0, y0, x1, y1 = _scaled_rect(element["region"], self.sx, self.sy, self.out_w, self.out_h)
        mask[y0:y1, x0:x1] = True
        for later in later_elements:
            lx0, ly0, lx1, ly1 = _scaled_rect(later["region"], self.sx, self.sy, self.out_w, self.out_h)
            mask[ly0:ly1, lx0:lx1] = False
        for prot in element.get("reveal", {}).get("protectedRegions", []):
            px0, py0, px1, py1 = _scaled_rect(prot, self.sx, self.sy, self.out_w, self.out_h)
            mask[py0:py1, px0:px1] = False
        return mask

    def _region_grid_path(self, allowed: np.ndarray) -> list[tuple[int, int]]:
        allowed_cell = st.to_grid_blocks(allowed.astype(np.uint8), self.opts.grid_edge).any(axis=(2, 3))
        active = self.active_all & allowed_cell
        if not active.any():
            return []
        streams = st.cluster_ink_streams(active)
        return [cell for s in streams for cell in s]

    def _grid_plan(self, path: list[tuple[int, int]]) -> tuple[list[tuple[int, int]], set[int], list[int]]:
        samples: list[tuple[int, int]] = []
        pen_lifts: set[int] = set()
        sample_cell: list[int] = []
        for idx, cell in enumerate(path):
            cx, cy = self._cell_center(cell)
            if idx == 0:
                samples.append((cx, cy))
                sample_cell.append(idx)
                continue
            prev_cell = path[idx - 1]
            prev = self._cell_center(prev_cell)
            if math.hypot(cell[0] - prev_cell[0], cell[1] - prev_cell[1]) > math.sqrt(2):
                pen_lifts.add(len(samples))
                samples.append((cx, cy))
                sample_cell.append(idx)
                continue
            steps = max(1, int(math.hypot(cx - prev[0], cy - prev[1]) / self.sample_step))
            for s in range(1, steps + 1):
                samples.append(
                    (
                        int(prev[0] + (cx - prev[0]) * s / steps),
                        int(prev[1] + (cy - prev[1]) * s / steps),
                    )
                )
                sample_cell.append(idx)
        return samples, pen_lifts, sample_cell

    def _reveal_ink_segment(self, a: tuple[int, int], b: tuple[int, int], allowed: np.ndarray, direct_color: bool = False) -> None:
        pad = max(2, (self.opts.brush_radius // 3 if direct_color else self.ink_reveal_radius) + 2)
        x0 = max(0, min(a[0], b[0]) - pad)
        y0 = max(0, min(a[1], b[1]) - pad)
        x1 = min(self.out_w, max(a[0], b[0]) + pad + 1)
        y1 = min(self.out_h, max(a[1], b[1]) + pad + 1)
        if x1 <= x0 or y1 <= y0:
            return
        seg = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
        radius = max(4, self.opts.brush_radius // 3) if direct_color else self.ink_reveal_radius
        thick = max(1, radius * 2 + 1)
        cv2.line(seg, (a[0] - x0, a[1] - y0), (b[0] - x0, b[1] - y0), 255, thickness=thick, lineType=cv2.LINE_AA)
        if direct_color:
            revealed = (seg > 0) & allowed[y0:y1, x0:x1]
            self.drawn[y0:y1, x0:x1][revealed] = self.color_img[y0:y1, x0:x1][revealed].astype(np.float32)
        else:
            revealed = (seg > 0) & self.ink_pixels[y0:y1, x0:x1] & allowed[y0:y1, x0:x1]
            self.drawn[y0:y1, x0:x1][revealed] = self.ink_paint[y0:y1, x0:x1][revealed]

    def _ink_stamp_cell(self, cell: tuple[int, int], allowed: np.ndarray, direct_color: bool = False) -> None:
        r, c = cell
        e = self.opts.grid_edge
        y0, y1 = r * e, r * e + e
        x0, x1 = c * e, c * e + e
        allow_block = allowed[y0:y1, x0:x1]
        if direct_color:
            self.drawn[y0:y1, x0:x1][allow_block] = self.color_img[y0:y1, x0:x1][allow_block].astype(np.float32)
        else:
            block = self.grid_blocks[r, c]
            ink_region = (block < self.ink_threshold) & allow_block
            self.drawn[y0:y1, x0:x1][ink_region] = self.ink_paint[y0:y1, x0:x1][ink_region]

    def _color_stamp(self, px: int, py: int, disk: np.ndarray, allowed: np.ndarray) -> None:
        radius = self.opts.brush_radius
        y0, y1 = max(0, py - radius), min(self.out_h, py + radius + 1)
        x0, x1 = max(0, px - radius), min(self.out_w, px + radius + 1)
        if y1 <= y0 or x1 <= x0:
            return
        by0, by1 = y0 - (py - radius), disk.shape[0] - ((py + radius + 1) - y1)
        bx0, bx1 = x0 - (px - radius), disk.shape[1] - ((px + radius + 1) - x1)
        m = disk[by0:by1, bx0:bx1] * allowed[y0:y1, x0:x1]
        inv = 1.0 - m
        target = self.drawn[y0:y1, x0:x1]
        source = self.color_img[y0:y1, x0:x1].astype(np.float32)
        for ch in range(3):
            target[:, :, ch] = target[:, :, ch] * inv + source[:, :, ch] * m

    def _lay_ink_skeleton(
        self,
        writer: cv2.VideoWriter,
        frames: int,
        samples: list[tuple[int, int]],
        pen_lifts: set[int],
        allowed: np.ndarray,
        direct_color: bool = False,
    ) -> None:
        if frames <= 0:
            return
        if not samples:
            snap = self._snapshot(None)
            for _ in range(frames):
                self._write_frame(writer, snap)
            return
        idxs = _frame_progress_indices(len(samples), frames)
        last: int | None = None
        for si in idxs:
            if last is None:
                self._reveal_ink_segment(samples[si], samples[si], allowed, direct_color=direct_color)
            else:
                for k in range(last + 1, si + 1):
                    if k in pen_lifts:
                        continue
                    self._reveal_ink_segment(samples[k - 1], samples[k], allowed, direct_color=direct_color)
            self._write_frame(writer, self._snapshot(samples[si]))
            last = si

    def _lay_ink_grid(
        self,
        writer: cv2.VideoWriter,
        frames: int,
        samples: list[tuple[int, int]],
        pen_lifts: set[int],
        sample_cell: list[int],
        path: list[tuple[int, int]],
        allowed: np.ndarray,
        direct_color: bool = False,
    ) -> None:
        if frames <= 0:
            return
        if not samples:
            snap = self._snapshot(None)
            for _ in range(frames):
                self._write_frame(writer, snap)
            return
        idxs = _frame_progress_indices(len(samples), frames)
        cells_done = 0
        last: int | None = None
        for si in idxs:
            if last is None:
                self._reveal_ink_segment(samples[si], samples[si], allowed, direct_color=direct_color)
            else:
                for k in range(last + 1, si + 1):
                    if k in pen_lifts:
                        continue
                    self._reveal_ink_segment(samples[k - 1], samples[k], allowed, direct_color=direct_color)
            target_cell = sample_cell[si]
            while cells_done <= target_cell and cells_done < len(path):
                self._ink_stamp_cell(path[cells_done], allowed, direct_color=direct_color)
                cells_done += 1
            self._write_frame(writer, self._snapshot(samples[si]))
            last = si
        while cells_done < len(path):
            self._ink_stamp_cell(path[cells_done], allowed, direct_color=direct_color)
            cells_done += 1

    # ── 科普板书 / 逐条书写模式：按行自动切分，从左到右清晰写出来（无模糊黑白噪点）──
    def _draw_line_by_line(
        self,
        writer: cv2.VideoWriter,
        frames: int,
        allowed: np.ndarray,
    ) -> None:
        if frames <= 0:
            return
        fg = self.fg_pixels & allowed
        ys_all, xs_all = np.where(fg)
        if ys_all.size == 0:
            self.drawn[allowed] = self.color_img[allowed].astype(np.float32)
            snap = self._snapshot(None)
            for _ in range(frames):
                self._write_frame(writer, snap)
            return

        top, bottom = int(ys_all.min()), int(ys_all.max())
        left, right = int(xs_all.min()), int(xs_all.max())
        reg_h = bottom - top + 1

        # 水平投影切出独立的文字行 / 图形条带（合并微小行内缝隙，避免汉字偏旁/英文字母点被拆开）
        row_counts = fg[top : bottom + 1, left : right + 1].sum(axis=1)
        has_ink = row_counts >= 2
        merge_gap = max(5, int(reg_h * 0.018))

        raw_bands: list[tuple[int, int]] = []
        in_band = False
        b_start = 0
        gap = 0
        for r in range(reg_h):
            if has_ink[r]:
                if not in_band:
                    b_start = r
                    in_band = True
                gap = 0
            elif in_band:
                gap += 1
                if gap > merge_gap:
                    raw_bands.append((top + b_start, top + r - gap))
                    in_band = False
        if in_band:
            raw_bands.append((top + b_start, top + reg_h - 1))

        # 为每条行带计算精确左右有效范围与权重（短行写得快，长行匀速写）
        bands: list[tuple[int, int, int, int, float]] = []
        for by0, by1 in raw_bands:
            sub_fg = fg[by0 : by1 + 1, left : right + 1]
            _, bxs = np.where(sub_fg)
            if bxs.size == 0:
                continue
            bx0 = left + int(bxs.min())
            bx1 = left + int(bxs.max())
            # 适当加一点权重给高图形条带，让图文行节奏都很舒服
            bw = max(1, bx1 - bx0 + 1)
            bh = max(1, by1 - by0 + 1)
            weight = float(bw) * (1.0 + 0.35 * min(2.0, bh / 80.0))
            bands.append((by0, by1, bx0, bx1, weight))

        if not bands:
            bands = [(top, bottom, left, right, float(right - left + 1))]

        total_w = sum(b[4] for b in bands)
        alloc: list[int] = []
        rem_frames = frames
        for i, b in enumerate(bands):
            if i == len(bands) - 1:
                nf = max(1, rem_frames)
            else:
                nf = max(1, min(rem_frames - (len(bands) - 1 - i), int(round(frames * b[4] / total_w))))
            alloc.append(nf)
            rem_frames -= nf

        color_f = self.color_img.astype(np.float32)
        for (by0, by1, bx0, bx1, _), nf in zip(bands, alloc):
            pad_y0 = max(0, by0 - 3)
            pad_y1 = min(self.out_h - 1, by1 + 3)
            band_h = pad_y1 - pad_y0 + 1
            mid_y = (by0 + by1) // 2
            wobble_amp = min(14.0, max(3.0, band_h * 0.22))
            prev_x = bx0

            for fi in range(nf):
                p = 1.0 if nf == 1 else (fi + 1) / nf
                cur_x = int(round(bx0 + (bx1 - bx0) * p))
                x_slice_end = min(self.out_w, cur_x + 2)
                x_slice_start = max(0, prev_x - 1)

                # 直接揭示清晰原图，绝不经过黑白麻点阶段
                sub_allow = allowed[pad_y0 : pad_y1 + 1, x_slice_start:x_slice_end]
                self.drawn[pad_y0 : pad_y1 + 1, x_slice_start:x_slice_end][sub_allow] = (
                    color_f[pad_y0 : pad_y1 + 1, x_slice_start:x_slice_end][sub_allow]
                )

                # 笔尖沿着当前行实时书写，带轻微手写上下抖动感
                col_fg = np.where(fg[pad_y0 : pad_y1 + 1, min(self.out_w - 1, cur_x)])[0]
                if col_fg.size > 0:
                    tip_y = pad_y0 + int(col_fg.mean())
                else:
                    tip_y = int(round(mid_y + math.sin(p * max(6.0, (bx1 - bx0) / 14.0)) * wobble_amp))
                tip_y = max(0, min(self.out_h - 1, tip_y))
                self._write_frame(writer, self._snapshot((min(self.out_w - 1, cur_x), tip_y)))
                prev_x = cur_x

            # 确保该行完整清晰落盘
            full_band_allow = allowed[pad_y0 : pad_y1 + 1, max(0, bx0 - 2) : min(self.out_w, bx1 + 3)]
            self.drawn[pad_y0 : pad_y1 + 1, max(0, bx0 - 2) : min(self.out_w, bx1 + 3)][full_band_allow] = (
                color_f[pad_y0 : pad_y1 + 1, max(0, bx0 - 2) : min(self.out_w, bx1 + 3)][full_band_allow]
            )

        # 收尾兜底补全本区域内所有允许像素
        self.drawn[allowed] = color_f[allowed]

    def _wash_brush(
        self,
        writer: cv2.VideoWriter,
        frames: int,
        centers: list[tuple[int, int]],
        allowed: np.ndarray,
    ) -> None:
        if frames <= 0:
            return
        if not centers:
            snap = self._snapshot(None)
            for _ in range(frames):
                self._write_frame(writer, snap)
            return
        disk = st.feathered_disk(self.opts.brush_radius)
        idxs = _frame_progress_indices(len(centers), frames)
        last: int | None = None
        for ci in idxs:
            if last is None:
                self._color_stamp(*centers[ci], disk, allowed)
            else:
                for k in range(last + 1, ci + 1):
                    self._color_stamp(*centers[k], disk, allowed)
            self._write_frame(writer, self._snapshot(centers[ci]))
            last = ci

    def _wash_contour(self, writer: cv2.VideoWriter, frames: int, allowed: np.ndarray) -> None:
        if frames <= 0:
            return
        ys_all, xs_all = np.where(allowed)
        if ys_all.size == 0:
            snap = self._snapshot(None)
            for _ in range(frames):
                self._write_frame(writer, snap)
            return

        top, bottom = int(ys_all.min()), int(ys_all.max())
        left, right = int(xs_all.min()), int(xs_all.max())
        reg_h, reg_w = bottom - top + 1, right - left + 1

        ink_u8 = ((self.ink_pixels & allowed)[top : bottom + 1, left : right + 1].astype(np.uint8)) * 255
        spread = int(np.clip(min(reg_w, reg_h) // 32, 3, 17))
        if spread % 2 == 0:
            spread = max(3, spread - 1)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (spread, spread))
        dilated = cv2.dilate(ink_u8, kernel, iterations=1)
        blur_r = max(1, int(round(min(reg_w, reg_h) / 220.0))) | 1
        resistance = cv2.GaussianBlur(dilated, (blur_r, blur_r), 0).astype(np.float32)
        peak = float(resistance.max())
        resistance = resistance / peak if peak > 1e-6 else np.zeros_like(resistance)
        for row in range(1, reg_h):
            resistance[row] = np.maximum(resistance[row], resistance[row - 1] * 0.86)

        # 角度可配的斜向水彩排线扫描（0°=从左到右, 35°=自然斜向涂色, 90°=自上而下）
        angle_deg = float(np.clip(self.opts.wipe_angle_deg, 0.0, 180.0))
        rad = math.radians(angle_deg)
        ux, uy = math.cos(rad), math.sin(rad)
        px, py = -uy, ux

        xs_grid = np.arange(reg_w, dtype=np.float32)[None, :]
        ys_grid = np.arange(reg_h, dtype=np.float32)[:, None]
        proj = xs_grid * ux + ys_grid * uy
        proj -= float(proj.min())
        max_proj = max(1.0, float(proj.max()))

        perp = xs_grid * px + ys_grid * py
        perp_min, perp_max = float(perp.min()), float(perp.max())
        perp_span = max(1.0, perp_max - perp_min)
        w1 = max(24.0, perp_span / 16.0)
        w2 = max(9.0, perp_span / 52.0)
        wave_amp = max(8.0, min(26.0, min(reg_w, reg_h) * 0.032))
        wave_2d = (np.sin(perp / w1) + 0.35 * np.sin(perp / w2 + 1.7)) * wave_amp

        delay_px = int(np.clip(max_proj * 0.045, 14, 56))
        sweep = max_proj + 2 * delay_px
        blocks = 14

        allowed_crop = allowed[top : bottom + 1, left : right + 1]
        color_crop = self.color_img[top : bottom + 1, left : right + 1].astype(np.float32)
        drawn_crop = self.drawn[top : bottom + 1, left : right + 1]

        # 区域中心点，用于把当前斜向扫动位置 (lead, perp_pos) 反投影回像素坐标 (cx, cy)
        proj_offset = float((xs_grid * ux + ys_grid * uy).min())

        for fi in range(frames):
            progress = 1.0 if frames == 1 else fi / (frames - 1)
            lead = float(st.ease_in_out_sine(progress)) * sweep - delay_px
            threshold = lead + wave_2d - resistance * delay_px
            reveal = (proj <= threshold) & allowed_crop
            drawn_crop[reveal] = color_crop[reveal]

            # 笔尖锁定在实际斜向涂色前沿像素上，沿斜线来回自然涂抹（绝不飘出画面）
            lane = float(st.ease_in_out_sine((fi / blocks * 2.0) % 1.0))
            forward = int(fi // blocks) % 2 == 0
            lane_pos = lane if forward else (1.0 - lane)

            front_ys, front_xs = np.where(reveal & (proj >= threshold - 22.0))
            if front_ys.size > 0:
                f_perp = front_xs.astype(np.float32) * px + front_ys.astype(np.float32) * py
                order = np.argsort(f_perp)
                pick = order[min(len(order) - 1, int(lane_pos * (len(order) - 1)))]
                cx, cy = int(front_xs[pick]), int(front_ys[pick])
            else:
                target_perp = perp_min + lane_pos * perp_span
                target_proj = float(np.clip(lead, 0.0, max_proj)) + proj_offset
                cx = max(0, min(reg_w - 1, int(round(target_proj * ux + target_perp * px))))
                cy = max(0, min(reg_h - 1, int(round(target_proj * uy + target_perp * py))))
            self._write_frame(writer, self._snapshot((left + cx, top + cy)))

        drawn_crop[allowed_crop] = color_crop[allowed_crop]

    def render(
        self,
        raw_path: Path,
        total_ms: int,
        progress_cb: Callable[[float], None] | None = None,
    ) -> RenderReport:
        fps = max(12, self.opts.fps)
        ms_per_frame = 1000.0 / fps
        target_total_frames = max(1, int(round(total_ms / ms_per_frame)))
        elements = sorted(self.ann.get("elements", []), key=lambda e: (e["reveal"]["startMs"], e.get("sequence", 0)))

        raw_path.parent.mkdir(parents=True, exist_ok=True)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(raw_path), fourcc, fps, (self.out_w, self.out_h))
        if not writer.isOpened():
            raise RuntimeError(f"无法打开 OpenCV VideoWriter: {raw_path}")

        weight_sum = max(1, self.opts.ink_weight + self.opts.color_weight)

        def fill_static_to(target_ms: float) -> None:
            target_f = min(target_total_frames, int(round(target_ms / ms_per_frame)))
            gap = target_f - self._frames_written
            if gap <= 0:
                return
            snap = self._snapshot(None)
            for _ in range(gap):
                self._write_frame(writer, snap)

        try:
            for idx, element in enumerate(elements):
                reveal = element["reveal"]
                start_ms = float(reveal["startMs"])
                dur_ms = float(reveal["durationMs"])
                fill_static_to(start_ms)

                remaining_frames = target_total_frames - self._frames_written
                if remaining_frames <= 0:
                    break

                allowed = self._allowed_mask(element, elements[idx + 1 :])
                el_frames = min(remaining_frames, max(2, int(round(dur_ms / ms_per_frame))))
                act_start_ms = int(round(self._frames_written * ms_per_frame))
                draw_style = (self.opts.draw_style or "sketch-color").strip().lower()

                if draw_style == "line-by-line":
                    self._draw_line_by_line(writer, el_frames, allowed)
                elif draw_style == "stroke-direct":
                    # 简笔画逐笔直绘：沿墨迹轨迹直接落原色，不经过黑白线稿与二次上色
                    if self.opts.ink_path_mode == "skeleton":
                        strokes = st.trace_skeleton_strokes(self.ink_pixels & allowed)
                        if strokes:
                            samples, pen_lifts = [], set()
                            for si, stroke in enumerate(strokes):
                                if si > 0:
                                    pen_lifts.add(len(samples))
                                samples.extend(stroke)
                            self._lay_ink_skeleton(writer, el_frames, samples, pen_lifts, allowed, direct_color=True)
                        else:
                            self._draw_line_by_line(writer, el_frames, allowed)
                    else:
                        path = self._region_grid_path(allowed)
                        if path:
                            samples, pen_lifts, sample_cell = self._grid_plan(path)
                            self._lay_ink_grid(writer, el_frames, samples, pen_lifts, sample_cell, path, allowed, direct_color=True)
                        else:
                            self._draw_line_by_line(writer, el_frames, allowed)
                    self.drawn[allowed] = self.color_img[allowed].astype(np.float32)
                else:
                    # 经典绘本/漫画双阶段：洁净铅笔线稿 → 斜向水彩上色
                    ink_frames = max(1, int(round(el_frames * self.opts.ink_weight / weight_sum)))
                    color_frames = max(0, el_frames - ink_frames)

                    if self.opts.ink_path_mode == "skeleton":
                        strokes = st.trace_skeleton_strokes(self.ink_pixels & allowed)
                        if strokes:
                            samples = []
                            pen_lifts = set()
                            for si, stroke in enumerate(strokes):
                                if si > 0:
                                    pen_lifts.add(len(samples))
                                samples.extend(stroke)
                            self._lay_ink_skeleton(writer, ink_frames, samples, pen_lifts, allowed)
                            centers = samples
                        else:
                            path = self._region_grid_path(allowed)
                            samples, pen_lifts, _ = self._grid_plan(path) if path else ([], set(), [])
                            self._lay_ink_skeleton(writer, ink_frames, samples, pen_lifts, allowed)
                            centers = [self._cell_center(c) for c in path]
                    else:
                        path = self._region_grid_path(allowed)
                        if path:
                            samples, pen_lifts, sample_cell = self._grid_plan(path)
                            self._lay_ink_grid(writer, ink_frames, samples, pen_lifts, sample_cell, path, allowed)
                            centers = [self._cell_center(c) for c in path]
                        else:
                            self._lay_ink_skeleton(writer, ink_frames, [], set(), allowed)
                            centers = []

                    if color_frames > 0:
                        if self.opts.color_fill == "contour-wipe":
                            self._wash_contour(writer, color_frames, allowed)
                        else:
                            self._wash_brush(writer, color_frames, centers, allowed)

                act_end_ms = int(round(self._frames_written * ms_per_frame))
                if act_end_ms > act_start_ms:
                    self.active_intervals_ms.append((act_start_ms, act_end_ms))

                if progress_cb:
                    progress_cb(min(0.95, (idx + 1) / max(1, len(elements))))

            # 凝视阶段：完整显示原图，精确补齐到 target_total_frames（保证音画严格零漂移）
            self.drawn[...] = self.color_img.astype(np.float32)
            tail = target_total_frames - self._frames_written
            if tail > 0:
                full_snap = self._snapshot(None)
                for _ in range(tail):
                    self._write_frame(writer, full_snap)
        finally:
            writer.release()

        if progress_cb:
            progress_cb(1.0)

        return RenderReport(
            video_path=raw_path,
            width=self.out_w,
            height=self.out_h,
            fps=fps,
            total_frames=self._frames_written,
            duration_ms=int(round(self._frames_written * ms_per_frame)),
            active_intervals_ms=self.active_intervals_ms,
        )


def render_scene_whiteboard(
    image_path: Path,
    annotation_path: Path,
    output_mp4: Path,
    options: RenderOptions,
    hand_png: Path | None = None,
    total_ms: int | None = None,
    activity_json_out: Path | None = None,
    progress_cb: Callable[[float], None] | None = None,
) -> RenderReport:
    """高阶入口：读取图片与标注 JSON，渲染动态白板并转码为标准 H.264 MP4。"""
    image_bgr = st.imread_any(image_path)
    if image_bgr is None:
        raise FileNotFoundError(f"无法读取图片: {image_path}")
    annotation = json.loads(annotation_path.read_text(encoding="utf-8"))
    if not annotation.get("elements"):
        raise ValueError(f"标注文件中缺少 elements: {annotation_path}")

    resolved_ms = total_ms or int(annotation.get("sceneDurationMs", 0))
    if resolved_ms <= 0:
        last_end = max(e["reveal"]["startMs"] + e["reveal"]["durationMs"] for e in annotation["elements"])
        resolved_ms = int(last_end + 800)

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    raw_path = output_mp4.with_name(output_mp4.stem + "_raw.mp4")

    renderer = WhiteboardSceneRenderer(image_bgr, annotation, options, hand_png=hand_png)
    report = renderer.render(raw_path, resolved_ms, progress_cb=progress_cb)
    final_path = transcode_h264(raw_path, output_mp4)
    report.video_path = final_path

    if activity_json_out:
        activity_json_out.parent.mkdir(parents=True, exist_ok=True)
        activity_json_out.write_text(
            json.dumps(
                {
                    "durationMs": report.duration_ms,
                    "fps": report.fps,
                    "width": report.width,
                    "height": report.height,
                    "activeIntervalsMs": report.active_intervals_ms,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return report
