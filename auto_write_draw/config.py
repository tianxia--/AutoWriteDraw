"""全局配置管理：支持 .env 文件读写、环境变量覆盖与运行时热重载。"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent
DEFAULT_HAND_ASSET = PROJECT_ROOT / "assets" / "hand-pencil.png"
DEFAULT_HANDRAW_ROOT = PROJECT_ROOT / "_refs" / "handraw-style"


def load_dotenv(env_path: Path | None = None, override: bool = False) -> None:
    """轻量解析 .env 文件并写入 os.environ。"""
    path = env_path or (PROJECT_ROOT / ".env")
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = value


def save_dotenv(updates: dict[str, str], env_path: Path | None = None) -> Path:
    """将键值对安全写回 .env（保留未修改的键与注释），并立即同步到当前进程 os.environ。"""
    path = env_path or (PROJECT_ROOT / ".env")
    existing_lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    remaining = {k.strip(): str(v).strip() for k, v in updates.items() if k.strip()}

    new_lines: list[str] = []
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in remaining:
                val = remaining.pop(k)
                new_lines.append(f"{k}={val}")
                os.environ[k] = val
                continue
        new_lines.append(raw_line)

    for k, val in remaining.items():
        new_lines.append(f"{k}={val}")
        os.environ[k] = val

    path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
    return path


def resolve_cli_binary(configured: str, default_name: str, extra_candidates: tuple[str, ...] = ()) -> str:
    """定位 CLI 可执行文件（优先用户配置路径，其次 PATH，最后常见安装位置）。"""
    if configured:
        p = Path(configured).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
    found = shutil.which(default_name)
    if found:
        return found
    for cand in extra_candidates:
        cp = Path(cand).expanduser()
        if cp.is_file():
            return str(cp)
    return ""


@dataclass
class AppConfig:
    """全流程运行配置。"""

    # 路径配置
    project_root: Path = PROJECT_ROOT
    projects_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "projects")
    handraw_root: Path = DEFAULT_HANDRAW_ROOT
    hand_asset: Path = DEFAULT_HAND_ASSET

    # 图片生成配置（默认真实后端，不再默认 mock）
    image_provider: str = "gemini"      # agy | claude-svg | gemini | openai | comfyui
    agy_cli_path: str = ""
    claude_cli_path: str = ""
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    gemini_image_model: str = "gemini-2.0-flash-exp-image-generation"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_image_model: str = "gpt-image-1"
    comfyui_base_url: str = "http://127.0.0.1:8188"
    comfyui_workflow_path: str = ""

    # 多模态视觉理解 / 看图讲故事 / 自动分区配置
    vlm_provider: str = "auto"          # auto | agy | claude | gemini | openai
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"

    # TTS 声音厂商配置
    tts_provider: str = "edge"
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    tts_rate: str = "+0%"
    tts_api_key: str = ""
    tts_base_url: str = ""
    tts_model: str = "gpt-4o-mini-tts"
    elevenlabs_api_key: str = ""
    minimax_api_key: str = ""
    minimax_group_id: str = ""
    tts_http_url: str = ""
    tts_http_token: str = ""
    tts_voice_map: str = ""

    # 渲染默认参数
    fps: int = 24
    cap_long_edge: int = 1080

    @classmethod
    def from_env(cls, env_path: Path | None = None, reload_file: bool = False) -> "AppConfig":
        load_dotenv(env_path, override=reload_file)
        projects_raw = os.getenv("AWD_PROJECTS_DIR", "")
        projects_dir = Path(projects_raw).expanduser() if projects_raw else (PROJECT_ROOT / "projects")
        if not projects_dir.is_absolute():
            projects_dir = (PROJECT_ROOT / projects_dir).resolve()

        handraw_raw = os.getenv("AWD_HANDRAW_ROOT", "")
        handraw_root = Path(handraw_raw).expanduser() if handraw_raw else DEFAULT_HANDRAW_ROOT

        hand_raw = os.getenv("AWD_HAND_ASSET", "")
        hand_asset = Path(hand_raw).expanduser() if hand_raw else DEFAULT_HAND_ASSET
        if not hand_asset.is_file():
            fallback_hand = PROJECT_ROOT / "assets" / "drawing-hand.png"
            if fallback_hand.is_file():
                hand_asset = fallback_hand

        return cls(
            project_root=PROJECT_ROOT,
            projects_dir=projects_dir,
            handraw_root=handraw_root,
            hand_asset=hand_asset,
            image_provider=os.getenv("AWD_IMAGE_PROVIDER", "gemini").strip().lower(),
            agy_cli_path=os.getenv("AGY_CLI_PATH", "").strip(),
            claude_cli_path=os.getenv("CLAUDE_CLI_PATH", "").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_base_url=os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/"),
            gemini_image_model=os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.0-flash-exp-image-generation").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            openai_image_model=os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-1").strip(),
            comfyui_base_url=os.getenv("COMFYUI_BASE_URL", "http://127.0.0.1:8188").rstrip("/"),
            comfyui_workflow_path=os.getenv("COMFYUI_WORKFLOW_PATH", "").strip(),
            vlm_provider=os.getenv("AWD_VLM_PROVIDER", "auto").strip().lower(),
            llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
            llm_base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
            tts_provider=os.getenv("AWD_TTS_PROVIDER", "edge").strip().lower(),
            tts_voice=os.getenv("AWD_TTS_VOICE", "zh-CN-XiaoxiaoNeural").strip(),
            tts_rate=os.getenv("AWD_TTS_RATE", "+0%").strip(),
            tts_api_key=os.getenv("TTS_API_KEY", "").strip(),
            tts_base_url=os.getenv("TTS_BASE_URL", "").strip(),
            tts_model=os.getenv("TTS_MODEL", "gpt-4o-mini-tts").strip(),
            elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
            minimax_api_key=os.getenv("MINIMAX_API_KEY", "").strip(),
            minimax_group_id=os.getenv("MINIMAX_GROUP_ID", "").strip(),
            tts_http_url=os.getenv("AWD_TTS_HTTP_URL", "").strip(),
            tts_http_token=os.getenv("AWD_TTS_HTTP_TOKEN", "").strip(),
            tts_voice_map=os.getenv("AWD_TTS_VOICE_MAP", "").strip(),
            fps=int(os.getenv("AWD_FPS", "24")),
            cap_long_edge=int(os.getenv("AWD_CAP_LONG_EDGE", "1080")),
        )

    def resolved_agy_bin(self) -> str:
        return resolve_cli_binary(
            self.agy_cli_path,
            "agy",
            ("~/.local/bin/agy", "/opt/homebrew/bin/agy", "/usr/local/bin/agy"),
        )

    def resolved_claude_bin(self) -> str:
        return resolve_cli_binary(
            self.claude_cli_path,
            "claude",
            ("~/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"),
        )

    @property
    def handraw_skill_dir(self) -> Path:
        return self.handraw_root / "skills" / "handdraw-style-prompter"

    @property
    def handraw_refs_dir(self) -> Path:
        return self.handraw_skill_dir / "references"

    @property
    def handraw_images_dir(self) -> Path:
        return self.handraw_root / "images"
