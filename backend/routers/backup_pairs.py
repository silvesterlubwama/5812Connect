"""Two deployments keeping each other's backups.

A pair is a one-line arrangement: each side knows the other's address and they
share one token. Once a day each sends the other a full archive — records and
uploaded files, the same tarball the Backup page produces. The receiving side
just holds the copies. If a box dies, the administrator restores the newest copy
on the partner and reroutes traffic there; nothing has to be running in step.

Deliberately simple: no streaming replication, no clustering, no shared mongo.
Two unrelated environments can pair — a VPS and an office appliance — because
all that crosses is an HTTPS POST with a file on it.
"""
import os
import secrets
import tempfile
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Header, BackgroundTasks

from deps import raw_db, require_admin, logger, _audit
from org_context import org_bypass

from .backup import _stream_tarball, _org_of, BACKUP_VERSION

router = APIRouter(prefix="/api/admin/backup-pairs", tags=["backup"])

# Archives are held on the partner's own disk on purpose: the whole point of a
# pair is that each side keeps a copy independently of the other's storage. This
# is the same persistent backups volume the Backup page already writes to
# (appliance mounts ./data/backups), not ephemeral pod storage.
GRIDFS_BUCKET = "backup_pair_archives"
MAX_ARCHIVE_BYTES = 4 * 1024 * 1024 * 1024      # 4GB — a very large organisation
KEEP_PER_PAIR = 7


def _bucket():
    from motor.motor_asyncio import AsyncIOMotorGridFSBucket
    return AsyncIOMotorGridFSBucket(raw_db, bucket_name=GRIDFS_BUCKET)


async def _hold_archive(file: UploadFile, name: str) -> tuple:
    """Stream the partner's archive straight into GridFS, bounded.

    Nothing touches the pod's own disk: a held copy has to outlive the container
    it landed in, and the partner may be the only side still running.
    """
    stream = _bucket().open_upload_stream(name, metadata={"content_type": "application/gzip"})
    written, first = 0, b""
    try:
        while chunk := await file.read(1024 * 1024):
            if not first:
                first = chunk[:2]
                if first != b"\x1f\x8b":
                    raise HTTPException(status_code=400, detail="That file isn't a backup archive")
            written += len(chunk)
            if written > MAX_ARCHIVE_BYTES:
                raise HTTPException(status_code=413, detail="That archive is larger than this server accepts")
            await stream.write(chunk)
    except Exception:
        await stream.abort()
        raise
    await stream.close()
    return written, str(stream._id)


def _public(pair: dict) -> dict:
    """Never hand the token back out once it has been issued."""
    return {k: v for k, v in pair.items() if k != "token"}


@router.post("")
async def create_pair(data: dict, current_user: dict = Depends(require_admin)):
    """Pair this deployment with another.

    Body: { partner_url, label?, token? }
    The token is returned ONCE — paste it into the same screen on the partner so
    both sides share one secret. Supply `token` when setting up the second side.
    """
    partner = (data.get("partner_url") or "").strip().rstrip("/")
    if not partner.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Give the partner's full address, starting with https://")
    token = (data.get("token") or "").strip() or secrets.token_urlsafe(32)
    if len(token) < 20:
        raise HTTPException(status_code=400, detail="That token is too short to be safe — leave it blank and I'll make one")
    org_id = _org_of(current_user)
    pair = {
        "id": f"pair_{uuid.uuid4().hex[:10]}",
        "organization_id": org_id,
        "label": (data.get("label") or partner.split("//", 1)[-1])[:80],
        "partner_url": partner,
        "token": token,
        "enabled": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by_name": current_user.get("name", ""),
        "last_push_at": None,
        "last_push_bytes": 0,
        "last_push_error": "",
        "last_receive_at": None,
    }
    with org_bypass():
        await raw_db.backup_pairs.insert_one(dict(pair))
    await _audit(current_user["id"], "create", "backup_pair", pair["id"], {"partner": partner})
    out = _public(pair)
    out["token"] = token          # shown once, at creation
    out["next_step"] = ("Open the same screen on the partner, add this deployment's address and paste this "
                        "token. Then both sides hold each other's nightly copy.")
    return out


@router.get("")
async def list_pairs(current_user: dict = Depends(require_admin)):
    org_id = _org_of(current_user)
    with org_bypass():
        pairs = await raw_db.backup_pairs.find({"organization_id": org_id}, {"_id": 0}).to_list(20)
    return [_public(p) for p in pairs]


@router.delete("/{pair_id}")
async def remove_pair(pair_id: str, current_user: dict = Depends(require_admin)):
    org_id = _org_of(current_user)
    with org_bypass():
        res = await raw_db.backup_pairs.delete_one({"id": pair_id, "organization_id": org_id})
    if not res.deleted_count:
        raise HTTPException(status_code=404, detail="That pairing doesn't exist")
    await _audit(current_user["id"], "delete", "backup_pair", pair_id, {})
    return {"unpaired": True}


async def _write_archive(org_id: str, current_user: dict) -> str:
    """Build the archive on disk — never in memory; these run to gigabytes."""
    fd, path = tempfile.mkstemp(prefix="pairbackup-", suffix=".tar.gz")
    with os.fdopen(fd, "wb") as fh:
        async for chunk in _stream_tarball(org_id, False, current_user, include_files=True):
            fh.write(chunk)
    return path


async def push_to_partner(pair: dict, current_user: dict) -> dict:
    """Send one full copy to the partner and record how it went."""
    import httpx
    org_id = pair["organization_id"]
    path = await _write_archive(org_id, current_user)
    size = os.path.getsize(path)
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        with open(path, "rb") as fh:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=1800, write=1800)) as client:
                r = await client.post(
                    f"{pair['partner_url']}/api/admin/backup-pairs/receive",
                    headers={"X-Pair-Token": pair["token"]},
                    data={"label": pair.get("label") or "partner", "organization_id": org_id,
                          "backup_version": str(BACKUP_VERSION)},
                    files={"file": (f"{org_id}-{stamp[:19]}.tar.gz", fh, "application/gzip")},
                )
        r.raise_for_status()
        with org_bypass():
            await raw_db.backup_pairs.update_one({"id": pair["id"]}, {"$set": {
                "last_push_at": stamp, "last_push_bytes": size, "last_push_error": ""}})
        logger.info("Backup pair %s: sent %s bytes to %s", pair["id"], size, pair["partner_url"])
        return {"sent": True, "bytes": size}
    except Exception as e:
        with org_bypass():
            await raw_db.backup_pairs.update_one({"id": pair["id"]}, {"$set": {
                "last_push_at": stamp, "last_push_error": str(e)[:300]}})
        logger.error("Backup pair %s failed: %s", pair["id"], e)
        return {"sent": False, "error": str(e)[:300]}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


@router.post("/{pair_id}/push-now")
async def push_now(pair_id: str, background: BackgroundTasks, current_user: dict = Depends(require_admin)):
    """Send a copy immediately — used to prove a new pairing works."""
    org_id = _org_of(current_user)
    with org_bypass():
        pair = await raw_db.backup_pairs.find_one({"id": pair_id, "organization_id": org_id}, {"_id": 0})
    if not pair:
        raise HTTPException(status_code=404, detail="That pairing doesn't exist")
    background.add_task(push_to_partner, pair, current_user)
    return {"started": True, "message": f"Sending a copy to {pair['label']} now — refresh in a minute to see the result"}


@router.post("/receive")
async def receive_backup(
    file: UploadFile = File(...),
    label: str = Form("partner"),
    organization_id: str = Form(""),
    backup_version: str = Form(""),
    x_pair_token: Optional[str] = Header(None),
):
    """Take a partner's copy and hold it. Authenticated by the shared token only.

    No session is involved: the other deployment is a machine, and it may be the
    only thing still running.
    """
    if not x_pair_token:
        raise HTTPException(status_code=401, detail="Missing pairing token")
    import hmac
    with org_bypass():
        pairs = await raw_db.backup_pairs.find({"enabled": True}, {"_id": 0}).to_list(50)
    pair = next((p for p in pairs if hmac.compare_digest(p.get("token", ""), x_pair_token)), None)
    if not pair:
        raise HTTPException(status_code=403, detail="That pairing token isn't recognised here")

    safe = "".join(c for c in (label or "partner") if c.isalnum() or c in "-_")[:40] or "partner"
    name = f"{safe}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.tar.gz"
    written, file_id = await _hold_archive(file, name)

    snapshot = {
        "id": f"psnap_{uuid.uuid4().hex[:10]}",
        "pair_id": pair["id"],
        "organization_id": organization_id or pair["organization_id"],
        "label": safe,
        "filename": name,
        "gridfs_id": file_id,
        "bytes": written,
        "backup_version": backup_version,
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    with org_bypass():
        await raw_db.backup_pair_snapshots.insert_one(dict(snapshot))
        await raw_db.backup_pairs.update_one({"id": pair["id"]}, {"$set": {
            "last_receive_at": snapshot["received_at"], "last_receive_bytes": written}})
        # Keep the last few; a daily full copy fills a disk otherwise.
        old = await raw_db.backup_pair_snapshots.find(
            {"pair_id": pair["id"]}, {"_id": 0, "id": 1, "gridfs_id": 1}
        ).sort("received_at", -1).to_list(200)
        for stale in old[KEEP_PER_PAIR:]:
            try:
                from bson import ObjectId
                await _bucket().delete(ObjectId(stale["gridfs_id"]))
            except Exception:
                pass
            await raw_db.backup_pair_snapshots.delete_one({"id": stale["id"]})
    logger.info("Backup pair %s: held %s bytes from %s", pair["id"], written, safe)
    return {"held": True, "filename": name, "bytes": written}


@router.get("/snapshots")
async def list_snapshots(current_user: dict = Depends(require_admin)):
    """The partner copies this deployment is holding, newest first."""
    with org_bypass():
        rows = await raw_db.backup_pair_snapshots.find({}, {"_id": 0}).sort("received_at", -1).to_list(100)
    for r in rows:
        r["on_disk"] = bool(r.get("gridfs_id"))
        r["megabytes"] = round((r.get("bytes") or 0) / (1024 * 1024), 1)
    return rows


async def push_all_pairs() -> dict:
    """The nightly run: every enabled pairing, one copy each."""
    sent, failed = 0, 0
    with org_bypass():
        pairs = await raw_db.backup_pairs.find({"enabled": True}, {"_id": 0}).to_list(50)
    for pair in pairs:
        with org_bypass():
            admin = await raw_db.users.find_one(
                {"organization_id": pair["organization_id"], "role": {"$in": ["admin", "system_admin"]}},
                {"_id": 0, "id": 1, "name": 1, "email": 1, "role": 1, "organization_id": 1},
            )
        if not admin:
            logger.warning("Backup pair %s has no admin to run as", pair["id"])
            failed += 1
            continue
        result = await push_to_partner(pair, admin)
        sent += 1 if result.get("sent") else 0
        failed += 0 if result.get("sent") else 1
    return {"pairs": len(pairs), "sent": sent, "failed": failed}


async def check_partners() -> dict:
    """Is the other side still answering?

    The spare does nothing on its own — it only shouts. Two misses in a row (so
    a single blip stays quiet) and every admin on the organisation gets an
    email saying which deployment went silent and what to do about it.
    """
    import httpx
    from email_helpers import send_notification_email
    with org_bypass():
        pairs = await raw_db.backup_pairs.find({"enabled": True}, {"_id": 0}).to_list(50)
    checked, alerted, recovered = 0, 0, 0
    for pair in pairs:
        checked += 1
        stamp = datetime.now(timezone.utc).isoformat()
        reachable, detail = True, ""
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.get(f"{pair['partner_url']}/api/health")
            reachable = r.status_code < 500
            if not reachable:
                detail = f"HTTP {r.status_code}"
        except Exception as e:
            reachable, detail = False, str(e)[:200]

        misses = 0 if reachable else int(pair.get("missed_checks") or 0) + 1
        update = {"last_check_at": stamp, "missed_checks": misses,
                  "last_check_error": "" if reachable else detail}
        if reachable and int(pair.get("missed_checks") or 0) >= 2:
            recovered += 1
            update["alerted_at"] = None
        with org_bypass():
            await raw_db.backup_pairs.update_one({"id": pair["id"]}, {"$set": update})

        if misses == 2:
            with org_bypass():
                admins = await raw_db.users.find(
                    {"organization_id": pair["organization_id"],
                     "role": {"$in": ["admin", "system_admin", "Executive Director", "director"]},
                     "status": {"$ne": "inactive"}},
                    {"_id": 0, "email": 1, "name": 1},
                ).to_list(20)
            body = f"""
              <p><strong>{pair.get('label') or pair['partner_url']}</strong> has not answered its last two checks.</p>
              <p>Address: {pair['partner_url']}<br/>Last reply: {pair.get('last_check_at') or 'unknown'}<br/>
                 What came back: {detail or 'no reply'}</p>
              <p>This deployment is still running and still holding that server's backups. Nothing has
                 switched over by itself. If the other side is really down, restore its newest copy
                 here from <em>Admin → Data &amp; Backup → Paired deployments</em> and point the traffic
                 at this address.</p>"""
            for a in admins:
                if a.get("email"):
                    try:
                        await send_notification_email(
                            a["email"], f"Standby alert — {pair.get('label') or 'paired deployment'} is not answering", body)
                        alerted += 1
                    except Exception as e:
                        logger.warning("Standby alert to %s failed: %s", a.get("email"), e)
            with org_bypass():
                await raw_db.backup_pairs.update_one({"id": pair["id"]}, {"$set": {"alerted_at": stamp}})
    return {"checked": checked, "alerted": alerted, "recovered": recovered}
