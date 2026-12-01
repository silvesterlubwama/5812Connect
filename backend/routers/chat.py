"""Chat, AI Assistant, Offline Sync routes"""
from fastapi import APIRouter, Depends, HTTPException
from deps import db, get_current_user, logger, is_system_admin, get_campus_filter, get_llm_key, AI_PROVIDER, AI_MODEL, AI_MODEL_FALLBACK
from datetime import datetime, timezone
from typing import Optional
import uuid, os

router = APIRouter(prefix="/api", tags=["chat"])


@router.get("/chat/conversations")
async def get_conversations(current_user: dict = Depends(get_current_user)):
    # Conversations are already participant-scoped so we intentionally do
    # NOT apply get_campus_filter here — cross-campus DMs a director opened
    # with a peer stay visible in their inbox even after switching campus.
    query = {"participants": current_user["id"]}
    convs = await db.conversations.find(query, {"_id": 0}).sort("updated_at", -1).to_list(100)
    # Filter out conversations hidden by this user
    uid = current_user["id"]
    visible = [c for c in convs if uid not in (c.get("hidden_by") or [])]
    # iter 260 — Ghost-user filter. Collect every counterparty across direct
    # conversations and confirm they still exist as active users. Direct
    # conversations where the only counterparty was deleted are dropped so
    # the chat sidebar stops showing dangling names. Group conversations
    # remain visible even if some members left — the group is still real.
    if not visible:
        return visible
    other_ids = set()
    for c in visible:
        if c.get("type") == "direct":
            for pid in (c.get("participants") or []):
                if pid and pid != uid:
                    other_ids.add(pid)
    live_ids: set = set()
    if other_ids:
        # iter-chat-ghost: previously $ne "deleted" — that let users with
        # status "inactive"/"suspended"/undefined leak through as chat
        # sidebar rows. Require an explicit "active" status so soft-
        # deleted / disabled accounts are treated as ghosts.
        async for u in db.users.find(
            {"id": {"$in": list(other_ids)}, "status": "active"},
            {"_id": 0, "id": 1},
        ):
            live_ids.add(u["id"])
    cleaned = []
    for c in visible:
        if c.get("type") == "direct":
            others = [pid for pid in (c.get("participants") or []) if pid and pid != uid]
            # Skip direct DMs with no counterparty at all, or when every
            # remaining counterparty was deleted.
            if not others:
                continue
            if not any(pid in live_ids for pid in others):
                continue
        cleaned.append(c)
    return cleaned


@router.get("/chat/users")
async def list_chat_users(current_user: dict = Depends(get_current_user)):
    """Return users that the current user can message — scoped to campus, staff-only,
    excluding soft-deleted accounts. Members/Customers/Guests cannot be DM'd from
    Comms because they don't have user accounts in the chat sense."""
    STAFF_ROLES = ["admin", "system_admin", "Executive Director", "Adviser", "Director",
                   "Manager", "Leader", "Coordinator", "Staff", "HR", "Volunteer",
                   "Security Contractor"]
    campus = await get_campus_filter(current_user)
    # iter 260 — explicitly exclude any user whose status was flipped away
    # from "active" (deleted / suspended / etc.) so ghost users never leak
    # into the chat directory. The `status: "active"` clause already covers
    # the happy path; the extra $ne guard also drops rows where a legacy
    # bulk update set status to "inactive" without removing the account.
    base = {
        "status": "active",
        "role": {"$in": STAFF_ROLES},
        "id": {"$ne": current_user["id"], "$exists": True},
        "name": {"$exists": True, "$ne": ""},
    }
    # iter-chat-admin-visible: system admins have no `location_id` /
    # `location_ids` set (they have global scope) so applying
    # `get_campus_filter` excluded them from every campus's directory —
    # you literally could not DM another admin. Union in an explicit
    # "global admin" branch so admins/EDs remain visible everywhere they
    # can log in.
    GLOBAL_ROLES = ["admin", "system_admin", "Executive Director", "Adviser"]
    global_branch = {"role": {"$in": GLOBAL_ROLES}}
    if campus:
        query = {"$and": [base, {"$or": [global_branch, campus]}]}
    else:
        query = base
    users = await db.users.find(query, {"_id": 0, "password_hash": 0}).sort("name", 1).to_list(200)
    # Return only needed fields
    return [{"id": u.get("id"), "name": u.get("name"), "email": u.get("email"), "role": u.get("role"), "location_id": u.get("location_id")} for u in users if u.get("id")]


@router.post("/chat/conversations")
async def create_conversation(data: dict, current_user: dict = Depends(get_current_user)):
    conv_type = data.get("type", "direct")
    participants = data.get("participants", [])
    if current_user["id"] not in participants:
        participants.append(current_user["id"])
    doc = {
        "id": f"conv_{str(uuid.uuid4())[:8]}", "type": conv_type, "name": data.get("name", ""),
        "participants": participants, "location_id": data.get("location_id"),
        "created_by": current_user["id"], "is_no_reply": data.get("is_no_reply", False),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(), "last_message": None,
    }
    await db.conversations.insert_one(doc); doc.pop("_id", None)
    return doc


@router.get("/chat/conversations/{conv_id}/messages")
async def get_messages(conv_id: str, skip: int = 0, limit: int = 50, thread_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    query = {"conversation_id": conv_id}
    if thread_id:
        query["thread_id"] = thread_id
    else:
        # Top-level messages only (no thread_id or is the thread root)
        query["$or"] = [{"thread_id": {"$exists": False}}, {"thread_id": None}]
    msgs = await db.chat_messages.find(query, {"_id": 0}).sort("created_at", 1).skip(skip).limit(limit).to_list(limit)
    # Attach thread reply counts for top-level messages
    if not thread_id:
        for m in msgs:
            count = await db.chat_messages.count_documents({"thread_id": m["id"]})
            if count > 0:
                m["thread_count"] = count
    return msgs


@router.post("/chat/conversations/{conv_id}/messages")
async def send_message(conv_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    text = data.get("text", "").strip()
    if not text: raise HTTPException(status_code=400, detail="Message text required")
    thread_id = data.get("thread_id")
    reply_to = data.get("reply_to")
    # Parse @mentions (allow client to pass parsed list OR detect from text)
    mentions = data.get("mentions") or []
    if not mentions:
        # Cheap fallback: extract @word tokens and try to resolve to participant names
        import re
        candidates = list(set(re.findall(r"@([\w'.-]+)", text)))
        if candidates:
            conv = await db.conversations.find_one({"id": conv_id}, {"_id": 0, "participants": 1})
            if conv and conv.get("participants"):
                participants = await db.users.find(
                    {"id": {"$in": conv["participants"]}},
                    {"_id": 0, "id": 1, "name": 1}
                ).to_list(50)
                for cand in candidates:
                    low = cand.lower()
                    for u in participants:
                        if (u.get("name") or "").lower().replace(" ", "").startswith(low.replace(" ", "")):
                            mentions.append({"user_id": u["id"], "user_name": u.get("name")})
                            break
    msg = {
        "id": f"msg_{str(uuid.uuid4())[:8]}", "conversation_id": conv_id,
        "sender_id": current_user["id"], "sender_name": current_user.get("name", "Unknown"),
        "text": text, "type": "text", "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if thread_id:
        msg["thread_id"] = thread_id
    if reply_to:
        msg["reply_to"] = reply_to
    if mentions:
        msg["mentions"] = mentions
    await db.chat_messages.insert_one(msg); msg.pop("_id", None)
    await db.conversations.update_one({"id": conv_id}, {"$set": {"updated_at": msg["created_at"], "last_message": text[:100]}})
    try:
        from routers.websocket import manager
        conv = await db.conversations.find_one({"id": conv_id}, {"_id": 0, "participants": 1})
        if conv:
            await manager.send_to_users(conv.get("participants", []), {"type": "chat_message", "conversation_id": conv_id, "message": msg})
        # Fire mention notifications
        for m in mentions:
            uid = m.get("user_id")
            if not uid or uid == current_user["id"]:
                continue
            try:
                await db.notifications.insert_one({
                    "id": f"ntf_{uuid.uuid4().hex[:10]}",
                    "user_id": uid,
                    "kind": "chat_mention",
                    "title": f"{current_user.get('name','Someone')} mentioned you",
                    "body": text[:140],
                    "ref": {"conversation_id": conv_id, "message_id": msg["id"]},
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "read": False,
                })
                await manager.send_to_users([uid], {"type": "notification", "kind": "chat_mention", "conversation_id": conv_id, "message": msg})
            except Exception as ee:
                logger.warning(f"Mention notify failed: {ee}")
    except Exception as e:
        logger.warning(f"WebSocket broadcast failed: {e}")
    return msg


@router.post("/chat/ai-assistant")
async def ai_chat_assistant(data: dict, current_user: dict = Depends(get_current_user)):
    """The assistant, with the organisation's own paperwork behind it.

    Order of work, deliberately: decide what this person is allowed to know in
    Python, then hand the model only that. A refusal is written here and sent
    back verbatim — the model is never asked to keep a secret.
    """
    from dotenv import load_dotenv; load_dotenv()
    message = data.get("message", "").strip()
    session_id = data.get("session_id", f"ai_{current_user['id']}")
    if not message: raise HTTPException(status_code=400, detail="Message required")
    try:
        from routers import ai_knowledge as kb
        try:
            from emergentintegrations.llm.chat import LlmChat, UserMessage, FileContentWithMimeType
        except ImportError as e:
            # Self-hosted boxes that built before this was pinned in
            # requirements.txt hit this on every message. Say so plainly.
            logger.error(f"AI library missing on this server: {e}")
            raise HTTPException(
                status_code=503,
                detail="The AI library isn't installed on this server. Rebuild the backend image "
                       "(emergentintegrations is in backend/requirements.txt) and the assistant will work again.",
            )
        api_key = get_llm_key()
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="No AI key is set on this server — add EMERGENT_LLM_KEY to the backend environment "
                       "(appliance: put it in the box's .env and restart) and the assistant will work again.",
            )
        now = datetime.now(timezone.utc).isoformat()
        conv_id = f"ai_{current_user['id']}"

        async def _save(user_text, reply, attachments=None):
            await db.chat_messages.insert_one({"id": f"msg_{str(uuid.uuid4())[:8]}", "conversation_id": conv_id,
                                               "sender_id": current_user["id"], "sender_name": current_user.get("name"),
                                               "text": user_text, "type": "user", "created_at": now})
            await db.chat_messages.insert_one({"id": f"msg_{str(uuid.uuid4())[:8]}", "conversation_id": conv_id,
                                               "sender_id": "ai_assistant", "sender_name": "AI Assistant",
                                               "text": reply, "type": "ai", "created_at": now,
                                               "attachments": attachments or []})

        # 1. A manager just telling the assistant to fix or remember something.
        noted = await kb.try_knowledge_note(current_user, message)
        if noted:
            atts = [kb.attachment_of({**noted["document"], "file_url": noted["document"].get("file_url", "")})] if noted.get("document") else []
            await _save(message, noted["answer"], atts)
            return {"response": noted["answer"], "session_id": session_id, "attachments": atts, "access_denied": False}
        edited = await kb.try_document_edit(current_user, message)
        if edited:
            atts = [kb.attachment_of(edited["document"])] if edited.get("document") else []
            await _save(message, edited["answer"], atts)
            return {"response": edited["answer"], "session_id": session_id, "attachments": atts, "access_denied": False}

        # 2. "What's filed?" / "clear out the duplicates".
        tidy = await kb.try_document_tidy(current_user, message)
        if tidy and tidy.get("answer"):
            await _save(message, tidy["answer"])
            return {"response": tidy["answer"], "session_id": session_id, "attachments": [], "access_denied": False}

        # 3. Money / people questions — gated before anything is fetched.
        gated = await kb.answer_data_question(current_user, message)
        if gated and gated.get("denied"):
            await _save(message, gated["answer"])
            return {"response": gated["answer"], "session_id": session_id, "attachments": [], "access_denied": True}

        # 4. Only fetch what the question is actually about. Loading the
        #    whole organisation into every reply is how the assistant ended up
        #    volunteering files and figures nobody asked for.
        expiry = await kb.expiry_rundown(current_user, message)
        docs = await kb.search_documents(current_user, message)
        docs += await kb.search_person_files(current_user, message)
        docs += await kb.search_child_files(current_user, message)
        records = await kb.search_app_records(current_user, message)
        if expiry and expiry.get("docs"):
            seen = {d["id"] for d in docs}
            docs += [d for d in expiry["docs"] if d["id"] not in seen]
        attachments = [kb.attachment_of(d) for d in docs]
        files = kb.readable_files(docs)

        # The live summary (counts, balances, upcoming events) is only useful
        # when the question is about the running of the place.
        ctx = ""
        if kb.wants_app_overview(message) or (gated and gated.get("facts")):
            role = (current_user.get("role") or "").lower()
            is_admin = role in {"admin", "system_admin", "executive director", "director"}
            is_manager = is_admin or role in {"manager", "coordinator", "hr"}
            ctx = await _build_app_context(current_user, is_admin, is_manager, current_user.get("location_id"))

        blocks = []
        if docs:
            blocks.append("DOCUMENTS MATCHING THE QUESTION (attached below the reply, so don't list them again):\n"
                          + "\n".join(
                              f"- [{d['doc_type']}] {d['title']}"
                              + (f" — issued by {d['issuer']}" if d.get("issuer") else "")
                              + (f", expires {d['expires_on']}" if d.get("expires_on") else "")
                              + (f". {d['summary']}" if d.get("summary") else "")
                              for d in docs))
        if records:
            blocks.append("RECORDS MATCHING THE QUESTION:\n" + "\n".join(records))
        if ctx:
            blocks.append("LIVE APP SUMMARY:\n" + ctx)
        if gated and gated.get("facts"):
            blocks.append("VERIFIED FIGURES (quote these and no others):\n" + gated["facts"])
        if expiry and expiry.get("facts"):
            blocks.append("EXPIRY LIST (use these dates exactly):\n" + expiry["facts"])
        if tidy and tidy.get("facts"):
            blocks.append(tidy["facts"])
        if gated and gated.get("preamble"):
            blocks.append(gated["preamble"])
        if files:
            blocks.append("The matching file(s) are attached to this message — read them before answering.")

        known = "\n\n".join(blocks) if blocks else (
            "Nothing in this organisation's records matches the question. Say so plainly, "
            "offer where it might be kept or what you'd need, and ask nothing else."
        )

        system_msg = f"""You are the assistant inside 58:12 Connect, used by a multi-location non-profit.
You are talking to {current_user.get('name')} — {kb.access_summary(current_user)}.

WHAT YOU KNOW FOR THIS QUESTION (already filtered to what this person may see):
{known}

HOW TO ANSWER
- Answer only what was asked. Do not add related documents, totals, counts, names or reminders
  that were not asked for, however interesting they look above.
- Talk like a colleague: short, warm, plain sentences. No headings or bullet dumps for a simple
  question; bullets only for a genuine list. Never repeat the question back.
- Use the figures and dates above exactly. Never invent a date, amount, permit number or name.
- If what you know doesn't answer it, say so in one sentence and offer the single most useful next
  step ("that would be under People → Members", "ask the HR coordinator", "send me the document and
  I'll remember it"). Don't pad, don't guess, don't list what you do have instead.
- Keep people's private details out of it unless the question is about that person.
- You cannot browse the internet, and you only know this organisation's own records.
- A manager can tell you to rename a document, change its expiry or who may see it, or to remember a
  note — mention that only if it's what they're trying to do.
"""

        # Keep the brief bounded — an oversized system message is one of the
        # ways this comes back empty.
        chat = LlmChat(api_key=api_key, session_id=session_id,
                       system_message=system_msg[:20000]).with_model(AI_PROVIDER, AI_MODEL)
        user_msg = UserMessage(
            text=message,
            file_contents=[FileContentWithMimeType(file_path=p, mime_type=m) for p, m in files] or None,
        )
        response = (await chat.send_message(user_msg) or "").strip()

        if not response:
            # Gemini sometimes comes back empty — a long session, an awkward
            # attachment, a safety stop. Try once more on a clean session with
            # no files rather than showing the person an empty bubble.
            logger.warning(f"AI returned nothing for {current_user['id']}; retrying on a fresh session")
            retry = LlmChat(api_key=api_key, session_id=f"{session_id}_r{uuid.uuid4().hex[:6]}",
                            system_message=system_msg[:12000]).with_model(AI_PROVIDER, AI_MODEL_FALLBACK)
            response = (await retry.send_message(UserMessage(text=message)) or "").strip()

        if not response:
            # Still nothing: answer from what we actually found, so the person
            # always gets the facts even when the model won't speak.
            parts = []
            if gated and gated.get("facts"):
                parts.append(gated["facts"])
            if expiry and expiry.get("facts"):
                parts.append(expiry["facts"])
            if docs:
                parts.append("These are on file and attached below: "
                             + "; ".join(f"{d['title']}" + (f" (expires {d['expires_on']})" if d.get("expires_on") else "")
                                         for d in docs))
            if records:
                parts.append("Matching records:\n" + "\n".join(records))
            response = ("\n\n".join(parts) if parts else
                        "I couldn't put an answer together just then — ask me again, or in fewer words.")
            logger.error(f"AI empty twice for {current_user['id']}; answered from records instead")

        await _save(message, response, attachments)
        return {"response": response, "session_id": session_id, "attachments": attachments,
                "access_denied": False, "scope": (gated or {}).get("scope")}
    except HTTPException: raise
    except Exception as e:
        logger.error(f"AI chat error: {e}")
        raise HTTPException(status_code=500, detail=f"AI assistant error: {str(e)}")


async def _build_app_context(user: dict, is_admin: bool, is_manager: bool, user_loc: str) -> str:
    """Fetch live data from DB and format as context string based on user access level."""
    parts = []
    from datetime import date, timedelta
    today = date.today().isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    this_month_start = date.today().replace(day=1).isoformat()

    try:
        # ---- Members ----
        mem_query = {} if is_admin else {"location_id": user_loc} if user_loc else {}
        total_members = await db.members.count_documents(mem_query)
        active_members = await db.members.count_documents({**mem_query, "status": "active"})
        parts.append(f"Members: {total_members} total, {active_members} active")

        # ---- Families / Children ----
        if is_manager:
            fam_count = await db.families.count_documents({})
            child_count = await db.children.count_documents({})
            parts.append(f"Families: {fam_count} families, {child_count} children registered")

        # ---- Check-ins today ----
        ci_query = {"date": today}
        if not is_admin and user_loc:
            ci_query["location_id"] = user_loc
        checkins_today = await db.checkins.count_documents(ci_query)
        parts.append(f"Check-ins today: {checkins_today}")

        # ---- Upcoming events ----
        ev_query = {"date": {"$gte": today, "$lte": (date.today().replace(month=min(date.today().month+1, 12))).isoformat()}}
        if not is_admin and user_loc:
            ev_query["$or"] = [{"location_id": user_loc}, {"is_public": True}]
        events = await db.events.find(ev_query, {"_id": 0, "title": 1, "date": 1, "time": 1, "location": 1}).sort("date", 1).to_list(5)
        if events:
            ev_lines = [f"  - {e['title']} on {e['date']}{' at ' + e['time'] if e.get('time') else ''}" for e in events]
            parts.append(f"Upcoming events (next ~30 days):\n" + "\n".join(ev_lines))
        else:
            parts.append("Upcoming events: None scheduled")

        # ---- Active tasks (Kanban) ----
        task_query = {"is_archived": {"$ne": True}, "status": {"$ne": "done"}}
        if not is_admin and user_loc:
            boards = await db.boards.find({"$or": [{"location_id": user_loc}, {"is_global": True}]}, {"id": 1}).to_list(20)
            board_ids = [b["id"] for b in boards]
            task_query["board_id"] = {"$in": board_ids}
        task_due_soon = await db.tasks.count_documents({**task_query, "due_date": {"$lte": tomorrow, "$gte": today}})
        total_tasks = await db.tasks.count_documents(task_query)
        parts.append(f"Tasks: {total_tasks} open tasks, {task_due_soon} due within 24 hours")

        # ---- Financial (admin/manager only) ----
        if is_manager:
            fin_query = {"date": {"$gte": this_month_start}}
            if not is_admin and user_loc:
                fin_query["location_id"] = user_loc
            donations = await db.financial.find({**fin_query, "type": "donation"}, {"_id": 0, "amount": 1}).to_list(500)
            expenses = await db.financial.find({**fin_query, "type": "expense"}, {"_id": 0, "amount": 1}).to_list(500)
            total_don = sum(d.get("amount", 0) for d in donations)
            total_exp = sum(e.get("amount", 0) for e in expenses)
            parts.append(f"Finance this month: UGX {total_don:,.0f} income, UGX {total_exp:,.0f} expenses, Net: UGX {total_don - total_exp:,.0f}")

        # ---- Locations ----
        if is_admin:
            locs = await db.locations.find({}, {"_id": 0, "name": 1, "type": 1, "timezone": 1}).to_list(20)
            loc_names = [f"{l['name']} ({l.get('timezone', 'N/A')} timezone)" for l in locs]
            parts.append(f"Locations ({len(locs)}): " + ", ".join(loc_names))

    except Exception as e:
        logger.warning(f"AI context build error: {e}")
        parts.append("(Some live data unavailable)")

    return "\n".join(parts) if parts else "No data available"


# ========== OFFLINE SYNC ==========

@router.post("/sync/messages")
async def sync_offline_messages(data: dict, current_user: dict = Depends(get_current_user)):
    messages = data.get("messages", []); synced = 0
    for msg in messages:
        if not msg.get("conversation_id") or not msg.get("text"): continue
        existing = await db.chat_messages.find_one({"id": msg.get("id")})
        if existing: continue
        doc = {
            "id": msg.get("id", f"msg_{str(uuid.uuid4())[:8]}"), "conversation_id": msg["conversation_id"],
            "sender_id": current_user["id"], "sender_name": current_user.get("name", "Unknown"),
            "text": msg["text"], "type": "text", "reply_to": msg.get("reply_to"),
            "read_by": [current_user["id"]],
            "created_at": msg.get("created_at", datetime.now(timezone.utc).isoformat()),
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.chat_messages.insert_one(doc); synced += 1
    return {"synced": synced}



# ========== CONVERSATION MANAGEMENT ==========

@router.delete("/chat/conversations/{conv_id}")
async def delete_conversation_for_user(conv_id: str, current_user: dict = Depends(get_current_user)):
    """Hide a conversation for the current user only (doesn't delete for others)."""
    conv = await db.conversations.find_one({"id": conv_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    # Add user to hidden_by list
    await db.conversations.update_one({"id": conv_id}, {"$addToSet": {"hidden_by": current_user["id"]}})
    return {"message": "Conversation hidden"}


@router.put("/chat/conversations/{conv_id}/members")
async def update_group_members(conv_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Add or remove members from a group conversation."""
    conv = await db.conversations.find_one({"id": conv_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.get("type") != "group":
        raise HTTPException(status_code=400, detail="Can only edit group conversations")
    add_ids = data.get("add", [])
    remove_ids = data.get("remove", [])
    update_ops = {}
    if add_ids:
        update_ops["$addToSet"] = {"participants": {"$each": add_ids}}
    if remove_ids:
        if "$pull" not in update_ops:
            update_ops["$pull"] = {}
        # Can't use $addToSet and $pull together, handle sequentially
    if add_ids:
        await db.conversations.update_one({"id": conv_id}, {"$addToSet": {"participants": {"$each": add_ids}}})
        # Add system message
        names = []
        for uid in add_ids:
            u = await db.users.find_one({"id": uid}, {"_id": 0, "name": 1})
            if u: names.append(u.get("name", ""))
        if names:
            await db.chat_messages.insert_one({
                "id": f"msg_{str(uuid.uuid4())[:8]}", "conversation_id": conv_id,
                "sender_id": "system", "sender_name": "System", "text": f"{', '.join(names)} joined the group",
                "type": "system", "created_at": datetime.now(timezone.utc).isoformat(),
            })
    if remove_ids:
        await db.conversations.update_one({"id": conv_id}, {"$pull": {"participants": {"$in": remove_ids}}})
        names = []
        for uid in remove_ids:
            u = await db.users.find_one({"id": uid}, {"_id": 0, "name": 1})
            if u: names.append(u.get("name", ""))
        if names:
            await db.chat_messages.insert_one({
                "id": f"msg_{str(uuid.uuid4())[:8]}", "conversation_id": conv_id,
                "sender_id": "system", "sender_name": "System", "text": f"{', '.join(names)} left the group",
                "type": "system", "created_at": datetime.now(timezone.utc).isoformat(),
            })
    if data.get("name"):
        await db.conversations.update_one({"id": conv_id}, {"$set": {"name": data["name"]}})
    updated = await db.conversations.find_one({"id": conv_id}, {"_id": 0})
    return updated


@router.delete("/chat/messages/{message_id}")
async def delete_message(message_id: str, current_user: dict = Depends(get_current_user)):
    """Delete a message — only if sender and not yet read by others."""
    msg = await db.chat_messages.find_one({"id": message_id}, {"_id": 0})
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    if msg.get("sender_id") != current_user["id"]:
        raise HTTPException(status_code=403, detail="You can only delete your own messages")
    # Check if read by others
    read_by = msg.get("read_by", [])
    others_read = [r for r in read_by if r != current_user["id"]]
    if others_read:
        raise HTTPException(status_code=400, detail="Message already read by other members — cannot delete")
    await db.chat_messages.delete_one({"id": message_id})
    # Broadcast deletion to conversation participants
    try:
        from routers.websocket import manager
        conv = await db.conversations.find_one({"id": msg.get("conversation_id")}, {"_id": 0, "participants": 1})
        if conv:
            await manager.send_to_users(conv.get("participants", []), {"type": "message_deleted", "conversation_id": msg["conversation_id"], "message_id": message_id})
    except Exception:
        pass
    return {"message": "Message deleted"}
