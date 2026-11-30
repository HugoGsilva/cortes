"""Busca os clipes do dia nos canais vinculados e posta um por vez, espaçado, no YouTube."""

from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app import twitch, youtube
from app.store import Store

DAY = 86400
_checking = threading.Lock()


def settings() -> dict:
    return {
        "interval_minutes": int(os.environ.get("POST_INTERVAL_MINUTES", "75")),
        "start_hour": int(os.environ.get("POST_START_HOUR", "8")),
        "end_hour": int(os.environ.get("POST_END_HOUR", "23")),
        "poll_minutes": int(os.environ.get("POLL_MINUTES", "60")),
        "stale_days": float(os.environ.get("STALE_DAYS", "3")),
        "timezone": os.environ.get("POST_TIMEZONE", "America/Sao_Paulo"),
    }


def next_slot(now: float, last: float, *, interval: int, start: int, end: int, tz: ZoneInfo) -> float:
    """Primeiro instante em que pode postar: passado o intervalo e dentro da janela do dia."""
    moment = datetime.fromtimestamp(max(now, last + interval * 60), tz)
    if moment.hour < start:
        moment = moment.replace(hour=start, minute=0, second=0, microsecond=0)
    elif moment.hour >= end:
        moment = (moment + timedelta(days=1)).replace(hour=start, minute=0, second=0, microsecond=0)
    return moment.timestamp()


def plan(count: int, now: float, last: float, *, interval: int, start: int, end: int, tz: ZoneInfo) -> list[float]:
    """Horário previsto de cada clipe da fila, na ordem em que vão subir."""
    slots = []
    for _ in range(count):
        slot = next_slot(now, last, interval=interval, start=start, end=end, tz=tz)
        slots.append(slot)
        last = slot
        now = slot
    return slots


def order(pending: list[dict], last_channel: str | None) -> list[dict]:
    """Mais vistos primeiro, sem repetir o mesmo canal duas vezes seguidas quando dá."""
    queue = list(pending)
    ordered: list[dict] = []
    previous = last_channel
    while queue:
        pick = next((job for job in queue if job.get("channel") != previous), queue[0])
        queue.remove(pick)
        ordered.append(pick)
        previous = pick.get("channel")
    return ordered


def paused(store: Store) -> bool:
    return store.setting("posting_paused", "0") == "1"


def schedule(store: Store, data_dir: Path) -> dict:
    conf = settings()
    tz = ZoneInfo(conf["timezone"])
    now = time.time()
    recent = store.recent_posts(20)
    last_channel = next((job.get("channel") for job in recent if job.get("auto")), None)
    queue = order(store.pending_posts(), last_channel)
    slots = plan(
        len(queue),
        now,
        store.last_post_at(),
        interval=conf["interval_minutes"],
        start=conf["start_hour"],
        end=conf["end_hour"],
        tz=tz,
    )
    return {
        "paused": paused(store),
        "youtube": youtube.status(data_dir),
        "settings": conf,
        "queue": [dict(job, eta=slot) for job, slot in zip(queue, slots)],
        "recent": recent,
    }


def check_channel(store: Store, data_dir: Path, name: str) -> int:
    """Enfileira os clipes novos do canal que cabem no limite das últimas 24h."""
    with _checking:
        return _check_channel(store, data_dir, name)


def _check_channel(store: Store, data_dir: Path, name: str) -> int:
    channel = store.get_channel(name)
    if channel is None:
        return 0
    try:
        clips = twitch.top_clips(name)
    except RuntimeError as error:
        store.checked(name, found=None, error=str(error))
        return 0
    room = channel["per_day"] - store.taken_since(name, time.time() - DAY)
    chosen = twitch.pick(clips, seen=store.seen_ids(name), room=room, min_views=channel["min_views"])
    for clip in chosen:
        job_id = uuid.uuid4().hex
        folder = data_dir / "jobs" / job_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "source.url").write_text(clip["url"], encoding="utf-8")
        store.mark_seen(clip["id"], name)
        store.insert(
            job_id,
            clip["title"] or f"clipe de {name}",
            channel=name,
            origin_url=clip["url"],
            views=clip["views"],
        )
        print(f"[cortes] {name}: clipe {clip['id']} ({clip['views']} views) entrou", flush=True)
    store.checked(name, found=len(chosen), error=None)
    return len(chosen)


def post_job(store: Store, data_dir: Path, job: dict, *, privacy: str = "public") -> dict:
    video = data_dir / "jobs" / job["id"] / "clips" / "000.mp4"
    if not video.is_file():
        raise RuntimeError("o clipe pronto sumiu do disco")
    srt = video.with_suffix(".srt")
    script = srt.read_text(encoding="utf-8") if srt.is_file() else ""
    title, description = post_text(job, script)
    try:
        result = youtube.publish(data_dir, video, title, description, privacy=privacy)
    except RuntimeError as error:
        store.set_post(job["id"], "failed", error=str(error))
        raise
    store.set_post(job["id"], "posted", url=result["url"])
    return result


def post_text(job: dict, srt: str) -> tuple[str, str]:
    channel = job.get("channel") or ""
    title = clean(job.get("source_name") or "") or youtube.caption_title(srt)
    spoken = "\n".join(youtube.caption_lines(srt))
    lines = []
    if channel:
        lines.append(f"Créditos: twitch.tv/{channel}")
    if job.get("origin_url"):
        lines.append(f"Clipe original: {job['origin_url']}")
    if spoken:
        lines.extend(["", spoken])
    if channel:
        lines.extend(["", f"#{channel} #twitch"])
    return clean(title)[:100] or "Cortes", "\n".join(lines).strip()


def clean(text: str) -> str:
    """O YouTube recusa título com < ou >."""
    return " ".join(text.replace("<", "").replace(">", "").split())


def tick(store: Store, data_dir: Path) -> None:
    conf = settings()
    now = time.time()
    for channel in store.list_channels():
        if not channel["enabled"]:
            continue
        if now - float(channel["last_checked"] or 0) >= conf["poll_minutes"] * 60:
            check_channel(store, data_dir, channel["name"])
    skipped = store.skip_stale(conf["stale_days"] * DAY)
    if skipped:
        print(f"[cortes] {skipped} clipe(s) passaram do prazo sem postar", flush=True)
    if paused(store) or not youtube.status(data_dir)["connected"]:
        return
    tz = ZoneInfo(conf["timezone"])
    due = next_slot(
        now,
        store.last_post_at(),
        interval=conf["interval_minutes"],
        start=conf["start_hour"],
        end=conf["end_hour"],
        tz=tz,
    )
    if due > now:
        return
    queue = schedule(store, data_dir)["queue"]
    if not queue:
        return
    job = queue[0]
    try:
        result = post_job(store, data_dir, job)
        print(f"[cortes] {job['id']} postado: {result['url']}", flush=True)
    except RuntimeError as error:
        print(f"[cortes] {job['id']} falhou ao postar: {error}", flush=True)


def run_forever(store: Store, data_dir: Path) -> None:
    while True:
        try:
            tick(store, data_dir)
        except Exception as error:  # o agendador não pode morrer por um erro de rede
            print(f"[cortes] agendador: {error}", flush=True)
        time.sleep(30)
