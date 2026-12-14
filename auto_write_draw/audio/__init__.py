"""音频与字幕处理子包。"""

from .srt import format_srt, group_cues_into_scenes, parse_srt_file, parse_srt_text
from .tts import (
    AudioPrepResult,
    BookAudioResult,
    PageAudioPlan,
    PanelTiming,
    prepare_audio_and_srt,
    synthesize_book_audio,
)

__all__ = [
    "AudioPrepResult",
    "BookAudioResult",
    "PageAudioPlan",
    "PanelTiming",
    "format_srt",
    "group_cues_into_scenes",
    "parse_srt_file",
    "parse_srt_text",
    "prepare_audio_and_srt",
    "synthesize_book_audio",
]
