"""端到端流水线编排器：
将「音频/SRT 准备 → 智能分镜 → handraw-style 统一风格生图 → 自动分区标注
→ 流式笔迹动画渲染 → 纸笔音效 + 配音 + 字幕最终合成」串成既可一键跑完、
也可任意单步断点重跑的清晰管线。
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from auto_write_draw.animator.auto_annotate import auto_annotate_scene
from auto_write_draw.animator.renderer import RenderReport, render_scene_whiteboard
from auto_write_draw.audio.srt import group_cues_into_scenes
from auto_write_draw.audio.tts import prepare_audio_and_srt, synthesize_book_audio
from auto_write_draw.book.ingestor import ingest_book
from auto_write_draw.book.panel_detector import PanelBox, detect_page_panels
from auto_write_draw.book.storyteller import generate_book_story
from auto_write_draw.config import AppConfig
from auto_write_draw.image_gen.base import ImageGenRequest, create_image_generator
from auto_write_draw.models import ComposeOptions, ProjectManifest, RenderOptions, SceneSpec
from auto_write_draw.style.catalog import StyleCatalog
from auto_write_draw.style.prompter import ScenePromptBuilder
from auto_write_draw.video.compositor import compose_final_video

ProgressCallback = Callable[[str, float, str], None]


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", text.strip())[:32].strip("_")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{cleaned}_{stamp}" if cleaned else f"project_{stamp}"


class WhiteboardPipeline:
    """一体化手绘白板动画生成流水线。"""

    def __init__(self, cfg: AppConfig | None = None) -> None:
        self.cfg = cfg or AppConfig.from_env()
        self.catalog = StyleCatalog(self.cfg)
        self.prompter = ScenePromptBuilder(self.catalog)

    def project_dir(self, project_id: str) -> Path:
        return self.cfg.projects_dir / project_id

    def _resolve_hand_asset(self, opts: RenderOptions) -> Path | None:
        preset = (opts.hand_preset or "pencil").strip()
        low = preset.lower()
        assets_dir = self.cfg.hand_asset.parent
        if low in ("none", "off", "procedural"):
            return None
        if low == "pencil":
            p = assets_dir / "hand-pencil.png"
            return p if p.is_file() else (self.cfg.hand_asset if self.cfg.hand_asset.is_file() else None)
        if low in ("fineliner", "pen", "comic"):
            p = assets_dir / "hand-fineliner.png"
            return p if p.is_file() else (self.cfg.hand_asset if self.cfg.hand_asset.is_file() else None)
        custom = Path(preset).expanduser()
        if custom.is_file():
            return custom
        return self.cfg.hand_asset if self.cfg.hand_asset.is_file() else None

    # ── Stage 1 & 2: 初始化项目、音频/SRT 准备与分镜规划 ──
    def init_project(
        self,
        *,
        title: str,
        style_id: str = "FA-001",
        color_id: str = "",
        layout_id: str = "",
        aspect_ratio: str = "16:9",
        image_provider: str | None = None,
        script_text: str | None = None,
        audio_path: Path | None = None,
        srt_path: Path | None = None,
        tts_provider: str | None = None,
        tts_voice: str | None = None,
        tts_rate: str | None = None,
        target_sec: float = 18.0,
        min_sec: float = 10.0,
        max_sec: float = 28.0,
        render_options: RenderOptions | None = None,
        compose_options: ComposeOptions | None = None,
        project_id: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ProjectManifest:
        pid = project_id or _slugify(title)
        pdir = self.project_dir(pid)
        pdir.mkdir(parents=True, exist_ok=True)

        if on_progress:
            on_progress("audio", 0.1, "正在准备配音音频与 SRT 字幕...")

        audio_res = prepare_audio_and_srt(
            pdir,
            self.cfg,
            script_text=script_text,
            audio_path=audio_path,
            srt_path=srt_path,
            tts_provider=tts_provider,
            tts_voice=tts_voice,
            tts_rate=tts_rate,
        )

        if on_progress:
            on_progress("storyboard", 0.6, "正在按语义与时间轴切分分镜并生成风格提示词...")

        # 支持 "auto" 自动推荐最适合白板手绘的风格
        if style_id.strip().lower() == "auto":
            seed_theme = title or (script_text or "")[:120]
            resolved_style = self.catalog.recommend_style(seed_theme, prefer_whiteboard=True).number
        else:
            resolved_style = self.catalog.get_style(style_id).number

        scenes = group_cues_into_scenes(
            audio_res.cues,
            target_sec=target_sec,
            min_sec=min_sec,
            max_sec=max_sec,
            audio_duration_ms=audio_res.duration_ms,
        )

        for sc in scenes:
            sc.layout_id = layout_id
            bundle = self.prompter.build_scene_prompt(
                scene_text=sc.text,
                style_id=resolved_style,
                color_id=color_id,
                layout_id=layout_id,
                aspect_ratio=aspect_ratio,
                scene_index=sc.scene_index,
                total_scenes=len(scenes),
                series_title=title,
            )
            sc.prompt_zh = bundle.prompt_zh
            sc.prompt_en = bundle.prompt_en

        r_opts = render_options or RenderOptions(fps=self.cfg.fps, cap_long_edge=self.cfg.cap_long_edge)
        c_opts = compose_options or ComposeOptions()

        manifest = ProjectManifest(
            project_id=pid,
            title=title,
            style_id=resolved_style,
            color_id=color_id,
            default_layout_id=layout_id,
            aspect_ratio=aspect_ratio,
            image_provider=(image_provider or self.cfg.image_provider or "gemini").lower(),
            script_text=script_text or "",
            audio_file=str(audio_res.audio_path.relative_to(pdir)) if audio_res.audio_path else "",
            srt_file=str(audio_res.srt_path.relative_to(pdir)),
            total_duration_ms=sum(s.duration_ms for s in scenes),
            render_options=r_opts,
            compose_options=c_opts,
            scenes=scenes,
        )
        manifest.save(pdir)

        if on_progress:
            on_progress("storyboard", 1.0, f"分镜规划完成，共 {len(scenes)} 幕。")
        return manifest

    # ── Stage 3: 批量或单幕生成风格统一的手绘图片 ──
    def generate_images(
        self,
        project_id: str,
        *,
        scene_ids: list[str] | None = None,
        provider: str | None = None,
        overwrite: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> ProjectManifest:
        pdir = self.project_dir(project_id)
        manifest = ProjectManifest.load(pdir)
        gen = create_image_generator(provider or manifest.image_provider, self.cfg)
        style_entry = self.catalog.get_style(manifest.style_id)
        ref_path = Path(style_entry.reference_path) if style_entry.reference_path else None

        targets = [s for s in manifest.scenes if not scene_ids or s.scene_id in scene_ids]
        img_dir = pdir / "scenes"
        img_dir.mkdir(parents=True, exist_ok=True)

        for idx, sc in enumerate(targets, start=1):
            out_img = img_dir / f"{sc.scene_id}.png"
            if out_img.is_file() and not overwrite:
                sc.image_file = str(out_img.relative_to(pdir))
                if sc.status == "planned":
                    sc.status = "imaged"
                continue

            if on_progress:
                on_progress("images", (idx - 1) / max(1, len(targets)), f"正在生成 {sc.scene_id} 图片 ({gen.provider_name})...")

            # 确保提示词为最新
            if not sc.prompt_zh:
                bundle = self.prompter.build_scene_prompt(
                    scene_text=sc.text,
                    style_id=manifest.style_id,
                    color_id=manifest.color_id,
                    layout_id=sc.layout_id or manifest.default_layout_id,
                    aspect_ratio=manifest.aspect_ratio,
                    scene_index=sc.scene_index,
                    total_scenes=len(manifest.scenes),
                    series_title=manifest.title,
                    character_bible=manifest.character_bible or None,
                    redraw_mode=(manifest.book_mode == "redraw" and bool(sc.source_page_file)),
                )
                sc.prompt_zh, sc.prompt_en = bundle.prompt_zh, bundle.prompt_en

            src_page = (pdir / sc.source_page_file) if (sc.source_page_file and (pdir / sc.source_page_file).is_file()) else None
            req = ImageGenRequest(
                prompt_zh=sc.prompt_zh,
                prompt_en=sc.prompt_en,
                output_path=out_img,
                aspect_ratio=manifest.aspect_ratio,
                reference_image_path=ref_path,
                source_image_path=src_page,
                scene_title=f"{manifest.title} · {sc.scene_id}",
                scene_text=sc.text,
                style_id=manifest.style_id,
            )
            gen.generate(req)
            sc.image_file = str(out_img.relative_to(pdir))
            sc.status = "imaged"
            manifest.save(pdir)

        if on_progress:
            on_progress("images", 1.0, f"已完成 {len(targets)} 幕手绘图生成。")
        return manifest

    # ── Stage 4: 自动分区与时间轴标注 ──
    def annotate_scenes(
        self,
        project_id: str,
        *,
        scene_ids: list[str] | None = None,
        use_vlm: bool = True,
        overwrite: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> ProjectManifest:
        pdir = self.project_dir(project_id)
        manifest = ProjectManifest.load(pdir)
        targets = [s for s in manifest.scenes if not scene_ids or s.scene_id in scene_ids]

        for idx, sc in enumerate(targets, start=1):
            if not sc.image_file:
                raise RuntimeError(f"{sc.scene_id} 尚未生成或上传图片，无法进行区域标注。")
            img_path = pdir / sc.image_file
            ann_path = img_path.with_name(f"{sc.scene_id}.annotation.json")
            if ann_path.is_file() and not overwrite:
                sc.annotation_file = str(ann_path.relative_to(pdir))
                if sc.status in ("planned", "imaged"):
                    sc.status = "annotated"
                continue

            if on_progress:
                on_progress("annotate", (idx - 1) / max(1, len(targets)), f"正在自动分析 {sc.scene_id} 绘制区域与时间轴...")

            auto_annotate_scene(img_path, sc, ann_path, self.cfg, use_vlm=use_vlm)
            sc.annotation_file = str(ann_path.relative_to(pdir))
            sc.status = "annotated"
            manifest.save(pdir)

        if on_progress:
            on_progress("annotate", 1.0, f"已完成 {len(targets)} 幕区域标注。")
        return manifest

    # ── Stage 5: 流式笔迹动态手绘渲染 ──
    def render_scenes(
        self,
        project_id: str,
        *,
        scene_ids: list[str] | None = None,
        render_options: RenderOptions | None = None,
        overwrite: bool = True,
        on_progress: ProgressCallback | None = None,
    ) -> ProjectManifest:
        pdir = self.project_dir(project_id)
        manifest = ProjectManifest.load(pdir)
        if render_options:
            manifest.render_options = render_options
            manifest.save(pdir)

        opts = manifest.render_options
        hand_png = self._resolve_hand_asset(opts)
        if (opts.hand_preset or "").strip().lower() == "none":
            opts = RenderOptions(**{**opts.to_dict(), "bare_tip": True})
        out_dir = pdir / "renders"
        out_dir.mkdir(parents=True, exist_ok=True)

        targets = [s for s in manifest.scenes if not scene_ids or s.scene_id in scene_ids]
        for idx, sc in enumerate(targets, start=1):
            if not sc.image_file or not sc.annotation_file:
                raise RuntimeError(f"{sc.scene_id} 缺少图片或标注文件，请先完成生图与标注。")

            out_mp4 = out_dir / f"{sc.scene_id}.mp4"
            act_json = out_dir / f"{sc.scene_id}.activity.json"
            if out_mp4.is_file() and act_json.is_file() and not overwrite:
                sc.video_file = str(out_mp4.relative_to(pdir))
                sc.activity_file = str(act_json.relative_to(pdir))
                sc.status = "rendered"
                continue

            def _sub_progress(frac: float, cur_idx: int = idx, cur_id: str = sc.scene_id) -> None:
                if on_progress:
                    overall = ((cur_idx - 1) + frac) / max(1, len(targets))
                    on_progress("render", overall, f"正在渲染 {cur_id} 动态手绘动画 ({int(frac * 100)}%)...")

            _sub_progress(0.0)
            render_scene_whiteboard(
                image_path=pdir / sc.image_file,
                annotation_path=pdir / sc.annotation_file,
                output_mp4=out_mp4,
                options=opts,
                hand_png=hand_png,
                total_ms=sc.duration_ms,
                activity_json_out=act_json,
                progress_cb=_sub_progress,
            )
            sc.video_file = str(out_mp4.relative_to(pdir))
            sc.activity_file = str(act_json.relative_to(pdir))
            sc.status = "rendered"
            manifest.save(pdir)

        if on_progress:
            on_progress("render", 1.0, f"已完成 {len(targets)} 幕动态动画渲染。")
        return manifest

    # ── Stage 6: 多幕拼接 + 纸笔音效 + 配音 + 字幕合流导出成片 ──
    def compose_project(
        self,
        project_id: str,
        *,
        compose_options: ComposeOptions | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        pdir = self.project_dir(project_id)
        manifest = ProjectManifest.load(pdir)
        if compose_options:
            manifest.compose_options = compose_options
            manifest.save(pdir)

        if on_progress:
            on_progress("compose", 0.2, "正在收集各幕视频与笔迹音效时间戳...")

        scene_videos: list[Path] = []
        global_intervals: list[tuple[int, int]] = []
        offset_ms = 0

        for sc in sorted(manifest.scenes, key=lambda s: s.scene_index):
            if not sc.video_file or not (pdir / sc.video_file).is_file():
                raise RuntimeError(f"{sc.scene_id} 尚未渲染成视频，请先执行渲染。")
            scene_videos.append(pdir / sc.video_file)

            sc_dur = sc.duration_ms
            if sc.activity_file and (pdir / sc.activity_file).is_file():
                act = json.loads((pdir / sc.activity_file).read_text(encoding="utf-8"))
                sc_dur = int(act.get("durationMs", sc_dur))
                for s0, s1 in act.get("activeIntervalsMs", []):
                    global_intervals.append((offset_ms + int(s0), offset_ms + int(s1)))
            offset_ms += sc_dur

        if on_progress:
            on_progress("compose", 0.55, "正在通过 FFmpeg 拼接转场、混音并烧录字幕...")

        out_mp4 = pdir / "output" / f"{manifest.project_id}_final.mp4"
        narration = (pdir / manifest.audio_file) if manifest.audio_file else None
        srt_path = (pdir / manifest.srt_file) if manifest.srt_file else None

        compose_final_video(
            scene_videos=scene_videos,
            output_mp4=out_mp4,
            options=manifest.compose_options,
            narration_audio=narration,
            srt_path=srt_path,
            global_pen_intervals_ms=global_intervals,
            total_duration_ms=offset_ms,
            work_dir=pdir / "output",
        )

        manifest.final_video_file = str(out_mp4.relative_to(pdir))
        manifest.save(pdir)

        if on_progress:
            on_progress("compose", 1.0, f"最终成片导出完成: {out_mp4.name}")
        return out_mp4

    # ── 一键全流程（CLI / Web 快捷入口）──
    def run_all(
        self,
        *,
        title: str,
        style_id: str = "FA-001",
        color_id: str = "",
        layout_id: str = "",
        aspect_ratio: str = "16:9",
        image_provider: str | None = None,
        script_text: str | None = None,
        audio_path: Path | None = None,
        srt_path: Path | None = None,
        tts_provider: str | None = None,
        tts_voice: str | None = None,
        render_options: RenderOptions | None = None,
        compose_options: ComposeOptions | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[ProjectManifest, Path]:
        manifest = self.init_project(
            title=title,
            style_id=style_id,
            color_id=color_id,
            layout_id=layout_id,
            aspect_ratio=aspect_ratio,
            image_provider=image_provider,
            script_text=script_text,
            audio_path=audio_path,
            srt_path=srt_path,
            tts_provider=tts_provider,
            tts_voice=tts_voice,
            render_options=render_options,
            compose_options=compose_options,
            on_progress=on_progress,
        )
        self.generate_images(manifest.project_id, overwrite=True, on_progress=on_progress)
        self.annotate_scenes(manifest.project_id, overwrite=True, on_progress=on_progress)
        self.render_scenes(manifest.project_id, overwrite=True, on_progress=on_progress)
        final_video = self.compose_project(manifest.project_id, on_progress=on_progress)
        return ProjectManifest.load(self.project_dir(manifest.project_id)), final_video

    # ── 整本漫画书 / 儿童绘本串讲模式 ──
    def init_book_project(
        self,
        *,
        title: str,
        book_sources: Path | Sequence[Path],
        book_type: str = "picturebook",          # picturebook | comic
        book_mode: str = "original",             # original（原书直绘） | redraw（统一画风重绘）
        reading_order: str = "ltr",              # ltr | rtl
        split_spreads: bool = False,
        max_pages: int | None = None,
        narrator_style: str = "bedtime",         # bedtime | comic | bilingual | explainer
        multi_voice: bool = True,
        style_id: str = "FB-001",
        color_id: str = "",
        layout_id: str = "",
        aspect_ratio: str = "16:9",
        image_provider: str | None = None,
        tts_provider: str | None = None,
        tts_voice: str | None = None,
        tts_rate: str | None = None,
        custom_page_scripts: list[str] | None = None,
        use_vlm: bool = True,
        render_options: RenderOptions | None = None,
        compose_options: ComposeOptions | None = None,
        project_id: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ProjectManifest:
        """
        导入一整本绘本/漫画（PDF / CBZ / ZIP / 图片目录）：
        拆页 → 漫画分格/绘本分区检测 → 带跨页记忆看图讲故事 → 按格多角色精准配音 → 生成精确锁帧标注。
        """
        pid = project_id or _slugify(title)
        pdir = self.project_dir(pid)
        pdir.mkdir(parents=True, exist_ok=True)

        if on_progress:
            on_progress("ingest", 0.05, "正在拆解绘本/漫画页面...")
        pages = ingest_book(
            book_sources,
            pdir / "source_pages",
            split_spreads=split_spreads,
            reading_order=reading_order,
            max_pages=max_pages,
        )

        if on_progress:
            on_progress("panels", 0.20, f"共提取 {len(pages)} 页，正在检测分格与阅读顺序...")
        panels_by_page: dict[str, list[PanelBox]] = {}
        for p in pages:
            panels_by_page[p.page_id] = detect_page_panels(
                p.image_path,
                book_type=book_type,
                reading_order=reading_order,
            )

        def _story_cb(frac: float, msg: str) -> None:
            if on_progress:
                on_progress("story", 0.25 + frac * 0.35, msg)

        story_results, story_ctx = generate_book_story(
            pages,
            panels_by_page,
            book_title=title,
            book_type=book_type,
            narrator_style=narrator_style,
            multi_voice=multi_voice,
            custom_page_scripts=custom_page_scripts,
            use_vlm=use_vlm,
            cfg=self.cfg,
            on_progress=_story_cb,
        )

        pages_payload = [
            {
                "pageId": sr.page_id,
                "panelCount": len(panels_by_page[sr.page_id]),
                "lines": [ln.to_dict() for ln in sr.lines],
            }
            for sr in story_results
        ]

        def _tts_cb(frac: float, msg: str) -> None:
            if on_progress:
                on_progress("audio", 0.60 + frac * 0.30, msg)

        book_audio = synthesize_book_audio(
            pdir,
            pages_payload,
            self.cfg,
            tts_provider=tts_provider,
            narrator_voice=tts_voice,
            tts_rate=tts_rate,
            multi_voice=multi_voice,
            on_progress=_tts_cb,
        )

        resolved_style = (
            self.catalog.recommend_style(title, prefer_whiteboard=True).number
            if style_id.strip().lower() == "auto"
            else self.catalog.get_style(style_id).number
        )

        scenes_dir = pdir / "scenes"
        scenes_dir.mkdir(parents=True, exist_ok=True)
        scenes: list[SceneSpec] = []

        for page, story_res in zip(pages, story_results):
            plan = book_audio.page_plans[page.page_id]
            panels = panels_by_page[page.page_id]
            scene_id = page.page_id

            # 构建风格重绘提示词（即使在原书直绘模式也保存一份，方便用户随时切去重绘某页）
            bundle = self.prompter.build_scene_prompt(
                scene_text=story_res.scene_visual_prompt or story_res.full_text,
                style_id=resolved_style,
                color_id=color_id,
                layout_id=layout_id,
                aspect_ratio=aspect_ratio,
                scene_index=page.page_index,
                total_scenes=len(pages),
                series_title=title,
                character_bible=story_ctx.character_bible or None,
                redraw_mode=(book_mode == "redraw"),
            )

            # 写入精确锁帧的 .annotation.json（每一格起止时间直接对齐该格多角色配音！）
            elements = []
            for panel, pt in zip(panels, plan.panel_timings):
                if panel.direction == "left_to_right":
                    hs, he = [panel.x, panel.y + panel.height // 2], [panel.x + panel.width, panel.y + panel.height // 2]
                else:
                    hs, he = [panel.x + panel.width // 2, panel.y], [panel.x + panel.width // 2, panel.y + panel.height]
                elements.append(
                    {
                        "id": f"panel_{panel.index}",
                        "label": panel.label,
                        "sequence": panel.index,
                        "narrativeRole": f"第 {page.page_index} 页 · {panel.label}",
                        "subtitle": pt.subtitle,
                        "type": "panel",
                        "region": {"x": panel.x, "y": panel.y, "width": panel.width, "height": panel.height},
                        "reveal": {
                            "direction": panel.direction,
                            "startMs": int(pt.start_ms),
                            "durationMs": int(pt.duration_ms),
                            "maskPaddingPx": 16,
                            "protectedRegions": [],
                        },
                        "handPath": {"start": hs, "end": he, "easing": "easeInOut"},
                    }
                )

            ann_path = scenes_dir / f"{scene_id}.annotation.json"
            ann_doc = {
                "sceneId": scene_id,
                "canvas": {"width": page.width, "height": page.height},
                "storyBasis": story_res.page_summary or story_res.full_text,
                "sceneDurationMs": plan.duration_ms,
                "elements": elements,
            }
            ann_path.write_text(json.dumps(ann_doc, ensure_ascii=False, indent=2), encoding="utf-8")

            img_rel = ""
            status = "planned"
            if book_mode == "original":
                dst_img = scenes_dir / f"{scene_id}.png"
                shutil.copy2(page.image_path, dst_img)
                img_rel = str(dst_img.relative_to(pdir))
                status = "annotated"

            cue_range = [plan.cues[0].index, plan.cues[-1].index] if plan.cues else [1, 1]
            scenes.append(
                SceneSpec(
                    scene_index=page.page_index,
                    scene_id=scene_id,
                    start_ms=plan.start_ms,
                    end_ms=plan.end_ms,
                    duration_ms=plan.duration_ms,
                    cue_range=cue_range,
                    text=story_res.full_text,
                    cues=plan.cues,
                    layout_id=layout_id,
                    prompt_zh=bundle.prompt_zh,
                    prompt_en=bundle.prompt_en,
                    source_page_file=str(page.image_path.relative_to(pdir)),
                    image_file=img_rel,
                    annotation_file=str(ann_path.relative_to(pdir)),
                    panel_lines=[ln.to_dict() for ln in story_res.lines],
                    status=status,
                )
            )

        r_opts = render_options or RenderOptions(fps=self.cfg.fps, cap_long_edge=self.cfg.cap_long_edge)
        c_opts = compose_options or ComposeOptions()

        manifest = ProjectManifest(
            project_id=pid,
            title=title,
            style_id=resolved_style,
            color_id=color_id,
            default_layout_id=layout_id,
            aspect_ratio=aspect_ratio,
            image_provider=(image_provider or self.cfg.image_provider or "gemini").lower(),
            source_type="book",
            book_type=book_type,
            book_mode=book_mode,
            reading_order=reading_order,
            narrator_style=narrator_style,
            multi_voice=multi_voice,
            character_bible=story_ctx.character_bible,
            story_summary=story_ctx.story_summary,
            script_text="\n\n".join(s.text for s in scenes),
            audio_file=str(book_audio.audio_path.relative_to(pdir)) if book_audio.audio_path else "",
            srt_file=str(book_audio.srt_path.relative_to(pdir)),
            total_duration_ms=book_audio.total_duration_ms,
            render_options=r_opts,
            compose_options=c_opts,
            scenes=scenes,
        )
        manifest.save(pdir)

        if on_progress:
            on_progress("story", 1.0, f"整书串讲与按格锁帧完成，共 {len(scenes)} 页（总时长 {book_audio.total_duration_ms / 1000:.1f}s）。")
        return manifest

    def run_book(
        self,
        *,
        title: str,
        book_sources: Path | Sequence[Path],
        book_type: str = "picturebook",
        book_mode: str = "original",
        reading_order: str = "ltr",
        split_spreads: bool = False,
        max_pages: int | None = None,
        narrator_style: str = "bedtime",
        multi_voice: bool = True,
        style_id: str = "FB-001",
        color_id: str = "",
        layout_id: str = "",
        aspect_ratio: str = "16:9",
        image_provider: str | None = None,
        tts_provider: str | None = None,
        tts_voice: str | None = None,
        custom_page_scripts: list[str] | None = None,
        use_vlm: bool = True,
        render_options: RenderOptions | None = None,
        compose_options: ComposeOptions | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[ProjectManifest, Path]:
        manifest = self.init_book_project(
            title=title,
            book_sources=book_sources,
            book_type=book_type,
            book_mode=book_mode,
            reading_order=reading_order,
            split_spreads=split_spreads,
            max_pages=max_pages,
            narrator_style=narrator_style,
            multi_voice=multi_voice,
            style_id=style_id,
            color_id=color_id,
            layout_id=layout_id,
            aspect_ratio=aspect_ratio,
            image_provider=image_provider,
            tts_provider=tts_provider,
            tts_voice=tts_voice,
            custom_page_scripts=custom_page_scripts,
            use_vlm=use_vlm,
            render_options=render_options,
            compose_options=compose_options,
            on_progress=on_progress,
        )
        if book_mode == "redraw":
            self.generate_images(manifest.project_id, overwrite=True, on_progress=on_progress)
            # 重绘后的图片分辨率可能与原页不同，更新 annotation 画布尺寸映射（保持原比例与精准配音时间）
            pdir = self.project_dir(manifest.project_id)
            updated = ProjectManifest.load(pdir)
            for sc in updated.scenes:
                if sc.annotation_file and (pdir / sc.annotation_file).is_file():
                    sc.status = "annotated"
            updated.save(pdir)

        self.render_scenes(manifest.project_id, overwrite=True, on_progress=on_progress)
        final_video = self.compose_project(manifest.project_id, on_progress=on_progress)
        return ProjectManifest.load(self.project_dir(manifest.project_id)), final_video
