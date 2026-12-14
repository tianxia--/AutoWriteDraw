"""OpenAI（gpt-image-1 / dall-e-3）及任意 OpenAI 兼容中转接口适配器。"""
from __future__ import annotations

import base64

import httpx
from PIL import Image

from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import ImageGenerator, ImageGenRequest, ImageGenResult

_OPENAI_SIZE_MAP: dict[str, str] = {
    "16:9": "1536x1024",
    "9:16": "1024x1536",
    "1:1": "1024x1024",
    "4:3": "1536x1024",
}


class OpenAICompatImageGenerator(ImageGenerator):
    provider_name = "openai"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        if not self.cfg.openai_api_key:
            raise ValueError("未配置 OPENAI_API_KEY，请在 .env 或环境变量中设置。")

        model = self.cfg.openai_image_model
        size = _OPENAI_SIZE_MAP.get(request.aspect_ratio, "1536x1024")
        if "dall-e-3" in model.lower():
            size = {
                "16:9": "1792x1024",
                "9:16": "1024x1792",
                "1:1": "1024x1024",
            }.get(request.aspect_ratio, "1792x1024")

        url = f"{self.cfg.openai_base_url}/images/generations"
        headers = {"Authorization": f"Bearer {self.cfg.openai_api_key}"}
        payload: dict = {
            "model": model,
            "prompt": request.prompt_zh or request.prompt_en,
            "n": 1,
            "size": size,
        }
        if "dall-e" in model.lower():
            payload["response_format"] = "b64_json"

        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

            items = data.get("data", [])
            if not items:
                raise RuntimeError(f"OpenAI 生图接口未返回 data，响应: {str(data)[:400]}")
            first = items[0]
            if first.get("b64_json"):
                raw_bytes = base64.b64decode(first["b64_json"])
            elif first.get("url"):
                img_resp = client.get(first["url"])
                img_resp.raise_for_status()
                raw_bytes = img_resp.content
            else:
                raise RuntimeError("返回数据中既无 b64_json 也无 url。")

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_bytes(raw_bytes)
        with Image.open(request.output_path) as im:
            w, h = im.size
        return ImageGenResult(
            image_path=request.output_path,
            provider=self.provider_name,
            width=w,
            height=h,
            metadata={"model": model, "size": size},
        )
