"""多幕拼接与音视频最终合成引擎（基于 FFmpeg，提供 PyAV 纯画面拼接兜底）。
特性：
1. 多幕拼接采用等时淡入淡出或硬切，严格保持总时长不变，杜绝长视频音画漂移；
2. 支持同时混音：主配音 + 程序化纸笔书写音效 + 背景音乐（BGM 自动循环降音）；
3. 支持可选硬字幕烧录（ASS/SRT），并在系统 ffmpeg 缺少 libass 时优雅降级为软字幕/无硬字幕。
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from auto_write_draw.audio.tts import probe_media_duration_ms
from auto_write_draw.models import ComposeOptions
from auto_write_draw.video.sfx import generate_pen_sfx_wav


def _require_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError(
            "未检测到系统 ffmpeg。请先安装 ffmpeg（macOS: brew install ffmpeg），"
            "才能执行音视频合流、转场与字幕烧录。"
        )
    return ffmpeg


def _escape_ffmpeg_subtitles_path(path: Path) -> str:
    """转义 FFmpeg subtitles 滤镜路径中的特殊字符。"""
    s = path.resolve().as_posix()
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _pyav_concat_fallback(scene_videos: list[Path], output_video: Path) -> Path:
    import av

    with av.open(str(scene_videos[0])) as first:
        vs = first.streams.video[0]
        w, h = vs.codec_context.width, vs.codec_context.height
        rate = vs.average_rate or 30

    with av.open(str(output_video), mode="w") as out:
        os_v = out.add_stream("h264", rate=rate)
        os_v.width, os_v.height = w, h
        os_v.pix_fmt = "yuv420p"
        os_v.options = {"crf": "22", "preset": "medium"}
        for clip in scene_videos:
            with av.open(str(clip)) as cont:
                for frame in cont.decode(video=0):
                    if frame.width != w or frame.height != h:
                        frame = frame.reformat(width=w, height=h)
                    for pkt in os_v.encode(frame):
                        out.mux(pkt)
        for pkt in os_v.encode(None):
            out.mux(pkt)
    return output_video


def concat_scenes_video(
    scene_videos: list[Path],
    output_video: Path,
    transition: str = "fade",
    transition_sec: float = 0.3,
) -> Path:
    """将多幕白板 MP4 按顺序拼接为统一视觉轨，严格保留每幕精确时长。"""
    if not scene_videos:
        raise ValueError("scene_videos 不能为空。")
    output_video.parent.mkdir(parents=True, exist_ok=True)
    if len(scene_videos) == 1:
        shutil.copy2(scene_videos[0], output_video)
        return output_video

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return _pyav_concat_fallback(scene_videos, output_video)

    # 先对每幕按需叠加边界微淡入/淡出（不缩减时长），再用 concat 合并
    temp_dir = Path(tempfile.mkdtemp(prefix="awd_concat_"))
    try:
        prepared: list[Path] = []
        use_fade = transition == "fade" and transition_sec > 0.05
        for idx, src in enumerate(scene_videos):
            if not use_fade:
                prepared.append(src)
                continue
            dur_s = max(0.8, probe_media_duration_ms(src) / 1000.0)
            fade_d = min(transition_sec, dur_s * 0.2)
            filters: list[str] = []
            if idx > 0:
                filters.append(f"fade=t=in:st=0:d={fade_d:.3f}")
            if idx < len(scene_videos) - 1:
                st_out = max(0.0, dur_s - fade_d)
                filters.append(f"fade=t=out:st={st_out:.3f}:d={fade_d:.3f}")
            if not filters:
                prepared.append(src)
                continue
            faded = temp_dir / f"clip_{idx:03d}.mp4"
            res = subprocess.run(
                [
                    ffmpeg, "-y", "-loglevel", "error",
                    "-i", str(src),
                    "-vf", ",".join(filters),
                    "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                    "-pix_fmt", "yuv420p",
                    str(faded),
                ],
                capture_output=True,
                text=True,
            )
            prepared.append(faded if res.returncode == 0 else src)

        list_file = temp_dir / "concat.txt"
        list_file.write_text(
            "\n".join(f"file '{p.resolve().as_posix()}'" for p in prepared) + "\n",
            encoding="utf-8",
        )

        # 优先无损拼接；若分辨率或时基不一致则重编码
        res = subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(list_file),
                "-c", "copy",
                str(output_video),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            res2 = subprocess.run(
                [
                    ffmpeg, "-y", "-loglevel", "error",
                    "-f", "concat", "-safe", "0",
                    "-i", str(list_file),
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-pix_fmt", "yuv420p",
                    "-vf", "scale='trunc(iw/2)*2':'trunc(ih/2)*2'",
                    str(output_video),
                ],
                capture_output=True,
                text=True,
            )
            if res2.returncode != 0:
                raise RuntimeError(f"FFmpeg 多幕拼接失败: {res2.stderr.strip()}")
        return output_video
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def compose_final_video(
    *,
    scene_videos: list[Path],
    output_mp4: Path,
    options: ComposeOptions,
    narration_audio: Path | None = None,
    srt_path: Path | None = None,
    global_pen_intervals_ms: list[tuple[int, int]] | None = None,
    total_duration_ms: int | None = None,
    work_dir: Path | None = None,
) -> Path:
    """执行完整后期合成：多幕视觉拼接 → 纸笔音效生成 → 音轨混音 → 硬字幕烧录 → 成片输出。"""
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    scratch = work_dir or output_mp4.parent
    scratch.mkdir(parents=True, exist_ok=True)

    visual_track = scratch / "_merged_visual.mp4"
    concat_scenes_video(
        scene_videos,
        visual_track,
        transition=options.transition,
        transition_sec=options.transition_sec,
    )

    video_dur_ms = total_duration_ms or probe_media_duration_ms(visual_track) or 5000

    # 准备音轨列表: (path, volume, loop)
    audio_tracks: list[tuple[Path, float, bool]] = []
    if narration_audio and narration_audio.is_file():
        audio_tracks.append((narration_audio, 1.0, False))

    if options.enable_pen_sfx and global_pen_intervals_ms:
        sfx_wav = scratch / "_pen_sfx.wav"
        generate_pen_sfx_wav(sfx_wav, video_dur_ms, global_pen_intervals_ms)
        audio_tracks.append((sfx_wav, max(0.0, min(1.5, options.pen_sfx_volume)), False))

    if options.bgm_path:
        bgm = Path(options.bgm_path).expanduser()
        if bgm.is_file():
            audio_tracks.append((bgm, max(0.0, min(1.0, options.bgm_volume)), True))

    should_burn_sub = bool(options.burn_subtitles and srt_path and srt_path.is_file())

    # 若无音频且不烧录字幕，直接输出拼接后的视频
    if not audio_tracks and not should_burn_sub:
        shutil.move(str(visual_track), str(output_mp4))
        return output_mp4

    ffmpeg = _require_ffmpeg()

    def _run_mux(burn_sub: bool) -> subprocess.CompletedProcess[str]:
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(visual_track)]
        for track_path, _, loop in audio_tracks:
            if loop:
                cmd.extend(["-stream_loop", "-1"])
            cmd.extend(["-i", str(track_path)])

        filter_parts: list[str] = []
        v_map = "0:v"
        if burn_sub and srt_path:
            esc = _escape_ffmpeg_subtitles_path(srt_path)
            style = "FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H00181818,BorderStyle=1,Outline=2,Shadow=1,MarginV=28"
            filter_parts.append(f"[0:v]subtitles='{esc}':force_style='{style}'[vout]")
            v_map = "[vout]"

        a_map: str | None = None
        if len(audio_tracks) == 1:
            vol = audio_tracks[0][1]
            if abs(vol - 1.0) > 0.01:
                filter_parts.append(f"[1:a]volume={vol:.3f}[aout]")
                a_map = "[aout]"
            else:
                a_map = "1:a"
        elif len(audio_tracks) > 1:
            mix_labels: list[str] = []
            for idx, (_, vol, _) in enumerate(audio_tracks, start=1):
                lbl = f"a{idx}"
                filter_parts.append(f"[{idx}:a]volume={vol:.3f}[{lbl}]")
                mix_labels.append(f"[{lbl}]")
            filter_parts.append(
                f"{''.join(mix_labels)}amix=inputs={len(audio_tracks)}:duration=first:dropout_transition=2:normalize=0[aout]"
            )
            a_map = "[aout]"

        if filter_parts:
            cmd.extend(["-filter_complex", ";".join(filter_parts)])

        cmd.extend(["-map", v_map])
        if a_map is not None:
            cmd.extend(["-map", a_map])

        if burn_sub:
            cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"])
        else:
            cmd.extend(["-c:v", "copy"])

        if a_map is not None:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-shortest"])

        cmd.extend(["-movflags", "+faststart", str(output_mp4)])
        return subprocess.run(cmd, capture_output=True, text=True)

    res = _run_mux(should_burn_sub)
    if res.returncode != 0 and should_burn_sub:
        # 某些精简版 ffmpeg 未编译 libass（无 subtitles 滤镜），降级为不烧录硬字幕但保留全部音视频
        res_fallback = _run_mux(False)
        if res_fallback.returncode != 0:
            raise RuntimeError(f"FFmpeg 音视频合成失败: {res_fallback.stderr.strip()}")
    elif res.returncode != 0:
        raise RuntimeError(f"FFmpeg 音视频合成失败: {res.stderr.strip()}")

    visual_track.unlink(missing_ok=True)
    return output_mp4
