"""AutoWriteDraw 本地 Web 工作台后端（FastAPI）。
提供风格/版式/配色画廊检索、项目管理、交互式区域标注持久化、单幕图片替换、
以及异步后台任务执行与进度追踪。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from auto_write_draw.config import AppConfig, save_dotenv
from auto_write_draw.models import ComposeOptions, ProjectManifest, RenderOptions
from auto_write_draw.pipeline import WhiteboardPipeline, _slugify

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass
class JobState:
    job_id: str
    project_id: str
    action: str
    status: str = "queued"      # queued | running | done | failed
    stage: str = ""
    progress: float = 0.0
    message: str = "等待开始..."
    error: str = ""
    result: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "jobId": self.job_id,
            "projectId": self.project_id,
            "action": self.action,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 4),
            "message": self.message,
            "error": self.error,
            "result": self.result,
        }


class JobManager:
    """线程安全的轻量后台任务队列，用于长时间生图/渲染/合成的实时进度回报。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobState] = {}

    def submit(self, project_id: str, action: str, target_fn) -> JobState:
        jid = uuid.uuid4().hex[:12]
        job = JobState(job_id=jid, project_id=project_id, action=action)
        with self._lock:
            self._jobs[jid] = job

        def _runner() -> None:
            with self._lock:
                job.status = "running"

            def _cb(stage: str, frac: float, msg: str) -> None:
                with self._lock:
                    job.stage = stage
                    job.progress = frac
                    job.message = msg

            try:
                res = target_fn(_cb) or {}
                with self._lock:
                    job.status = "done"
                    job.progress = 1.0
                    job.result = res
                    if not job.message:
                        job.message = "执行完成"
            except Exception as exc:
                with self._lock:
                    job.status = "failed"
                    job.error = str(exc)
                    job.message = f"执行失败: {exc}"

        thread = threading.Thread(target=_runner, daemon=True)
        thread.start()
        return job

    def get(self, job_id: str) -> JobState | None:
        with self._lock:
            return self._jobs.get(job_id)


class ScenePromptUpdate(BaseModel):
    prompt_zh: str = Field(default="")
    prompt_en: str = Field(default="")
    layout_id: str = Field(default="")


class JobTriggerRequest(BaseModel):
    scene_ids: list[str] | None = None
    provider: str | None = None
    overwrite: bool = True
    use_vlm: bool = True
    render_options: dict[str, Any] | None = None
    compose_options: dict[str, Any] | None = None


class SettingsUpdateRequest(BaseModel):
    image_provider: str = ""
    agy_cli_path: str = ""
    claude_cli_path: str = ""
    gemini_api_key: str = ""
    gemini_base_url: str = ""
    gemini_image_model: str = ""
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_image_model: str = ""
    comfyui_base_url: str = ""
    comfyui_workflow_path: str = ""
    vlm_provider: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    tts_provider: str = ""
    tts_voice: str = ""
    tts_api_key: str = ""
    tts_base_url: str = ""
    tts_model: str = ""
    elevenlabs_api_key: str = ""
    minimax_api_key: str = ""
    minimax_group_id: str = ""
    tts_http_url: str = ""
    tts_http_token: str = ""
    tts_voice_map: str = ""


class ProviderTestRequest(BaseModel):
    provider: str = "agy"


def _safe_project_dir(pipe: WhiteboardPipeline, project_id: str) -> Path:
    if "/" in project_id or "\\" in project_id or ".." in project_id:
        raise HTTPException(status_code=400, detail="非法的 project_id")
    pdir = pipe.project_dir(project_id)
    if not (pdir / "project.json").is_file():
        raise HTTPException(status_code=404, detail=f"未找到项目: {project_id}")
    return pdir


def create_app(cfg: AppConfig | None = None) -> FastAPI:
    app_cfg = cfg or AppConfig.from_env()
    app_cfg.projects_dir.mkdir(parents=True, exist_ok=True)
    pipe = WhiteboardPipeline(app_cfg)
    jobs = JobManager()

    app = FastAPI(title="AutoWriteDraw Studio", version="0.1.0")

    # 静态资源挂载
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    if app_cfg.handraw_images_dir.is_dir():
        app.mount("/handraw-images", StaticFiles(directory=str(app_cfg.handraw_images_dir)), name="handraw-images")
    if app_cfg.hand_asset.parent.is_dir():
        app.mount("/assets", StaticFiles(directory=str(app_cfg.hand_asset.parent)), name="assets")
    app.mount("/projects-media", StaticFiles(directory=str(app_cfg.projects_dir)), name="projects-media")

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    # ── 全局模型 / CLI / API Key 配置与检测 API ──
    def _build_settings_payload() -> dict[str, Any]:
        c = pipe.cfg
        agy_bin = c.resolved_agy_bin()
        claude_bin = c.resolved_claude_bin()
        return {
            "settings": {
                "image_provider": c.image_provider,
                "agy_cli_path": c.agy_cli_path,
                "claude_cli_path": c.claude_cli_path,
                "gemini_api_key": c.gemini_api_key,
                "gemini_base_url": c.gemini_base_url,
                "gemini_image_model": c.gemini_image_model,
                "openai_api_key": c.openai_api_key,
                "openai_base_url": c.openai_base_url,
                "openai_image_model": c.openai_image_model,
                "comfyui_base_url": c.comfyui_base_url,
                "comfyui_workflow_path": c.comfyui_workflow_path,
                "vlm_provider": c.vlm_provider,
                "llm_api_key": c.llm_api_key,
                "llm_base_url": c.llm_base_url,
                "llm_model": c.llm_model,
                "tts_provider": c.tts_provider,
                "tts_voice": c.tts_voice,
                "tts_api_key": c.tts_api_key,
                "tts_base_url": c.tts_base_url,
                "tts_model": c.tts_model,
                "elevenlabs_api_key": c.elevenlabs_api_key,
                "minimax_api_key": c.minimax_api_key,
                "minimax_group_id": c.minimax_group_id,
                "tts_http_url": c.tts_http_url,
                "tts_http_token": c.tts_http_token,
                "tts_voice_map": c.tts_voice_map,
            },
            "status": {
                "agy": {"available": bool(agy_bin), "path": agy_bin},
                "claude": {"available": bool(claude_bin), "path": claude_bin},
                "gemini": {"configured": bool(c.gemini_api_key)},
                "openai": {"configured": bool(c.openai_api_key)},
                "comfyui": {"url": c.comfyui_base_url},
            },
        }

    @app.get("/api/settings")
    def get_settings():
        return _build_settings_payload()

    @app.put("/api/settings")
    def update_settings(body: SettingsUpdateRequest):
        env_map = {
            "AWD_IMAGE_PROVIDER": body.image_provider or "gemini",
            "AGY_CLI_PATH": body.agy_cli_path,
            "CLAUDE_CLI_PATH": body.claude_cli_path,
            "GEMINI_API_KEY": body.gemini_api_key,
            "GEMINI_BASE_URL": body.gemini_base_url or "https://generativelanguage.googleapis.com",
            "GEMINI_IMAGE_MODEL": body.gemini_image_model or "gemini-2.0-flash-exp-image-generation",
            "OPENAI_API_KEY": body.openai_api_key,
            "OPENAI_BASE_URL": body.openai_base_url or "https://api.openai.com/v1",
            "OPENAI_IMAGE_MODEL": body.openai_image_model or "gpt-image-1",
            "COMFYUI_BASE_URL": body.comfyui_base_url or "http://127.0.0.1:8188",
            "COMFYUI_WORKFLOW_PATH": body.comfyui_workflow_path,
            "AWD_VLM_PROVIDER": body.vlm_provider or "auto",
            "LLM_API_KEY": body.llm_api_key,
            "LLM_BASE_URL": body.llm_base_url or "https://api.openai.com/v1",
            "LLM_MODEL": body.llm_model or "gpt-4o-mini",
            "AWD_TTS_PROVIDER": body.tts_provider or "edge",
            "AWD_TTS_VOICE": body.tts_voice or "zh-CN-XiaoxiaoNeural",
            "TTS_API_KEY": body.tts_api_key,
            "TTS_BASE_URL": body.tts_base_url,
            "TTS_MODEL": body.tts_model or "gpt-4o-mini-tts",
            "ELEVENLABS_API_KEY": body.elevenlabs_api_key,
            "MINIMAX_API_KEY": body.minimax_api_key,
            "MINIMAX_GROUP_ID": body.minimax_group_id,
            "AWD_TTS_HTTP_URL": body.tts_http_url,
            "AWD_TTS_HTTP_TOKEN": body.tts_http_token,
            "AWD_TTS_VOICE_MAP": body.tts_voice_map,
        }
        save_dotenv(env_map)
        pipe.cfg = AppConfig.from_env(reload_file=True)
        return {"saved": True, **_build_settings_payload()}

    @app.post("/api/settings/test")
    def test_provider(body: ProviderTestRequest):
        prov = body.provider.strip().lower()
        c = pipe.cfg
        try:
            if prov == "agy":
                bin_path = c.resolved_agy_bin()
                if not bin_path:
                    return {"ok": False, "detail": "未检测到 agy 命令，请安装 Antigravity CLI 或填写 AGY_CLI_PATH。"}
                res = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=10)
                out = (res.stdout or res.stderr).strip()
                return {"ok": res.returncode == 0, "detail": f"已检测到 agy ({bin_path}): {out}"}
            if prov in ("claude", "claude-svg"):
                bin_path = c.resolved_claude_bin()
                if not bin_path:
                    return {"ok": False, "detail": "未检测到 claude 命令，请检查 CLAUDE_CLI_PATH。"}
                res = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=10)
                out = (res.stdout or res.stderr).strip()
                return {"ok": res.returncode == 0, "detail": f"已检测到 claude ({bin_path}): {out}"}
            if prov == "comfyui":
                with httpx.Client(timeout=6.0) as client:
                    resp = client.get(f"{c.comfyui_base_url}/system_stats")
                    resp.raise_for_status()
                return {"ok": True, "detail": f"ComfyUI 连接正常 ({c.comfyui_base_url})"}
            if prov == "gemini":
                if not c.gemini_api_key:
                    return {"ok": False, "detail": "请先填写 GEMINI_API_KEY 并保存。"}
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(f"{c.gemini_base_url}/v1beta/models?key={c.gemini_api_key}")
                    resp.raise_for_status()
                return {"ok": True, "detail": "Gemini API Key 验证通过！"}
            if prov == "openai":
                if not c.openai_api_key:
                    return {"ok": False, "detail": "请先填写 OPENAI_API_KEY 并保存。"}
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(
                        f"{c.openai_base_url}/models",
                        headers={"Authorization": f"Bearer {c.openai_api_key}"},
                    )
                    resp.raise_for_status()
                return {"ok": True, "detail": f"OpenAI 兼容接口连通正常 ({c.openai_base_url})！"}
            return {"ok": False, "detail": f"未知检测项: {prov}"}
        except Exception as exc:
            return {"ok": False, "detail": f"检测失败: {exc}"}

    # ── 风格/版式/配色目录 API ──
    @app.get("/api/catalog/styles")
    def list_styles(q: str = "", group: str = "", min_tier: str = "", limit: int = 80):
        entries = pipe.catalog.search_styles(query=q, group_prefix=group, min_tier=min_tier, limit=limit)
        groups = sorted({s.group for s in pipe.catalog.styles if s.group})
        return {
            "total": len(pipe.catalog.styles),
            "groups": groups,
            "items": [
                {
                    **s.to_dict(),
                    "previewUrl": f"/handraw-images/{s.preview_relpath}" if s.preview_relpath else "",
                }
                for s in entries
            ],
        }

    @app.get("/api/catalog/layouts")
    def list_layouts(category: str = "", q: str = "", limit: int = 60):
        q_low = q.strip().lower()
        items = []
        for l in pipe.catalog.layouts:
            if category and l.category != category:
                continue
            if q_low and q_low not in f"{l.id} {l.name} {l.name_en} {' '.join(l.keywords)}".lower():
                continue
            items.append(
                {
                    **l.to_dict(),
                    "previewUrl": f"/handraw-images/{l.preview_relpath}" if l.preview_relpath else "",
                }
            )
            if len(items) >= limit:
                break
        categories = sorted({l.category for l in pipe.catalog.layouts})
        return {"total": len(pipe.catalog.layouts), "categories": categories, "items": items}

    @app.get("/api/catalog/colors")
    def list_colors():
        return {
            "total": len(pipe.catalog.colors),
            "items": [
                {
                    **c.to_dict(),
                    "previewUrl": f"/handraw-images/{c.preview_relpath}" if c.preview_relpath else "",
                }
                for c in pipe.catalog.colors
            ],
        }

    # ── 项目列表与详情 ──
    @app.get("/api/projects")
    def list_projects():
        result = []
        if app_cfg.projects_dir.is_dir():
            for child in sorted(app_cfg.projects_dir.iterdir(), reverse=True):
                pj = child / "project.json"
                if pj.is_file():
                    try:
                        m = ProjectManifest.load(child)
                        result.append(
                            {
                                "projectId": m.project_id,
                                "title": m.title,
                                "styleId": m.style_id,
                                "sceneCount": len(m.scenes),
                                "totalDurationMs": m.total_duration_ms,
                                "hasFinalVideo": bool(m.final_video_file and (child / m.final_video_file).is_file()),
                            }
                        )
                    except Exception:
                        continue
        return {"items": result}

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str):
        pdir = _safe_project_dir(pipe, project_id)
        m = ProjectManifest.load(pdir)
        return m.to_dict()

    @app.post("/api/projects")
    async def create_project(
        title: str = Form(...),
        style_id: str = Form("FA-001"),
        color_id: str = Form(""),
        layout_id: str = Form(""),
        aspect_ratio: str = Form("16:9"),
        image_provider: str = Form(""),
        script_text: str = Form(""),
        tts_provider: str = Form("edge"),
        tts_voice: str = Form("zh-CN-YunxiNeural"),
        target_sec: float = Form(18.0),
        audio_file: UploadFile | None = File(None),
        srt_file: UploadFile | None = File(None),
    ):
        tmp_dir = app_cfg.projects_dir / f"_upload_{uuid.uuid4().hex[:8]}"
        audio_path: Path | None = None
        srt_path: Path | None = None
        try:
            if audio_file and audio_file.filename:
                tmp_dir.mkdir(parents=True, exist_ok=True)
                audio_path = tmp_dir / audio_file.filename
                audio_path.write_bytes(await audio_file.read())
            if srt_file and srt_file.filename:
                tmp_dir.mkdir(parents=True, exist_ok=True)
                srt_path = tmp_dir / srt_file.filename
                srt_path.write_bytes(await srt_file.read())

            manifest = await asyncio.to_thread(
                pipe.init_project,
                title=title.strip() or "未命名手绘视频",
                style_id=style_id.strip() or "FA-001",
                color_id=color_id.strip(),
                layout_id=layout_id.strip(),
                aspect_ratio=aspect_ratio.strip() or "16:9",
                image_provider=image_provider.strip() or pipe.cfg.image_provider,
                script_text=script_text.strip() or None,
                audio_path=audio_path,
                srt_path=srt_path,
                tts_provider=tts_provider.strip() or "edge",
                tts_voice=tts_voice.strip() or "zh-CN-YunxiNeural",
                target_sec=target_sec,
            )
            return manifest.to_dict()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)

    @app.post("/api/projects/book")
    async def create_book_project(
        title: str = Form(...),
        book_files: list[UploadFile] = File(...),
        book_type: str = Form("picturebook"),
        book_mode: str = Form("original"),
        reading_order: str = Form("ltr"),
        split_spreads: bool = Form(False),
        narrator_style: str = Form("bedtime"),
        multi_voice: bool = Form(True),
        style_id: str = Form("FB-001"),
        color_id: str = Form(""),
        layout_id: str = Form(""),
        aspect_ratio: str = Form("16:9"),
        image_provider: str = Form(""),
        tts_provider: str = Form("edge"),
        tts_voice: str = Form("zh-CN-XiaoxiaoNeural"),
        max_pages: int = Form(0),
        page_scripts_text: str = Form(""),
        auto_run_all: bool = Form(False),
    ):
        if not book_files:
            raise HTTPException(status_code=400, detail="请至少上传一本 PDF/CBZ/ZIP 或若干张绘本/漫画图片。")

        pid = _slugify(title.strip() or "book_story")
        stage_dir = app_cfg.projects_dir / f"_book_upload_{uuid.uuid4().hex[:8]}"
        stage_dir.mkdir(parents=True, exist_ok=True)
        saved_paths: list[Path] = []
        for idx, uf in enumerate(book_files, start=1):
            fname = Path(uf.filename or f"page_{idx:03d}.png").name
            dst = stage_dir / fname
            dst.write_bytes(await uf.read())
            saved_paths.append(dst)

        custom_scripts = (
            [blk.strip() for blk in page_scripts_text.split("---") if blk.strip()]
            if page_scripts_text.strip()
            else None
        )
        resolved_max = max_pages if max_pages > 0 else None

        def _book_task(cb):
            try:
                manifest = pipe.init_book_project(
                    title=title.strip() or "绘本故事",
                    book_sources=saved_paths,
                    book_type=book_type.strip() or "picturebook",
                    book_mode=book_mode.strip() or "original",
                    reading_order=reading_order.strip() or "ltr",
                    split_spreads=split_spreads,
                    max_pages=resolved_max,
                    narrator_style=narrator_style.strip() or "bedtime",
                    multi_voice=multi_voice,
                    style_id=style_id.strip() or "FB-001",
                    color_id=color_id.strip(),
                    layout_id=layout_id.strip(),
                    aspect_ratio=aspect_ratio.strip() or "16:9",
                    image_provider=image_provider.strip() or pipe.cfg.image_provider,
                    tts_provider=tts_provider.strip() or "edge",
                    tts_voice=tts_voice.strip() or "zh-CN-XiaoxiaoNeural",
                    custom_page_scripts=custom_scripts,
                    project_id=pid,
                    on_progress=cb,
                )
                if auto_run_all:
                    if manifest.book_mode == "redraw":
                        pipe.generate_images(manifest.project_id, overwrite=True, on_progress=cb)
                    pipe.render_scenes(manifest.project_id, overwrite=True, on_progress=cb)
                    pipe.compose_project(manifest.project_id, on_progress=cb)
                    manifest = ProjectManifest.load(pipe.project_dir(manifest.project_id))
                return {
                    "project": manifest.to_dict(),
                    "finalVideoUrl": f"/projects-media/{manifest.project_id}/{manifest.final_video_file}"
                    if manifest.final_video_file
                    else "",
                }
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)

        job = jobs.submit(pid, "book-run" if auto_run_all else "book-init", _book_task)
        return job.to_dict()

    # ── 单幕提示词更新 & 手动换图 ──
    @app.put("/api/projects/{project_id}/scene/{scene_id}/prompt")
    def update_scene_prompt(project_id: str, scene_id: str, body: ScenePromptUpdate):
        pdir = _safe_project_dir(pipe, project_id)
        m = ProjectManifest.load(pdir)
        sc = next((s for s in m.scenes if s.scene_id == scene_id), None)
        if sc is None:
            raise HTTPException(status_code=404, detail=f"未找到分幕: {scene_id}")
        if body.prompt_zh:
            sc.prompt_zh = body.prompt_zh
        if body.prompt_en:
            sc.prompt_en = body.prompt_en
        sc.layout_id = body.layout_id
        m.save(pdir)
        return sc.to_dict()

    @app.post("/api/projects/{project_id}/scene/{scene_id}/image")
    async def upload_scene_image(project_id: str, scene_id: str, file: UploadFile = File(...)):
        pdir = _safe_project_dir(pipe, project_id)
        m = ProjectManifest.load(pdir)
        sc = next((s for s in m.scenes if s.scene_id == scene_id), None)
        if sc is None:
            raise HTTPException(status_code=404, detail=f"未找到分幕: {scene_id}")
        img_dir = pdir / "scenes"
        img_dir.mkdir(parents=True, exist_ok=True)
        out_img = img_dir / f"{scene_id}.png"
        out_img.write_bytes(await file.read())
        sc.image_file = str(out_img.relative_to(pdir))
        sc.status = "imaged"
        m.save(pdir)
        return sc.to_dict()

    # ── 区域标注读取与保存（直接落盘 .annotation.json）──
    @app.get("/api/projects/{project_id}/scene/{scene_id}/annotation")
    def get_scene_annotation(project_id: str, scene_id: str):
        pdir = _safe_project_dir(pipe, project_id)
        m = ProjectManifest.load(pdir)
        sc = next((s for s in m.scenes if s.scene_id == scene_id), None)
        if sc is None:
            raise HTTPException(status_code=404, detail=f"未找到分幕: {scene_id}")
        if not sc.annotation_file or not (pdir / sc.annotation_file).is_file():
            return JSONResponse({"exists": False, "annotation": None})
        data = json.loads((pdir / sc.annotation_file).read_text(encoding="utf-8"))
        return JSONResponse({"exists": True, "annotation": data})

    @app.put("/api/projects/{project_id}/scene/{scene_id}/annotation")
    def save_scene_annotation(project_id: str, scene_id: str, annotation: dict[str, Any]):
        pdir = _safe_project_dir(pipe, project_id)
        m = ProjectManifest.load(pdir)
        sc = next((s for s in m.scenes if s.scene_id == scene_id), None)
        if sc is None:
            raise HTTPException(status_code=404, detail=f"未找到分幕: {scene_id}")
        ann_path = pdir / "scenes" / f"{scene_id}.annotation.json"
        ann_path.parent.mkdir(parents=True, exist_ok=True)
        ann_path.write_text(json.dumps(annotation, ensure_ascii=False, indent=2), encoding="utf-8")
        sc.annotation_file = str(ann_path.relative_to(pdir))
        if sc.status in ("planned", "imaged"):
            sc.status = "annotated"
        m.save(pdir)
        return {"saved": True, "annotationFile": sc.annotation_file}

    # ── 异步后台任务触发（生图 / 标注 / 渲染 / 合成 / 一键跑完）──
    @app.post("/api/projects/{project_id}/jobs/{action}")
    def trigger_job(project_id: str, action: str, req: JobTriggerRequest):
        _safe_project_dir(pipe, project_id)

        if action == "images":
            def _task(cb):
                m = pipe.generate_images(
                    project_id,
                    scene_ids=req.scene_ids,
                    provider=req.provider,
                    overwrite=req.overwrite,
                    on_progress=cb,
                )
                return {"project": m.to_dict()}
        elif action == "annotate":
            def _task(cb):
                m = pipe.annotate_scenes(
                    project_id,
                    scene_ids=req.scene_ids,
                    use_vlm=req.use_vlm,
                    overwrite=req.overwrite,
                    on_progress=cb,
                )
                return {"project": m.to_dict()}
        elif action == "render":
            r_opts = RenderOptions.from_dict(req.render_options) if req.render_options else None

            def _task(cb):
                m = pipe.render_scenes(
                    project_id,
                    scene_ids=req.scene_ids,
                    render_options=r_opts,
                    overwrite=req.overwrite,
                    on_progress=cb,
                )
                return {"project": m.to_dict()}
        elif action == "compose":
            c_opts = ComposeOptions.from_dict(req.compose_options) if req.compose_options else None

            def _task(cb):
                out = pipe.compose_project(project_id, compose_options=c_opts, on_progress=cb)
                m = ProjectManifest.load(pipe.project_dir(project_id))
                return {"project": m.to_dict(), "finalVideoUrl": f"/projects-media/{project_id}/{m.final_video_file}"}
        elif action == "render-compose":
            r_opts = RenderOptions.from_dict(req.render_options) if req.render_options else None
            c_opts = ComposeOptions.from_dict(req.compose_options) if req.compose_options else None

            def _task(cb):
                pipe.annotate_scenes(project_id, use_vlm=req.use_vlm, overwrite=False, on_progress=cb)
                pipe.render_scenes(project_id, render_options=r_opts, overwrite=True, on_progress=cb)
                pipe.compose_project(project_id, compose_options=c_opts, on_progress=cb)
                m = ProjectManifest.load(pipe.project_dir(project_id))
                return {"project": m.to_dict(), "finalVideoUrl": f"/projects-media/{project_id}/{m.final_video_file}"}
        elif action == "run-all":
            r_opts = RenderOptions.from_dict(req.render_options) if req.render_options else None
            c_opts = ComposeOptions.from_dict(req.compose_options) if req.compose_options else None

            def _task(cb):
                pipe.generate_images(project_id, provider=req.provider, overwrite=False, on_progress=cb)
                pipe.annotate_scenes(project_id, use_vlm=req.use_vlm, overwrite=False, on_progress=cb)
                pipe.render_scenes(project_id, render_options=r_opts, overwrite=True, on_progress=cb)
                pipe.compose_project(project_id, compose_options=c_opts, on_progress=cb)
                m = ProjectManifest.load(pipe.project_dir(project_id))
                return {"project": m.to_dict(), "finalVideoUrl": f"/projects-media/{project_id}/{m.final_video_file}"}
        else:
            raise HTTPException(status_code=400, detail=f"不支持的任务类型: {action}")

        job = jobs.submit(project_id, action, _task)
        return job.to_dict()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job.to_dict()

    return app
