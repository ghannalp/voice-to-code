#!/usr/bin/env python3
"""Fake `claude` CLI for tests. Config: JSON file named by FAKE_CLAUDE_REPLY with keys
router / question / job, each: {structured_output, result, session_id, is_error, raw, sleep, write, linger}.
argv and cwd are appended as JSON lines to FAKE_CLAUDE_LOG."""
import json
import os
import sys
import time

argv = sys.argv[1:]
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\n")

schema = argv[argv.index("--json-schema") + 1] if "--json-schema" in argv else ""
mode = "router" if '"kind"' in schema else "job" if "summary_tr" in schema else "question"
with open(os.environ["FAKE_CLAUDE_REPLY"]) as f:
    spec = json.load(f).get(mode, {})

if spec.get("sleep"):
    time.sleep(spec["sleep"])
for rel, content in spec.get("write", {}).items():
    with open(os.path.join(os.getcwd(), rel), "w") as f:
        f.write(content)
if "raw" in spec:
    sys.stdout.write(spec["raw"])
    sys.exit(0)
out = {"type": "result", "subtype": "success", "is_error": bool(spec.get("is_error")),
       "result": spec.get("result", ""), "session_id": spec.get("session_id", "sess-1"),
       "duration_ms": 5}
if "structured_output" in spec:
    out["structured_output"] = spec["structured_output"]
    out["result"] = json.dumps(spec["structured_output"])
if "--output-format" in argv and argv[argv.index("--output-format") + 1] == "stream-json" \
        and os.environ.get("FAKE_CLAUDE_STREAM") == "1":
    print(json.dumps({"type": "system", "subtype": "init"}))
    print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.25, "resetsAt": 1800000000}}}}))
    print(json.dumps({"type": "assistant", "message": {"content": []}}))
print(json.dumps(out))
sys.stdout.flush()
if spec.get("linger"):  # the real CLI keeps running for a moment after the result line
    time.sleep(spec["linger"])
