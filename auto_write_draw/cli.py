"""AutoWriteDraw 命令行入口。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from auto_write_draw.config import AppConfig
from auto_write_draw.models import ComposeOptions, RenderOptions
from auto_write_draw.pipeline import WhiteboardPipeline


def _print_progress(stage: str, frac: float, message: str) -> None:
    pct = int(round(frac * 100))
    print(f"[{stage:<10}] {pct:3d}% | {message}", flush=True)


def _read_script_input(args: argparse.Namespace) -> str | None:
    if getattr(args, "script_file", None):
        return Path(args.script_file).read_text(encoding="utf-8")
    if getattr(args, "script", None):
        return str(args.script)
    return None


def _cmd_styles(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    items = pipe.catalog.search_styles(
        query=args.query,
        group_prefix=args.group,
        min_tier=args.min_tier,
        limit=args.limit,
    )
    print(f"共匹配 {len(items)} 种风格（按手绘白板适配度排序）：")
    print(f"{'编号':<8} {'适配':<4} {'参考作者/风格':<24} {'英文名称':<34} 特征摘要")
    print("-" * 110)
    for s in items:
        trait_short = (s.traits[:36] + "…") if len(s.traits) > 36 else s.traits
        print(f"{s.number:<8} {s.whiteboard_tier}({s.whiteboard_score:>2}) {s.reference[:22]:<24} {s.generation_name[:32]:<34} {trait_short}")
    return 0


def _cmd_init(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    manifest = pipe.init_project(
        title=args.title,
        style_id=args.style,
        color_id=args.color or "",
        layout_id=args.layout or "",
        aspect_ratio=args.ratio,
        image_provider=args.provider,
        script_text=_read_script_input(args),
        audio_path=Path(args.audio) if args.audio else None,
        srt_path=Path(args.srt) if args.srt else None,
        tts_provider=args.tts_provider,
        tts_voice=args.tts_voice,
        target_sec=args.target_sec,
        project_id=args.project_id,
        on_progress=_print_progress,
    )
    print(f"\n项目已创建: {manifest.project_id}")
    print(f"目录路径: {pipe.project_dir(manifest.project_id)}")
    print(f"锁定风格: {manifest.style_id} | 分幕数: {len(manifest.scenes)} | 总时长: {manifest.total_duration_ms / 1000:.1f}s")
    return 0


def _cmd_run(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    r_opts = RenderOptions(
        fps=args.fps or pipe.cfg.fps,
        cap_long_edge=args.cap_long_edge or pipe.cfg.cap_long_edge,
        draw_style=args.draw_style,
        ink_path_mode=args.ink_path,
        color_fill=args.color_fill,
        canvas_hex=args.canvas_hex,
        hand_preset=args.hand,
        hand_angle_deg=args.hand_angle,
        hand_scale=args.hand_scale,
        hand_flip=args.hand_flip,
        hand_sway_deg=args.hand_sway,
        wipe_angle_deg=args.wipe_angle,
        bare_tip=args.bare_tip or args.hand == "none",
    )
    c_opts = ComposeOptions(
        burn_subtitles=not args.no_subtitles,
        enable_pen_sfx=not args.no_pen_sfx,
        pen_sfx_volume=args.pen_sfx_volume,
        bgm_path=args.bgm or "",
        bgm_volume=args.bgm_volume,
        transition=args.transition,
    )
    manifest, final_mp4 = pipe.run_all(
        title=args.title,
        style_id=args.style,
        color_id=args.color or "",
        layout_id=args.layout or "",
        aspect_ratio=args.ratio,
        image_provider=args.provider,
        script_text=_read_script_input(args),
        audio_path=Path(args.audio) if args.audio else None,
        srt_path=Path(args.srt) if args.srt else None,
        tts_provider=args.tts_provider,
        tts_voice=args.tts_voice,
        render_options=r_opts,
        compose_options=c_opts,
        on_progress=_print_progress,
    )
    print("\n" + "=" * 60)
    print(f"项目 ID:  {manifest.project_id}")
    print(f"锁定画风: {manifest.style_id}  分幕数: {len(manifest.scenes)}")
    print(f"成片输出: {final_mp4}")
    print("=" * 60)
    return 0


def _cmd_gen_images(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    pipe.generate_images(
        args.project_id,
        scene_ids=args.scenes or None,
        provider=args.provider,
        overwrite=args.overwrite,
        on_progress=_print_progress,
    )
    return 0


def _cmd_annotate(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    pipe.annotate_scenes(
        args.project_id,
        scene_ids=args.scenes or None,
        use_vlm=not args.no_vlm,
        overwrite=args.overwrite,
        on_progress=_print_progress,
    )
    return 0


def _cmd_render(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    r_opts = RenderOptions(
        fps=args.fps or pipe.cfg.fps,
        cap_long_edge=args.cap_long_edge or pipe.cfg.cap_long_edge,
        draw_style=args.draw_style,
        ink_path_mode=args.ink_path,
        color_fill=args.color_fill,
        canvas_hex=args.canvas_hex,
        hand_preset=args.hand,
        hand_angle_deg=args.hand_angle,
        hand_scale=args.hand_scale,
        hand_flip=args.hand_flip,
        hand_sway_deg=args.hand_sway,
        wipe_angle_deg=args.wipe_angle,
        bare_tip=args.bare_tip or args.hand == "none",
    )
    pipe.render_scenes(
        args.project_id,
        scene_ids=args.scenes or None,
        render_options=r_opts,
        overwrite=True,
        on_progress=_print_progress,
    )
    return 0


def _cmd_compose(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    c_opts = ComposeOptions(
        burn_subtitles=not args.no_subtitles,
        enable_pen_sfx=not args.no_pen_sfx,
        pen_sfx_volume=args.pen_sfx_volume,
        bgm_path=args.bgm or "",
        bgm_volume=args.bgm_volume,
        transition=args.transition,
    )
    out = pipe.compose_project(args.project_id, compose_options=c_opts, on_progress=_print_progress)
    print(f"\n成片输出: {out}")
    return 0


def _cmd_book(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    r_opts = RenderOptions(
        fps=args.fps or pipe.cfg.fps,
        cap_long_edge=args.cap_long_edge or pipe.cfg.cap_long_edge,
        draw_style=args.draw_style,
        ink_path_mode=args.ink_path,
        color_fill=args.color_fill,
        canvas_hex=args.canvas_hex,
        hand_preset=args.hand,
        hand_angle_deg=args.hand_angle,
        hand_scale=args.hand_scale,
        hand_flip=args.hand_flip,
        hand_sway_deg=args.hand_sway,
        wipe_angle_deg=args.wipe_angle,
        bare_tip=args.bare_tip or args.hand == "none",
    )
    c_opts = ComposeOptions(
        burn_subtitles=not args.no_subtitles,
        enable_pen_sfx=not args.no_pen_sfx,
        pen_sfx_volume=args.pen_sfx_volume,
        bgm_path=args.bgm or "",
        bgm_volume=args.bgm_volume,
        transition=args.transition,
    )
    custom_scripts: list[str] | None = None
    if args.page_scripts_file:
        raw_text = Path(args.page_scripts_file).read_text(encoding="utf-8")
        custom_scripts = [blk.strip() for blk in raw_text.split("---") if blk.strip()]

    book_path = Path(args.book)
    if args.init_only:
        manifest = pipe.init_book_project(
            title=args.title,
            book_sources=book_path,
            book_type=args.book_type,
            book_mode=args.book_mode,
            reading_order=args.reading_order,
            split_spreads=args.split_spreads,
            max_pages=args.max_pages,
            narrator_style=args.narrator_style,
            multi_voice=not args.single_voice,
            style_id=args.style,
            color_id=args.color or "",
            layout_id=args.layout or "",
            aspect_ratio=args.ratio,
            image_provider=args.provider,
            tts_provider=args.tts_provider,
            tts_voice=args.tts_voice,
            custom_page_scripts=custom_scripts,
            use_vlm=not args.no_vlm,
            render_options=r_opts,
            compose_options=c_opts,
            on_progress=_print_progress,
        )
        print(f"\n整书项目初始化完成: {manifest.project_id}（共 {len(manifest.scenes)} 页）")
        print("可启动 `autowritedraw web` 在可视化工作台中微调每页分格或旁白后再导出成片。")
        return 0

    manifest, final_mp4 = pipe.run_book(
        title=args.title,
        book_sources=book_path,
        book_type=args.book_type,
        book_mode=args.book_mode,
        reading_order=args.reading_order,
        split_spreads=args.split_spreads,
        max_pages=args.max_pages,
        narrator_style=args.narrator_style,
        multi_voice=not args.single_voice,
        style_id=args.style,
        color_id=args.color or "",
        layout_id=args.layout or "",
        aspect_ratio=args.ratio,
        image_provider=args.provider,
        tts_provider=args.tts_provider,
        tts_voice=args.tts_voice,
        custom_page_scripts=custom_scripts,
        use_vlm=not args.no_vlm,
        render_options=r_opts,
        compose_options=c_opts,
        on_progress=_print_progress,
    )
    print("\n" + "=" * 60)
    print(f"整书项目: {manifest.project_id} ({len(manifest.scenes)} 页, 模式={manifest.book_mode})")
    print(f"成片输出: {final_mp4}")
    print("=" * 60)
    return 0


def _cmd_web(args: argparse.Namespace, pipe: WhiteboardPipeline) -> int:
    import uvicorn

    from auto_write_draw.web.server import create_app

    app = create_app(pipe.cfg)
    print(f"启动 AutoWriteDraw 本地工作台: http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _add_source_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--title", required=True, help="项目标题/视频主题")
    p.add_argument("--script", help="纯文案文本（将自动调用 TTS 生成配音与 SRT）")
    p.add_argument("--script-file", help="纯文案文件路径 (.txt/.md)")
    p.add_argument("--audio", help="已有配音音频文件路径 (.mp3/.wav/.m4a)")
    p.add_argument("--srt", help="已有字幕文件路径 (.srt)")
    p.add_argument("--style", default="FA-001", help="handraw-style 风格编号（如 FA-001 / 001 / auto，默认 FA-001）")
    p.add_argument("--color", default="", help="主题色编号或名称（如 C-01 / 克莱因蓝）")
    p.add_argument("--layout", default="", help="版式编号（如 IG-001 / SB-002 / SC-001）")
    p.add_argument("--ratio", default="16:9", choices=["16:9", "9:16", "1:1", "4:3"], help="画幅比例")
    p.add_argument("--provider", default=None, choices=["agy", "claude-svg", "gemini", "openai", "comfyui"], help="真实生图后端")
    p.add_argument("--tts-provider", default=None, choices=["edge", "openai", "none"], help="TTS 配音引擎")
    p.add_argument("--tts-voice", default=None, help="TTS 音色名（如 zh-CN-YunxiNeural）")
    p.add_argument("--target-sec", type=float, default=18.0, help="每幕目标时长秒数（默认 18s）")


def _add_render_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--fps", type=int, default=None, help="输出帧率（默认读取 .env 或 30）")
    p.add_argument("--cap-long-edge", type=int, default=None, help="画面长边像素上限（默认 1280）")
    p.add_argument("--draw-style", default="sketch-color", choices=["line-by-line", "sketch-color", "stroke-direct"], help="绘制节奏模式：line-by-line 科普逐行板书 | sketch-color 绘本先线稿后上色 | stroke-direct 简笔画逐笔直绘")
    p.add_argument("--ink-path", default="grid", choices=["grid", "skeleton"], help="笔迹路径模式")
    p.add_argument("--color-fill", default="contour-wipe", choices=["contour-wipe", "brush"], help="上色填充模式")
    p.add_argument("--canvas-hex", default="auto", help="画布底色：auto 自动取原图四角底色，或如 #F6F1E3")
    p.add_argument("--hand", default="pencil", help="画笔与手样式：pencil（木质铅笔）| fineliner（细线针管笔）| procedural（极简无手记号笔）| none | 自定义PNG路径")
    p.add_argument("--hand-angle", type=float, default=0.0, help="画笔握持旋转角度（-45 ~ +45，正数顺时针立起）")
    p.add_argument("--hand-scale", type=float, default=0.78, help="手部与画笔大小缩放（0.4 ~ 1.4，默认 0.78）")
    p.add_argument("--hand-flip", action="store_true", help="切换为左手执笔（水平镜像）")
    p.add_argument("--hand-sway", type=float, default=6.0, help="运笔动态手腕微摆角度（默认 6°，0 关闭）")
    p.add_argument("--wipe-angle", type=float, default=35.0, help="添彩涂色方向角度（0=左到右，35=斜向排线，90=上到下）")
    p.add_argument("--bare-tip", action="store_true", help="隐藏手部/画笔叠加层")


def _add_compose_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--no-subtitles", action="store_true", help="不烧录硬字幕")
    p.add_argument("--no-pen-sfx", action="store_true", help="关闭纸笔书写音效")
    p.add_argument("--pen-sfx-volume", type=float, default=0.22, help="纸笔音效音量（0~1）")
    p.add_argument("--bgm", default="", help="可选背景音乐文件路径")
    p.add_argument("--bgm-volume", type=float, default=0.12, help="背景音乐音量（0~1）")
    p.add_argument("--transition", default="fade", choices=["fade", "cut"], help="分幕转场方式")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autowritedraw",
        description="AutoWriteDraw：融合 handraw-style 与流式白板手绘动画的一体化视频生成工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_styles = sub.add_parser("styles", help="检索与查看 handraw-style 风格库及白板适配度")
    p_styles.add_argument("-q", "--query", default="", help="关键词搜索（作者、画风名、特征）")
    p_styles.add_argument("-g", "--group", default="", help="按大类过滤（FA/FB/FC/FD/FE/FF/FG/FH/FI）")
    p_styles.add_argument("--min-tier", default="", choices=["", "S", "A", "B", "C"], help="最低手绘白板适配等级")
    p_styles.add_argument("--limit", type=int, default=30, help="最多显示条数")
    p_styles.set_defaults(func=_cmd_styles)

    p_run = sub.add_parser("run", help="端到端一键运行：文案/音频 → 风格生图 → 自动分区 → 手绘渲染 → 音视频合成")
    _add_source_args(p_run)
    _add_render_args(p_run)
    _add_compose_args(p_run)
    p_run.set_defaults(func=_cmd_run)

    p_init = sub.add_parser("init", help="仅初始化项目（准备音频+SRT、切分分镜并生成风格 Prompt）")
    _add_source_args(p_init)
    p_init.add_argument("--project-id", default=None, help="自定义项目 ID")
    p_init.set_defaults(func=_cmd_init)

    p_img = sub.add_parser("gen-images", help="为项目批量或单幕生成手绘图片")
    p_img.add_argument("project_id", help="项目 ID")
    p_img.add_argument("--scenes", nargs="*", help="仅生成指定 sceneId（如 scene-01）")
    p_img.add_argument("--provider", default=None, choices=["agy", "claude-svg", "gemini", "openai", "comfyui"])
    p_img.add_argument("--overwrite", action="store_true", help="强制覆盖已有图片")
    p_img.set_defaults(func=_cmd_gen_images)

    p_ann = sub.add_parser("annotate", help="为项目自动生成或重建区域标注 (.annotation.json)")
    p_ann.add_argument("project_id", help="项目 ID")
    p_ann.add_argument("--scenes", nargs="*", help="仅标注指定 sceneId")
    p_ann.add_argument("--no-vlm", action="store_true", help="强制仅用本地 CV 算法分区")
    p_ann.add_argument("--overwrite", action="store_true", help="强制覆盖已有标注")
    p_ann.set_defaults(func=_cmd_annotate)

    p_ren = sub.add_parser("render", help="将图片与标注渲染为动态流式笔迹 MP4")
    p_ren.add_argument("project_id", help="项目 ID")
    p_ren.add_argument("--scenes", nargs="*", help="仅渲染指定 sceneId")
    _add_render_args(p_ren)
    p_ren.set_defaults(func=_cmd_render)

    p_cmp = sub.add_parser("compose", help="拼接各幕视频、混入配音/写字音效/BGM 并烧录字幕")
    p_cmp.add_argument("project_id", help="项目 ID")
    _add_compose_args(p_cmp)
    p_cmp.set_defaults(func=_cmd_compose)

    p_book = sub.add_parser("book", help="整本漫画书 / 儿童绘本一键串讲成动态手绘有声视频（支持 PDF / CBZ / ZIP / 图片目录）")
    p_book.add_argument("--title", required=True, help="绘本/漫画书名")
    p_book.add_argument("--book", required=True, help="整书路径（.pdf / .cbz / .zip / 图片目录）")
    p_book.add_argument("--book-type", default="picturebook", choices=["picturebook", "comic"], help="书籍类型（默认儿童绘本 picturebook）")
    p_book.add_argument("--book-mode", default="original", choices=["original", "redraw"], help="original 原书直绘 | redraw 用 handraw-style 统一风格重绘")
    p_book.add_argument("--reading-order", default="ltr", choices=["ltr", "rtl"], help="阅读方向：ltr 左到右（绘本/国漫）| rtl 右到左（日漫）")
    p_book.add_argument("--split-spreads", action="store_true", help="自动将扫描版双页跨页对半拆分")
    p_book.add_argument("--max-pages", type=int, default=None, help="最多处理页数（试跑前几页时很有用）")
    p_book.add_argument("--narrator-style", default="bedtime", choices=["bedtime", "comic", "bilingual", "explainer"], help="讲故事风格")
    p_book.add_argument("--single-voice", action="store_true", help="强制单人旁白（默认开启多角色分饰配音）")
    p_book.add_argument("--page-scripts-file", default="", help="可选：自定义每页故事文案文件（页间用 --- 分隔）")
    p_book.add_argument("--no-vlm", action="store_true", help="禁用多模态看图讲故事（仅用自定义脚本或本地兜底）")
    p_book.add_argument("--init-only", action="store_true", help="仅拆页、讲故事、配音与标注，不立即渲染（方便先去 Web 微调）")
    p_book.add_argument("--style", default="FB-001", help="重绘模式下使用的 handraw-style 风格编号（默认 FB-001 绘本风）")
    p_book.add_argument("--color", default="", help="重绘模式可选主题色编号")
    p_book.add_argument("--layout", default="", help="重绘模式可选版式编号")
    p_book.add_argument("--ratio", default="16:9", choices=["16:9", "9:16", "1:1", "4:3"], help="重绘画幅比例")
    p_book.add_argument("--provider", default=None, choices=["agy", "claude-svg", "gemini", "openai", "comfyui"], help="重绘生图后端")
    p_book.add_argument("--tts-provider", default=None, choices=["edge", "openai", "elevenlabs", "minimax", "http", "none"], help="语音厂商/模型后端")
    p_book.add_argument("--tts-voice", default=None, help="旁白主音色（如 zh-CN-XiaoxiaoNeural）")
    _add_render_args(p_book)
    _add_compose_args(p_book)
    p_book.set_defaults(func=_cmd_book)

    p_web = sub.add_parser("web", help="启动本地 Web 可视化工作台（风格挑选 + 分区编辑器 + 一键导出）")
    p_web.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_web.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p_web.set_defaults(func=_cmd_web)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = AppConfig.from_env()
    pipe = WhiteboardPipeline(cfg)
    try:
        return int(args.func(args, pipe))
    except Exception as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
