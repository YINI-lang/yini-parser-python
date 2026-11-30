"""Run the shared suite and replace the saved conformance report."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    report_path = repo_root / "reports/conformance/yini-test-suite.txt"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "yini_test",
        "all",
        "--all-modes",
        "--adapter",
        sys.executable,
        "./tools/yini_parser_adapter.py",
        "--input",
        "{input}",
        "--mode",
        "{mode}",
    ]
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}

    # Merge both streams so the console and report receive the same output.
    with report_path.open("wb") as report:
        with subprocess.Popen(
            command,
            cwd=repo_root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as suite:
            assert suite.stdout is not None
            while chunk := suite.stdout.read1(65536):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                report.write(chunk)
                report.flush()
            return suite.wait()


if __name__ == "__main__":
    raise SystemExit(main())
