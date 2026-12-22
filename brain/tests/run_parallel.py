"""Run every test class in its own process, several at once (about 15 s instead of a minute).

    python3 brain/tests/run_parallel.py [workers]

Same tests as `python3 -m unittest discover -s tests`; fails if any test fails or if fewer tests ran than were found.
"""
import concurrent.futures
import os
import pathlib
import re
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent


def cases(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from cases(t)
        else:
            yield t


def run(name):
    p = subprocess.run([sys.executable, "-m", "unittest", name], cwd=HERE.parent, text=True, errors="replace",
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       env={**os.environ, "PYTHONPATH": f"{HERE.parent}{os.pathsep}{HERE}"})
    m = re.search(r"^Ran (\d+) test", p.stdout, re.M)
    return name, p.returncode, int(m.group(1)) if m else 0, p.stdout


def main():
    sys.path[:0] = [str(HERE.parent), str(HERE)]
    found = list(cases(unittest.defaultTestLoader.discover(str(HERE))))
    names = {}
    for t in found:  # a module that cannot be imported shows up as unittest's _FailedTest
        cls = type(t)
        name = t.id().rsplit(".", 1)[-1] if cls.__name__ == "_FailedTest" else f"{cls.__module__}.{cls.__qualname__}"
        names[name] = names.get(name, 0) + 1
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else min(8, (os.cpu_count() or 2) * 2)  # they mostly wait
    ran, bad = 0, []
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for name, code, n, out in pool.map(run, sorted(names, key=names.get, reverse=True)):
            ran += n
            if code:
                bad.append(name)
                print(out)
            print(f"{'FAIL' if code else 'ok  '} {name} ({n})")
    print(f"Ran {ran} of {len(found)} tests in {len(names)} classes; failed classes: {', '.join(bad) or 'none'}")
    return 1 if bad or ran != len(found) else 0


if __name__ == "__main__":
    sys.exit(main())
