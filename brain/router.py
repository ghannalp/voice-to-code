"""Turns one transcribed sentence into a spoken reply (and maybe a queued coding job)."""
import json
import logging
import time

import claude_cli
import config
import db
import talkflow
import usage

log = logging.getLogger("brain.router")

ERROR_REPLY = "Bir sorun oldu, tekrar dener misin?"
TIMEOUT_REPLY = "Üzgünüm, bu biraz uzun sürdü, tekrar dener misin?"
UNKNOWN_PROJECT_REPLY = "Hangi projeyi kastettiğini anlayamadım, adını tekrar söyler misin?"
CONFIRM_QUESTION = "Onaylıyor musun?"
SYSTEM_START_REPLY = "Biraz uzun sürecek, arka planda devam ediyorum."
SYSTEM_FAILED_REPLY = "Bu işi yapamadım, ayrıntısı bilgisayardaki kayıtta."
SYSTEM_CANCEL_REPLY = "Tamam, yapmıyorum."
KINDS = ("chat", "project_question", "project_task", "system_task", "laptop_task")
NO_LAPTOP_REPLY = "Bilgisayara bağlanma ayarı yapılmamış, bunu şu an yapamıyorum."

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "reply": {"type": "string"},
        "project": {"type": ["string", "null"]},
        "task": {"type": ["string", "null"]},
    },
    "required": ["kind", "reply", "project", "task"],
}


def list_projects():
    root = config.projects_dir()
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))


def project_path(name):
    """Return the project's directory, or None if the name is not a known project folder."""
    if not name or name not in list_projects():
        return None
    return config.projects_dir() / name


def _system_prompt():
    projects = "\n".join(f"- {p}" for p in list_projects()) or "(none)"
    return config.prompt("router.md").rstrip() + "\n\nKnown projects (folder names):\n" + projects + "\n"


def _neutral_dir():
    d = config.state_dir() / "empty"
    d.mkdir(exist_ok=True)
    return d


def _route(text, session_id):
    args = ["-p", text, "--output-format", "json", "--model", config.router_model(),
            "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch", "WebFetch",
            # skip MCP servers and skills: they only slow the start of every voice turn
            "--strict-mcp-config", "--disable-slash-commands", "--effort", config.router_effort(),
            "--append-system-prompt", _system_prompt(),
            "--json-schema", json.dumps(SCHEMA)]
    if session_id:
        args += ["--resume", session_id]
    return claude_cli.run(args, _neutral_dir(), config.router_timeout(), early=True)


def _ask_project(project_dir, text):
    args = ["-p", config.prompt("project_question.md").rstrip() + "\n\nQuestion: " + text,
            "--output-format", "json", "--model", "sonnet",
            "--tools", "Read,Grep,Glob,Bash",
            "--allowedTools", "Bash(git log:*)", "Bash(git status:*)", "Bash(git diff:*)"]
    data = claude_cli.run(args, project_dir, config.question_timeout(), early=True)
    res = data.get("result")
    if not isinstance(res, str) or not res.strip():
        raise claude_cli.ClaudeError("empty project answer")
    return res.strip()


def _answer_pending(text, conversation_id):
    """If a system task waits for "evet" in this conversation, settle it. Returns a reply dict or None."""
    conn = db.connect()
    try:
        pending = db.pop_pending(conn, conversation_id)
        if pending is None:
            return None
        target, task = pending
        yes = talkflow.confirm(text)
        if yes:
            jid = db.add_job(conn, target, task)
            return _wait_system_job(conn, jid, conversation_id)
        if yes is False:
            return {"reply": SYSTEM_CANCEL_REPLY, "conversation_id": conversation_id, "kind": "system_cancel"}
        return None  # something else: the task is dropped and the sentence is handled as a new request
    finally:
        conn.close()


def _wait_system_job(conn, jid, conversation_id):
    """Wait a little for the worker: a quick task is answered with its result and ends the conversation."""
    out = {"conversation_id": conversation_id, "job_id": jid}
    deadline = time.monotonic() + config.system_wait()
    while True:
        job = db.get_job(conn, jid)
        if job["status"] == "done":
            # done: say the result and stop listening (kind "end" is what makes the phone Shortcut stop)
            return {**out, "reply": job.get("summary") or "Tamam, yaptım.", "kind": "end", "action": "system_done",
                    "end": True}
        if job["status"] == "failed":
            return {**out, "reply": SYSTEM_FAILED_REPLY, "kind": "system_failed"}
        if time.monotonic() >= deadline:
            return {**out, "reply": SYSTEM_START_REPLY, "kind": "system_start"}
        time.sleep(0.2)


def handle_talk(text, conversation_id=None):
    """Returns a dict: reply, conversation_id, kind, end, optional job_id."""
    if not text.strip():  # the phone heard nothing: the user has nothing more to say
        return {"reply": talkflow.END_REPLY, "conversation_id": conversation_id, "kind": "end", "end": True}
    out = _answer_pending(text, conversation_id)
    if out and out.get("end"):
        return out
    if out is None:
        quick = talkflow.classify(text)
        if quick == "end":
            return {"reply": talkflow.END_REPLY, "conversation_id": conversation_id, "kind": "end", "end": True}
        if quick == "yes":
            return {"reply": talkflow.GO_ON_REPLY, "conversation_id": conversation_id, "kind": "go_on",
                    "end": False}
        if quick == "usage":
            out = {"reply": usage.reply(), "conversation_id": conversation_id, "kind": "usage"}
        elif quick in ("approve", "jobs"):
            out = {"reply": _approve_latest() if quick == "approve" else _job_status(),
                   "conversation_id": conversation_id, "kind": quick}
        else:
            out = _handle(text, conversation_id)
    out["end"] = False
    f = config.followup()
    if f and out["kind"] != "error" and not out["reply"].rstrip().endswith("?"):
        out["reply"] = out["reply"].rstrip() + " " + f
    return out


_STATUS_TR = {"queued": "sırada bekliyor", "running": "şu an çalışıyor", "ready": "onayını bekliyor",
              "approved": "GitHub'a gönderiliyor", "pushed": "bitti ve GitHub'a gönderildi",
              "failed": "başarısız oldu", "done": "bitti"}


def _job_status():
    conn = db.connect()
    try:
        jobs = db.list_jobs(conn, limit=1)
    finally:
        conn.close()
    if not jobs:
        return "Henüz hiç kod işi yok."
    j = jobs[0]
    where = {config.SYSTEM_PROJECT: "Steam Deck'te", config.LAPTOP_PROJECT: "bilgisayarda"}.get(
        j["project"], f"{j['project']} projesinde")
    out = f"Son iş, {where}, {_STATUS_TR.get(j['status'], j['status'])}."
    if j["status"] in ("ready", "approved", "pushed", "done") and j.get("summary"):
        out += " " + j["summary"]
    if j["status"] == "failed":
        out += " Ayrıntısı bilgisayardaki kayıtta."
    return out


def _approve_latest():
    conn = db.connect()
    try:
        ready = [j for j in db.list_jobs(conn) if j["status"] == "ready"]
        if not ready:
            return "Onay bekleyen bir iş yok."
        j = ready[0]
        db.approve_job(conn, j["id"])
    finally:
        conn.close()
    return f"Tamam, {j['project']} projesindeki işi GitHub'a gönderiyorum."


def _handle(text, conversation_id):
    conn = db.connect()
    try:
        cid, session_id = db.get_conversation(conn, conversation_id)
        out = {"reply": ERROR_REPLY, "conversation_id": cid, "kind": "error"}
        try:
            data = _route(text, session_id)
            s = claude_cli.structured(data)
            if not s or s.get("kind") not in KINDS \
                    or not isinstance(s.get("reply"), str):
                raise claude_cli.ClaudeError(f"missing fields in router output: {str(data)[:300]!r}")
            kind, reply = s["kind"], s["reply"].strip()
            out.update(kind=kind, reply=reply)
            if data.get("session_id"):
                db.save_conversation(conn, cid, data["session_id"])
            if kind == "project_question":
                pdir = project_path(s.get("project"))
                if pdir is None:
                    out["reply"] = UNKNOWN_PROJECT_REPLY
                else:
                    try:
                        out["reply"] = _ask_project(pdir, text)
                    except claude_cli.ClaudeTimeout:
                        out["reply"] = TIMEOUT_REPLY
                    except claude_cli.ClaudeError as e:
                        log.error("project question failed: %s", e)
                        out["reply"] = ERROR_REPLY
            elif kind == "project_task":
                pdir = project_path(s.get("project"))
                task = (s.get("task") or "").strip()
                if pdir is None or not task:
                    out["reply"] = UNKNOWN_PROJECT_REPLY
                else:
                    out["job_id"] = db.add_job(conn, pdir.name, task)
            elif kind in ("system_task", "laptop_task"):
                task = (s.get("task") or "").strip()
                if not task:
                    out["reply"] = ERROR_REPLY
                elif kind == "laptop_task" and config.laptop_cmd() is None:
                    out["reply"] = NO_LAPTOP_REPLY
                else:
                    target = config.LAPTOP_PROJECT if kind == "laptop_task" else config.SYSTEM_PROJECT
                    db.set_pending(conn, cid, task, target=target)
                    out["confirm"] = True  # the call listens for a yes/no even while the question is spoken
                    out["reply"] = reply.rstrip() + " " + CONFIRM_QUESTION
        except claude_cli.ClaudeTimeout as e:
            log.error("router timeout: %s", e)
            out["reply"] = TIMEOUT_REPLY
        except claude_cli.ClaudeError as e:
            log.error("router failed: %s", e)
        return out
    finally:
        conn.close()
