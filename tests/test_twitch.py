import pytest

from app.twitch import channel_name, parse_clips, pick


def test_channel_name_accepts_name_handle_or_link():
    assert channel_name("Alanzoka") == "alanzoka"
    assert channel_name("@alanzoka") == "alanzoka"
    assert channel_name("https://www.twitch.tv/alanzoka/clips") == "alanzoka"
    assert channel_name("twitch.tv/alanzoka") == "alanzoka"


def test_channel_name_rejects_garbage():
    for value in ["", "ab", "nome com espaço", "https://www.twitch.tv/", "x" * 26]:
        with pytest.raises(ValueError):
            channel_name(value)


def _entry(clip_id, views, duration=30.0):
    return {
        "id": clip_id,
        "url": f"https://www.twitch.tv/canal/clip/{clip_id}",
        "title": f"  clipe   {clip_id} ",
        "view_count": views,
        "duration": duration,
        "timestamp": 1795980269,
    }


def test_parse_clips_sorts_by_views_and_drops_non_clips():
    payload = {
        "entries": [
            _entry("a", 10),
            _entry("b", 500),
            {"id": "v1", "url": "https://www.twitch.tv/videos/1"},
        ]
    }
    clips = parse_clips(payload)
    assert [clip["id"] for clip in clips] == ["b", "a"]
    assert clips[0]["title"] == "clipe b"


def test_pick_respects_seen_room_views_and_length():
    clips = parse_clips(
        {
            "entries": [
                _entry("top", 900),
                _entry("seen", 800),
                _entry("long", 700, duration=90),
                _entry("short", 600, duration=5),
                _entry("ok", 300),
                _entry("weak", 10),
            ]
        }
    )
    chosen = pick(clips, seen={"seen"}, room=5, min_views=50)
    assert [clip["id"] for clip in chosen] == ["top", "ok"]
    assert [clip["id"] for clip in pick(clips, seen=set(), room=1, min_views=0)] == ["top"]
    assert pick(clips, seen=set(), room=0, min_views=0) == []
