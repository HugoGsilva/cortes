"""Fila de um vídeo. Whisper e encode nunca rodam juntos, nem dois vídeos."""

from __future__ import annotations

import os
import time
from pathlib import Path

from app.caption import transcribe, write_ass, write_srt
from app.ingest import download_vod
from app.media import detect_silences, encode_clip, extract_wav, probe
from app.store import Store
from app.windows import plan_windows


def run_forever(store: Store, data_dir: Path) -> None:
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    store.interrupt_running()
    last_cleanup = 0.0
    while True:
        job = store.claim()
        if job is not None:
            _process(store, data_dir, job["id"])
            continue
        now = time.time()
        if now - last_cleanup > 3600:
            _cleanup(store, data_dir)
            last_cleanup = now
        time.sleep(2)


def _process(store: Store, data_dir: Path, job_id: str) -> None:
    folder = data_dir / "jobs" / job_id
    print(f"[cortes] {job_id} iniciou", flush=True)
    try:
        link = folder / "source.url"
        if link.is_file():
            print(f"[cortes] {job_id} baixando VOD", flush=True)
            download_vod(
                link.read_text(encoding="utf-8"),
                folder / "source.mp4",
                int(os.environ.get("MAX_UPLOAD_MB", "1500")),
            )
            link.unlink(missing_ok=True)
        source = _source_file(folder)
        if source is None:
            raise RuntimeError("arquivo de origem sumiu")
        info = probe(source)
        pauses = detect_silences(
            source,
            noise_db=int(os.environ.get("SILENCE_DB", "-35")),
            min_silence=float(os.environ.get("SILENCE_SECONDS", "0.4")),
        )
        windows = plan_windows(
            info.duration,
            pauses,
            target=float(os.environ.get("WINDOW_SECONDS", "50")),
            max_len=float(os.environ.get("MAX_WINDOW_SECONDS", "60")),
            max_clips=int(os.environ.get("MAX_CLIPS", "80")),
        )
        if not windows:
            raise RuntimeError("vídeo curto demais para cortar (mínimo 3 segundos)")
        store.progress(job_id, 0, len(windows), info.duration)
        clips = folder / "clips"
        clips.mkdir(parents=True, exist_ok=True)
        threads = int(os.environ.get("FFMPEG_THREADS", "2"))
        for index, (start, end) in enumerate(windows):
            length = end - start
            wav = clips / f"{index:03}.wav"
            srt = clips / f"{index:03}.srt"
            out = clips / f"{index:03}.mp4"
            extract_wav(source, wav, start, length)
            try:
                lines, words = transcribe(wav)
            except Exception as exc:
                print(f"[cortes] {job_id} clipe {index} sem legenda: {exc}", flush=True)
                raise RuntimeError(f"legenda falhou: {exc}") from exc
            finally:
                wav.unlink(missing_ok=True)
            if lines:
                write_srt(lines, srt)
            ass = clips / f"{index:03}.ass"
            burn = None
            if words:
                write_ass(words, ass)
                burn = ass
            elif lines:
                burn = srt
            encode_clip(
                source,
                out,
                burn,
                start=start,
                length=length,
                vertical=info.vertical,
                fps=info.fps,
                threads=threads,
            )
            store.progress(job_id, index + 1, len(windows), info.duration)
            print(f"[cortes] {job_id} clipe {index + 1}/{len(windows)}", flush=True)
        source.unlink(missing_ok=True)
        store.finish(job_id, len(windows))
        print(f"[cortes] {job_id} pronto ({len(windows)} clipes)", flush=True)
    except Exception as exc:
        store.fail(job_id, str(exc))
        print(f"[cortes] {job_id} erro: {exc}", flush=True)


def remove_job_files(data_dir: Path, job_id: str) -> None:
    folder = data_dir / "jobs" / job_id
    if not folder.exists():
        return
    for path in sorted(folder.rglob("*"), reverse=True):
        if path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            path.rmdir()
    folder.rmdir()


def _cleanup(store: Store, data_dir: Path) -> None:
    hours = float(os.environ.get("RETENTION_HOURS", "48"))
    for job_id in store.expired(hours * 3600):
        remove_job_files(data_dir, job_id)
        store.delete(job_id)
        print(f"[cortes] {job_id} expirado", flush=True)


def _source_file(folder: Path) -> Path | None:
    if not folder.exists():
        return None
    for path in folder.iterdir():
        if path.is_file() and path.name.startswith("source") and path.suffix.lower() in {
            ".mp4",
            ".mkv",
            ".webm",
            ".mov",
            ".m4v",
            ".ts",
        }:
            return path
    return None
