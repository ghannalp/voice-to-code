"""Configuration read from environment variables at call time (so tests can change them)."""
import os
import secrets
import shlex
from pathlib import Path

HOME = Path.home()


def claude_cmd():
    return shlex.split(os.environ.get("BRAIN_CLAUDE", "claude"))


def bind():
    host, _, port = os.environ.get("BRAIN_BIND", "127.0.0.1:8787").rpartition(":")
    return host or "127.0.0.1", int(port)


def state_dir():
    p = Path(os.environ.get("BRAIN_STATE", HOME / ".local/state/voice-to-code"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def work_dir():
    p = Path(os.environ.get("BRAIN_WORK", HOME / "brain-work"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def projects_dir():
    return Path(os.environ.get("BRAIN_PROJECTS", HOME / "Desktop/claude/projects"))


def run_heavy():
    """Wrapper command for heavy jobs; empty string disables it."""
    return shlex.split(os.environ.get("BRAIN_RUN_HEAVY", "run-heavy"))


DEFAULT_JOB_TOOLS = (
    'Read Edit Write Grep Glob "Bash(git status:*)" "Bash(git diff:*)" "Bash(git log:*)" '
    '"Bash(npm test:*)" "Bash(npm run:*)" "Bash(python3 -m unittest:*)" "Bash(python3 -m pytest:*)"'
)


def job_tools():
    return shlex.split(os.environ.get("BRAIN_JOB_TOOLS", DEFAULT_JOB_TOOLS))


def router_model():
    return os.environ.get("BRAIN_ROUTER_MODEL", "sonnet")


def router_effort():
    return os.environ.get("BRAIN_ROUTER_EFFORT", "low")


def auto_approve():
    """Push finished jobs (branch + PR) without asking, unless the diff looks like it holds a secret."""
    return os.environ.get("BRAIN_AUTO_APPROVE", "1") not in ("", "0", "false", "no")


def followup():
    """Spoken after each answer; empty string turns it off."""
    return os.environ.get("BRAIN_FOLLOWUP", "Başka bir şey var mı?")


def router_timeout():
    return float(os.environ.get("BRAIN_ROUTER_TIMEOUT", "90"))


def question_timeout():
    return float(os.environ.get("BRAIN_QUESTION_TIMEOUT", "180"))


def job_timeout():
    return float(os.environ.get("BRAIN_JOB_TIMEOUT", str(45 * 60)))


def poll_interval():
    return float(os.environ.get("BRAIN_POLL", "1"))


CONVERSATION_TTL = 600  # seconds
PENDING_TTL = 180  # a system task waits this long for a spoken "evet"
SYSTEM_PROJECT = "(sistem)"  # jobs.project value for system tasks (never a folder name: has parentheses)


def system_wait():
    """Seconds the "evet" request waits for a system task, so a quick one is answered with its result."""
    return float(os.environ.get("BRAIN_SYSTEM_WAIT", "45"))


def system_dir():
    """Where system tasks start (the Deck's home folder)."""
    return Path(os.environ.get("BRAIN_SYSTEM_DIR", HOME))


def token_file():
    return Path(os.environ.get("BRAIN_TOKEN_FILE", HOME / ".config/voice-to-code/brain-token"))


def get_token():
    """Return the bearer token, creating the file (0600) on first run."""
    f = token_file()
    if f.exists():
        return f.read_text().strip()
    f.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(tok + "\n")
    return tok


PROMPTS = Path(__file__).resolve().parent / "prompts"


def prompt(name):
    return (PROMPTS / name).read_text(encoding="utf-8")
