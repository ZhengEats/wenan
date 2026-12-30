# Wenan · Family Health Companion

__An AI family doctor for your household: per-member health records, vitals tracking, and a chat that reads the chart before it answers.__

**English** · [简体中文](README_ZH.md)

---

> Wenan (问安) is a self-hostable, multi-user web app built as a private health manager for family members — from seniors with chronic conditions to newborns. Every member gets an isolated workspace: a structured health record, vitals history, visit logs and uploaded reports. The AI assistant loads the member's chart into context on every turn, flags red-flag symptoms in real time, and quietly maintains the record from natural conversation.

## ✨ Highlights

- __🩺 AI doctor that knows the chart__ — Each member has a `人格.md` persona and a structured `健康档案.md` (basic info / diagnoses / long-term meds / allergies / surgeries / family history / vaccinations / lab results / visit records). Both are injected into the prompt every turn, so answers are grounded in the member's actual history.
- __🚨 Red-flag detection__ — A regex rule table scans each message before the LLM responds; danger patterns (chest pain, stroke signs, infant fever…) emit an SSE `red_flag` event and render a red advisory card above the reply — faster than any model could.
- __🗂️ Records maintained by conversation__ — After each reply, a separate extraction call (not in the chat context) pulls structured facts out of what you just said: weights (斤 → kg conversion included), blood pressure, glucose, meds, follow-ups, vaccinations… and files them into the right record section. Conflicting entries move to a "corrected" section instead of being overwritten silently.
- __📈 Trends & reminders__ — Vitals are charted per day (multiple readings → last one wins); follow-up items count down or wait as "date TBD"; due reminders surface as system notifications.
- __📎 Attachments__ — Photos and PDFs (lab reports etc.) upload with the message; duplicates (same name + size) are detected. The current-time is injected into the system prompt, so the model always knows today's date.
- __👥 Multi-user, admin-managed__ — No open registration. The admin creates accounts and can impersonate a member to help them; every login is HMAC-cookie session based.
- __🌐 Web search when needed__ — An OpenAI-compatible function-calling loop with a Bocha web-search tool; the UI shows a "🔍 searching…" status line while it runs.
- __📶 Tiny footprint__ — Single-file frontend (no build step), FastAPI + SQLite (WAL), runs on the bottom-tier cloud VPS.

## 🖼️ How it works

```
your message ──▶ safety scan (red-flag regex) ──▶ prompt = persona + health record + current time + question
                     │                                                    │
                     ▼                                                    ▼
              SSE red_flag card                                   DeepSeek (streaming, tools)
                                                                          │
                     extraction call ◀── reply done ──────────────────────┘
                     │  (logs / profile notes / corrections / basic-info updates / visits)
                     ▼
              member workspace files + SQLite (messages, logs, users)
```

Data flows one way: the extraction layer only produces structured results; the main assistant is the sole writer of the record. Current-turn facts come from the extraction result; history comes from the record files.

## 🖼️ Screenshots

| Chat | Health Record | Trends |
| --- | --- | --- |
| ![Chat](docs/screenshots/chat.png) | ![Record](docs/screenshots/profile.png) | ![Trends](docs/screenshots/trend.png) |

## 🧰 Tech Stack

| Layer | Choice |
| --- | --- |
| Frontend | Single-file SPA (`frontend/index.html`), vanilla JS, mobile-first, __no build step__ |
| Backend | __Python + FastAPI__ (`backend/app/main.py`), SSE streaming, HMAC-cookie sessions |
| Storage | SQLite (WAL) — users / messages / vitals logs; member files live in `workspace/members/<id>-<name>/` |
| LLM | Adapter pattern (`backend/app/llm.py`): DeepSeek (OpenAI-compatible, default) / Mock for dev |
| Web search | Bocha API (`POST /v1/web-search`) as a function-calling tool |
| Safety | Regex red-flag table (`backend/app/safety.py`) → SSE `red_flag` event → UI card |
| Deployment | systemd + gunicorn on a cloud VPS (private notes, not in repo) |

## 🚀 Quick Start

```bash
cd backend
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
# .env: SUWEN_PASSWORD=<login password>  SUWEN_DEEPSEEK_KEY=<key>  SUWEN_LLM_ADAPTER=deepseek|mock
.venv/Scripts/python -m uvicorn app.main:app --port 8000
# open http://127.0.0.1:8000
```

With `SUWEN_LLM_ADAPTER=mock` you can walk the whole app without any API key. Keys and passwords live only in `backend/.env` (git-ignored).

## 📖 Workflow

1. Log in, pick a family member (choice is remembered across visits).
2. __Chat__: describe symptoms, dictate a lab result, upload a report photo. Red-flag warnings appear instantly; the reply streams in with typewriter rendering (the view follows until your question reaches the top, then holds still — you read at your own pace; scrolling yourself locks it).
3. __Records__: the member's chart updates itself from conversation — classified into fixed sections only; anything that doesn't fit the whitelist is dropped rather than dumped into a junk drawer.
4. __Trends / Reminders__: check weight/BP/glucose curves and upcoming follow-ups.
5. Admin manages accounts under __Users__ and can temporarily act as another member.

## 🏗️ Architecture

```
frontend/index.html   the whole UI: chat / records / trends / reminders / files / users
backend/
  app/main.py         FastAPI: login, members CRUD, chat SSE, uploads, admin switching
  app/llm.py          LLM adapters: DeepSeek (default) / Mock; function-calling + web search
  app/safety.py       red-flag regex table → SSE red_flag events
  app/workspace.py    member workspace: 人格.md + 健康档案.md (fixed sections, migration logic)
  app/db.py           SQLite (WAL): users / messages / logs
  app/config.py       .env loader
workspace/members/    per-member folders (git-ignored: family health data)
docs/                 design doc & architecture diagram (Chinese)
```

### Design choices worth noting

- __Fixed record sections, whitelisted extraction.__ The chart is a fact table, not a diary: six extraction categories, a "corrected" section for conflicts, and no catch-all bucket — if it can't be classified it doesn't go in.
- __Extraction out of band.__ The recorder call doesn't occupy chat context, so long-term summarization never bloats the conversation window.
- __Single writer.__ The sub-layer only returns parsed results; the main agent alone writes files and DB, avoiding double-read/double-write races.
- __Recycler of dates.__ Current time is injected per turn; follow-ups without a date are stored as "TBD" instead of a guessed one.
- __Impersonation with a trail.__ Admin switching uses a separate cookie and clears it on logout so a plain user can never ride a stale session back to admin.

## 📄 License

Personal project for family use; published for study and reference. Health data belongs to its owners — the `workspace/` and `data/` directories are git-ignored, keep them that way.
