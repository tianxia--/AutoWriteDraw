"""Gemini API 图片生成适配器：
同时支持 Gemini 原生生图模型（generateContent + 参考图垫图）与 Imagen 模型（predict）。
"""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

import httpx
from PIL import Image

from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import ImageGenerator, ImageGenRequest, ImageGenResult


class GeminiImageGenerator(ImageGenerator):
    provider_name = "gemini"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        if not self.cfg.gemini_api_key:
            raise ValueError("未配置 GEMINI_API_KEY，请在 .env 或环境变量中设置。")

        model = self.cfg.gemini_image_model
        if "imagen" in model.lower():
            raw_bytes = self._generate_imagen(model, request)
        else:
            raw_bytes = self._generate_native_gemini(model, request)

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_bytes(raw_bytes)
        with Image.open(request.output_path) as im:
            w, h = im.size
        return ImageGenResult(
            image_path=request.output_path,
            provider=self.provider_name,
            width=w,
            height=h,
            metadata={"model": model},
        )

    def _generate_native_gemini(self, model: str, request: ImageGenRequest) -> bytes:
        url = (
            f"{self.cfg.gemini_base_url}/v1beta/models/{model}:generateContent"
            f"?key={self.cfg.gemini_api_key}"
        )
        parts: list[dict] = []

        # 1. 若存在原书页面图（redraw 重绘模式），作为构图与动作参考图传入
        src_path = request.source_image_path
        if src_path and src_path.is_file():
            mime, _ = mimetypes.guess_type(str(src_path))
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime or "image/png",
                        "data": base64.b64encode(src_path.read_bytes()).decode("ascii"),
                    }
                }
            )
            parts.append(
                {
                    "text": (
                        "【图1为原书页面构图参考】请保留原页的分格结构、角色姿态与叙事布局，"
                        "严格用下方目标手绘风格从零重新绘制，切勿简单加滤镜。"
                    )
                }
            )

        # 2. 如果存在风格参考图，作为 inline_data 一并传入（配合提示词里的参考图隔离声明）
        ref_path = request.reference_image_path
        if ref_path and ref_path.is_file():
            mime, _ = mimetypes.guess_type(str(ref_path))
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime or "image/webp",
                        "data": base64.b64encode(ref_path.read_bytes()).decode("ascii"),
                    }
                }
            )

        parts.append({"text": request.prompt_zh or request.prompt_en})
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "responseModalities": ["TEXT", "IMAGE"],
            },
        }

        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])

        raise RuntimeError(f"Gemini 接口未返回图片数据，响应摘要: {str(data)[:400]}")

    def _generate_imagen(self, model: str, request: ImageGenRequest) -> bytes:
        url = (
            f"{self.cfg.gemini_base_url}/v1beta/models/{model}:predict"
            f"?key={self.cfg.gemini_api_key}"
        )
        payload = {
            "instances": [{"prompt": request.prompt_en or request.prompt_zh}],
            "parameters": {
                "sampleCount": 1,
                "aspectRatio": request.aspect_ratio,
            },
        }
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        predictions = data.get("predictions", [])
        if predictions and predictions[0].get("bytesBase64Encoded"):
            return base64.b64decode(predictions[0]["bytesBase64Encoded"])

        raise RuntimeError(f"Imagen 接口未返回图片数据，响应摘要: {str(data)[:400]}")
