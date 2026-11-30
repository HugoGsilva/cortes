from datetime import datetime
from zoneinfo import ZoneInfo

from app.scheduler import next_slot, order, plan, post_text

TZ = ZoneInfo("America/Sao_Paulo")


def _at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ).timestamp()


def _local(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d %H:%M")


def test_posts_now_when_interval_passed_inside_window():
    now = _at(30, 10)
    assert next_slot(now, _at(30, 8), interval=75, start=8, end=23, tz=TZ) == now


def test_waits_for_interval():
    slot = next_slot(_at(30, 10), _at(30, 9, 30), interval=75, start=8, end=23, tz=TZ)
    assert _local(slot) == "30 10:45"


def test_night_moves_to_next_morning():
    assert _local(next_slot(_at(30, 23, 10), 0, interval=75, start=8, end=23, tz=TZ)) == "01 08:00"
    assert _local(next_slot(_at(30, 3), 0, interval=75, start=8, end=23, tz=TZ)) == "30 08:00"


def test_plan_fills_twelve_slots_per_day():
    slots = plan(13, _at(30, 8), 0, interval=75, start=8, end=23, tz=TZ)
    assert _local(slots[0]) == "30 08:00"
    assert _local(slots[11]) == "30 21:45"
    assert _local(slots[12]) == "01 08:00"


def test_order_avoids_same_channel_twice_in_a_row():
    pending = [
        {"id": "1", "channel": "a"},
        {"id": "2", "channel": "a"},
        {"id": "3", "channel": "b"},
    ]
    assert [job["id"] for job in order(pending, None)] == ["1", "3", "2"]
    assert [job["id"] for job in order(pending, "a")] == ["3", "1", "2"]


def test_post_text_credits_the_streamer():
    job = {
        "channel": "alanzoka",
        "source_name": "bate de <moto>",
        "origin_url": "https://www.twitch.tv/alanzoka/clip/X",
    }
    title, description = post_text(job, "1\n00:00:00,000 --> 00:00:01,000\nolha isso\n")
    assert title == "bate de moto"
    assert description.startswith("Créditos: twitch.tv/alanzoka\nClipe original: https://www.twitch.tv/alanzoka/clip/X")
    assert "olha isso" in description
    assert description.endswith("#alanzoka #twitch")
