"""Talks to OpenAI (ChatGPT, the "chef"). Falls back to fake results in mock mode."""

import asyncio
import json
import logging
import os
import re

from dotenv import load_dotenv

import prompts

load_dotenv()

log = logging.getLogger("skimatic.llm")

API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
MODEL = os.getenv("OPENAI_MODEL", "").strip() or "gpt-5.4-mini"
# How hard a reasoning model (gpt-5*, o*) thinks. "low" keeps answers fast and cheap;
# this job is picking sentences, not solving puzzles. Ignored for other models.
REASONING_EFFORT = os.getenv("OPENAI_REASONING_EFFORT", "").strip() or "low"
MOCK = os.getenv("MOCK_LLM", "").strip() == "1" or not API_KEY

ROLES = ("main", "evidence", "background", "counter")

# One OpenAI call may take this long before we give up on it (seconds).
TIMEOUT_SECONDS = 60
# Wait this long before the single retry. Tests set it to 0.
RETRY_DELAY_SECONDS = 1.5

_client = None


def _get_client():
    global _client
    if _client is None:
        from openai import AsyncOpenAI

        # max_retries=0: ask_json does its own single retry (see is_transient).
        _client = AsyncOpenAI(api_key=API_KEY, max_retries=0, timeout=TIMEOUT_SECONDS)
    return _client
# ---------------------------------------------------------------------------
# Sorting OpenAI errors into a few kinds we can act on
# ---------------------------------------------------------------------------

def _status(exc: Exception):
    """HTTP status of an API error: .status_code (openai), or an int .code."""
    status = getattr(exc, "status_code", None)
    if status is None and isinstance(getattr(exc, "code", None), int):
        status = exc.code
    return status


def describe(exc: Exception) -> str:
    """A log-safe description of an error: its type, HTTP status and error code only.

    Security gate 7.1: an error MESSAGE could quote the request, i.e. article
    text, and Render keeps logs. So we never log the message itself.
    e.g. "AuthenticationError 401 invalid_api_key".
    """
    code = getattr(exc, "code", None)
    parts = [type(exc).__name__, _status(exc), code if isinstance(code, str) else None]
    return " ".join(str(p) for p in parts if p not in (None, ""))


def error_kind(exc: Exception) -> str:
    """Put an exception into one bucket: quota, rate_limit, bad_key, bad_model,
    timeout, server or other.

    Both quota and rate_limit are HTTP 429. OpenAI marks a used-up balance with
    the error code "insufficient_quota" ("You exceeded your current quota"):
    that won't come back until you add credit (quota). Anything else is the
    per-minute limit (rate_limit), which clears by itself.

    The openai library raises APIStatusError subclasses with .status_code and
    .code (e.g. "invalid_api_key"). We read them with getattr so this also works
    for fake errors in tests and doesn't crash on plain exceptions.
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    name = type(exc).__name__
    if name in ("APITimeoutError", "ReadTimeout", "ConnectTimeout", "TimeoutException"):
        return "timeout"
    if name == "APIConnectionError":
        return "server"  # network blip on the way to OpenAI: worth one retry

    status = _status(exc)
    code = str(getattr(exc, "code", "") or "").lower()
    text = str(exc).lower()

    if status == 429:
        return "quota" if code == "insufficient_quota" or "current quota" in text else "rate_limit"
    if status in (401, 403) or code == "invalid_api_key" or "api key" in text:
        return "bad_key"
    if status == 404 or code == "model_not_found":
        return "bad_model"
    if isinstance(status, int) and 500 <= status < 600:
        return "server"
    return "other"


def is_transient(exc: Exception) -> bool:
    """Worth one retry? Only timeouts, network errors and OpenAI-side 5xx.

    Never a 429: a used-up balance can't recover, and the per-minute limit
    needs longer than our short pause. Retrying either one would just fail again.
    """
    return error_kind(exc) in ("timeout", "server")


# ---------------------------------------------------------------------------
# The actual call
# ---------------------------------------------------------------------------

def _is_reasoning_model(model: str) -> bool:
    return model.startswith(("gpt-5", "o1", "o3", "o4"))


async def _generate(prompt: str) -> str:
    """One raw OpenAI request. Returns the reply text. Tests replace this function."""
    kwargs = {}
    if _is_reasoning_model(MODEL):
        kwargs["reasoning_effort"] = REASONING_EFFORT  # these models only allow the default temperature
    else:
        kwargs["temperature"] = 0.2
    resp = await asyncio.wait_for(
        _get_client().chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": prompt}],
            # JSON mode: the reply is always one valid JSON object (our prompts say "JSON").
            response_format={"type": "json_object"},
            **kwargs,
        ),
        timeout=TIMEOUT_SECONDS,
    )
    return resp.choices[0].message.content or ""


async def ask_json(prompt: str) -> dict:
    """Send one prompt to OpenAI and parse its JSON reply.

    Retries once after a short pause if the failure looks temporary (timeout,
    5xx). Never retries a 429, a bad key or a missing model: those would fail
    the same way. Only one retry, because every call costs money.
    """
    try:
        text = await _generate(prompt)
    except Exception as e:
        if not is_transient(e):
            raise
        log.warning("OpenAI call failed (%s: %s), retrying once", error_kind(e), describe(e))
        await asyncio.sleep(RETRY_DELAY_SECONDS)
        text = await _generate(prompt)
    return json.loads(text)


# ---------------------------------------------------------------------------
# Mock mode: fake but well-formed answers, no API key needed
# ---------------------------------------------------------------------------

# A sentence ends at . ! or ?, plus citation numbers glued to it like ".1,2",
# when the next sentence starts with a capital (same rule as prompt_lab).
_SENTENCE_END = re.compile(r"[.!?](?:[\d,–-]*\d)?(?=\s+[A-Z(])")


def _sentences(text: str) -> list[str]:
    text = text.strip()
    pieces, start = [], 0
    for end in _SENTENCE_END.finditer(text):
        pieces.append(text[start:end.end()])
        start = end.end()
    pieces.append(text[start:])
    return [p.strip() for p in pieces if p.strip()]


def mock_analyze(paragraphs) -> dict:
    """Fake but well-formed result: first sentence of each paragraph, cycling roles."""
    highlights = []
    for i, p in enumerate(paragraphs):
        sents = _sentences(p.text)
        if sents:
            highlights.append(
                {"paragraph_id": p.id, "text": sents[0], "role": ROLES[i % len(ROLES)]}
            )
    return {"highlights": highlights}


def mock_simplify(sentence: str) -> dict:
    words = sentence.split()
    return {"core": words[:2] + words[-2:] if len(words) > 4 else words}


# --- mock /study -------------------------------------------------------------
# Built from "key terms": the most repeated longer words of a paragraph. Single
# words only, so the fake questions never copy whole sentences of the article.

_WORD = re.compile(r"[^\W\d_]{4,}")  # letters only, at least 4 of them
_STOPWORDS = {
    "that", "this", "with", "from", "have", "were", "they", "their", "there", "which",
    "what", "when", "where", "while", "would", "could", "should", "about", "after",
    "before", "also", "than", "then", "them", "these", "those", "into", "more", "most",
    "some", "such", "only", "other", "over", "very", "been", "being", "will", "your",
    "said", "says", "many", "much", "each", "even", "just", "because", "between",
    "every", "does", "here", "make", "made", "like", "still", "through", "under", "until",
    "against", "among", "around", "during", "without", "within", "however", "although", "though",
}
# Wrong answers for a mock question when the article has too few other terms.
_FILLERS = ["the weather", "a sports result", "a cooking recipe", "a celebrity wedding"]
# Two templates, so a short article that quizzes one paragraph twice still
# gets two different questions (the server drops duplicate questions).
_QUIZ_TEMPLATES = [
    "Which idea is the part of the article starting \u201c{start}\u2026\u201d mainly about?",
    "Which of these comes up in the part of the article starting \u201c{start}\u2026\u201d?",
]
_PREQUESTION_TEMPLATES = [
    "What does the article say about \u201c{term}\u201d?",
    "Why might \u201c{term}\u201d matter here, and what does the author argue about it?",
    "How does the article explain \u201c{term}\u201d?",
]


def _key_terms(text: str) -> list[str]:
    """Non-stopwords of a paragraph: most repeated first, then longest, then first seen."""
    counts, first_seen, spelling = {}, {}, {}
    for i, match in enumerate(_WORD.finditer(text)):
        word = match.group().lower()
        if word in _STOPWORDS:
            continue
        counts[word] = counts.get(word, 0) + 1
        first_seen.setdefault(word, i)
        spelling.setdefault(word, match.group())
    ranked = sorted(counts, key=lambda w: (-counts[w], -len(w), first_seen[w]))
    return [spelling[w] for w in ranked]


def _spread(items: list, n: int) -> list:
    """n items spread evenly from the start to the end of the list (all if fewer)."""
    if len(items) <= n:
        return list(items)
    if n == 1:
        return [items[0]]
    last = len(items) - 1
    return [items[round(i * last / (n - 1))] for i in range(n)]


def mock_study(paragraphs) -> dict:
    """Fake but well-formed /study answer, the same every time for the same article.

    Like a lazy model, it always puts the right answer first: the server's
    shuffle is what moves it, so mock mode exercises that code too.
    """
    # One (paragraph, key term) pair per paragraph, each term used once.
    picks, used = [], set()
    for p in paragraphs:
        for term in _key_terms(p.text):
            if term.lower() not in used:
                used.add(term.lower())
                picks.append((p, term))
                break
    # Short articles: take a second term from the same paragraphs.
    if len(picks) < 5:
        for p in paragraphs:
            for term in _key_terms(p.text):
                if term.lower() not in used:
                    used.add(term.lower())
                    picks.append((p, term))
                    break
    order = {p.id: i for i, p in enumerate(paragraphs)}
    picks.sort(key=lambda pick: order[pick[0].id])  # questions follow the article
    all_terms = [term for _, term in picks]

    prequestions = [
        {"question": _PREQUESTION_TEMPLATES[i % 3].format(term=term), "paragraph_id": p.id}
        for i, (p, term) in enumerate(_spread(picks, 3))
    ]

    quiz = []
    for i, (p, term) in enumerate(_spread(picks, 5)):
        start = " ".join(p.text.split()[:4])
        lowered = p.text.lower()
        # Wrong answers: terms of other paragraphs that this paragraph never uses.
        wrong = [t for t in all_terms if t != term and t.lower() not in lowered]
        options = [term] + (wrong + _FILLERS)[:3]
        quiz.append({
            "question": _QUIZ_TEMPLATES[i % 2].format(start=start),
            "options": options,
            "answer": 0,
            "explanation": f"That part keeps coming back to \u201c{term}\u201d; the other options belong elsewhere or not at all.",
            "paragraph_id": p.id,
        })
    return {"prequestions": prequestions, "quiz": quiz}


# --- mock /outline -----------------------------------------------------------

# Roles for the mock sections, in a believable order: set-up, claim, support, caveat.
_MOCK_OUTLINE_ROLES = ["background", "main", "evidence", "evidence", "counter", "main"]


def mock_outline(paragraphs) -> dict:
    """Fake but well-formed /outline answer: sections of two paragraphs (the last one
    may have one), labelled with the first section paragraph's key term."""
    sections = []
    for n, i in enumerate(range(0, len(paragraphs), 2)):
        group = paragraphs[i:i + 2]
        terms = _key_terms(group[0].text)
        sections.append({
            "start_id": group[0].id,
            "end_id": group[-1].id,
            "role": _MOCK_OUTLINE_ROLES[n % len(_MOCK_OUTLINE_ROLES)],
            "label": f"About {terms[0].lower()}" if terms else f"Part {n + 1}",
        })
    return {"sections": sections}


async def analyze(paragraphs) -> dict:
    if MOCK:
        return mock_analyze(paragraphs)
    prompt = prompts.ANALYZE_PROMPT.format(
        paragraphs=prompts.format_paragraphs(paragraphs)
    )
    return await ask_json(prompt)


async def simplify(sentence: str) -> dict:
    if MOCK:
        return mock_simplify(sentence)
    return await ask_json(prompts.SIMPLIFY_PROMPT.format(sentence=sentence))


async def study(paragraphs) -> dict:
    """Pre-questions and a quiz for one article: ONE OpenAI call (or a mock answer)."""
    if MOCK:
        return mock_study(paragraphs)
    prompt = prompts.STUDY_PROMPT.format(paragraphs=prompts.format_paragraphs(paragraphs))
    return await ask_json(prompt)


async def outline(paragraphs) -> dict:
    """Sections (runs of paragraphs with a role and a label): ONE OpenAI call (or a mock)."""
    if MOCK:
        return mock_outline(paragraphs)
    prompt = prompts.OUTLINE_PROMPT.format(paragraphs=prompts.format_paragraphs(paragraphs))
    return await ask_json(prompt)
