"""Legenda local. O modelo só entra na memória no primeiro clipe."""

from __future__ import annotations

import os
import threading
from pathlib import Path

_model = None
_lock = threading.Lock()


def transcribe(wav: Path) -> tuple[list[tuple[float, float, str]], list[tuple[float, float, str]]]:
    model = _get_model()
    language = os.environ.get("LANGUAGE", "pt")
    segments, _info = model.transcribe(
        str(wav),
        language=language,
        beam_size=1,
        vad_filter=True,
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    lines: list[tuple[float, float, str]] = []
    words: list[tuple[float, float, str]] = []
    for segment in segments:
        text = (segment.text or "").strip()
        if text:
            lines.append((float(segment.start), float(segment.end), text))
        for word in segment.words or []:
            token = " ".join((word.word or "").split())
            if token:
                words.append((float(word.start), float(word.end), token))
    return lines, words


def write_srt(lines: list[tuple[float, float, str]], dest: Path) -> None:
    blocks: list[str] = []
    for index, (start, end, text) in enumerate(lines, start=1):
        blocks.append(f"{index}\n{_stamp(start)} --> {_stamp(end)}\n{text}\n")
    dest.write_text("\n".join(blocks), encoding="utf-8")


def _get_model():
    global _model
    with _lock:
        if _model is None:
            data = os.environ.get("DATA_DIR", "/data")
            os.environ.setdefault("HF_HOME", str(Path(data) / "models"))
            os.environ.setdefault("HF_HUB_CACHE", os.environ["HF_HOME"])
            from faster_whisper import WhisperModel

            _model = WhisperModel(
                os.environ.get("WHISPER_MODEL", "small"),
                device="cpu",
                compute_type="int8",
                cpu_threads=int(os.environ.get("WHISPER_THREADS", "2")),
                num_workers=1,
            )
        return _model


def write_ass(words: list[tuple[float, float, str]], dest: Path) -> None:
    dest.write_text(render_ass(words), encoding="utf-8")


def pack_phrases(
    words: list[tuple[float, float, str]],
    *,
    max_chars: int = 28,
    max_words: int = 5,
) -> list[list[tuple[float, float, str]]]:
    cleaned: list[tuple[float, float, str]] = []
    for start, end, text in words:
        token = _plain(text)
        if not token:
            continue
        start_s = max(0.0, float(start))
        cleaned.append((start_s, max(start_s + 0.05, float(end)), token))
    phrases: list[list[tuple[float, float, str]]] = []
    current: list[tuple[float, float, str]] = []
    length = 0
    for item in cleaned:
        token = item[2]
        extra = len(token) if not current else len(token) + 1
        full = current and (
            len(current) >= max_words or length + extra > max_chars or current[-1][2][-1] in ".?!"
        )
        if full:
            phrases.append(current)
            current = []
            length = 0
            extra = len(token)
        current.append(item)
        length += extra
    if current:
        phrases.append(current)
    return phrases


def render_ass(words: list[tuple[float, float, str]]) -> str:
    events: list[str] = []
    for phrase in pack_phrases(words):
        events.extend(_highlight(phrase))
    body = "\n".join(events)
    return _ASS_HEADER + (body + "\n" if body else "")


def _highlight(phrase: list[tuple[float, float, str]]) -> list[str]:
    lines: list[str] = []
    for index, (start, _end, _token) in enumerate(phrase):
        stop = phrase[index + 1][0] if index + 1 < len(phrase) else _end + 0.12
        if stop < start + 0.04:
            stop = start + 0.04
        parts: list[str] = []
        for other, (_start, _stop, token) in enumerate(phrase):
            if other == index:
                parts.append(f"{{\\c&H{_HIGHLIGHT}&}}{token}{{\\c&H{_BASE}&}}")
            else:
                parts.append(token)
        lines.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(stop)},Caption,,0,0,0,,{' '.join(parts)}"
        )
    return lines


def _plain(text: str) -> str:
    return " ".join(text.replace("{", "").replace("}", "").replace("\\", "").split())


def _ass_time(seconds: float) -> str:
    total = max(0, int(round(seconds * 100)))
    hours, total = divmod(total, 360_000)
    minutes, total = divmod(total, 6_000)
    secs, centis = divmod(total, 100)
    return f"{hours}:{minutes:02}:{secs:02}.{centis:02}"


_HIGHLIGHT = "00F0FF"
_BASE = "FFFFFF"
_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,DejaVu Sans,40,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,2,0,8,70,70,170,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _stamp(seconds: float) -> str:
    total = max(0, int(round(seconds * 1000)))
    hours, total = divmod(total, 3_600_000)
    minutes, total = divmod(total, 60_000)
    secs, millis = divmod(total, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"
