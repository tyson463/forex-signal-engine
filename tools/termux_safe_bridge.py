#!/usr/bin/env python3
"""Restricted GitHub-issue-to-Termux development task runner.

Only fixed, reviewed development commands are supported. This is NOT a shell
bridge and must never be extended to accept arbitrary command text.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
COMMANDS = {
    "status": None,
    "market-data-tests": ["python", "-m", "unittest", "discover", "-s", "tests",
                          "-p", "test_independent_research_market_data.py", "-v"],
    "all-tests": ["python", "-m", "pytest", "-q"],
    "compile-check": ["python", "-m", "compileall", "-q", "tools"],
}


def api(token: str, method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def run_fixed(task: str, repo: Path, branch: str) -> tuple[int, str]:
    # Synchronize only the configured development branch. No checkout of
    # user-supplied refs and no force reset.
    pull = subprocess.run(
        ["git", "pull", "--ff-only", "origin", branch], cwd=repo,
        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180,
    )
    output = "SYNC\n" + pull.stdout
    if pull.returncode:
        return pull.returncode, output + "\nTask not run: branch sync failed."

    if task == "status":
        command = ["git", "status", "--short", "--branch"]
    else:
        command = COMMANDS[task]
    result = subprocess.run(
        command, cwd=repo, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, timeout=900,
    )
    output += "\nCOMMAND: " + " ".join(command) + "\n" + result.stdout
    return result.returncode, output[-12000:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--branch", required=True)
    parser.add_argument("--issue", type=int, default=186)
    parser.add_argument("--actor", required=True,
                        help="Exact GitHub username allowed to submit tasks")
    parser.add_argument("--interval", type=int, default=30)
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN")
    if not token:
        parser.error("Set GH_TOKEN in the environment; do not put it in a command or file.")
    repo = args.repo.resolve()
    if not (repo / ".git").exists():
        parser.error(f"--repo is not a Git repository: {repo}")
    if args.interval < 10:
        parser.error("--interval must be at least 10 seconds")

    state_file = Path.home() / ".forex-termux-bridge-state.json"
    try:
        last_id = int(json.loads(state_file.read_text()).get("last_comment_id", 0))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        last_id = 0

    print(f"Termux bridge polling issue #{args.issue}; actor={args.actor}; branch={args.branch}")
    print("Allowed tasks:", ", ".join(COMMANDS))
    while True:
        try:
            comments = api(token, "GET",
                           f"/repos/tyson463/forex-signal-engine/issues/{args.issue}/comments?per_page=100")
            for comment in comments:
                comment_id = int(comment["id"])
                if comment_id <= last_id:
                    continue
                last_id = comment_id
                state_file.write_text(json.dumps({"last_comment_id": last_id}))
                if comment.get("user", {}).get("login") != args.actor:
                    continue
                body = (comment.get("body") or "").strip()
                if not body.startswith("!termux run "):
                    continue
                task = body[len("!termux run "):].strip()
                if task not in COMMANDS:
                    api(token, "POST",
                        f"/repos/tyson463/forex-signal-engine/issues/{args.issue}/comments",
                        {"body": f"Rejected unsupported task: `{task[:80]}`. No command was run."})
                    continue
                code, output = run_fixed(task, repo, args.branch)
                status = "PASS" if code == 0 else "FAIL"
                report = (f"**Termux bridge: {status}** · task: `{task}` · exit: {code}\n\n"
                          f"```text\n{output}\n```")
                api(token, "POST",
                    f"/repos/tyson463/forex-signal-engine/issues/{args.issue}/comments",
                    {"body": report[:65000]})
                print(f"{status}: {task}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            print(f"Bridge polling error: {type(exc).__name__}: {exc}", file=sys.stderr)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
