"""SRT 字幕解析、导出与智能分镜切分。"""
from __future__ import annotations

import re
from pathlib import Path

from auto_write_draw.models import SceneSpec, SubtitleCue

_TIME_RE = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")
_SENTENCE_END_RE = re.compile(r"[。！？.!?…]+[\"”’』」)]*$")


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0"))


def ms_to_srt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    hours = ms // 3_600_000
    ms %= 3_600_000
    minutes = ms // 60_000
    ms %= 60_000
    seconds = ms // 1000
    millis = ms % 1000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def parse_srt_text(text: str) -> list[SubtitleCue]:
    """解析 SRT 文本为结构化 SubtitleCue 列表，兼容 BOM、CRLF 及逗号/点号毫秒。"""
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []
    blocks = re.split(r"\n\s*\n", cleaned)
    cues: list[SubtitleCue] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        time_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if time_idx is None:
            continue
        times = _TIME_RE.findall(lines[time_idx])
        if len(times) < 2:
            continue
        start_ms = _to_ms(*times[0])
        end_ms = max(start_ms + 100, _to_ms(*times[1]))
        body = " ".join(lines[time_idx + 1 :]).strip()
        if not body:
            continue
        cues.append(
            SubtitleCue(
                index=len(cues) + 1,
                start_ms=start_ms,
                end_ms=end_ms,
                text=body,
            )
        )
    return cues


def parse_srt_file(path: Path) -> list[SubtitleCue]:
    return parse_srt_text(path.read_text(encoding="utf-8-sig"))


def format_srt(cues: list[SubtitleCue]) -> str:
    """将 SubtitleCue 列表序列化为标准 SRT 文本。"""
    blocks: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n"
            f"{ms_to_srt_timestamp(cue.start_ms)} --> {ms_to_srt_timestamp(cue.end_ms)}\n"
            f"{cue.text}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def group_cues_into_scenes(
    cues: list[SubtitleCue],
    target_sec: float = 18.0,
    min_sec: float = 10.0,
    max_sec: float = 28.0,
    audio_duration_ms: int | None = None,
) -> list[SceneSpec]:
    """
    将字幕条智能分组为连续无间隙的分幕场景（SceneSpec）。

    改进点：
    1. 优先在句末标点处断幕，避免一句话被硬拆到两张画布；
    2. 保证相邻分幕在时间轴上首尾无缝衔接（scene[i].end_ms == scene[i+1].start_ms），
       使总渲染视频时长与音频精确对齐，避免累计漂移。
    """
    if not cues:
        return []

    target_ms = int(target_sec * 1000)
    min_ms = int(min_sec * 1000)
    max_ms = int(max_sec * 1000)

    raw_buckets: list[list[SubtitleCue]] = []
    bucket: list[SubtitleCue] = []

    for cue in cues:
        if bucket:
            span_with = cue.end_ms - bucket[0].start_ms
            if span_with > max_ms:
                raw_buckets.append(bucket)
                bucket = []
        bucket.append(cue)
        span = bucket[-1].end_ms - bucket[0].start_ms
        ends_sentence = bool(_SENTENCE_END_RE.search(cue.text))
        if span >= target_ms and (ends_sentence or span >= int(target_ms * 1.15)):
            if span >= min_ms:
                raw_buckets.append(bucket)
                bucket = []
    if bucket:
        # 若尾幕过短且前面有幕，尝试合并进上一幕（只要不大幅超 max_ms）
        if raw_buckets and (bucket[-1].end_ms - bucket[0].start_ms) < min_ms * 0.45:
            prev = raw_buckets[-1]
            if (bucket[-1].end_ms - prev[0].start_ms) <= int(max_ms * 1.25):
                prev.extend(bucket)
            else:
                raw_buckets.append(bucket)
        else:
            raw_buckets.append(bucket)

    # 构造无缝时间轴：第 1 幕从 0ms 开始，中间幕无缝接续，末幕对齐音频总时长
    total_end = max(cues[-1].end_ms, audio_duration_ms or 0)
    scenes: list[SceneSpec] = []
    for idx, b in enumerate(raw_buckets):
        scene_start = 0 if idx == 0 else scenes[-1].end_ms
        if idx == len(raw_buckets) - 1:
            scene_end = max(total_end, b[-1].end_ms + 300)
        else:
            next_first_start = raw_buckets[idx + 1][0].start_ms
            # 取本幕末尾与下一幕开头的中点作为切幕点
            scene_end = max(b[-1].end_ms, (b[-1].end_ms + next_first_start) // 2)
        scene_id = f"scene-{idx + 1:02d}"
        scenes.append(
            SceneSpec(
                scene_index=idx + 1,
                scene_id=scene_id,
                start_ms=scene_start,
                end_ms=scene_end,
                duration_ms=max(1000, scene_end - scene_start),
                cue_range=[b[0].index, b[-1].index],
                text=" ".join(c.text for c in b).strip(),
                cues=list(b),
            )
        )
    return scenes
