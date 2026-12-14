"""核心数据模型：贯穿字幕、分镜、生图、区域标注与项目清单。"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SubtitleCue:
    """单条 SRT 字幕。"""

    index: int
    start_ms: int
    end_ms: int
    text: str

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "startMs": self.start_ms,
            "endMs": self.end_ms,
            "durMs": self.duration_ms,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubtitleCue":
        return cls(
            index=int(data["index"]),
            start_ms=int(data["startMs"]),
            end_ms=int(data["endMs"]),
            text=str(data.get("text", "")),
        )


@dataclass
class RenderOptions:
    """动态手绘动画渲染参数。"""

    fps: int = 30
    cap_long_edge: int = 1280
    draw_style: str = "sketch-color"    # line-by-line（科普逐行板书） | sketch-color（绘本先线稿后上色） | stroke-direct（简笔画逐笔直绘）
    ink_path_mode: str = "grid"         # grid | skeleton
    color_fill: str = "contour-wipe"    # contour-wipe | brush
    canvas_hex: str = "auto"            # "auto" 自动取原图四角背景色，或 "#F6F1E3"
    hand_preset: str = "pencil"         # pencil | fineliner | procedural | none | 自定义PNG路径
    hand_angle_deg: float = 0.0         # 画笔基础旋转角度（-45 ~ +45，正数顺时针立起）
    hand_scale: float = 0.78            # 手部与画笔相对画布缩放比例（0.4 ~ 1.4）
    hand_flip: bool = False             # True 切换为左手执笔（水平镜像）
    hand_sway_deg: float = 6.0          # 运笔时手腕随方向自然微摆角度（0 为关闭）
    wipe_angle_deg: float = 35.0        # 添彩 contour-wipe 涂色方向角度（0=左到右, 35=斜向排线, 90=上到下）
    bare_tip: bool = False              # True 则不绘制手部/笔尖图层
    ink_weight: int = 2
    color_weight: int = 1
    grid_edge: int = 10
    brush_radius: int = 38
    pause_mode: str = "light"           # off | light | heavy | auto

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RenderOptions":
        if not data:
            return cls()
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class ComposeOptions:
    """音视频最终合成参数。"""

    burn_subtitles: bool = True
    enable_pen_sfx: bool = True
    pen_sfx_volume: float = 0.22
    bgm_path: str = ""
    bgm_volume: float = 0.12
    transition: str = "fade"            # cut | fade
    transition_sec: float = 0.35

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ComposeOptions":
        if not data:
            return cls()
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class SceneSpec:
    """单幕分镜信息：连接时间轴、生图提示词、图片、标注与渲染结果。"""

    scene_index: int
    scene_id: str
    start_ms: int
    end_ms: int
    duration_ms: int
    cue_range: list[int]
    text: str
    cues: list[SubtitleCue] = field(default_factory=list)
    layout_id: str = ""
    prompt_zh: str = ""
    prompt_en: str = ""
    source_page_file: str = ""          # 整书模式下的原书页面图片相对路径
    image_file: str = ""
    annotation_file: str = ""
    video_file: str = ""
    activity_file: str = ""
    panel_lines: list[dict[str, Any]] = field(default_factory=list)
    status: str = "planned"             # planned | imaged | annotated | rendered

    def to_dict(self) -> dict[str, Any]:
        return {
            "sceneIndex": self.scene_index,
            "sceneId": self.scene_id,
            "startMs": self.start_ms,
            "endMs": self.end_ms,
            "sceneDurationMs": self.duration_ms,
            "cueRange": self.cue_range,
            "text": self.text,
            "cues": [c.to_dict() for c in self.cues],
            "layoutId": self.layout_id,
            "promptZh": self.prompt_zh,
            "promptEn": self.prompt_en,
            "sourcePageFile": self.source_page_file,
            "imageFile": self.image_file,
            "annotationFile": self.annotation_file,
            "videoFile": self.video_file,
            "activityFile": self.activity_file,
            "panelLines": self.panel_lines,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SceneSpec":
        return cls(
            scene_index=int(data["sceneIndex"]),
            scene_id=str(data["sceneId"]),
            start_ms=int(data["startMs"]),
            end_ms=int(data["endMs"]),
            duration_ms=int(data["sceneDurationMs"]),
            cue_range=[int(x) for x in data.get("cueRange", [1, 1])],
            text=str(data.get("text", "")),
            cues=[SubtitleCue.from_dict(c) for c in data.get("cues", [])],
            layout_id=str(data.get("layoutId", "")),
            prompt_zh=str(data.get("promptZh", "")),
            prompt_en=str(data.get("promptEn", "")),
            source_page_file=str(data.get("sourcePageFile", "")),
            image_file=str(data.get("imageFile", "")),
            annotation_file=str(data.get("annotationFile", "")),
            video_file=str(data.get("videoFile", "")),
            activity_file=str(data.get("activityFile", "")),
            panel_lines=list(data.get("panelLines", [])),
            status=str(data.get("status", "planned")),
        )


@dataclass
class ProjectManifest:
    """项目全局清单（保存为 project.json）。"""

    project_id: str
    title: str
    style_id: str
    color_id: str = ""
    default_layout_id: str = ""
    aspect_ratio: str = "16:9"          # 16:9 | 9:16 | 1:1
    image_provider: str = "gemini"
    source_type: str = "script"         # script | book
    book_type: str = "picturebook"      # picturebook | comic
    book_mode: str = "original"         # original（原书直绘） | redraw（统一画风重绘）
    reading_order: str = "ltr"          # ltr | rtl
    narrator_style: str = "bedtime"     # bedtime | comic | bilingual | explainer
    multi_voice: bool = True
    character_bible: dict[str, str] = field(default_factory=dict)
    story_summary: str = ""
    script_text: str = ""
    audio_file: str = ""
    srt_file: str = ""
    final_video_file: str = ""
    total_duration_ms: int = 0
    render_options: RenderOptions = field(default_factory=RenderOptions)
    compose_options: ComposeOptions = field(default_factory=ComposeOptions)
    scenes: list[SceneSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "projectId": self.project_id,
            "title": self.title,
            "styleId": self.style_id,
            "colorId": self.color_id,
            "defaultLayoutId": self.default_layout_id,
            "aspectRatio": self.aspect_ratio,
            "imageProvider": self.image_provider,
            "sourceType": self.source_type,
            "bookType": self.book_type,
            "bookMode": self.book_mode,
            "readingOrder": self.reading_order,
            "narratorStyle": self.narrator_style,
            "multiVoice": self.multi_voice,
            "characterBible": self.character_bible,
            "storySummary": self.story_summary,
            "scriptText": self.script_text,
            "audioFile": self.audio_file,
            "srtFile": self.srt_file,
            "finalVideoFile": self.final_video_file,
            "totalDurationMs": self.total_duration_ms,
            "renderOptions": self.render_options.to_dict(),
            "composeOptions": self.compose_options.to_dict(),
            "scenes": [s.to_dict() for s in self.scenes],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectManifest":
        return cls(
            project_id=str(data["projectId"]),
            title=str(data.get("title", data["projectId"])),
            style_id=str(data.get("styleId", "FA-001")),
            color_id=str(data.get("colorId", "")),
            default_layout_id=str(data.get("defaultLayoutId", "")),
            aspect_ratio=str(data.get("aspectRatio", "16:9")),
            image_provider=str(data.get("imageProvider", "mock")),
            source_type=str(data.get("sourceType", "script")),
            book_type=str(data.get("bookType", "picturebook")),
            book_mode=str(data.get("bookMode", "original")),
            reading_order=str(data.get("readingOrder", "ltr")),
            narrator_style=str(data.get("narratorStyle", "bedtime")),
            multi_voice=bool(data.get("multiVoice", True)),
            character_bible=dict(data.get("characterBible", {})),
            story_summary=str(data.get("storySummary", "")),
            script_text=str(data.get("scriptText", "")),
            audio_file=str(data.get("audioFile", "")),
            srt_file=str(data.get("srtFile", "")),
            final_video_file=str(data.get("finalVideoFile", "")),
            total_duration_ms=int(data.get("totalDurationMs", 0)),
            render_options=RenderOptions.from_dict(data.get("renderOptions")),
            compose_options=ComposeOptions.from_dict(data.get("composeOptions")),
            scenes=[SceneSpec.from_dict(s) for s in data.get("scenes", [])],
        )

    def save(self, project_dir: Path) -> Path:
        project_dir.mkdir(parents=True, exist_ok=True)
        path = project_dir / "project.json"
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    @classmethod
    def load(cls, project_dir: Path) -> "ProjectManifest":
        path = project_dir / "project.json"
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
