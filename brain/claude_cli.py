"""The only module that runs the `claude` CLI: builds argv, runs with timeout, parses JSON."""
import json
import os
import signal
import subprocess

import config


class ClaudeError(Exception):
    pass


class ClaudeTimeout(ClaudeError):
    pass


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _stream_args(args):
    """`--output-format json` -> `stream-json --verbose`: only the stream carries rate_limit_event lines."""
    args = list(args)
    for i in range(len(args) - 1):
        if args[i] == "--output-format" and args[i + 1] == "json":
            # right after the format: a trailing flag would be swallowed by a variadic option (--allowedTools)
            args[i + 1:i + 2] = ["stream-json"] + ([] if "--verbose" in args else ["--verbose"])
            break
    return args


def _report_limits(line):
    """Hand one rate_limit_event line to the desktop widget's helper. Best effort: never raises."""
    hook = config.limit_hook()
    if not hook or not os.path.isfile(hook):
        return
    try:
        subprocess.run([hook], input=line, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def _parse(out):
    """The final `result` object of a stream-json run (or a single JSON object); reports rate limits on the way."""
    result = None
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "rate_limit_event":
            _report_limits(line)
        elif obj.get("type") == "result":
            result = obj
    if result is not None:
        return result
    return json.loads(out)  # not a stream: the whole output must be one JSON value


def run(args, cwd, timeout, prefix=(), log_path=None):
    """Run `claude <args>` in cwd. Returns the parsed JSON object (dict).

    Raises ClaudeTimeout on timeout (the whole process group is killed) and
    ClaudeError on non-JSON output, a non-dict result, or is_error == true.
    """
    argv = list(prefix) + config.claude_cmd() + _stream_args(args)
    proc = subprocess.Popen(
        argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.communicate()
        raise ClaudeTimeout(f"claude timed out after {timeout}s")
    except BaseException:  # e.g. SystemExit from SIGTERM handler
        _kill_group(proc)
        proc.wait()
        raise
    if log_path:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"$ {' '.join(argv)[:300]}\n--- stdout ---\n{out}\n--- stderr ---\n{err}\n")
    try:
        data = _parse(out)
    except (json.JSONDecodeError, ValueError):
        raise ClaudeError(f"bad JSON from claude (exit {proc.returncode}): {out[:300]!r} {err[:300]!r}")
    if not isinstance(data, dict):
        raise ClaudeError(f"unexpected JSON from claude: {out[:300]!r}")
    if data.get("is_error") or (proc.returncode != 0 and data.get("subtype", "success") != "success"):
        raise ClaudeError(f"claude reported an error: {out[:300]!r}")
    return data


def structured(data):
    """Return the structured output dict of a result, or None."""
    so = data.get("structured_output")
    if isinstance(so, dict):
        return so
    res = data.get("result")
    if isinstance(res, str):
        try:
            v = json.loads(res)
            if isinstance(v, dict):
                return v
        except ValueError:
            pass
    return None
