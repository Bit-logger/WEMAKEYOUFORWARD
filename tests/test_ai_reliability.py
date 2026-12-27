"""The AI must survive Groq's limits: another model, a short wait, and an honest message."""
import json

import httpx
import pytest

import groq_service as ai

OK = '{"summary": "Chef.", "skills": ["cooking"]}'


@pytest.fixture
def groq(monkeypatch):
    """groq.plan: what Groq answers, in order: (status, text, headers). groq.sent: the requests."""
    class Fake:
        plan, sent, slept = [], [], []
    Fake.plan, Fake.sent, Fake.slept = [], [], []

    def post(self, url, headers=None, json=None, timeout=None):
        Fake.sent.append(json)
        status, text, extra = Fake.plan.pop(0) if len(Fake.plan) > 1 else Fake.plan[0]
        if status == "down":
            raise httpx.ConnectError("no connection")
        return httpx.Response(status, json={"choices": [{"message": {"content": text}}]}, headers=extra)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(httpx.Client, "post", post)
    monkeypatch.setattr(ai.time, "sleep", Fake.slept.append)
    return Fake


def models(fake):
    return [r["model"] for r in fake.sent]


def test_a_busy_model_is_replaced_by_the_next(groq):
    groq.plan = [(429, "", {"retry-after": "20"}), (200, "Hello", {})]
    assert ai.call_groq("hi") == ("Hello", None)
    assert models(groq) == list(ai.MODELS)[:2] and groq.slept == []


def test_when_all_are_busy_it_waits_as_long_as_groq_asks(groq):
    groq.plan = [(429, "", {"retry-after": "4"}), (429, "", {"retry-after": "2"}), (429, "", {"retry-after": "5"}),
                 (200, "Hello", {})]
    assert ai.call_groq("hi") == ("Hello", None) and groq.slept == [2.0]


def test_a_long_wait_gives_an_honest_message(groq):
    groq.plan = [(429, "", {"retry-after": "50"})]
    assert ai.call_groq("hi") == (None, ai.BUSY) and groq.slept == [] and len(groq.sent) == 3
    with pytest.raises(ai.AIUnavailable, match="one minute"):
        ai.write_resume("Chef, Example Cafe")
    with pytest.raises(ai.AIUnavailable, match="one minute"):
        ai.ask_interview_ai("Chef", "Why me?")


def test_an_empty_or_broken_answer_is_tried_again(groq):
    groq.plan = [(200, "", {}), (200, "{broken", {}), (200, OK, {})]
    text, err = ai.call_groq("hi", json_mode=True)
    assert json.loads(text)["summary"] == "Chef." and err is None and len(groq.sent) == 3


def test_a_refused_key_stops_at_once(groq):
    groq.plan = [(401, "", {})]
    text, err = ai.call_groq("hi")
    assert text is None and err != ai.BUSY and len(groq.sent) == 1


def test_no_connection_ends_with_a_message(groq):
    groq.plan = [("down", "", {})]
    with pytest.raises(ai.AIUnavailable, match="not available"):
        ai.ask_interview_ai("Chef", "Why me?")
    assert len(groq.sent) == 6


def test_a_request_that_is_too_big_is_not_repeated(groq):
    groq.plan = [(413, "", {})]
    assert ai.call_groq("hi") == (None, ai.BUSY) and len(groq.sent) == 3 and groq.slept == []


def test_no_more_tokens_are_asked_than_needed(groq):
    groq.plan = [(200, OK, {})]
    ai.write_resume("Chef, Example Cafe")
    ai.write_resume("x" * 20000)
    ai.generate_interview_roadmap("Chef", target_days=30)
    small, large, plan = (r["max_completion_tokens"] for r in groq.sent[:3])
    assert small < 1600 and large == 5000 and plan <= 7000
    assert all(r["reasoning_effort"] in ("low", "none") for r in groq.sent)


def test_the_day_number_is_not_shown_twice():
    clean = lambda title: ai._clean_day({"title": title, "handwritten_note": "x"})["title"]  # noqa: E731
    assert [clean(t) for t in ("Day 1: API Design", "Day 12 - STAR", "Daylight work", "Day 3", "")] == \
        ["API Design", "STAR", "Daylight work", "Practice", "Practice"]
