"""可插拔语音合成（TTS）厂商与模型适配器：
方便随时切换不同声音厂商或自建语音模型，而无需改动上游故事与下游渲染逻辑。

已内置：
  - edge       : 微软 Edge 免费神经语音（自动按中英文 & 角色路由音色）
  - openai     : OpenAI TTS 及任意兼容 `/audio/speech` 的服务（如本地 CosyVoice / Fish Speech 兼容网关）
  - elevenlabs : ElevenLabs 多语言高质量拟真声音
  - minimax    : MiniMax Speech 中文/多语种情感声音
  - http       : 通用自定义 HTTP 声音网关（POST JSON {text, speaker, voice, rate} 返回音频流）
  - none       : 无配音占位模式（按语速估算时长，离线快速跑通画面流程）
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from auto_write_draw.config import AppConfig

EDGE_VOICES_ZH: dict[str, str] = {
    "narrator": "zh-CN-XiaoxiaoNeural",
    "child": "zh-CN-XiaoyiNeural",
    "female": "zh-CN-XiaochenNeural",
    "male": "zh-CN-YunxiNeural",
    "elder": "zh-CN-YunjianNeural",
    "cheerful": "zh-CN-YunxiaNeural",
}

EDGE_VOICES_EN: dict[str, str] = {
    "narrator": "en-US-AriaNeural",
    "child": "en-US-AnaNeural",
    "female": "en-US-JennyNeural",
    "male": "en-US-GuyNeural",
    "elder": "en-US-ChristopherNeural",
    "cheerful": "en-US-AnaNeural",
}

OPENAI_VOICES: dict[str, str] = {
    "narrator": "nova",
    "child": "shimmer",
    "female": "alloy",
    "male": "echo",
    "elder": "onyx",
    "cheerful": "fable",
}


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def run_coro_sync(coro):
    """兼容同步脚本与已运行事件循环（FastAPI）的安全协程执行器。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def load_custom_voice_map() -> dict[str, str]:
    """从环境变量 AWD_TTS_VOICE_MAP（JSON 字符串）读取自定义角色->音色映射。"""
    raw = os.getenv("AWD_TTS_VOICE_MAP", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {str(k).lower(): str(v) for k, v in parsed.items() if str(v).strip()}
    except json.JSONDecodeError:
        pass
    return {}


class VoiceProvider(ABC):
    """声音厂商/模型统一抽象接口。"""

    provider_name: str = "base"
    produces_audio: bool = True

    def __init__(self, cfg: AppConfig, voice_map: dict[str, str] | None = None) -> None:
        self.cfg = cfg
        self.custom_voice_map = {**load_custom_voice_map(), **(voice_map or {})}

    @abstractmethod
    def synthesize_line(
        self,
        text: str,
        out_path: Path,
        *,
        speaker: str = "narrator",
        narrator_voice: str | None = None,
        rate: str = "+0%",
    ) -> Path | None:
        """将单句文本合成为音频文件写入 out_path；若为无音频模式返回 None。"""


class SilentVoiceProvider(VoiceProvider):
    """无配音占位模式：不生成音频，便于先跑通视觉与动画流程。"""

    provider_name = "none"
    produces_audio = False

    def synthesize_line(self, text: str, out_path: Path, *, speaker: str = "narrator", narrator_voice: str | None = None, rate: str = "+0%") -> Path | None:
        return None


class EdgeTTSVoiceProvider(VoiceProvider):
    provider_name = "edge"

    def _pick_voice(self, text: str, speaker: str, narrator_voice: str | None) -> str:
        spk = speaker.lower()
        if spk in self.custom_voice_map:
            return self.custom_voice_map[spk]
        is_zh = has_cjk(text)
        table = EDGE_VOICES_ZH if is_zh else EDGE_VOICES_EN
        if spk == "narrator" and narrator_voice:
            v_is_zh = narrator_voice.lower().startswith("zh-")
            if v_is_zh == is_zh:
                return narrator_voice
        return table.get(spk, table["narrator"])

    def synthesize_line(self, text: str, out_path: Path, *, speaker: str = "narrator", narrator_voice: str | None = None, rate: str = "+0%") -> Path | None:
        import edge_tts

        voice = self._pick_voice(text, speaker, narrator_voice)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        async def _save() -> None:
            comm = edge_tts.Communicate(text, voice=voice, rate=rate)
            await comm.save(str(out_path))

        run_coro_sync(_save())
        return out_path


class OpenAIVoiceProvider(VoiceProvider):
    """OpenAI TTS 及任意 OpenAI-compatible 声音模型网关（支持本地 CosyVoice/Fish Speech 代理）。"""

    provider_name = "openai"

    def synthesize_line(self, text: str, out_path: Path, *, speaker: str = "narrator", narrator_voice: str | None = None, rate: str = "+0%") -> Path | None:
        api_key = os.getenv("TTS_API_KEY", "").strip() or self.cfg.openai_api_key
        base_url = (os.getenv("TTS_BASE_URL", "").strip() or self.cfg.openai_base_url).rstrip("/")
        model = os.getenv("TTS_MODEL", "").strip() or "gpt-4o-mini-tts"
        if not api_key and "127.0.0.1" not in base_url and "localhost" not in base_url:
            raise ValueError("使用 OpenAI/兼容 TTS 需要配置 TTS_API_KEY 或 OPENAI_API_KEY。")

        spk = speaker.lower()
        voice = (
            self.custom_voice_map.get(spk)
            or (narrator_voice if (spk == "narrator" and narrator_voice) else None)
            or OPENAI_VOICES.get(spk, "nova")
        )
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        payload = {"model": model, "voice": voice, "input": text, "response_format": "mp3"}
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(f"{base_url}/audio/speech", headers=headers, json=payload)
            resp.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(resp.content)
        return out_path


class ElevenLabsVoiceProvider(VoiceProvider):
    """ElevenLabs 高拟真配音适配器（配置 ELEVENLABS_API_KEY 及 AWD_TTS_VOICE_MAP 即可切换）。"""

    provider_name = "elevenlabs"

    def synthesize_line(self, text: str, out_path: Path, *, speaker: str = "narrator", narrator_voice: str | None = None, rate: str = "+0%") -> Path | None:
        api_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
        if not api_key:
            raise ValueError("使用 ElevenLabs 需要配置 ELEVENLABS_API_KEY。")
        spk = speaker.lower()
        voice_id = (
            self.custom_voice_map.get(spk)
            or (narrator_voice if (spk == "narrator" and narrator_voice) else None)
            or os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM").strip()
        )
        model_id = os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2").strip()
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
        headers = {"xi-api-key": api_key, "Accept": "audio/mpeg", "Content-Type": "application/json"}
        payload = {"text": text, "model_id": model_id}
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(resp.content)
        return out_path


class MiniMaxVoiceProvider(VoiceProvider):
    """MiniMax Speech 语音厂商适配器（配置 MINIMAX_API_KEY 与 MINIMAX_GROUP_ID）。"""

    provider_name = "minimax"

    def synthesize_line(self, text: str, out_path: Path, *, speaker: str = "narrator", narrator_voice: str | None = None, rate: str = "+0%") -> Path | None:
        api_key = os.getenv("MINIMAX_API_KEY", "").strip()
        group_id = os.getenv("MINIMAX_GROUP_ID", "").strip()
        if not api_key or not group_id:
            raise ValueError("使用 MiniMax TTS 需要配置 MINIMAX_API_KEY 与 MINIMAX_GROUP_ID。")
        spk = speaker.lower()
        voice_id = (
            self.custom_voice_map.get(spk)
            or (narrator_voice if (spk == "narrator" and narrator_voice) else None)
            or os.getenv("MINIMAX_VOICE_ID", "female-shaonv").strip()
        )
        model = os.getenv("MINIMAX_TTS_MODEL", "speech-02-hd").strip()
        url = f"https://api.minimax.chat/v1/t2a_v2?GroupId={group_id}"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": model,
            "text": text,
            "stream": False,
            "voice_setting": {"voice_id": voice_id, "speed": 1.0, "vol": 1.0, "pitch": 0},
            "audio_setting": {"sample_rate": 24000, "bitrate": 128000, "format": "mp3", "channel": 1},
        }
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        hex_audio = data.get("data", {}).get("audio", "")
        if not hex_audio:
            raise RuntimeError(f"MiniMax 未返回音频数据: {str(data)[:300]}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(bytes.fromhex(hex_audio))
        return out_path


class CustomHTTPVoiceProvider(VoiceProvider):
    """通用自定义 HTTP 声音模型网关适配器：POST JSON {text, speaker, voice, rate} 返回音频流。"""

    provider_name = "http"

    def synthesize_line(self, text: str, out_path: Path, *, speaker: str = "narrator", narrator_voice: str | None = None, rate: str = "+0%") -> Path | None:
        url = os.getenv("AWD_TTS_HTTP_URL", "").strip()
        if not url:
            raise ValueError("使用自定义 HTTP 声音网关需要配置 AWD_TTS_HTTP_URL。")
        token = os.getenv("AWD_TTS_HTTP_TOKEN", "").strip()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        spk = speaker.lower()
        voice = self.custom_voice_map.get(spk) or narrator_voice or spk
        payload = {"text": text, "speaker": spk, "voice": voice, "rate": rate}
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(resp.content)
        return out_path


def create_voice_provider(
    provider: str | None,
    cfg: AppConfig,
    voice_map: dict[str, str] | None = None,
) -> VoiceProvider:
    name = (provider or cfg.tts_provider or "edge").strip().lower()
    if name == "edge":
        return EdgeTTSVoiceProvider(cfg, voice_map)
    if name in ("openai", "openai-compat", "openai_compat"):
        return OpenAIVoiceProvider(cfg, voice_map)
    if name == "elevenlabs":
        return ElevenLabsVoiceProvider(cfg, voice_map)
    if name == "minimax":
        return MiniMaxVoiceProvider(cfg, voice_map)
    if name in ("http", "custom"):
        return CustomHTTPVoiceProvider(cfg, voice_map)
    if name in ("none", "silent", "off"):
        return SilentVoiceProvider(cfg, voice_map)
    raise ValueError(
        f"不支持的语音厂商 '{name}'，可选: edge | openai | elevenlabs | minimax | http | none"
    )
