"""音频与 SRT 字幕准备模块：
1. 纯文案 → Edge-TTS（免费，自动产出 MP3 + 精确时间戳 SRT）或 OpenAI TTS；
2. 已有音频 + SRT → 复制归档并探测音频精确时长；
3. 仅有音频无 SRT → 若安装了 faster-whisper 则自动转写 SRT；
4. 仅有 SRT 无音频 → 支持纯画面模式（不混音或后续补配音）。
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from auto_write_draw.audio.srt import format_srt, parse_srt_file
from auto_write_draw.audio.voice_providers import create_voice_provider, run_coro_sync
from auto_write_draw.config import AppConfig
from auto_write_draw.models import SubtitleCue

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；.!?;])\s*|\n+")


@dataclass
class AudioPrepResult:
    audio_path: Path | None
    srt_path: Path
    cues: list[SubtitleCue]
    duration_ms: int


def probe_media_duration_ms(media_path: Path) -> int:
    """精确探测音视频时长（毫秒）：WAV 直读标准库 wave，其他格式依次尝试 ffprobe / ffmpeg / PyAV。"""
    if media_path.suffix.lower() == ".wav" and media_path.is_file():
        try:
            import wave

            with wave.open(str(media_path), "rb") as wf:
                rate = wf.getframerate()
                if rate > 0:
                    return max(0, int(round(wf.getnframes() / rate * 1000.0)))
        except Exception:
            pass

    ffprobe = shutil.which("ffprobe")
    if ffprobe is not None:
        res = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            try:
                return max(0, int(round(float(res.stdout.strip()) * 1000)))
            except ValueError:
                pass

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is not None:
        res = subprocess.run([ffmpeg, "-i", str(media_path)], capture_output=True, text=True)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr or "")
        if m:
            hours, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return max(0, int(round(((hours * 60 + mins) * 60 + secs) * 1000)))

    try:
        import av

        with av.open(str(media_path)) as container:
            if container.duration:
                return int(round(container.duration / 1000.0))
    except Exception:
        pass
    return 0


def split_script_sentences(script: str, max_chars: int = 28) -> list[str]:
    """将纯文案切分为适合朗读与字幕展示的自然短句。"""
    chunks = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(script.strip()) if seg.strip()]
    sentences: list[str] = []
    for chunk in chunks:
        if len(chunk) <= max_chars:
            sentences.append(chunk)
            continue
        # 过长句子按逗号/顿号二次拆分
        sub_parts = re.split(r"(?<=[，,、：:])\s*", chunk)
        buf = ""
        for part in sub_parts:
            if not part:
                continue
            if buf and len(buf) + len(part) > max_chars:
                sentences.append(buf.strip())
                buf = part
            else:
                buf += part
        if buf.strip():
            sentences.append(buf.strip())
    return sentences


def _merge_word_events_into_cues(
    word_events: list[tuple[int, int, str]],
    script_text: str,
) -> list[SubtitleCue]:
    """
    将 edge-tts 返回的词级/句级时间戳聚合为可读的句级 SubtitleCue。
    兼容 edge-tts v6（WordBoundary）和 v7（SentenceBoundary / WordBoundary）。
    """
    if not word_events:
        return []

    cues: list[SubtitleCue] = []
    buf_text = ""
    buf_start: int | None = None
    buf_end = 0

    for start_ms, end_ms, token in word_events:
        if buf_start is None:
            buf_start = start_ms
        # 英文单词间补空格，中文直接拼接
        if buf_text and buf_text[-1].isascii() and token and token[0].isascii():
            buf_text += " " + token
        else:
            buf_text += token
        buf_end = max(buf_end, end_ms)

        is_punct_end = bool(re.search(r"[。！？；.!?;]$", buf_text.strip()))
        is_comma_break = len(buf_text) >= 16 and bool(re.search(r"[，,、：:]$", buf_text.strip()))
        if is_punct_end or is_comma_break or len(buf_text) >= 26:
            cues.append(
                SubtitleCue(
                    index=len(cues) + 1,
                    start_ms=buf_start,
                    end_ms=max(buf_start + 200, buf_end),
                    text=buf_text.strip(),
                )
            )
            buf_text = ""
            buf_start = None

    if buf_text.strip() and buf_start is not None:
        cues.append(
            SubtitleCue(
                index=len(cues) + 1,
                start_ms=buf_start,
                end_ms=max(buf_start + 200, buf_end),
                text=buf_text.strip(),
            )
        )

    # 若 edge-tts 未返回标点导致文本与原脚本有轻微差异，保留其精准时间戳
    if not cues and script_text.strip():
        return _estimate_cues_from_duration(script_text, max(3000, buf_end))
    return cues


def _estimate_cues_from_duration(script_text: str, total_ms: int) -> list[SubtitleCue]:
    """按字符权重均匀估算句级时间戳（用于无词级时间戳的 TTS 兜底）。"""
    sentences = split_script_sentences(script_text)
    if not sentences:
        return []
    weights = [max(2, len(re.sub(r"\s+", "", s))) for s in sentences]
    total_weight = sum(weights)
    cursor = 0
    cues: list[SubtitleCue] = []
    for idx, (sent, w) in enumerate(zip(sentences, weights), start=1):
        dur = int(round(total_ms * (w / total_weight))) if idx < len(sentences) else max(300, total_ms - cursor)
        end_ms = min(total_ms, cursor + max(300, dur))
        cues.append(SubtitleCue(index=idx, start_ms=cursor, end_ms=end_ms, text=sent))
        cursor = end_ms
    return cues


async def _synthesize_edge_tts_async(
    script_text: str,
    audio_out: Path,
    voice: str,
    rate: str,
) -> list[SubtitleCue]:
    import edge_tts

    communicate = edge_tts.Communicate(script_text, voice=voice, rate=rate)
    word_events: list[tuple[int, int, str]] = []
    sentence_events: list[tuple[int, int, str]] = []

    audio_out.parent.mkdir(parents=True, exist_ok=True)
    with audio_out.open("wb") as f:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                f.write(chunk["data"])
            elif ctype in ("WordBoundary", "SentenceBoundary"):
                # edge-tts 的 offset/duration 单位为 100 纳秒（1 ms = 10,000 ticks）
                start_ms = int(chunk["offset"] // 10_000)
                dur_ms = int(chunk["duration"] // 10_000)
                txt = str(chunk.get("text", "")).strip()
                if txt:
                    event = (start_ms, start_ms + max(80, dur_ms), txt)
                    if ctype == "SentenceBoundary":
                        sentence_events.append(event)
                    else:
                        word_events.append(event)

    if sentence_events:
        return [
            SubtitleCue(index=i, start_ms=s, end_ms=e, text=t)
            for i, (s, e, t) in enumerate(sentence_events, start=1)
        ]
    if word_events:
        return _merge_word_events_into_cues(word_events, script_text)
    duration_ms = probe_media_duration_ms(audio_out) or max(3000, len(script_text) * 240)
    return _estimate_cues_from_duration(script_text, duration_ms)


def _run_coro_sync(coro):
    """兼容同步脚本与已运行事件循环（如 FastAPI）的安全协程执行器。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def synthesize_with_edge_tts(
    script_text: str,
    audio_out: Path,
    srt_out: Path,
    voice: str = "zh-CN-YunxiNeural",
    rate: str = "+0%",
) -> AudioPrepResult:
    """使用 Edge-TTS 将文案合成为 MP3 并输出同步 SRT 字幕。"""
    cues = _run_coro_sync(_synthesize_edge_tts_async(script_text, audio_out, voice, rate))
    duration_ms = probe_media_duration_ms(audio_out)
    if duration_ms <= 0 and cues:
        duration_ms = cues[-1].end_ms
    srt_out.parent.mkdir(parents=True, exist_ok=True)
    srt_out.write_text(format_srt(cues), encoding="utf-8")
    return AudioPrepResult(
        audio_path=audio_out,
        srt_path=srt_out,
        cues=cues,
        duration_ms=duration_ms,
    )


def synthesize_with_openai_tts(
    script_text: str,
    audio_out: Path,
    srt_out: Path,
    cfg: AppConfig,
    voice: str = "alloy",
    model: str = "gpt-4o-mini-tts",
) -> AudioPrepResult:
    """使用 OpenAI / 兼容接口合成配音，并根据音频总时长自动切分 SRT。"""
    if not cfg.openai_api_key:
        raise ValueError("使用 OpenAI TTS 需要配置 OPENAI_API_KEY。")

    audio_out.parent.mkdir(parents=True, exist_ok=True)
    url = f"{cfg.openai_base_url}/audio/speech"
    headers = {"Authorization": f"Bearer {cfg.openai_api_key}"}
    payload = {
        "model": model,
        "voice": voice,
        "input": script_text,
        "response_format": "mp3",
    }
    with httpx.Client(timeout=120.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        audio_out.write_bytes(resp.content)

    duration_ms = probe_media_duration_ms(audio_out) or max(3000, len(script_text) * 240)
    cues = _estimate_cues_from_duration(script_text, duration_ms)
    srt_out.parent.mkdir(parents=True, exist_ok=True)
    srt_out.write_text(format_srt(cues), encoding="utf-8")
    return AudioPrepResult(
        audio_path=audio_out,
        srt_path=srt_out,
        cues=cues,
        duration_ms=duration_ms,
    )


def transcribe_audio_to_srt(audio_path: Path, srt_out: Path, model_size: str = "base") -> list[SubtitleCue]:
    """当用户仅提供音频文件时，可选使用 faster-whisper 本地转写 SRT。"""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "检测到仅提供了音频而未提供 SRT 字幕。请同时传入 --srt，"
            "或安装本地语音识别依赖：pip install faster-whisper"
        ) from exc

    model = WhisperModel(model_size, device="auto", compute_type="int8")
    segments, _ = model.transcribe(str(audio_path), vad_filter=True)
    cues: list[SubtitleCue] = []
    for seg in segments:
        txt = seg.text.strip()
        if not txt:
            continue
        cues.append(
            SubtitleCue(
                index=len(cues) + 1,
                start_ms=int(round(seg.start * 1000)),
                end_ms=int(round(seg.end * 1000)),
                text=txt,
            )
        )
    srt_out.parent.mkdir(parents=True, exist_ok=True)
    srt_out.write_text(format_srt(cues), encoding="utf-8")
    return cues


def prepare_audio_and_srt(
    project_dir: Path,
    cfg: AppConfig,
    *,
    script_text: str | None = None,
    audio_path: Path | None = None,
    srt_path: Path | None = None,
    tts_provider: str | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
) -> AudioPrepResult:
    """
    统一入口：根据用户提供的素材组合，在 project_dir/media/ 下准备好标准化的音频与 SRT。
    支持：
      - audio + srt（直接导入）
      - 仅 srt（纯画面模式，不配音）
      - 仅 audio（自动用 faster-whisper 转写 SRT）
      - script_text（调用 TTS 自动生成 MP3 + SRT；若 TTS 不可用则报错提示）
    """
    media_dir = project_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    dst_srt = media_dir / "narration.srt"

    if audio_path and srt_path:
        dst_audio = media_dir / f"narration{audio_path.suffix.lower() or '.mp3'}"
        if audio_path.resolve() != dst_audio.resolve():
            shutil.copy2(audio_path, dst_audio)
        if srt_path.resolve() != dst_srt.resolve():
            shutil.copy2(srt_path, dst_srt)
        cues = parse_srt_file(dst_srt)
        duration_ms = probe_media_duration_ms(dst_audio) or (cues[-1].end_ms if cues else 0)
        return AudioPrepResult(dst_audio, dst_srt, cues, duration_ms)

    if audio_path and not srt_path:
        dst_audio = media_dir / f"narration{audio_path.suffix.lower() or '.mp3'}"
        if audio_path.resolve() != dst_audio.resolve():
            shutil.copy2(audio_path, dst_audio)
        cues = transcribe_audio_to_srt(dst_audio, dst_srt)
        duration_ms = probe_media_duration_ms(dst_audio) or (cues[-1].end_ms if cues else 0)
        return AudioPrepResult(dst_audio, dst_srt, cues, duration_ms)

    if srt_path and not audio_path:
        if srt_path.resolve() != dst_srt.resolve():
            shutil.copy2(srt_path, dst_srt)
        cues = parse_srt_file(dst_srt)
        duration_ms = cues[-1].end_ms if cues else 0
        return AudioPrepResult(None, dst_srt, cues, duration_ms)

    if script_text and script_text.strip():
        provider = (tts_provider or cfg.tts_provider or "edge").lower()
        voice = tts_voice or cfg.tts_voice
        rate = tts_rate or cfg.tts_rate
        dst_audio = media_dir / "narration.mp3"
        if provider == "openai":
            return synthesize_with_openai_tts(script_text.strip(), dst_audio, dst_srt, cfg, voice=voice)
        if provider == "none":
            # 纯文案无配音调试模式：按语速估算字幕时间轴（每字约 240ms）
            est_ms = max(4000, len(re.sub(r"\s+", "", script_text)) * 240)
            cues = _estimate_cues_from_duration(script_text.strip(), est_ms)
            dst_srt.write_text(format_srt(cues), encoding="utf-8")
            return AudioPrepResult(None, dst_srt, cues, est_ms)
        return synthesize_with_edge_tts(script_text.strip(), dst_audio, dst_srt, voice=voice, rate=rate)

    raise ValueError("必须提供以下至少一种输入：script_text（文案）、srt_path（字幕）或 audio_path（音频）。")


# ──────────────────────────────────────────────────────────────
# 整本绘本 / 漫画：多角色按格精准配音与全书音轨拼接
# ──────────────────────────────────────────────────────────────
EDGE_SPEAKER_VOICES_ZH: dict[str, str] = {
    "narrator": "zh-CN-XiaoxiaoNeural",
    "child": "zh-CN-XiaoyiNeural",
    "female": "zh-CN-XiaochenNeural",
    "male": "zh-CN-YunxiNeural",
    "elder": "zh-CN-YunjianNeural",
    "cheerful": "zh-CN-YunxiaNeural",
}

EDGE_SPEAKER_VOICES_EN: dict[str, str] = {
    "narrator": "en-US-AriaNeural",
    "child": "en-US-AnaNeural",
    "female": "en-US-JennyNeural",
    "male": "en-US-GuyNeural",
    "elder": "en-US-ChristopherNeural",
    "cheerful": "en-US-AnaNeural",
}


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))

OPENAI_SPEAKER_VOICES: dict[str, str] = {
    "narrator": "nova",
    "child": "shimmer",
    "female": "alloy",
    "male": "echo",
    "elder": "onyx",
    "cheerful": "fable",
}


@dataclass
class PanelTiming:
    panel_index: int
    start_ms: int        # 相对本页开头的开始时间
    duration_ms: int     # 本格绘制+讲述时长
    subtitle: str


@dataclass
class PageAudioPlan:
    page_id: str
    start_ms: int        # 相对整本书开头的开始时间
    end_ms: int
    duration_ms: int
    cues: list[SubtitleCue] = field(default_factory=list)
    panel_timings: list[PanelTiming] = field(default_factory=list)


@dataclass
class BookAudioResult:
    audio_path: Path | None
    srt_path: Path
    total_duration_ms: int
    cues: list[SubtitleCue]
    page_plans: dict[str, PageAudioPlan]


def _make_silence_wav(path: Path, duration_ms: int, sample_rate: int = 24000) -> Path:
    import wave

    n_samples = max(1, int(round(sample_rate * duration_ms / 1000.0)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_samples)
    return path


def _normalize_clip_wav(src: Path, dst_wav: Path, sample_rate: int = 24000) -> Path:
    """将任意格式语音片段统一转为 24kHz 单声道 WAV，确保拼接零杂音、时长精确。"""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("多角色整书配音拼接需要系统安装 ffmpeg（macOS: brew install ffmpeg）。")
    res = subprocess.run(
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-i", str(src),
            "-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le",
            str(dst_wav),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"语音片段转码失败: {res.stderr.strip()}")
    return dst_wav


def _concat_wavs_to_mp3(wav_list: list[Path], output_mp3: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("拼接全书配音需要系统安装 ffmpeg。")
    list_file = output_mp3.parent / "_audio_concat.txt"
    list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in wav_list) + "\n",
        encoding="utf-8",
    )
    try:
        res = subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(list_file),
                "-c:a", "libmp3lame", "-b:a", "192k",
                str(output_mp3),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"全书音轨拼接失败: {res.stderr.strip()}")
        return output_mp3
    finally:
        list_file.unlink(missing_ok=True)


async def _edge_tts_single_line(text: str, out_mp3: Path, voice: str, rate: str) -> None:
    import edge_tts

    comm = edge_tts.Communicate(text, voice=voice, rate=rate)
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    await comm.save(str(out_mp3))


def _openai_tts_single_line(text: str, out_mp3: Path, voice: str, cfg: AppConfig) -> None:
    if not cfg.openai_api_key:
        raise ValueError("使用 OpenAI TTS 需要配置 OPENAI_API_KEY。")
    url = f"{cfg.openai_base_url}/audio/speech"
    headers = {"Authorization": f"Bearer {cfg.openai_api_key}"}
    payload = {"model": "gpt-4o-mini-tts", "voice": voice, "input": text, "response_format": "mp3"}
    with httpx.Client(timeout=90.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        out_mp3.parent.mkdir(parents=True, exist_ok=True)
        out_mp3.write_bytes(resp.content)


def synthesize_book_audio(
    project_dir: Path,
    pages_payload: list[dict[str, Any]],
    cfg: AppConfig,
    *,
    tts_provider: str | None = None,
    narrator_voice: str | None = None,
    tts_rate: str | None = None,
    multi_voice: bool = True,
    line_gap_ms: int = 220,
    page_pause_ms: int = 550,
    on_progress: Callable[[float, str], None] | None = None,
) -> BookAudioResult:
    """
    为整本绘本/漫画逐页逐格合成多角色配音，并严格对齐全书音轨、SRT 与每格动画起止时间。

    pages_payload 每项结构：
      {
        "pageId": "page-01",
        "panelCount": 3,
        "lines": [{"panelIndex": 1, "speaker": "narrator", "speakerName": "旁白", "text": "..."}]
      }
    """
    provider_obj = create_voice_provider(tts_provider, cfg)
    rate = tts_rate or cfg.tts_rate
    media_dir = project_dir / "media"
    seg_dir = media_dir / "segments"
    media_dir.mkdir(parents=True, exist_ok=True)
    seg_dir.mkdir(parents=True, exist_ok=True)

    use_real_audio = provider_obj.produces_audio
    wav_sequence: list[Path] = []
    silence_line = _make_silence_wav(seg_dir / "_sil_line.wav", line_gap_ms) if use_real_audio else None
    silence_page = _make_silence_wav(seg_dir / "_sil_page.wav", page_pause_ms) if use_real_audio else None

    all_cues: list[SubtitleCue] = []
    page_plans: dict[str, PageAudioPlan] = {}
    global_cursor_ms = 0
    clip_counter = 0

    total_lines = sum(max(1, len(p.get("lines", []))) for p in pages_payload)
    done_lines = 0

    for page_item in pages_payload:
        page_id = str(page_item["pageId"])
        panel_count = max(1, int(page_item.get("panelCount", 1)))
        lines = list(page_item.get("lines", []))
        page_start_ms = global_cursor_ms
        page_cues: list[SubtitleCue] = []

        # 记录每个分格收到的台词起止区间（相对本页开头）
        panel_spans: dict[int, list[tuple[int, int, str]]] = {i: [] for i in range(1, panel_count + 1)}

        for li, line in enumerate(lines):
            txt = str(line.get("text", "")).strip()
            if not txt:
                continue
            pidx = max(1, min(panel_count, int(line.get("panelIndex", 1))))
            speaker = str(line.get("speaker", "narrator")).strip().lower() if multi_voice else "narrator"
            speaker_name = str(line.get("speakerName", "")).strip()

            if on_progress:
                on_progress(
                    done_lines / max(1, total_lines),
                    f"正在配音 {page_id} 第 {pidx} 格（{provider_obj.provider_name} · {speaker_name or speaker}）...",
                )

            clip_counter += 1
            if use_real_audio:
                raw_audio = seg_dir / f"seg_{clip_counter:04d}.mp3"
                norm_wav = seg_dir / f"seg_{clip_counter:04d}.wav"
                provider_obj.synthesize_line(
                    txt,
                    raw_audio,
                    speaker=speaker,
                    narrator_voice=narrator_voice,
                    rate=rate,
                )
                _normalize_clip_wav(raw_audio, norm_wav)
                dur_ms = max(400, probe_media_duration_ms(norm_wav))
                wav_sequence.append(norm_wav)
            else:
                dur_ms = max(1200, len(re.sub(r"\s+", "", txt)) * 180)

            cue_start = global_cursor_ms
            cue_end = cue_start + dur_ms
            display_txt = f"【{speaker_name}】{txt}" if (multi_voice and speaker != "narrator" and speaker_name) else txt
            cue = SubtitleCue(index=len(all_cues) + 1, start_ms=cue_start, end_ms=cue_end, text=display_txt)
            all_cues.append(cue)
            page_cues.append(cue)

            rel_start = cue_start - page_start_ms
            rel_end = cue_end - page_start_ms
            panel_spans[pidx].append((rel_start, rel_end, display_txt))

            global_cursor_ms = cue_end
            done_lines += 1

            # 句间微停顿
            if li < len(lines) - 1:
                if use_real_audio and silence_line:
                    wav_sequence.append(silence_line)
                global_cursor_ms += line_gap_ms

        # 页尾翻页凝视停顿（让观众看清完整画页再翻到下一页）
        if use_real_audio and silence_page:
            wav_sequence.append(silence_page)
        global_cursor_ms += page_pause_ms

        page_dur_ms = max(1500, global_cursor_ms - page_start_ms)

        # 为本页每个分格整理精确连续的 (start_ms, duration_ms)
        panel_timings: list[PanelTiming] = []
        last_rel_end = 0
        for pidx in range(1, panel_count + 1):
            spans = panel_spans[pidx]
            if spans:
                st_ms = spans[0][0]
                en_ms = spans[-1][1]
                sub = " ".join(s[2] for s in spans).strip()
            else:
                # 某格恰好没台词时，给它分配一个紧凑的绘制槽位，确保画面不缺失
                st_ms = min(last_rel_end, max(0, page_dur_ms - page_pause_ms - 500))
                en_ms = min(page_dur_ms - page_pause_ms, st_ms + 700)
                sub = ""
            st_ms = max(last_rel_end, st_ms)
            dur_p = max(450, en_ms - st_ms)
            if st_ms + dur_p > page_dur_ms - 200:
                dur_p = max(350, page_dur_ms - 200 - st_ms)
            panel_timings.append(PanelTiming(panel_index=pidx, start_ms=st_ms, duration_ms=dur_p, subtitle=sub))
            last_rel_end = st_ms + dur_p

        page_plans[page_id] = PageAudioPlan(
            page_id=page_id,
            start_ms=page_start_ms,
            end_ms=global_cursor_ms,
            duration_ms=page_dur_ms,
            cues=page_cues,
            panel_timings=panel_timings,
        )

    srt_out = media_dir / "narration.srt"
    srt_out.write_text(format_srt(all_cues), encoding="utf-8")

    audio_out: Path | None = None
    if use_real_audio and wav_sequence:
        if on_progress:
            on_progress(0.95, "正在拼接全书多角色配音音轨...")
        audio_out = _concat_wavs_to_mp3(wav_sequence, media_dir / "narration.mp3")

    if on_progress:
        on_progress(1.0, f"全书配音完成，总时长 {global_cursor_ms / 1000:.1f}s。")

    return BookAudioResult(
        audio_path=audio_out,
        srt_path=srt_out,
        total_duration_ms=global_cursor_ms,
        cues=all_cues,
        page_plans=page_plans,
    )
