# Brain service — design (Phase 2)

The "brain" runs on the Steam Deck and turns one spoken sentence (already transcribed to Turkish text by the
iPhone) into a short spoken answer, or into a background coding job.

## Constraints
- Python 3.12 standard library only (no pip): `http.server`, `sqlite3`, `subprocess`, `json`, `secrets`,
  `unittest`. Runs inside the `ubuntu` distrobox on the Deck; must also run on the laptop for tests.
- Claude is called through the Claude Code CLI (`claude -p`), never the API (no API key, Pro plan).
  The command is configurable (`BRAIN_CLAUDE` env var, default `claude`) so tests use a fake script.
- Nothing secret in the repo. The token lives in `~/.config/voice-to-code/brain-token` (0600), created on first run.
- Answers are spoken aloud: short (1-4 sentences), Turkish, no Markdown, no lists, no code, no URLs.

## HTTP API (`brain/server.py`)
`ThreadingHTTPServer`, bind address from `BRAIN_BIND` (default `127.0.0.1:8787`; on the Deck the Tailscale IP).
All endpoints except `/health` need `Authorization: Bearer <token>` (or `X-Brain-Token: <token>`, or for POST a `"token"` field in the JSON body: iOS Shortcuts did not send our headers); compare with `secrets.compare_digest`.
Bad/missing token → 401. Body limit 64 KiB. JSON in/out, UTF-8.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/health` | – | `{"ok": true}` |
| POST | `/talk` | `{"text": str, "conversation_id": str?}` | `{"reply": str, "conversation_id": str, "kind": str, "job_id": int?}` |
| POST | `/call` | – | `{"ok": true, "reply": str}`: the server phones the user (`CALL_TARGET` only, the request cannot name a number); 409 during a call, 503 if `voice-call` is down |
| GET | `/jobs` | – | `{"jobs": [job...]}` (latest 20) |
| GET | `/jobs/<id>` | – | job |
| POST | `/jobs/<id>/approve` | – | marks a `ready` job `approved` (push + PR is done by the worker) |

## Routing (`brain/router.py`)
1. **Classify + answer in one call.** `claude -p <prompt> --output-format json --model sonnet
   --tools WebSearch,WebFetch --json-schema <schema> [--resume <session>]`, cwd = an empty state dir.
   System prompt (`--append-system-prompt`): `brain/prompts/router.md`. It contains the list of known projects
   (folder names under `BRAIN_PROJECTS`, default `~/Desktop/claude/projects`) and the speaking rules.
   Schema: `kind` ∈ {`chat`, `project_question`, `project_task`}, `reply` (spoken text), `project` (folder name or
   null), `task` (clear English instructions for the coding job, or null).
   Read `structured_output` from the CLI's JSON; on `is_error` or a missing field, answer
   "Bir sorun oldu, tekrar dener misin?" and log the raw output.
2. **project_question:** a second call in that project's folder, read-only:
   `--tools Read,Grep,Glob,Bash --allowedTools "Bash(git log:*)" "Bash(git status:*)" "Bash(git diff:*)"`,
   prompt `brain/prompts/project_question.md` + the user's question; plain text answer (`result`).
   Its reply replaces the router's reply.
3. **project_task:** insert a job (`queued`) and return the router's reply (e.g. "Tamam, başlıyorum…") plus `job_id`.
4. **Conversation memory:** `conversation_id` → router `session_id` in SQLite; next turn passes `--resume`.
   A conversation expires after 10 minutes without a turn (then a new one starts). Unknown/missing id → new id
   (`secrets.token_urlsafe(8)`).
- Timeouts: router 90 s, project question 180 s. Kill the subprocess on timeout and answer with a short apology.

## Job queue (`brain/db.py`, `brain/worker.py`)
SQLite at `BRAIN_STATE/brain.db` (default `~/.local/state/voice-to-code/`), WAL mode.
Tables: `conversations(id, session_id, updated_at)`, `jobs(id, created_at, updated_at, project, task, status,
branch, summary, log_path, error)`.
Status flow: `queued → running → ready` (committed locally, waiting for the user's OK) `→ approved → pushed`;
or `failed`. Never push without approval (public repos; the user approves every push).

Worker (separate process/service, one job at a time, polls every 0.4 s, `BRAIN_POLL`):
1. Wraps the whole job in `run-heavy` (waits while a game is running; lowest priority). Command from
   `BRAIN_RUN_HEAVY` (default `run-heavy`; empty = no wrapper, for tests).
2. Work happens **outside the synced folder**: `git clone <project path> BRAIN_WORK/<project>-<id>`
   (default `~/brain-work/`), then `git remote set-url origin <the project's own origin URL>`, branch
   `voice/<id>-<slug>`. The synced project folder is never modified (a branch switch there would also switch
   the laptop).
3. `claude -p <task + prompts/job.md> --output-format json --model sonnet --permission-mode acceptEdits
   --allowedTools <BRAIN_JOB_TOOLS>` in the clone (default: `Read Edit Write Grep Glob "Bash(git status:*)"
   "Bash(git diff:*)" "Bash(git log:*)" "Bash(npm test:*)" "Bash(npm run:*)" "Bash(python3 -m unittest:*)" "Bash(python3 -m pytest:*)"`;
   commits and pushes are done by the worker, not by Claude). Timeout 45 min. Log stdout/stderr to `log_path`.
4. If the clone has changes: `git add -A && git commit` (message from Claude's summary, English). Status `ready`,
   `summary` = a 1-2 sentence Turkish spoken summary (ask for it in `prompts/job.md`, JSON schema
   `{summary_tr, commit_message}`). No changes → `failed` with the reason.
4b. **Auto-approve** (`BRAIN_AUTO_APPROVE`, default on, user decision 2026-12-19): a finished job goes straight to
   `approved` unless the commit's added lines look like a secret (IPv4, email, API key/token, private key,
   password literal) or the clone has no remote; then it stays `ready` and the spoken summary says why.
   Voice: "onayla" approves the latest `ready` job, "son iş ne durumda" speaks the latest job (no Claude call).
5. `approved` jobs: `git push -u origin <branch>`; if `gh` is available, `gh pr create --fill`; status `pushed`.
6. Notifications: when a job ends, `worker.notify(job)` sends `notify <text>` to the voice-call socket. The Deck tells it in the call going on, or phones the user once; a missed or declined call is never retried, the reports wait and open the next call the user makes ("Seni aramıştım. …"). `BRAIN_CALL_ON_JOB=0` turns it off; `BRAIN_CALL_QUIET=23-8` would add quiet hours (off by default).

## System tasks (Deck outside the projects)
The router's fourth kind, `system_task`, is for changes on the Deck itself (settings, files, programs). It is not run
at once: the reply says what will be done and ends with "Onaylıyor musun?"; the task waits in `pending(conversation_id,
task, created_at)` for 3 minutes. A short "evet / onayla / tamam" in the same conversation (`talkflow.confirm`, no
Claude call) queues a job with `project = "(sistem)"`; "hayır / vazgeç" cancels; anything else drops it. The worker runs
it in the home folder (`BRAIN_SYSTEM_DIR`) with `--permission-mode bypassPermissions` and `prompts/system_task.md`,
no git; status `done` with a spoken summary. The "evet" request waits up to `BRAIN_SYSTEM_WAIT` (45 s) for the
worker: a finished task is answered with its summary and `kind: end` (the Shortcut stops); otherwise "arka planda devam
ediyorum". An empty `text` (the phone heard silence) also ends the conversation. No host root: host `sudo` needs a password, by the user's choice.

## Files
```
brain/
  DESIGN.md  server.py  router.py  db.py  worker.py  claude_cli.py  config.py
  prompts/router.md  prompts/project_question.md  prompts/job.md
  systemd/brain.service  systemd/brain-worker.service   (run via `distrobox enter ubuntu -- python3 ...`)
  systemd/voice-container.service   (starts the container once, before the services that run in it)
  tests/fake_claude.py  tests/test_*.py
```
`claude_cli.py` is the only module that runs `claude`: builds argv, runs with timeout, parses JSON.

## Tests (`python3 brain/tests/run_parallel.py`: one process per test class; `python3 -m unittest discover brain/tests` runs them one by one)
`fake_claude.py` reads env `FAKE_CLAUDE_REPLY` (a JSON file) and echoes CLI-style JSON; it records its argv to a
file so tests can assert flags (`--resume`, `--tools`, read-only tools for questions). Cover: auth (401/200),
chat path, project_question path, project_task creates a job, conversation resume + 10-minute expiry,
worker happy path on a temp git repo (clone, branch, commit, `ready`, original repo untouched), approve → push to
a temp bare remote, timeout handling, bad JSON from claude.

## Phone calls (Phase 5, `brain/call.py`, `brain/voice.py`)
Runs in the `ubuntu` distrobox with the TTS venv's Python (EMA Lightning + pjsua2 2.18 built from source).
- SIP: pjsua2, TCP to `sip.linphone.org`, SRTP mandatory (Linphone answers 488 otherwise), null sound device,
  codecs opus (16 kHz mono) > G.722 > PCMU. Password read from `~/.config/voice-to-code/sip-pass`, never logged.
- Audio: one `AudioMediaPort` (16 kHz, mono, 20 ms) on the conference bridge; caller frames → queue,
  `Playback` buffer → caller.
- Turn: energy VAD (`EndpointDetector`, 700 ms quiet ends an utterance) → whisper.cpp server
  (`whisper-server.service`, 127.0.0.1:8178, large-v3-turbo q5_0, `-ac 768`, project-word prompt) →
  `fix_transcript` → `router.handle_talk` (same path as POST /talk) → `pronounce.for_speech` → EMA stream →
  `Playback`. A short varied filler ("Bir bakayım." etc.) if the answer takes over 0.8 s (`CALL_FILLER_MS`). While the Deck speaks a stricter detector (CALL_BARGE_*) listens; sustained speech cuts the reply (barge-in) and becomes the next turn; a short "dur/sus/tamam" after a cut just means "listen". Incoming levels while speaking are logged to tune echo.
- Approval: while the Deck asks "Onaylıyor musun?" a more sensitive detector (`CALL_ANSWER_LEVEL`, 150) also listens,
  because a normal "onaylıyorum" said over the question can stay below the barge-in level. What it hears counts only if
  it is a clear yes or no (`talkflow.confirm`); the Deck's own question never is, so echo cannot approve anything.
  The call ends on the brain's `end` reply, or after 90 s without speech.
- `call.py serve` (`voice-call.service`): stays registered, answers calls from `CALL_ALLOW` only, dials on
  `call.py dial` or `POST /call` (Unix socket `$XDG_RUNTIME_DIR/voice-call.sock`, 0600; client: `callctl.py`). `call.py once`: one outgoing call.
- Tests: `tests/test_call.py` (VAD, helpers, conversation flow with fake STT/brain/TTS).

## Laptop tasks

`laptop_task` works like a system task (spoken "evet" first, same 45 s wait), but the worker runs it on the laptop:
it opens SSH over Tailscale with a key used only for this (`~/.config/voice-to-code/laptop_key`; the target
`user@host` is in `laptop-target` next to it, both outside the repo) and sends the task on stdin. On the laptop,
`laptop/install.sh` sets up openssh-server (key login only, SSH open only on `tailscale0`) and pins the Deck's key
to a forced command (`restrict,from=<deck>,command=voice-to-code-laptop-task`), a copy of `laptop/run-task.sh`
kept outside the synced folder. That script starts the laptop's own `claude` (its login and rules) with
`laptop/laptop_task.md`. If SSH cannot connect (exit 255) the job is answered "the laptop is off or offline".
