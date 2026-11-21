# iter431: sign-in survives a duplicate account in the destination organisation.
#
# On the deployed box every login died with
#   503 ... E11000 duplicate key ... users index: org_email_unique
# because the account's organisation had vanished and re-attaching it collided
# with another row holding the same address.
import asyncio
import sys
import uuid

import pytest

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers import auth  # noqa: E402

TAG = uuid.uuid4().hex[:6]
EMAIL = f"twin{TAG}@zq.org"
HOME_ORG = f"org_live_{TAG}"
GONE_ORG = f"org_gone_{TAG}"


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


@pytest.fixture
def twins():
    """Two accounts, same address: one in the live org, one pointing nowhere."""
    async def _mk():
        with org_bypass():
            await raw_db.organizations.insert_one({
                "id": HOME_ORG, "name": "ZQ Live Org", "status": "active", "is_default": False})
            await raw_db.users.insert_many([
                {"id": f"usr_in_{TAG}", "email": EMAIL, "name": "ZQ Twin In", "role": "Staff",
                 "organization_id": HOME_ORG, "status": "active", "password_hash": "x"},
                {"id": f"usr_out_{TAG}", "email": EMAIL, "name": "ZQ Twin Out", "role": "Staff",
                 "organization_id": GONE_ORG, "status": "active", "password_hash": "x"},
            ])
    _run(_mk())
    set_current_org(HOME_ORG)
    yield

    async def _rm():
        with org_bypass():
            await raw_db.users.delete_many({"email": EMAIL})
            await raw_db.organizations.delete_many({"id": {"$in": [HOME_ORG, GONE_ORG]}})
    _run(_rm())


def test_attaching_over_a_twin_does_not_break_the_login(twins):
    stray = _run(raw_db.users.find_one({"id": f"usr_out_{TAG}"}, {"_id": 0}))
    # This is the exact move that raised E11000 and turned every sign-in into a 503.
    _run(auth._attach_user_to_org(stray, HOME_ORG, "test"))
    with org_bypass():
        after = _run(raw_db.users.find_one({"id": f"usr_out_{TAG}"}, {"_id": 0}))
        twin = _run(raw_db.users.find_one({"id": f"usr_in_{TAG}"}, {"_id": 0}))
    # The clash is left alone, and the session is pointed at the right org.
    assert after["organization_id"] == GONE_ORG, "it moved the row anyway and will clash again"
    assert after["active_organization_id"] == HOME_ORG
    assert twin["organization_id"] == HOME_ORG, "the existing account was disturbed"


def test_a_clean_attach_still_moves_the_account(twins):
    lonely_id = f"usr_solo_{TAG}"
    with org_bypass():
        _run(raw_db.users.insert_one({
            "id": lonely_id, "email": f"solo{TAG}@zq.org", "name": "ZQ Solo", "role": "Staff",
            "organization_id": GONE_ORG, "status": "active", "password_hash": "x"}))
    try:
        _run(auth._attach_user_to_org({"id": lonely_id, "email": f"solo{TAG}@zq.org"}, HOME_ORG, "test"))
        with org_bypass():
            moved = _run(raw_db.users.find_one({"id": lonely_id}, {"_id": 0}))
        assert moved["organization_id"] == HOME_ORG
    finally:
        with org_bypass():
            _run(raw_db.users.delete_many({"id": lonely_id}))


def test_the_duplicate_index_is_still_doing_its_job(twins):
    """The guard must not be a licence to create duplicates elsewhere."""
    from pymongo.errors import DuplicateKeyError
    with org_bypass():
        with pytest.raises(DuplicateKeyError):
            _run(raw_db.users.insert_one({
                "id": f"usr_third_{TAG}", "email": EMAIL, "name": "ZQ Third",
                "organization_id": HOME_ORG, "status": "active", "password_hash": "x"}))
