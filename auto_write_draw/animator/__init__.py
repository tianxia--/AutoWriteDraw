"""动态手绘白板动画引擎子包。"""

from .auto_annotate import auto_annotate_scene
from .renderer import RenderReport, render_scene_whiteboard, transcode_h264

__all__ = [
    "RenderReport",
    "auto_annotate_scene",
    "render_scene_whiteboard",
    "transcode_h264",
]
