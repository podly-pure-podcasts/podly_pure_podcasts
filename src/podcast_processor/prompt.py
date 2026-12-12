from podcast_processor.cue_detector import CueDetector
from podcast_processor.transcribe import Segment

DEFAULT_SYSTEM_PROMPT_PATH = "src/system_prompt.txt"
DEFAULT_USER_PROMPT_TEMPLATE_PATH = "src/user_prompt.jinja"

_cue_detector = CueDetector()


def transcript_excerpt_for_prompt(
    segments: list[Segment], includes_start: bool, includes_end: bool
) -> str:

    excerpts = [
        f"[{segment.start}] {_cue_detector.highlight_cues(segment.text)}"
        for segment in segments
    ]
    if includes_start:
        excerpts.insert(0, "[TRANSCRIPT START]")
    if includes_end:
        excerpts.append("[TRANSCRIPT END]")

    return "\n".join(excerpts)
