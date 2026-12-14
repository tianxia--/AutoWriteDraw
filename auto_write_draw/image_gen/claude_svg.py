"""Claude CLI (`claude`) 矢量手绘 SVG 实时生图适配器：
直接调用本机已登录的 `claude -p` 生成手绘风格 SVG 矢量插画，再用 PyMuPDF 栅格化为高清 PNG。
无需任何外部生图 API Key，尤其适合科普讲解、信息图、架构图与极简卡通白板动画！
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from PIL import Image

from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import (
    ImageGenerator,
    ImageGenRequest,
    ImageGenResult,
    resolve_dimensions,
)

_SVG_RE = re.compile(r"<svg\b[\s\S]*?</svg>", re.IGNORECASE)


class ClaudeSVGImageGenerator(ImageGenerator):
    provider_name = "claude-svg"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        claude_bin = self.cfg.resolved_claude_bin()
        if not claude_bin:
            raise RuntimeError(
                "未在本机检测到 Claude CLI (`claude`)。请先安装并登录 Claude Code，"
                "或在网页「⚙️ 模型与接口配置」中配置 CLAUDE_CLI_PATH。"
            )

        w, h = resolve_dimensions(request.aspect_ratio)
        prompt = (
            f"You are an expert editorial & whiteboard explainer illustrator.\n"
            f"Generate ONE complete, visually rich, hand-drawn whiteboard-style SVG illustration "
            f"with exact dimensions `viewBox=\"0 0 {w} {h}\" width=\"{w}\" height=\"{h}\"`.\n\n"
            "STRICT VISUAL RULES:\n"
            "1. Background: clean warm cream paper `<rect width='100%' height='100%' fill='#F6F1E3'/>`.\n"
            "2. Visual quality: Create a genuine, detailed, charming hand-drawn explainer illustration with 2 to 4 clearly separated visual panels/zones "
            "(arranged left-to-right for landscape or top-to-bottom for portrait) with crisp dark ink outlines (`#1f2430`, stroke-width 3-5, round linecaps/joins) "
            "and cohesive soft pastel watercolor-like accent fills. Draw expressive characters, diagrams, arrows, icons, and concise Chinese or English labels "
            "(use `font-family=\"PingFang SC, Microsoft YaHei, sans-serif\"`) directly illustrating the narrative below.\n"
            "3. Do NOT draw hands, pens, watermarks, or empty placeholder boxes. Make the drawing genuinely informative and visually appealing.\n"
            "4. Output ONLY the raw `<svg ...>...</svg>` XML code. No markdown fences, no explanation.\n\n"
            f"Scene Title: {request.scene_title}\n"
            f"Style & Scene Brief:\n{request.prompt_zh or request.prompt_en}\n"
        )

        cmd = [claude_bin, "-p", prompt]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode != 0:
            raise RuntimeError(f"Claude CLI 调用失败 (exit={res.returncode}): {(res.stderr or res.stdout)[:400]}")

        match = _SVG_RE.search(res.stdout or "")
        if not match:
            raise RuntimeError(f"Claude CLI 返回中未找到有效 <svg> 标签: {(res.stdout or '')[:300]}")

        svg_code = match.group(0)
        # 确保 xmlns 存在，避免 PyMuPDF 解析失败
        if "xmlns=" not in svg_code[:200]:
            svg_code = svg_code.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)

        try:
            import pymupdf
        except ImportError as exc:
            raise RuntimeError("栅格化 SVG 需要 PyMuPDF：pip install pymupdf") from exc

        doc = pymupdf.open(stream=svg_code.encode("utf-8"), filetype="svg")
        try:
            page = doc[0]
            scale_x = w / max(1.0, page.rect.width)
            scale_y = h / max(1.0, page.rect.height)
            mat = pymupdf.Matrix(scale_x, scale_y)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        finally:
            doc.close()

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(request.output_path, format="PNG")
        # 同步保存 SVG 源文件便于后续精修
        request.output_path.with_suffix(".svg").write_text(svg_code, encoding="utf-8")

        return ImageGenResult(
            image_path=request.output_path,
            provider=self.provider_name,
            width=im.width,
            height=im.height,
            metadata={"cli": claude_bin, "format": "svg->png"},
        )
