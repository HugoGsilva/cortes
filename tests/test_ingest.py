import pytest

from app.ingest import vod_url


def test_accepts_a_finished_vod_link():
    assert vod_url("https://www.twitch.tv/videos/123") == "https://www.twitch.tv/videos/123"
    assert vod_url("https://youtu.be/abcdefghijk") == "https://youtu.be/abcdefghijk"
    assert vod_url("https://kick.com/video/abc") == "https://kick.com/video/abc"


def test_rejects_a_page_that_is_not_one_vod():
    with pytest.raises(ValueError):
        vod_url("https://www.twitch.tv/")
    with pytest.raises(ValueError):
        vod_url("http://www.youtube.com/watch?v=abcdefghijk")
    with pytest.raises(ValueError):
        vod_url("https://example.com/videos/123")
