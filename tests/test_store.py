import sqlite3
import time

from app.store import Store


def test_old_database_gains_the_new_columns(tmp_path):
    path = tmp_path / "cortes.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, error TEXT, created_at REAL NOT NULL,"
        " source_name TEXT, duration REAL, clip_total INTEGER DEFAULT 0, clip_done INTEGER DEFAULT 0)"
    )
    conn.execute("INSERT INTO jobs (id, status, created_at) VALUES ('old', 'done', 1)")
    conn.commit()
    conn.close()
    store = Store(path)
    job = store.get("old")
    assert job["auto"] == 0 and job["post_status"] is None


def test_manual_queue_ignores_automatic_clips(tmp_path):
    store = Store(tmp_path / "cortes.db")
    store.insert("a" * 32, "clipe", channel="canal", origin_url="https://x", views=10)
    assert store.active_count() == 1
    assert store.active_count(manual_only=True) == 0
    store.insert("b" * 32, "vod.mp4")
    assert store.claim()["id"] == "b" * 32


def test_clip_waiting_to_post_does_not_expire(tmp_path):
    store = Store(tmp_path / "cortes.db")
    store.insert("a" * 32, "clipe", channel="canal", views=10)
    store.insert("b" * 32, "vod.mp4")
    store.finish("a" * 32, 1)
    store.finish("b" * 32, 1)
    time.sleep(0.01)
    assert store.expired(0) == ["b" * 32]
    assert [job["id"] for job in store.pending_posts()] == ["a" * 32]
    assert store.skip_stale(0) == 1
    assert sorted(store.expired(0)) == ["a" * 32, "b" * 32]


def test_channel_daily_room_counts_seen_clips(tmp_path):
    store = Store(tmp_path / "cortes.db")
    assert store.add_channel("canal", 3, 50)
    assert not store.add_channel("canal", 3, 50)
    store.mark_seen("c1", "canal")
    store.mark_seen("c1", "canal")
    assert store.taken_since("canal", time.time() - 60) == 1
    assert store.seen_ids("canal") == {"c1"}


def test_failed_post_counts_for_the_interval(tmp_path):
    store = Store(tmp_path / "cortes.db")
    store.insert("a" * 32, "clipe", channel="canal", views=10)
    assert store.last_post_at() == 0
    store.set_post("a" * 32, "failed", error="cota")
    assert store.last_post_at() > 0
    store.set_post("a" * 32, "pending")
    assert store.get("a" * 32)["post_error"] is None
