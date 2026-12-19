#!/usr/bin/env python3
"""Job worker: runs queued coding jobs in a throwaway clone, pushes approved ones (see DESIGN.md)."""
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import claude_cli  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import router  # noqa: E402

log = logging.getLogger("brain.worker")

JOB_SCHEMA = (
    '{"type":"object","properties":{"summary_tr":{"type":"string"},"commit_message":{"type":"string"}},'
    '"required":["summary_tr","commit_message"]}'
)


def notify(job):
    """Hook for phone call / Pushover (Phases 4-5). For now it only logs."""
    log.info("notify: job %s is %s", job["id"], job["status"])


def git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()[:300]}")
    return r


def slugify(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30].strip("-")
    return s or "job"


def clone_dir(job):
    return config.work_dir() / f"{job['project']}-{job['id']}"


def run_job(conn, job):
    jid = job["id"]
    src = router.project_path(job["project"])
    if src is None:
        raise RuntimeError(f"unknown project {job['project']!r}")
    dest = clone_dir(job)
    if dest.exists():
        shutil.rmtree(dest)
    log_path = config.state_dir() / "logs" / f"job-{jid}.log"
    log_path.parent.mkdir(exist_ok=True)
    db.update_job(conn, jid, log_path=str(log_path))

    origin = git(src, "remote", "get-url", "origin", check=False)
    git(config.work_dir(), "clone", "--quiet", str(src), str(dest))
    if origin.returncode == 0 and origin.stdout.strip():
        git(dest, "remote", "set-url", "origin", origin.stdout.strip())
    else:
        git(dest, "remote", "remove", "origin", check=False)
    branch = f"voice/{jid}-{slugify(job['task'])}"
    git(dest, "checkout", "-q", "-b", branch)
    db.update_job(conn, jid, branch=branch)
    if not git(dest, "config", "user.name", check=False).stdout.strip():
        git(dest, "config", "user.name", "Voice To Code Brain")
        git(dest, "config", "user.email", "brain@localhost")

    args = ["-p", job["task"].rstrip() + "\n\n" + config.prompt("job.md"),
            "--output-format", "json", "--model", "sonnet", "--permission-mode", "acceptEdits",
            "--json-schema", JOB_SCHEMA, "--allowedTools", *config.job_tools()]
    data = claude_cli.run(args, dest, config.job_timeout(), prefix=config.run_heavy(), log_path=log_path)
    s = claude_cli.structured(data) or {}
    summary = (s.get("summary_tr") or "").strip() or "İş tamamlandı, değişiklikler hazır."
    msg = (s.get("commit_message") or "").strip() or f"Voice job {jid}: {job['task'][:60]}"

    if not git(dest, "status", "--porcelain").stdout.strip():
        raise RuntimeError("Claude made no changes")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", msg)
    db.update_job(conn, jid, status="ready", summary=summary)


def push_job(conn, job):
    jid = job["id"]
    dest = clone_dir(job)
    if not dest.is_dir():
        raise RuntimeError("clone is gone")
    git(dest, "push", "-q", "-u", "origin", job["branch"])
    if shutil.which("gh"):
        r = subprocess.run(["gh", "pr", "create", "--fill"], cwd=str(dest), capture_output=True,
                           text=True, encoding="utf-8")
        log.info("gh pr create: rc=%s %s", r.returncode, (r.stdout + r.stderr).strip()[:200])
    db.update_job(conn, jid, status="pushed")


def process_one(conn):
    """Handle one approved job, else one queued job. Returns True if something was done."""
    job = db.next_job(conn, "approved")
    if job:
        action = push_job
    else:
        job = db.next_job(conn, "queued")
        if not job:
            return False
        action = run_job
        db.update_job(conn, job["id"], status="running")
    try:
        action(conn, job)
    except claude_cli.ClaudeTimeout as e:
        db.update_job(conn, job["id"], status="failed", error=f"timeout: {e}")
    except Exception as e:  # noqa: BLE001 - any failure marks the job failed
        log.error("job %s failed: %s", job["id"], e)
        db.update_job(conn, job["id"], status="failed", error=str(e)[:500])
    notify(db.get_job(conn, job["id"]))
    return True


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = threading.Event()

    def on_term(*_):
        stop.set()
        raise SystemExit(0)  # also interrupts a running claude call (its process group is killed)

    signal.signal(signal.SIGTERM, on_term)
    conn = db.connect()
    db.requeue_running(conn)  # a job interrupted by a restart runs again
    log.info("worker started")
    try:
        while not stop.is_set():
            if not process_one(conn):
                stop.wait(config.poll_interval())
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        db.requeue_running(conn)
        log.info("worker stopped")


if __name__ == "__main__":
    main()
