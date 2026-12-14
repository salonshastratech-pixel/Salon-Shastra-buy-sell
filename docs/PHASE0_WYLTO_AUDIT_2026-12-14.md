# Phase 0 — Complexity & plumbing audit (Wylto-style revamp)

**Date:** 14 Dec 2026
**Status:** audit only. Nothing has been changed. Waiting for you to choose a phase.

## 1. Protected WhatsApp plumbing — DO NOT DISTURB

None of the phases below change any of these. New work calls them; it does not edit them.

| What | Where |
|---|---|
| Webhook receiver (Meta verify + receive, signature check) | `teamos/web/inbox.py` → `webhook` blueprint, route `/webhooks/whatsapp` |
| Webhook storage, idempotency, processing, retry | `teamos/domain/inbox.py`: `ingest_webhook`, `process_event`, `retry_failed_events`, `record_inbound`, `apply_status` |
| The one send path (consent, daily cap, utility-only, marketing approval) | `teamos/domain/inbox.py`: `send`, `check_send`, `hold_for_approval`, `utility_only` |
| Meta transport, signature, templates, number standing | `teamos/messaging.py` (`provider`, `verify_signature`, `_graph`, `meta_standing`, `render`), `teamos/meta_templates.py` |
| Inbound media download | `teamos/domain/wa_media_in.py` |
| Settings / secrets | `teamos/integrations.py`; env vars `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_BUSINESS_ACCOUNT_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_DAILY_LIMIT`, `WHATSAPP_LIVE_APPROVED`, `WHATSAPP_STANDING`, `FILES_KEY` |
| Tables | `conversations`, `messages`, `webhook_events`, `wa_templates`, `contact_consents`, `wa_inbound_media`, `message_batches`, `batch_recipients` |
| Hosting | Cloudflare Worker `salon-shastra-buy-sell` (container + 5-minute tick), `cloudflare/` |

## 2. Why it feels complex today

| Problem | Evidence |
|---|---|
| **Too many top-level menus** | 11 modules, 66 menu pages, 273 routes: Today, Team, Salon Owners, Buyers & investors, Academy, Staff, Others, Matching & deals, WhatsApp, Reports, Tools & admin |
| **The same person lives in different places** | Owners and buyers are opportunities; academy learners are `academy_leads`; job seekers are `staff_candidates`; requests and to-sort leads are in Others. The team has to know where to look. |
| **The chat is separate from the lead** | Chats page → lead page → back. The record page is long, with many cards (call, tasks, intake, financials, SWOT, matches…), so the daily job (reply, call, next step) is buried. |
| **Heavy forms before anything useful** | Owners and buyers have long intakes and many stages (owners: 17 stages). The team skips TeamOS: 0 calls logged in December; 315 owners and 733 buyers show "not contacted". |
| **Several "today" lists** | Today, My Day, Tasks, Academy "Today's calls", Staff "Today's calls", WhatsApp Home, the waiting-chats alert. |
| **WhatsApp settings spread out** | Auto-replies, Message wording, Settings, Marketing approvals, Send to many, Forms & requests: 8 pages under WhatsApp. |

The biggest real-world issue is **adoption**: the team calls from sheets and WhatsApp on the phone. The revamp should make the inbox the place where calling and logging happen.

## 3. Proposed layout — 6 pillars instead of 11

| New pillar | What moves into it (nothing is deleted; old links redirect) |
|---|---|
| **1. Inbox** (home) | Chats + the lead card beside each chat + Today / My Day / waiting chats as filters ("Mine", "Waiting", "Due today") |
| **2. Leads** | One list of every person with simple tabs: Owners · Buyers · Academy · Jobs · To sort. Simple buckets on top (New / Warm / Hot / Converted / Lost); the detailed stages and intake stay one click away. |
| **3. Deals** | Matching, deals, listings approval, pilot program |
| **4. Broadcasts** | Send to many, templates, approvals, results |
| **5. Automations** | Auto-replies, follow-ups, seminar reminders, quick replies, AI (later) |
| **6. Reports & settings** | Reports, team, imports, integrations, admin |

## 4. Feature gap — Wylto vs TeamOS today

| Capability | Status | Notes |
|---|---|---|
| Team inbox, assign, round-robin | **Built** | `inbox.assign`, routing per category |
| 3-column inbox with live lead card | **Partly** | Chat and record are separate pages |
| Filters All / Mine / Unread / Waiting / Resolved | **Partly** | Status and waiting exist; no single filter bar |
| "Agent X is viewing / typing" | **Missing** | |
| Internal whisper notes with @mentions in the chat | **Partly** | @mentions on record notes, not inside the chat timeline |
| Quick replies with variables | **Built** | `/inbox/quick-replies`; no slash-command picker yet |
| Rich media in / out | **Partly** | Inbound media is stored; outbound images and PDFs only via templates or flows |
| Simple buckets New / Warm / Hot / Converted | **Partly** | Temperature exists on academy, jobs and to-sort; owners and buyers use long stage lists |
| Auto-lead from unknown WhatsApp number, +91 normalisation | **Built** | Today: clear → module, unclear → To sort |
| Tags and smart groups | **Missing** | No tags table; saved searches and lead marks only |
| STOP / opt-out suppression | **Built** | `opt_out`, consent checks, utility-only switch |
| Broadcast audience validator, quiet hours, pacing | **Built** | Batches, daily cap, quiet hours, approval |
| Template sync and variable fallbacks | **Built** | `template_problems`, utility fallbacks |
| Funnel analytics (sent → delivered → read → replied, Meta errors) | **Partly** | Statuses and errors are tracked; "replied / clicked" per broadcast is not shown |
| Broadcast button → tag / stage / flow | **Missing** | |
| Workflow builder (trigger → message → ask → wait → branch → handoff) | **Partly** | Fixed flows edited as steps; no general builder |
| Multi-day drips that stop on reply | **Partly** | Follow-ups exist for flows and seminars; no general drip editor |
| Workshop reminders T-24h / T-2h | **Built** | Seminar reminders with joining link |
| AI copilot (draft replies, thread summary) | **Partly** | Claude-written summaries exist; no draft-reply-in-chat |
| AI autonomous replies + human takeover | **Missing** | Keyword and intent flows only |
| In-chat payment links + resume when paid | **Partly** | Cashfree seminar payments confirm the seat (secret not yet set) |
| WhatsApp Flows (native forms) | **Missing** | Web form links are used instead |
| Meta lead forms and CTWA auto-reply | **Built** | Lead-ads sheet sync; ad referral → category |
| `ctwa_clid` capture + Meta CAPI events | **Partly / Missing** | Referral is kept; no CAPI events sent |
| WhatsApp calling in the browser | **Missing** | |

**"Minute things":**

| Detail | Status |
|---|---|
| 24-hour window | **Partly**: the composer knows if the window is open; no countdown |
| Auto-pause the bot on a human reply | **Built**: 24 h, `chat_care` |
| Auto-stop drips when the customer replies | **Built** for flow follow-ups |
| Idempotent webhooks | **Built**: `webhook_events`, unique message ids |
| Forward-only status | **Built**: `apply_status` |
| Waiting over 15 min in working hours | **Built**: `waiting_sweep` |
| IST working hours, after-hours reply | **Built**: once, not repeated |
| Variable fallbacks | **Built** |
| Media persistence | **Built**: encrypted |
| Inline system events in the chat | **Partly**: on the record timeline, not in the chat |
| Retry with backoff, dead-letter | **Built**: jobs |
| Opt-out guard | **Built** |

## 5. Proposed order

| Phase | What | Why first |
|---|---|---|
| **1. Inbox workspace + 6-pillar menu** | 3-column inbox (chats · chat · lead card with call log, next step, bucket, sort buttons); filter bar All / Mine / Unread / Waiting / Due today / Resolved; whisper notes in the chat; 24 h countdown and template-only mode; inline system events; menu regrouped into 6 pillars (old pages redirect, nothing deleted) | Fixes adoption: the team works where WhatsApp already is, and calls get logged |
| **2. Simple buckets + tags** | New / Warm / Hot / Converted / Lost on every lead type (mapped to the existing stages, not replacing them); tags table; one-click tags from the inbox and lists | Makes segmenting and broadcasts simple |
| **3. Automations** | Step workflow builder; drips that stop on reply; broadcast button → tag / stage / flow; per-broadcast replied / clicked | Builds on tags and buckets |
| **4. AI copilot** | Draft replies and thread summaries in the inbox (human sends); later autonomous mode with human takeover — off by default | Needs the knowledge base content from you |
| **5. Payments & attribution** | Cashfree link in chat and resume when paid (generalised); `ctwa_clid` → Meta CAPI on conversion; WhatsApp Flows | Needs your Cashfree secret and Meta dataset / CAPI token |
| **6. Calling (optional)** | WhatsApp Business Calling API in the browser | Meta access needed |

All new work goes behind feature flags that start OFF. Database changes only add tables or columns.
