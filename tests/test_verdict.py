import pytest

from oneshot.models import Verdict

GOOD = '{"winner": "DSCF0453.JPG", "caption": "quiet street", "reasoning": "sharper eye", "ranked": [{"file": "DSCF0453.JPG", "score": 8.4}]}'


def test_parse_plain_json():
    v = Verdict.parse(GOOD)
    assert v.winner == "DSCF0453.JPG"
    assert v.caption == "quiet street"
    assert v.reasoning == "sharper eye"
    assert v.ranked[0]["file"] == "DSCF0453.JPG"


def test_parse_strips_code_fence():
    assert Verdict.parse("```json\n" + GOOD + "\n```").winner == "DSCF0453.JPG"


def test_parse_bare_fence():
    assert Verdict.parse("```\n" + GOOD + "\n```").winner == "DSCF0453.JPG"


def test_missing_winner_raises():
    with pytest.raises(ValueError, match="winner"):
        Verdict.parse('{"caption": "x"}')


def test_missing_caption_raises():
    with pytest.raises(ValueError, match="caption"):
        Verdict.parse('{"winner": "a.jpg"}')


def test_bad_json_raises():
    with pytest.raises(ValueError, match="valid JSON"):
        Verdict.parse("not json at all")


def test_queue_defaults_to_empty():
    assert Verdict.parse(GOOD).queue == []
