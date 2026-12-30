# SDS IT Tools

A self-hosted web app for the IT department, in two parts:

- **Advisors' pages** (open, no login): the **Onboarding Tests** that check
  the mouse, keyboard, headset, webcam and network connection of a Mac
  before it's handed to an employee (with an automatic PDF report for IT),
  and the **Advisor Assistant**: macOS setup guides plus an assistant that
  answers from them.
- **IT Workspace** (per-person IT logins): test results, the IT Assistant
  (a chat, and SNOW DB with the old ticketing system's tickets), the
  knowledge bases behind both assistants, Automations (Maestro, the
  Alternative Tracker and the Mac Lock Code), Ping Monitor, Apps Version
  Control and IT user accounts.

Built with Flask, SQLite and vanilla JavaScript using native browser device
APIs — no software installation required on the advisor's Mac. Both
assistants run on a local model (Ollama): nothing is sent to an outside AI
service.

(The repository, service and folder are still named `Onboarding_App`.)

---

## Table of Contents

- [Features](#features)
  - [Home page](#home-page)
  - [Onboarding testing flow](#onboarding-testing-flow)
  - [IT Workspace](#it-workspace)
  - [Advisor Assistant](#advisor-assistant)
  - [IT Assistant](#it-assistant)
    - [Chat](#chat)
    - [SNOW DB](#snow-db)
  - [Automations](#automations)
  - [Ping Monitor](#ping-monitor)
  - [Apps Version Control](#apps-version-control)
  - [Appearance](#appearance)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Environment Variables](#environment-variables)
- [Local Development](#local-development)
- [Deployment](#deployment)
  - [Option A — Dokploy](#option-a--dokploy)
  - [Option B — Docker Compose + Caddy](#option-b--docker-compose--caddy)
  - [Option C — Bare-metal (systemd) — current production setup](#option-c--bare-metal-systemd--current-production-setup)
- [Database](#database)
- [Security Notes](#security-notes)

---

## Features

### Home page
A dark, minimalist landing page ("SDS IT Tools") with two entry points,
**Onboarding Tests** and **Advisor Assistant**, and a link to the
**IT Workspace**. Every page below a hub shows a breadcrumb back to it.

### Onboarding testing flow
An advisor enters the employee's **full name** and **CIM number**, selects
whether the Mac is on **Wi-Fi or Ethernet** (with a hint pointing to
System Settings → Network → Ethernet for advisors who aren't sure), and is
walked through five tests in order:

1. **Mouse test** — click zone detects left/right/middle clicks and scroll
   up/down. Flags an **unintended double-click** (two clicks under 60ms
   apart), which usually indicates a mouse needing repair.
2. **Keyboard test** — an on-screen copy of the **Macally MKEYE** (the
   104-key keyboard sent to advisors): main keys, navigation block (PrtScn,
   Home, End, Page Up/Down, forward Delete, arrows) and numeric keypad,
   laid out like the real keyboard. Each key lights up as it's physically
   pressed; 88 keys are tested. F1–F15 and Fn are drawn greyed out but not
   tested: in the MKEYE's default mode the top row sends brightness, media
   and volume shortcuts that macOS handles itself, and Fn never reaches the
   browser. The report names every key that was never pressed ("Keypad 7",
   "Right Control"...) rather than just showing a percentage.
3. **Headset test** — plays a panned tone to each ear (Web Audio API) for
   the advisor to confirm, shows a live microphone level meter
   (`getUserMedia` + an audio analyser), and **requires** the advisor to
   record themselves counting from 1 to 10. The recording is saved on the
   server, tagged with the employee's name, CIM number, and session ID,
   and is downloadable later from **Peripheral Test Results** in the IT Workspace — the test
   cannot be completed without a recording.
4. **Webcam test** — live camera preview with snapshot capture. The
   advisor **cannot continue** unless they either capture a
   snapshot or provide a written explanation for why one couldn't be
   taken (e.g. "camera hardware failed to initialize") — enforced both in
   the browser and on the server, so this can't be bypassed.
5. **Network test** — runs in the browser (Terminal is restricted on
   advisor Macs) against Cloudflare's public speed-test servers
   (`speed.cloudflare.com`), measuring the same metrics as macOS's
   `networkQuality`. The section **fails** if any minimum is missed:

   | Metric | Minimum |
   |---|---|
   | Downlink capacity | 20 Mbps |
   | Uplink capacity | 5 Mbps |
   | Idle latency | 50 ms or less |
   | Responsiveness | Medium or better (Low < 200, Medium 200–999, High 1000+ RPM) |

   Jitter and latency under load are also recorded. Thresholds live in
   `NETWORK_THRESHOLDS` in `pdf_report.py`. If the test can't run, the
   advisor must explain why (section becomes `PARTIAL`).

   Best-effort findings are shown as **warnings that never fail the
   report**: the advisor answers how the Mac is connected (directly to the
   ISP modem, router, Wi-Fi extender, mesh, cellular gateway — a web page
   can't see the local network, so this is advisor-reported); the server
   looks up who owns the Mac's public IP (Team Cymru whois, no API key,
   `network_lookup.py`) to flag cellular carriers, satellite, iCloud
   Private Relay–style relays, and data-centre/VPN/security providers;
   and `1.1.1.1/cdn-cgi/trace` flags Cloudflare WARP. The server needs
   outbound access to `whois.cymru.com:43` for the provider lookup; if
   it's blocked, the report just shows the provider as unknown.

After the network step, a **PDF report is generated automatically** and the
result (`PASS` / `PARTIAL` / `FAIL` per section and overall) is saved.
Advisors see their result on screen but do **not** get the PDF — only
IT can retrieve it, from **Peripheral Test Results**.

### PDF report contents
- Employee name, CIM number, session ID
- **Test Started** (the moment "Start Test" was clicked) and **Report
  Generated** timestamps, tracked separately
- Network connection type (Wi-Fi/Ethernet) and the advisor's client IP
  address
- Overall PASS/PARTIAL/FAIL banner
- A detailed, per-section breakdown (buttons detected, keys tested,
  audio/mic confirmation, webcam snapshot embedded inline, or the
  advisor's explanation if one wasn't captured, network speeds against
  the minimums, internet provider, and connection/VPN warnings)

### IT Workspace
Accessible via **IT Workspace** in the nav (`/it`). Each IT person logs in
with their own username and password; the advisors' pages (Home,
Onboarding Tests, Advisor Assistant) stay open and never ask for a login.

| Tile | What it does |
|---|---|
| **IT Assistant** | Two sections: **Chat**, solutions to issues answered from the IT knowledge base, and **SNOW DB**, the tickets of the retired ticketing system |
| **Manage IT Knowledge** | Upload the PDF or Markdown documents the IT Assistant uses |
| **Peripheral Test Results** | Every test session, searchable by name or CIM number, with its status, network type, PDF report and voice recording. A session can be **permanently deleted** (PDF, snapshot and recording go with it). |
| **Manage Advisors Knowledge** | Upload and update the PDF guides the Advisor Assistant answers from |
| **Automations** | Maestro, the Alternative Tracker and the Mac Lock Code (see below) |
| **Ping Monitor** | Live network status, outages, latency charts and CSV exports |
| **Apps Version Control** | The apps managed in Jamf: deployed versions, testing and change history |
| **IT Users** | Who can open the IT Workspace |

- **IT Users** (`/it/users`, `users.py`) — any IT user can add, edit,
  disable, remove accounts and reset passwords. Every account needs an email
  address: a reset (or a new account without a typed password) emails a
  temporary password there (`mailer.py`, using the SMTP account in
  `data/ping/config.json`, the same one Ping Monitor sends from). If the email
  can't be sent the password is shown once on screen instead. The person must
  choose their own password at their next login. Disabling, resetting or removing an account logs it out
  everywhere at once. Nobody can disable or remove their own account.
  10 failed logins in a row lock the account for 15 minutes (a reset unlocks).
- **Forgot your password?** (`/it/forgot-password`, `password_reset.py`, linked
  from the login) — type your username or email, then the 6-digit code emailed
  to the account's address, then a new password. A code works once, for 10
  minutes and 5 tries, only in the browser that asked for it; at most 5 codes
  an hour and 10 a day per account. The pages never say whether an account
  exists; codes sent and email failures show in the IT Users activity list.
- **First start:** while no account exists, `ADMIN_PASSWORD` opens the IT
  Workspace once to create the first account; it stops working after that.
- **Locked out?** On the server:
  `venv/bin/flask --app app users reset-password <username>` (or
  `users create <username> "<Full Name>" --email <address>`, `users list`).

### Advisor Assistant
The **Advisor Assistant** page (`/tutorials`) opens with the assistant,
which answers advisors' questions using **only** the uploaded PDF guides,
citing the guide and section each answer used with a link to the PDF. The
guides themselves are below it, with thumbnails for download. Originally adapted
from the [Chatbot_onboarding](https://github.com/juandpg1205/Chatbot_onboarding)
proof of concept.

- **How it answers:** the question is embedded, the closest 1-4 chunks
  (~1,500 tokens at most) are given to the local model (default
  `qwen3.5:2b` on Ollama), and the answer is streamed as it is written.
  The last 2 turns are kept for follow-ups. On this CPU the first words
  appear in ~15-30 s.
- **Guardrails** (OWASP Top 10 for LLM Applications): answers only from the
  excerpts; questions far from every guide are refused without calling the
  model, and short follow-ups are also checked on their own, so an off-topic
  one can't ride on the previous question; other topics get one fixed
  sentence, without links to guides; refuses prompt-injection attempts; renders
  answers as plain text; English only; caps usage (500 characters per
  question, 10 questions per minute per person and 100 per internet
  connection, 600 output tokens, 2 answers at a time).
- **Waiting line:** when both answer slots are taken, the next people see
  their place in line and an estimated wait, and are answered in order.
  Up to 20 can wait (about 13 minutes); after that they are asked to try
  later. Both assistants share the line. The page checks in every 2-10
  seconds, so waiting doesn't tie up the server; closing the page gives up
  the place.
- **Ready-made answers** (*Manage Advisors Knowledge > Ready-made answers*,
  `ready_answers.py`): common questions with an answer written by IT, shown
  as buttons and answered at once without the model or the line. A typed
  question gets one only if its meaningful words are the same as the saved
  question's or one of its "other ways to ask". When the linked guide's PDF
  is replaced or deleted, the answer is hidden until IT reviews it.
- **Privacy:** questions and guides never leave the server.

**Knowledge base** (managed in **Manage Advisors Knowledge**): every
uploaded PDF (100 MB max) is also converted to Markdown (`pymupdf4llm`, no
OCR), split by headings into chunks of ~120-200 words, embedded with
`EMBED_MODEL` on the local Ollama server and stored in `data/kb.db`
(SQLite + `sqlite-vec`). The PDF itself is stored and downloaded as is;
thumbnails come from its first page via `pdftoppm` (best-effort).

- **Background job:** the upload returns at once; a short-lived
  `python -m kb worker` process (one at a time, file lock) does the work.
  The **Assistant** column shows Pending → Processing → Indexed (or
  Failed / Needs OCR, hover for the reason, with a Retry button).
- **Duplicates:** a PDF identical to one already uploaded is skipped.
- **Replace:** uploads a new version of a guide, keeping its download link;
  its Markdown and chunks are rebuilt.
- **Delete:** removes the PDF, its Markdown, chunks and vectors together.
- **Markdown editor:** *Markdown* on each row shows the text the assistant
  reads and its chunks; edit and save to re-index (kept until the PDF is
  replaced or re-converted). For a scanned PDF you can paste its text here.
- **CLI** (from the app folder, with the app's environment loaded):
  `venv/bin/python -m kb reindex-all` (`--only-missing`, `--force`) and
  `venv/bin/python -m kb status`. Worker log: `data/kb/worker.log`.

### IT Assistant
A page with two sections (`/it/assistant`), also listed under IT Assistant in
the top menu.

#### Chat
The IT department's own assistant (`/it/chat`, `it_knowledge.py`), with a
separate knowledge base: documents uploaded in **Manage IT Knowledge**
(`/it/knowledge`, PDF or Markdown up to 1 MB) live in `uploads/it_docs/` and
`data/kb_it.db` and are never seen by the Advisor Assistant. PDFs are
converted in the background like the guides; Markdown files are used as
they are; either can be corrected in the Markdown editor. Answers follow
the T3 support rules (least destructive fix first, never passwords or lock
codes, article IDs quoted). It shares the Advisor Assistant's guardrails and
waiting line. Markdown sources are cited without a download link in both
assistants.

#### SNOW DB
The tickets of the retired ticketing system (`/it/snow-db`, `snow_db.py` for
the pages, `snow_store.py` for reading and searching), loaded from its CSV
exports.

**Search** by any combination of these; tickets are listed only after a search:

| Field | How it matches |
|---|---|
| **Ticket number** | All of it or any part (`12345` finds `INC0012345`), ignoring case. An exact match comes first. |
| **Advisor's name** | Whole words or the start of them, in any order, ignoring case and accents. A ticket whose advisor isn't known is found if the name is in its text. |
| **CIM number** | The full number (leading zeros don't matter). Tickets that only mention it in their text come after the ones that have it as their CIM. |
| **Issue** | The whole ticket: description, notes, every other column and the ticket number. |

The results show the ticket number, date opened, advisor, CIM, issue,
technician (assigned to) and status. Opening a ticket shows every column that
has a value.

**Upload and import** (at the bottom of the same page):

- One or more `.csv` files, or a `.zip` with CSVs inside, up to 100 MB per
  upload (2 GB unzipped). Comma, semicolon, tab or `|` separated; UTF-8,
  UTF-16 or Windows encoding.
- Every column is imported. The ones to search and list by are recognized by
  their header (`ROLES` and `TECHNICIAN` in `snow_store.py`), and the result
  page says which were used.
- The import runs in the background, one at a time, and saves all of the
  upload or nothing. If a restart interrupts it, upload the file again.
- A ticket already saved (same number) is updated. Rows of one upload that
  share a number but differ are all kept; exact repeats are skipped.
- **No column with the advisor's name?** It is taken from `sys_created_by`
  (`anna.smith` → Anna Smith), unless that is the technician the ticket is
  assigned to; then from other tickets with the same CIM. If someone else
  opened the ticket for the advisor the name can be wrong, so include the
  caller's name in the export when possible.
- Uploads are listed with who made them, and each can be deleted together
  with its tickets.

### Automations
Routine IT work done by the app (`/automations`, `automations/`): two tools
that build onboarding paperwork from the files IT already has, and the weekly
Mac lock code. Maestro and the Alternative Tracker keep every run (its input
files and output) under `data/automations/`, with download links and a Delete
button: the files hold personal data and passwords, so delete runs once
they are no longer needed. Columns are found by their header text, so
extra or moved columns don't matter. Plain, deterministic code (no AI): the
same inputs always give the same file.

**Maestro** (`/automations/maestro`, `automations/maestro.py`):
Training Roster (Excel only) + Credentials Roster (Excel or CSV) → the
**Onboarding file** (`.xlsx`) plus a ZIP with one CSV per class sheet.

- Everyone on the Training Roster is included (any Status), matched to the
  Credentials Roster on CIM for their O365 email; people only on the
  Credentials Roster are left out. Dashes in names become spaces.
- **Master** sheet grouped by trainer (A-Z), CIM ascending; then per
  trainer, class sheets of up to 10 people named "*Trainer* 1 of 5", ...
- **Colour marks** on a person's Trainer, CIM, First Name or Last Name cell
  (fill or font, or the whole row), shown as lists on the result page when
  the generation finishes:

  | Colour | Meaning | What happens |
  |---|---|---|
  | Red | Remove | Left out of the Onboarding file |
  | Blue | Rewave | Kept; alert: check whether their Maestro account already exists |
  | Green | Rehire | Kept; same alert as rewaves |
  | Yellow | Under 21 | Kept; alert: send their equipment without a signature requirement |
  | Any other colour | — | Kept; listed for checking |

  A `.csv` has no colours, so the Training Roster is only accepted as
  **.xlsx** or **.xls**.

**Alternative Tracker** (`/automations/tracker`, `automations/tracker.py`):
Wave Tracker + Shipping Sheet + Credentials Roster (Excel or CSV) → the
**Alternative Tracker** (`.xlsx`).

- One row per person on the Shipping Sheet (every row with a CIM), with or
  without a Kit #.
- Kit and serial come from the Wave Tracker, matched on the kit number
  (`Bar Code Split` / `Bar Code S/N`; several "Shipped" blocks side by side
  are all read). Name and personal email come from the Shipping Sheet;
  AD username/password and O365 email/password from the Credentials
  Roster, matched on CIM (`NT` / `NT password` headers are accepted).
- Columns: *Kit | S/N*, S/N, Kit, CIM, Name, Personal Email, ADusername,
  AD Password, O365 email, O365 Password. Sorted by Name A-Z, Arial 10, grey header row,
  values rather than formulas.
- A **Check** line lists people without a Kit #, kits missing from the
  Wave Tracker, people missing from the Credentials Roster, kits given to
  two people and duplicate CIMs.

**Mac Lock Code** (`/automations/lock-code`, `automations/lock_codes.py`):
a new random 6-digit code every Monday, emailed to the IT Users selected on
the page. IT types it as the passcode when locking a Mac in Jamf; the app does
not connect to Jamf.

- Time, time zone and on/off are set on the page. Turning it on mid-week
  starts with the next Monday; **Create a new code** makes one at once.
- Codes never repeat and are never deleted: a Mac stays locked with the code
  it was locked with. They are plain text in `data/tests.db` and in the emails.
- `sds-lock-code.timer` checks every 10 minutes: it catches up if the server
  was off on Monday and retries failed emails (6 tries). Disabled or removed
  accounts stop receiving it.

### Ping Monitor
Network monitoring merged in from the former Ping Monitor app (`pingmon/`).
The engine (`pingmon/monitor.py`, its own systemd service) pings the
targets in `data/ping/config.json` around the clock, sends email/Telegram
alerts and a daily summary, and keeps the history in
`data/ping/ping_history.db`; live status is a RAM file. The dashboard
(`/it/ping`, read-only) shows live status, outages, latency charts and CSV
exports. `pingmon/config.example.json` is the template for the config file
(which holds SMTP secrets and is never committed).

### Apps Version Control
The catalog of apps managed in Jamf and their versions (`/it/apps`,
`mac_apps.py`; entered by hand, no Jamf API connection).

- **Statuses:** Testing → Approved → Deployed, plus On hold and Deprecated.
  An app has at most one Deployed version: the one with the latest
  deployed date stays Deployed and the previous one becomes Deprecated with
  its "replaced on" date, which builds each app's update history.
  **Deployed by** is required whenever a version is Deployed or gets a
  deployed date.
- **Timelines:** each app's updates on one date axis with a dot and label
  per deployment (`/it/apps/<id>/timeline`), and a **Release history** of
  every deployment by year (`/it/apps/releases`).
- **Icons:** optional; any common image format or a macOS `.icns` is
  trimmed and fitted to a 256×256 transparent PNG (`mac_app_icons.py`).
- **Category:** a drop-down of presets and categories in use, with "Other"
  for a new one.
- **Import / Export:** Excel import with a preview before anything changes
  (`mac_apps_import.py`; blank cells never erase data), CSV export, and an
  activity log of every change.

### Appearance
A dark, minimalist theme using the system font stack, with a muted
brass/gold accent rather than a generic bright one. The same logo appears
in the top bar and on Home (`static/img/logo.svg`); a simplified version
(`favicon.svg`) is the browser-tab icon. The signed-in IT user's name is
shown at the right of the top bar.

---

## Tech Stack

- **Backend:** Python, Flask, Gunicorn
- **Database:** SQLite (no separate database server)
- **PDF generation:** ReportLab
- **PDF thumbnails:** `pdftoppm` (poppler-utils)
- **Assistants:** local RAG - Ollama (`openai` client for chat, `httpx` for
  embeddings), SQLite + `sqlite-vec`, `pymupdf4llm`
- **Spreadsheets (Automations, imports):** `openpyxl`, `xlrd` (`.xls`)
- **Ticket search (SNOW DB):** SQLite FTS5 full-text index
- **Images (app icons):** Pillow
- **Frontend:** Server-rendered Jinja2 templates, vanilla JavaScript (no
  framework, no build step), native browser APIs (`getUserMedia`,
  `MediaRecorder`, Web Audio API, Canvas)
- **Containerization:** Docker (Python 3.12-slim base image), optional

---

## Project Structure

```
app.py                  Flask routes: home, tests, Peripheral Test Results, guides, IT Workspace
auth.py, csrf.py        IT login helpers, CSRF tokens
password_reset.py       Forgot your password: emailed 6-digit code
users.py, mailer.py     IT user accounts; password emails (SMTP from data/ping/config.json)
database.py             SQLite persistence (test sessions + guides)
pdf_report.py           Builds the PDF report and computes pass/fail
network_lookup.py       Public-IP owner lookup for the network test (cellular/VPN flags)
chatbot.py              Both assistants: retrieval, prompt, streamed answers (ADVISOR / IT profiles)
ready_answers.py        Ready-made answers of the Advisor Assistant
it_knowledge.py         IT Assistant page, its Chat, and Manage IT Knowledge
snow_db.py              SNOW DB: search, ticket pages, uploads and background import
snow_store.py           SNOW DB: reads the CSV exports, stores and searches the tickets (data/snow.db)
ai/llm.py               LLM client: chat() + embed() on the local Ollama
kb/                     Knowledge bases: PDF -> Markdown -> chunks -> vectors (data/kb.db, data/kb_it.db)
automations/            Automations: maestro.py (Onboarding file), tracker.py (Alternative Tracker),
                         workbook.py (reads Excel/CSV), lock_codes.py + lock_code_job.py (Mac Lock Code)
pingmon/                Ping Monitor: monitor.py (engine service), web.py (dashboard)
mac_apps.py             Apps Version Control (+ mac_apps_import.py, mac_app_icons.py)
templates/              Jinja2 HTML pages
static/css, static/js   Styling and per-test device logic
tests/                  pytest suite
reports/                Generated PDFs, webcam snapshots, voice recordings
data/                   SQLite databases, Automations runs, Ping Monitor config/history (runtime)
uploads/tutorials/      Uploaded PDF guides + thumbnails
uploads/it_docs/        Uploaded IT documents

Dockerfile               Production image (Python 3.12-slim + poppler-utils)
.dockerignore
docker-compose.yml        App + Caddy (reverse proxy/HTTPS)
Caddyfile                 Reverse proxy config for the docker-compose path
.env.example              Template for the environment variables
.github/workflows/        GitHub Actions - builds & publishes a Docker image to GHCR
                           (used by the docker-compose path; not required by Dokploy,
                           which builds directly from the Dockerfile in this repo)

deploy/                   Bare-metal deployment files (systemd units incl. the Ping
                           Monitor service and lock code timer, Nginx config) - see Option C below
docs/                     Design notes (e.g. the move to Ollama)
```

All three deployment paths (Dokploy, Docker Compose, bare-metal) live
side by side in this repo. Pick the one matching how you're actually
hosting it — see below.

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `ADMIN_PASSWORD` | Yes | First-time setup only: opens the IT Workspace while no IT user account exists, to create the first one. Without it, the app falls back to an insecure default (`changeme`) and logs a warning — never leave this unset in production. |
| `LLM_BASE_URL` | No | Ollama's OpenAI-compatible endpoint (default `http://127.0.0.1:11434/v1`). |
| `LLM_MODEL` | No | Ollama chat model (default `qwen3.5:2b`). |
| `EMBED_MODEL` | No | Ollama embedding model (default `qwen3-embedding:0.6b`). Changing it requires re-indexing. |
| `LLM_TIMEOUT` | No | Seconds to wait for the first/next token before giving up (default `150`). |
| `LLM_REASONING_EFFORT` | No | `none` (default) turns off Qwen "thinking", which is far too slow on CPU; `default` leaves it to the model. |
| `LLM_MAX_TOKENS`, `LLM_TEMPERATURE`, `EMBED_TIMEOUT` | No | Answer length cap (default `600`), temperature (default `0.2`), embedding timeout in seconds (default `120`). |
| `SESSION_COOKIE_SECURE` | No | `1` (default): the login cookie is only sent over HTTPS. Set `0` only to test over plain `http://`. |
| `APP_DB_PATH`, `KB_DATA_DIR`, `KB_TUTORIALS_DIR`, `KB_IT_DOCS_DIR`, `MAESTRO_RUNS_DIR`, `ALT_TRACKER_RUNS_DIR`, `MAC_APP_ICONS_DIR`, `PING_DATA_DIR`, `PING_STATUS_FILE`, `SNOW_DB_PATH`, `SNOW_UPLOADS_DIR` | No | Override where data is kept (defaults under `data/` and `uploads/`). Used by the tests and for test copies; leave unset in production. |

---

## Local Development

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python app.py
```

This starts a local dev server on `https://<your-ip>:5000` with a
self-signed certificate — browsers require HTTPS (or `localhost`) for
camera/microphone access, which is why the dev server enables TLS even
locally. You'll see a certificate warning the first time; click through it.

You'll also need poppler installed locally (`brew install poppler` on
macOS) for PDF tutorial thumbnail generation to work in development.

---

## Deployment

### Option A — Dokploy

[Dokploy](https://dokploy.com) is a self-hosted deployment platform
(installed on the VPS itself) that builds directly from this repo's
`Dockerfile` and manages its own reverse proxy + automatic HTTPS — no
separate Nginx/Caddy config or GHCR image needed for this path.

1. In Dokploy: **Create Project → Create Service → Application**.
2. **General tab:** Provider = GitHub, select this repo and the branch
   you push to (confirm it matches what you actually push to — this has
   been a real source of confusion, see note below). Enable **Auto
   Deploy** so every push triggers a rebuild automatically via webhook.
3. **Build:** Build Type = Dockerfile, path `./Dockerfile`, context `.`.
4. **Environment tab:** add `ADMIN_PASSWORD=<a-real-password>`.
5. **Volumes tab (critical):** Dokploy re-clones the repo fresh on every
   deploy, which would wipe anything bind-mounted from inside the repo
   checkout. Use Dokploy's **named Volumes** (not bind mounts) with these
   mount paths: `/app/data`, `/app/reports`, `/app/uploads`. Getting this
   wrong means the database and uploaded files vanish on the next deploy.
6. **Domains tab:** add your domain, Port `8000` (matches Gunicorn's port
   in the Dockerfile), enable HTTPS via Let's Encrypt.
7. Point your domain's DNS **A record** at the VPS's IP before deploying —
   Let's Encrypt can only issue a certificate once it can verify the
   domain resolves here.
8. Open the firewall: `sudo ufw allow OpenSSH && sudo ufw allow 80/tcp &&
   sudo ufw allow 443/tcp && sudo ufw enable`.
9. Click **Deploy**.

**From then on:** `git push` to the branch Dokploy is watching triggers an
automatic rebuild and redeploy — no manual steps on the server at all.

> **Branch note:** Dokploy's "Branch" field must exactly match the branch
> you actually push to. If they don't match (e.g. Dokploy watching `main`
> while you push to `master`, or vice versa), pushes silently never
> trigger a deploy. Check Dokploy's General tab if updates stop appearing.

### Option B — Docker Compose + Caddy

An alternative for a VPS without Dokploy, using the `docker-compose.yml`,
`Caddyfile`, and `.env` files directly:

1. Set up CI/CD: this repo's GitHub Actions workflow
   (`.github/workflows/docker-publish.yml`) builds a multi-arch image and
   pushes it to GHCR on every push to `main` and every `v*` tag. This repo's
   default branch is `master`: change `branches` in the workflow to match, or
   publish with tags.
2. On the VPS: install Docker (`curl -fsSL https://get.docker.com | sh`),
   create a folder with just `docker-compose.yml`, `Caddyfile` (with your
   real domain), and `.env` (copied from `.env.example` with a real
   password).
3. `docker login ghcr.io` (if the package is private), then:
   `docker compose pull && docker compose up -d`.
4. Point your domain's DNS at the VPS, open the firewall (same as
   Option A, step 8).

**Updating:** nothing updates by itself. Once GitHub has published the new
image, run `docker compose pull && docker compose up -d` again on the VPS.

### Option C — Bare-metal (systemd) — current production setup

Runs the Flask app directly from a git checkout via a Python virtualenv +
Gunicorn (`127.0.0.1:8000`, 8 workers so that a class of 200 can take the
tests at once), managed by systemd, next to:

- `ollama.service` — the local AI models (localhost only), needed by both
  assistants;
- `sds-ping-monitor.service` — the Ping Monitor engine
  (`venv/bin/python -m pingmon.monitor`, unit file in `deploy/`). Restart it
  after deploying changes to `pingmon/`;
- `sds-lock-code.timer` — the weekly Mac Lock Code (unit files in `deploy/`).

Production is reached through a Cloudflare tunnel; `deploy/` also has the
original Nginx reverse proxy/TLS setup. See `deploy/README.md` for the
walkthrough. **Deploying an update:** fast-forward the checkout, then
`sudo systemctl restart onboarding-app.service` (back up `data/*.db` first
when the update changes the database). Restarting stops a running
knowledge base job, which is queued again at startup, and a running SNOW DB
import, which has to be uploaded again: check that neither is in progress
first.

---

## Database

SQLite, in `data/`:

- **`tests.db`** — `sessions` (one row per test session: employee info,
  timestamps, network type/IP, each test's results as JSON, the overall
  result and the PDF path), `resources` (uploaded guides), `it_docs` (IT
  documents), `ready_answers` (the Advisor Assistant's ready-made answers),
  `it_users` + `it_user_log` (IT accounts and their history),
  `it_password_resets` (emailed reset codes),
  `lock_code*` (Mac lock codes, who receives them and their emails),
  and Apps Version Control's `mac_apps`, `mac_app_versions`, `mac_app_log`.
- **`kb.db`**, **`kb_it.db`** — the two knowledge bases (documents, chunks,
  vectors).
- **`snow.db`** — SNOW DB: `tickets` (every CSV column as JSON, plus the
  searchable ones), their full-text index and `imports` (the uploads). Expect
  about 4-5 times the size of the CSVs.
- **`ping/ping_history.db`** — Ping Monitor samples and outages.
- **`chatbot_ratelimit.db`** — rate limits and the assistants' waiting line.

None of these are committed, and the app does not back them up.

Schema changes are applied automatically at startup via a lightweight
`ALTER TABLE` migration pattern — no manual migration steps are needed
when pulling in an update that adds a new column.

The databases use SQLite's WAL mode, and connections wait up to 15 s for
another writer, because several processes write at once (the Gunicorn
workers, the knowledge base worker, the Ping Monitor service).

---

## Security Notes

- Always set a real `ADMIN_PASSWORD` before deploying anywhere reachable
  by advisors or the internet; it only matters until the first IT account
  exists.
- Advisors never have access to download PDF reports or voice recordings
  directly — only IT, via Peripheral Test Results.
- An advisor's test pages are addressed by a random 24-character code
  (`/test/mouse/<code>`, `/result/<code>`), not the session number, so
  nobody can browse other advisors' sessions. Once a session is finished
  its results are locked: the report can't be changed afterwards.
- The test pages need no login, so their uploads are limited: a webcam
  snapshot must be a JPEG under 5 MB and a voice recording WebM/MP4/Ogg
  audio under 20 MB; redoing a test replaces its earlier file; media is
  refused when the disk has under 2 GB free; and one connection can start
  at most 500 tests an hour (a whole class can share one connection).
- After login, the app only returns to a page on the same site (`safe_next`).
- Every response forbids framing by other sites (`X-Frame-Options`,
  `frame-ancestors`), MIME sniffing and cross-site referrers.
- The IT Workspace uses per-person accounts (see IT Workspace above);
  everything in it, downloads included, needs the login.
- Every form and fetch() POST carries a per-session CSRF token (`csrf.py`);
  the session cookie is `HttpOnly`, `SameSite=Lax` and `Secure`.
- **Automations** inputs and outputs contain personal data and account
  passwords: they stay on the server (`data/automations/`, not committed)
  and each run can be deleted from its page.
- **SNOW DB** tickets can hold personal data, and passwords typed into notes:
  every IT account can search them. They stay on the server (`data/snow.db`,
  not committed); the uploaded CSVs are deleted once imported.
- **Mac lock codes** are readable by every IT account and are sent by email.
- Both assistants run on the local Ollama server: questions and documents
  are never sent to an outside AI service.
- `data/ping/config.json` holds the SMTP/Telegram secrets (mode 600, never
  committed).
