"""The AI resume generator, editing and saving the resume, the Word file, and no ATS score anywhere."""
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

import app as app_module
import cv_files
import resume_builder
import seeker_store as store
from tests.control_helpers import seeker

NOTES = "Chef at Harbour Cafe in Perth, 2021 to 2024. Cooked lunch for 80 people. I know food safety. Certificate III, TAFE, 2020."
REPLY = {"headline": "Chef", "summary": "Chef with cafe experience.",
         "experience": [{"title": "Chef", "company": "Harbour Cafe", "start": "2021", "end": "2024",
                         "points": ["Cooked lunch for 80 people"]}],
         "education": [{"qualification": "Certificate III", "institution": "TAFE", "year": "2020"}],
         "skills": ["Food safety", "Sushi"], "more": [], "questions": ["Did you train anyone?"]}


@pytest.fixture
def me(monkeypatch):
    client = app_module.app.test_client()
    client.number = seeker("cook@example.test", "Zoë Cook")
    with client.session_transaction() as s:
        s.update(seeker_id=client.number, _csrf="tok")
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "tok"
    client.asked = []

    def ai(prompt, **_kw):
        client.asked.append(prompt)
        return json.dumps(client.reply), None
    client.reply = REPLY
    monkeypatch.setattr("groq_service.call_groq", ai)
    return client


def create(client, **fields):
    return client.post("/api/seeker/resume/generate", data={"target_role": "Chef", "resume_text": NOTES, **fields})


def page_data(client):
    page = client.get("/seeker/resume").get_data(as_text=True)
    return json.loads(re.search(r'id="resume-data">(.*?)</script>', page)[1])


# ----------------------------------------------------------- generator --
def test_a_resume_is_written_from_the_persons_own_words(me):
    answer = create(me).get_json()
    resume = answer["resume"]
    assert resume["name"] == "Zoë Cook" and "cook@example.test" in resume["contact"]
    assert resume["experience"][0]["company"] == "Harbour Cafe" and resume["education"][0]["year"] == "2020"
    assert resume["skills"] == ["Food safety"]                      # "Sushi" was invented
    assert answer["check"] == [] and answer["questions"] == ["Did you train anyone?"]
    assert store.get_resume(me.number) is None                      # nothing is saved before the person has read it


def test_invented_facts_are_pointed_out(me):
    me.reply = {**REPLY, "summary": "Chef with 12 years.", "experience": [{**REPLY["experience"][0], "company": "Hilton"}]}
    assert create(me).get_json()["check"] == ["Hilton", "12"]


def test_name_and_contact_details_are_not_sent_to_the_ai(me):
    store.save_profile_fields(me.number, phone="0400111222", skills=["Baking"])
    assert create(me, use_profile="1", job_ad="We need a baker.").status_code == 200
    prompt = me.asked[-1]
    assert "Baking" in prompt and "We need a baker." in prompt
    assert not any(secret in prompt for secret in ("Zoë", "cook@example.test", "0400111222"))
    create(me)
    assert "Baking" not in me.asked[-1]                             # the box was not ticked


def test_an_uploaded_resume_and_notes_are_both_used(me):
    file = (io.BytesIO("Baker at Old Mill, 2019".encode()), "old.txt")
    assert create(me, resume_file=file).status_code == 200
    assert "Old Mill" in me.asked[-1] and "Harbour Cafe" in me.asked[-1]


def test_too_little_information_and_no_ai(me, monkeypatch):
    answer = create(me, resume_text="Chef")
    assert answer.status_code == 400 and "about your work" in answer.get_json()["error"] and not me.asked
    assert create(me, resume_file=(io.BytesIO(b"\x00\x01"), "x.exe")).status_code == 400
    monkeypatch.setattr("groq_service.call_groq", lambda *a, **k: (None, "busy"))
    answer = create(me)
    assert answer.status_code == 503 and "one minute" in answer.get_json()["error"]


# ------------------------------------------------------- edit and save --
def test_the_edited_resume_is_saved_encrypted_and_shown_again(me, fake_db):
    resume = {**create(me).get_json()["resume"], "summary": "My own words."}
    form = {"csrf_token": "tok", "template": "classic", "target_role": "Chef", "content": json.dumps(resume)}
    assert "Resume saved" in me.post("/seeker/resume", data=form, follow_redirects=True).get_data(as_text=True)
    assert page_data(me)["shown"] == resume and page_data(me)["edited"] is True
    raw = next(r for r in fake_db.rows["seeker_resumes"] if r["seeker_id"] == me.number)
    assert "Harbour" not in raw["content"] and store.get_resume(me.number)["summary"] == "My own words."
    me.post("/seeker/resume", data={**form, "content": ""})          # "Start again from my profile"
    assert page_data(me)["edited"] is False and page_data(me)["shown"]["experience"] == []


def test_the_person_is_told_when_the_column_is_missing(me, fake_db):
    fake_db.missing_columns.add(("seeker_resumes", "content"))
    form = {"csrf_token": "tok", "template": "modern", "target_role": "Chef", "content": json.dumps({"summary": "Kept text"})}
    assert "could not be saved" in me.post("/seeker/resume", data=form, follow_redirects=True).get_data(as_text=True)
    assert store.get_resume(me.number)["summary"] == "Kept text"


def test_reset_clears_everything(me):
    store.save_resume(me.number, "classic", "Text", "Chef", {"summary": "Text"})
    assert me.post("/api/seeker/resume/reset").get_json()["ok"] is True
    saved = store.get_resume(me.number)
    assert (saved["summary"], saved["content"], saved["template"]) == ("", "", "modern")


@pytest.mark.parametrize("raw", ["", "x", "[]", "5", [], None, {}, {"experience": "x"}, {"experience": [1, None, {}]},
                                 {"skills": [None, {}, ""]}, {"more": [{"heading": "Only a heading"}]}])
def test_useless_input_is_no_resume(raw):
    assert resume_builder.clean(raw) is None


def test_sizes_are_limited():
    big = resume_builder.clean({"summary": "x" * 9999, "skills": ["s"] * 999, "unknown": 1,
                                "experience": [{"title": "t", "points": ["p"] * 99}] * 99})
    assert len(big["summary"]) == 600 and len(big["skills"]) == 30 and "unknown" not in big
    assert len(big["experience"]) == 12 and len(big["experience"][0]["points"]) == 10


# ---------------------------------------------------------------- Word --
def test_word_file(me):
    resume = {**REPLY, "name": "Zoë <Cook> & Co\x0b", "contact": "a@b.test"}
    answer = me.post("/api/seeker/resume/word", json={"resume": resume, "template": "classic"})
    assert answer.status_code == 200 and "Resume.docx" in answer.headers["Content-Disposition"]
    kind, text = cv_files.extract_text(answer.data, "Resume.docx")   # the app can read its own file again
    assert kind == "docx" and all(x in text for x in ("Zoë <Cook> & Co", "Harbour Cafe", "Cooked lunch", "Certificate III"))
    assert "Georgia" in zipfile.ZipFile(io.BytesIO(answer.data)).read("word/styles.xml").decode()
    assert me.post("/api/seeker/resume/word", json={"resume": {}}).status_code == 400


# ----------------------------------------------------------------- ATS --
def test_ats_is_gone(me):
    assert not re.search(r"\bATS\b|Score", me.get("/seeker/resume").get_data(as_text=True))
    assert me.post("/api/seeker/resume/optimize-ats", json={}).status_code == 404
    root = Path(app_module.__file__).parent
    for file in [*root.glob("*.py"), *root.glob("templates/**/*.html"), *root.glob("static/js/*.js")]:
        assert not re.search(r"\bATS\b|ats_score|applicant tracking software", file.read_text(encoding="utf-8")), file.name


def test_guests_and_employers_cannot_use_it():
    guest = app_module.app.test_client()
    with guest.session_transaction() as s:
        s["_csrf"] = "tok"
    for path in ("generate", "word", "analyze"):
        assert guest.post(f"/api/seeker/resume/{path}", json={}, headers={"X-CSRF-Token": "tok"}).status_code in (401, 403)


def test_printing():
    """The PDF has no empty pages, and pages without a resume (such as invoices) are not printed blank."""
    css = (Path(app_module.__file__).parent / "static/css/custom.css").read_text(encoding="utf-8")
    assert "body:has(#resume-sheet) *:not(:has(#resume-sheet))" in css and "visibility: hidden !important" not in css
