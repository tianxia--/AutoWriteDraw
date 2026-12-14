"""整书拆页器：
支持输入 PDF 绘本/漫画、CBZ/ZIP 漫画压缩包、图片文件夹或有序图片列表。
特性：
1. 自然数字页码排序（page_2 排在 page_10 之前）；
2. 支持扫描版双页跨页自动对半切分（自动区分 LTR 左→右绘本 与 RTL 右→左日漫顺序）；
3. 统一输出标准化 PNG 页面到项目 `source_pages/` 目录。
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from PIL import Image

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


@dataclass
class BookPage:
    page_index: int        # 从 1 开始的最终顺序页码
    page_id: str           # 如 page-01
    image_path: Path
    width: int
    height: int
    source_name: str
    embedded_text: str = ""  # PDF 内嵌原文（已清洗页码，供免 VLM 直接朗读或作为 VLM 精准原文依据）


_ATTRIBUTION_PATTERNS = (
    "story attribution",
    "images attributions",
    "terms_and_conditions",
    "cc-by-4.0",
    "cc by 4.0",
    "creativecommons.org",
    "pratham books goes digital",
    "disclaimer:",
)
_PAGE_NUM_RE = re.compile(r"(?:^|\s)\d{1,3}\s*/\s*\d{1,3}(?:\s|$)")


def _clean_pdf_page_text(raw: str) -> str:
    """清洗 PDF 提取出的页面文本：去除孤立页码（如 2/14）并整理换行。"""
    lines = []
    for ln in raw.replace("\r\n", "\n").splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.fullmatch(r"\d{1,3}\s*/\s*\d{1,3}", s) or re.fullmatch(r"\d{1,3}", s):
            continue
        lines.append(s)
    text = " ".join(lines)
    text = _PAGE_NUM_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _is_attribution_or_backmatter(text: str) -> bool:
    low = text.lower()
    hits = sum(1 for kw in _ATTRIBUTION_PATTERNS if kw in low)
    return hits >= 2 or ("story attribution" in low) or ("images attributions" in low) or ("pratham books goes digital" in low)


def _natural_sort_key(text: str) -> list[int | str]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", text)]


def _save_normalized_pages(
    pil_images: list[tuple[str, Image.Image, str]],
    output_dir: Path,
    *,
    split_spreads: bool = False,
    reading_order: str = "ltr",
    max_pages: int | None = None,
) -> list[BookPage]:
    output_dir.mkdir(parents=True, exist_ok=True)
    pages: list[BookPage] = []
    idx = 0

    for src_name, im, embedded_text in pil_images:
        rgb = im.convert("RGB")
        w, h = rgb.size

        # 检测双页跨页（常见于扫描版漫画/儿童绘本：宽显著大于高）
        if split_spreads and w > int(h * 1.38):
            mid = w // 2
            left_im = rgb.crop((0, 0, mid, h))
            right_im = rgb.crop((mid, 0, w, h))
            halves = (
                [(f"{src_name}_R", right_im, embedded_text), (f"{src_name}_L", left_im, "")]
                if reading_order.lower() == "rtl"
                else [(f"{src_name}_L", left_im, embedded_text), (f"{src_name}_R", right_im, "")]
            )
        else:
            halves = [(src_name, rgb, embedded_text)]

        for half_name, half_im, half_text in halves:
            if max_pages is not None and idx >= max_pages:
                return pages
            idx += 1
            page_id = f"page-{idx:02d}"
            out_path = output_dir / f"{page_id}.png"
            half_im.save(out_path, format="PNG")
            pw, ph = half_im.size
            pages.append(
                BookPage(
                    page_index=idx,
                    page_id=page_id,
                    image_path=out_path,
                    width=pw,
                    height=ph,
                    source_name=half_name,
                    embedded_text=half_text,
                )
            )
    return pages


def _extract_pdf_images(
    pdf_path: Path,
    dpi: int = 180,
    skip_attribution: bool = True,
) -> list[tuple[str, Image.Image, str]]:
    """使用 PyMuPDF 渲染 PDF 每页为高清图片，同时提取内嵌文本并过滤版权尾页。"""
    try:
        import pymupdf
    except ImportError as exc:
        raise RuntimeError(
            "导入 PDF 绘本/漫画书需要安装 PyMuPDF：pip install pymupdf"
        ) from exc

    results: list[tuple[str, Image.Image, str]] = []
    scale = dpi / 72.0
    mat = pymupdf.Matrix(scale, scale)
    with pymupdf.open(str(pdf_path)) as doc:
        for i, page in enumerate(doc, start=1):
            raw_txt = page.get_text("text") or ""
            cleaned_txt = _clean_pdf_page_text(raw_txt)
            if skip_attribution and cleaned_txt and _is_attribution_or_backmatter(cleaned_txt):
                continue
            pix = page.get_pixmap(matrix=mat, alpha=False)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            results.append((f"{pdf_path.stem}_p{i:03d}", im, cleaned_txt))
    return results


def _extract_archive_images(archive_path: Path) -> list[tuple[str, Image.Image, str]]:
    """从 CBZ / ZIP 漫画压缩包按自然页码顺序提取图片（若包内含 PDF 亦可自动解包）。"""
    results: list[tuple[str, Image.Image, str]] = []
    with zipfile.ZipFile(archive_path, "r") as zf:
        members = [
            name
            for name in zf.namelist()
            if not name.endswith("/")
            and not Path(name).name.startswith(".")
            and "__MACOSX" not in name
            and Path(name).suffix.lower() in IMAGE_EXTENSIONS
        ]
        members.sort(key=_natural_sort_key)
        for name in members:
            with zf.open(name) as fp:
                im = Image.open(fp)
                im.load()
                results.append((Path(name).stem, im, ""))
    return results


def _load_image_paths(paths: Sequence[Path]) -> list[tuple[str, Image.Image, str]]:
    sorted_paths = sorted(
        [p for p in paths if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and not p.name.startswith(".")],
        key=lambda p: _natural_sort_key(p.name),
    )
    results: list[tuple[str, Image.Image, str]] = []
    for p in sorted_paths:
        with Image.open(p) as im:
            results.append((p.stem, im.copy(), ""))
    return results


def ingest_book(
    sources: Path | Sequence[Path],
    output_dir: Path,
    *,
    split_spreads: bool = False,
    reading_order: str = "ltr",
    pdf_dpi: int = 180,
    max_pages: int | None = None,
    skip_attribution: bool = True,
) -> list[BookPage]:
    """
    统一拆页入口：
      - 单个 PDF 文件 (.pdf)
      - 单个 CBZ / ZIP 压缩包 (.cbz / .zip)
      - 单个目录（优先读取目录内图片；若目录内包含 .pdf/.cbz/.zip 则自动读取）
      - 多个图片路径列表
    """
    pil_images: list[tuple[str, Image.Image, str]] = []

    if isinstance(sources, Path):
        if sources.is_dir():
            children = list(sources.iterdir())
            pil_images = _load_image_paths(children)
            if not pil_images:
                # 若目录内放的是 PDF / CBZ / ZIP（如 StoryWeaver 下载解压包），自动加载首个书本文件
                pdfs = sorted(
                    [p for p in children if p.is_file() and p.suffix.lower() == ".pdf" and not p.name.startswith(".")],
                    key=lambda p: _natural_sort_key(p.name),
                )
                if pdfs:
                    pil_images = _extract_pdf_images(pdfs[0], dpi=pdf_dpi, skip_attribution=skip_attribution)
                else:
                    zips = sorted(
                        [p for p in children if p.is_file() and p.suffix.lower() in (".cbz", ".zip")],
                        key=lambda p: _natural_sort_key(p.name),
                    )
                    if zips:
                        pil_images = _extract_archive_images(zips[0])
        elif sources.is_file():
            ext = sources.suffix.lower()
            if ext == ".pdf":
                pil_images = _extract_pdf_images(sources, dpi=pdf_dpi, skip_attribution=skip_attribution)
            elif ext in (".cbz", ".zip"):
                pil_images = _extract_archive_images(sources)
            elif ext in IMAGE_EXTENSIONS:
                pil_images = _load_image_paths([sources])
            else:
                raise ValueError(f"不支持的书籍文件格式: {ext}（支持 .pdf / .cbz / .zip / 图片或目录）")
        else:
            raise FileNotFoundError(f"书籍输入路径不存在: {sources}")
    else:
        path_list = [Path(p) for p in sources]
        if len(path_list) == 1 and path_list[0].is_file() and path_list[0].suffix.lower() in (".pdf", ".cbz", ".zip"):
            return ingest_book(
                path_list[0],
                output_dir,
                split_spreads=split_spreads,
                reading_order=reading_order,
                pdf_dpi=pdf_dpi,
                max_pages=max_pages,
                skip_attribution=skip_attribution,
            )
        pil_images = _load_image_paths(path_list)

    if not pil_images:
        raise ValueError("未能从输入中提取到任何有效页面图片，请检查文件格式与内容。")

    return _save_normalized_pages(
        pil_images,
        output_dir,
        split_spreads=split_spreads,
        reading_order=reading_order,
        max_pages=max_pages,
    )
