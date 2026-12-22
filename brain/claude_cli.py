"""The only module that runs the `claude` CLI: builds argv, runs with timeout, parses JSON."""
import json
import os
import signal
import subprocess
import threading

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


def _reap(proc, grace):
    """Let a finished run shut down on its own (it saves the session for --resume); kill it if it hangs."""
    def work():
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            proc.wait()
    threading.Thread(target=work, daemon=True, name="claude-reap").start()


def _is_result(line):
    if '"result"' not in line:
        return False
    try:
        obj = json.loads(line)
    except ValueError:
        return False
    return isinstance(obj, dict) and obj.get("type") == "result"


def _read_until_result(proc, timeout):
    """Read stdout until the `result` line (or EOF) and return (out, err). The CLI keeps running for ~0.8 s after
    it has answered (saving, flushing); a voice turn need not wait for that."""
    lines, err = [], []
    done = threading.Event()

    def read_out():
        for line in proc.stdout:
            lines.append(line)
            if _is_result(line):
                break
        done.set()

    def read_err():
        err.append(proc.stderr.read())

    threading.Thread(target=read_out, daemon=True, name="claude-out").start()
    threading.Thread(target=read_err, daemon=True, name="claude-err").start()
    if not done.wait(timeout):
        _kill_group(proc)
        proc.wait()
        raise ClaudeTimeout(f"claude timed out after {timeout}s")
    return "".join(lines), "".join(err)


def run(args, cwd, timeout, prefix=(), log_path=None, early=False):
    """Run `claude <args>` in cwd. Returns the parsed JSON object (dict).

    Raises ClaudeTimeout on timeout (the whole process group is killed) and
    ClaudeError on non-JSON output, a non-dict result, or is_error == true.
    early=True returns as soon as the result line is out and lets the process finish in the background
    (voice turns: saves ~0.8 s); the exit code is then not looked at.
    """
    argv = list(prefix) + config.claude_cmd() + _stream_args(args)
    proc = subprocess.Popen(
        argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True,
    )
    if early:
        try:
            out, err = _read_until_result(proc, timeout)
        except BaseException:
            _kill_group(proc)
            raise
        _reap(proc, grace=30)
        returncode = 0
    else:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            proc.communicate()
            raise ClaudeTimeout(f"claude timed out after {timeout}s") from None
        except BaseException:  # e.g. SystemExit from SIGTERM handler
            _kill_group(proc)
            proc.wait()
            raise
        returncode = proc.returncode
    if log_path:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"$ {' '.join(argv)[:300]}\n--- stdout ---\n{out}\n--- stderr ---\n{err}\n")
    try:
        data = _parse(out)
    except (json.JSONDecodeError, ValueError):
        raise ClaudeError(f"bad JSON from claude (exit {returncode}): {out[:300]!r} {err[:300]!r}") from None
    if not isinstance(data, dict):
        raise ClaudeError(f"unexpected JSON from claude: {out[:300]!r}")
    if data.get("is_error") or (returncode != 0 and data.get("subtype", "success") != "success"):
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
