import pytest

from oneshot.verdict import parse_verdict

GOOD = '{"winner": "DSCF0453.JPG", "caption": "quiet street", "reasoning": "sharper eye", "ranked": [{"file": "DSCF0453.JPG", "score": 8.4}]}'


def test_parse_plain_json():
    v = parse_verdict(GOOD)
    assert v.winner == "DSCF0453.JPG"
    assert v.caption == "quiet street"
    assert v.reasoning == "sharper eye"
    assert v.ranked[0]["file"] == "DSCF0453.JPG"


def test_parse_strips_code_fence():
    v = parse_verdict("```json\n" + GOOD + "\n```")
    assert v.winner == "DSCF0453.JPG"


def test_parse_bare_fence():
    v = parse_verdict("```\n" + GOOD + "\n```")
    assert v.winner == "DSCF0453.JPG"


def test_missing_winner_raises():
    with pytest.raises(ValueError, match="winner"):
        parse_verdict('{"caption": "x"}')


def test_missing_caption_raises():
    with pytest.raises(ValueError, match="caption"):
        parse_verdict('{"winner": "a.jpg"}')


def test_bad_json_raises():
    with pytest.raises(ValueError, match="valid JSON"):
        parse_verdict("not json at all")
