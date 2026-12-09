# iter441: one email, two organisations, two different people.
import asyncio
import sys
import uuid
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import hash_password, raw_db  # noqa: E402
from models import UserLogin  # noqa: E402
from org_context import org_bypass  # noqa: E402
from routers import auth as auth_router  # noqa: E402

TAG = uuid.uuid4().hex[:6]
EMAIL = f"shared{TAG}@two-orgs.test"
PASSWORD = "Shared@12345"
OTHER_PASSWORD = "Different@12345"
ORG_A = f"org_a_{TAG}"
ORG_B = f"org_b_{TAG}"


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class _Req:
    client = type("c", (), {"host": "10.0.0.9"})()
    headers = {}


@pytest.fixture
def two_orgs():
    with org_bypass():
        _run(raw_db.organizations.insert_many([
            {"id": ORG_A, "name": f"Alpha {TAG}", "slug": f"alpha{TAG}", "status": "active"},
            {"id": ORG_B, "name": f"Beta {TAG}", "slug": f"beta{TAG}", "status": "active"},
        ]))
        _run(raw_db.users.insert_many([
            {"id": f"usr_a_{TAG}", "name": "Alpha Grace", "email": EMAIL, "role": "Manager",
             "status": "active", "organization_id": ORG_A, "password_hash": hash_password(PASSWORD)},
            {"id": f"usr_b_{TAG}", "name": "Beta Grace", "email": EMAIL, "role": "Staff",
             "status": "active", "organization_id": ORG_B, "password_hash": hash_password(OTHER_PASSWORD)},
        ]))
    yield
    with org_bypass():
        _run(raw_db.organizations.delete_many({"id": {"$in": [ORG_A, ORG_B]}}))
        _run(raw_db.users.delete_many({"email": EMAIL}))


def _login(**kw):
    with patch.object(auth_router, "create_token_with_session", AsyncMock(return_value="tok")), \
         patch.object(auth_router, "get_access_settings", AsyncMock(return_value={})):
        return _run(auth_router.login(UserLogin(identifier=EMAIL, password=kw.pop("password", PASSWORD), **kw), _Req()))


def test_each_password_opens_its_own_organisation(two_orgs):
    a = _login(password=PASSWORD)
    assert a["user"]["organization_id"] == ORG_A
    assert a["user"]["name"] == "Alpha Grace"

    b = _login(password=OTHER_PASSWORD)
    assert b["user"]["organization_id"] == ORG_B, "the other person must not land in Alpha"
    assert b["user"]["name"] == "Beta Grace"


def test_the_same_password_in_both_asks_which_organisation(two_orgs):
    with org_bypass():
        _run(raw_db.users.update_one({"id": f"usr_b_{TAG}"},
                                     {"$set": {"password_hash": hash_password(PASSWORD)}}))
    out = _login(password=PASSWORD)
    assert out.get("requires_org_selection") is True
    assert out.get("reauth_required") is True, "no session may be handed out before they choose"
    assert "token" not in out
    names = sorted(o["name"] for o in out["organizations"])
    assert names == [f"Alpha {TAG}", f"Beta {TAG}"]


def test_naming_the_organisation_signs_into_that_one(two_orgs):
    with org_bypass():
        _run(raw_db.users.update_one({"id": f"usr_b_{TAG}"},
                                     {"$set": {"password_hash": hash_password(PASSWORD)}}))
    by_id = _login(password=PASSWORD, organization=ORG_B)
    assert by_id["user"]["organization_id"] == ORG_B

    by_slug = _login(password=PASSWORD, organization=f"alpha{TAG}")
    assert by_slug["user"]["organization_id"] == ORG_A


def test_the_wrong_password_for_the_named_organisation_is_refused(two_orgs):
    with pytest.raises(Exception) as err:
        _login(password=OTHER_PASSWORD, organization=ORG_A)
    assert "do not open that organisation" in str(err.value)


def test_an_unknown_organisation_is_not_a_way_in(two_orgs):
    with pytest.raises(Exception) as err:
        _login(password=PASSWORD, organization="no-such-org")
    assert "No such organisation" in str(err.value)
