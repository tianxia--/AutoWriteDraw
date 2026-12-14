"""程序化纸笔书写音效生成器：
根据每幕渲染产出的笔尖绘制活跃区间（active_intervals_ms），用纯 NumPy 合成柔和的
纸面沙沙写字声 WAV，实现「落笔有声、停笔静音」的沉浸式白板观感。
"""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


def generate_pen_sfx_wav(
    output_wav: Path,
    total_duration_ms: int,
    active_intervals_ms: list[tuple[int, int]],
    sample_rate: int = 22050,
    seed: int = 42,
) -> Path:
    """生成与笔迹绘制严格同步的 16-bit PCM 单声道纸笔沙沙音效 WAV。"""
    n_samples = max(1, int(round(sample_rate * max(100, total_duration_ms) / 1000.0)))
    rng = np.random.default_rng(seed)

    # 1. 生成白噪声并通过简单差分 + 滑动平均形成中高频纸张摩擦质感
    noise = rng.standard_normal(n_samples).astype(np.float32)
    # 高通去除低频轰鸣
    hp = np.empty_like(noise)
    hp[0] = noise[0]
    hp[1:] = noise[1:] - 0.82 * noise[:-1]
    # 轻微低通去除刺耳毛刺
    kernel = np.array([0.2, 0.3, 0.3, 0.2], dtype=np.float32)
    textured = np.convolve(hp, kernel, mode="same")

    # 2. 用柔和低频包络模拟运笔顿挫（约 5.5Hz + 2.3Hz 组合）
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    rhythm = 0.55 + 0.30 * np.sin(2.0 * np.pi * 5.5 * t) + 0.15 * np.sin(2.0 * np.pi * 2.3 * t + 0.9)
    textured *= rhythm

    # 3. 按绘制活跃区间构造平滑门控包络（避免突兀爆音）
    gate = np.zeros(n_samples, dtype=np.float32)
    fade_len = max(1, int(sample_rate * 0.04))  # 40ms 淡入淡出
    for start_ms, end_ms in active_intervals_ms:
        i0 = max(0, min(n_samples, int(round(start_ms * sample_rate / 1000.0))))
        i1 = max(i0, min(n_samples, int(round(end_ms * sample_rate / 1000.0))))
        if i1 <= i0:
            continue
        seg_len = i1 - i0
        env = np.ones(seg_len, dtype=np.float32)
        f = min(fade_len, seg_len // 2)
        if f > 0:
            ramp = np.linspace(0.0, 1.0, f, dtype=np.float32)
            env[:f] = ramp
            env[-f:] = ramp[::-1]
        gate[i0:i1] = np.maximum(gate[i0:i1], env)

    signal = textured * gate
    peak = float(np.max(np.abs(signal)))
    if peak > 1e-6:
        signal = signal / peak * 0.35

    pcm = np.clip(signal * 32767.0, -32768, 32767).astype(np.int16)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return output_wav
