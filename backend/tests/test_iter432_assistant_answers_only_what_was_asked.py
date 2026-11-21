# iter432: the assistant stops volunteering things nobody asked for.
#
# Before this, every reply was built on the whole organisation — a live summary,
# every loosely matching document and a pile of records — so it padded answers
# with files and figures that had nothing to do with the question.
import asyncio
import io
import sys
import uuid

import pytest
from starlette.datastructures import Headers, UploadFile

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers import org_documents as od  # noqa: E402
from routers import ai_knowledge as kb  # noqa: E402
from routers import chat as chat_router  # noqa: E402

GLOBAL_ORG = "c1f75976-4d8c-4958-8703-ff2ff0b3f7cf"
TAG = uuid.uuid4().hex[:6]
CAMPUS = f"loc_v_{TAG}"
MANAGER = {"id": f"usr_m_{TAG}", "role": "Manager", "name": "Peter", "email": f"pe{TAG}@t.org",
           "organization_id": GLOBAL_ORG, "location_id": CAMPUS}
ADMIN = {"id": f"usr_a_{TAG}", "role": "system_admin", "name": "Root", "email": f"ro{TAG}@t.org",
         "organization_id": GLOBAL_ORG, "location_id": CAMPUS}


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


def _upload(data: bytes, name: str, mime: str):
    return UploadFile(filename=name, file=io.BytesIO(data), headers=Headers({"content-type": mime}))


@pytest.fixture
def filed(monkeypatch):
    async def _no_model(path, mime, extracted):
        return {}
    monkeypatch.setattr(od, "_read_with_model", _no_model)
    set_current_org(GLOBAL_ORG)
    docs = {}
    for title, dtype, body in [
        ("ZV Vehicle insurance certificate", "certificate",
         b"Insurer Jubilee. Policy JB-55. Covers the staff vehicle until 2027-01-15."),
        ("ZV Staff handbook", "policy",
         b"Working hours, leave, and the vehicle use rules for staff."),
    ]:
        docs[title] = _run(od.upload_document(file=_upload(body, "f.txt", "text/plain"), title=title,
                                             doc_type=dtype, min_level=5, expires_on=None, notes=None,
                                             current_user=MANAGER))
    yield docs
    with org_bypass():
        _run(raw_db.org_documents.delete_many({"uploaded_by": MANAGER["id"]}))


# ------------------------------------------------- what gets pulled in at all
def test_the_live_summary_is_only_for_questions_about_how_things_are_going(filed):
    assert kb.wants_app_overview("how many members do we have?") is True
    assert kb.wants_app_overview("what is today's attendance?") is True
    assert kb.wants_app_overview("when does our vehicle insurance expire?") is False
    assert kb.wants_app_overview("how do I add a new member?") is False


def test_a_glancing_word_no_longer_drags_a_document_in(filed):
    # "vehicle" appears in the handbook's body too — one brush is not a match.
    hits = _run(kb.search_documents(MANAGER, "when does our ZV vehicle insurance expire?"))
    titles = [h["title"] for h in hits]
    assert "ZV Vehicle insurance certificate" in titles
    assert "ZV Staff handbook" not in titles, "an unrelated document was attached to the answer"


def test_a_question_naming_nothing_specific_searches_nothing(filed):
    assert _run(kb.search_app_records(ADMIN, "can you help me?")) == []
    assert _run(kb.search_app_records(ADMIN, "is it on?")) == []


def test_a_question_naming_something_still_finds_it(filed):
    with org_bypass():
        _run(raw_db.events.insert_one({"id": f"evt_{TAG}", "title": "ZV Harvest festival", "date": "2026-09-01",
                                       "location": "Main hall", "location_id": CAMPUS,
                                       "organization_id": GLOBAL_ORG}))
    try:
        rows = _run(kb.search_app_records(ADMIN, "tell me about the ZV Harvest festival"))
        assert any("ZV Harvest festival" in r for r in rows)
    finally:
        with org_bypass():
            _run(raw_db.events.delete_many({"id": f"evt_{TAG}"}))


# ------------------------------------------------- what reaches the model
def _capture_brief(message, user, monkeypatch):
    """Run a chat turn and hand back the brief the model was actually given."""
    seen = {}
    from emergentintegrations.llm.chat import LlmChat
    real_init = LlmChat.__init__

    def init(self, *a, **k):
        seen.setdefault("system", k.get("system_message", ""))
        return real_init(self, *a, **k)

    async def reply(self, msg):
        return "ok"

    monkeypatch.setattr(LlmChat, "__init__", init)
    monkeypatch.setattr(LlmChat, "send_message", reply)
    set_current_org(GLOBAL_ORG)
    _run(chat_router.ai_chat_assistant({"message": message}, user))
    return seen.get("system", "")


def test_a_plain_question_carries_no_organisation_data(filed, monkeypatch):
    brief = _capture_brief("how do I add a new member?", MANAGER, monkeypatch)
    assert "Nothing in this organisation's records matches" in brief
    assert "LIVE APP SUMMARY" not in brief, "it loaded the whole place for a how-to question"
    assert "ZV Staff handbook" not in brief


def test_a_document_question_carries_that_document_and_no_summary(filed, monkeypatch):
    brief = _capture_brief("when does our ZV vehicle insurance expire?", MANAGER, monkeypatch)
    assert "ZV Vehicle insurance certificate" in brief
    assert "LIVE APP SUMMARY" not in brief


def test_an_overview_question_does_bring_the_summary(filed, monkeypatch):
    brief = _capture_brief("how many members do we have?", ADMIN, monkeypatch)
    assert "LIVE APP SUMMARY" in brief


def test_the_assistant_is_told_to_answer_only_what_was_asked(filed, monkeypatch):
    brief = _capture_brief("hello", MANAGER, monkeypatch)
    assert "Answer only what was asked" in brief
    assert "Never invent a date" in brief
    assert "say so in one sentence" in brief
