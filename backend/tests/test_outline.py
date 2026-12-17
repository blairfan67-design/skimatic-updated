"""Tests for POST /outline: the article's sections (the "article map"). No API key needed."""

import pytest
from fastapi.testclient import TestClient

import filters
import llm
import main
import ratelimit
from main import Paragraph

client = TestClient(main.app)

ARTICLE = [
    {"id": 0, "text": "City trees cool streets in summer. Shade lowers the pavement temperature."},
    {"id": 1, "text": "Researchers measured heat in twelve neighbourhoods over three summers."},
    {"id": 2, "text": "Streets with trees were cooler at night, when heat waves are most dangerous."},
    {"id": 3, "text": "Critics say planting is slow and roots damage drains and pipes."},
    {"id": 4, "text": "The authors conclude that trees are worth it, but only with careful planning."},
]
PARAS = [Paragraph(**p) for p in ARTICLE]


def body(paragraphs=ARTICLE):
    return {"paragraphs": paragraphs}


def section(start, end, role="background", label="Why trees matter", **extra):
    return {"start_id": start, "end_id": end, "role": role, "label": label, **extra}


class Counter:
    """A fake llm.outline that counts how often it is called."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    async def __call__(self, paragraphs):
        self.calls += 1
        return self.answer


# --- shape (mock mode) --------------------------------------------------------

def test_mock_outline_has_the_contract_shape():
    r = client.post("/outline", json=body())
    assert r.status_code == 200
    data = r.json()
    assert set(data) == {"sections"}
    ids = [p["id"] for p in ARTICLE]
    covered = []
    for s in data["sections"]:
        assert set(s) == {"start_id", "end_id", "role", "label"}
        assert s["role"] in filters.ROLES and 0 < len(s["label"]) <= filters.MAX_LABEL_CHARS
        covered += ids[ids.index(s["start_id"]):ids.index(s["end_id"]) + 1]
    assert covered == ids  # every paragraph once, in order


def test_mock_outline_works_for_a_one_paragraph_article():
    r = client.post("/outline", json=body([{"id": 7, "text": "Cats sleep a lot. They nap for hours."}]))
    assert r.status_code == 200
    assert r.json()["sections"] == [
        {"start_id": 7, "end_id": 7, "role": "background", "label": "About sleep"}
    ]


# --- cleaning -----------------------------------------------------------------

def test_good_sections_pass_unchanged():
    raw = {"sections": [section(0, 0), section(1, 2, "evidence", "Heat data"),
                        section(3, 3, "counter", "Critics"), section(4, 4, "main", "Conclusion")]}
    assert filters.clean_outline(raw, PARAS) == raw["sections"]


@pytest.mark.parametrize("bad", [
    section(0, 9),                      # unknown end paragraph
    section(9, 9),                      # unknown start paragraph
    section(3, 1),                      # backwards
    section(0, 1, role="method"),       # not one of the four roles
    section(True, 1),                   # bool is not an id
    section([0], 1),                    # unhashable id
    "not a dict",
])
def test_bad_sections_are_dropped(bad):
    assert filters.clean_outline({"sections": [bad, section(4, 4, "main")]}, PARAS) == [section(4, 4, "main")]


def test_ids_as_strings_or_floats_are_accepted():
    raw = {"sections": [section("0", 1.0)]}
    assert filters.clean_outline(raw, PARAS) == [section(0, 1)]


def test_overlapping_sections_keep_the_first_and_are_sorted():
    raw = {"sections": [section(3, 4, "main", "B"), section(0, 1, label="A"), section(1, 3, label="Overlap")]}
    assert [s["label"] for s in filters.clean_outline(raw, PARAS)] == ["A", "B"]


def test_labels_are_plain_short_and_extra_fields_dropped():
    raw = {"sections": [section(0, 1, label="<b>Why   trees</b> matter.", secret="x"),
                        section(2, 2, label="word " * 30)]}
    first, second = filters.clean_outline(raw, PARAS)
    assert first == section(0, 1, label="Why trees matter")
    assert len(second["label"]) <= filters.MAX_LABEL_CHARS and second["label"].endswith("…")


def test_sections_are_capped():
    paras = [Paragraph(id=i, text=f"Paragraph number {i} is here.") for i in range(60)]
    raw = {"sections": [section(i, i) for i in range(60)]}
    assert len(filters.clean_outline(raw, paras)) == filters.MAX_SECTIONS


@pytest.mark.parametrize("raw", [None, [], {}, {"sections": "x"}, {"sections": [section(9, 9)]}])
def test_an_unusable_answer_is_a_502_and_not_cached(monkeypatch, raw):
    fake = Counter(raw)
    monkeypatch.setattr(main.llm, "outline", fake)
    r = client.post("/outline", json=body())
    assert r.status_code == 502
    assert r.json() == {"detail": "The AI didn't answer properly. Try again."}
    client.post("/outline", json=body())
    assert fake.calls == 2  # nothing was cached


# --- caching and limits -------------------------------------------------------

def test_same_article_is_one_call(monkeypatch):
    fake = Counter({"sections": [section(0, 4, "main", "All of it")]})
    monkeypatch.setattr(main.llm, "outline", fake)
    first = client.post("/outline", json=body()).json()
    # Whitespace differences don't count as a new article.
    spaced = [{**p, "text": p["text"].replace(" ", "  ")} for p in ARTICLE]
    assert client.post("/outline", json=body(spaced)).json() == first
    assert fake.calls == 1


def test_size_limits_are_the_same_as_analyze():
    assert client.post("/outline", json=body([])).status_code == 400
    assert client.post("/outline", json=body([{"id": 0, "text": "   "}])).status_code == 400
    many = [{"id": i, "text": "x"} for i in range(main.MAX_PARAGRAPHS + 1)]
    assert client.post("/outline", json=body(many)).status_code == 413


def test_uncached_requests_are_rate_limited(monkeypatch):
    monkeypatch.setattr(ratelimit, "ENABLED", True)
    for i in range(3):
        article = [{"id": 0, "text": f"A different article number {i}, long enough to count."}]
        assert client.post("/outline", json=body(article)).status_code == 200
    r = client.post("/outline", json=body([{"id": 0, "text": "One more new article, please map it."}]))
    assert r.status_code == 429
    # A cached article is still free.
    again = [{"id": 0, "text": "A different article number 0, long enough to count."}]
    assert client.post("/outline", json=body(again)).status_code == 200


def test_quota_errors_get_the_friendly_message(monkeypatch):
    from google.genai import errors

    async def boom(paragraphs):
        raise errors.ClientError(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota exceeded per day"}})
    monkeypatch.setattr(main.llm, "outline", boom)
    r = client.post("/outline", json=body())
    assert r.status_code == 503
