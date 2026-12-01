# iter437: restoring a backup twice must not leave two of everything.
import asyncio
import io
import json
import sys
import tarfile
import uuid
from unittest.mock import patch

import pytest

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers import backup as backup_router  # noqa: E402

GLOBAL_ORG = f"org_zt_{uuid.uuid4().hex[:8]}"   # throwaway: repair_duplicates really deletes
TAG = uuid.uuid4().hex[:6]
ADMIN = {"id": f"usr_bk_{TAG}", "role": "system_admin", "name": "Root",
         "email": f"bk{TAG}@t.org", "organization_id": GLOBAL_ORG}
PASSWORD = "Restore@123"


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


def _archive(rows: dict) -> bytes:
    """A minimal archive: {collection: [docs]}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def _add(name: str, payload: bytes):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))

        _add("manifest.json", json.dumps({"version": backup_router.BACKUP_VERSION,
                                          "organization_id": "some-other-deployment"}).encode())
        for cname, docs in rows.items():
            body = "\n".join(json.dumps(d) for d in docs).encode()
            _add(f"collections/{cname}.jsonl", body)
    return buf.getvalue()


class _Upload:
    def __init__(self, data: bytes):
        self._data = data
        self.filename = "backup.tar.gz"

    async def read(self):
        return self._data


@pytest.fixture
def admin():
    with org_bypass():
        _run(raw_db.users.insert_one({**ADMIN, "password_hash": "x"}))
    set_current_org(GLOBAL_ORG)
    with patch("routers.backup.verify_password", lambda p, h: p == PASSWORD), \
         patch("routers.backup._snapshot_for_rollback", _noop_snapshot):
        yield
    with org_bypass():
        _run(raw_db.users.delete_many({"id": ADMIN["id"]}))
        _run(raw_db.global_settings.delete_many({"_key": f"zt{TAG}"}))
        _run(raw_db.hr_settings.delete_many({"location_id": f"loc_zt_{TAG}"}))
        _run(raw_db.products.delete_many({"id": f"prod_zt_{TAG}"}))
        _run(raw_db.counters.delete_many({"name": f"zt{TAG}"}))


async def _noop_snapshot(*a, **k):
    return None


def _restore(payload: bytes, mode: str = "merge"):
    return _run(backup_router.import_backup(
        file=_Upload(payload), mode=mode, admin_password=PASSWORD,
        include_audit=False, dry_run=False, current_user=ADMIN))


def test_restoring_the_same_archive_twice_leaves_one_of_everything(admin):
    payload = _archive({
        "products": [{"id": f"prod_zt_{TAG}", "name": "ZT Hoe", "price": 15000}],
        "global_settings": [{"_key": f"zt{TAG}", "app_name": "58:12", "currency": "UGX"}],
        "hr_settings": [{"location_id": f"loc_zt_{TAG}", "pay_day": 28, "currency": "UGX"}],
    })
    first = _restore(payload)
    assert first["collections"]["global_settings"]["inserted"] == 1

    second = _restore(payload)
    assert second["collections"]["global_settings"]["updated"] == 1, "the second pass must overwrite"
    assert second["collections"]["hr_settings"]["updated"] == 1
    assert second["collections"]["products"]["updated"] == 1

    with org_bypass():
        assert _run(raw_db.global_settings.count_documents({"_key": f"zt{TAG}"})) == 1
        assert _run(raw_db.hr_settings.count_documents({"location_id": f"loc_zt_{TAG}"})) == 1
        assert _run(raw_db.products.count_documents({"id": f"prod_zt_{TAG}"})) == 1


def test_a_settings_row_restored_again_carries_the_newer_values(admin):
    _restore(_archive({"hr_settings": [{"location_id": f"loc_zt_{TAG}", "pay_day": 28}]}))
    _restore(_archive({"hr_settings": [{"location_id": f"loc_zt_{TAG}", "pay_day": 5}]}))
    with org_bypass():
        rows = _run(raw_db.hr_settings.find({"location_id": f"loc_zt_{TAG}"}, {"_id": 0}).to_list(5))
    assert len(rows) == 1 and rows[0]["pay_day"] == 5


def test_receipt_counters_are_never_restored_over_the_live_ones(admin):
    with org_bypass():
        _run(raw_db.counters.insert_one({"name": f"zt{TAG}", "seq": 400,
                                         "organization_id": GLOBAL_ORG}))
    report = _restore(_archive({"counters": [{"name": f"zt{TAG}", "seq": 7}]}))
    assert "counters" in report["collections"]
    assert report["collections"]["counters"].get("skipped"), "counters must be left alone"
    with org_bypass():
        live = _run(raw_db.counters.find_one({"name": f"zt{TAG}"}, {"_id": 0}))
    assert live["seq"] == 400, "restoring an old count would reissue receipt numbers"


def test_session_and_rate_limit_rows_never_travel(admin):
    names = _run(backup_router._backup_collection_names())
    for junk in ("sessions", "login_attempts", "password_resets", "webauthn_challenges",
                 "translation_cache", "cron_runs", "counters"):
        assert junk in backup_router._NEVER_BACKUP, f"{junk} should not be in an archive"
        assert junk not in names


# ---- repairing a server that already doubled up --------------------------

def test_repair_keeps_the_newest_copy_and_reports_before_touching_anything(admin):
    with org_bypass():
        _run(raw_db.hr_settings.insert_many([
            {"location_id": f"loc_zt_{TAG}", "pay_day": 1, "updated_at": "2026-01-01T00:00:00",
             "organization_id": GLOBAL_ORG},
            {"location_id": f"loc_zt_{TAG}", "pay_day": 2, "updated_at": "2026-05-01T00:00:00",
             "organization_id": GLOBAL_ORG},
            {"location_id": f"loc_zt_{TAG}", "pay_day": 3, "updated_at": "2026-09-01T00:00:00",
             "organization_id": GLOBAL_ORG},
        ]))
    checked = _run(backup_router.repair_duplicates(dry_run=True, admin_password=PASSWORD,
                                                   current_user=ADMIN))
    assert checked["collections"]["hr_settings"]["extra_copies"] >= 2
    with org_bypass():
        assert _run(raw_db.hr_settings.count_documents({"location_id": f"loc_zt_{TAG}"})) == 3, \
            "a check must not delete anything"

    done = _run(backup_router.repair_duplicates(dry_run=False, admin_password=PASSWORD,
                                                current_user=ADMIN))
    assert done["removed"] >= 2
    with org_bypass():
        left = _run(raw_db.hr_settings.find({"location_id": f"loc_zt_{TAG}"}, {"_id": 0}).to_list(5))
    assert len(left) == 1 and left[0]["pay_day"] == 3, "the newest settings must survive"


def test_repair_needs_the_admin_password(admin):
    with pytest.raises(Exception) as err:
        _run(backup_router.repair_duplicates(dry_run=True, admin_password="wrong",
                                             current_user=ADMIN))
    assert "password" in str(err.value).lower()
