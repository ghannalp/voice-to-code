import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # brain/

ENV_KEYS = ["BRAIN_STATE", "BRAIN_WORK", "BRAIN_PROJECTS", "BRAIN_CLAUDE", "BRAIN_RUN_HEAVY",
            "BRAIN_TOKEN_FILE", "FAKE_CLAUDE_REPLY", "FAKE_CLAUDE_LOG", "BRAIN_ROUTER_TIMEOUT",
            "BRAIN_JOB_TIMEOUT", "BRAIN_QUESTION_TIMEOUT", "BRAIN_FOLLOWUP", "BRAIN_AUTO_APPROVE", "BRAIN_ROUTER_MODEL",
            "BRAIN_SYSTEM_DIR", "BRAIN_SYSTEM_WAIT",
            "BRAIN_LAPTOP_CMD", "BRAIN_LAPTOP_CONFIG", "BRAIN_LIMIT_HOOK", "FAKE_CLAUDE_STREAM",
            "CALL_SOCKET", "BRAIN_CALL_ON_JOB", "BRAIN_CALL_QUIET"]


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


class BrainCase(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in ENV_KEYS}
        self.tmp = tempfile.mkdtemp(prefix="brain-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = lambda n: os.path.join(self.tmp, n)  # noqa: E731
        os.environ.update(
            BRAIN_STATE=p("state"), BRAIN_WORK=p("work"), BRAIN_PROJECTS=p("projects"),
            BRAIN_RUN_HEAVY="", BRAIN_TOKEN_FILE=p("token"),
            BRAIN_CLAUDE=f"{sys.executable} {os.path.join(HERE, 'fake_claude.py')}",
            FAKE_CLAUDE_REPLY=p("reply.json"), FAKE_CLAUDE_LOG=p("calls.jsonl"), BRAIN_FOLLOWUP="", BRAIN_AUTO_APPROVE="0",
            BRAIN_SYSTEM_WAIT="0.3", BRAIN_SYSTEM_DIR=p("home"),
            BRAIN_LAPTOP_CONFIG=p("laptop-cfg"), BRAIN_LIMIT_HOOK="", FAKE_CLAUDE_STREAM="1",
            # never reach the real voice-call service (it would ring the phone)
            CALL_SOCKET=p("call.sock"), BRAIN_CALL_ON_JOB="1", BRAIN_CALL_QUIET="")
        os.environ.pop("BRAIN_LAPTOP_CMD", None)
        os.makedirs(p("projects"))
        self.addCleanup(self._restore)
        self.set_reply({})

    def fake_laptop(self, stdout, code=0):
        """BRAIN_LAPTOP_CMD = a script that saves its stdin (the task) and prints stdout with exit code."""
        script = os.path.join(self.tmp, "fake_laptop.py")
        with open(script, "w") as fh:
            fh.write("import sys\n"
                     f"open({os.path.join(self.tmp, 'laptop-stdin')!r}, 'w').write(sys.stdin.read())\n"
                     f"sys.stdout.write({stdout!r})\nsys.exit({code})\n")
        os.environ["BRAIN_LAPTOP_CMD"] = f"{sys.executable} {script}"
        return os.path.join(self.tmp, "laptop-stdin")

    def _restore(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def set_reply(self, spec):
        with open(os.environ["FAKE_CLAUDE_REPLY"], "w") as f:
            json.dump(spec, f)

    def calls(self):
        try:
            with open(os.environ["FAKE_CLAUDE_LOG"]) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def make_repo(self, name="demo", with_remote=True):
        """Create a project git repo (with a bare origin) under BRAIN_PROJECTS."""
        repo = os.path.join(self.tmp, "projects", name)
        os.makedirs(repo)
        sh(repo, "git", "init", "-q", "-b", "main")
        sh(repo, "git", "config", "user.name", "T")
        sh(repo, "git", "config", "user.email", "t@t")
        with open(os.path.join(repo, "README.md"), "w") as f:
            f.write("hello\n")
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "init")
        remote = None
        if with_remote:
            remote = os.path.join(self.tmp, f"{name}-remote.git")
            sh(self.tmp, "git", "init", "-q", "--bare", remote)
            sh(repo, "git", "remote", "add", "origin", remote)
            sh(repo, "git", "push", "-q", "origin", "main")
        return repo, remote
