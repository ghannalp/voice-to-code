import json
import os
import sys
import time

from helpers import BrainCase

import claude_cli


class ClaudeCliTest(BrainCase):
    def hook(self):
        out = os.path.join(self.tmp, "hook-in.jsonl")
        script = os.path.join(self.tmp, "hook")
        with open(script, "w") as fh:
            fh.write(f"#!{sys.executable}\nimport sys\nopen({out!r}, 'a').write(sys.stdin.read() + '\\n')\n")
        os.chmod(script, 0o755)
        os.environ["BRAIN_LIMIT_HOOK"] = script
        return out

    def test_stream_result_and_limits(self):
        out = self.hook()
        self.set_reply({"question": {"result": "Merhaba."}})
        data = claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30)
        self.assertEqual((data["type"], data["result"]), ("result", "Merhaba."))
        argv = self.calls()[0]["argv"]
        self.assertIn("stream-json", argv)
        self.assertIn("--verbose", argv)
        event = json.loads(open(out).read().strip())
        self.assertEqual(event["type"], "rate_limit_event")

    def test_early_returns_on_the_result_line(self):
        self.set_reply({"question": {"result": "Hızlı.", "linger": 2}})
        t = time.monotonic()
        data = claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30, early=True)
        self.assertEqual(data["result"], "Hızlı.")
        self.assertLess(time.monotonic() - t, 1.5)
        t = time.monotonic()
        claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30)  # default: waits for the exit
        self.assertGreaterEqual(time.monotonic() - t, 2)

    def test_early_still_times_out_and_raises_errors(self):
        self.set_reply({"question": {"sleep": 3}})
        with self.assertRaises(claude_cli.ClaudeTimeout):
            claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 0.5, early=True)
        self.set_reply({"question": {"is_error": True, "result": "boom"}})
        with self.assertRaises(claude_cli.ClaudeError):
            claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30, early=True)

    def test_hook_missing_or_off_is_fine(self):
        os.environ["BRAIN_LIMIT_HOOK"] = os.path.join(self.tmp, "nope")
        self.set_reply({"question": {"result": "ok"}})
        self.assertEqual(claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30)["result"], "ok")

    def test_failing_hook_is_ignored(self):
        os.environ["BRAIN_LIMIT_HOOK"] = "/bin/false"
        self.set_reply({"question": {"result": "ok"}})
        self.assertEqual(claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30)["result"], "ok")

    def test_plain_json_still_parses(self):
        os.environ["FAKE_CLAUDE_STREAM"] = "0"
        self.set_reply({"question": {"result": "ok"}})
        self.assertEqual(claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30)["result"], "ok")

    def test_error_result_raises(self):
        self.set_reply({"question": {"is_error": True}})
        with self.assertRaises(claude_cli.ClaudeError):
            claude_cli.run(["-p", "x", "--output-format", "json"], self.tmp, 30)
