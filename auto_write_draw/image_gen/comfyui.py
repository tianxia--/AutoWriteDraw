"""本地 ComfyUI API 适配器：
支持用户提供自定义 API Workflow JSON（自动替换 {{PROMPT}} / {{WIDTH}} / {{HEIGHT}} / {{SEED}}），
内置 SDXL / SDXL-Lightning 自动适配，自动探测本地已安装 Checkpoint 与最优采样参数。
"""
from __future__ import annotations

import copy
import json
import random
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import (
    ImageGenerator,
    ImageGenRequest,
    ImageGenResult,
)

# SDXL 原生最佳桶分辨率（64 像素对齐，兼顾 M3 MPS 速度与构图比例稳定）
_SDXL_BUCKETS: dict[str, tuple[int, int]] = {
    "16:9": (1216, 704),
    "9:16": (704, 1216),
    "1:1": (1024, 1024),
    "4:3": (1152, 896),
    "3:4": (896, 1152),
}

_DEFAULT_WORKFLOW: dict[str, Any] = {
    "3": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 42,
            "steps": 6,
            "cfg": 2.0,
            "sampler_name": "euler",
            "scheduler": "sgm_uniform",
            "denoise": 1.0,
            "model": ["4", 0],
            "positive": ["6", 0],
            "negative": ["7", 0],
            "latent_image": ["5", 0],
        },
    },
    "4": {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": "DreamShaperXL_Lightning.safetensors"},
    },
    "5": {
        "class_type": "EmptyLatentImage",
        "inputs": {"width": 1216, "height": 704, "batch_size": 1},
    },
    "6": {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": "{{PROMPT}}", "clip": ["4", 1]},
    },
    "7": {
        "class_type": "CLIPTextEncode",
        "inputs": {
            "text": (
                "photorealistic, 3d render, photograph, dark background, cluttered background, "
                "blurry, low quality, messy text, garbled letters, watermark, signature, "
                "frame, border, hand holding pen, human hand"
            ),
            "clip": ["4", 1],
        },
    },
    "8": {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
    },
    "9": {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": "autowritedraw", "images": ["8", 0]},
    },
}


def _resolve_sdxl_dims(aspect_ratio: str) -> tuple[int, int]:
    return _SDXL_BUCKETS.get((aspect_ratio or "16:9").strip(), (1216, 704))


def _replace_placeholders(obj: Any, prompt: str, width: int, height: int, seed: int) -> Any:
    if isinstance(obj, str):
        if obj == "{{WIDTH}}":
            return width
        if obj == "{{HEIGHT}}":
            return height
        if obj == "{{SEED}}":
            return seed
        return obj.replace("{{PROMPT}}", prompt)
    if isinstance(obj, list):
        return [_replace_placeholders(item, prompt, width, height, seed) for item in obj]
    if isinstance(obj, dict):
        return {k: _replace_placeholders(v, prompt, width, height, seed) for k, v in obj.items()}
    return obj


def _build_sdxl_prompt(request: ImageGenRequest) -> str:
    """将结构化多段提示词精炼为 SDXL CLIP 友好的高权重手绘英文描述。"""
    raw_en = (request.prompt_en or "").strip()
    if not raw_en:
        return (
            "hand-drawn editorial ink and watercolor illustration on clean warm cream paper background, "
            "crisp dark ink outlines, generous negative space, clear storytelling composition, no text, "
            + (request.prompt_zh or request.scene_text or "")[:240]
        )

    art_style = ""
    scene_desc = ""
    for line in raw_en.splitlines():
        s = line.strip()
        if s.startswith("Art style:"):
            art_style = s.split(":", 1)[1].strip().rstrip(".")
        elif s.startswith("Scene narrative"):
            scene_desc = s.split(":", 1)[1].strip()

    # 移除参考图元指令与长段中文（SDXL 英文 CLIP 对英文视觉标签响应最佳）
    clean_scene = re.sub(r"分镜\s*\d+[｜|][^。！？\n]*", "", scene_desc)
    clean_scene = re.sub(r"(?:画面|口播)[：:]\s*", "", clean_scene).strip()

    parts = [
        "masterpiece hand-drawn illustration",
        art_style or "editorial vintage ink and soft watercolor illustration",
        "crisp dark ink outlines, clean uniform light warm paper background, generous negative space",
        "2 to 3 clearly separated visual clusters, pure visual storytelling, no text, no letters",
    ]
    if clean_scene:
        parts.append(clean_scene[:280])
    elif request.scene_text:
        parts.append(request.scene_text[:200])
    return ", ".join(p for p in parts if p)


class ComfyUIImageGenerator(ImageGenerator):
    provider_name = "comfyui"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def _discover_checkpoints(self, client: httpx.Client, base: str) -> list[str]:
        try:
            resp = client.get(f"{base}/object_info/CheckpointLoaderSimple", timeout=10.0)
            resp.raise_for_status()
            info = resp.json()
            ckpt_def = info.get("CheckpointLoaderSimple", {}).get("input", {}).get("required", {}).get("ckpt_name", [])
            if ckpt_def and isinstance(ckpt_def[0], list):
                return [str(x) for x in ckpt_def[0]]
        except Exception:
            pass
        return []

    def _load_workflow(
        self,
        prompt: str,
        width: int,
        height: int,
        installed_ckpts: list[str],
    ) -> dict[str, Any]:
        seed = random.randint(1, 2**31 - 1)
        is_custom = False
        if self.cfg.comfyui_workflow_path:
            wf_path = Path(self.cfg.comfyui_workflow_path).expanduser()
            if not wf_path.is_file():
                raise FileNotFoundError(f"ComfyUI 工作流文件不存在: {wf_path}")
            raw = json.loads(wf_path.read_text(encoding="utf-8"))
            is_custom = True
        else:
            raw = copy.deepcopy(_DEFAULT_WORKFLOW)

        patched = _replace_placeholders(raw, prompt, width, height, seed)

        chosen_ckpt = ""
        for node in patched.values():
            if not isinstance(node, dict):
                continue
            ctype = node.get("class_type", "")
            inputs = node.get("inputs", {})
            if ctype == "CheckpointLoaderSimple" and isinstance(inputs, dict):
                wanted = str(inputs.get("ckpt_name", ""))
                if installed_ckpts:
                    if wanted not in installed_ckpts:
                        # 优先匹配 Lightning / Turbo，其次选第一个可用模型
                        preferred = next(
                            (c for c in installed_ckpts if any(k in c.lower() for k in ("lightning", "turbo", "xl"))),
                            installed_ckpts[0],
                        )
                        inputs["ckpt_name"] = preferred
                chosen_ckpt = str(inputs.get("ckpt_name", ""))
            elif ctype == "EmptyLatentImage" and isinstance(inputs, dict):
                inputs["width"] = (width // 64) * 64
                inputs["height"] = (height // 64) * 64

        # 自动调整 KSampler 种子，非自定义工作流下根据模型类型匹配步数/CFG
        ckpt_low = chosen_ckpt.lower()
        is_fast = any(k in ckpt_low for k in ("lightning", "turbo"))
        for node in patched.values():
            if not isinstance(node, dict):
                continue
            if node.get("class_type") == "KSampler" and isinstance(node.get("inputs"), dict):
                inputs = node["inputs"]
                inputs["seed"] = seed
                if not is_custom:
                    if is_fast:
                        inputs["steps"] = 6
                        inputs["cfg"] = 2.0
                        inputs["sampler_name"] = "euler"
                        inputs["scheduler"] = "sgm_uniform"
                    else:
                        inputs["steps"] = 24
                        inputs["cfg"] = 7.0
                        inputs["sampler_name"] = "euler"
                        inputs["scheduler"] = "normal"

        return patched

    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        width, height = _resolve_sdxl_dims(request.aspect_ratio)
        prompt_text = _build_sdxl_prompt(request)
        client_id = str(uuid.uuid4())
        base = self.cfg.comfyui_base_url

        try:
            with httpx.Client(timeout=120.0) as client:
                installed_ckpts = self._discover_checkpoints(client, base)
                if not self.cfg.comfyui_workflow_path and not installed_ckpts:
                    raise RuntimeError(
                        f"本地 ComfyUI ({base}) 尚未检测到任何 Checkpoint 模型文件，"
                        "请将 .safetensors 模型放入 ~/ComfyUI/models/checkpoints/ 目录后重试。"
                    )

                workflow = self._load_workflow(prompt_text, width, height, installed_ckpts)
                submit = client.post(f"{base}/prompt", json={"prompt": workflow, "client_id": client_id})
                if submit.status_code >= 400:
                    raise RuntimeError(f"ComfyUI 拒绝了工作流 (HTTP {submit.status_code}): {submit.text[:400]}")
                prompt_id = submit.json()["prompt_id"]

                image_info: dict[str, str] | None = None
                deadline = time.time() + 360.0
                while time.time() < deadline:
                    hist_resp = client.get(f"{base}/history/{prompt_id}")
                    hist_resp.raise_for_status()
                    hist = hist_resp.json()
                    if prompt_id in hist:
                        entry = hist[prompt_id]
                        status_str = (entry.get("status") or {}).get("status_str", "")
                        if status_str == "error":
                            raise RuntimeError(f"ComfyUI 执行工作流失败: {json.dumps(entry.get('status'), ensure_ascii=False)[:400]}")
                        outputs = entry.get("outputs", {})
                        for node_out in outputs.values():
                            images = node_out.get("images", [])
                            if images:
                                image_info = images[0]
                                break
                        if image_info:
                            break
                    time.sleep(0.8)

                if not image_info:
                    raise TimeoutError(f"ComfyUI 生图超时 (prompt_id={prompt_id})")

                view_resp = client.get(
                    f"{base}/view",
                    params={
                        "filename": image_info["filename"],
                        "subfolder": image_info.get("subfolder", ""),
                        "type": image_info.get("type", "output"),
                    },
                )
                view_resp.raise_for_status()
                raw_bytes = view_resp.content
        except httpx.ConnectError as exc:
            raise RuntimeError(
                f"无法连接到本地 ComfyUI ({base})。请确认 ComfyUI 已启动（可在终端运行 "
                "`~/ComfyUI/.venv/bin/python ~/ComfyUI/main.py --listen 127.0.0.1 --port 8188`）。"
            ) from exc

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_bytes(raw_bytes)
        with Image.open(request.output_path) as im:
            w, h = im.size
        return ImageGenResult(
            image_path=request.output_path,
            provider=self.provider_name,
            width=w,
            height=h,
            metadata={"prompt_id": prompt_id},
        )
