from app.caption import pack_phrases, render_ass


def test_phrase_breaks_on_size_and_punctuation():
    words = [
        (0.0, 0.2, "Quiz,"),
        (0.2, 0.4, "o"),
        (0.4, 0.7, "cliente?"),
        (0.8, 1.0, "Responde"),
        (1.0, 1.3, "aí"),
    ]
    phrases = pack_phrases(words, max_chars=16, max_words=4)
    assert [word[2] for word in phrases[0]] == ["Quiz,", "o", "cliente?"]
    assert [word[2] for word in phrases[1]] == ["Responde", "aí"]


def test_spoken_word_is_highlighted_at_the_top():
    text = render_ass([(0.0, 0.3, "Oi"), (0.3, 0.6, "tudo {bem}")])
    assert "PlayResX: 720" in text
    assert "PlayResY: 1280" in text
    assert ",8,70,70,170,1" in text
    assert r"{\c&H00F0FF&}Oi{\c&HFFFFFF&} tudo bem" in text
    assert r"Oi {\c&H00F0FF&}tudo bem{\c&HFFFFFF&}" in text
    assert "{bem}" not in text
    assert "Dialogue: 0,0:00:00.00,0:00:00.30,Caption," in text
