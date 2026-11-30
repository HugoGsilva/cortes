"""SQLite da fila, dos canais vinculados e da agenda de postagem."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

_JOB_COLUMNS = {
    "auto": "INTEGER DEFAULT 0",
    "channel": "TEXT",
    "origin_url": "TEXT",
    "views": "INTEGER",
    "post_status": "TEXT",
    "post_error": "TEXT",
    "posted_at": "REAL",
    "youtube_url": "TEXT",
}


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at REAL NOT NULL,
                    source_name TEXT,
                    duration REAL,
                    clip_total INTEGER DEFAULT 0,
                    clip_done INTEGER DEFAULT 0
                )
                """
            )
            present = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
            for column, kind in _JOB_COLUMNS.items():
                if column not in present:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} {kind}")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channels (
                    name TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    per_day INTEGER NOT NULL DEFAULT 3,
                    min_views INTEGER NOT NULL DEFAULT 50,
                    created_at REAL NOT NULL,
                    last_checked REAL,
                    last_found INTEGER,
                    last_error TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_clips (
                    clip_id TEXT PRIMARY KEY,
                    channel TEXT NOT NULL,
                    seen_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

    # jobs

    def insert(
        self,
        job_id: str,
        source_name: str,
        *,
        channel: str | None = None,
        origin_url: str | None = None,
        views: int | None = None,
    ) -> None:
        """Com `channel`, o job é um clipe automático e entra na agenda de postagem."""
        auto = 1 if channel else 0
        with self.lock, self._conn() as conn:
            conn.execute(
                """
                INSERT INTO jobs (id, status, created_at, source_name, auto, channel, origin_url, views, post_status)
                VALUES (?, 'queued', ?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, time.time(), source_name, auto, channel, origin_url, views, "pending" if auto else None),
            )

    def active_count(self, *, manual_only: bool = False) -> int:
        extra = " AND auto = 0" if manual_only else ""
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued', 'running')" + extra
            ).fetchone()
        return int(row["n"])

    def list_jobs(self, limit: int = 60) -> list[dict]:
        with self.lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, job_id: str) -> dict | None:
        with self.lock, self._conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def claim(self) -> dict | None:
        """O vídeo que você mandou passa na frente dos clipes automáticos."""
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY auto, created_at LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE jobs SET status = 'running', error = NULL WHERE id = ?", (row["id"],))
        return dict(row)

    def progress(self, job_id: str, done: int, total: int, duration: float) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET clip_done = ?, clip_total = ?, duration = ? WHERE id = ?",
                (done, total, duration, job_id),
            )

    def finish(self, job_id: str, total: int) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'done', clip_done = ?, clip_total = ?, error = NULL WHERE id = ?",
                (total, total, job_id),
            )

    def fail(self, job_id: str, message: str) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'error', error = ? WHERE id = ?",
                (message[:500], job_id),
            )

    def delete(self, job_id: str) -> None:
        with self.lock, self._conn() as conn:
            conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def interrupt_running(self) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'error', error = 'interrompido pelo reinício' WHERE status = 'running'"
            )

    def expired(self, older_than: float) -> list[str]:
        """Prontos ou com erro além do prazo. Clipe pronto esperando postagem fica."""
        cutoff = time.time() - older_than
        with self.lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT id FROM jobs
                WHERE created_at < ? AND status IN ('done', 'error')
                  AND NOT (status = 'done' AND COALESCE(post_status, '') = 'pending')
                """,
                (cutoff,),
            ).fetchall()
        return [row["id"] for row in rows]

    # postagem

    def pending_posts(self) -> list[dict]:
        """Clipes automáticos prontos, do mais visto para o menos visto."""
        with self.lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'done' AND post_status = 'pending'
                ORDER BY COALESCE(views, 0) DESC, created_at
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def recent_posts(self, limit: int = 20) -> list[dict]:
        with self.lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs WHERE post_status IN ('posted', 'failed')
                ORDER BY posted_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_post(self, job_id: str, status: str, *, error: str | None = None, url: str | None = None) -> None:
        stamp = time.time() if status in {"posted", "failed"} else None
        with self.lock, self._conn() as conn:
            conn.execute(
                """
                UPDATE jobs SET post_status = ?, post_error = ?, youtube_url = COALESCE(?, youtube_url),
                    posted_at = COALESCE(?, posted_at)
                WHERE id = ?
                """,
                (status, (error or "")[:500] or None, url, stamp, job_id),
            )

    def last_post_at(self) -> float:
        """Última tentativa automática, deu certo ou não. A próxima espera o intervalo a partir dela."""
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(posted_at) AS t FROM jobs WHERE auto = 1 AND post_status IN ('posted', 'failed')"
            ).fetchone()
        return float(row["t"] or 0)

    def skip_stale(self, older_than: float) -> int:
        cutoff = time.time() - older_than
        with self.lock, self._conn() as conn:
            cursor = conn.execute(
                """
                UPDATE jobs SET post_status = 'skipped', post_error = 'passou do prazo sem postar'
                WHERE post_status = 'pending' AND created_at < ?
                """,
                (cutoff,),
            )
        return cursor.rowcount

    # canais

    def list_channels(self) -> list[dict]:
        with self.lock, self._conn() as conn:
            rows = conn.execute("SELECT * FROM channels ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]

    def get_channel(self, name: str) -> dict | None:
        with self.lock, self._conn() as conn:
            row = conn.execute("SELECT * FROM channels WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else None

    def add_channel(self, name: str, per_day: int, min_views: int) -> bool:
        with self.lock, self._conn() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO channels (name, per_day, min_views, created_at) VALUES (?, ?, ?, ?)",
                (name, per_day, min_views, time.time()),
            )
        return cursor.rowcount == 1

    def update_channel(self, name: str, *, enabled: bool, per_day: int, min_views: int) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE channels SET enabled = ?, per_day = ?, min_views = ? WHERE name = ?",
                (1 if enabled else 0, per_day, min_views, name),
            )

    def delete_channel(self, name: str) -> None:
        with self.lock, self._conn() as conn:
            conn.execute("DELETE FROM channels WHERE name = ?", (name,))

    def checked(self, name: str, *, found: int | None, error: str | None) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE channels SET last_checked = ?, last_found = ?, last_error = ? WHERE name = ?",
                (time.time(), found, (error or "")[:300] or None, name),
            )

    def seen_ids(self, channel: str) -> set[str]:
        with self.lock, self._conn() as conn:
            rows = conn.execute("SELECT clip_id FROM seen_clips WHERE channel = ?", (channel,)).fetchall()
        return {row["clip_id"] for row in rows}

    def taken_since(self, channel: str, since: float) -> int:
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM seen_clips WHERE channel = ? AND seen_at >= ?",
                (channel, since),
            ).fetchone()
        return int(row["n"])

    def mark_seen(self, clip_id: str, channel: str) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO seen_clips (clip_id, channel, seen_at) VALUES (?, ?, ?)",
                (clip_id, channel, time.time()),
            )

    # ajustes

    def setting(self, key: str, default: str = "") -> str:
        with self.lock, self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
