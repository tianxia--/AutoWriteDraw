"""Antigravity CLI (`agy`) 直接生图适配器：
通过非交互模式 `agy -p "..." --mode auto --output-format json` 直接复用本机登录态生图，
无需额外配置第三方生图 API Key，同时支持传入风格参考图与原书构图参考图。
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from PIL import Image

from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import ImageGenerator, ImageGenRequest, ImageGenResult

_PATH_RE = re.compile(r"(/[^\s\"'<>|]+?\.(?:png|jpg|jpeg|webp))", re.IGNORECASE)


def _find_output_image_in_text(text: str) -> Path | None:
    for match in reversed(_PATH_RE.findall(text)):
        p = Path(match)
        if p.is_file() and p.stat().st_size > 1024:
            return p
    return None


class AgyCLIImageGenerator(ImageGenerator):
    provider_name = "agy"

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def generate(self, request: ImageGenRequest) -> ImageGenResult:
        agy_bin = self.cfg.resolved_agy_bin()
        if not agy_bin:
            raise RuntimeError(
                "未在本机检测到 Antigravity CLI (`agy`)。请先安装并登录 `agy`，"
                "或在网页右上角「⚙️ 模型与接口配置」中填写 AGY_CLI_PATH，或切换为其他生图后端。"
            )

        out_abs = request.output_path.resolve()
        out_abs.parent.mkdir(parents=True, exist_ok=True)
        # 记录调用前时间戳，便于兜底捕获生成结果
        if out_abs.exists():
            out_abs.unlink()

        ref_instructions: list[str] = []
        if request.source_image_path and request.source_image_path.is_file():
            ref_instructions.append(
                f"原书页面构图参考图路径：{request.source_image_path.resolve()}（请保留构图与动作，按新画风从零重绘）"
            )
        if request.reference_image_path and request.reference_image_path.is_file():
            ref_instructions.append(
                f"画风参考图路径：{request.reference_image_path.resolve()}（仅参考画风与笔触，不照搬内容）"
            )

        prompt = (
            "请调用你的图像生成能力生成一张完整、清晰的手绘白板/绘本插画，并将生成的最终图片保存（或复制）到以下绝对路径：\n"
            f"目标输出路径：{out_abs}\n"
            f"画幅比例：{request.aspect_ratio}\n"
            + ("\n".join(ref_instructions) + "\n" if ref_instructions else "")
            + "\n【生图提示词】\n"
            + (request.prompt_zh or request.prompt_en)
            + "\n\n完成后在回复中打印最终保存的图片绝对路径即可。"
        )

        cmd = [
            agy_bin,
            "-p",
            prompt,
            "--mode",
            "auto",
            "--effort",
            "low",
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
            "--output-format",
            "json",
            "--add-dir",
            str(self.cfg.project_root),
        ]

        last_err = ""
        backoff_secs = (15, 35, 60)
        max_attempts = 4
        for attempt in range(1, max_attempts + 1):
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=360)
            except subprocess.TimeoutExpired:
                last_err = f"第 {attempt} 次调用超时 (360s)"
                if out_abs.is_file() and out_abs.stat().st_size >= 1024:
                    break
                if attempt < max_attempts:
                    time.sleep(backoff_secs[min(attempt - 1, len(backoff_secs) - 1)])
                continue

            # 优先检查 agy 是否已直接写入目标文件
            if not out_abs.is_file() or out_abs.stat().st_size < 1024:
                combined = f"{res.stdout or ''}\n{res.stderr or ''}"
                parsed_text = combined
                try:
                    data = json.loads(res.stdout)
                    if isinstance(data, dict):
                        parsed_text = str(data.get("result") or data.get("response") or res.stdout) + "\n" + combined
                except Exception:
                    pass
                found = _find_output_image_in_text(parsed_text)
                if found and found.resolve() != out_abs:
                    with Image.open(found) as im:
                        im.convert("RGB").save(out_abs, format="PNG")

            if out_abs.is_file() and out_abs.stat().st_size >= 1024:
                break

            raw_out = (res.stderr or res.stdout or "").strip()
            low_out = raw_out.lower()
            last_err = f"exit={res.returncode}: {raw_out[:500]}"
            is_quota = any(k in low_out for k in ("429", "resource_exhausted", "quota exceeded", "exhausted your capacity"))
            if is_quota:
                raise RuntimeError(
                    f"Antigravity CLI (`agy`) 当前账号生图配额暂时用尽（HTTP 429），请待冷却重置后再试，或切换其他生图后端。详情：{raw_out[:480]}"
                )
            is_capacity = any(k in low_out for k in ("503", "unavailable", "no capacity", "overloaded"))
            if attempt < max_attempts:
                wait_s = backoff_secs[min(attempt - 1, len(backoff_secs) - 1)] if is_capacity else 8
                time.sleep(wait_s)

        if not out_abs.is_file() or out_abs.stat().st_size < 1024:
            raise RuntimeError(f"Antigravity CLI (`agy`) 经 {max_attempts} 次退避重试后仍未产出图片（服务端可能持续 503 满载）。最后错误：{last_err}")

        with Image.open(out_abs) as im:
            w, h = im.size
        return ImageGenResult(
            image_path=out_abs,
            provider=self.provider_name,
            width=w,
            height=h,
            metadata={"cli": agy_bin},
        )
