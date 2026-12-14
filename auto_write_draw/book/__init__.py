"""整本漫画书 / 儿童绘本导入、分格识别与跨页叙事串讲子包。"""

from .ingestor import BookPage, ingest_book
from .panel_detector import PanelBox, detect_page_panels
from .storyteller import PageStoryResult, PanelLine, StoryContext, generate_book_story

__all__ = [
    "BookPage",
    "PageStoryResult",
    "PanelBox",
    "PanelLine",
    "StoryContext",
    "detect_page_panels",
    "generate_book_story",
    "ingest_book",
]
