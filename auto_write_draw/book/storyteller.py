"""跨页记忆「看图讲故事」引擎（VLM Storyteller）：
逐页阅读绘本/漫画图片与分格编号，滚动维护：
  1. story_summary（前情提要，确保整本故事前后呼应、剧情连贯）；
  2. character_bible（角色外观圣经，若开启 handraw-style 重绘模式，锁定所有角色跨页一致）；
  3. panel_lines（精确到每一格、并标注说话角色 speaker 的台词与旁白，供多角色配音与按格锁帧）。
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import cv2
import httpx

from auto_write_draw.animator.strokes import imread_any
from auto_write_draw.book.ingestor import BookPage
from auto_write_draw.book.panel_detector import PanelBox
from auto_write_draw.config import AppConfig

NARRATOR_STYLE_PROMPTS: dict[str, str] = {
    "bedtime": "温暖、富有画面感与童趣的儿童绘本讲故事口吻（像妈妈/绘本老师在讲睡前故事，多用生动拟声词与温柔过渡句，让孩子听得入迷）。",
    "comic": "生动紧凑、充满张力与节奏感的漫画说书/漫剧演绎口吻（旁白交代场景转折，人物对白自然鲜活、有情绪起伏）。",
    "bilingual": "中英双语亲子绘本口吻（每格先用温暖简短的中文讲述，再补一句地道简短的英文表达，适合儿童启蒙）。",
    "explainer": "清晰流畅的故事解说口吻，逻辑连贯，善于衔接上一页与下一页的因果关系。",
}


@dataclass
class PanelLine:
    """单个分格内的一句旁白或角色台词。"""

    panel_index: int
    speaker: str        # narrator | child | female | male | elder | cheerful
    speaker_name: str   # 具体角色名，如 "旁白"、"小兔子"、"大灰狼"
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "panelIndex": self.panel_index,
            "speaker": self.speaker,
            "speakerName": self.speaker_name,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PanelLine":
        return cls(
            panel_index=int(data.get("panelIndex", 1)),
            speaker=str(data.get("speaker", "narrator")),
            speaker_name=str(data.get("speakerName", "旁白")),
            text=str(data.get("text", "")).strip(),
        )


@dataclass
class PageStoryResult:
    page_index: int
    page_id: str
    page_summary: str
    scene_visual_prompt: str
    lines: list[PanelLine] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        return " ".join(ln.text for ln in self.lines if ln.text).strip()


@dataclass
class StoryContext:
    book_title: str
    story_summary: str = ""
    character_bible: dict[str, str] = field(default_factory=dict)


def _render_numbered_guide_jpeg(image_path: Path, panels: list[PanelBox]) -> bytes:
    """在图片副本上叠加清晰的编号方框（1, 2, 3...），帮助多模态模型精准对应每一格！"""
    img = imread_any(image_path)
    if img is None:
        raise FileNotFoundError(f"无法读取页面图片: {image_path}")
    h, w = img.shape[:2]
    scale = min(1.0, 1024.0 / max(w, h))
    vis = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)

    for p in panels:
        x0, y0 = int(p.x * scale), int(p.y * scale)
        x1, y1 = int((p.x + p.width) * scale), int((p.y + p.height) * scale)
        cv2.rectangle(vis, (x0, y0), (x1, y1), (0, 120, 255), 3)
        cv2.circle(vis, (x0 + 22, y0 + 22), 18, (0, 120, 255), -1)
        cv2.putText(vis, str(p.index), (x0 + 14, y0 + 29), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)

    ok, buf = cv2.imencode(".jpg", vis, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
    if not ok:
        raise RuntimeError("JPEG 编码失败")
    return buf.tobytes()


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    match = re.search(r"\{[\s\S]*\}", raw_text)
    if not match:
        raise ValueError(f"模型未返回有效 JSON 对象: {raw_text[:200]}")
    return json.loads(match.group(0))


def _resolve_vlm_backend(cfg: AppConfig) -> str:
    pref = (cfg.vlm_provider or "auto").strip().lower()
    if pref != "auto":
        return pref
    if cfg.llm_api_key:
        return "openai"
    if cfg.gemini_api_key:
        return "gemini"
    if cfg.resolved_agy_bin():
        return "agy"
    if cfg.resolved_claude_bin():
        return "claude"
    return "none"


def _call_vlm_for_page(
    page: BookPage,
    panels: list[PanelBox],
    ctx: StoryContext,
    *,
    book_type: str,
    narrator_style: str,
    multi_voice: bool,
    total_pages: int,
    cfg: AppConfig,
) -> tuple[PageStoryResult, str, dict[str, str]]:
    """调用多模态视觉后端（OpenAI 兼容 / Gemini API / agy CLI / claude CLI）阅读带格号标注的书页。"""
    jpeg_bytes = _render_numbered_guide_jpeg(page.image_path, panels)
    b64 = base64.b64encode(jpeg_bytes).decode("ascii")

    style_desc = NARRATOR_STYLE_PROMPTS.get(narrator_style, NARRATOR_STYLE_PROMPTS["bedtime"])
    speaker_instruction = (
        "支持多角色分饰配音：旁白用 speaker='narrator'，人物对白根据角色年龄性别从 "
        "['child', 'female', 'male', 'elder', 'cheerful'] 中选择合适声线，并填写 speakerName。"
        if multi_voice
        else "全程采用统一单人旁白演绎，所有台词统一设置 speaker='narrator'、speakerName='旁白'。"
    )
    char_bible_str = json.dumps(ctx.character_bible, ensure_ascii=False) if ctx.character_bible else "（尚无记录，如本页出现主要角色请记录外观特征）"
    embedded_hint = f"\n【本页原书内嵌文字】\n{page.embedded_text}\n" if page.embedded_text else ""

    prompt = (
        f"你是一位顶级的{'漫画分镜漫剧导演' if book_type == 'comic' else '儿童绘本故事大王'}。\n"
        f"正在串讲整本书：《{ctx.book_title}》，当前是第 {page.page_index}/{total_pages} 页。\n"
        f"画面上已用橙色数字框标出 {len(panels)} 个先后绘制区域（编号 1 到 {len(panels)}）。\n"
        f"{embedded_hint}\n"
        f"【前情提要】\n{ctx.story_summary or '这是全书开篇，请用自然引人入胜的开场串起故事。'}\n\n"
        f"【已记录的角色外观圣经】\n{char_bible_str}\n\n"
        f"【讲述风格要求】\n{style_desc}\n{speaker_instruction}\n\n"
        "请仔细阅读画面中的细节与文字气泡（如果有），按编号 1 到 N 的顺序把本页自然地接续在上一页之后讲出来。\n"
        "请严格输出一个纯 JSON 对象（不要 markdown 代码块），包含字段：\n"
        "{\n"
        '  "pageSummary": "一句话概括本页发生了什么",\n'
        '  "updatedStorySummary": "合并前情与本页后的 150 字以内滚动剧情摘要（供下一页衔接）",\n'
        '  "characterBible": {"角色名": "固定外观特征（发型、服装颜色、体态道具，供跨页重绘保持一致）"},\n'
        '  "sceneVisualPrompt": "详细描述本页核心构图、人物动作、表情与环境的中文画面描述（供风格重绘使用）",\n'
        '  "lines": [\n'
        '    {"panelIndex": 1, "speaker": "narrator", "speakerName": "旁白", "text": "对应第1格的连贯讲述或对白"}\n'
        "  ]\n"
        "}\n"
        f"要求：每个 panelIndex（1..{len(panels)}）至少有一条连贯的 text，语句流畅自然，与上一页过渡顺滑。"
    )

    backend = _resolve_vlm_backend(cfg)
    content = ""

    if backend == "openai" and cfg.llm_api_key:
        payload = {
            "model": cfg.llm_model,
            "temperature": 0.45,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                }
            ],
        }
        headers = {"Authorization": f"Bearer {cfg.llm_api_key}"}
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(f"{cfg.llm_base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
    elif backend == "gemini" and cfg.gemini_api_key:
        vision_model = "gemini-2.0-flash"
        url = f"{cfg.gemini_base_url}/v1beta/models/{vision_model}:generateContent?key={cfg.gemini_api_key}"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                        {"text": prompt},
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.45},
        }
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        content = "\n".join(str(p.get("text", "")) for p in parts if p.get("text"))
    elif backend in ("agy", "claude"):
        cli_bin = cfg.resolved_agy_bin() if backend == "agy" else cfg.resolved_claude_bin()
        if not cli_bin:
            raise RuntimeError(f"未检测到 {backend} CLI 可执行文件")
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            tf.write(jpeg_bytes)
            guide_path = Path(tf.name)
        try:
            cli_prompt = f"请先读取并仔细查看图片文件：{guide_path.resolve()}\n\n{prompt}"
            cmd = (
                [cli_bin, "-p", cli_prompt, "--mode", "auto", "--output-format", "json"]
                if backend == "agy"
                else [cli_bin, "-p", cli_prompt]
            )
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if res.returncode != 0:
                raise RuntimeError(f"{backend} CLI 执行失败: {(res.stderr or res.stdout)[:300]}")
            content = res.stdout or ""
            if backend == "agy":
                try:
                    outer = json.loads(content)
                    if isinstance(outer, dict) and outer.get("result"):
                        content = str(outer["result"])
                except Exception:
                    pass
        finally:
            guide_path.unlink(missing_ok=True)
    else:
        raise RuntimeError("未配置可用的视觉理解后端（API Key 或 agy/claude CLI）")

    parsed = _extract_json_object(content)
    raw_lines = parsed.get("lines") or []
    lines: list[PanelLine] = []
    for item in raw_lines:
        txt = str(item.get("text", "")).strip()
        if not txt:
            continue
        pidx = max(1, min(len(panels), int(item.get("panelIndex", 1))))
        spk = str(item.get("speaker", "narrator")).strip().lower()
        if not multi_voice:
            spk = "narrator"
        lines.append(
            PanelLine(
                panel_index=pidx,
                speaker=spk,
                speaker_name=str(item.get("speakerName") or ("旁白" if spk == "narrator" else spk)),
                text=txt,
            )
        )

    if not lines:
        lines = [
            PanelLine(
                panel_index=p.index,
                speaker="narrator",
                speaker_name="旁白",
                text=parsed.get("pageSummary") or f"我们翻到第 {page.page_index} 页，故事继续展开。",
            )
            for p in panels
        ]

    merged_bible = dict(ctx.character_bible)
    if isinstance(parsed.get("characterBible"), dict):
        for k, v in parsed["characterBible"].items():
            if str(k).strip() and str(v).strip():
                merged_bible[str(k).strip()] = str(v).strip()

    new_summary = str(parsed.get("updatedStorySummary") or parsed.get("pageSummary") or ctx.story_summary).strip()
    page_res = PageStoryResult(
        page_index=page.page_index,
        page_id=page.page_id,
        page_summary=str(parsed.get("pageSummary", "")).strip(),
        scene_visual_prompt=str(parsed.get("sceneVisualPrompt", "")).strip(),
        lines=lines,
    )
    return page_res, new_summary, merged_bible


def _infer_speaker_from_text(text: str, multi_voice: bool) -> tuple[str, str]:
    """针对带引号对话的绘本原文做轻量角色声线推理（无 VLM 时也能分角色朗读）。"""
    if not multi_voice:
        return "narrator", "旁白"
    low = text.lower()
    # 先匹配长辈（避免 dad 误命中 dadu / dadi）
    if re.search(r"\b(dadu|grandpa|grandfather)\b", low) or any(k in low for k in ("爷爷", "外公")):
        return "elder", "Dadu" if "dadu" in low else "爷爷"
    if re.search(r"\b(dadi|grandma|grandmother)\b", low) or any(k in low for k in ("奶奶", "外婆")):
        return "female", "Dadi" if "dadi" in low else "奶奶"
    if re.search(r"\b(ammi|mom|mama|mother)\b", low) or any(k in low for k in ("妈妈", "母亲")):
        return "female", "Ammi" if "ammi" in low else "妈妈"
    if re.search(r"\b(abbu|dad|papa|father)\b", low) or any(k in low for k in ("爸爸", "父亲")):
        return "male", "Abbu" if "abbu" in low else "爸爸"
    if re.search(r"\b(wonders|cries|asks|baby|child)\b", low) or ("“" in text and "says" not in low):
        return "child", "Shanu" if "shanu" in low else "Child"
    return "narrator", "Narrator"


def _fallback_page_story(
    page: BookPage,
    panels: list[PanelBox],
    book_title: str,
    custom_page_text: str = "",
    multi_voice: bool = True,
) -> PageStoryResult:
    """优先使用用户分页文案或 PDF 内嵌原书文本；若均为空则生成导读占位旁白。"""
    source_text = custom_page_text.strip() or page.embedded_text.strip()
    lines: list[PanelLine] = []
    if source_text:
        chunks = [c.strip() for c in re.split(r"(?<=[。！？!?.”\"])\s+(?=[“\"A-Z\u4e00-\u9fff])|\n+", source_text) if c.strip()]
        if not chunks:
            chunks = [source_text]
        spk, spk_name = _infer_speaker_from_text(source_text, multi_voice)
        if len(chunks) <= len(panels):
            # 每句只分配给对应顺序区域，绝不重复朗读同一句
            for ci, chunk in enumerate(chunks):
                lines.append(PanelLine(panel_index=panels[ci].index, speaker=spk, speaker_name=spk_name, text=chunk))
        else:
            for i, p in enumerate(panels):
                c_start = (i * len(chunks)) // len(panels)
                c_end = ((i + 1) * len(chunks)) // len(panels)
                txt = " ".join(chunks[c_start:c_end]).strip()
                if txt:
                    lines.append(PanelLine(panel_index=p.index, speaker=spk, speaker_name=spk_name, text=txt))
    else:
        for i, p in enumerate(panels):
            if page.page_index == 1 and i == 0:
                txt = f"欢迎来到《{book_title}》的故事世界，我们一起翻开第一页。"
            elif i == 0:
                txt = f"翻到第 {page.page_index} 页，画面里的故事继续向前展开。"
            else:
                txt = f"接着来看第 {page.page_index} 页的第 {p.index} 处画面细节。"
            lines.append(PanelLine(panel_index=p.index, speaker="narrator", speaker_name="旁白", text=txt))

    return PageStoryResult(
        page_index=page.page_index,
        page_id=page.page_id,
        page_summary=source_text[:80] if source_text else f"第 {page.page_index} 页故事画面",
        scene_visual_prompt=source_text or f"《{book_title}》第 {page.page_index} 页插画场景",
        lines=lines,
    )


def generate_book_story(
    pages: list[BookPage],
    panels_by_page: dict[str, list[PanelBox]],
    *,
    book_title: str,
    book_type: str = "picturebook",
    narrator_style: str = "bedtime",
    multi_voice: bool = True,
    custom_page_scripts: list[str] | None = None,
    use_vlm: bool = True,
    cfg: AppConfig,
    on_progress: Callable[[float, str], None] | None = None,
) -> tuple[list[PageStoryResult], StoryContext]:
    """逐页串联整本书的剧情、对白与角色圣经。"""
    ctx = StoryContext(book_title=book_title)
    results: list[PageStoryResult] = []
    vlm_backend = _resolve_vlm_backend(cfg)

    for idx, page in enumerate(pages):
        panels = panels_by_page[page.page_id]
        custom_txt = custom_page_scripts[idx] if (custom_page_scripts and idx < len(custom_page_scripts)) else ""

        if on_progress:
            on_progress(
                idx / max(1, len(pages)),
                f"正在看图串讲第 {page.page_index}/{len(pages)} 页（{f'VLM:{vlm_backend}' if (use_vlm and vlm_backend != 'none' and not custom_txt) else '原书/本地文本'}）...",
            )

        if use_vlm and vlm_backend != "none" and not custom_txt:
            try:
                page_res, new_summary, new_bible = _call_vlm_for_page(
                    page,
                    panels,
                    ctx,
                    book_type=book_type,
                    narrator_style=narrator_style,
                    multi_voice=multi_voice,
                    total_pages=len(pages),
                    cfg=cfg,
                )
                ctx.story_summary = new_summary
                ctx.character_bible = new_bible
                results.append(page_res)
                continue
            except Exception:
                # 单页 VLM 波动时自动降级兜底，不中断整本书流程
                pass

        results.append(
            _fallback_page_story(
                page,
                panels,
                book_title,
                custom_page_text=custom_txt,
                multi_voice=multi_voice,
            )
        )

    if on_progress:
        on_progress(1.0, f"整书故事串讲完成，共 {len(results)} 页。")
    return results, ctx
