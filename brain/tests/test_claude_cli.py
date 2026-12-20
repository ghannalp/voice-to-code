import json
import os
import sys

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
