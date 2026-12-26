"""Extraction falls back Groq model -> second Groq model -> Gemini."""
import asyncio

import httpx
import openai
import pytest

from src.core.config import Settings
from src.core.exceptions import LLMQuotaExhaustedError, ProcessingError
from src.processor.extractor import FieldExtractor

BASE_ENV = dict(
    BOT_TOKEN="x",
    TELETHON_API_ID=1,
    TELETHON_API_HASH="x",
    DEST_CHANNEL_ID_SCHOOL=-100,
    DEST_CHANNEL_ID_UNIVERSITY=-101,
    DATABASE_URL="postgresql+asyncpg://u:p@h/db",
    GROQ_API_KEY="g",
    GEMINI_API_KEY="m",
    GROQ_MODEL="big",
    GROQ_FALLBACK_MODELS="small",
    GEMINI_EXTRACT_MODELS="lite",
)
OK = '{"opportunities": [{"title": "T"}]}'


def _api_error(status):
    response = httpx.Response(status, request=httpx.Request("POST", "https://x"))
    cls = openai.RateLimitError if status == 429 else openai.InternalServerError
    return cls("err", response=response, body=None)


def _extractor(script, **overrides):
    """script maps a model to its answer: a string, or an exception to raise."""
    extractor = FieldExtractor(Settings(**{**BASE_ENV, **overrides}))
    calls = []

    async def fake(model, text):
        calls.append(model)
        answer = script[model]
        if isinstance(answer, Exception):
            raise answer
        return answer

    extractor._call_groq = extractor._call_gemini = fake
    return extractor, calls


def _run(extractor):
    return asyncio.run(extractor.extract("post"))


def test_primary_model_is_used_alone_when_it_works():
    extractor, calls = _extractor({"big": OK})
    assert _run(extractor)[0].title == "T"
    assert calls == ["big"]


def test_rate_limited_model_is_skipped_for_the_rest_of_the_run():
    extractor, calls = _extractor({"big": _api_error(429), "small": OK})
    _run(extractor)
    _run(extractor)
    assert calls == ["big", "small", "small"]


def test_gemini_is_last_and_capped_per_run():
    extractor, calls = _extractor(
        {"big": _api_error(429), "small": _api_error(429), "lite": OK},
        GEMINI_EXTRACT_MAX_PER_RUN=2,
    )
    _run(extractor)
    _run(extractor)
    with pytest.raises(LLMQuotaExhaustedError):
        _run(extractor)
    assert calls == ["big", "small", "lite", "lite"]


def test_an_overloaded_model_is_tried_again_for_the_next_post():
    extractor, calls = _extractor({"big": _api_error(503), "small": OK})
    _run(extractor)
    _run(extractor)
    assert calls == ["big", "small", "big", "small"]


def test_transient_failure_everywhere_is_retryable_not_swallowed():
    error = _api_error(503)
    extractor, _ = _extractor({"big": error, "small": error, "lite": error})
    with pytest.raises(openai.APIError):
        _run(extractor)


def test_bad_json_everywhere_is_a_processing_error():
    extractor, _ = _extractor({"big": "nope", "small": "nope", "lite": "nope"})
    with pytest.raises(ProcessingError) as e:
        _run(extractor)
    assert not isinstance(e.value, LLMQuotaExhaustedError)


def test_gemini_can_be_switched_off():
    extractor, _ = _extractor({}, GEMINI_EXTRACT_MAX_PER_RUN=0)
    assert [kind for kind, _ in extractor._providers] == ["groq", "groq"]
