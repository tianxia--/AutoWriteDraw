"""加载并检索 handraw-style 的 372 种风格、170 种版式与 36 种主题色，
并补充「动态手绘白板适配度」评级（S / A / B / C）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_write_draw.config import AppConfig

_LANGUAGE_MARKER = re.compile(r"<!--\s*(zh|en)\s*-->")

# 按大类前缀划分动态手绘动画基础适配等级
_GROUP_BASE_TIER: dict[str, tuple[str, int]] = {
    "FA": ("S", 95),  # 国际社论幽默 / 钢笔线描涂鸦（白底黑线，极佳）
    "FB": ("S", 90),  # 经典绘本叙事 / 水彩线稿
    "FD": ("S", 88),  # 日本当代插画 / 清晰线条漫画
    "FC": ("A", 82),  # 现代平面艺术 / 清晰块面与轮廓
    "FE": ("A", 80),  # 新国风与传统工艺 / 线描工笔水墨
    "FG": ("A", 76),  # 动漫和赛璐璐
    "FF": ("B", 55),  # 3D 黏土毛毡与纸雕（轮廓弱，需更强抠图）
    "FH": ("B", 52),  # 先锋实验与综合媒介（厚涂/重肌理）
    "FI": ("C", 30),  # 写实摄影（不推荐用于白板手绘线稿渲染）
}

_LINE_BONUS_KEYWORDS = ("线", "钢笔", "白底", "留白", "墨", "涂鸦", "简笔", "漫画", "手绘", "轮廓", "素描", "手帐")
_HEAVY_PENALTY_KEYWORDS = ("厚涂", "写实摄影", "景深", "电影光影", "暗黑底", "油画肌理", "3D渲染")


@dataclass
class StyleEntry:
    number: str
    group: str
    reference: str
    generation_name: str
    traits: str
    whiteboard_tier: str
    whiteboard_score: int
    preview_relpath: str = ""
    reference_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "group": self.group,
            "reference": self.reference,
            "generation_name": self.generation_name,
            "traits": self.traits,
            "whiteboard_tier": self.whiteboard_tier,
            "whiteboard_score": self.whiteboard_score,
            "preview_relpath": self.preview_relpath,
            "reference_path": self.reference_path,
        }


@dataclass
class LayoutEntry:
    id: str
    category: str
    name: str
    name_en: str
    keywords: list[str]
    prompt_zh: str
    prompt_en: str
    preview_relpath: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "name": self.name,
            "name_en": self.name_en,
            "keywords": self.keywords,
            "prompt_zh": self.prompt_zh,
            "prompt_en": self.prompt_en,
            "preview_relpath": self.preview_relpath,
        }


@dataclass
class ColorEntry:
    id: str
    category: str
    category_zh: str
    name_zh: str
    name_en: str
    quote_zh: str
    prompt_zh: str
    prompt_en: str
    preview_relpath: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "category_zh": self.category_zh,
            "name_zh": self.name_zh,
            "name_en": self.name_en,
            "quote_zh": self.quote_zh,
            "prompt_zh": self.prompt_zh,
            "prompt_en": self.prompt_en,
            "preview_relpath": self.preview_relpath,
        }


def _score_whiteboard_fit(number: str, traits: str, name: str) -> tuple[str, int]:
    prefix = number.split("-")[0] if "-" in number else "FA"
    _, score = _GROUP_BASE_TIER.get(prefix, ("A", 75))
    haystack = f"{traits} {name}"
    for kw in _LINE_BONUS_KEYWORDS:
        if kw in haystack:
            score += 3
    for kw in _HEAVY_PENALTY_KEYWORDS:
        if kw in haystack:
            score -= 10
    score = max(10, min(100, score))
    if score >= 88:
        tier = "S"
    elif score >= 72:
        tier = "A"
    elif score >= 50:
        tier = "B"
    else:
        tier = "C"
    return tier, score


def _read_layout_prompt(path: Path) -> tuple[str, str]:
    if not path.is_file():
        return "", ""
    content = path.read_text(encoding="utf-8").strip()
    parts = _LANGUAGE_MARKER.split(content)
    prompts: dict[str, str] = {}
    for idx in range(1, len(parts), 2):
        prompts[parts[idx]] = parts[idx + 1].strip()
    return prompts.get("zh", ""), prompts.get("en", "")


def _normalize_image_relpath(raw_image: str) -> str:
    """将 ../../../images/xxx.webp 规整为相对于 images/ 的路径 xxx.webp。"""
    cleaned = raw_image.replace("\\", "/")
    marker = "images/"
    if marker in cleaned:
        return cleaned.split(marker, 1)[1]
    return cleaned.lstrip("./")


class StyleCatalog:
    """统一管理 handraw-style 的风格、版式与配色目录。"""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.refs_dir = cfg.handraw_refs_dir
        self.images_dir = cfg.handraw_images_dir
        self._styles: list[StyleEntry] = []
        self._styles_by_id: dict[str, StyleEntry] = {}
        self._layouts: list[LayoutEntry] = []
        self._layouts_by_id: dict[str, LayoutEntry] = {}
        self._colors: list[ColorEntry] = []
        self._colors_by_id: dict[str, ColorEntry] = {}
        self._legacy_to_new: dict[str, str] = {}
        self._load_all()

    def _load_all(self) -> None:
        alias_path = self.refs_dir / "style_alias_map.json"
        if alias_path.is_file():
            alias_data = json.loads(alias_path.read_text(encoding="utf-8"))
            self._legacy_to_new = alias_data.get("legacy_to_new", {})

        styles_path = self.refs_dir / "styles.json"
        if styles_path.is_file():
            raw_styles = json.loads(styles_path.read_text(encoding="utf-8"))
            for item in raw_styles:
                num = str(item["number"]).upper()
                cat = num.split("-")[0] if "-" in num else "FA"
                tier, score = _score_whiteboard_fit(num, item.get("traits", ""), item.get("generation_name", ""))
                single = self.images_dir / "individual" / cat / f"{num}.webp"
                grid = self.images_dir / "individual" / cat / f"{num}_grid.webp"
                preview_rel = ""
                ref_abs = ""
                if single.is_file():
                    preview_rel = f"individual/{cat}/{num}.webp"
                    ref_abs = str(single)
                elif grid.is_file():
                    preview_rel = f"individual/{cat}/{num}_grid.webp"
                    ref_abs = str(grid)
                if grid.is_file():
                    ref_abs = str(grid)
                entry = StyleEntry(
                    number=num,
                    group=str(item.get("group", "")),
                    reference=str(item.get("reference", "")),
                    generation_name=str(item.get("generation_name", "")),
                    traits=str(item.get("traits", "")),
                    whiteboard_tier=tier,
                    whiteboard_score=score,
                    preview_relpath=preview_rel,
                    reference_path=ref_abs,
                )
                self._styles.append(entry)
                self._styles_by_id[num] = entry
        else:
            # 兜底内置风格（即便用户删除了 _refs 目录也能正常运转）
            fallback = StyleEntry(
                number="FA-001",
                group="FA 国际社论幽默 / Editorial & Humor Doodle",
                reference="Gemma Correll",
                generation_name="Playful Deadpan Doodle",
                traits="松散黑线、怪萌人物、少量点色、白底、清晰轮廓、白板手绘感。",
                whiteboard_tier="S",
                whiteboard_score=98,
            )
            self._styles = [fallback]
            self._styles_by_id[fallback.number] = fallback

        layouts_path = self.refs_dir / "layouts.json"
        if layouts_path.is_file():
            raw_layouts = json.loads(layouts_path.read_text(encoding="utf-8"))
            for item in raw_layouts:
                lid = str(item["id"]).upper()
                prompt_rel = str(item.get("prompt_file", ""))
                prompt_path = self.refs_dir / prompt_rel
                p_zh, p_en = _read_layout_prompt(prompt_path)
                entry = LayoutEntry(
                    id=lid,
                    category=str(item.get("category", "")),
                    name=str(item.get("name", "")),
                    name_en=str(item.get("name_en", "")),
                    keywords=list(item.get("keywords", [])),
                    prompt_zh=p_zh,
                    prompt_en=p_en,
                    preview_relpath=_normalize_image_relpath(str(item.get("image", ""))),
                )
                self._layouts.append(entry)
                self._layouts_by_id[lid] = entry

        colors_path = self.refs_dir / "colors.json"
        if colors_path.is_file():
            raw_colors = json.loads(colors_path.read_text(encoding="utf-8"))
            for item in raw_colors:
                cid = str(item["id"]).upper()
                entry = ColorEntry(
                    id=cid,
                    category=str(item.get("category", "")),
                    category_zh=str(item.get("category_zh", "")),
                    name_zh=str(item.get("name_zh", "")),
                    name_en=str(item.get("name_en", "")),
                    quote_zh=str(item.get("quote_zh", "")),
                    prompt_zh=str(item.get("prompt_zh", "")),
                    prompt_en=str(item.get("prompt_en", "")),
                    preview_relpath=_normalize_image_relpath(str(item.get("image", ""))),
                )
                self._colors.append(entry)
                self._colors_by_id[cid] = entry

    @property
    def styles(self) -> list[StyleEntry]:
        return self._styles

    @property
    def layouts(self) -> list[LayoutEntry]:
        return self._layouts

    @property
    def colors(self) -> list[ColorEntry]:
        return self._colors

    def normalize_style_id(self, raw: str) -> str:
        text = str(raw).strip()
        if text.isdigit():
            padded = f"{int(text):03d}"
            return self._legacy_to_new.get(padded, padded)
        m = re.match(r"^([A-Za-z]{2})[-_]?(\d+)$", text)
        if m:
            return f"{m.group(1).upper()}-{int(m.group(2)):03d}"
        return text.upper()

    def get_style(self, style_id: str) -> StyleEntry:
        cid = self.normalize_style_id(style_id)
        if cid in self._styles_by_id:
            return self._styles_by_id[cid]
        if cid in self._legacy_to_new and self._legacy_to_new[cid] in self._styles_by_id:
            return self._styles_by_id[self._legacy_to_new[cid]]
        raise ValueError(f"未找到风格编号 '{style_id}'，可用如 FA-001 或传统编号 001。")

    def get_layout(self, layout_id: str) -> LayoutEntry:
        aliases = {"IG-036": "IP-002", "SC-023": "IP-001"}
        lid = aliases.get(layout_id.strip().upper(), layout_id.strip().upper())
        if lid in self._layouts_by_id:
            return self._layouts_by_id[lid]
        raise ValueError(f"未找到版式编号 '{layout_id}'，可用如 IG-001、SB-001、SC-001。")

    def get_color(self, color_query: str) -> ColorEntry | None:
        q = color_query.strip().lower()
        if not q:
            return None
        for c in self._colors:
            if q == c.id.lower() or q == c.id.lower().replace("c-", "").lstrip("0"):
                return c
            if q in c.name_zh.lower() or q in c.name_en.lower():
                return c
        return None

    def search_styles(
        self,
        query: str = "",
        group_prefix: str = "",
        min_tier: str = "",
        limit: int = 100,
    ) -> list[StyleEntry]:
        tier_rank = {"S": 4, "A": 3, "B": 2, "C": 1}
        min_rank = tier_rank.get(min_tier.upper(), 0)
        q = query.strip().lower()
        gp = group_prefix.strip().upper()

        matched: list[StyleEntry] = []
        for s in self._styles:
            if gp and not s.number.startswith(gp):
                continue
            if min_rank and tier_rank.get(s.whiteboard_tier, 0) < min_rank:
                continue
            if q:
                hay = f"{s.number} {s.generation_name} {s.reference} {s.group} {s.traits}".lower()
                if q not in hay:
                    continue
            matched.append(s)

        matched.sort(key=lambda x: (-x.whiteboard_score, x.number))
        return matched[:limit]

    def recommend_style(self, theme: str, prefer_whiteboard: bool = True) -> StyleEntry:
        """基于主题语义从风格库推荐最契合的手绘风格（优先高白板适配度）。"""
        t = theme.lower().strip()
        ngrams = [t[i : i + n] for n in (2, 3) for i in range(max(0, len(t) - n + 1))]
        best = self._styles[0]
        best_score = -10**9
        for s in self._styles:
            score = s.whiteboard_score * (2 if prefer_whiteboard else 0)
            hay = f"{s.generation_name} {s.reference} {s.traits} {s.group}".lower()
            for ng in ngrams:
                if ng in hay:
                    score += 12
            if score > best_score:
                best_score = score
                best = s
        return best
