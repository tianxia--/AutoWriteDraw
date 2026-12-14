"""结合 handraw-style 规范与动态白板渲染约束的双语提示词构建器。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from auto_write_draw.style.catalog import ColorEntry, LayoutEntry, StyleCatalog, StyleEntry

# 专为流式笔迹动态渲染注入的画面规范：保证后续能干净提取线稿与分区揭示
WHITEBOARD_FRIENDLY_ZH = (
    "【白板手绘动画友好约束】画面采用干净均一的浅色纸张底色（无复杂照片级背景噪点）；"
    "所有主体元素保持清晰、闭合的深色手绘墨线轮廓与适度留白分隔，便于后续逐区域动态描绘与上色；"
    "整幅画面内按从左到右或自上而下自然排布 2～4 个相对独立的视觉区块，避免元素过度重叠粘连；"
    "不要绘制手、画笔、边框水印或多余签名。"
)
WHITEBOARD_FRIENDLY_EN = (
    "[Whiteboard Animation Constraints] Use a clean, uniform light paper background without photographic clutter. "
    "Render every subject with crisp, clear dark ink outlines and generous negative space separating 2-4 distinct "
    "visual clusters (arranged naturally left-to-right or top-to-bottom) so each region can be animated sequentially. "
    "Do not draw hands, pens, borders, watermarks, or signatures."
)

REFERENCE_ISOLATION_ZH = (
    "所附参考图仅用于提取画风特征（线条、笔触、色彩倾向与媒介质感），"
    "切勿照搬参考图中的人物、物体、构图或文字，画面内容完全以本幕主题为准。"
)
REFERENCE_ISOLATION_EN = (
    "Use the attached reference image strictly for visual style (linework, brushwork, palette, medium texture). "
    "Do not copy any subject, composition, or text from the reference image."
)


def _positive_traits(traits: str) -> str:
    """剔除否定词句，保留正向风格特征描述（参考 handraw-style/resolve_reference.py）。"""
    if not traits:
        return ""
    parts = re.split(r"[；;。\n]+", traits)
    kept: list[str] = []
    for part in parts:
        p = part.strip(" ，,、：:。；;\t")
        if not p:
            continue
        if any(w in p for w in ("避免", "不要", "不准", "禁止")):
            continue
        kept.append(p)
    return "；".join(kept)


@dataclass
class PromptBundle:
    style: StyleEntry
    color: ColorEntry | None
    layout: LayoutEntry | None
    prompt_zh: str
    prompt_en: str
    reference_image_path: str = ""


class ScenePromptBuilder:
    """为整部视频的所有分幕生成风格统一、适合动态手绘渲染的生图提示词。"""

    def __init__(self, catalog: StyleCatalog) -> None:
        self.catalog = catalog

    def build_scene_prompt(
        self,
        *,
        scene_text: str,
        style_id: str,
        color_id: str = "",
        layout_id: str = "",
        aspect_ratio: str = "16:9",
        scene_index: int = 1,
        total_scenes: int = 1,
        series_title: str = "",
        character_bible: dict[str, str] | None = None,
        redraw_mode: bool = False,
        whiteboard_friendly: bool = True,
        include_short_labels: bool = False,
    ) -> PromptBundle:
        style = self.catalog.get_style(style_id)
        color = self.catalog.get_color(color_id) if color_id else None
        layout = self.catalog.get_layout(layout_id) if layout_id else None
        traits = _positive_traits(style.traits)

        zh_parts: list[str] = []
        en_parts: list[str] = []

        if series_title:
            zh_parts.append(f"系列主题：《{series_title}》（第 {scene_index}/{total_scenes} 幕，保持与同系列完全一致的画风、线条粗细、纸张底色与角色外观）。")
            en_parts.append(
                f"Series: '{series_title}' (Scene {scene_index}/{total_scenes}; maintain identical line weight, "
                f"paper tone, art style, and character design across all scenes)."
            )

        zh_parts.append(f"风格名称：{style.generation_name}（参考风格：{style.reference}，编号 {style.number}）。")
        en_parts.append(f"Art style: {style.generation_name} (inspired by {style.reference}, ID {style.number}).")

        if traits:
            zh_parts.append(f"核心风格特征：{traits}。")
            en_parts.append(f"Key style traits: {traits}.")

        if color:
            zh_parts.append(color.prompt_zh or f"主题色：{color.name_zh}（{color.name_en}）。")
            en_parts.append(color.prompt_en or f"Theme color: {color.name_en}.")

        if layout:
            zh_parts.append(f"构图版式：{layout.name}。{layout.prompt_zh}")
            en_parts.append(f"Layout composition: {layout.name_en or layout.name}. {layout.prompt_en}")

        if character_bible:
            bible_str = "；".join(f"{k}：{v}" for k, v in character_bible.items())
            zh_parts.append(f"【全书角色外观锁定（必须严格一致，不可换脸换装）】{bible_str}。")
            en_parts.append(f"[Consistent Character Bible across all pages] {bible_str}.")

        if redraw_mode:
            zh_parts.append("【整书统一重绘要求】只提取原书页面的分格构图、角色动作与情节，完全按照本风格从零重新手绘，不要在原图上叠加滤镜。")
            en_parts.append("[Redraw Instruction] Keep the original page composition and poses, but redraw completely from scratch in the target hand-drawn style.")

        zh_parts.append(f"本幕画面内容（请将这段解说词转化为直观、有故事感的手绘分镜画面）：{scene_text}")
        en_parts.append(
            f"Scene narrative to illustrate visually with clear storytelling elements: {scene_text}"
        )

        if include_short_labels:
            zh_parts.append("画面文字要求：仅在关键节点配极简 2～5 字手写中文关键词标签，不堆砌长段落。")
            en_parts.append("Text labels: Include only ultra-short hand-lettered keywords where helpful, no long paragraphs.")
        else:
            zh_parts.append("画面文字要求：纯手绘插画叙事，尽量少出现或不出文字，避免乱码。")
            en_parts.append("Text labels: Pure visual storytelling with minimal or no text to avoid garbled lettering.")

        zh_parts.append(f"画幅比例：{aspect_ratio}。")
        en_parts.append(f"Aspect ratio: {aspect_ratio}.")

        if whiteboard_friendly:
            zh_parts.append(WHITEBOARD_FRIENDLY_ZH)
            en_parts.append(WHITEBOARD_FRIENDLY_EN)

        if style.reference_path:
            zh_parts.append(REFERENCE_ISOLATION_ZH)
            en_parts.append(REFERENCE_ISOLATION_EN)

        return PromptBundle(
            style=style,
            color=color,
            layout=layout,
            prompt_zh="\n".join(zh_parts),
            prompt_en="\n".join(en_parts),
            reference_image_path=style.reference_path,
        )
