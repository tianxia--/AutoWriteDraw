"""可插拔图片生成后端抽象基类与工厂。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from auto_write_draw.config import AppConfig

ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (1536, 864),
    "9:16": (864, 1536),
    "1:1": (1024, 1024),
    "4:3": (1280, 960),
}


@dataclass
class ImageGenRequest:
    prompt_zh: str
    prompt_en: str
    output_path: Path
    aspect_ratio: str = "16:9"
    reference_image_path: Path | None = None   # handraw-style 风格参考图
    source_image_path: Path | None = None      # 整书重绘模式下的原书页构图参考图
    scene_title: str = ""
    scene_text: str = ""
    style_id: str = ""


@dataclass
class ImageGenResult:
    image_path: Path
    provider: str
    width: int
    height: int
    metadata: dict[str, str]


class ImageGenerator(ABC):
    """生图后端统一接口。"""

    provider_name: str = "base"

    @abstractmethod
    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        """生成图片并写入 request.output_path。"""


def resolve_dimensions(aspect_ratio: str) -> tuple[int, int]:
    return ASPECT_DIMENSIONS.get(aspect_ratio, (1536, 864))


def create_image_generator(provider: str, cfg: AppConfig) -> ImageGenerator:
    """根据 provider 名称实例化对应的真实图片生成适配器。"""
    name = (provider or cfg.image_provider or "gemini").strip().lower()
    if name in ("agy", "antigravity"):
        from .agy_cli import AgyCLIImageGenerator

        return AgyCLIImageGenerator(cfg)
    if name in ("claude-svg", "claude", "svg"):
        from .claude_svg import ClaudeSVGImageGenerator

        return ClaudeSVGImageGenerator(cfg)
    if name == "gemini":
        from .gemini import GeminiImageGenerator

        return GeminiImageGenerator(cfg)
    if name in ("openai", "openai-compat", "openai_compat"):
        from .openai_compat import OpenAICompatImageGenerator

        return OpenAICompatImageGenerator(cfg)
    if name == "comfyui":
        from .comfyui import ComfyUIImageGenerator

        return ComfyUIImageGenerator(cfg)
    if name == "mock":
        from .mock import MockSketchImageGenerator

        return MockSketchImageGenerator(cfg)
    raise ValueError(
        f"不支持的图片生成后端: '{provider}'，可选: agy | claude-svg | gemini | openai | comfyui"
    )
