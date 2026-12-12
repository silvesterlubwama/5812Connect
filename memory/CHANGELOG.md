# CHANGELOG

## 2026-10-24 (later) — the export now really exports everything, and downloads
The API was returning the data all along; **the browser download was broken** and the
dump was incomplete. Both fixed:
- Download: the anchor was never added to the document and the object URL was revoked
  immediately after `click()`, which cancels the download for anything but a tiny file —
  so nothing ever arrived. It is now appended, clicked, and revoked a minute later; the
  response is fetched as text instead of being re-serialised with indentation (half the
  memory on a 13 MB dump); the button shows "Preparing…" and the toast reports records,
  files and size.
- Completeness: the export stopped at 100,000 rows per collection and said nothing about
  the rest — it now pages through everything, returns `collection_counts` per collection,
  and lists `platform_rows_not_moved` (sessions, rate limits, the tenant registry) so what
  is deliberately left behind is visible rather than silent. Verified against an
  independent database count: 31,662 documents across 158 collections, zero mismatches.
- Import: `restored_documents` is now checked against `expected_documents`, per-collection
  `failures` are returned instead of only logged, and the restored slug is sanitised.

Fixes from the second adversarial pass (report iteration_259):
- **HIGH — a second import returned 500.** It wrote `hostnames: []`, and the unique index
  indexes an empty array as a value, so the second address-less copy collided. The field
  is left out, and a genuine clash is now a 409.
- **The owner could not sign in on an organisation's own address** (401). The hostname
  filter required `organization_id == host org`, and the owner has none — so the one
  account allowed into every organisation was refused by all of them. Owners now pass
  that filter and land directly in that organisation.
- Letting *unattached* accounts through the same filter would have captured a 58:12 person
  into Lubwamas just because they used its address; they are always attached to the
  default organisation instead. (Caught by the testing agent's own test.)
- **A suspended only-organisation locked the owner out** with a hard 403 and no way to
  reactivate it. They are now signed in with `all_suspended` and no active organisation,
  which still reaches the organisations console.
- Copy polish: "1 user" not "1 users", and small exports report KB rather than "0.0 MB".
- Test hygiene: the single-organisation test no longer removes a real organisation (the
  fresh-boot test already covers it), the export/import test restores Lubwamas' branding,
  and the picker test no longer depends on what ran before it.
- Suites: iter396 35 passed/1 skipped, iter397 11 passed, iter392 10, iter393 15.


## 2026-10-24 — sign-in self-heals, and moving an organisation between apps actually moves it
Sign-in (answers "existing users keep being told to use the organisation web address"):
- An account with no `organization_id` — i.e. every account on a deployment that
  predates multi-tenancy — is now attached to the hostname's organisation, or the
  default one, and signed in. It used to be refused with "contact your administrator",
  which no administrator could fix from inside the app.
- The owner is no longer shown a picker when there is one organisation (or none, as the
  freshly upgraded live site had): they are signed straight in. With several, the picker
  still appears. The login page also explains an empty list instead of showing nothing.
- Verified end to end: a pre-tenancy account signs in, is attached to 58:12 Global and can
  immediately use the app; the owner with one organisation skips the picker; with two it
  still appears; a tenant user on another organisation's address is still refused.

Moving a whole organisation to another app (export/import existed; it was incomplete):
- Exports now include the organisation's **uploaded files** (logos, scans, photos) as
  base64, pulled from object storage with a disk fallback, capped by
  `ORG_EXPORT_MAX_FILE_BYTES` (default 150 MB) and anything past the cap listed in
  `files_missing` so nothing is silently lost. Import writes them back under the new
  organisation's prefix and rewrites every link that pointed at the old path.
- Import bug fixed: it re-minted the id of **every** row, including singleton documents
  addressed by a fixed name — the settings row is literally id `default` — so a restored
  copy came back with no branding at all. Only uuid-shaped ids are re-minted now.
- Verified: 58:12 Global exports as 13.1 MB / 31,657 documents and imports back as a
  complete, separate organisation (31,514 documents restored, then hard-deleted); a
  Lubwamas copy opens with its own app name, its logo link rewritten, and the image
  downloading byte-for-byte identical to the one uploaded.
- Tests: `test_iter396_google_passkey_bootstrap.py` now 32 passed, 1 skipped, including
  the full move with files and the pre-tenancy sign-in cases.


## 2026-10-24 — "Google sign-in bounces back to login" + "passkeys are error 500" (both fixed)
One root cause, confirmed against production by the deployer agent: **the live
database had no organisation at all.** The scoped-DB proxy requires an active
organisation for every query, so every unauthenticated auth route raised
`OrgScopeError` → 500. `/api/auth/google-session`'s generic `except Exception`
turned that into "Google authentication failed", and the React callback then
navigated back to `/login` — exactly the reported symptom. Production logs showed
`Query on 'users' with no organisation pinned`, 500s on `/api/webauthn/authenticate/begin`,
and `Seed skipped — no organisation exists yet`, so production had never seeded either.
- `backend/org_bootstrap.py`: organisation #1 is created at startup whenever the
  `organizations` collection is empty (not only when the whole database is — production
  had 176 collections and 11 users). Name/slug via `ORG_NAME`/`ORG_SLUG`.
- `_adopt_existing_data()`: rows that predate organisations are stamped into it, so a
  pre-tenancy deployment's existing data becomes visible instead of being orphaned.
  Only rows with no organisation are touched, the platform owner is deliberately left
  out, and unscoped collections (sessions etc.) are skipped. Idempotent across restarts.
- Google sign-in is now tenant-aware: the account is looked up across organisations,
  the right one is pinned via `_resolve_login_org`, and an existing person is never
  turned into a new pending guest. The same email in several organisations returns a
  409 naming them, since a Google session can only be exchanged once.
- Passkeys: challenges and credentials are keyed by random values, so they are looked
  up unscoped and the credential's owner decides the organisation — an organisation B
  passkey used to be invisible on the shared address. Sign-in then goes through the same
  rules as password login (wrong site refused, suspended tenant refused, owner picks).
- Browser input is now validated at the boundary: `authenticate/complete` returns 400
  (not 500) for a missing/`null`/string `response`, junk `clientDataJSON`, a
  non-string challenge or a missing credential id; `authenticate/begin` accepts no body.
- **Frontend bug found by the testing agent**: the axios 401 interceptor hard-redirects
  to `/login`, and `/auth/google-session` was not in its skip list — so even a clean
  401 bounced the user with no explanation. Added that path and `/webauthn/authenticate/`.
  `AuthCallback` now shows the reason with a "Back to sign-in" link, and handles
  `pending_approval` instead of silently redirecting.
- Tests: `test_iter396_google_passkey_bootstrap.py` (28 passed, 1 skipped) including a
  full software-authenticator passkey sign-in, cross-tenant checks, and a probe that
  replays production's exact shape (data present, `organizations` empty) and asserts the
  adoption. Note for future tests: `tests/conftest.py` patches pymongo to stamp direct
  inserts with the default organisation, so a "pre-tenancy" fixture must unset it again.


## 2026-10-24 — one web address, one organisation (hardening the subdomain mapping)
Tracing how the per-organisation subdomain works turned up a real gap: uniqueness
was only a check-then-write in the router with no index behind it, so two owners
saving the same address at the same moment could both pass.
- Unique index on `organizations.hostnames` (`db_indexes.py`, new "organizations"
  index group), with `DuplicateKeyError` surfaced as a clean 409. An organisation
  with no address stores the field as absent, not `[]`, because a unique index
  indexes an empty array as a value and the second address-less organisation
  would collide. Existing `[]` values are unset on startup.
- `_clean_hostnames` now also strips a path/port and adds the `www.` twin
  automatically, because the request hostname is matched literally — someone
  typing `www.new.lubwamas.org` previously fell through to the default
  organisation.
- Tests (`test_iter395_ws_branding_owner_tools.py`, now 24): normalisation + www
  twin, two organisations cannot share an address, clearing addresses twice does
  not collide, and signing in on another organisation's address is refused (401)
  while the right account on the same address succeeds.
- Test suites no longer hardcode the platform owner's password — they read
  `OWNER_EMAIL`/`OWNER_PASSWORD` from the gitignored `backend/.env` and skip when
  absent. Publishing that password in a test file would have handed over every
  organisation.


## 2026-10-24 — platform owner for every deployment
- `backend/owner_bootstrap.py`: on startup, if no platform owner exists and
  `OWNER_EMAIL` + `OWNER_PASSWORD` are set, one is created. Idempotent by design —
  an existing owner is never touched (so the value in `.env` cannot be used to
  reset a live server later), and an email that already belongs to an ordinary
  account is refused rather than silently promoted out of its organisation.
  All three paths tested against scratch databases.
- Appliance: `docker-compose.yml` passes `OWNER_EMAIL`/`OWNER_NAME`/`OWNER_PASSWORD`;
  `install.sh` writes them into the per-box `.env` (owner address defaults to the
  user's, password comes from the installer's environment or is generated and
  printed once). The password is never committed or baked into an image — the
  user explicitly chose "keep it out of the public code".
- `scripts/create_super_admin.py --list` shows the owners: email, name, id, status,
  which organisation they are currently inside, when created. No secrets, since
  passwords are hashed.
- Owner for this platform is now `silvesterlubwama@icloud.com`; the test owner
  `owner@5812global.org` was deleted. `silvester@lubwamas.org` stays an org admin.
- Earlier the same day: the appliance only set `JWT_SECRET` while the API now
  requires `SECRET_KEY`, so an update would have left the backend dead on boot.
  Compose falls back to the box's existing `JWT_SECRET` value and `install.sh`
  adds the line to an existing `.env`. New runbook: `appliance/OPERATIONS.md`
  (updating the Ubuntu box, Cloudflare Tunnel hostnames, per-organisation
  addresses, diagnosis table).


## 2026-10-21 — iter 394-395 (phase 2 security, organisation setup tools, own web address, branding, owner activity log)
**Socket login check.** `/api/ws/{user_id}` used to accept the user id in the URL as
its only credential. The handshake now requires a real login token
(`?token=`, validated by the new `authenticate_socket()` in `deps.py`): no token, a
forged token, another user's token or another organisation's token are all refused;
the token — not the URL — decides whose connection it is. `WebSocketContext.js`
sends it. Verified: 4 refusal cases, 2 accept cases.

**Public calendar links are per organisation.** Every tenant's "global" feed signed
to the same string, so one organisation's `.ics` link opened whichever organisation
the hostname resolved to. Tokens now embed and return the organisation
(`<org_id>.<signature>`) and the feed is served pinned to it. The random-token
webcal and share links are now looked up across tenants and then pinned to the
organisation that owns them, so they work from any address.

**Own web address per organisation.** Hostnames can now be edited after creation
(`EditOrgDialog`), and a signed-in user gets their own organisation's branding even
on a shared address (`GET /admin/system-settings/public` honours an optional bearer
token). Verified end-to-end: a request with `Host: new.lubwamas.org` returns
Lubwamas branding, an unclaimed host returns the default organisation's.

**Organisation setup tools.** `GET /organizations/{id}/people` (searchable) and
`POST /organizations/transfer-person` move one login between organisations — only
the account moves, their records stay with the organisation that owns them; the
destination is checked for an email clash (case-insensitive), old sessions are
revoked, campus assignments cleared.

**Branding per organisation** (each tenant already had its own settings doc):
logo upload to object storage (`POST /admin/system-settings/branding/logo`),
accent colour, sign-in headline/subtitle/background, and a wording dictionary.
`BrandingContext` applies the organisation's vocabulary to rendered text — so
"Members" really does read "Residents" in headings, buttons and messages, plural
and capitalisation included — while skipping emails, links, identifiers, code and
anything marked `data-no-term`. Tab title and brand colours follow the organisation.

**Owner activity log.** `GET /organizations/activity` merges the platform log
(entering, creating, suspending, deleting an organisation) with every tenant's
admin audit trail, newest first, each row tagged with its organisation, filterable
per organisation and paged with real totals. Shown in the Organisations console.

**Fixes from two adversarial passes (test report iteration_257):**
- CRITICAL: SVG logo upload was stored XSS on the app's own origin. SVG is no longer
  accepted, uploads are verified by magic bytes (not the browser's label), and
  `/api/storage/*` now serves with a restrictive CSP + `nosniff`, forcing any
  markup-ish type to download instead of render.
- Cross-tenant branding leak: `_load_raw()` handed out the module-level default
  dicts **by reference**, so the first organisation to set a key it had no value for
  mutated the shared defaults and every other organisation inherited its branding.
  Defaults are now deep-copied. Branding keys are whitelisted and wording entries
  length-capped.
- Activity log reported the page size as the total and left some rows untagged.
- Organisation admins could see (not use) the "Organisations" nav link.
- `public_calendar_location_json` entered an organisation context it never exited.
- Term replacement corrupted emails/URLs/identifiers and missed in-place React
  updates (now `characterData` aware, with ancestor-based skipping).

**Data incident (see `/app/memory/DATA_SAFETY.md`).** A raw `delete_many` cleanup of
test rows removed the two real admin accounts; both were restored with their
original ids. Rule recorded: never bulk-delete from the live database.

Tests: `test_iter395_ws_branding_owner_tools.py` 20/20, `test_iter394_hardening_retest.py`
28/28, `test_iter393_org_isolation_hardening.py` 15/15, `test_iter392_org_isolation.py`
10/10, calendar/branding regression suites 29/29.


## 2026-10-21 — iter 393 (organisation isolation: closing everything outside the DB wall)
Follow-up to iter392. The scoped-db wall held, but two adversarial passes (one
independent testing agent run, one manual) found ways around it. All closed:
- **CRITICAL — forgeable tokens**: `SECRET_KEY` was the shipped placeholder and was
  also hardcoded as a fallback in `routers/auth.py` (3 sites). A forged `super_admin`
  JWT would have opened every organisation. Rotated to a 64-byte random secret,
  fallbacks removed, startup now fails without it. All old sessions invalidated.
- **CRITICAL — platform-owner escalation**: `POST /api/admin/users/import` and
  `POST /api/guests/{id}/move-to-staff` took `role` verbatim and could mint a
  `super_admin`. Rather than patch each caller, `org_scoped_db.py` now rejects any
  insert/update that writes `role: super_admin` into `users` — every request path goes
  through the proxy, while `scripts/create_super_admin.py` (raw driver) still works.
- **HIGH — cross-tenant realtime**: `ConnectionManager.send_to_user(s)` and
  `broadcast()` are in-memory maps keyed by user id only, so chat/call signalling and
  access-checkpoint events could reach a socket in another organisation. Connections
  now record their organisation, every targeted send and broadcast takes an
  `organization_id` and skips non-matching sockets, and `broadcast_presence` only
  notifies same-org peers.
- **HIGH — presence impersonation + state destruction**: presence/reaction/calling
  routes trusted a `user_id` **query parameter** (set anyone's status, read anyone's).
  They now use the authenticated caller's id and ignore the parameter;
  `GET /presence/status/{id}` 404s for users outside the caller's organisation; and the
  online-users sweep no longer evicts other tenants' presence entries (it checked
  existence through the scoped db, so every foreign user looked deleted).
- `PUT /api/admin/users/{id}` returned 500 for an id belonging to another organisation
  (scoped read returned None and fell through) — now a clean 404.
- Organisation import can no longer create a second default organisation
  (`is_default` is stripped), and logout clears the active organisation so a super
  admin never resumes inside a tenant they thought they had left.
- `/organizations` is now behind a `SuperAdminRoute` guard on the frontend too
  (verified: an org admin visiting it is bounced to `/dashboard`).
- Tests: `tests/test_iter393_org_isolation_hardening.py` (15) +
  `tests/test_iter392_org_isolation.py` (10) all pass. 29-suite regression comparison:
  **102 failures at baseline, 102 after** — identical sets, no new breakage.


## 2026-09-09 — iter 344e (routing/filtering hardening + finance list refresh)
- **CRITICAL FIX — Transfer missing location**: `TransferDialog` (in `FinancePage.jsx`) had no campus/sub-location picker but the backend `POST /api/finance/transfers` rejects payloads without `location_id`. Every transfer 400'd silently: users saw the "Post transfer" click, no toast (because we swallowed the error), no ledger row. Added Campus/sub-location control (prefilled from active campus) and sub-location resolution mirroring `QuickPostDialog`.
- **FIX — Missing transactions post-deploy**: `JournalPanel` and `OverviewPanel` did not refetch when a JE was posted from anywhere else (split dialog, transfer dialog, JE edit, reversal, delete). Wired `dataEvents.emit('finance-changed', ...)` on every mutation and subscribed both panels — the ledger stays in sync across tabs without a page reload.
- **FIX — Split JE lines had empty account_code/name**: `post_journal_entry` (`_common.py`) now hydrates `account_code` + `account_name` from `finance_chart_of_accounts` when the caller forgot to include them (previously the JE stored `""` for both, so expanded rows rendered " — " and users thought the split was corrupt).
- **CRITICAL FIX — Task assignee cross-campus leak**: `CardDetailDialog` (task detail) was passing `include_all: true` on the extended search box. That flag bypasses `get_campus_filter` for system admins on the backend — so system-admin users saw every user in every campus in the picker. Dropped `include_all` (the base `/admin/users/directory` endpoint is already staff-role-only + campus-scoped).
- **FIX — Chat ghost-user filter**: `get_conversations` used `status != "deleted"` which let `inactive`/`suspended`/missing-status accounts leak through as sidebar rows. Tightened to `status == "active"`.
- **FIX — Admins invisible in chat directory**: `chat/users` applied `get_campus_filter` which excludes users with no `location_id`/`location_ids` — but admins/EDs have exactly that (global scope). Unioned an explicit "global-role" branch so admins/EDs/Advisers stay visible in every campus's chat directory. Same union applied to `/admin/users/directory` so board/task pickers surface admins too.


## 2026-09-09 — iter 344d (task edit board_id wipe fix + prod prefetch cleanup)
- **CRITICAL FIX**: `PUT /api/tasks/{id}` was overwriting `board_id`, `list_id`, `position`, and `is_archived` with `None` on every edit because `model_dump()` populated the missing Optional fields as `None` and the update loop wrote them back. Result: edited cards lost their parent board and vanished from the UI. Switched to `model_dump(exclude_unset=True)` so only client-sent fields are touched. Explicit clears for `due_date` / `description` / `assignee` still work.
- Removed `/api/access/checkpoints`, `/api/members/{id}/qr-code`, `/api/members/{id}/profile-photo` from the PWA offline prefetch set (all three were 404-spamming production).

## 2026-09-09 — iter 344c (finance edits · ticket wallet · family audit · delegation)
- Fix: Finance edits fired reverse-and-repost even for cosmetic changes. `FinancePage.jsx` now tracks a `linesDirty` flag and only sends `lines` when accounts/memos actually changed.
- Feat: `DELETE /api/finance/journal/{je_id}` for reversal entries (source='reversal') while the period is open — un-marks the original entry so it posts again. UI shows a "Delete reversal" button on reversal rows.
- Feat: Ticket wallet — `GET /api/portal/tickets` returns flattened passes (event context + redemption status). New `PortalTickets.jsx` renders scannable QR passes via `react-qrcode-logo`. Nav entries added to both staff & guest portal.
- Feat: Family audit trail — new `family_audit` collection, `_log_family_event` helper writes on every submission/approval/rejection, `GET /api/families/{family_id}/audit` exposes the trail. **Change history** button on People → Family Approvals opens a per-family-or-global timeline dialog.
- Feat: Approval delegation — Managers can name a delegate when filing leave. On approve, backend stamps `approval_delegate_to/from/until` on their user row. `/hr/pending-count` folds delegated items into the delegate's queue and returns `delegated_from[]`. `PortalTimeOff.jsx` shows the delegate picker for approver roles only.

## 2026-09-09 — iter 344b (approval bell · family queue · pending-guest checkout)
- Feat: `GET /api/hr/pending-count` (scoped to approver, self-excluded). `Layout.jsx` polls it and paints a red numeric pip on the HR sidebar icon.
- Feat: Family approval queue. `GET /api/families/pending-approvals` + `POST .../child/{id}/decide` + `POST .../guardian/{family_id}/{guardian_id}/decide`. Parents get an in-app notification when their submission is approved or rejected. New **Family Approvals** tab on `UnifiedPeoplePage` (only visible when the queue is non-empty).
- Feat: `PendingApprovalScreen` — every public event row now has a **Buy ticket** / **RSVP** button that deep-links to `/marketplace?event=<id>` so pending guests can complete checkout before admin approval.
- Route: `/tickets` alias → PublicBookingsPage.

## 2026-09-09 — iter 344 (guest portal lockdown · time-off self-service · HR crash fix)
- Fix: `HRPage.jsx` — `FileDown` was used on Timesheets tab but never imported (`ReferenceError` on tab click). Added to lucide-react import.
- Fix: Tasks weren't broadcasting to newly-assigned users on creation. `routers/tasks.create_task` now fires in-app notification + email (previously only edits notified).
- Feat: Guest portal security. `RouteGuards.jsx` gates pending accounts behind a new `PendingApprovalScreen` (public events browse + logout only). `STAFF_ROLES` set added so staff who happen to be parents never land on `/portal` by mistake. `PortalRoute` protects `/portal`. `PortalLayout` splits Staff vs Guest nav — guests can't reach Tasks/Chat/Expenses/Sales admin/Documents/Time-Off.
- Feat: `PortalFamily.jsx` — pending guests see a read-only banner + disabled buttons; approved guests get a review-notice banner. Backend `parent_add_child` / `parent_add_guardian` require approval, stamp `approval_status='pending'`, notify admins.
- Feat: HR — delete draft payslip. `DELETE /api/hr/payslips/{id}` restricted to `status=draft`. Red trash icon on draft rows.
- Feat: Time-off self-service. New `PortalTimeOff.jsx` (portal). `/hr/leave/types` opened to any authenticated user. `/hr/leave/requests POST` dispatches in-app notifications to Manager+/HR at the requester's location. `LeavePanel` in HR page: "Manage types" dialog (add/edit/delete leave types, colour, paid flag, default days) + "Set allocations…" (per-staff override).
- Feat: Calendar event edit restored `type`, `capacity`, `is_free` toggle + `price` (regression from events/calendar unification).
- Feat: Dashboard action items deep-link (`/tasks?filter=overdue`, `/tasks?filter=unassigned`, `/people?tab=pending`, `/access?filter=expiring`).


## iter 341 — 2026-02 — Badge QR clarity · Guest portal security

### Badges — QR + photo split (print-safe)
- `components/PrintableBadges.jsx`: `StaffBadge` and `ChildTag` no
  longer embed the photo INSIDE the QR. Both render two siblings:
  QR left, photo right. QR uses `qrStyle="squares"`, `ecLevel="M"`,
  solid `bgColor="#ffffff"` / `fgColor="#000000"` so it reads on any
  badge stock. Canvas size doubled (192/168 source) then scaled to
  display size with `image-rendering: pixelated` so 300 dpi print
  stays crisp.
- `ParentBadge` also switched to squares + white bg for consistency.
- `components/UnifiedBadge.jsx`: photo shrunk by ~2mm (108→100 wide
  and 148→140 tall on large; 76→68 wide and 108→100 tall on small).
  QR now white-bg/black-fg with pixel-perfect scaling. Prevents QR
  ever covering the face.

### Guest portal security hardening
- `routers/access.py::submit_guest_access_request` completely
  rewritten:
  * **Removed** the duplicate v2 route that shadowed v1 (both at the
    same path — dead code + extra attack surface).
  * **Rate limit**: 5 requests / IP / rolling 10 min (via
    `count_documents` on `client_ip`).
  * **Input validation**: name 2–120 chars; email regex + 254 cap;
    phone `[+\-\d\s()]` regex + 32 cap; purpose 500 cap; visit_date
    `^\d{4}-\d{2}-\d{2}$`.
  * **Atomic uses guard**: `$inc` with a `uses < max_uses` filter
    kills the TOCTOU race that previously let parallel submits
    overshoot the link's use cap.
  * **Idempotent guest lookup**: matches by email → phone before
    creating a new profile.
  * `client_ip` persisted on every request for audit.

### Tests
- `backend/tests/test_iter341_guest_access_hardening.py` — 1 test,
  4 scenarios: missing name → 400, bad email → 400, 6th submit
  from same IP → 429, and 8 parallel submits against max_uses=3 →
  exactly 3 succeed (no race overshoot).

## iter 339-340 — 2026-02 — Punch corrections · Period-based financial edit gate

### Punch corrections
- `PUT /api/hr/timesheets/{id}/entries/{index}` — edits a single
  kiosk punch's arrival/exit with a required `reason`. Rejects
  reversed timestamps.
- `DELETE /api/hr/timesheets/{id}/entries/{index}?reason=<>` —
  removes a bad punch. Reason required.
- Both endpoints re-roll `hours_worked` + `days_worked` from
  remaining entries and append to `punch_corrections[]` (capped at
  last 50) with before/after payloads + who/when.
- Frontend: TimesheetsPanel "Punches" button opens an entries table
  with inline Edit/Delete + correction log accordion.

### Financial edit gate is now period-based
- `routers/financial.py::_within_self_edit_window` no longer denies
  after 7 days.
- New async helper `_period_open_or_admin(doc, user)` layers
  `finance.setup.period_is_locked` on top of the creator check.
  Donations / expenses / their delete variants all use it, so a
  creator can amend or delete an entry any time BEFORE the fiscal
  period covering the entry's date is closed.
- Admins still bypass every gate.

### Tests
- `backend/tests/test_iter339_punch_and_period_edit.py` — 2
  scenarios: punch edit + delete rolls up hours; financial gate
  allows on open period, denies on locked, admin bypass.

## iter 338 — 2026-02 — Kiosk autofill · Per-day XLSX Daily Log

### Badge Autofill on Kiosk
- New `sync_kiosk_to_timesheet(staff_id, action, when_iso,
  location_id)` in `backend/routers/hr.py`.
- Hooked into `kiosk_checkin` + `kiosk_pin_checkin` in
  `routers/events.py`: any staff (with active `hr_salaries`) who
  scans in at a kiosk gets an entry appended to the current pay
  period's timesheet; scan-out closes it, hours + days auto-roll.
- Non-payroll members silently skipped. Stale open punches (>12h
  idle) are auto-closed at +8h so forgotten checkouts don't wreck
  the week. Timesheet marked `source='kiosk_autofill'`,
  `status='draft'` awaiting HR review at period end.
- `_current_period_for_location(location_id)` picks the right
  period label from HR settings (monthly / biweekly / weekly).

### Per-day XLSX Daily Log
- `backend/routers/hr_timesheet_templates.py::timesheet_template`
  now creates a second sheet "Daily Log" with per-staff × per-day
  rows (14 days for biweekly, full month for monthly). Columns:
  Staff Name | Badge | Date | Arrival | Exit | Hours | Notes.
- Hours cell is an Excel formula: `=IF(AND(D<>"",E<>""),
  IF(E<D,(E-D+1)*24,(E-D)*24),"")` — handles overnight wrap.
- `timesheet_upload` now reads the Daily Log sheet, sums hours +
  days per badge, and uses them as fallback when the Summary
  Hours Worked / Days Worked cells are blank. Notes get a
  `[hours from Daily Log]` tag so directors know which source
  fed the number.

### Tests
- `backend/tests/test_iter338_kiosk_and_daily_log.py` — 5
  scenarios in one asyncio.run: kiosk create timesheet on check-in,
  close-and-rollup on check-out, non-payroll silent skip, XLSX
  template contains Daily Log sheet, upload falls back to Daily
  Log when Summary is blank.

## iter 337 — 2026-02 — Overtime · Hours-on-Timesheet · XLSX template · Payslip wage breakdown

### Overtime tier
- `routers/hr.py::_compute_base_gross` for `wage_type='hourly'`
  splits hours at `ot_threshold_hours` (weekly, scales with the
  period's week-count) into regular + OT slices, paying OT at
  `rate × ot_multiplier` (default 1.5). Details string shows the
  split (`10,000 × 80h reg + 10,000 × 1.5× × 10h OT`).
- `create_salary` accepts `ot_threshold_hours` + `ot_multiplier`;
  `update_salary` allowed-list expanded.

### Hours on Timesheet
- `submit_timesheet` accepts optional `hours_worked` (0-1000). Doc
  now persists it. `generate_payslips` and `preview_payslips` merge
  hours from approved timesheets and forward them to
  `_compute_base_gross`, replacing the days × 8h fallback.

### XLSX template + upload
- New `backend/routers/hr_timesheet_templates.py`:
  * `GET /api/hr/timesheets/template?period=<>` — returns an XLSX
    seeded with every active salary (name, badge, wage type, rate)
    plus 5 blank rows for casual workers and a signature/HR-approval
    line. Instructions sheet included.
  * `POST /api/hr/timesheets/upload?period=<>` — parses the same
    format, matches rows by badge_number (fallback: case-insensitive
    name), creates timesheet drafts with `status='submitted'` +
    `source='xlsx_upload'`. Idempotent re-uploads reuse the existing
    draft for the same staff+period.
- Router registered in `server.py` right after the main HR router.

### Payslip PDF wage breakdown
- `hr_payslips` docs persist `wage_type` + `wage_details` at
  generation time. `_generate_payslip_pdf_bytes` prints a "Wage
  breakdown: …" line under the header for anyone with the field
  populated. Rate type also shown in the meta grid.

### Frontend
- HR Salary form (`HRPage.jsx`) gains Rate Type picker (already in
  iter 336) plus OT threshold + multiplier fields shown only when
  `wage_type='hourly'`.
- TimesheetsPanel: Log-for-Staff dialog adds an "Hours worked"
  field. New "Sheet up/download" toolbar button opens an XLSX
  dialog: pick a period, download the pre-filled blank sheet, hand
  it out on paper, then re-upload the completed file — HR sees a
  per-row created/skipped report inline.

### Tests
- `backend/tests/test_iter337_ot_hours_xlsx.py` — end-to-end: OT
  math (with & without threshold), hours-worked timesheet →
  preview → OT-adjusted gross, XLSX template contents, XLSX upload
  matching by badge_number.

## iter 336 — 2026-02 — Per-salary wage types

### `_compute_base_gross(sal, period, working_days, days_worked, hours_worked)`
- New helper in `backend/routers/hr.py` that picks the right math
  based on the salary's `wage_type`:
  * salary / monthly → monthly_base × pay_frequency proration
  * daily    → daily_rate × days_worked
  * hourly   → hourly_rate × hours_worked (days × 8h fallback)
  * weekly   → weekly_rate × (period_days / 7)
  * biweekly → biweekly_rate × (period_days / 14)
- Returns `(gross, human_details_string)` so the preview table can
  show `60,000 × 10 days` under the number.
- Also exposes `_period_span_days(period)` for weeks-in-period math.

### `_generate_payslips_for` + `preview_payslips`
- Both endpoints call `_compute_base_gross` instead of the previous
  `monthly_base × proration_factor` shortcut.
- Unpaid-leave proration and days-worked shortfall blocks are skipped
  when `wage_type` ∈ {daily, hourly} — the base_gross already reflects
  actual units, so re-applying would double-deduct.
- Preview response gains `wage_type` and `wage_details` fields.

### `update_salary` allowed list
- Adds `wage_type`, `hourly_rate`, `daily_rate`, `weekly_rate`,
  `biweekly_rate` so directors can tweak rate type / rate on
  existing salaries (with full audit-history capture).

### Salary form UI
- `HRPage.jsx` salary form gains a Rate Type picker (Monthly Salary /
  Hourly / Daily / Weekly / Biweekly) alongside Pay Frequency.
- Amount label auto-updates ("Hourly Rate *", "Daily Rate *", etc.)
  with a contextual helper line explaining how the number is applied
  per period.
- Save handler now writes the correct `hourly_rate` / `daily_rate` /
  `weekly_rate` / `biweekly_rate` field alongside `base_salary` so
  legacy code reading `base_salary` still sees a value.

### Preview dialog
- Gross column now shows the wage breakdown below the amount
  (e.g. `60,000 × 10 days`) so directors can eyeball proration
  correctness at a glance.

### Tests
- `backend/tests/test_iter336_wage_types.py` — 6 scenarios: daily,
  hourly, weekly, biweekly, monthly (regression), and a live preview
  integration check confirming a daily 60,000 UGX × 10 days === 600,000.

## iter 335 — 2026-02 — Payroll preview · Anchor nudge · PDF coverage line

### `/hr/payslips/preview` dry-run
- `backend/routers/hr.py` adds `POST /hr/payslips/preview` that returns
  every staffer's computed gross / allowances / deductions / net for the
  picked period WITHOUT persisting. Reuses the identical math from
  `_generate_payslips_for` so preview never drifts from generate.
- Response also flags `already_generated: true` for anyone whose
  payslip already exists in that period, so the UI can grey-out
  "will skip" rows.

### Generate dialog gains a Preview step
- `pages/HRPage.jsx` Generate Payslips dialog is now two-step:
  Preview → Draft. Preview surfaces a table with gross/net per
  staffer plus a totals footer ("Total net pay (N new payslips)").
  Existing payslips render at 50% opacity with a "Skipped" chip.

### Anchor nudge for biweekly / weekly
- Switching HR Settings frequency to weekly/biweekly with no
  `next_pay_date` pre-fills the coming Wednesday (or the configured
  `payday_weekday`) and toasts the admin the picked date so they can
  fine-tune.

### Payslip PDF coverage line
- `_generate_payslip_pdf_bytes` now parses the canonical period label
  and prints "Covers work from <start> to <end> (<N weeks/1 month>)"
  under the payslip header. Works for both `YYYY-MM` (monthly) and
  `YYYY-MM-DD_YYYY-MM-DD (Www-Www)` (biweekly/weekly) formats.

### Tests
- `backend/tests/test_iter335_preview_and_pdf.py` — asserts the
  preview endpoint returns the correct gross/net WITHOUT writing to
  `hr_payslips`, and verifies the payslip PDF HTML contains the
  coverage line for a biweekly period.

## iter 334 — 2026-02 — Biweekly payroll UX cleanup

### Period labels reflect the real span
- `routers/hr.py::_biweekly_period` now emits `(Www-Www)` for windows
  that straddle two ISO weeks. Every biweekly period does — so staff
  will always see the correct span instead of a lone `(W38)` that
  reads as a single week's pay.

### Settings UI removes the confusing day-of-month picker
- `pages/HRPage.jsx` hides "Payday (day of month)" whenever pay
  frequency is anything other than `monthly`. A dashed placeholder
  clarifies that biweekly/weekly cadences are anchor-driven from
  Next Pay Date. Next Pay Date shows a red required hint if left
  blank on non-monthly setups.

### Backend guardrail prevents silent fall-through
- `/hr/payslips/upcoming-paydays` now raises 400 with an actionable
  message if a weekly/biweekly campus is missing `next_pay_date`.
  Previously it silently defaulted to a stale day-of-month anchor
  and produced wrong periods.

### Payday picker window explainer
- Generate Payslips dialog surfaces "Covers work performed from
  <start> to <end> (2 weeks)" next to the picked biweekly payday so
  the window/amount relationship is obvious.

### Tests
- `backend/tests/test_iter334_biweekly_period_label.py` — verifies
  the new label format and re-checks the screenshot amounts
  (600k → 276,923.08; 400k → 184,615.38; 75k → 34,615.38) match
  the 12/26 biweekly proration.

## iter 333 — 2026-02 — Role persistence · Live call ringing · Console departments · Sponsor directory hygiene

### Role edits persist
- `components/admin/UserEditDialog.jsx`: primary-role Select clears the
  `is_admin` toggle on change. Previously the admin-tier fold-back in
  `AdminPage.saveEdit` kept overwriting the picked role with
  `'admin'` because `is_admin` was stuck true from hydration.

### Live incoming-call ringing
- New `components/IncomingCallModal.jsx` mounted from `Layout.jsx`.
  Subscribes to the existing `incoming_call` WS broadcast, plays a
  soft ringtone, and pops Answer / Reject over any page.
- Answering navigates to `/comms?call=<id>&caller=<id>&answer=1` so
  the RTCPeerConnection plumbing on the Comms page picks up the offer
  without renegotiating.

### Console departments in Location editor
- `pages/LocationsPage.jsx` now imports `departmentsApi` and, when
  editing an existing location, fetches its console-managed
  departments (`location_id=<loc.id>`) into a read-only chip list.
- Legacy free-text departments still render below with an amber
  "migrate these" banner. New locations show a hint asking the admin
  to save first, then reopen to manage cost centres from the Admin
  console.
- Added `data-testid="manage-departments-link"` linking to
  `/admin?tab=departments`.

### Sponsor directory hygiene
- `routers/social_work.py::_upsert_external_sponsor_guest` no longer
  auto-creates guest rows. Lookup order now: `db.users` (by email) →
  `db.members` (by email or phone) → `db.guests` (any kind, by email
  → phone → name).
- Match found → backfill `is_sponsor`, phone, notes, updated_at
  without touching `kind` or `name`.
- No match → return None and let the sponsor stay purely on the
  case's `sponsor_manual` object. People/Guests directory stays
  clean.

### Tests
- `backend/tests/test_iter299_sponsor_no_autopeople.py` — asserts
  no-match / user-match / guest-match branches behave correctly and
  no stray guest rows leak into the directory.

## iter 332 — 2026-02 — Social Work auto-populate + Notes chronology

### Auto-populate case Family/Education/Medical from reviews
- `routers/social_review_forms/child_sync.py` gains
  `_apply_review_to_case(child_id, kind, data, fields, review_id)`
  called from `_apply_review_to_child` after the child doc updates.
- Mirrors the latest review's structured fields onto the active
  `db.social_cases` document so the `CaseDetailDialog` reads fresh
  values without staff retyping.
- Writes a `_field_sources[fieldName] = {review_id, review_date, kind,
  at}` map + a rolling `_change_log[]` (last 20 entries) on each
  section so counsellors can audit exactly which review overwrote
  which value.
- welfare_visit → family; school_progress → education (with
  prev→new pairs); medical_exam → medical.
- Idempotent — re-saving the same review updates the source stamp but
  never DELETES existing fields.

### Frontend source pills + change-log dialog
- `pages/SocialWorkPage.jsx` renders `SourceBadge` (`from home visit
  YYYY-MM-DD`) inline next to every auto-populated Family / Education
  / Medical field. `ChangeLogButton` opens a per-section audit dialog.
- A one-line emerald banner appears at the top of Family / Education
  when at least one auto-populated field is present, telling
  counsellors "edit and Save to overwrite".

### Notes chronology "New" pill
- Notes remain newest-first (existing behaviour). Unseen notes get an
  animated green `New` pill + emerald ring + light shadow to visibly
  rise above the chronology.
- Seen state stored per case in `localStorage`
  (`sw:seen_notes:<caseId>`). Clicking a note marks it seen; the pill
  clears immediately.

### Tests
- `backend/tests/test_iter298_case_autopop.py` — direct calls to
  `_apply_review_to_case` verify welfare / school / medical +
  idempotent re-runs (all four scenarios in a single test to share
  the motor event loop).

## iter 331 — 2026-02 — Social Work merge · Donation payer filter · Seed COA 4005

### Social Work tabs merged
- `pages/SocialWorkPage.jsx` `CaseDetailDialog` tabs collapsed from 11
  to 8 by folding `medical` → **Family & Medical**, `notes` → **Goals &
  Notes**, `school_reviews` → **Education & School**.
- Achieved by re-tagging the secondary `TabsContent` blocks with the
  parent's `value` — Radix mounts every matching content section,
  giving one continuous canvas per subject. Each secondary block shows
  under a `border-t` divider with a `Heart` / `ClipboardList` /
  `GraduationCap` section heading so counsellors keep their bearings.
- No content was deleted or moved; all existing state hooks and
  actions keep working unchanged.

### Donation payer-type filter
- `GET /api/financial/donations` now accepts `?payer_type=` (`sponsor` |
  `parent` | `org` | `external`). Backwards-compatible: legacy rows
  without `payer_type` are matched by mirror `type` (`sponsorship` →
  sponsor, `parent_contribution` → parent) so historical data slots
  in without a migration.
- Verified end-to-end via curl: `?payer_type=parent` returns the
  parent-contribution row from iter 330 tests; `?payer_type=sponsor`
  returns the sponsor row.

### Seed COA `4005 Parent Contributions Income`
- Added to `SEED_ACCOUNTS` in `routers/finance/_common.py` so new
  campuses ship with the parent-vs-sponsor income split without a
  manual step. `add_case_payment` already prefers 4005 with a
  fallback to 4000, so this closes the loop.

## iter 330 — 2026-02 — Sponsor↔Parent payments · Slot picker · Scanner deep-link

### Sponsor vs Parent payment routing (backend)
- `POST /api/social-work/cases/{id}/payments` now inspects `source`
  and derives a `payer_type` (`parent` / `sponsor` / `org` / `external`).
- **Parent / guardian contributions** are classed as `child_support`
  income and posted to `4005 Parent Contributions Income` (fall back
  to `4000` if 4005 hasn't been seeded), so campus P&L cleanly
  separates external sponsor gifts from family contributions.
- Every entry now carries the child's `location_id` AND
  `sublocation_id` on the payment row + mirror row + JE so campus
  GL and sublocation rollups both pick it up.
- Mirror donation row's `type` becomes `parent_contribution` (vs
  `sponsorship`) for parent payers; JE `source` becomes
  `parent_contribution`.
- Verified via curl: parent JE tagged `source=parent_contribution`,
  sponsor JE tagged `source=social_donation`, both on `loc_001`.

### POS cart slot picker (frontend)
- `SalesPortalPage.jsx` cart line items now render a date + start-time
  + end-time trio when the product carries `resource_id`. Editing any
  field updates the cart state so the sale POST ships the operator's
  picked slot instead of the default 14:00–15:00.

### Ticket scanner deep-link (frontend)
- `TicketScannerPage.jsx` result card now surfaces `event.event_date`
  (localised) and `event.location_name / venue / location_id` beneath
  the admit banner. Test IDs `ticket-scan-event-date` and
  `ticket-scan-event-venue` for automation.

## iter 329 — 2026-02 — Ticket Scanner page + marketplace product pickers

### Backend — ticket redemption endpoints
- `routers/event_tickets.py` gained a second `APIRouter`
  (`tickets_router` at `/api/tickets`) exposing:
  - `GET /api/tickets/{id}` → returns `{ticket, event}` with a minimal
    event summary so the scanner UI can label the door.
  - `POST /api/tickets/{id}/redeem` → marks the ticket `status="used"`
    and stamps `used_at / used_by / used_by_name`. 409 with the
    original redemption timestamp if already used; 410 if voided.
- Registered in `server.py`.

### Frontend — `/ticket-scanner` page
- New `pages/TicketScannerPage.jsx` (behind `COORDINATOR_PLUS` guard):
  - Camera QR scan via `html5-qrcode` (extracts a `tkt_[a-zA-Z0-9]+`
    from any decoded string so both bare ids and URLs work).
  - Manual `tkt_...` input for keyboard-only workflows.
  - Persistent result card (green / amber / red / red) that summarises
    the outcome (`Admit one`, `Already used at …`, `Void`, `Not a
    valid ticket`) so door staff can double-check before waving the
    next family in.
- App.js route + Layout sidebar entry + route-guard rule added.

### Frontend — marketplace product linkage
- `SalesPortalPage.jsx` product-manage dialog gained two dropdowns:
  **Link resource** (bookable, non-consumable) and **Link event**
  (public, non-cancelled). They're mutually exclusive — picking one
  clears the other. Helper text confirms what will happen at sale time.
- `addToCart` now, when a product carries `resource_id`, attaches a
  default booking slot (today, 14:00–15:00) to the cart line item so
  the sale POST passes the fields the auto-booking code in
  `create_sale` needs.
- Verified end-to-end via curl: lookup / redeem / double-redeem 409 /
  bogus id 404.

## iter 328 — 2026-02 — Marketplace ↔ resource bookings + event tickets

### Product model
- Extended `ProductCreate` / `ProductUpdate` (`routers/products.py`) with
  two optional links:
  - `resource_id` → any sold unit of this product auto-creates a
    booking on the linked resource.
  - `event_id` → each sold unit auto-issues one `event_tickets` row
    tied to the sale.

### Sale flow
- `create_sale` (`routers/sales.py`) now, after the sale doc is
  persisted and stock decremented:
  1. Fetches every referenced product in a single query.
  2. For `resource_id` products: reads `booking_date / booking_start_time /
     booking_end_time` off the line item, runs `check_booking_conflict`
     (skips gracefully on conflict, logged) and writes a `bookings` row
     tagged `source="marketplace_sale"`.
  3. For `event_id` products: writes one `event_tickets` row per unit
     sold, tagged `source="marketplace_sale"`.
  4. Writes both id arrays back onto the sale as `linked_booking_ids` /
     `linked_ticket_ids` so the receipt UI can deep-link.
- Failures at this step are logged but never roll back the sale —
  the sale record is already committed.

### Two-way lock (staff booking ↔ marketplace)
- Because marketplace-created bookings share the `db.bookings`
  collection with staff-created ones, the existing staff booking
  dialog's `check_booking_conflict` naturally blocks overlapping
  slots. Verified end-to-end via curl: sale-created booking at
  14:00–16:00 blocks a subsequent staff POST at 15:00–17:00 with a
  409 that references the sale's window.

## iter 327 — 2026-02 — Resources kind tabs + select-all

### Kind filter tabs
- Added a segmented control on `pages/ResourcesPage.jsx` above the grid:
  **All** (default), **Bookable**, **Consumable**, **Unbookable**. Each
  tab shows a live count and combines with the existing search box and
  type stat-card selector for compound filtering.
- Logic:
  - `bookable` = `is_bookable && !is_consumable`
  - `consumable` = `is_consumable`
  - `unbookable` = `!is_bookable && !is_consumable`

### Select all
- New `Select all (N)` checkbox next to the tabs. Selects every row in
  the current filter view (respects search + kind + type). Supports the
  indeterminate visual state via `ref.indeterminate` when only some
  filtered rows are selected. Feeds straight into the existing
  `BulkActionBar` (export / delete / bulk barcode print).

### Booking lock (staff + public)
- Verified: `POST /api/bookings` already runs `check_booking_conflict`
  with a 1-hour buffer for *every* incoming request — staff dialog, the
  public bookings page, and the `ResourceViewPage`. No additional
  changes required at that layer.
- Marketplace side: the `sales` / marketplace flow does not currently
  carry a `resource_id`, so wiring a two-way marketplace ↔ resource
  lock needs the marketplace itself to first reference resources.
  Deferred to a follow-up turn.

## iter 326 — 2026-02 — COA bulk import + Fair Alerts wipe

### Chart of Accounts — CSV / XLSX bulk import
- **Backend**: `POST /api/finance/chart-of-accounts/bulk-import` accepts
  `{accounts: [{code, name, type, bank_subtype?, is_cash?}]}` and returns
  `{created_count, skipped_count, invalid_count, created, skipped, invalid}`.
  Existing codes (in the DB or duplicated within the payload) are skipped
  so re-uploading the same file is safe. Max 500 rows per request.
- **Frontend**: `CoaImportDialog` on the CoA panel parses `.csv` via
  `papaparse` and `.xlsx` via `xlsx` client-side, normalises header casing,
  previews up to 200 rows in a table, then POSTs to the bulk endpoint.
  Shows a diff-style result summary with expandable "invalid" and
  "skipped" details. Ships with a "Download template" button.
- Verified via curl: 3/4 rows created on first upload, all 2 skipped on
  re-upload (idempotency confirmed).

### Fair Alerts feature wiped
- Deleted `backend/routers/fare_alerts.py` and `frontend/src/pages/FareAlertsPage.jsx`.
- Removed `_run_fare_alerts_loop` from `scheduler.py` and its `create_task`
  in `server.py` startup.
- Removed `fare_alerts` collection indexes from `db_indexes.py`.
- Removed `/fare-alerts` route from `App.js` and the sidebar entry from
  `Layout.jsx` (both nav item and route-guard rule).

## iter 325 — 2026-02 — Finance entry: campus + department fields (auto-prefill)

### Backend
- `post_journal_entry` (`routers/finance/_common.py`) now accepts
  `department_id`. Persisted on `finance_journal_entries.department_id`
  so Dept P&L rollups pick manual JEs up alongside expense allocations.
- `/api/finance/transactions/expense` and `/income`
  (`routers/finance/transactions.py`) both accept `department_id`
  optional in the body and forward it to the JE.

### Frontend
- `QuickPostDialog` on `pages/FinancePage.jsx` gained two new fields:
  required **Campus / sub-location** and optional **Department**.
  Sub-locations for the picked campus are shown indented under it.
  Departments refresh whenever the campus changes.
- Both fields auto-prefill from the current user (`active_campus_id` +
  first entry in `department_ids`). Small helper text shows
  "Prefilled from your active campus / primary department" whenever
  the current value matches the default so users know why it's set.
- Verified end-to-end via curl: POST returns a JE with
  `department_id` set; the value survives round-trip through
  `/api/finance/journal`. Backend now returns 400 when `location_id`
  is missing, matching the pre-existing enforcement.

## iter 324 — 2026-02 — Reliability sweep (React #31, task persistence, notifications, boards perf)

### React error #31 (`{name, color}` rendered as child)
- Fixed label rendering in `pages/kanban/CardDetailDialog.jsx` and
  `pages/kanban/KanbanCard.jsx` — a label can be either a legacy string
  colour (`"#3b82f6"`) or the newer `{name, color}` object. The old
  `{lbl.name || lbl}` fallback rendered the object when `name` was an
  empty string (the shape produced by toggling a colour without typing
  a name), which is what triggered the crash on production /boards.

### Tasks disappearing after creation
- `TasksPage.addCard` used to schedule `setTimeout(() =>
  fetchBoardDetail(), 300)` after POST. That refetch raced against the
  local optimistic swap and, in most attempts, wiped the just-added
  card off the UI. Removed the delayed refetch — server response is
  already merged into state.

### Calendar
- Default `taskScope` in `CalendarPage.jsx` changed from `'mine'` to
  `'campus'` so tasks with a due date show up without the user having
  to be in `assignees` / `created_by`. Users can still toggle back.

### Notifications persistence
- `GET /api/notifications` now defaults to unread-only. Explicit
  `?include_read=true` reveals the full history. Cleared notifications
  no longer resurface after re-login or redeploy.

### Admin/Boards page timeouts
- `GET /api/boards` was doing N+1 `count_documents` calls (one for
  lists, one for cards, per board). Replaced with two
  `aggregate($group)` pipelines so latency is O(1) round-trips rather
  than O(N).

### Cleanup
- Deleted the unreached legacy `FinancialPage.jsx`; `FinancePage.jsx`
  is now the single Finance surface.

## iter 323 — 2026-02 — Sub-location budget UI + Dept P&L drill-down

### Sub-location budget UI (last-working-item P0)
- New **Budgets** tab on Finance (`/financial`) with
  `SublocationBudgetsPanel`: inline editable hard-cap input per
  sub-location; blank + Save clears the cap, otherwise the value
  overrides the auto-rolled department sum on Dept P&L rollup strip.
- Uses `sublocationsApi.setBudget` → `PUT /api/sublocations/{id}/budget`
  (already wired last iter). Verified full flow via browser: panel
  renders 1 row (`Test Kitchen`) with `Auto-rollup` placeholder, save
  button toggles between Saved/Save on input change.

### Dept P&L drill-down (P1)
- Backend: `GET /api/reports-department/{department_id}/entries` — one
  audit view of every entry that rolled into a department's totals in
  the given window. Sources: `expenses.department_id`,
  `expense_allocations` (payroll splits, joined to staff name), and
  `donations.department_id` (optional revenue dimension). Response
  includes `entries` (sorted by date DESC) and `totals: {revenue,
  expense, net}`.
- Frontend: cards on `DepartmentPnlTab` are now clickable; a dialog
  opens with rev/exp/net summary strip and a scrollable table of
  contributing entries, each tagged with a coloured `Badge`
  (`donation` / `payroll` / `expense`). Test IDs: `dept-drill-modal`,
  `drill-entry-*`, `drill-total-{revenue,expense,net}`,
  `drill-close-btn`.
- Client hook: `departmentsApi.entries(id, {date_from, date_to})`.

### Housekeeping
- Fixed a stale `departmentsApi` import in `AdminPage.jsx` (lint
  blocker introduced last iter).
- Added Budgets + Dept P&L as tabs on the ACTIVE `FinancePage.jsx`
  (route `/financial`). Prior iter's edits landed on the legacy
  `FinancialPage.jsx` which is unreached; left intact for now.

## iter 322 — 2026-02 — ASGI middleware fix + Dept P&L tab + Payroll allocation strip + Sub-location budget

### Middleware Fix (ROOT CAUSE OF ALL PREVIOUS 307 / RuntimeError FLAKES)
- Rewrote `SecurityHeadersASGI` + `RateLimitMiddleware` as pure ASGI
  classes (`__call__(scope, receive, send)`) — bypasses Starlette's
  `BaseHTTPMiddleware` `dispatch_func` wrapper that was raising
  `RuntimeError: No response returned` under load in the preview
  container. Verified 8/8 sequential requests → HTTP 200, security
  headers preserved (`x-frame-options`, `x-content-type-options`,
  `referrer-policy`).
- Kept `kiosk_role_guard` as `@app.middleware("http")` because it
  needs the parsed `Request` and always returns a Response cleanly
  (never hits the buggy code path).

### Department P&L Tab (Financial → Dept P&L)
- `components/DepartmentPnlTab.jsx` — date-range picker + campus/sublocation
  rollup cards + per-department grid with budget-progress bars, revenue /
  expense / net triad, and expand-to-see-details (run-rate + budget headroom).
- Wired into `FinancialPage.jsx` as the last tab (`data-testid="tab-dept-pnl"`).
- Reads `GET /api/reports-department/pnl?date_from&date_to`.

### Payroll Allocation Info-Strip
- New backend endpoint `GET /api/hr/payslips/{id}/allocations` — returns
  the split rows enriched with department name + colour.
- `HRPage` payslip history dialog opens with a single Promise.all: the
  history + allocations. Renders a green "Department funding split"
  strip on paid payslips showing each department's amount, currency,
  and percentage. Read-only visual, doesn't touch the aggregate JE.

### Sub-location Budget Editor
- New router `sublocations_budget.py`:
  - `GET /api/sublocations` — lightweight list (id, name, location_id, budget).
  - `PUT /api/sublocations/{id}/budget` — `{budget: number | null}`.
    Passing null clears the hard cap and falls back to the auto-rolled-up
    department-sum on Department P&L.
- Frontend client `sublocationsApi.setBudget(id, budget)` added.
- UI editor is a small follow-up (Finance → Budgets tab).

### Verified end-to-end
- `GET /api/reports-department/pnl` × 8 → 200/200/200/200/200/200/200/200
- Security headers survive middleware rewrite.
- Payslip allocations endpoint returns 404 on unknown id, 200 on real.
- Sub-locations endpoint returns `[]` on empty collection.
- All frontend files parse under `@babel/parser`.


## iter 321 — 2026-02 — Split-aware payroll + Dept guard + Bulk tag + Dept P&L

### Split-Aware Payroll
- `hr.pay_batch_payslips` now fans each paid payslip's net across the
  staff's active-salary `department_splits`. Rows land in a new
  `expense_allocations` collection: `{id, source: 'payslip', payslip_id,
  staff_id, department_id, location_id, amount, currency, pct, date}`.
- Aggregate expense JE still posts as a single line so cash-flow and
  bank reconciliation stay unchanged; departmental P&L reads the
  allocation table separately.

### Dept Deactivation Guard
- `PUT /api/departments/{id}` with `active: false` now returns HTTP 409
  with structured detail `{users_tagged, active_salaries, unpaid_expenses}`
  when live references exist. Set `force: true` on the payload to bypass
  after the admin has confirmed via the warning dialog.
- New `GET /api/departments/{id}/usage` returns counts + `safe_to_deactivate` flag.
- New `POST /api/departments/{id}/reassign` `{target_id}` migrates
  users' `department_ids`, salaries' `department_ids` + `department_splits`,
  expenses' `department_id`, and `expense_allocations.department_id`.
- Frontend `DepartmentsManager.remove` now peeks at usage before
  confirming, catches 409, and prompts for a reassign target.

### Bulk Tag Users
- `POST /api/admin/users/bulk-department` `{user_ids[], department_id, mode: 'add'|'replace'}`.
- Frontend bulk dialog gains an "Assign Department" action + mode
  toggle (Add keeps existing tags, Replace clobbers).

### Department P&L Report
- New `routers/reports_departments.py`
  `GET /api/reports-department/pnl?date_from=&date_to=&location_id=`.
  Aggregates:
  - `expenses.department_id` (direct tags)
  - `expense_allocations` (split-aware payroll)
  - `donations.department_id` (revenue side)
  Returns per-department revenue, expense, budget, net, `run_rate_monthly`
  (extrapolated to 30 days), and `budget_used_pct`. Also `rollups.by_sublocation`
  and `rollups.by_location` — sub-location & location budgets and expenses
  are automatically summed from their child departments.
- `departmentsApi.pnl(params)` client added.

### Verified end-to-end
- `GET /api/reports-department/pnl` → HTTP 200 with structured
  `{ period, departments, rollups: { by_sublocation, by_location } }`
- `POST /api/admin/users/bulk-department` → 400 on empty body with clear
  `user_ids and department_id required` message; valid body tags N users.
- `GET /api/departments/{id}/usage` returns tagged / salaries / unpaid counts.
- Deactivate with refs → HTTP 409 with structured detail; `force: true` → 200.

### Deferred for future turns
- Reports Departments tab UI (endpoint ready; component wire-up next slice).
- Sub-location `budget` field editor UI (backend rollup already computes
  from child departments; admin-editable budget field on sub-locations is
  a small follow-up).


## iter 320 — 2026-02 — Departments as cost centres (Option B) + Cross-Campus Move

### Backend
- New `routers/departments.py` (`GET/POST/PUT/DELETE /api/departments`).
  Model: `{id, name, description, location_id (req), sublocation_id?,
  color, budget, active}`. Campus-scoped list via `get_campus_filter`.
  Manager+ can create in own campuses; system_admin bypasses. Hard-delete
  refused while any user is tagged.
- `deps.default_creation_location(user, provided)` — main-first policy
  helper. Wired into `events.create_event`, `products.create_product` +
  pricelists, `approvals` workflows + requests, `funds` requests, and
  `scheduling` shifts. Multi-campus records now land at the user's MAIN
  campus by default, never scattered across whichever campus they've
  switched to.
- `admin.py ACCOUNT_FIELDS` now whitelists `department_ids` — multi-dept
  tagging on users (parallels `location_ids`).
- `hr.create_salary` + `update_salary` accept `department_ids` and
  `department_splits` `[{department_id, pct}]`. Splits validated to sum
  to 100 client-side + server-side (400 on mismatch). Static per salary
  record; freely re-editable, each new payslip inherits current split.
- `financial.ExpenseCreate` now takes structured `department_id` /
  `department_ids` / `department_splits`; legacy `department` string
  preserved for spreadsheet importer + old reports.

### Frontend
- **New reusable** `CrossCampusMoveDialog` (Events / Boards / Products
  via `location_id`; Tasks via board-picker grouped by campus). Admin
  action wired into EventsPage detail, ProductsPage row menu, TasksPage
  board header, and CardDetailDialog "Move to another board / campus".
- **New** `components/admin/DepartmentsManager` — chip-based CRUD living
  in Admin → System Console → Departments tab. Colour swatch, optional
  sub-location, budget, active toggle, soft/hard delete.
- `UserEditDialog` — new `UserDepartmentPicker` sub-component replaces
  the free-text Department field with a chip-based multi-select filtered
  to the user's assigned campuses; keeps legacy `department` string in
  sync with first pick. Hydration bug also fixed: `is_medical`,
  `is_resident`, `has_restricted_access`, `resident_location_id`,
  `is_guest`, `extension`, `security_*`, `badge_id`, `photo_url` now
  seed into `editForm` on open, and hidden `underlying_role` preserves
  system_admin across admin-tier toggles.
- `HRPage` salary form — multi-dept chip picker + funding-splits editor
  (Split-evenly button + per-department % input + live total validator
  turns red/green on 100). Hydrates on edit, resets to `{ department_ids:
  [], department_splits: [] }` on close.
- `FinancialPage` expense form — Department dropdown pulled from the
  real `departmentsApi` (falls back to legacy text input when no
  departments exist yet). Stores `department_id` (id) alongside legacy
  `department` (name string) so reports keep working.
- `TasksPage` — board header chip now reads "Board lives in: <campus>"
  with a `MapPin` glyph; Create Board dialog shows a live "Creating in:
  X" pill. `addCard` fully optimistic (temp id → swap on server response
  → rollback + toast on failure).
- `EventsPage` — Add Event dialog carries a "Creating in: <campus>" pill;
  `handleAdd` now inserts optimistically before `fetchEvents()`.
- **HR reset** moved out of HRPage and into Admin → System Console →
  Data & Backup (`HrResetCard`), sitting next to `FinanceResetCard`.
  Reset filter for `hr_payslips` now catches records stamped with
  either `location_id` or `payroll_location_id` (`$or`).
- **Payslip generation** is now payday-driven — new backend endpoint
  `GET /api/hr/payslips/upcoming-paydays` returns the next N paydays
  computed from `hr_settings` (frequency + anchor + weekday snap). The
  Generate dialog is a Select of those paydays instead of a plain month
  input, so weekly / bi-weekly cadences work end-to-end.
- **HR settings Pay Run Weekday** `<Select.Item value="">` crash fixed
  (Radix forbids empty-string values) — sentinel `__none__` mapped back
  to `null`.
- **Tasks-on-Calendar** — `list_tasks` no longer drops the "own boards /
  tagged boards / assigned-task boards" escapes when an active campus
  is pinned. Multi-campus admins now see their due-dated tasks on the
  Calendar again.

### End-to-end verified on preview
- 60/40 salary split created, persisted, and re-edited to 70/30 via
  `PUT /api/hr/salaries/{id}` — round-trip proven on live DB.
- Bad split (55/40) rejected server-side with a clear 400 detail.
- User `department_ids` tag round-trips through `PUT /api/admin/users/{id}`
  and `GET /api/admin/users/{id}`.
- Cross-campus move round-trips for Events, Boards, Products, Tasks
  (task moves via `board_id + list_id` swap on `PUT /api/tasks/{id}`).

### Recommended next slice (deferred, not yet built)
1. **Split-aware payroll auto-expense**: when a paid payslip auto-posts
   its expense JE, split the amount across the salary's
   `department_splits` so each department's P&L takes its share.
2. **Department P&L report**: budget vs actual, run-rate, drill-down.
3. **Bulk tag** action on user list (assign N users to a department).
4. **Warning on department deactivation** when live salaries or expenses
   still reference it.


## iter 314 — 2026-02 — Badge QR: nudged down + shrunk one step

Screenshot iteration feedback: the QR at 108 × 108 was too wide, chopping
the tail of long first names ("Silvester" → "Silvest…"). It also sat
vertically centred, which meant the QR floated above the photo's bottom
edge instead of feeling anchored to it.

- QR shrunk **108 → 92 (large)** and **78 → 68 (small)** so the left
  column gets ~16 px more breathing room. Long first names now fit
  without the ellipsis.
- QR alignment moved from `center` to `flex-end` with a small
  `marginBottom`, so it lands **flush with the photo's bottom** —
  reads as anchored to the badge rather than floating.
- Screenshot-verified: "Admin" first name now shows in full, QR sits
  lower next to the photo.

## iter 313 — 2026-02 — Expense deep-links + badge polish (crown → star, QR cleaner)

### Expense bell deep-links
- `routers/financial.py` — approve + reject writes now use link
  `/portal/expenses?expense=<id>` (was bare `/portal/expenses`).
- `PortalExpenses.jsx` reads `?expense=<id>` via `useSearchParams`,
  scrolls that expense row into view (`scrollIntoView` centered), and
  briefly ring-highlights it (3.5 s amber ring + amber-50 bg) so the
  user sees exactly what changed. Query param cleared once consumed.
- **Verified end-to-end**: approving an expense fires notification
  with link `/portal/expenses?expense=exp_xxxxxx`.

### Badge polish
- **Crown replaced with a friendly 5-point Star** in
  `BadgeTypeIcon('director')` — the coronet outline read as "king" on
  admin badges, which people found intimidating for what is really a
  team-lead role.
- **QR now sits on the badge background** (no white card, no accent
  border, no shadow). Uses `bgColor={bgColor}` + `fgColor="#ffffff"`
  in normal mode so the QR pixels look like part of the badge, not a
  sticker. Kiosk mode still uses white bg + dark pixels because the
  kiosk header is light.
- **QR vertically centred** in the right column (`alignItems: 'center'`)
  so it no longer rides high against the top edge.
- **QR bigger + higher redundancy**: 108 × 108 (large) / 78 × 78 (small)
  with `ecLevel="H"` (~30 % pixel redundancy) so it stays scannable
  even after photocopy at reduced size — every mobile scanner and the
  existing kiosk hardware picks it up.

## iter 312 — 2026-02 — Badge photo right-most + task bell deep-links

### Badge layout — final pass
- Right column order flipped to **[QR | Photo]** so the photo is the
  right-most element on the badge (matching user request).
- Photo now uses `object-fit: contain` on an accent-tinted background so
  the face is always visible in full — no cropping, no letterbox gaps
  showing an unrelated colour. Container widened for legibility (108 px
  on the large badge, 76 px on small).
- QR bumped to `ecLevel="Q"` and a slightly larger tile (88 × 88 large /
  64 × 64 small) so it still scans reliably after photocopy/print
  reduction. Still plain squares — every scanner in the field reads it.

### Task bell deep-links
- `scheduler.py`: every task-related push + in-app write now points at
  `/tasks?task=<task_id>` (previously bare `/tasks`).
  - `_run_due_date_reminder_scheduler` (Task Due Tomorrow + Task Due
    Today) — push URL deep-linked.
  - `_fire_overdue_task_emails` — push URL deep-linked, and each
    recipient now also gets a bell-row via `create_notification` (was
    push+email only; the bell had nothing for overdue tasks). Uses the
    existing `task_overdue_emails` 3-day idempotency window so no
    duplicates.
- `TasksPage.jsx` reads `?task=<id>` via `useSearchParams`, finds the
  task across `allTasks` + per-list `tasks`, switches boards if needed,
  and opens the card detail dialog automatically. Query param is
  cleaned after the drawer opens so browser-back doesn't loop-open.
- **Verified end-to-end**: overdue task fired → notification row
  `link: "/tasks?task=task_iter312"`, type `warning`.

## iter 311 — 2026-02 — Event bell deep-links + badge photo/QR side-by-side (printable)

### Event bell deep-links
- `routers/events.py` now writes the new-event bell link as
  `/calendar?event=<event_id>` instead of the generic `/calendar` root.
- `CalendarPage.jsx` gained a `useSearchParams` effect: on first render
  (and once `rawEvents` is populated) it looks for `?event=<id>`, finds
  the matching event, sets `selected` (auto-opening the drawer), jumps
  the cursor to the event's month, and cleans the query param via
  `setSearchParams(..., { replace: true })` so browser-back doesn't
  loop-open.
- **Verified**: creating an event now produces a notification whose
  link ends `/calendar?event=evt_xxxxxxxx`, and clicking it opens the
  event drawer directly.

### Badge photo + QR side-by-side (and it now prints)
User feedback was clear: the QR should NOT embed the photo — it should
sit next to the photo as its own thing. Also, the previous separate-
image approach was rendering on screen but coming out blank in
Save-as-PNG / Print because html2canvas can't fetch cross-origin
images at render time.

**Fix**
- Rewrote the right column as **photo (portrait) + QR (square, slightly
  smaller) side by side**. Large badge: photo 96×148, QR 84×84. Small
  badge: photo 68×108, QR 60×60.
- QR is now **plain** (no embedded logo, `ecLevel="M"`, `qrStyle="squares"`)
  so any scanner reads it reliably.
- Added a `photoDataUrl` state + `useEffect` in `UnifiedBadge` that
  fetches the profile photo, converts it to a base64 data URL, and
  feeds it as the `<img>` src. That makes the pixel bytes available
  on the same origin as the render context, so **html2canvas exports
  and `window.print()` now include both the QR and the photo**. Falls
  back to the generated initials image if the fetch fails.

## iter 310 — 2026-02 — Fix silently-broken event & conference notifications

`routers/events.py` and `routers/conferences.py` both had a background-
task import of `send_bulk_notifications` from `routers.notifications` —
but that function has never existed. The `ImportError` was swallowed by
the surrounding `try/except`, so **no in-app notifications were ever
fired when an event or conference was created**. Users saw nothing in
their bell icon.

**Fix**
- Swapped `send_bulk_notifications` for a per-user loop over the
  existing `create_notification(title, message, user_id, notif_type,
  link)` helper — the same one already used by `financial.py` and
  `notifications.py`'s own POST endpoint. Real signature, real callers.
- Added `"id": 1` to the recipient projection so the per-user loop has
  a `user_id` to pass into `create_notification`. External emails
  (conferences only) still land in `recipients` for downstream email
  senders but are skipped by the in-app loop when they carry no `id`.
- Preserved the background-task structure (`asyncio.create_task` +
  outer/inner try-except) and the recipient role filter
  (admin/system_admin/Executive Director/Director/Manager).

**Verified end-to-end**
- `POST /api/events` → unread-count bumped from N → N+1.
- Latest `/api/notifications` row: title "New event: iter310 notify
  test", message "2026-02-15 • 10:00 • Kampala Central".

## iter 309 — 2026-02 — HR pay-run weekday + wallet badge parity

### HR pay-run weekday
Admins can now snap every weekly/bi-weekly pay run to a specific weekday.
Example use case from the field: "The last two Mon-Sun weeks always
pay on the following Wednesday."

- Backend `routers/hr.py`
  - New `_snap_to_weekday(d, weekday)` helper (0=Mon…6=Sun).
  - `_paydays_for_frequency(...)` and `_next_payday_after(...)` gained
    an optional `payday_weekday=` kwarg — when set, every computed
    payday is snapped forward to that weekday.
  - `payday_weekday` added to the allow-list of hr_settings fields.
  - Payday auto-fire (`generate-payday`) and back-fill both read the
    campus setting and forward it to the helpers.
- Frontend `HRPage.jsx`
  - Settings dialog now shows a **Pay Run Weekday** picker with
    Monday…Sunday options + an "Not set" default. Only visible when
    `pay_frequency` is weekly or bi-weekly (monthly still uses
    `pay_day` day-of-month).
- Verified: unit-tested the snap math (`biweekly + Wed` → 2025-02-05,
  2025-02-19; `weekly + Fri` from a Monday → 2025-02-14). Backend
  restarts clean, indexes ensured.

### Wallet badge parity
`WalletBadgePage.jsx` was still rendering its ad-hoc layout (initials
"SL" in the QR centre, small photo circle above the name) instead of
the new `UnifiedBadge` layout. Replaced the custom badge markup with
`<UnifiedBadge person={...} />` so every place a 58:12 badge renders
now uses the same component — Wallet, print dialog, PrintableBadges
bulk sheet, kiosk display. Future badge changes ripple everywhere
automatically.

## iter 308 — 2026-02 — Badge: QR moved to right, embeds photo, prints on every export

The staff badge was rendering a **tiny** ~58 px QR on the left and a
separate photo/initials block on the right. Two problems:

- **Unreadable**: 58 px is below the reliable scan threshold at print
  size; user reported it was too small to be useful.
- **Doesn't survive some export throws**: html2canvas + print splits
  QR pixels and the `<img>` photo across two paint layers, so certain
  export paths dropped one or the other.

**Fix (aligns UnifiedBadge with PrintableBadges + WalletBadgePage)**
- Removed the small left-side QR block entirely.
- Right column is now a **big square QR** (148 × 148 desktop /
  108 × 108 print-small) rendered via `react-qrcode-logo` with
  `logoImage = photo_url || generateInitialsImage(...)` embedded in
  the centre. QR pixels + the person's photo (or initials fallback)
  now live on the **same canvas**, so every export path (screen render,
  html2canvas PNG, `window.print()`, kiosk PDF) captures both.
- `ecLevel="H"` keeps the QR scannable even with the ~48 px logo
  overlay covering the middle third.
- `PrintableBadges.jsx` was already using this pattern (lines 102 for
  staff, 205 for child) — this brings the single-print dialog in line.

**Verified**
- No compile errors (`frontend.err.log` clean apart from unrelated
  webpack-dev-server deprecation notices).
- Sample screenshot from HR → Staff & Users → Staff & Users tab loads
  cleanly; badge dialog opens from any Print action.

## iter 307 — 2026-02 — System Console grouped into tabs

The `/admin` route (System Console) was a long vertical scroll of a dozen
different cards — module access, security checkpoints, security
companies, orphan-case repair, kiosk links, backup/restore, integrations,
branding, remote access, device pairing, finance danger zone. Finding a
specific setting meant scrolling through unrelated ones.

**What changed**
- `AdminPage.jsx` (`mode='system'`) now renders **5 tabs** using the
  existing shadcn `Tabs` primitive:
  - **Access** (default) — expiring-grants banner + Module Access
    manager.
  - **Security** — Security Checkpoints, Security Companies, Kiosk
    Links & Setup, Remote Access, Device Pairing (USB Devices & Roles).
  - **Data & Backup** — Backup/Restore Manager, Orphan Case Repair,
    Finance Reset (danger zone).
  - **Integrations** — 3rd-party API keys (Resend, Wave, Alpha
    Vantage, etc.).
  - **Branding** — logo, colours, sender name.
- Expiring-grants banner and the Finance danger-zone card were both
  moved off the top-level render into the appropriate tabs (Access
  and Data & Backup respectively).

**Verified** via desktop screenshots: header still reads "System
Console", 5 tabs render horizontally, tab-switching works (Access →
Module Access; Security → Checkpoints + Companies + Kiosk + USB
Devices). No compile errors.

## iter 306 — 2026-02 — Staff admin moved into HR; `/admin` renamed to System Console

The `/admin` route was labelled "Staff & Users" in the sidebar but the page
actually mixed two very different responsibilities: the day-to-day people
directory (add user, edit, reset password, print badge, bulk role change)
and platform infrastructure (integrations, backup, branding, security
companies, remote access, module access, finance danger zone). Day-to-day
admins living in HR & Payroll had to bounce out to a scary-looking Admin
page just to reset a password.

**What changed**
- `AdminPage.jsx` accepts a new `mode` prop:
  - `mode='system'` (default, used by the `/admin` route) — renders only
    the system-level cards, with header **"System Console"** and blurb
    "Platform-wide settings — integrations, backups, branding, security
    infrastructure, module access."
  - `mode='staff'` — renders only the staff directory + associated
    dialogs (Create, Edit, Reset Password, Badge, Bulk).
- `HRPage.jsx` gains a **Staff & Users** tab (admin/system_admin only)
  that renders `<AdminPage mode="staff" />`. HR & Payroll is now the
  one-stop shop for the people admin.
- Sidebar label under Admin group renamed from "Staff & Users" →
  **"System Console"** and its icon flipped from `User` to `Settings`
  to match what the page actually is.

**Verified via screenshots**
- `/admin` header renders "System Console" and shows Danger Zone,
  Module Access, Security Checkpoints, Security Companies, Unlinked
  Social Cases, Kiosk Links & Setup (system-only stack).
- `/hr` → **Staff & Users** tab renders "Staff & Users · 0 staff
  members" with search + role filter + Import + New User buttons
  intact.
- No compile errors after the mode-prop rewrite.

## iter 305 — 2026-02 — Ghost `payslips` collection removed

`db.payslips` had three indexes registered in `db_indexes.py` but zero
readers or writers anywhere in the app — every real payslip write goes
to `db.hr_payslips` (see `routers/hr.py`, 30+ refs). The empty collection
plus its dead indexes made routine debugging noisier ("wait, which one
does HR use?").

**What changed**
- `db_indexes.py`: dropped the three `db.payslips.create_index(…)` calls,
  left an inline note so future readers know `hr_payslips` is canonical.
- `tests/test_iter296_indexes.py`: dropped the matching ghost assertion.
- Dropped the empty `payslips` collection from the running MongoDB.

**Verified**
- Test suite: 55/55 (down from 56 by one removed ghost check).
- `/api/hr/payslips` and `/api/hr/payslips/mine` still respond (empty
  lists, as before — no real payslips exist yet in the test DB).
- `hr_payslips` still carries its five `iter301` indexes intact.

## iter 304 — 2026-02 — Notifications consolidation

Merged the two overlapping notifications routers into a single canonical
file at `routers/notifications.py`.

**Before**: `server.py` owned the in-app feed (`list`, `unread-count`,
`mark-read`, `create`, `delete`) with role-scoped filtering, while
`routers/notifications.py` owned VAPID + push-subscribe with a **different**
notification schema (`user_id`/`body`/`read` vs `target_role`/`message`/
`read_by`). Which version answered `GET /api/notifications` depended on
FastAPI include-order — brittle and confusing.

**After**: one router owns every `/api/notifications/*` path, using the
role-scoped schema server.py had. Includes:
- `GET /api/notifications` (role-scoped list with computed `read` flag)
- `GET /api/notifications/unread-count`
- `POST /api/notifications` (create)
- `PUT /api/notifications/read-all`
- `PUT /api/notifications/{id}/read`
- `DELETE /api/notifications/{id}`
- `GET /api/notifications/vapid-key` (returns both `public_key` and
  `publicKey` keys so old + new clients keep working)
- `POST /api/notifications/subscribe`, `DELETE /api/notifications/subscribe`
- Internal helper `create_notification()` + `_create_notification` alias
  (the alias unblocks the previously-broken import in `routers/financial.py`
  that was importing `_create_notification` — now it actually resolves).

**server.py after this pass**: 488 lines (was 535 after iter303, 1910
originally). ~74% smaller than the pre-refactor monolith.

**Verified end-to-end** via HTTP:
- List returns 2 notifs with computed `read` boolean.
- Unread-count correct.
- VAPID key returns both key names.
- Create → mark-read → delete round-trip works cleanly.
- Test suite: 57/57.

## iter 303 — 2026-02 — Route split (part 2)

Continued the server.py trim by moving five endpoint groups out into
dedicated router files under `/app/backend/routers/`.

**What moved**
- `routers/campus_switcher.py` — `PUT /api/user/active-campus`,
  `PUT /api/user/active-campus/clear`.
- `routers/two_factor.py` — `POST /api/auth/2fa/setup|verify|validate`,
  `DELETE /api/auth/2fa`.
- `routers/biometric_nfc.py` — `POST /api/biometric/register|verify`,
  `POST /api/nfc/register|scan`.
- `routers/google_auth.py` — `POST /api/auth/google`.
- `routers/push.py` — `POST /api/push/subscribe`,
  `DELETE /api/push/subscribe`, `GET /api/push/vapid-key`.
- Deleted the legacy `send_push_to_user` helper (was unused after iter302).

**server.py after this pass**: 535 lines (was 777 after iter302, 1910
originally). ~72% smaller than the pre-refactor monolith.

**Verified**
- All 13 extracted routes resolve via `app.routes`.
- `/api/push/vapid-key`, `/api/auth/2fa/setup`, `/api/auth/2fa` (delete),
  `/api/user/active-campus[/clear]`, `/api/nfc/scan` — all return correct
  HTTP responses end-to-end via the preview URL.
- Test suite unchanged at 57/57.

## iter 302 — 2026-02 — server.py modularization

Split the monolithic `server.py` (1910 lines) into focused sibling modules
so future feature work stays fast to navigate.

**What moved**
- `scheduler.py` (786 lines) — every `_fire_*` cron helper, the hourly
  `_run_due_date_reminder_scheduler`, `_run_fare_alerts_loop`,
  `_run_flight_status_refresh_loop`, and `_send_push_to_user` +
  `_last_auto_backup_date` state. All 11 scheduler-adjacent functions.
- `db_indexes.py` (316 lines) — the entire `_ensure_indexes()` idempotent
  startup index-creation routine (~140 indexes across ~50 collections).
- `seed_data.py` (77 lines) — `_seed_initial_data()` default-admin,
  default-locations, default-notifications, silvester auto-promote logic.

**server.py after the split**: 777 lines (was 1910). Only wires app-level
concerns (routes, middleware, startup/shutdown, health probes, 2FA + NFC
+ biometric + google-oauth stubs, campus switcher, notifications/push).

**Compatibility**: `server.py` re-imports every extracted symbol so
`from server import _fire_overdue_task_director_digest` still resolves for
existing tests and any external callers. Only two grep-based tests
required a path bump (looking in `scheduler.py` alongside `server.py`).

**Verified**
- Backend restart: `Indexes ensured (idempotent)` on cold boot.
- `/api/health`: healthy, scheduler.running=true.
- Auth login: `admin@5812global.org / Admin@1234` returns JWT.
- Direct scheduler invocation: `_fire_overdue_task_emails` +
  `_fire_overdue_task_director_digest` execute without error.
- Test suite: 57/57 (index sweep + digest presence + birthday helper).

## iter 301 — 2026-02 — Bcrypt pin locked + MongoDB hot-path index sweep

**Bcrypt pinning**
- `bcrypt==3.2.2` and `passlib==1.7.4` remain the working combo (passlib 1.7.4
  introspects `bcrypt.__about__.__version__`; bcrypt 4.1+ removed that attr).
- Updated the compatibility shim comment in `server.py` so future agents know
  the pin is intentional. Auth verified end-to-end: `hash_password` /
  `verify_password` round-trip works and `POST /api/auth/login` returns a
  fresh JWT.

**Index sweep — collections gained hot-path indexes**
- `guests` — id (unique), (location_id,status), family_id, user_id, email,
  phone, pin, (is_parent,family_id).
- `families` — id (unique), (location_id,family_name).
- `shipments` — id (unique), (status,created_at desc), (location_id,created_at desc).
- `social_cases` — id (unique), subject_id, (location_id,status,created_at desc).
- `social_review_forms` — id (unique), (child_id,review_date desc),
  (location_id,review_date desc).
- `products` — id (unique), (location_id,name), name, barcode, variants.barcode.
- `hr_payslips` — id (unique), (staff_id,period desc), (location_id,period desc),
  (status,period desc), salary_id.
- `hr_timesheets` / `hr_salaries` / `hr_time_off` — staff & location scoped
  keys for portal + payroll queries.
- `resources` / `venues` / `bookings` / `public_bookings` — schedule + token lookups.
- `approval_requests` — id (unique), (subject_kind,status,created_at desc),
  (location_id,status).
- `customer_accounts` — id (unique), user_id, customer_id, (location_id,name).
- `event_registrations` / `enrollments` / `conferences` — dashboard aggregates.
- `donors` — id (unique), (location_id,name), email.
- `announcements` / `documents` — location-scoped feeds.
- `case_notes` — (case_id,created_at desc).
- `call_logs` — (user_id,start_time desc), (location_id,start_time desc).

**Tests**
- Extended `/app/backend/tests/test_iter296_indexes.py` with 36 new
  parametrised checks. Total: 55/55 passing (up from 19).

## iter 300 — 2026-02 — Portal audit sweep — verified & one dead-state cleanup

Walked every Portal page end-to-end and confirmed both the frontend and
backend endpoints are wired correctly.

**Endpoint parity (all 200 as admin)**
- `GET /api/portal/dashboard` · `GET/PUT /api/portal/profile`
- `POST /api/portal/my-wallet-badge` · `POST /api/portal/children/{id}/wallet-badge`
- `GET /api/portal/tasks` · `PUT /api/portal/tasks/{id}/status`
- `GET/POST /api/portal/expenses` · `POST /api/portal/cash-request`
- `GET /api/portal/events` · `POST /api/portal/events/{id}/rsvp`
- `GET /api/portal/checkins` · `GET /api/portal/documents` · `POST /api/portal/documents/upload`
- `GET /api/portal/sales`
- `GET/PUT /api/portal/family` · `POST /api/portal/family/children` · `POST /api/portal/family/guardians`
  (last three return 404 "No family found" when the caller has no family — expected).

**Frontend parity per page**
- `PortalProfile` — edits name/phone/address/emergency/DOB/gender (iter 299), scans receipts (iter 299), issues own Wallet badge (iter 298), submits weekly Mon–Sun timesheet (iter 298), requests PTO. All wired.
- `PortalFamily` — CRUD works: add child, edit child (`childrenApi.update`), issue child badge, add guardian, remove guardian, update family. All wired.
- `PortalDocuments` — list + upload + fulfil requests (`documentsApi` + `portalApi.documents`). Wired.
- `PortalEvents` — list + RSVP. Wired.
- `PortalExpenses` — list + create expense + cash-request dialog (`reason` field already correctly named). Wired.
- `PortalSales` — read-only sales history. Wired.
- `PortalTasks` — list + status transitions via `portalApi.updateTaskStatus`. Wired.

**Cleanup**
- Removed unused `tsForm` state from `PortalProfile.jsx` — leftover from
  the iter 298 refactor to the `tsWeek` Mon–Sun grid.

**No functional bugs found. No new features required — all Portal edits stick end-to-end.**

---
(prior entries iter 292–299 unchanged)

## iter 315 — 2026-06 — Calendar quick-create: pricing fields restored

- `CalendarPage.jsx` "New Event" dialog was missing **Capacity**, the
  **Free event** toggle and the **Ticket price** field — they existed on
  the edit drawer and on `EventsPage` but never on calendar quick-create,
  so events made from the calendar always saved as free.
- Added Capacity (beside Location), a Free-event checkbox and a
  conditional Ticket price (UGX) input; `submitCreate` now posts
  `is_free` + `price` (null when free). Reset state updated.
- testids: `create-event-capacity`, `create-event-is-free`, `create-event-price`.
- Verified in preview: dialog renders all fields, toggling free reveals price.

## iter 316 — 2026-06 — Calendar consolidation, shared-feed task fix, holiday pay policies

**1. Calendar event form — pricing restored + tiers**
- `New Event` had lost Capacity / Free-vs-paid / Ticket price; restored and
  added the full **Ticket Tiers** builder (new `components/TicketTiersEditor.jsx`)
  to BOTH create and edit forms.

**2. EventsPage deleted, features migrated**
- `pages/EventsPage.jsx` (1009 lines) was dead code — `/events` already
  redirected to `/calendar`. Deleted, import dropped from `App.js`, Layout
  quick-nav `/events` → `/calendar`.
- Its still-live features moved into the Calendar event drawer via new
  `components/EventDetailTabs.jsx`: Registered (with mark-paid + CSV export),
  Check-Ins (with check-out), Tiers summary, Waitlist (promote/cancel).
  Drawer also gained **Duplicate**. `openItem()` now hydrates the full event
  via `GET /api/events/{id}`.
- **`backend/routers/events.py` stays** — it powers public events, public
  bookings, kiosk, check-ins, venues and the calendar feeds (71 endpoints).

**3. BUG — board tasks missing from shared calendar feeds**
- `_fetch_tasks_for_config` filtered on `tasks.location_id`, a field tasks
  never carry (visibility is decided by the BOARD), so campus-scoped share
  links always returned zero tasks even with "include tasks" on.
- Extracted `resolve_allowed_board_ids(user, restrict_to_locations)` in
  `routers/tasks.py` (now the single source of truth, used by `/api/tasks`
  AND the feeds). `mine` scope `$or` widened with `assignee_id`/`reporter_id`;
  `due_date` now requires `$type: string` (null was slipping through).
- Verified: task appears in `/api/public/calendar/user/{token}` JSON and in
  the `.ics` as a `CATEGORIES:TASK` VEVENT; private boards stay hidden.

**4. NEW — public holiday pay policies (admin-set, payroll-wired)**
- `routers/holidays.py`: `holiday_policies` collection keyed by
  `COUNTRY:slug(name)` so a choice sticks for every future occurrence while
  dates keep auto-computing. Kinds: `paid`, `optional_paid`, `unpaid`
  (default), `hidden`. `GET /api/holidays` merges policy + hides `hidden`;
  `GET/PUT /api/holidays/policies`, `DELETE /api/holidays/policies/{key}`
  (admin only). `observed_holidays(start,end)` dedupes by date (paid wins).
- `routers/hr.py`: `_period_bounds()`, `_worked_dates()`, `_holiday_credit()`
  wired into `_generate_payslips_for` + `/api/hr/payslips/preview`.
  • hourly → `holiday_hours` (per-staff, default 8) credited on a PAID
    holiday even when worked, so worked hours stack; optional-paid credits
    only when NOT worked.
  • daily → +1 day for a paid holiday whether worked or not (working it =
    double pay); optional-paid only when not worked.
  • salary/weekly/biweekly → untouched.
  Credit is persisted as `payslip.holiday_credit` and appended to
  `wage_details` ("— incl. holiday credit 8h (1 holiday(s))").
- UI: `components/HolidayPolicyDialog.jsx` (click any holiday on the
  Calendar), `salary-holiday-hours` field in the HR salary dialog,
  amber holiday markers + explainer in the Portal weekly timesheet grid,
  holiday credit line on portal payslip rows.

**5. NEW — venue-first event location picker**
- `components/EventVenuePicker.jsx` used by create + edit: grouped select of
  **Our venues** (campus, restricted campuses excluded), **External venues
  used before**, then "+ Add a new venue…" (inline create, saved for reuse)
  and a "One-off — just type the place" fallback. Selecting a venue sets
  `venue_id` + `location` + `location_id` on the event.
- `GET /api/venues` is now scoped: campus venues limited to locations the
  caller can see (was returning every venue in the DB); external/off-site
  venues stay shared. `visible_locations(user)` extracted in
  `routers/locations.py` and reused.

**6. Fixes found along the way**
- HR → Timesheets "Punches" button referenced undefined `setPunchTs` →
  crashed the tab. Added the state + `ts-punches-dialog`.
- PortalProfile payslip row had a `<Badge>` (div) inside a `<p>` → HTML
  nesting console error. Now a `<div>`.

**Tests** — `backend/tests/test_iter316_holiday_events_tasks.py`: 16/16 pass
(`/app/test_reports/iteration_101.json`). Venue picker + edit hydration
verified via Playwright at 1920px and 390px (no overflow).

## iter 317 — 2026-06 — Full-app wiring audit + 2 fixes

**Audit performed** (evidence, not assertion)
- ESLint across all 76 pages + components: **0 errors** (391 style warnings).
- `python -m compileall` on all 64 routers: clean. Current boot logs
  "All modular routers loaded" with no warning.
- Route table introspected: **978 routes, 0 duplicate (method,path)
  registrations, 0 literal routes shadowed by a dynamic one**.
- ~50 live endpoint calls across every module: all 200 (the 404/405/422s in
  the first sweep were wrong guesses at paths, re-verified against `api.js`).
- All 23 main routes loaded in a real browser session: none blank, no
  React/pageerror exceptions.

**Found + fixed**
1. Dashboard money cards called `GET /api/financial/summary`, which does not
   exist → silent 404 (swallowed by `Promise.allSettled`). Repointed
   `financialApi.summary` to the real `/api/reports/summary` and passed
   month-to-date `date_from`/`date_to` + `location_id`.
2. Those same cards were gated on `selectedCampus !== 'all'`, but
   `setSelectedCampus` was **never called** anywhere — the campus picker had
   been removed at some point, so the gate was permanently false and the
   Donations / Expenses / Net cards had never rendered for anyone. Gate is now
   `hasDirectorAccess(user)` (keeps figures away from non-finance staff, since
   `/reports/summary` has no role guard of its own). Removed the dead
   `campuses` / `selectedCampus` / `campusName` state.
   Verified live: UGX 110,000 / 75,000 / 35,000 now render, 0 failed requests.

**Found, NOT fixed — needs a decision (P0 for multi-user use)**
- `RateLimitMiddleware(requests_per_minute=120)` keys the bucket on
  `scope["client"]`, which behind the K8s ingress is the **proxy pod IP**
  (observed: only `10.79.142.2` / `10.79.142.5` ever reach the app). So the
  120/min ceiling is effectively **shared by every user of the platform**, and
  `X-Forwarded-For` is ignored. A single page load fires 15–25 API calls, so a
  few staff browsing at once exhaust it; the UI then renders empty panels
  silently (429s are swallowed by `catch`/`allSettled`). Reproduced: 200
  sequential requests → 196×200 + 4×429, and a browser session collided with
  the same bucket.
  Recommended: key on authenticated `user.id` (fall back to the left-most
  `X-Forwarded-For` hop for anonymous traffic) and raise the authenticated
  ceiling; keep a tight per-IP limit on public/unauthenticated routes only.

**Docs**
- `/app/memory/ARCHITECTURE.md` — stack, request path, tenancy model,
  module→router→page→collection map, background jobs, integrations.
- `/app/memory/USER_REQUESTS.md` — every user request compiled from all
  handoffs, grouped by module, with removed/out-of-scope sections.

## iter 318 — 2026-06 — Rate limiter: per-user buckets (P0 from the iter317 audit)

`server.py::RateLimitMiddleware` rewritten (still pure ASGI).

**Before** — one bucket keyed on `scope["client"]`, which behind the K8s
ingress + Cloudflare is always the proxy pod IP → all users of the platform
shared a single 120 req/min ceiling.

**Now**
- Authenticated → own bucket keyed on the JWT `sub`. Signature IS verified
  (`jose.jwt.decode`, `verify_exp: False`) so a forged token can't mint itself
  a private bucket; expiry is ignored here because the endpoint's own
  dependency is what rejects expired tokens. Never raises, never leaks auth
  state from the limiter. Default **600/min**.
- Anonymous → bucket keyed on the real client IP: `CF-Connecting-IP` →
  left-most `X-Forwarded-For` hop → socket. Default **120/min**.
- `/api/auth/login|register|forgot-password|reset-password|verify-2fa` → tight
  per-IP bucket, default **20/min**, on top of the existing `login_attempts`
  brute-force lockout in `routers/auth.py` (which is untouched and remains the
  real protection).
- Exempt: websocket upgrades, CORS preflight `OPTIONS`, `/health`, `/readyz`.
- 429 now carries `Retry-After` + `RateLimit-Limit/Remaining/Reset` and a
  message stating the limit and the wait. (Cloudflare strips the RateLimit-*
  headers at the edge; verified present at origin.)
- Cold buckets pruned every 60s — the old dict grew unbounded (slow leak).
- Tunable via env without a code change: `RATE_LIMIT_AUTHENTICATED_PER_MIN`,
  `RATE_LIMIT_ANONYMOUS_PER_MIN`, `RATE_LIMIT_AUTH_ROUTES_PER_MIN`.

**Verified live**
- User A: 300 consecutive requests → 300×200.
- User B immediately after, same source IP → 40×200 (separate bucket).
- Auth-route burst of 32 parallel logins (bogus account) → 14×401 then 18×429.
- Authenticated request straight after that auth bucket was exhausted → 200
  (proves the buckets don't bleed into each other).
- Forged-signature token → no private bucket, endpoint returns 401.
- Browser sweep of 25 page loads: **0 × 429, 0 other failures** (the same
  sweep before the fix produced 237 console errors, nearly all 429s).

**Still open / discussed, NOT built**: dashboard campus flip (see ROADMAP).

## iter 318b — 2026-06 — Holiday policy screen + dashboard follows the sidebar switcher

**1. HR → Holidays tab (`components/HolidayPolicyPanel.jsx`)**
One screen listing every public holiday and how payroll treats it. Year picker
(prev/current/+2), country filter (All / US federal / Uganda public), four
summary cards each spelling out the payroll effect, and a per-row select of
Paid holiday / Optional paid day off / Unpaid day off / Not observed. Hidden
("not observed") holidays still show HERE (`include_hidden=true`) so an admin
can restore them, while staying off the calendar. Read-only for non-admins.
The per-holiday dialog on the Calendar now links across to this screen.

**2. Dashboard follows the sidebar campus switcher (user's choice)**
No dashboard-level campus dropdown — deliberately dropped. `get_campus_filter`
already honours `active_campus_id`, and the switcher reloads the page, so the
dashboard simply inherits the scope. Added a `dashboard-scope` badge naming the
current campus so the numbers' scope is explicit, and removed the dead
`campuses`/`selectedCampus`/`campusName` state left from the old picker.

**3. Fix — payslip "cash account to pay from" picker was always empty**
`HRPage` fetched `/financial/chart-accounts`, which doesn't exist (the router
was dropped in the iter246 finance reset). Payroll therefore could never choose
which account a payslip is paid from. Repointed to
`/finance/chart-of-accounts`, filtered to `is_cash`, labelled `code · name`.
`chartAccountsApi.list` (used by ProductsPage) repointed too.

**4. Fix — remaining `<Badge>` inside `<p>` in PortalProfile** (2 more spots;
timesheet + PTO rows) → hydration warning gone.

**Verified** — `/app/test_reports/iteration_102.json`: backend 11/11 pytest,
frontend 9/10 flows (the payslip picker couldn't be driven through the UI
because the tenant has 0 payslips; the endpoint returns the 3 expected cash
accounts). Critically confirmed through the UI: setting 2026 Thanksgiving to
Paid also reads Paid in 2027 and 2028. Test artefacts (policies + a test staff
user) cleaned out.

---

### AUDIT FINDING — 13 dead endpoint paths still called by live UI
An `api.js`-vs-route-table diff (71 of 627 declared paths are dead; 13 of them
are reachable from real screens). All are leftovers of the **iter246 finance
reset**, which deliberately dropped the old `invoices` / `statements` /
`accounting` / `chart_accounts` routers but left the frontend calling them.
Reported to the user; NOT fixed without direction.

| Broken feature | Screen | Calls | Real route (where one exists) |
|---|---|---|---|
| Invoices tab (list/create/update/delete/convert) | Products/Sales page | `/api/invoices*` | none — router intentionally dropped |
| POS store settings (read + write) | KioskPage, ProductsPage, PosKioskSetupPage | `/api/store-settings/{loc}` | none |
| Member document download | MembersPage | `/api/documents/{id}/download` | `/api/documents/{doc_id}/file` |
| Member document archive | MembersPage | `PUT /api/documents/{id}/archive` | `DELETE /api/documents/{doc_id}` |
| Member bulk CSV export | MembersPage | `/api/members/bulk-export` | `/api/admin/members/bulk-export` |
| Campus detail report | CampusReportsPage (routed + in nav) | `/api/reports/campus/{loc}` | none |
| Public product list + order | PublicBookingsPage | `/api/public/products`, `/api/public/orders` | none |

Four are one-line repoints; three (invoices, store-settings, campus report)
need a backend or the UI removing.

## iter 319 — 2026-06 — Reconnecting the dead endpoints (user-directed)

The iter246 finance reset dropped several routers but left the frontend
calling them. Answer to the user's question: **yes, the code already existed —
it just had no HTTP surface.** Nothing was rebuilt from scratch.

**1. Three one-line repoints (`services/api.js`) — user said "fix all three"**
- `membersApi.downloadDocument` → `/documents/{id}/file` (was `/download`)
- `membersApi.archiveDocument` → `DELETE /documents/{id}` (was `PUT …/archive`;
  the DELETE handler soft-marks `is_deleted`, which is what "archive" means here)
- `membersApi.bulkExport` → `/admin/members/bulk-export` (was `/members/…`)
  Verified: both document routes now answer with the app's own 404
  ("File not found") rather than FastAPI's route-missing 404; bulk-export → 200.
  Note: the tenant has 0 uploaded documents, so download/archive were verified
  at route level only.

**2. POS store settings — reconnected (`routers/store_settings.py`, NEW)**
The handlers were sitting inside the dead `routers/financial.py`. Lifted the
three of them (`GET /store-settings`, `GET/PUT /store-settings/{location_id}`)
into their own router and registered it. Nothing touches the ledger — it's shop
config (receipt layout, payment methods, tax rate, till/bank/momo account).
Defaults are merged OVER stored docs so locations saved before a key existed
still return the full schema. Verified: GET returns the schema, PUT persists,
Kiosk / Sales / POS-Setup pages load with zero failures.

**3. Invoices — router re-registered AND reworked so it can't fork the ledger**
`routers/invoices.py` (518 lines: invoice CRUD, convert-to-sale, accounts
receivable, payment promises/reminders, public quote lookup + acceptance) was
excluded in iter246. Re-registering it as-is would have been dangerous: its
`convert` wrote straight into `db.sales`, bypassing the POS path's
`_auto_post_sale_journal_entry`, so invoice-born sales would never have hit the
balanced ledger — exactly the double-truth the finance reset existed to kill.
Fixed by running the SAME side-effects as the POS path after the insert:
`_ensure_customer_account` + `_auto_post_sale_journal_entry` (which only posts
when the sale is settled and is idempotent by sale id).
Verified end to end: invoice for 10,000 → convert → sale marked paid, customer
account auto-created, and a balanced JE appeared (1010 Dr 10,000 / 4100 Cr
10,000, "Sale — invoice INV-20260909-0001"). All test data removed afterwards.
Also brought back to life by this registration: `/api/accounts-receivable`
(+ payment promises) and the public `/quote/:quoteNumber/accept` page, both of
which had live UI hitting nothing.

**Still undecided by the user (left dead, listed in ROADMAP)**
- `CampusReportsPage` → `/api/reports/campus/{loc}` never existed
- `PublicBookingsPage` product list + ordering → `/api/public/products`,
  `/api/public/orders` never existed

**Testing note for future agents**: `ProductsPage` is mounted at **`/sales`**,
not `/products`. App.js's catch-all sends unknown paths to `/login`, so a wrong
URL guess looks exactly like a session/auth bug. Wasted a cycle on that here.

## iter 319b — 2026-06 — Public shop, Campus Reports dropped, whole-app data-flow audit

**1. Public product sales — BUILT (`routers/public_shop.py`, NEW)**
- `GET /api/public/products` — only products a staffer ticked **Sell this
  online** (`sell_online`, new opt-in checkbox on the product form). Sold-out
  items excluded; `?country=` filter resolves each product's country by walking
  up its location's parents.
- `POST /api/public/orders` — no auth. **Every price and total is recomputed
  from the database**; the basket the browser posts is untrusted input.
  Verified: a tampered `price: 1` on a 25,000 product still charged 25,000.
  Caps at 50/line and 20 lines; rejects missing name/email, empty baskets,
  unpublished products and over-stock quantities.
- Orders delegate to `routers.sales.create_sale` with a synthetic `public_web`
  user, so stock decrement, resource bookings, event tickets, customer accounts
  and ledger rules are identical to a POS sale — no second code path.
- Orders land `payment_status: pending`, `channel: online`,
  `cashier: "Website order"`. Nothing hits the ledger until staff confirm.

**2. Campus Reports — DROPPED (user's call)**
Route, sidebar entry, `CampusReportsPage.jsx` and `reportsApi.campusDetail` all
deleted. Its endpoint had never existed.

**3. THE BIG ONE — non-cash sales never reached the ledger**
`update_sale_payment_status` flipped a sale to paid but never posted.
`_auto_post_sale_journal_entry` only ran at CREATE time, and only cash sales
are paid at creation — so **every card / bank / mobile-money sale ever
confirmed was missing from the ledger**. Now: paid → posts (idempotent by
`sale:{id}`, so a double-click can't double-post); un-paid → the JE is
**reversed** so the ledger can't disagree with the sale. Verified through the
full pending→paid→pending→paid cycle.

**4. Whole-app data-flow audit (`scripts/audit_api_paths.py`, NEW — keep it)**
Diffs every API call in the frontend (api.js **and** inline calls in 154 files,
1,029 calls) against the live route table. Was 86 dead → now only false
positives (dynamic path segments) plus the intentionally-dead legacy
`financialApi` block, which is now labelled with a DO-NOT-USE header.
Reconnected in the process:
- **Customer directory** → `routers/customers.py` (NEW, extracted from the
  offline legacy `financial.py`). Sales portal customer list + create, Products
  Customers tab were all 404ing.
- **Customer statements + payment reminders** → `routers/statements.py`
  registered. Whole Statements page, the portal statements section and the
  Accounts-Receivable reminder button were dead.
- **`GET /api/resources/{res_id}`** (NEW) — the serving-conversions editor
  fetched it and always 404'd.
- **HR repair tool** → `/accounting/seed-bulk` (gone) repointed to the
  idempotent `/finance/chart-of-accounts/seed`.
- **Member document archive** — inline call in `UnifiedPeoplePage` still used
  the dead `PUT …/archive`; now `DELETE /documents/{id}`.

**5. Cosmetic fixes**
All 5 remaining `<Badge>`-inside-`<p>` hydration warnings app-wide (Dashboard,
Access ×2, Bank, Approvals) — **0 left**. Public bookings: the mobile country
filter was only hiding its trigger on desktop, leaving a mounted Select whose
overlay swallowed clicks on the tabs; the whole subtree is now `sm:hidden`.

**Verified** — `/app/test_reports/iteration_103.json`: **22/22 backend**, 6/6
frontend flows, plus my own browser pass (Shop tab clickable without force,
zero console errors across 4 pages, dashboard money cards live). Test data
cleaned; Gala Ticket back to stock 97 / `sell_online: false`.

> Run `python3 /app/scripts/audit_api_paths.py` after any router change. This
> class of bug (UI calling a path that no longer exists, 404 swallowed by a
> `catch`) has now bitten this app at least 20 times.

### iter319b follow-up — route shadowing self-inflicted, caught by lint
My new `GET /api/resources/{res_id}` was declared at misc.py:207, ABOVE the
literal `GET /api/resources/bookings` (line 289) — a parameterized path matches
literal siblings, so it silently swallowed the bookings endpoint. Moved it
below every 2-segment literal `/resources/...` route with a comment saying why.
Verified: `/resources/bookings` → 200 `[]`, `/resources/{id}` → the resource,
`/resources/consumables/lookup` → 200. App-wide shadow check: **0 shadowed
routes** across all 1008.

## iter 320 — 2026-06 — Email wired, product galleries, API-key vault certified & fixed

**1. Resend wired — email had been DEAD app-wide**
`RESEND_API_KEY` was missing, so `/api/email/send` returned "Email service not
configured" for everything — overdue digests, payslips, approvals, password
resets. Key + `SENDER_EMAIL` + `ORDER_ALERT_EMAIL` added to backend/.env.
Verified: a live test email sent (Resend id eee7e224…).
⚠️ **`5812-global.org` is NOT verified in Resend**, so the sender fell back to
`onboarding@resend.dev`, and Resend's test mode only delivers to the account
owner (silvester@lubwamas.org). Everything is wired; delivery to staff/parents/
customers starts the moment the domain is verified at resend.com/domains and
`SENDER_EMAIL` is switched back to `uganda@5812-Global.org`.

**2. Order notifications** — `routers/email.py::send_email_internal` (NEW:
server-side send for schedulers/hooks, never raises so a mail failure can't
lose an order) + `_notify_order` in public_shop: itemised alert to
`ORDER_ALERT_EMAIL` and a "we got your order" receipt to the buyer. Verified
both landed in `email_log` after a real order.

**3. Product photo galleries** — `POST/DELETE /api/products/{id}/images`
(existing object storage, ≤8 photos, ≤5 MB, image-only), `images[]` on
Product create/update, first photo is the cover. New
`components/ProductGalleryEditor.jsx` in the product form; public shop cards
now show a cover image with a thumbnail strip. Verified upload → serve
(200 image/png) → public listing → delete; non-image rejected.
   *Bug of my own making:* the guard used `find_one(..., {"_id":0,"images":1})`
   — for a product with no images that returns `{}`, which is falsy, so the
   FIRST upload always said "Product not found". Projection now includes `id`.

**4. "Certify the API-keys entry point" — it did NOT work. Four faults:**
   1. `/financial-apis` was routed to `<FinancePage />` in App.js — the
      301-line `FinancialApisPage` was **unreachable**.
   2. `GET /api/financial-apis` used `get_current_user`, so **any** logged-in
      user (volunteer, parent, guest) could read the keys.
   3. Keys were stored and returned **in plaintext** while the UI claimed
      "API keys are encrypted and stored securely".
   4. **Nothing consumed them** — no payment call, no webhook receiver, no
      transaction linkage anywhere in the codebase.
   Fixed 1-3: page routed; admin-only on every verb; secrets encrypted at rest
   with a SECRET_KEY-derived Fernet key (`encrypt_api_key`/`decrypt_api_key`);
   reads return only `key_last4` + `key_set`; blank key on edit = keep current;
   every change audit-logged. Verified: ciphertext in Mongo, plaintext absent,
   server can decrypt, list/create leak nothing.
   **Fault 4 remains** — a real checkout needs provider-specific calls +
   webhook handling, and the user hasn't named their provider yet.

**5. Public page mobile layout** — 5 tabs in a 4-column grid clipped
("Book SpaceBook Resource") and the date range overflowed at 390px. Tabs now
2/3/5 columns responsive, date row wraps. Overflow at 390px: **0**.

Test data cleaned; Gala Ticket left published with one real generated photo so
the shop is demonstrable (stock 97).

## iter364 — 2026-06 (fork) — Family data-loss fixes, parent vs pickup, approval flow, duplicate merge, deep links

### Bugs fixed (all reported by the user this session)
1. **Families disappearing from the Families tab** — `PUT /api/families/{id}` replaced the whole
   document from a `FamilyCreate` payload, so the admin edit dialog (which sends only name/contact/
   address) blanked `location_id` (family fell out of the campus filter → looked deleted) and wiped
   `guardians[]` / `parent_ids[]`. Now a whitelisted partial merge that can never clear the campus.
   `GET /api/families` also lists families with no campus so nothing can become invisible again.
   `scripts/repair_family_locations.py` backfilled 3 already-invisible families (incl. Lubwama Family).
2. **`POST /api/families/bulk-delete`** had no cascade → orphaned children/guests/users/members.
   Now soft-deletes to `deleted_items` and unlinks, same as the single delete.
3. **`PUT /api/families/{id}/members`** unlinked ALL children/parents before re-linking. Now only
   touches the dimensions present in the body and only unlinks ids that are no longer listed.
4. **"Henry Lubega shows a different name / wrong campus" + "editing staff and users doesn't save"** —
   `get_user_full_profile` matched a member row with `{"email": ""}`, so any user without an email
   merged with a random member. New `deps.find_linked_member()` never matches on a blank email and
   rejects `user_id` links whose name/email disagree. `_sync_member_profile` resolves the link from
   `users.member_id` / pre-edit values (rename-safe) and pins `users.member_id`.
   `scripts/repair_person_links.py` fixed a guest whose members-mirror carried another user's identity.
   `photo_url` added to ACCOUNT_FIELDS (was silently dropped on save).
5. **Profile pictures "change but don't"** — `_save_photo` wrote the same object key every time, so
   the URL never changed and the browser/CDN served the cached old image. Keys now carry a random
   suffix, and the new URL is mirrored onto every copy of the person (user, member, guest, guardian row).
6. **Social case deep links** — `/social-work?case=<id>` / `?case_id=` / `?subject_id=` now open the
   case (SocialWorkPage had no query-param handling); opening a case puts `?case=<id>` in the URL.
   `GET /api/social-work/cases` accepts `subject_id`.
7. **Social profile → child profile deep link** — `/people?open=<id>&kind=child|member|family`
   (plus `?tab=`, `?child=`, `?family=`) now resolves the target with a direct GET and opens its dialog.
8. **Outreach planning showed past/cancelled events** — `outreach-events` now starts at today (was
   today-14d) and excludes cancelled/canceled/completed/closed/done/archived; `GET /plans` hides past
   plans (`include_past=true` to opt in) and plans whose event was cancelled; `my-slots` drops
   cancelled-event slots.

### Features added
- **Parent vs authorised pickup person**: household adults carry `is_parent` / `can_pickup` /
  `parent_locked`. Spouse/Guardian/parent relationships lock to parent; anyone else can be
  "authorised pickup only". Asked in both the portal and the admin household form
  (`components/family/HouseholdPersonForm.jsx`). Kiosk household rows expose the flags.
  `scripts/backfill_guardian_roles.py` migrated existing rows.
- **Two parent sections** (portal + admin): read-only "On record with staff" (profiles staff own)
  and editable "Added by your household", plus a separate "Authorised pickup only" card.
- **Front-end approval flow for member edits**: new `family_change_requests` collection +
  `routers/members/family_approvals.py`. Portal edits to a guardian, a child or family details are
  queued with before→after diffs instead of saving; rows show "Change awaiting review"; the admin
  Family Approvals tab is always visible and shows the diffs with Approve / Reject.
- **Duplicate people detector + merge** (`routers/members/dedupe.py`,
  `components/admin/DuplicatePeoplePanel.jsx` inside HR → Staff & Users):
  `GET /api/people/duplicates` clusters records across users/members/guests/children by link and
  name, flags "confident" groups (shared email/phone/national id), and merges by repointing ~25
  reference fields, filling blanks on the keeper and archiving the duplicates. Auto-merge only
  touches confident groups.

### Testing
- `tests/test_iter364_family_dedupe_photos.py` (14 tests, testing agent) and
  `tests/test_iter364b_deeplinks_and_outreach.py` (6 tests) — all passing.
- Report: `/app/test_reports/iteration_241.json` (0 critical, 2 minor — both fixed).

## iter365 — 2026-06 — Duplicate merges executed + search-first rollout

### Duplicates merged (user-approved)
- **Henry Lubega**: kept the staff account with the login (`87785c67…`, Poultry, Zimba Farm) and folded
  `mem_e5f9cdc0` into it; the placeholder email `example@test.com` was deliberately NOT inherited.
- **Katelyn Lubwama**: kept the admin account (`8646388b…`, katelyn@lubwamas.org) and folded the
  guest/gmail account into it — `katelynlubwama@gmail.com` is now stored in `alt_emails`, so her login
  never changed underneath her.
- Merge hardening: `POST /api/people/duplicates/merge` accepts `skip_fields`, never copies a
  placeholder email (`@example.*`, `@test.*`, `no@`, `none@`, `na@`) onto a real account, and keeps a
  second real email as `alt_emails` instead of overwriting the login address. The review list now also
  includes records with no campus on file. Duplicate groups: 2 → **0**.

### Search-first ("type to find before creating") rollout
- New `components/StaffPicker.jsx` — type-to-find over an already-loaded list (no new endpoint).
- **HR**: 7 long staff dropdowns replaced (salary, manual payslip, contract issue, document request,
  leave allocations, leave "file for", timesheet-on-behalf).
- **Check-ins**: manual check-in name is now a `PersonPicker` that links `member_id` (so attendance
  lands on the person's record) and auto-sets the type; unmatched names become an explicit walk-in.
  The parent check-in lookup now finds a parent by name too and runs the lookup on pick.
- **Social Work**: the "new case" subject-kind + subject dropdowns (125+ children) are one search box
  that spans children and adults and sets `subject_kind` from the picked record; the payment
  sponsor/payee field searches existing people before accepting free text.
- **Tasks**: board "Assign Members" is type-to-find, still campus-scoped.
- **POS**: the customer box now also surfaces "Already in the system" people; picking one creates a
  customer linked to that person (`person_id`/`person_type`, and their record is flagged
  `is_customer`) instead of a fresh duplicate.

### Bug fixed (found by the testing agent)
- **Accounts without an email hung for 60s → 502.** `users.email` had a plain unique index, so every
  email-less account collided on `email: ""`. The index is now unique only where an email exists
  (`partialFilterExpression: {email: {$gt: ""}}`, recreated idempotently in `db_indexes.py`), and a
  genuine duplicate email now returns a clean 400.

### Testing
- `tests/test_iter365_pickers_and_merge.py` (17), `tests/test_iter365c_users_without_email.py` (3),
  plus iter364 suites — 40 tests passing. Report: `/app/test_reports/iteration_242.json`.

## iter366 — 2026-06 — Shipments: similar-item consolidation for customs

User request: "add one button to identify items with similar names or descriptions and whether they
are in the same packaging or different boxes… similar items with different box numbers shown with one
line but quantity and value adjusted, box numbers shown as 24 & 25… allow the user to combine in
multiple scenarios or delete repeated items to avoid customs confusion."

- **New `Similar items` button** on the shipment toolbar (`ship-similar-items-btn`) →
  `components/shipments/SimilarItemsDialog.jsx`.
- **Backend** `routers/shipments_pkg/similar.py`:
  - `GET /api/shipments/{id}/similar-items?sensitivity=strict|normal|loose` — clusters items by token
    overlap + fuzzy name match (barcode match = certain), reporting per group: same box vs N boxes,
    box label written **"Boxes 24 & 25"**, total qty, total value, weight, an `exact_repeat` flag for
    the same line typed twice, a suggested keeper and a suggested action.
  - `POST /api/shipments/{id}/items/consolidate` — modes `combine` (all rows), `combine_same_box`
    (only rows sharing the keeper's box) and `delete_repeats` (drop the repeats, keeper untouched).
    Combining sums quantity, re-derives the unit value so the customs line total is unchanged, records
    `box_label` / `combined_boxes` / `consolidated_from`, and keeps the original rows for undo.
  - `POST /api/shipments/{id}/items/{item_id}/undo-consolidate` — "Split back" restores the originals.
- Manifest/invoice PDFs print the combined box label for a consolidated line (`_loc_str`).
- The combined line's name is editable in the dialog and pre-filled with the common wording
  ("Children's clothes size 14/12/10" → "Children's clothes"); rows can be unticked to exclude a
  false match, and the preview qty/value update live. Consolidated lines stay visible when
  "hide packed" is on so the undo is reachable.
- On the live 2026 Shipment (391 items): strict finds 19 groups / 25 extra lines / 13 spread across boxes.
- Tests: `tests/test_iter366_similar_items.py` (7) + testing agent report
  `/app/test_reports/iteration_243.json` — 0 issues, both suites green.

## iter367 — 2026-06 — Sub-location departments fix + fixed-asset improvements vs repairs

### Bug: "sublocation departments aren't being loaded" when entering a transaction
- The transaction form resolved the picked sub-location back to its **parent campus** and asked for
  `GET /api/departments?location_id=<campus>`. Departments here are tagged with the SUB-LOCATION id
  (Poultry / Piggery / Gardening → Zimba Farm; Child Care / Kitchen / Medical → 58:12 Shelter), so
  those never appeared — only the four campus-level ones did.
- `list_departments` now accepts a `sublocation_id` **and** accepts a sub-location passed as
  `location_id` (it resolves the parent itself). It returns the sub-location's own departments plus
  the campus-wide ones, sub-location ones first. Fixed in both the QuickPost form and the
  journal-entry edit form (FinancePage). Verified live: picking Zimba Farm now lists
  Gardening / Piggery / Poultry ahead of 58:12 Education / Admin / Outreach / Social Work.

### Fixed assets: improvement vs repair (user chose option "c" — the distinction only, no ledger postings yet)
- New `routers/finance/assets.py` (`/api/finance/assets`) in the LIVE finance package with collection
  `finance_assets`. NOTE: the old `routers/financial.py` asset endpoints are **dead code** — that
  router is not registered since iter246; its dangling `PUT /financial/assets/{id}/valuation`
  decorator (which silently attached to the reconciliation handler) was cleaned up.
- Register: purchase cost, capitalised improvements, repairs to date, carried cost, plus roll-ups.
- `POST /api/finance/assets/{id}/spend` with `kind: improvement|repair`:
  * **improvement** — extends life or capacity (new roof, deeper borehole, replacement engine) →
    added to the asset's carried cost, optional "extra years of life" extends `depreciation_years`.
  * **repair** — keeps it working (servicing, paint, tyres) → logged as maintenance history only,
    the asset's value never moves.
  Deleting an improvement rolls the cost (and the extra life) back.
- `PUT /api/finance/assets/{id}/valuation` records revaluations with history.
- New **Fixed Assets** tab in Finance (`components/finance/AssetsRegister.jsx`) with the plain-English
  improvement-vs-repair guidance, the register, and the "Log spend" chooser.
- Assets with no campus on file still appear in the register (same class of bug as the families fix).
- Out of scope for now (offered, user deferred): automatic depreciation journal entries, disposal
  gain/loss postings, capitalisation threshold prompts, and the Fixed Asset / Accumulated
  Depreciation / Repairs & Maintenance COA accounts.

### Tests
- `tests/test_iter367_departments_and_assets.py` (7) — sub-location department resolution both ways,
  capitalise/repair behaviour, validation, rollback, valuation. All green (14 with iter366).

## iter380 — Vendor auto-populate on financial entries + campus tasks on calendars (2026-06, June)
Reported: "Existing Vendors are not auto populating when making financial entries" and
"staff should see all tasks of their campus/location even on their calendars".

Root causes (three, all in the vendor path):
1. `/api/finance/transactions/expense` stored `payee` on the journal entry but never
   created/linked a vendor profile — so a name typed once was never remembered.
2. `/api/vendors` + `/api/vendors/suggest` filtered on `location_id` only, dropping
   vendors tagged with `campus_id` (auto-created) or with neither tag (imports).
3. `_vendor_stats` counted only the legacy `expenses` collection, so ledger-era
   vendors looked "no activity" and were swept up by the stale-vendor cleanup.

Changes:
- `routers/donors_vendors.py`: new `_vendor_scope()` (widened campus scope),
  `_ledger_payee_total()` folded into `_vendor_stats`, `suggest_vendors` also offers
  previously-used ledger payees ("used before"), new `POST /api/vendors` (manual add,
  idempotent — re-activates an existing name).
- `routers/finance/transactions.py`: expense upserts the vendor and stores `vendor_id`.
- `routers/finance/journal.py`: split/manual JE now persists `payee` + upserts vendor.
- `routers/finance/assets.py`: asset purchase / asset spend pass `payee` through.
- `routers/portal.py`: portal expense claim stores `vendor`.
- `routers/tasks.py` `resolve_allowed_board_ids`: parent-campus walk (sub-location staff
  now get campus-level boards) and `allow_all_restricted=is_system_admin` so restricted
  sub-location boards (Shelter, Zimba Farm) appear on the campus calendar.
- Frontend: VendorPicker added to AssetsRegister (Bought from / Paid to) and Portal
  expense claim ("Paid to"); VendorsPage gained Add-vendor dialog + Archive button.

Tests: `backend/tests/test_iter380_vendor_autocomplete.py` (5 passed);
frontend flows via testing agent `/app/test_reports/iteration_250.json` (6/7 PASS,
1 partial due to test-side combobox flake — covered by the backend test).

## iter381 — Serious payroll: statutory deductions, employer contributions, remittance (2026-06)
Asked for: deductions set in HR settings must actually be used, be visible and editable
per employee, plus employer contributions (added to the cheque or employer-only) that are
properly accounted for in finance.

Root cause found: `hr_settings.compliance_lines` were saved but **never read** during payslip
generation — only the per-employee `line_items` were applied. Payroll also posted a single
Dr 5000 / Cr Bank line, so withheld tax and employer cost never appeared in the books.

New `backend/routers/payroll_engine.py` is the single source of truth:
- campus lines auto-apply to every payslip (`compliance_lines_for` walks up to the parent
  campus so sub-locations inherit),
- `type`: deduct from staff / add to pay / **employer_contribution** (+ `mode`:
  `employer_cost` | `add_to_pay`),
- progressive `bands` support (Uganda URA PAYE seeded; verified 410k → 25,000),
- per-employee `hr_salaries.statutory_overrides = {key: {enabled, amount, is_percentage}}`
  for a different rate or an opt-out,
- optional per-line `account_code` (employer expense) and `liability_account_code` (default 2200).

Wired into: payslip generate, preview, manual slip and manual payslip edit (hr.py); payslip
now stores `employer_contributions`, `statutory_withheld`, `total_cost`.

Ledger (`finance/postings.py post_payroll_payslip`) now posts the real shape:
  Dr 5002 Wages & Salaries (net + withheld) · Dr employer line account per contribution ·
  Cr 2200 Taxes Payable (withheld + employer statutory) · Cr bank (net paid).

New report: `GET /api/hr/payroll/remittance(.csv|.pdf)` — PAYE/NSSF/insurance owed per
statutory line, broken down by the staff member it came from, branded PDF + FX aware.

Frontend: `components/hr/ComplianceLinesEditor.jsx` (type/mode/accounts/bands),
`components/hr/StatutoryOverrides.jsx` (per-employee rate + opt-out on the salary dialog),
`components/hr/RemittanceDialog.jsx`; payslip cards show "Employer / Cost", the generate
preview gained Employer + Total cost columns, payslip PDF gained an "Employer contributions"
section with Total cost of employment. HR Settings now re-reads from the server on open.

Presets updated for Uganda / Kenya / USA / Haiti / Thailand with employer-side lines and
PAYE bands.

Tests: `backend/tests/test_iter381_statutory_payroll.py` (5 passed — bands, modes, overrides,
split JE, remittance JSON/CSV/PDF). Frontend: `/app/test_reports/iteration_251.json` 8/8 PASS.
Note: `test_iter215` was updated — net no longer equals gross because statutory lines apply.
Campus loc_419f5d5e now has PAYE (bands), NSSF Employee 5%, NSSF Employer 10% configured.

## iter382 — Remittance payments, dual approval, payslip email, live finance cards (2026-06)
Four follow-ups the user asked for in one pass.

1. **Remittance payments** (`POST /api/hr/payroll/remittance/pay`,
   `GET /api/hr/payroll/remittance/payments`): pick the statutory lines, pick the bank/cash
   account, add a filing reference → posts Dr 2200 (per line's liability account) /
   Cr chosen account, stores a `payroll_remittances` record, and the report now reports
   `remitted` / `outstanding` per line (and `total_remitted` / `total_outstanding`) so it
   says what is still OWED. UI: outstanding column + tick boxes + payment form + filing
   history in `components/hr/RemittanceDialog.jsx`. Paid-from list is limited to real
   cash/bank accounts.
2. **Dual approval** (`_require_dual_approval` in hr.py): each Approve adds one signature to
   `payslip.approvals`; the same person twice is still one. Marking paid (single or
   `pay-batch`) is refused with a plain-English 400 until two different people have signed.
   Per-campus switch `hr_settings.dual_approval` (default ON) with a toggle in HR Settings.
   The card shows "Approved by A + B" and the button becomes "2nd Approval" (disabled for
   whoever already signed).
3. **Payslip email on payday** (`_email_payslip`): emails the staff member their payslip PDF
   when it flips to paid; `hr_settings.email_payslips` (default ON). Records
   `payslip_emailed_at` or a readable `payslip_email_error` on the payslip — never blocks the
   payment. NOTE: the preview pod cannot reach the configured SMTP host, so this currently
   records "Email was not accepted" rather than sending. Needs working email settings.
4. **Live finance cards**: DashboardPage subscribes to the existing `dataEvents
   'finance-changed'` bus and to `visibilitychange`, so the money cards update the moment an
   entry is posted anywhere in the SPA (payslip payment and remittance payment now emit too).

Also fixed: the "Payday vs ledger" banner falsely reported a gap after iter381, because the
payroll JE total now includes withheld tax + employer cost. It compares against the
"Net pay" credit line now (legacy two-line entries still fall back to the JE total).

Tests: `backend/tests/test_iter382_remittance_and_approvals.py` (4 passed) + iter381 still
green; frontend `/app/test_reports/iteration_252.json` 7/7 PASS (full two-admin signature
flow, remittance payment + ledger check, live dashboard refresh).
Cleanup: all test payslips, payroll/remittance journal entries, the test expense and the
temporary second admin account created during testing were removed from the database.

## iter383 — Calendar overhaul: event types, multi-day spans, ticket finance, my-calendars (2026-06)
Asked for: editable event types, events lasting more than one day, ticket prices enforced and
wired to sales/finance, default capacity 5, imported calendars that only the importer sees
unless shared, a typical "my calendars" tick list, webcal import, plus "multi-day events
should spread across their days and events should be ordered earliest first".

Backend (`routers/events.py`):
- `_validate_event_money_and_dates`: a non-free event must carry a price or a priced tier
  (this was the "ticket prices are missing" bug); end_date can't precede date.
- `_resolve_capacity`: capacity defaults to the chosen venue's/sub-location's capacity,
  otherwise 5 (`models.py EventCreate.capacity = 5`).
- Imported calendars are first-class: `imported_calendars` collection, `calendar_id` stamped
  on each imported event; `GET /events/imported-calendars`, `PUT .../share`
  (user_ids + location_ids), `DELETE ...`, `POST .../refresh`; `POST /events/import/ical-url`
  fetches a `webcal://`/https .ics feed server-side; the paste import now takes a name and
  honours DTEND (multi-day). `list_events` grants visibility by owner, direct share or
  campus share.
- `GET/PUT /events/calendar-prefs`: per-user hidden campuses / hidden calendars / holidays /
  task scope (everything on until unticked).
- Ticket money: `postings.post_event_ticket_sale` (Dr campus cash or 1030 for card/mobile,
  Cr 4100 Sales Revenue, booked at the EVENT's campus) called from
  `PUT /public/bookings/{id}/mark-paid`, which now returns `finance_posted`.

Frontend:
- `components/calendar/CalendarsPanel.jsx` — tick list of campuses/sub-locations and imported
  calendars with share / refresh / remove, holidays tick and task scope; prefs persist server-side.
- `components/calendar/EventTypesDialog.jsx` — add/rename/recolour/remove event types; the
  calendar's type dropdowns and legend are now driven by `/event-types` (custom hex colours).
- Create dialog gained **End date**; capacity starts at 5 and follows the picked venue.
- Import dialog takes a calendar name and a webcal/https link.
- Month view renders a multi-day run as ONE continuous bar (square inner edges, ◀ ▶
  continuation arrows, title/time on the start day); week/day view gained an **all-day strip**
  so a run spans the week instead of landing in its start hour. Each day is ordered
  multi-day/all-day first, then timed events earliest-first.

BUG FIXED (user: "event edits fail if user didnt create the event"): per-day copies of a
multi-day event carried a synthetic id (`evt_x_d2`), so editing or deleting from any day but
the first PUT/DELETEd a non-existent id and showed a generic "Failed to update event". Items
now carry `_eventId` and every write uses it; error toasts show the server's message.

Email: provider switched from the unreachable SMTP host to **Resend**, and
`POST /admin/system-settings/test-email` now falls back to the env `RESEND_API_KEY` /
`SENDER_EMAIL` like live sending does (the Test button is no longer disabled). Sender set to
`noreply@5812uganda.org` ("58:12 Uganda") per the user; live test email delivered
(Resend message id returned) and a paid payslip emailed its PDF successfully
(`payslip_emailed_at` set, no error).

Tests: `backend/tests/test_iter383_events_calendars.py` (7 passed);
frontend `/app/test_reports/iteration_253.json` 10/10 PASS incl. the multi-day edit fix.
Cleanup: all QA/ITER383 events, bookings, ticket JEs, duplicate "Test Type" event types and
imported calendars removed from the DB.

## iter384 — Drag to reschedule, event reminders, frequent calendar sync (2026-06)
Asked for: drag events to reschedule or extend across days; email ticket holders the day
before; refresh subscribed webcal calendars far more often than nightly ("hourly or even as
new events are added / when the user visits the calendar page").

Drag to reschedule (`pages/CalendarPage.jsx`):
- Month chips are draggable; dropping on a day moves the event and KEEPS its length
  (`date` + recomputed `end_date`). Day cells highlight as a drop target
  (`data-testid="cal-cell-YYYY-MM-DD"`).
- A grip on the right edge of the last day (`cal-resize-<id>`) stretches the run:
  dropping on a later day sets `end_date`; dropping before the start refuses with
  "An event can't end before it starts" and writes nothing.
- Optimistic move, then confirmed against the API; 409 says the venue is taken, and a
  series occurrence is changed on its own (with a toast saying so).

Platform crons (`.emergent/crons.yml` + new `backend/routers/cron.py`, secret
`WEBHOOK_CRON_SECRET` in backend/.env):
- `event-reminders` — 08:00 Africa/Kampala daily: emails every ticket holder for tomorrow's
  events (including `pending_payment` holders, with a line about settling at the door),
  stamps `reminder_sent_at` so nobody is emailed twice.
- `calendar-sync` — every 15 minutes: re-pulls subscribed `source_url` calendars whose
  `last_synced_at` is older than 30 minutes, recording `last_sync_error` when a feed breaks.
- Both verify `Authorization: Bearer $WEBHOOK_CRON_SECRET` in constant time, dedupe on
  `X-Webhook-Id` via `cron_runs`, ack 2xx immediately and do the work in a background task.
- Plus `POST /events/imported-calendars/sync-stale` — the calendar page calls it on open, so
  a feed is refreshed on visit (15-minute staleness window) without waiting for the cron.

Tests: `backend/tests/test_iter384_crons_and_drag.py` 5/5 (auth rejection, idempotent
delivery, reminder sent exactly once, sync-stale shape, drag move/resize payloads incl. the
end<start rejection); frontend `/app/test_reports/iteration_254.json` — move, resize and
invalid-resize all PASS via dispatched HTML5 DnD events.
Housekeeping: deleted 33 leftover TEST_/QA_/CRONCHECK events (and their bookings) left by
earlier iterations, so the customer's calendar is clean. NOTE for future tests: Playwright's
native `drag_to()` does not trigger these HTML5 handlers — dispatch dragstart/dragover/drop.

## iter385 — 2026-06 · Checklist sink-to-bottom, private events, passcode calendar links

**1. Task checklist (`frontend/src/pages/kanban/CardDetailDialog.jsx`)**
- Ticking an item now drops it to the very bottom of the list; unticking lifts it back to
  the end of the still-open items (`sinkCompleted` stable partition).
- Checklist edits (tick, add, delete) persist immediately via `PUT /tasks/{id}` through
  `commitChecklist`. Before this, a tick was only saved if you happened to blur the title
  or description afterwards — ticks were silently lost.
- Added `checklist-item-{i}` / `checklist-toggle-{i}` / `checklist-text-{i}` /
  `checklist-remove-{i}` test ids.

**2. Private events (`visibility: "private"` + `invitee_ids`)**
- `models.py`: `invitee_ids` on EventCreate/EventUpdate.
- `routers/events.py`: `_is_private_event` / `_can_see_private` / `_redact_private_event`.
  `GET /events` returns an opaque stub (`title: "Busy"`, `type: "busy"`,
  `private_blocked: true`, dates/times/venue kept, description + location stripped) for
  anyone who isn't the creator, an invitee, or a system admin — so the slot still blocks
  everyone's availability without leaking what it is. `GET /events/{id}` → 403 for them.
- `_find_venue_conflict` reports a private clash as "Private event" instead of its title.
- Private events are excluded from every share feed (`_fetch_public_events`,
  `_fetch_events_for_config`).
- `CalendarPage.jsx`: `PrivacyPicker` (checkbox + campus-scoped guest list) on the create
  and edit forms, a "Private · N guests" badge on the detail drawer, grey `busy` colour for
  redacted blocks, and they're non-draggable / non-openable.
- Staff list now comes from `GET /admin/users/directory` (staff-safe, campus-scoped) and is
  always loaded — it used to load only when an imported calendar existed.

**3. Passcode-gated whole-calendar share links**
- `calendar_share_configs` gained `include_all_events`, `requires_passcode`,
  `passcode_hash` (bcrypt), `expires_at`.
- `include_all_events` = every event in the chosen campuses, public or internal, EXCEPT
  anything marked private and except other people's imported feeds. Requires a passcode of
  4+ chars (400 otherwise).
- `GET /public/calendar/user/{token}` and `…{token}.ics` take `?passcode=` — 401
  `passcode_required` / `passcode_invalid`, throttled 10 attempts / 10 min per IP via
  `enforce_public_rate_limit`. Expired links 404.
- The hash never leaves the server (`SHARE_CONFIG_PUBLIC_PROJECTION`).
- `PublicCalendarPage.jsx` shows a passcode screen on 401 and keeps the code in
  sessionStorage; `CalendarPage.jsx` share dialog gained the whole-calendar checkbox,
  passcode field, expiry select, and renders the subscribe URL with `?passcode=` baked in
  right after creation (the plaintext is only known client-side at that moment).

Tests: `backend/tests/test_iter385_private_events_and_passcode_share.py` 4/4. Frontend
verified by Playwright: sink-to-bottom + untick + instant persistence, privacy picker and
guest list render, share dialog at 1920 and 390 px with no overflow.

**4. Production 405 on login at www.5812uganda.org — DIAGNOSED, NOT A CODE BUG**
The hostname does not point at the user's Ubuntu/Docker appliance at all:
- `5812uganda.org` (apex) has no DNS record; only `www` resolves, to Cloudflare (104.21.x).
- `POST /api/auth/login` → `405` with `allow: GET, HEAD`, `server: cloudflare` — a
  static-only host answering a POST. `GET /healthz` returns the SPA index.html instead of
  Caddy's `ok`, and `GET /api/health` also returns index.html. The appliance's own
  `backend-1` log shows ONLY `127.0.0.1 GET /api/health` (its internal healthcheck) — zero
  external traffic.
- Caddy logs confirm it is listening on `:80` only (`SITE_DOMAIN` unset).
- Fix is DNS/hosting, not code: point www (and the apex) at the appliance — A record to the
  host IP, or `docker compose --profile tunnel up -d` with the Cloudflare Tunnel public
  hostname mapped to `http://caddy:80` — and remove whatever Cloudflare Pages/static
  project currently claims `www.5812uganda.org`. The shipped bundle is correct: it has no
  backend URL baked in, so it calls `/api/...` relative to the origin.

## iter386 — 2026-06 · HR pay masking + corrected 405 root cause

**HR pay amounts masked by default (`frontend/src/pages/HRPage.jsx`)**
- New `showAmounts` state (session-only, defaults to OFF). Salaries tab shows `•••••`
  instead of `{currency} {base_salary}`; Payslips tab masks net, gross, employer
  contributions and total cost.
- One shared "Show pay / Hide pay" Eye/EyeOff toggle rendered in both tab headers
  (`hr-amounts-toggle`, `hr-amounts-toggle-payslips`) — flipping either reveals both.
- Amounts inside the Add/Edit Salary dialog and payslip PDFs are untouched (you opened
  those deliberately).
- Verified by Playwright: 10 salary rows masked on load, revealed after the toggle, payslip
  net/gross/employer masked on the other tab, no overflow at 1920.

**405 on login — CORRECTED root cause (supersedes iter385 §4)**
Earlier conclusion (Cloudflare Pages) was WRONG. The user confirmed: no Pages project,
cloudflared is running, and the tunnel public hostname is `www.5812uganda.org →
http://caddy:80`. The tunnel works fine. The decisive clue is `last-modified:
Wed, 22 Jul 2026 02:57:02 GMT`, identical on `/` and on every `/static/*` asset, plus a
Caddy-style etag — those are the mtimes baked into the `connect-frontend` Docker image.
- `appliance/docker-compose.yml:59-73` — the caddy service has NO bind mount for the
  Caddyfile; both `/srv` and `/etc/caddy/Caddyfile` come from
  `ghcr.io/silvesterlubwama/connect-frontend:latest`.
- The box is therefore running a **22 July image**, whose Caddyfile did not proxy `/api/*`
  on the plain-HTTP `:80` site. Requests arriving from the tunnel with Host
  `www.5812uganda.org` fall into the file_server, which answers a POST with
  `405 Allow: GET, HEAD` and answers `/healthz` + `/api/health` with index.html. Exactly
  the observed behaviour.
- The CURRENT `appliance/Caddyfile:78-100` `:80` block does have `handle /healthz`,
  `handle /api/*` → `{$BACKEND_UPSTREAM:backend:8001}` and the websocket route. So the fix
  is purely `docker compose pull && docker compose up -d` (image refresh), NOT a code or
  DNS change.
- Verification after they pull: `curl -s http://localhost/healthz` must print `ok` (not
  HTML), and `curl -sI https://www.5812uganda.org/ | grep last-modified` must show a recent
  date. `.github/workflows/docker-publish.yml:12-19` publishes `:latest` on every push to
  main/master, so if `:latest` is still July they need a successful Actions run first.
- Separately: the apex `5812uganda.org` still has NO DNS record — needs a second public
  hostname on the tunnel pointing at the same service.

## iter387 — 2026-06 · Statutory lines: per-line opt-in + fixed-amount brackets

**Reported:** "payslips auto issue employer contributions even when the parameter is not
set on the employee."

**Investigation:** no maths bug. `payroll_engine._resolve` treated "no entry in
`hr_salaries.statutory_overrides`" as *apply the campus line*; only an explicit
`{enabled: false}` switched it off. `hr_settings` for `loc_419f5d5e` carried
*NSSF Employer 10% · employer_cost*, and 8 of 10 salary records had
`statutory_overrides: null`, so everybody got the 10%. The per-employee Switch also
rendered as already-ON (`ov.enabled !== false`), which made it look configured.
Sub-campuses inherited it through `compliance_lines_for`. Verified the opt-out itself
worked: `{enabled: false}` → 0.

**Fix (user chose per-line control):**
- `compliance_lines[].applies_to: "everyone" | "opt_in"` (absent = "everyone", so existing
  campus data behaves exactly as before). `_resolve` returns None for an opt-in line unless
  the employee has `{enabled: true}` — a rate alone is not consent.
- `ComplianceLinesEditor.jsx`: "Applies to" select per line + amber hint on opt-in.
- `StatutoryOverrides.jsx`: the employee Switch now defaults OFF for opt-in lines
  (`optIn ? ov.enabled === true : ov.enabled !== false`) and the row is labelled
  "only if switched on".

**Fix 2 — fixed-amount earnings brackets** (user: "deductions based on a rate instead of a
percentage, i.e. earn up to X and your deduction is Y"):
- `compliance_lines[].band_mode: "progressive" | "bracket_amount"` (absent = progressive).
- `_from_bracket()` is a lookup, NOT progressive: bands are sorted, the first whose `up_to`
  >= gross wins and contributes its flat `amount`. A band with a blank limit is the "and
  above" catch-all; without one, pay above the top bracket attracts nothing.
- Band editor renders `pay <amount>` instead of `<rate> %` in bracket mode;
  `addBand` now seeds `{up_to, rate, amount}`.

**Fix 3 — recompute drafts** `POST /api/hr/payslips/recompute-statutory` (director+, body
`{period?}`). Peels `source == "statutory"` rows off DRAFT payslips, re-runs
`apply_statutory_lines`, and adjusts deductions/allowances by the delta so unpaid-leave
proration survives. Approved/paid payslips untouched. Wired to a "Recompute Statutory"
button on the Payslips tab (`recompute-statutory-btn`).

**Data migration run against the preview DB:**
- All `employer_contribution` lines → `applies_to: "opt_in"`; all others → `"everyone"`
  (1 settings doc).
- Cleared the one explicit `nssf_employer` enable (Christopher Ssekito) — user said nobody
  should have it on for now.
- Recompute: `{drafts: 19, updated: 15, unchanged: 4}`. Every draft now shows
  `employer_contributions: 0`. PAYE/NSSF-employee deductions verified intact — gross
  1,000,000 → net 748,000 (PAYE 202,000 + NSSF 50,000), and Christopher's 7% NSSF override
  → net 728,000.

Tests: `tests/test_iter387_statutory_optin_and_brackets.py` 9/9. Re-ran iter381, iter382,
iter215, iter385 → 26 passed. Frontend verified by Playwright: "Applies to" select flips to
opt-in with the hint, PAYE band editor switches to 5 `pay` amount inputs and 0 rate inputs,
no overflow at 1920.

**Pre-existing stale tests (NOT caused by this work)** — `test_iter206`, `test_iter210`,
`test_iter211` fail against endpoints that no longer exist: `/api/financial/donations` and
friends were removed in iter246 ("iter246 dropped the old financial/accounting/statements
routers", server.py:523), and iter211 marks a payslip paid with a single approval, which
iter382's dual-approval rule now rejects. They need rewriting or deleting; they do not
indicate a live regression.

## iter388 — 2026-06 · Pay visibility by role, statutory audit trail, Uganda LST presets

**1. Role-based pay visibility**
- `deps.py`: `can_view_pay(user)` = `has_module_access(user,"hr") or has_module_access(user,"finance")`
  (Director+ auto-passes via PRIVILEGED_ROLES), plus the `require_pay_view` dependency.
- `GET /hr/salaries` and `GET /hr/salaries/history` moved from `require_hr` to
  `require_pay_view` — finance gains access, everyone else gets 403.
- `_hr_scope(..., pay_sensitive=True)`: campus-wide scope is now decided by `can_view_pay`
  rather than a hardcoded role set, so a plain **Manager or Coordinator without an HR or
  finance grant sees only their own payslip**. Timesheets and leave keep the old wider
  manager scope (pay_sensitive defaults False) so approvals still work.
- `GET /auth/me` returns a computed `can_view_pay` flag; `HRPage.jsx` derives
  `payVisible = canViewPay && showAmounts` and hides the Show/Hide pay toggle entirely when
  the right is absent, so there is no reveal path at all.

**2. Statutory toggle audit trail**
- `hr.py` `_describe_override()` + `_diff_statutory_overrides()`: `PUT /hr/salaries/{id}`
  now diffs `statutory_overrides` line by line into `changes["statutory:<line_key>"]` with
  readable states ("campus default", "on", "off", "on, 7%") instead of logging one opaque
  dict. Flows through the existing `hr_salary_history` doc, so who/when/why
  (`changed_by_name`, `changed_at`, `reason`) were already captured.
- `HRPage.jsx` Salary Change History dialog: `statutory:` keys render with a small
  "statutory" badge and the line name; `fmtV` summarises legacy object blobs as
  "N override(s)" instead of `[object Object]`.

**3. Uganda Local Service Tax presets**
- `COMPLIANCE_OPTIONS["Uganda"]`: the old flat "LST 5000" entry replaced by two
  `band_mode: "bracket_amount"` presets with 11 brackets each —
  *LST — annual* (0 / 5k / 10k / 20k / 30k / 40k / 60k / 70k / 80k / 90k / 100k, per the
  Local Governments (Amendment) (No. 2) Act 2008 schedule for persons in gainful
  employment) and *LST — monthly instalment* (exactly a quarter of each, for the four
  instalments due Jul–Oct).
- `ComplianceOptionsPicker` shows "(11 brackets)" instead of a meaningless "0" for
  band-based presets.

**Data housekeeping on the preview DB**
- Reverted the demo enrolment: no salary has an `nssf_employer` override, total employer
  contributions across all drafts = 0.
- Deleted accumulated test fixtures that were polluting the real HR list: 31 payslips,
  7 salaries, 8 salary-history rows and 4 users named `TEST_iter*` / `Iter<n> *`
  (7 of the 14 "staff salaries" on screen were test rows from earlier iterations).

Tests: `tests/test_iter388_pay_visibility_and_lst.py` 7/7 (incl. a Coordinator proving 403
on salaries and own-payslips-only, and the same user regaining access after
`PUT /admin/module-access/users/{id}` grants `hr`). Re-ran iter381, iter382, iter215,
iter387 → 28 passed. Browser: toggle hidden/shown correctly, amounts masked on load and
revealed on click at both 1920 and 390 px, history dialog shows
"statutory | Nssf Employer: campus default → on", both LST presets listed.

## iter389 — 2026-06 · LST collection window + employer-covered first instalment

**1. Collection window per compliance line**
- `compliance_lines[].active_months: [int]` (1-12; absent/empty = every month).
  `payroll_engine.months_of()` / `in_collection_window()` skip the line entirely on a
  payslip outside the window. Day-precise date ranges were considered and rejected: a
  payslip belongs to a whole month, so months are as fine-grained as it can get.
- `apply_statutory_lines(..., period="YYYY-MM")` — the period is now threaded through all
  four call sites in hr.py (preview 1103, manual one-off 1246, bulk generate 1581,
  recompute-statutory 1846). **Omitting `period` keeps the old behaviour** (window ignored)
  so nothing silently loses a deduction.
- LST presets ship pre-windowed: *annual* → `[7]` (July only — a full year's amount
  collected four times would have been a nasty bug), *monthly instalment* → `[7,8,9,10]`.
- `ComplianceLinesEditor.jsx`: 12 month chips, "Only collect in these months".
  `StatutoryOverrides.jsx` shows "· Jul Aug Sep Oct only" under the line name.

**2. A late joiner simply misses the collection** — per the user's decision, there is no
per-person month override and no catch-up. Out of window = no deduction.

**3. Employer covers the employee's first instalment**
- Per-employee override gains `employer_pays: bool`, `employer_share: float` (default 100),
  and `employer_pays_cycle: str` (stamped once used).
- `_employer_cover()` returns the share only while the payslip is inside the stamped cycle.
  The deduction then splits: the employer slice becomes an `employer_contribution` item
  (`covered_for_employee: true`, `mode: employer_cost`) and the employee pays the rest.
  **Both slices still credit the same liability account**, so the authority is owed the
  full amount and remittance totals stay whole.
- NOT added to gross, so PAYE is unaffected (explicitly tested).
- `cycle_label()` identifies one collection run; `_window_start()` rotates to the month
  after the biggest gap so a window wrapping the year end (Nov-Feb) labels Jan-2027 as the
  cycle that opened in Nov-2026. Bulk generate persists `cycle_stamps` onto
  `hr_salaries.statutory_overrides.<key>.employer_pays_cycle`, which is what makes the
  gesture last exactly one cycle and then revert.
- `_describe_override()` now mentions "employer covers N% of the first cycle" so the switch
  shows up in the salary audit trail.

Tests: `tests/test_iter389_lst_window_and_employer_cover.py` 10/10. Suite re-run with
iter381/382/387/388/215 → 38 passed. Browser: the instalment preset lands with Jul·Aug·Sep·Oct
lit and band mode "Fixed amount per earnings bracket"; the salary dialog shows
"Employer covers this for their first collection cycle" with the share input, and the line
subtitle reads "deducted from pay · Jul Aug Sep Oct only". No overflow at 1920.

**Housekeeping** — removed another 4 payslips / 1 salary / 4 history rows / 1 user left
behind by test runs. Preview DB: 7 real salaries, 60 payslips, employer contributions 0.

## iter390 — 2026-06 · Lesson planner run sheet: dropped fields + stale print

**Reported:** "The print page for lesson planner seems to be filtering out some information
or if previously generated, it doesn't update with new information."

**Cause 1 — stale sheet.** The PDF is built server-side from the SAVED plan, but the form
keeps edits in local React state until you press Save. Edit → click "Run sheet PDF" → you
get the version from before your edits. Nothing was cached server-side (`_run_sheet_pdf` has
always regenerated), but the GET also carried no cache headers, so a browser or CDN could
hand back the previous download for the unchanged URL.
- `LessonPlanningPage.jsx`: `runSheet()` and `emailRunSheet()` now `await savePlan()` first
  and bail if the save fails — emailing leaders a stale run sheet is worse than printing
  one. `savePlan()` returns the saved doc so callers can check. A `?t=<now>` param defeats
  any client cache.
- `lesson_planning.py:run_sheet_pdf` adds `Cache-Control: no-store, must-revalidate`.
- `add_library_item` is idempotent (dedupes by name, line 152), so the extra save does not
  duplicate songs or games.
- `update_plan` uses `$set` of `_plan_body`, so `purchase_order_number` and the
  `run_sheet_sent_*` log survive the auto-save.

**Cause 2 — fields silently absent from `_run_sheet_html`.** Entered and stored, never
printed: `snacks[].cost`, `materials[].cost`, `games[].duration_min`, `topic_focus`,
`notes_after`, `purchase_order_number`, and a slot's `kind` when it also had a title.
All now rendered, plus a new **Budget total** line (snacks + kit, broken down) so the run
sheet and the purchase order agree. `_money()` formats with thousands separators and
tolerates blank/non-numeric costs. The offering target is formatted the same way.

**Cause 3 — a finished outreach could not be reopened at all.** `outreach_events` excluded
`completed/closed/done` regardless of `upcoming_only`, and `list_plans` built its query
straight from `get_campus_filter`, so a plan whose event had no campus (`location_id: ""`)
fell outside every filter and vanished — the same class of bug as the earlier calendar
"events with no campus disappear" issue.
- `upcoming_only=False` now only hides `cancelled/canceled/archived`, and sorts newest
  first when looking back (61 rows oldest-first was useless).
- `list_plans` mirrors `outreach_events`: `$or` of allowed campuses **or** a blank one.
- `LessonPlanningPage.jsx`: "Show past outreaches" toggle (`lp-show-past`) on the events
  tab, wired to `upcoming_only`. Without this the new `notes_after` block on the run sheet
  would have been unreachable — it is by definition filled in after the event.

Tests: `tests/test_iter390_run_sheet_fields.py` 9/9. End-to-end in the browser: typed a
topic, verse, a snack at 90,000, kit at 25,000 and after-notes, then clicked **Run sheet PDF
without pressing Save** — the downloaded PDF contained every value plus "Budget 115,000",
and the toasts confirmed "Plan saved" then "Run sheet downloaded". Past toggle takes the
list from 10 to 61 events. Regression: iter385/387/388/389 → 29 passed.

**Note on preview data:** `lesson_plans` holds one orphaned seed plan
(`plan_6e87880db4`) whose event `evt_0e82468c` no longer exists, so it has nothing to
reopen from the events tab. Harmless, but it is why the planner looked empty while a plan
existed in the DB.

## iter391 — 2026-06 · Story print spacing + shared products across stores

**1. Run sheet story block ran words together** — textarea text contains `\n`, and HTML
collapses it, so a three-paragraph story main point printed as one blob.
- New `.wrap { white-space: pre-wrap; word-break: break-word; }` applied to every block of
  leader-typed prose: story `main_point`, each discussion question, slot `notes`, and
  `notes_after`. Also `line-height: 1.5` on the body, `margin: 3px 0` on paragraphs, 12px
  between blocks and a hairline under each section heading.
- `&#160;` before the slot's kind tag (WeasyPrint was dropping the inter-tag space, giving
  "Welcome· welcome").
- Verified by rendering a real PDF: `"ninety-nine.He"` no longer appears anywhere.

**2. Shared products (`routers/product_scope.py`, NEW)**
User's choices: stock per store, both an "all stores" tick and a named-store picker, price
shared by default with per-store override, blank-store products treated as universal,
"Marketplace" menu label kept.
- Product doc gains `is_universal`, `store_ids[]`, `store_stock{loc: qty}`,
  `store_prices{loc: price}`. A product is "shared" when `is_universal` or `store_ids` is
  non-empty; **anything else behaves exactly as before** (single `location_id`, `stock`,
  `price`), so no migration was needed.
- Pure helpers: `available_at`, `availability_query`, `stock_at`, `price_at`, `stock_field`
  (the Mongo path to `$inc` — `stock` vs `store_stock.<loc>`), `resolve_for_store`,
  `stores_for`, `locations_from_campus_filter`.
- `GET /products?location_id=` resolves each row to that store's own stock and price, so
  the POS grid, receipts and the public shop carry on reading plain `stock`/`price`.
- `create_sale`, the undo/void restore, the delete restore and the public-shop reservation
  release all decrement/restore the SELLING store's column only (proved by test: selling 2
  at store A leaves store B's 9 untouched).
- `stock-movement` requires `location_id` for a shared product (400 otherwise) rather than
  guessing which branch received the goods.
- `reorder-alerts` raises one alert per short store. `stores_for` only reports stores that
  actually hold a count (plus the home store) — alerting for all 13 campuses was noise.
- Public shop offers the chain total and `_fulfilling_store()` routes each line to the
  branch that can fill it, so an online buyer isn't refused because one branch is empty.
- **Variants cannot be shared** (400 with a plain-English reason): per-store-per-variant
  stock is a second dimension that barcode labels, reorder rules and void restores don't
  understand, and a silently wrong number is worse than a refusal.
- Flipping an existing product to shared seeds `store_stock` from its current `stock` at
  its home store, so nothing looks like it evaporated.

**3. Two bugs found on the way**
- `get_campus_filter` returns `{"$or": [{location_id...}, {location_ids...}]}`. My first
  `allowed` extraction only understood the flat form, so it came back empty and
  `GET /products` returned **zero products**. `locations_from_campus_filter()` now handles
  the `$or`, `$in` and bare-string shapes. (This is why the Marketplace looked empty.)
- A product saved with no store fell outside every campus filter and vanished from the
  list, while the client-side filter was written expecting "no store = everywhere". Blank
  now means available everywhere, matching the user's choice.

**4. Frontend** `ProductsPage.jsx`: `SharedStoresEditor` (all-stores tick, store chips,
per-store stock + price grid), `isShared`/`storeStock`/`storePrice` helpers used by the POS
grid, the cart price and the product cards, a "shared" badge, and the store filter now
matches universal and named-store products.

Tests: `tests/test_iter391_shared_products.py` 10/10, `test_iter390` 10/10. Browser: editor
renders both states at 1920 and 390 px with no overflow.

**Housekeeping** — deleted 10 leftover `TEST_Iter*` campuses (they were cluttering the new
store picker; nothing referenced them except one empty test journal, which was left
untouched so the ledger is unchanged). 3 real campuses remain.

**Note:** iter385's tests return 429 if the whole suite is run back to back — that is the
login rate limiter, not a regression. Re-run that file on its own.

## 2026-10-24 — Owner shown an empty "choose an organisation" screen (Ubuntu)
- Cause: that server upgraded before the first-boot bootstrap existed, so it had
  all its data but no row in `organizations`. The old build then rendered the
  picker with nothing in it — exactly the blank card in the user's screenshot.
- Login now self-heals instead of depending on startup alone: when no
  organisation exists, `_resolve_login_org` calls `ensure_default_organization()`
  (creating organisation #1 and adopting pre-organisation rows) and signs the
  owner straight in. Same fallback for accounts that predate organisations.
- Fixed `/api/health` reporting `unhealthy` — it pinged through the org-scoped
  proxy (`'OrgScopedCollection' object is not callable`); it now uses `raw_db`.
- Verified: owner + legacy login against an emptied `organizations` collection
  both resolve to a newly created `58:12 Global`; preview picker renders both
  organisations; health returns `healthy`.
- The Ubuntu server still needs this code: `docker compose pull` only sees images
  built from `main`/`master` or a `v*` tag, and this work is on branch `5812`.

## 2026-10-24 — The main web address is the default organisation's address
- A subdomain cannot be set up before the organisation exists, so requiring one
  was circular. An unclaimed address (the main domain, the preview URL, an IP)
  now signs the owner straight into the **default** organisation instead of
  showing a picker; switching stays in the Organisations console.
- Accounts whose organisation key points at something that no longer exists are
  re-attached to the default organisation instead of being refused with
  "Organisation not found".
- Tenant isolation unchanged: an organisation's own address still admits only
  its own people, and a user's own organisation still wins over the address.
- Tests updated to the new rule (the three that asserted a picker) —
  36 passed / 1 skipped, plus 11 in the sign-in suite.

## 2026-10-26 — Both export/import tools made organisation-aware (and actually finishing)
Reported: the System Settings data export/import "doesn't collect all information
after the system changed to multi organizational", and the per-organisation JSON
export/import "isn't working well".

Two separate faults:
1. **System Console → Data & Backup was never made multi-organisation.** It
   dumped every collection and the whole uploads directory through the scoped
   proxy, and `replace` mode called `drop()` — which would have deleted every
   other organisation's rows in those collections. Rewritten (`routers/backup.py`):
   every read filters on `organization_id`, the archive carries only the files
   that organisation's rows point at, `replace` deletes only its own rows, import
   re-stamps every row with the caller's organisation, snapshots are per
   organisation, and another organisation's snapshot returns 404.
2. **Both exports exceeded the gateway's 60-second limit and came back as a 502
   HTML page.** 58:12 Global's media is ~830 MB. Both are now streamed as they
   are built (tar for the backup tool, JSON for the owner export), files are
   fetched in parallel batches, there is an "include uploaded files" choice, and
   a size cap (200 MB backup / 150 MB owner export) with everything above it
   listed by path instead of silently dropped.

Also fixed from the testing agent's report (iteration_260):
- An archive could name **any** storage path and overwrite another organisation's
  logo or scans on import. Only paths referenced by the imported rows are
  restored now.
- The daily auto-backup was dead (it imported a function the rewrite removed) and
  used to write one whole-database archive; it now writes one per organisation.
- Restored files get a real content type instead of `application/octet-stream`.
- The preview counted audit rows the default export leaves out; audit figures are
  now reported separately so the summary matches the download.
- A `replace` import can no longer lock the importing admin out of their own
  organisation.
- The owner export now distinguishes "could not be read" from "over the size
  limit", and the Organisations page has an "Include files in export" toggle.

Verified: 18/18 in `tests/test_iter399_org_backup_export_import.py`; Lubwamas
admin sees 6 collections / 19 records / 0 linked files and downloads a valid
gzip in the browser; 58:12 Global records-only = 155 collections / 14,584 rows in
under a second, with files = 226 MB in 19s; owner export 248 MB in 10s; a
replace import left 58:12 Global's counts untouched.

## 2026-10-30 — Server-to-server organisation transfer (no size limit)
Asked for: bigger uploads/downloads between deployments, and faster.
Chosen: one server pulls straight from the other, no size limit, nothing left
on the server afterwards.

- New `routers/org_transfer.py`. The source issues a one-time key (48h, one
  organisation, stored only as a hash, shown once) and serves that organisation
  in pages: `/api/transfer/manifest`, `/api/transfer/rows`, `/api/transfer/file`.
  The target's `/api/organizations/pull` creates the organisation and pulls
  everything in the background — 2,000 rows a request, 8 files at a time, with
  backoff on 429 so an older source's rate limiter cannot kill it. Progress is
  polled from `/api/organizations/pull/{job}`. No archive is ever built, so
  there is no size cap and nothing to delete afterwards.
- `/api/transfer/*` is exempt from the anonymous rate limiter — the key is the
  gate — and a key may read ONLY the files its own organisation's rows point at
  (recorded when the manifest is built). The testing agent proved the first cut
  would serve any storage path: a Lubwamas key fetched a 58:12 Global photo.
- **`id` is now unique per organisation, not globally.** 36 collections carried a
  leftover global `id_1` unique index, which made copying an organisation onto a
  server that already held it fail with duplicate keys. Replaced with
  (organization_id, id) and the old indexes are dropped on startup.
- Addresses and the default flag stay behind; a failed pull leaves the
  organisation suspended with the reason, not live with half its data.
- Source errors return 400 with a readable detail (a 502 body is replaced by the
  ingress with its own HTML page, so the reason never reached the user).

Verified: 14/14 in `tests/test_iter401_org_transfer.py` and 12/12 in the testing
agent's adversarial `tests/test_iter402_transfer_security.py`; a full Lubwamas
pull moved 177 rows and 26 files with 0 problems, ids and branding intact, source
counts untouched; UI shows live progress and a clear error for a bad address.
Known limit: each file is read into memory one at a time (8 concurrently), so a
single file of several hundred MB is still better moved with a database dump.

## 2026-10-31 — Overwrite an organisation that is already on the new server
Asked for: "allow overriding data if the organization already exists on the new
server."

- The pull dialog now has **Where it lands here**: create it as a new
  organisation (as before), or *Replace everything in “…”* for one already on
  this server. Replacing needs the warning box ticked; the backend refuses
  without `overwrite: true` (400) and for an unknown target (404).
- An overwrite clears that organisation's rows across every tenant collection
  first and reports how many were cleared, then pulls the copy in. The
  organisation row itself survives: **its web addresses, slug and "main
  organisation" flag stay with this server** — only the data inside is replaced.
- A clashing web name now returns 409 naming the organisation that holds it and
  pointing at the overwrite option, instead of a bare "slug taken".
- A refused pull still creates nothing and does not burn the key.

Verified: 19/19 in `tests/test_iter401_org_transfer.py` (including stale rows
not surviving, no duplicated rows, the address kept, the source untouched, and
non-owners refused) and 12/12 in `tests/test_iter402_transfer_security.py`; UI
checked at 1920px and 390px.

## 2026-11-02 — Organisations addressed by path, not subdomain
Asked for: "could we just use / instead of subdomain", with the web name first
and the app's pages after it, and subdomains dropped.

- Every organisation now lives under its own web name: `5812uganda.org/lub`, with
  its pages beneath it (`/lub/members`). The router runs with that name as its
  basename, so every link in the app stayed written as `/members`.
- `GET /api/public/org-route?segment=` tells the app which organisation an
  address belongs to before it renders. An old link (`/members`) or the bare
  domain is moved under the default organisation, keeping the rest of the path.
- Requests carry the web name as `X-Org-Slug`; the middleware and
  `org_for_hostname` resolve from it (then `?org=`), no longer from the Host
  header. Sign-in is still bound to the address: a Lubwamas account is refused
  under `/5812global`, and a signed-in user on another organisation's address is
  sent back to their own.
- Suspended organisations return 403 on their address; an unknown web name falls
  back to the default, never to the one asked for.
- `PUT /organizations/{id}` accepts `slug` (validated, unique, 409 naming the
  holder). The Organisations console edits the web name instead of hostnames and
  shows the resulting link; the create form lost the hostnames field.
- `/auth/me` now returns `organization_slug` so the app can keep every link
  inside the right organisation.

Verified: 11/11 in `tests/test_iter403_path_addresses.py`, plus 34 and 47 in the
existing isolation/bootstrap suites after rewriting their Host-header cases; in
the browser `/lubwamas/login` shows Lubwamas branding, signing in lands on
`/lubwamas/dashboard`, the nav links carry the prefix and a reload deep inside
still works.

## 2026-11-02 — Payslips open on the month payroll is actually working on
Asked for: at the start of a month the generator should be for the previous
month; from about five days before month end, for the current month.

- `_payroll_month_in_hand()` (routers/hr.py): from five days before month end to
  month end → this month; the rest of the month → the month just gone. Used by
  `/hr/pay-periods` (`current` / `is_current`), `/hr/payslips/upcoming-paydays`
  (new `period_in_hand`), and as the default for `/payslips/generate|preview`
  when no period is given.
- A monthly payday now settles the right month: paid on or before the 15th → the
  month just gone; later → the month it falls in. The nightly payday run used the
  calendar month of the run, so a payday on the 2nd drafted payslips for a month
  that had barely started.
- The payday list keeps the payday just gone, because early in a month that is
  the one settling the month being worked on, and the generator now opens on it.
  Monthly options read "October 2026 · paid Sat 7 Nov 2026".
- Weekly and biweekly cycles are untouched — they are anchored, not calendar.

Verified: 19/19 in `tests/test_iter404_payslip_period.py`. On 2 November a
monthly campus reports `period_in_hand 2026-10`, its 7 Nov payday is shown as
settling 2026-10, and a preview with no period given returns 2026-10.

## 2026-11-02 — Google sign-in no longer cuts people off from their organisation
Reported: "users with an existing organization are disassociated with their
organization when they sign in with google", plus a 500 on password sign-in on
the Ubuntu server, plus "comms and chat aren't working correctly".

**Google (fixed, verified).** Two faults, both now closed:
- The Google button sent people back to `origin + '/dashboard'`, dropping the
  organisation's web name. They landed on the bare domain, so the session was
  exchanged against the DEFAULT organisation, their own account was filtered out
  as "not found", and they were handed a brand-new pending guest account — the
  disassociation. The return address now carries the web name (login and kiosk).
- Backstop in `google_auth_session`: if the email exists in another organisation
  but not this one, it now refuses with 409 naming that organisation and its
  address instead of creating a guest. A genuinely new person is still welcomed,
  and their organisation is now pinned explicitly rather than taken from whatever
  the request happened to resolve (with nothing pinned that raised and came back
  as "Google authentication failed").

**Chat (real bug found and fixed).** The fixed "No softphone" pill sat on top of
the chat Send button, so a mouse click opened the dialer instead of sending —
only Enter worked. The pill and its popovers moved up out of the corner. On a
phone the chat was unusable for different reasons: the sidebar and chat pane were
side by side, squeezing the composer to ~26px; the list and the conversation now
take turns with a back arrow. The dialer keypad also collapsed to one column
(global mobile rule in index.css:186) — the keypads opt out with sm:grid-cols-3,
and popovers are capped to the viewport.

**Password 500 (not reproduced).** It does not happen in preview: password
sign-in passes 6/6 over the public URL. Their Ubuntu server runs older code. So
that sign-in cannot fail silently again, the organisation step and the session
step now return 503 with a sentence naming the step that failed, and the server
logs a full traceback; Google errors log a traceback and return their reason.

Verified by the testing agent across iterations 262-265: Google org binding 4/4
(tests/test_iter405_google_org_binding.py, Google exchange faked in-process),
redirect carries the web name, password sign-in 6/6 with no 500s, desktop and
mobile chat send by mouse click, dialer on screen at both sizes, websocket
connecting, no console errors.

## iter406-407 — 2026-11-03 — "other admins see no admin options", self profile photo, chat search, Google sign-ups

**Granting admin from the People page did nothing (root cause).** The Admin
switch on the member drawer posted the flags to `/api/admin/users/{id}` with the
MEMBER id. No member id is a user id (checked: 0 of 124 overlap), so the request
always 404'd — and the failure was swallowed by `console.warn`. The member row
said "admin" while the person's sign-in account stayed Staff, so they saw no
admin options. Fixes:
- `routers/members/core.py` `update_member()` now carries `role`, `status` and
  `secondary_roles` to the linked sign-in account (`user_id`, `member_id`, or a
  users row sharing the id), writes an audit entry, and never touches a
  `super_admin`.
- The guard matches the admin console: admin-tier roles need a system admin, and
  nobody may assign a rank at or above their own, nor re-rank someone who already
  outranks them. The refusal happens BEFORE the member row is written.
- `UnifiedPeoplePage.jsx`: one `memberFormFrom()` feeds all three places the edit
  form is seeded (the live path was `handleViewMember`, which never set
  `is_admin` at all), and `saveEditMember()` posts flags to the linked user id and
  surfaces errors instead of swallowing them.
- The job title survives the admin tier: granting admin stores the staff role in
  `secondary_roles`, so switching Admin off restores "Coordinator" rather than a
  generic "Staff". Same fix applied to `AdminPage.saveEdit()`.

**Nobody could set their own profile/ID photo.** `POST /api/users/{id}/photo`
was gated by `require_staff` (level 5), so every Member/Parent/Guest got 403 —
and no page offered the control to anyone. Now any signed-in user may set their
OWN photo (manager+ still required for somebody else's), and `PortalProfile`
(served at both `/profile` and `/portal/profile`) has an avatar with a camera
button. The server already mirrors the photo onto the member/guest row, so it is
the ID-badge photo too. Layout avatars render `photo_url`.

**Chat search + self-chat.** The search box filtered conversations only; the
Organization list ignored it and listed you, so you could open a DM with
yourself. `visibleStaff` now applies the search (name or role) and drops the
signed-in user.

**Google sign-in no longer creates accounts.** An address nobody has an account
for is refused with 403 "There is no account for … use Request account", and no
user/guest row is written. Signing in is not joining; `/register` remains the way
to ask for access and the callback screen now links to it.

Verified: tests/test_iter406_people_role_propagation.py (9),
test_iter407_self_photo_and_admin_grant.py (4), test_iter405_google_org_binding.py
(4 — the unknown-email test now asserts refusal plus no row created); testing
agent iteration_266 (admin grant reaches the account, self photo saves and shows
on the badge/avatars, 403 for someone else's photo, org list filters and excludes
self, Send by mouse click on 1920x800 and 390x844). Also fixed from that report:
staff `/profile` had no page padding, and the household row overflowed 390px.

## iter408 — 2026-11-05 — Staff list restored on the People page

The staff list was removed from People when staff moved to the System Console,
which left no staff list where people actually look for one. New **Staff** tab on
`/members` (`components/people/StaffListTab.jsx`, ~150 lines), visible to
admin/system_admin/super_admin only — it reads `GET /api/admin/users`, which is
level 10:
- Lists every sign-in account with photo, name, email, job role, admin badge and
  status; search over name/email/role/phone and a role filter including
  "Admins only".
- Inline management that writes straight to the sign-in account: job role,
  Admin switch, Active/Suspended switch. The platform owner row is read-only
  with an Owner badge (the backend refuses it too). Executive Director shows
  "Admin with this role" with the switch disabled, because that role carries
  admin on the backend.
- Creating accounts, passwords and deletions stay in the System Console, linked
  from the foot of the tab.

Fixed while building it (found by testing agent iteration_267):
- `admin_update_user` rebuilt the job title on EVERY save, so toggling Active
  replaced a custom title like "Operations Manager" — and for an admin-tier
  account it produced the literal title "admin". It now rebuilds only when
  something the title is built from changed, and titles an admin by the job role
  underneath (`secondary_roles[0]`).
- `updated_at` was computed but never written to users (not in ACCOUNT_FIELDS).
- `GET /api/admin/users` hid every account with no campus whenever a campus was
  pinned — including the signed-in admin's own account, so org-wide admins were
  unmanageable from anywhere. The campus filter is now OR'd with "has no campus".
  (5812global went from 9 visible accounts to all 16.)
- The tab no longer replaces the whole `secondary_roles` array: the job role sits
  at the head while on the admin tier and other secondary roles are preserved;
  turning Admin off removes the job role from the array rather than leaving it.
- Saves merge the server's response, not the request payload.

Verified: tests/test_iter408_staff_list.py (5) + the iter405-407 suites (21 total);
testing agent iteration_267 passed 8/8 UI checks (tab visible to admins only,
search and filters, admin grant keeps the job role across a reload, revoke
restores it, Manager sees no tab, other People tabs unaffected, no 390px
overflow).

## iter409 — 2026-11-06 — Settings that save, switches that do something, nav that remembers

**"Changes in a user's profile don't save" — root cause.** `GET /admin/users/{id}/profile`
merged the member row over the account row, keeping only a handful of keys from
the account. Every field that lives ONLY on the account — departments, title,
extension, badge id, notes, the parent/guest flags, photo — therefore opened
BLANK in the profile editor, and saving wrote those blanks back over real data.
The merge now prefers any non-empty account value and uses the member row only
to fill gaps (gender, date of birth, etc.); identity keys always come from the
account. `AdminPage.openEdit` also never hydrated `department_ids`, which the
Departments picker is bound to — so it opened empty and picking a department
REPLACED the existing list instead of adding to it.

**Notification preferences.** The Save button on Settings → Notifications only
raised a toast; the five switches were component state and reset on reload. They
now load from and save to the per-user `/api/app-settings` document.

**Registration / maintenance / default role now real.** They used to be written
into the per-USER app_settings doc and nothing in the backend ever read them.
Moved to organisation-wide `system_settings.access` (`routers/system_settings.py`
`_DEFAULTS`, exposed on `/public` too) and enforced:
- `registration_open: false` → `/auth/register` returns 403 with a clear reason;
  the sign-in page swaps the "Request account" link for a note.
- `maintenance_mode: true` → `enforce_maintenance_mode()` in `get_current_user`
  503s every authenticated request from anyone below admin, and `/auth/login`
  refuses them at the door with the custom message. Admins keep working and get a
  banner in the sidebar linking to Settings. Cached 15s per org
  (`get_access_settings`), invalidated on save.
- `default_role` is what a new account request starts as (still pending).
- Settings → Organisation no longer force-writes `app_name: '58:12 Connect'`,
  which reset a branded app name on every save.

**Nav groups remember themselves.** The expanded-sections map was REPLACED on
every navigation, so a group you opened snapped shut the moment you clicked
something in it — which is why Social Work "wasn't there" for a Coordinator who
does have access (it lives inside the collapsed Operations group). Now: the group
holding the current page opens, the rest stay as the person left them, and the
whole map is remembered per user in localStorage. The campus switcher also showed
an empty box when no campus was pinned (`value='__all__'` with no such item) —
it shows "Choose campus" now.

Verified: tests/test_iter409_settings_and_access.py (8) + UI: preference survives
a reload, department add keeps the existing one, member refused at sign-in with
the reason while the admin gets in and sees the banner, registration-closed note,
Social Work page loads, group collapse survives a reload. All switches restored
to open/off afterwards.

## iter410 — 2026-11-06 — Receipt printing came out blank

`Receipt.jsx` and `InvoicePrintable.jsx` printed by opening a popup
(`window.open('', '_blank')` + `document.write`) and calling `print()` from its
load handler. That yields nothing at all when the popup is blocked, when the app
runs inside an iframe, or on Safari/iOS — and `window.open` returning null threw
before anything was written. Both now render into a hidden iframe via the
existing `utils/printHtml.js` helper and print only once the images have actually
loaded (up to 4s), so the logo can't be missing from the sheet.

The receipt QR was also absent from every printed copy: the on-screen QR has the
58:12 logo painted into it from another domain, which taints the canvas and makes
`toDataURL()` throw. A logo-free twin is now rendered off-screen and that one is
embedded as a data URL — no CDN script, no race with `print()`.

Verified in-browser on a reprinted sale and a draft invoice: no popup opens, and
the print document contains the full receipt (logo, lines, total, QR, footer) and
the full A4 invoice.

## iter411 — 2026-11-07 — Till printing: straight to the thermal roll

New `utils/tillPrinter.js` (ESC/POS builder + three transports) and
`components/pos/TillPrinterDialog.jsx` ("Printer" button on Sales, green when
ready). Set up per till, on the computer itself:
- **USB** — Web Serial (desktop Chrome/Edge) or WebUSB (Android), paired through
  the existing `deviceRoles` 'receipt_printer' role.
- **Bluetooth** — Web Bluetooth GATT across the usual thermal write services
  (0xFFE0 / 0x18F0 / ISSC / Nordic), written in 180-byte chunks, silent
  reconnect via `navigator.bluetooth.getDevices()`.
- **Network** — browsers cannot open a raw socket, so the bytes go to the new
  `POST /api/pos/print-raw` (routers/pos_print.py) which forwards them to the
  printer's port 9100. Resolves the host first and refuses anything that is not
  private/loopback/link-local, caps a job at 256KB, 5s connect timeout.
- **Browser print dialog** — the fallback, and the only option on iOS; the
  dialog says so rather than failing silently.
Receipt layout: 32 or 48 columns by paper width, right-aligned amounts, native
ESC/POS QR (GS ( k), paper cut. The cash drawer kicks (ESC p) down the printer
cable on cash sales when no dedicated drawer port is connected.

`Receipt.jsx` now prints through the till printer first and falls back to the
hidden-iframe dialog, with a "Print dialog" button to force it; `autoPrint`
replaces the old `window.print()` in ProductsPage, which printed the whole POS
page. The dead store-level `print_mode` select was replaced with a link to the
till printer dialog. A proxy 502/504 no longer shows Cloudflare's own text as
the printer error.

Device memory (asked for explicitly): all till/peripheral preferences live in
localStorage — `5812:till-printer`, `5812:device-role-pairings`,
`5812_pos_store_id`, `5812_pos_kiosk`, `5812_kiosk_locked` — and
`secureStorage.clearAll()` only drops token/user keys, so a sign-out keeps them.
Verified in-browser: set a printer + store binding, signed out (token gone,
settings kept), signed back in → "Printer Ready" and still bound to Zimba Farm;
with the kiosk flag the POS still locks to that store behind the cashier PIN.
A comment in secureStorage warns against ever using localStorage.clear().

Tests: tests/test_iter411_till_printer.py (6) — real socket round-trip to a
listening server, dead printer, public-host refusal, empty/oversized/invalid job.

## iter412 — 2026-11-07 — Deleting a sale now actually reverses it

`DELETE /api/sales/{id}` only ever restored the store's stock column, and even
that in the wrong units for multi-packs (`qty`, not `qty * units_per_pack`). The
variant's own stock, the customer's running totals, the money in the ledger and
any booking/ticket the sale issued were all left behind. New
`_reverse_sale_side_effects()` in routers/sales.py now puts all of it back and
is shared with the 60-second void, which also never touched the ledger:
- variant stock + the store column in base units,
- `customer_accounts` totals and the receipt from their history,
- the sale's journal entry via `reverse_journal_entry` (deleted outright while
  the period is open, contra entry once locked),
- bookings and event tickets carrying that `sale_id`,
- the cash-account balance cache.
Deleting an already-voided sale skips the reversal so stock is not given back
twice. The response and the POS confirm dialog now say what will happen.

Tests: tests/test_iter412_sale_delete_reversal.py (6) — pack maths, variant
stock, the sale row, the ledger entry gone, customer totals, and no
double-restore after a void.

## iter413 — 2026-11-07 — Dismiss the softphone per screen

The floating softphone pill has an × . Hiding it applies to the screen you are
on and is remembered per device (`5812:softphone-hidden-paths`), so it stays out
of the way next time; other screens keep theirs. An incoming call and an
in-progress call still show themselves regardless, and the top-bar phone button
still places calls. The toast offers Undo, and the Dialer carries a "Show the
floating phone on this screen again" link for later.
Verified in-browser at 1920 and 390: hidden on the dashboard, still present on
Comms, still hidden after navigating away and after a reload, restored from the
dialer, no overflow at 390px.

## iter414 — 2026-11-07 — Refund slips and the Z-report

**Refund slip.** Voiding a sale now prints the customer's paper trail:
`buildRefundBytes()` in utils/tillPrinter.js — REFUND in double height, the
ORIGINAL receipt number, when it was sold and when it was refunded, who
authorised it, the items returned, the amount refunded and how it was originally
paid, ending "Stock returned. No further payment is due." It goes to the till
printer, or through the print dialog as plain text when there isn't one
(`printSlipFallback` + `refundSlipText`, which strip the ESC/POS control bytes).
Sales History also gained a ↶ **Void & refund** button for admins — previously a
void was only possible inside the 60-second window at the till, so an older
refund had no way to produce a slip at all.

**Z-report.** New `GET /api/sales/z-report?date=&location_id=&cashier_id=`
(routers/sales.py, declared before `/sales/{id}` so the path resolves) returns
one till's day: sales count, items sold, gross, discounts, tax, net, average
sale, voided count and value, a split by payment method and by cashier, the
first and last receipt number, and — when shifts were used — opening float,
drops, expected vs counted cash and the over/short. The **Z-Report** button on
Sales shows it and prints it on the same thermal printer
(`buildZReportBytes`), falling back to the print dialog.

Verified: tests/test_iter414_z_report.py (8 — voids excluded, method and cashier
splits, discounts, drawer figures, other tills not counted, a quiet day returns
zeroes) and in-browser against two seeded sales: the dialog showed 2 sales /
UGX 40,000 and the printed slip matched; a real void produced a clean refund
slip with the original receipt number. All seeded data removed afterwards.

## iter415 — 2026-11-07 — Part refunds, and stores that really are separate

**Part refund.** `POST /api/sales/{id}/refund` returns one line (or a few of a
line's units) off a receipt while the rest of it stands:
`refund_sale_lines()` in routers/sales.py. It puts only the returned units back
into THAT store's stock column, records the refund on the sale
(`refunds[]`, `items[i].refunded_qty`, `refunded_total`, `fully_refunded`),
takes the customer's running total down, and posts its OWN contra entry
(`post_sale_refund()` in routers/finance/postings.py — Dr 4100 Sales Revenue,
Cr cash/bank, idempotency `sale_refund:<refund_id>`) because the rest of the
receipt is still a real sale and the original entry cannot simply be reversed.
Refusals: more than was sold, a line already returned, an item not on the
receipt, a voided receipt, or a cashier from another store (any cashier at the
store that rang it may refund — the user asked for counter returns without
fetching a manager).

Knock-ons that would otherwise have double-counted: `_reverse_sale_side_effects`
now restores `qty − refunded_qty` (not the whole line) and reverses any standing
`sale_refund` entry when the whole sale is voided or deleted.

UI: `components/pos/RefundDialog.jsx` (± stepper per line, remaining count,
reason, money-back-as), reachable from every row in Sales History
(`refund-sale-<id>`) and from the receipt dialog (`receipt-refund-btn`); prints
a **PART REFUND** slip ending "The rest of this receipt still stands."
The Z-report gained `refunds_count` / `refunds_total` (counted by the day the
refund was GIVEN, not the day of the sale) and nets them off the takings.

**Stores staying separate** — the user's report was "using the switcher to one
campus doesn't actually change the store you are in". It didn't: ProductsPage
bound the till to `localStorage['5812_pos_store_id'] || user.location_id` and
never once looked at `active_campus_id`, and neither the products nor the sales
fetch sent a store at all, so a shared product showed the CHAIN's on-hand and
the history showed every till the signed-in user could see. Now:
  * the till follows the campus switcher (a locked kiosk keeps its pin), and
    refetches products, sales and parked baskets when the store changes;
  * `GET /api/products?location_id=` and the new `GET /api/sales?location_id=`
    (plus `/sales/drafts?location_id=`) scope server-side, intersected with the
    caller's campus filter so it can't be used to peek at another store.

**Customers are shared across stores** (user request): `GET /api/customers` is
org-wide again rather than campus-scoped, and `_ensure_customer_account` matches
an existing shopper by name across the whole organisation, so one account
carries every receipt from every store.

Verified: tests/test_iter415_partial_refund.py (12 — single unit back, receipt
total untouched, over-refund refused, no double refund, full return flags the
receipt, unknown item rejected, voided receipt refused, other store's cashier
403, contra entry posted, till lists only its own sales, refunds on the Z-report
and not on another till's, void after a part refund does not restock twice) plus
test_iter411/412/414 still green (32 total). Live: sold 3 → stock 10→7, returned
1 → 8, JE posted, Z-report net 10,000 off gross 15,000; Zimba Farm's till showed
0 sales and 0 products while Uganda's showed 5; refund dialog checked at 1920px
and 390px. All ZTMP test data removed.

## iter417-418 — 2026-11-15 — iCal link, losses & growing on, restaurant service

**iCal link half-formed on Ubuntu.** CalendarPage built every subscribe URL from
`process.env.REACT_APP_BACKEND_URL`, which a self-hosted build often has empty —
so the share box showed `/api/public/calendar/global.ics?token=…`, which no
calendar app can subscribe to. It now falls back to `window.location.origin`,
strips trailing slashes, and each share row has a **Subscribe** button pointing
at the same address over `webcal://` so a tap adds it in Apple/Outlook/Google
instead of downloading one dead copy (`buildIcalUrl`/`toWebcal`,
CalendarPage.jsx; `share-ical-url`, `subscribe-ical-btn`).

**Stock losses** (`routers/stock_lifecycle.py`). `POST /api/stock-losses` writes
off stock with a reason — spoiled, died, stolen, eaten/used by the farm,
employee negligence, donated, other — takes it off THAT store's count, decrements
the oldest batch first, writes a `stock_movements` row and numbers a slip
(`LOSS-…`, or `DON-…` for a donation). Per the user: only negligence moves money
— it is charged to the named employee (`recoverable`, `recovery_status`) and
listed by `GET /stock-losses/pending-deductions` for payroll to take off; a
donation needs to say where it went and prints a receipt with its value.
`GET /stock-losses/report` groups by reason and product with `to_recover` and
`donated_value`. UI: write-off button on every product card (`write-off-<id>`),
`RecordLossDialog` (conditional employee / donated-to fields), `LossReportDialog`
behind the **Losses** toolbar button, and `buildLossSlipBytes` prints both slip
types with a signature line.

**Growing on (livestock).** A product can say what it becomes and after how long
(`grows_into_product_id`, `grow_after_days` — "Brooder Chicks → 4 Week Broilers
after 28 days"). Stock arriving starts a dated batch automatically
(`_start_batch_if_growing`, hooked into product create and every positive stock
movement). A 6am Kampala cron (`.emergent/crons.yml` → `POST /api/cron/mature-batches`
→ `run_due_maturations`) moves due batches onto the grown product at that
product's price, records a `stock_transformations` row with the before/after
value, chains on if the grown product itself grows, and is idempotent. Deaths
during the period come off the batch; declaring deaths at a manual grow-on books
them as a `died` write-off so no phantom birds stay on the shelf.
`GrowingBatchesPanel` shows batches, days to go and "Grow on now".

**Restaurant service** (`routers/kitchen.py`). A store is a restaurant when
Store Settings says so (`restaurant_mode`) AND/OR an item is flagged
`is_kitchen_item` with an optional `prep_station` — both, as the user asked.
Kitchen orders carry a table, dine-in/takeaway, per-dish notes and a stage per
dish (new → cooking → ready → served); the ticket is only as far on as its
slowest dish. An unpaid order IS the table's tab: `scope=tabs` lists what each
table owes, `…/items` adds a second round, `…/settle` ties it to the sale that
paid, so both pay-at-the-end and pay-first work. `/5812global/kitchen`
(KitchenPage, linked in the sidebar) is the no-paper kitchen screen, refreshing
itself every 20s, with per-dish taps, reprint and cancel. Tickets print via
`printKitchenTicket` to the kitchen printer (`kitchenNetwork` in the till
config) and fall back to the counter roll when it is unset or offline, so no
order is lost.

Fixes after the UI test pass (iteration_269): "Send more" no longer re-cooks
dishes a tab already contains (`sent_line_id`); a fresh send now leaves the tab
so the next customer is not added to — or settled against — the last table;
bringing a tab to the till asks before replacing a basket; the Store button
opens the till's own store and restores it on close; the growing panel refreshes
with the product list; days-to-go rounds up.

Verified: tests/test_iter417_losses_and_growth.py (21) and
tests/test_iter418_kitchen.py (16) pass, cron endpoint returns 401 unauthorised /
200 with the secret, and live runs covered a write-off (stock 100→99, slip
numbered), a batch auto-started on intake, a manual grow-on with deaths
(chicks→broilers at the broiler price), and a kitchen ticket through tabs and
stages. Restaurant mode was switched back off and all ZTMP data removed.

## iter419 — 2026-11-15 — Negligence onto the payslip, mortality by week, the room plan

**Payroll deductions.** A negligence write-off now comes off the next payslip by
itself. `pending_loss_lines(staff_id, available)` in routers/stock_lifecycle.py
turns what a person still owes into payslip deduction line items; `_generate_payslips_for`
(hr.py) adds them to `deductions` and `line_items`, and `mark_loss_deductions`
stamps each charge with the payslip and period ONLY after the payslip is saved —
a preview must never swallow a debt. A charge bigger than what is left of the pay
is taken in instalments (`recovered_amount`, name carries "(part)"), so nobody's
net pay is pushed below zero. Deleting a draft payslip calls
`unmark_loss_deductions` and the charge is owed again. `/payslips/preview` shows
the charge per person (`stock_loss_items`, surfaced in HRPage's deductions cell)
and de-duplicates across several salary rows for the same person. Fixed in
passing: the Recompute Statutory button called an undefined `load()`.

**Mortality by week.** `GET /api/stock-batches/mortality` reads deaths straight
out of the recorded write-offs (`stock_losses.batches[]`, oldest batch first) and
buckets them into the week of the batch's own life they fell in, with mortality %
and a reason breakdown per batch, and names the weakest run.
`MortalityChartDialog` draws it as bars per week behind a **Mortality** button on
the growing panel.

**Per the user: deaths are only ever entered as write-offs.** The deaths box at
grow-on is gone — `POST /stock-batches/{id}/mature` no longer accepts `lost`,
because a write-off has already taken that bird off the batch and the shelf;
asking again double-counted it.

**The room plan.** `TablePlan` sits at the top of the till in a restaurant store:
every table from `restaurant_tables` (comma-separated, set under Store →
Restaurant service) plus any table in use, each showing what it owes, how far the
food has got (ordered / cooking / food up / eating) and how long it has waited —
red past 20 minutes. Tapping a table brings its tab to the till; takeaways queue
below. Tracks are sized with `minmax(96px, 1fr)` because Tailwind's `grid-cols-*`
resolved to a single column here, which gave a phone one table per row.

Verified: tests/test_iter419_deductions_and_mortality.py (13 — line built,
preview changes nothing, marking clears the debt, instalments, no pay left,
delete reopens, ordinary write-offs never touch pay, oldest first, deaths bucketed
by week, clean batch, weakest run, reason breakdown, empty farm) plus 96 green
across iter411-419. Live: a negligence write-off showed as a 12,000 deduction on
that person's payslip preview exactly once across their two salary rows; the
mortality chart read 6 of 100 (6%) in week 1; the room plan showed 2 of 7 tables
busy at 1920px and tiled two-up at 390px. Seeded data removed and restaurant mode
switched back off.

### 2026-11-18 (iter424) — Receipts cut clear, produce grows through its variants
- **Cutter**: every receipt, refund slip, Z-report and quote slip now feeds the
  paper before the blade (`cutBytes()` in `frontend/src/utils/tillPrinter.js`)
  instead of the bare `GS V 1` that cut through the last words.
- **Losses name their batch and variant**: `POST /api/stock-losses` refuses a
  write-off that doesn't say which variant and which batch it came off, checks
  the quantity against that batch, and values it at the variant's own price. The
  old FIFO "take it off general stock" path is gone. The stock is no longer
  touched before those checks pass (a refused loss used to still deduct).
- **Produce**: products carry `is_produce`; stages live as variants with
  `grow_after_days`, and a batch carries `variant_id`, so day-old chicks mature
  into 4-week broilers inside the same product. Legacy separate products are
  untouched. New `BatchIntakeDialog` books produce in as a traceable batch.
- **Variant prices/stock** are the source of truth in the POS card, the products
  list (now shows the variant price range, not `UGX 0`) and the write-off dialog.
- Tests: `tests/test_iter424_produce_stages_and_losses.py`; 161 green across
  iter411-424. Verified in the browser: batch intake, the write-off dialog's
  variant + batch pickers, and grow-on.

### 2026-11-18 (iter425) — Welfare money lands where someone chose to put it
- **Welfare payments** (`POST /api/social-work/cases/{id}/payments`) now require
  `account_id` (income or expense) and `money_account_id` (cash/bank). The old
  hardcoded 4000/4005/5300/1000 guesses are gone — 5300 was a "DNU" account, so
  school fees were landing somewhere nobody should post to. The ledger post is
  no longer best-effort: if the books can't take it, the payment isn't recorded.
- **Child support from parents** is its own support type (`parent_support`,
  money in, `payer_type: parent`) beside sponsor support, with a "money from"
  picker on the form.
- **Deleting a payment** posts the reversal automatically (open period: the
  entry leaves the ledger and is kept in `finance_deleted_entries`).
- **Per-person account access**: `routers/finance/account_access.py` —
  `GET /api/finance/account-access/mine` (what I may use, with balances),
  `/staff`, `PUT /{user_id}` (director). No grant = unrestricted, so it's opt-in.
  Enforced on income, expense, welfare payments and fund payouts. Entry forms and
  the Chart of Accounts tab show only the granted accounts; pickers hide balances.
- **Fund requests**: `mark-paid` makes the approver choose the account the funds
  leave and the expense account, posts a balanced journal entry, stamps a
  `FV-YYYYMM-XXXXXX` voucher number, and prints a signable A5 voucher
  (`GET /api/funds/requests/{id}/voucher`) with the amount in words, the approval
  trail and prepared/approved/received signature lines.
- Tests: `tests/test_iter425_welfare_accounts_and_vouchers.py` (15); 120 green
  across iter411-425. Verified in the browser: paying a request out of
  Bank — Operating printed voucher FV-202611-AEDACC, the welfare form blocks
  until both accounts are chosen, and the access dialog lists 64 staff / 63
  accounts.

#### Still open / next
- P1: show a restricted person's own balances on the Finance overview too (today
  only the Chart of Accounts tab narrows).
- P2: reverse the fund-request journal entry if a payment is undone.
- P2: a monthly welfare statement per child, by account.

### 2026-11-18 (iter426) — The assistant becomes the organisation's memory
- **Paperwork lives in the chat.** A manager or admin drops a permit, certificate,
  agreement, receipt or contract onto the AI room ("Add document"). It is read
  once on the way in — PDF text extracted locally, then Gemini names it, pulls
  out the issuer, reference and expiry date and writes a short summary
  (`routers/org_documents.py`, collection `org_documents`).
- **Who may see it is set per document** (`min_level`: every staff member →
  coordinators → managers → directors → admins). Below that level the document
  does not appear in search, cannot be fetched by id and cannot be downloaded —
  a staff member never learns it exists. The file itself is served from
  `GET /api/org-documents/{id}/file`, permission-checked, not the public uploads path.
- **The assistant answers from it**: `routers/ai_knowledge.py` searches the
  documents this person may read, attaches up to two of them to the Gemini call
  (file attachments are Gemini-only) and the chat renders a card with "Show it /
  Open" and "Download". Asked "when does our NGO permit expire?" a staff member
  gets the date, a two-line summary and the permit itself.
- **Money questions are gated in Python, never by the model.** No finance access
  → a plain refusal saying why and how to get access; if that person has been
  given accounts, they get *their own* account movements, their own postings and
  their own fund requests instead. Payroll questions need HR. Directors and
  admins get the organisation totals. Only permission-checked figures are ever
  put in front of the model.
- **Photo → PDF**: `POST /api/org-documents/{id}/to-pdf` files a clean PDF
  derived from a photographed receipt or certificate.
- **Expiry warnings**: new daily cron `document-expiry` (07:00 Africa/Kampala)
  warns directors at 30 days, 7 days and on the day — once per threshold, never
  nagging daily.
- **Undo Payout**: `POST /api/funds/requests/{id}/undo-payment` (finance only)
  reverses the journal entry, removes the expense row, voids the voucher number
  (the printed voucher then prints "VOID" with the reason) and puts the request
  back to approved so it can be paid from the right account.
- **My Money View**: a restricted person now sees their own accounts and
  balances at the top of the Finance overview, not just on the Chart of Accounts tab.
- Tests: `tests/test_iter426_ai_knowledge_and_undo_payout.py` (15); 154 green
  across iter411-426. Verified live: a filed permit was read correctly
  (expiry 2027-03-31, issuer "Uganda NGO Bureau"), admin and staff both got the
  answer with the document attached, the same staff member was refused the
  organisation's spend with a reason, and after being granted account 5350.3 the
  identical question returned their own figures.

#### Known / not ours
- `test_iteration162 TestManualPayslip::test_manual_payslip_creates_and_computes_net`
  fails (net 723,000 vs expected 975,000) — pre-existing HR deduction maths, no
  payroll code touched in iter425/426.

#### Still open / next
- P1: let the assistant *create* documents from app data (staff ID card, contract
  from template) — the groundwork (derived documents) is in place.
- P2: index documents already uploaded elsewhere (member/child files) into the
  same search, respecting their own scoping.
- P2: reverse the welfare/fund journal entries straight from the chat.

### 2026-11-18 (iter427) — The assistant takes instructions
- **Fix a document by saying so.** A manager types "change the NGO permit expiry
  to 2028-03-31" or "only directors may see the head office lease" and it is
  done, confirmed in words (`try_document_edit`, ai_knowledge.py). The model only
  turns the sentence into fields; the write is ordinary validated code, and a
  staff member attempting the same gets nothing changed.
- **Feed it notes and links.** "Remember this: the NGO Bureau moved to Plot 12…"
  is kept and searchable; a pasted link is fetched once, here, because a person
  handed it over (`POST /api/org-documents/notes`, `store_note`). If the page
  can't be read the note is still kept with the link. The assistant itself never
  browses — the user chose own-documents-only.
- **What's running out, from the records.** `expiry_rundown` builds the list of
  expiring paperwork (quarter by default, month/year on request) and hands the
  model the real dates, so it can summarise but never invent one. Directors and
  admins also get an unprompted heads-up line about anything lapsing within 45
  days. No dashboard card — the user asked for chat only.
- **Files already on profiles are searchable too.** IDs, contracts and letters on
  people's profiles now surface in the same answers (`search_person_files`), each
  attachment carrying its own route so the chat can open either kind.
- **Security fix found on the way:** `GET /api/documents/{id}/file`,
  `/documents/{id}/versions` and `/members/{id}/documents` let *any* logged-in
  account (including portal members) pull anyone's national ID by id. They now
  require staff or the owner (`_may_read_person_files`, routers/documents.py).
- Tests: `tests/test_iter427_ai_instructions_and_profile_files.py` (15);
  150 green across iter411-427, and the old `test_iteration18_documents.py`
  suite still passes (run it with `REACT_APP_BACKEND_URL` set).
- Verified live: filed a permit, told the AI to change its expiry (stored value
  changed), had a staff member refused the same edit, asked for the quarter's
  expiries and got the real date, and saw a note taken and then answered from by
  a different, lower-level user.

#### Still open / next
- P1: let the assistant *create* documents from app data (staff ID card,
  contract from template) — derived-document plumbing is already in place.
- P2: child/guardian files in `child_extras` are not yet in the AI search (only
  the `files` collection is).

### 2026-11-18 (iter428) — One search across the whole organisation
- **Children's paperwork** (guardian IDs, LC1 letters, school reports, consent
  forms in `child_extras`) is now searchable by the assistant, but only for
  social work, admins and directors — a general staff member gets nothing back
  (`search_child_files`, ai_knowledge.py). Files are served from where social
  work already keeps them, not re-filed.
- **The rest of the application** is searched in the same pass
  (`search_app_records` + the `APP_SOURCES` registry): members, children,
  families, welfare cases, events, resources, products, sales, finance entries,
  requests and staff. Each source carries its own role level and module gate —
  finance entries never reach a staff member's results — and every query runs on
  the org-scoped `db`, so one organisation's records can't surface in another's
  answers. A vague question ("what is it?") returns nothing rather than a dump.
- **Tidy from the chat**: "what documents do we have on file?" lists them by
  type; "are there any duplicate documents?" groups the repeats; and a manager
  saying "clear out the duplicates" keeps the earliest copy of each and
  soft-deletes the rest with a reason and their name on it. Staff can see the
  repeats but not clear them.
- Fixes found while testing live: child/person file attachments were handed the
  organisation-document route instead of their own, and ranking only considered
  the 20 newest matches, so the right child's report lost to someone else's.
- Tests: `tests/test_iter428_child_files_app_search_tidy.py` (13); 163 green
  across iter411-428. Verified live: an admin got the right child's school
  report with the correct link, a staff member got nothing for the same
  question, two duplicate permits were spotted and cleared from the chat, and
  asking "what do we have on record for <child>?" answered from the child record.

#### Still open / next
- P1: let the assistant create documents from app data (staff ID card, contract).
- P2: child file links go through the existing uploads path; a permission-checked
  route like the organisation documents one would be tighter.

### 2026-11-20 (iter429) — Why the AI failed on the self-hosted box
- **Root cause**: `emergentintegrations` (the AI library) was never pinned in
  `backend/requirements.txt`. The preview pod has it pre-installed, so it worked
  here; the appliance image built from requirements.txt did not, so *every*
  message on the deployed Ubuntu box raised ImportError → 500 → "Sorry, I
  encountered an error." for every login. Now pinned (`emergentintegrations==0.2.0`);
  the appliance Dockerfile already resolves it from the CDN extra-index, so a
  rebuild fixes the box.
- **The error now names the missing piece** instead of hiding it: 503 "The AI
  library isn't installed on this server…" or "No AI key is set on this server…",
  and the chat shows the server's actual message rather than "please try again".
- **Blank replies fixed too** (found while reproducing): Gemini intermittently
  returned an empty string and we rendered an empty bubble. It now retries once
  on a fresh session, then falls back to answering from the records it already
  gathered. The system brief is also capped at 20k characters, one of the causes
  of the empty return.
- Appliance docs: new "The AI assistant says it can't answer" section in
  `appliance/OPERATIONS.md` with the two checks and the rebuild command.
- Tests: 3 added to `tests/test_iter428_child_files_app_search_tidy.py` (missing
  library, missing key, empty model reply); 78 green across iter424-428.

#### Action required on the deployed box
`docker compose pull && docker compose up -d` (or `docker compose build backend
&& docker compose up -d backend`) — then confirm `EMERGENT_LLM_KEY` has a value
in the box's `.env`.

### 2026-11-20 (iter430) — Why the key still looked missing
- **`docker compose restart` keeps the old environment.** Compose passes
  `EMERGENT_LLM_KEY: ${EMERGENT_LLM_KEY:-}`, so a key added to the box's .env
  only reaches the container on `docker compose up -d backend` (which recreates
  it). A restarted container keeps the previous, empty value — which the app then
  read as "no key".
- `deps.get_llm_key()` now treats a blank or quoted env var as absent and falls
  back to a mounted `.env` (`/app/.env`, `/app/backend/.env`, `/app/secrets/.env`).
  Every AI caller (chat, document reading, sponsor stories, translate) goes
  through it.
- **`GET /api/org-documents/ai-status`** (manager+) reports what the box actually
  sees: library installed, key present and where it came from, last four
  characters, uploads writable, documents on file, and the exact command to fix
  what's missing. The AI room shows that as a banner to managers when it isn't
  ready, so nobody retries blindly.
- **Added `/app/.dockerignore`** — `COPY backend/ /app/` was baking
  `backend/.env` (real preview keys) into every published image, and an empty
  compose variable then shadowed the box's own key. Secrets, caches,
  node_modules and uploads are now excluded from builds.
- Tests: 4 more in `tests/test_iter428_child_files_app_search_tidy.py`
  (blank env var, quoted key, status report, missing key message); 64 green
  across iter425-428.

#### On the box
`docker compose up -d backend` (NOT `restart`), then open the AI room — if
anything is still missing the banner and the reply name it. `GET /api/org-documents/ai-status`
gives the same answer for a curl check.

### 2026-11-21 (iter431) — The deployed box: login itself was broken
Checked the live site directly (https://5812uganda.org) rather than guessing:
- `/api/health` → **degraded**: db and storage fine, `llm.configured: false`,
  `email.configured: false`. The routes from iter426-428 are present (401, not
  404), so the image IS current — the container simply has no key in its
  environment, i.e. it was restarted rather than recreated after .env changed.
- `POST /api/auth/login` → **503 "Sign-in could not be completed while opening
  your organisation: E11000 duplicate key … users index: org_email_unique"**.
  So *every* login on that box fails, which is the real "completely failing".
  Cause: the account's organisation no longer exists, so `_resolve_login_org`
  re-attaches it to the default org — and another `users` row already holds the
  same address there, which the unique (organization_id, email) index rejects.
- Fix: `_attach_user_to_org()` (routers/auth.py) catches the clash, leaves the
  stored key alone, points the session at the resolved organisation via
  `active_organization_id` (no unique index) and logs which duplicate row an
  administrator should merge. A clean attach still moves the account, and the
  index still rejects genuine duplicate inserts.
- `server.py` health now resolves the AI key through `get_llm_key()`, so a key in
  a mounted .env counts as configured.
- `appliance/docker-compose.yml` was never passing **PIN_PEPPER** or
  **WEBHOOK_CRON_SECRET** into the backend — PIN sign-ins couldn't verify and
  every scheduled webhook was rejected. Both now forwarded.
- Their .env also lists `SECRET_KEY` twice; the last one wins, so sessions break
  if the two values differ. Told them to delete one.
- Tests: `tests/test_iter431_login_duplicate_org_email.py` (3) — clash survived,
  clean attach still works, index still enforced. 67 green across iter425-431,
  plus the PIN and phone-login suites (22) re-run against the preview API.

### 2026-11-21 (iter432) — It answers the question, and nothing else
The assistant had been briefed with the entire organisation on every turn — a
live summary, every loosely matching document and a stack of records — so it
padded replies with files and figures nobody asked about.
- **The brief is now built from the question.** The live summary is only loaded
  for questions about how the place is running (`wants_app_overview`); documents
  only when they genuinely match; records only when the question names something.
  With nothing relevant, the model is simply told so and instructed to say it in
  one sentence.
- **Weak matches dropped**: a document now needs a title/tag hit (or two body
  hits) to be attached, so "vehicle insurance" no longer drags in the staff
  handbook because the word appears somewhere inside it.
- **Record search narrowed**: words shorter than four letters and the app's own
  vocabulary (member, event, document, file, request…) are ignored, and matching
  is on word boundaries. "How do I add a new member?" used to return a list of
  members; it now returns nothing and gets a plain how-to answer.
- **Tone**: the brief tells it to answer only what was asked, talk like a
  colleague in short plain sentences, never invent a date or amount, keep private
  details out unless they're the subject, and — when it doesn't know — say so in
  one sentence with the single most useful next step instead of listing what it
  does have. A person limited to their own accounts is now told that in one line
  and given their own figures.
- Tests: `tests/test_iter432_assistant_answers_only_what_was_asked.py` (10),
  including capturing the brief actually handed to the model to prove a plain
  question carries no organisation data; 75 green across iter425-432.
- Verified live: "how do I add a new member?" → "You can do that under People →
  Members…" with nothing attached; "what is the capital of Kenya?" → "I don't
  have that information in our records."; "when does our vehicle insurance run
  out?" → the date, with only that certificate attached.

## iter433 — 2026-12-01 — Prices set at the till, paired deployments, newest AI model

**Price set at the till (only on items you mark)**
- Product form carries its own green row, "The cashier can set this price at the
  till" (`price_editable`), beside Sell online / Exit restricted. Off by default,
  so nothing changes for the rest of the catalogue.
- On the till, only those items show a price box in the cart line. The cashier can
  take the price **down or up**; the line re-prices straight away and a note reads
  "−15% off the UGX 30,000 list price" or "+10% on the …".
- A cart line is keyed by product **and** its till price, so the same item sold at
  two prices stays two lines on one receipt; re-adding at list price builds its own
  line rather than merging.
- Both receipts print the change as a percentage on that line: the ESC/POS thermal
  path (`utils/tillPrinter.js`, "Discount 15% … was 30,000") and the on-screen /
  browser receipt (`components/Receipt.jsx`, roll and A4 layouts).
- `POST /api/sales` refuses a changed price on any product not marked editable, and
  works the percentage out from the **catalogue/store price in the database**, never
  from the price the till sends, so a discount cannot be made to look smaller.

**Paired deployments backing each other up**
- `routers/backup_pairs.py`: pair two deployments (different environments are fine)
  on one shared token shown once — invite, accept, send now, list, unpair, plus the
  partner-facing receive endpoint authenticated by the token alone (`X-Pair-Token`,
  constant-time compare).
- A full archive — every record and every uploaded file — travels **once a day** at
  02:30 via the `backup-pair-push` job in `.emergent/crons.yml`; a received copy is
  streamed straight into the database's own file store (GridFS bucket
  `backup_pair_archives`), never onto the pod's disk, so it outlives the container
  it landed in. The last 7 copies per pairing are kept.
- Admin → Data & Backup shows `BackupPairsPanel`: pair, the one-time token, last sent
  / last received with size, copies held for others, and unpair behind the app's own
  confirmation dialog.
- If one side dies, the admin restores the newest held copy on the other and reroutes
  traffic. **No automatic failover** — the user had not decided on standby behaviour.

**AI model** — all call sites (`chat.py`, `ai_knowledge.py`, `org_documents.py`) moved
to the newest model per the integration playbook; verified with a live reply.

**Tests** — `tests/test_iter433_till_prices_and_backup_pairs.py` 11 passed (editable
price enforcement, server-side percentage, separate lines, full pair invite → accept →
push → pull round trip). Frontend verified by the testing agent: iteration_272 found
one HIGH gap (on-screen receipt missing the percentage) plus three minor notes — all
fixed and green on the iteration_273 retest. Also fixed two long-standing niggles it
spotted: an empty Stock field no longer 422s, and the toast stack no longer covers
Complete Sale (toaster moved to top-right).

## iter434 — 2026-12-01 — Weighed goods, the price log, a printable staff list, a standby that shouts

**Weighed produce at the till**
- A product can be marked "Sold by weight or measure" with its own unit (kg, g,
  litre, bunch, piece). Its catalogue price is then per unit.
- At the till that line shows a weight box instead of the +/- stepper, starting
  empty so nobody sells a default kilo. Type 2.4 and the line reads
  2.4 kg × 12,000 = 28,800. Each weighing opens its own cart line; the same item
  weighed twice stays two lines on the receipt.
- If the item is also price-editable the counter can still overwrite the price,
  and the receipt shows both the weight and the percentage.
- Stock is now a measurement, not a count: fractional kilos survive the API, the
  edit form, and a manual write-off of 0.5 kg. Piece goods still refuse fractions.
- `POST /api/sales` refuses a weighed line on an item not marked for it, refuses a
  zero weight, reprices from the catalogue and recomputes the sale total from the
  repriced lines.

**Price change log (managers)**
- `GET /api/price-changes` + "Price changes" on the Products page: the week's
  prices set at the till, catalogue price edits and weighed entries, each with who,
  which shop, the old → new price and the percentage, plus a per-person tally.
  Catalogue edits are counted separately and never inflate the money figures, and
  a voided receipt's rows stop counting against the cashier.

**Printable staff list**
- `GET /api/staff/directory.pdf` and "Print staff list" on Staff & Users: name,
  phone, job title, department, responsibilities and status on one A4 sheet. A new
  Responsibilities field sits on each person's profile.

**Standby behaviour — it shouts, it does not switch**
- `pair-heartbeat` every 15 minutes asks the paired deployment for `/api/health`.
  Two misses in a row (so a blip stays quiet) emails every admin/director saying
  which side went silent and what to do. Nothing fails over by itself; recovery is
  still a human restoring the newest held copy and rerouting traffic.

**Shipment PDFs**
- Could not be reproduced in preview — all four (manifest, invoice, schematic,
  labels) render. Hardened the likely production causes instead: WeasyPrint and the
  QR loop now run off the event loop via `asyncio.to_thread` (labels.pdf on a
  169-unit shipment took 21s and was stalling every other request), labels.pdf
  gained error handling, the real failure reason now reaches the toast instead of a
  generic message (blob error bodies are parsed, with a friendly line for a gateway
  timeout), PDFs are no longer cached by the service worker, and the appliance image
  gained the remaining WeasyPrint font/text libraries
  (libpangoft2, harfbuzz, fribidi, fontconfig, shared-mime-info, DejaVu).

**Tests** — `tests/test_iter434_weighed_prices_log_staff_list.py` 15 passed; iter433
still 11. Testing agent: iteration_274 found one HIGH (integer stock truncation) plus
five minor issues, all fixed; iteration_275 passed all six retests. Known unrelated
pre-existing failure: `test_case_sponsor_iter170` (external sponsors stopped creating
guest records back in iter299).

## iter435 — 2026-12-01 — Payslips print in two copies

- Every payslip PDF now comes out as two pages carrying identical figures:
  page 1 stamped **Employee copy** ("keep it for your records"), page 2 stamped
  **Office copy · to be signed** with a signature block — Received by (employee)
  and Paid by (HR / Finance), each with its own date line — and a footer asking
  for it back for the payroll file.
- Applies everywhere a slip is produced: the per-payslip download, the bulk
  period ZIP (verified: 4 slips, 2 pages each) and the emailed copy.
- Two small fixes while in there: the slip header uses the organisation's own
  logo from Settings and falls back to its name instead of a hard-coded image
  that 404s, and the render runs off the event loop like the other PDFs.
- Test: `test_a_payslip_prints_an_employee_copy_and_a_signable_office_copy` in
  tests/test_iter434_weighed_prices_log_staff_list.py — 16 passed in that file.

## iter436 — 2026-12-01 — Printing the month's slips, and filing the signed ones back

**Bulk slip printing**
- "Print all" next to CSV/ZIP on HR → Payslips: `GET /api/hr/payslips/print.pdf`
  merges every slip for the chosen month into one document, alphabetical, two pages
  per person, and the browser's printer dialog opens straight away in a hidden frame
  — no download to find, no tab to close. The toast reports how many slips went and
  names any that would not render.
- Slips render four at a time (a 280-slip run went from 54s to a few seconds), and a
  run with no month picked stops with "there are N payslips in all — pick a month".
- The month picker now also matches weekly period labels that start inside that
  month, for Print all and for the existing CSV and ZIP exports, which until now
  came back empty for a month whose slips were weekly.

**Signed copies back on file**
- `POST /api/hr/payslips/{id}/signed-copy` takes the scan or photo of the signed
  office copy (PDF, JPG, PNG, WEBP, HEIC up to 20MB) into Emergent object storage,
  and `DELETE .../signed-copy/{scan_id}` takes one off again. Several pages can sit
  on one slip.
- Each payslip row shows "Signed copy" to upload, and once filed a green
  "Signed" link that opens the scan, plus "Add page" for a second sheet. Every
  upload and removal is audited.

**Tests** — 19 passed in tests/test_iter434_weighed_prices_log_staff_list.py
(print run page order and headers, empty month, upload → file → remove round trip,
and only-a-scan validation), verified live against the preview API too.

## iter437 — 2026-12-01 — Restores stop duplicating data, and deduction order

**Why everything doubled up**
- Diagnosed from the data: rows that carry no id of their own — the organisation's
  settings, each shop's till settings, each person's preferences, GDPR and HR
  settings — were inserted fresh on every restore instead of overwriting, so a
  server restored a few times held several copies and the app read whichever one it
  found first. Receipt counters were worse: they are identified only by their
  internal `_id`, which an archive cannot carry, so each restore made new ones.

**The fix (routers/backup.py)**
- Restores now match on a natural key per collection (`_key`, `user_id`,
  `location_id`, `extension`) and, for anything else without an id, on the row's own
  contents — so the same archive restored twice updates instead of duplicating.
- Receipt counters, sessions, login attempts, password resets, WebAuthn challenges,
  editor logins, scheduler bookkeeping and the translation cache are no longer put
  in an archive at all. Restoring an old counter would have reissued receipt numbers
  that already exist.
- **Repair for servers that already doubled up**: Admin → Data & Backup → "Extra
  copies from older restores". Check first (reports every extra copy, touches
  nothing), then remove — the newest of each is kept. Needs the admin password and
  is audited. On this preview database it found and cleared 190 extra copies across
  settings, extensions, sales and deleted items.

**Payroll: what a deduction is worked out on**
- Each statutory line now has "Worked out on": **Full gross pay** (unchanged
  default) or **Pay left after the lines above** — for a SACCO, savings scheme or
  loan that comes off pay once PAYE and NSSF have gone.
- Arrows on each line set the order deductions come off in, stored as `order` and
  honoured by the payroll engine. Fixed amounts are unaffected by the base; an
  allowance above a line never shrinks its base; the payslip line says "on pay after
  earlier deductions".

**Tests** — tests/test_iter437_restore_does_not_duplicate.py (6) and
tests/test_iter437_deduction_order_and_base.py (6) all pass, plus the existing
statutory payroll suites (28). UI verified: the new base selector, the ordering
arrows and the repair panel.

## iter438 — 2026-12-03 — Bluetooth receipt printing on Android

Reported: printer paired over Bluetooth on Android, nothing printed after a sale.
Two causes, both addressed:

1. **Pairing in Android is not pairing with the page.** The browser only sees a
   printer the page itself was introduced to, and only while the cashier is
   tapping something — an automatic print 500ms after the sale could not do it.
   - The link is now held open for the whole session (device kept, not just the
     characteristic), reconnects by itself when the printer nods off
     (`gattserverdisconnected` + retry), and the till printer dialog shows whether
     the link is live, asleep or not yet made.
   - If an automatic print finds no link it no longer falls silently into the A4
     dialog: the cashier gets a 15-second message with a **Connect printer** button,
     and the receipt prints on that tap. A failed print offers **Print again**.
   - The device chooser now falls back to listing every nearby device when a
     printer advertises no service we can filter on, and failures read in plain
     words instead of raw GATT errors.

2. **Cheap pocket printers speak old-style Bluetooth no browser can reach** — the
   ones that pair perfectly in Android settings and then do nothing. New connection
   type **Bluetooth (Android app)**: the receipt is handed to RawBT (free Play Store
   app) as ESC/POS, which prints to the printer Android is already paired with. The
   dialog explains it and links to the app; the "this device can't talk to that
   printer" note now points Android users at it.

Same ESC/POS bytes as every other route, so the feed-before-cut fix and the
percentage lines are unchanged. Verified in the browser: both new options appear and
the help text switches with the choice.

## iter439 — 2026-12-03 — Test print, a queue for failed receipts, and the counter scale

**Printer self test on the till**
- "Test print" sits next to the Printer button on the sales screen, so staff can
  prove the printer before a queue forms. It prints the existing test slip through
  whatever connection the till uses (and the browser print window if none is set
  up), says plainly whether the printer took it, and never joins the retry queue —
  a printer that is off has to say so now, not later.

**Receipts that failed are kept, not lost**
- Any receipt a printer refuses goes into a queue in the till's own storage (last
  25, survives a reload) instead of vanishing. It leaves with the next successful
  print, when the Bluetooth link comes back, on a 30-second sweep, or on a tap.
- An amber "N receipts waiting" strip appears on the sales screen with **Print
  now** and **clear**, oldest first so the paper comes out in the order customers
  were served. Test prints and sales with no printer configured are never queued.

**Counter scale (utils/tillScale.js)**
- Two ways in: a cabled USB/RS232 scale over Web Serial (the ASCII streams CAS,
  ACLAS, Toledo and the common price-computing scales send) and a BLE scale
  carrying the standard Weight Scale service.
- The parser copes with "ST,GS, 2.455kg", "+0002.455 kg", "W2.455" and gram or
  pound readings, converts to kg and knows stable from settling — a weight is only
  handed over when the pan has steadied, is not zero, and the reading is fresh.
- A "Scale" button on the sales screen shows the live reading, steady or settling,
  and connects or releases the scale. Each weighed cart line gained a **SCALE**
  button that drops the reading straight into the weight box; typing still works
  everywhere, and devices that cannot read a scale say so instead of failing.

**Checks** — scale parser verified against eight real scale output shapes; the
queue verified end to end in Node (fails → queued → survives reload → stays until
it prints → clears); the three controls and the waiting strip driven in the browser.
Hardware itself cannot be exercised here — the printer and scale need a real till.

## iter440 — 2026-12-03 — Wrong amount reaching finance from a sale (fix)

**Cause** — the weighed-goods work in iter434 rebuilt a sale's total as
"sum of line totals − discount + packaging". Each line total already has its own
packaging added and its discount taken off, so any sale containing a weighed line
*and* a discount or a packaging charge went to the books short by exactly the
discount, plus the packaging counted twice. A 26,420 receipt posted 24,040.

**Fix (routers/sales.py)** — the server no longer rebuilds the totals. It applies
only the difference it actually had to correct on a line (when it puts a catalogue
price back over a till price), leaving packaging, discounts and anything else on the
receipt untouched. A line's own price part is rebuilt without disturbing its extras.

**Put the books back in step** — Finance → "Check sales against the books" lists
every paid sale whose journal entry carries a different figure (or never reached the
books), with the receipt and the posted amount side by side, and re-posts them at
the receipt amount — reversal and all, so the correction is traceable rather than
edited in place. `GET /api/finance/admin/sale-posting-check` and
`POST /api/finance/admin/sale-posting-repair`, both admin-only and audited. On this
database it found 5 and put them right.

**Tests** — tests/test_iter440_sale_total_to_finance.py (5): weighed + packaging +
discount keeps its total, a server correction moves the total by exactly its own
difference, a mixed basket leaves the sound lines alone, an ordinary sale is passed
through untouched, and what posts to the ledger equals the sale total. Test fixtures
now also remove the ledger entries they create, after test sales were found leaving
orphaned journal entries behind (157 cleared).

## iter441 — 2026-12-09 — Two organisations in one browser, and one email in two of them

**Same email in two organisations** (`routers/auth.py`, `models.py`)
- Sign-in used to take whichever matching row the database returned first, so one
  of the two people could never get into their own organisation. Now every match
  is checked: when two different passwords exist, each opens its own organisation;
  when both people share a password, the sign-in asks which organisation is theirs
  and hands out **no session until they choose** (`requires_org_selection` with
  `reauth_required`). The chosen organisation is then named in the sign-in itself
  (`organization`: slug or id), and a wrong password for the named organisation is
  refused rather than falling through to the other one. Signing in on an
  organisation's own web address still goes straight in, as before.

**Two organisations open at once** (`services/secureStorage.js`, `App.js`)
- Sessions are now kept per organisation (`5812_token:<slug>`), so a tab on one
  organisation and a tab on another no longer sign each other out. Sessions saved
  under the old single key are still honoured, so nobody is signed out by this.
- Typing another organisation's address no longer bounces back to the one you were
  last in. That redirect is gone: a tab pointed at an organisation this session does
  not belong to signs out **locally** (that tab only) and shows that organisation's
  sign-in page, leaving the other tab untouched.

**Tests** — tests/test_iter441_same_email_two_orgs.py (5): each password opens its
own organisation, a shared password asks which with no token issued, naming the
organisation by id or slug signs into that one, a wrong password for the named
organisation is refused, and an unknown organisation is not a way in. The earlier
duplicate-email suite (iter431) still passes. Verified in the browser: tokens are
stored per organisation and a second tab on another address shows a sign-in while
the first tab stays signed in.

## iter442 — 2026-12-09 — Shipment commercial invoices, valued off the lowest used price

New `routers/shipments_pkg/invoices.py`, reached from **Commercial Invoice** on a
shipment:
- **Valuation run** (`POST /shipments/{id}/value-used`): every used line is priced
  at the lowest that same item has been declared at in a previous consignment
  (names matched loosely, so "office  CHAIR" and "Office chair" value the same).
  It is a check by default — it reports what each line would become and where the
  figure comes from — and only writes when applied, stamping the shipment it came
  from. New goods are never re-valued, a line already at or below the lowest is
  left alone, the shipment being valued is excluded from its own guide, and items
  with no history are listed so they can be set by hand. Running it twice changes
  nothing the second time.
- **The invoice** (`POST/GET/PUT /shipments/{id}/invoice`): built from what is
  actually packed, one line per item with HS code, condition, quantity and unit
  value, in US dollars. Every line stays editable; line and invoice totals are
  worked out on the server, not taken from the browser. Rebuilding keeps the same
  invoice number, and an invoice can't be saved empty. Optional `?group=` scopes it
  to one consignment, with that group's consignee on the face of it.
- **Printing** (`GET /shipments/{id}/invoice.pdf`): the saved invoice exactly as
  edited, with the totals row and a note that the values are the lowest recorded
  for used goods. Customs paperwork only — nothing posts to the books, as asked.

**Tests** — tests/test_iter442_shipment_invoice_valuation.py (7). Driven in the
browser on the real 391-line container: built ($48,051.98), edited a unit value,
saw the total re-figure to $40,230.98, saved, and printed a 15-page PDF.

---

## iter 443 — 2026-12-12 — Manifest export: full descriptions, weights, values, engine numbers

The container manifest (`GET /shipments/{id}/manifest.pdf`, "Print Manifest") used to
print only item name (cut at 80 characters), HS code, location, condition and quantity.
It now carries everything customs reads:

- **Full item description** — the short name in bold with the whole description beneath
  it, no truncation, followed by notes (skipped when it just repeats the description) and
  the attributes already on file: category, author, publisher, ISBN, UPC and the item's
  L×W×H in cm. A new `description` field (800 chars) was added to shipment items, editable
  in the item dialog and accepted by the CSV import (`description` / `full_description`).
- **Estimated weights and values per line** — unit kg, estimated line kg (unit × qty),
  unit USD and line value USD, with a totals row (line items, units, total kg, total USD)
  repeated at the foot of every page. Footnote states weights are estimates and values are
  declared in US dollars.
- **Engine / motor number for vehicles** — new `engine_number`, `chassis_number` and `vin`
  fields on items, typed in the item dialog or imported from CSV. When they are blank the
  manifest reads them out of the description or notes ("Engine no. 2KD-1234567, chassis
  KDH205-0098776"), including a bare 17-character VIN. Typed values always win over text.
  True motor vehicles (HS 8701-8705, 8711, 8716, 8903) print "Engine/motor no. not
  recorded" when nothing can be found, so customs sees the gap; lawn mowers, generators
  and outboards are not nagged. Non-vehicles print no identifier line at all.

Helpers live in `routers/shipments_pkg/_common.py` (`_full_description`, `_vehicle_ids`,
`_is_vehicle`, `_needs_vehicle_ids`); the PDF itself in `routers/shipments_pkg/pdfs.py`.
All description text is HTML-escaped before rendering.

**Tests** — tests/test_iter443_manifest_detail.py (11). Verified end to end on the real
391-line container: added a Toyota Hiace with the numbers only in the notes and the
manifest printed them; then typed a description + engine/chassis in the item dialog, saved,
re-printed and read both back out of the 32-page PDF (test data removed afterwards).

---

## iter 444 — 2026-12-12 — Manifest spreadsheet + photo manifest

- **Spreadsheet for the clearing agent** (`GET /shipments/{id}/manifest.xlsx`, new
  `routers/shipments_pkg/exports.py`): the same lines as the printed manifest, in an
  Excel workbook the agent can work in. Columns: #, Photo, Item, Description, HS Code,
  Condition, Location, Qty, Unit kg, Est. weight kg, Unit USD, Line value USD, Engine/motor
  no., Chassis no., VIN, PVoC, Photo link. Quantity, unit weight and unit value are real
  numbers in editable cells; the line weight, line value and the totals row are live
  formulas (`=H6*I6`, `=SUM(...)`) so the agent's edits re-figure themselves. Header row is
  frozen and styled, columns sized, descriptions wrap, photo links are clickable. `?group=`
  scopes it to one consignment (with that consignee in the header), `?photos=1` embeds a
  thumbnail of each item in the Photo column.
- **Photo manifest** (`GET /shipments/{id}/manifest.pdf?photos=1`): adds a picture column
  to the printed manifest so whoever checks the container can match item to line.
- **Thumbnails** (`_item_thumbnails` in `_common.py`): reads pod-disk uploads directly,
  pulls `/api/storage/...` objects through the storage client and fetches remote URLs over
  HTTP, 8 at a time, shrinking each to a 90px JPEG with Pillow in a worker thread. A photo
  that 404s, times out or won't decode is simply left out — a bad picture never stops a
  manifest printing.
- **UI**: the Print Manifest menu now reads "All items (whole container)", "PDF with item
  photos", then a "For the clearing agent" section with "Spreadsheet (Excel)" and
  "Spreadsheet with photos", plus a per-group spreadsheet entry for each manifest group.

**Tests** — tests/test_iter444_manifest_spreadsheet.py (7). On the real 391-line container:
plain spreadsheet 0.4s / 46KB, with photos 3.7s with all 40 thumbnails embedded, photo PDF
9.8s / 47 pages. Menu driven in the browser and the download captured.
