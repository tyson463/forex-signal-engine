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
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
COMMANDS = {
    "status": None,
    "market-data-tests": ["python", "-m", "unittest", "discover", "-s", "tests",
                          "-p", "test_independent_research_market_data.py", "-v"],
    "all-tests": ["python", "-m", "pytest", "-q"],
    "compile-check": ["python", "-m", "compileall", "-q", "tools"],
    "install-test-deps": ["pkg", "install", "-y", "python-pytest"],
    "research-data-download": None,
    "research-data-import": None,
    "research-run-once": None,
    "research-data-audit": None,
    "research-data-gap-diagnosis": None,
    "research-data-recovery-plan": None,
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


def load_independent_recovery_database_url() -> tuple[str | None, str]:
    """Load only the local Neon Recovery database; never inherit a service URL."""
    credential = Path.home() / ".config" / "forex-signal-engine" / "research_database_url"
    if not credential.is_file():
        return None, "Recovery database credential file is missing; no database operation attempted."
    import stat
    if stat.S_IMODE(credential.stat().st_mode) & 0o077:
        return None, "Recovery credential permissions are too open; run chmod 600 on research_database_url."
    value = credential.read_text().strip()
    parsed = urlparse(value)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        return None, "Invalid local Recovery PostgreSQL URL; no database operation attempted."
    if not parsed.hostname.endswith(".neon.tech") or parsed.path.strip("/") != "forex_engine":
        return None, "Refusing database target: Termux research may connect only to the independent Neon forex_engine Recovery database, never Render."
    return value, ""


def run_research_download(repo: Path) -> tuple[int, str]:
    """Run only the reviewed fixed-date, 11-pair independent M15 downloader."""
    if not shutil.which("npx"):
        return 127, "Missing npx. Install Termux nodejs-lts before retrying."
    worktree = repo.parent / ".forex-research-pipeline-worktree"
    branch_ref = "research/independent-market-data-pipeline"
    fetch = subprocess.run(
        ["git", "fetch", "origin", branch_ref], cwd=repo, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
    )
    output = "FETCH RESEARCH BRANCH\n" + fetch.stdout
    if fetch.returncode:
        return fetch.returncode, output
    if (worktree / ".git").exists():
        sync = subprocess.run(
            ["git", "fetch", "origin", branch_ref], cwd=worktree, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
        )
        output += "\nSYNC RESEARCH WORKTREE\n" + sync.stdout
        if sync.returncode:
            return sync.returncode, output
        reset = subprocess.run(
            ["git", "reset", "--hard", "FETCH_HEAD"], cwd=worktree, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180,
        )
        output += reset.stdout
        if reset.returncode:
            return reset.returncode, output
    else:
        add = subprocess.run(
            ["git", "worktree", "add", "--detach", str(worktree), "FETCH_HEAD"],
            cwd=repo, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=300,
        )
        output += "\nCREATE ISOLATED RESEARCH WORKTREE\n" + add.stdout
        if add.returncode:
            return add.returncode, output
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)  # download/aggregate only; no database writes
    env["REPO_DIR"] = str(worktree)
    end_date = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    command = [
        "bash", "tools/download_research_fx_universe.sh",
        "2026-03-26", end_date,
        str(Path.home() / "forex-research-universe"),
    ]
    result = subprocess.run(
        command, cwd=worktree, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=21600,
    )
    output += "\nFIXED RESEARCH DATA COMMAND: " + " ".join(command) + "\n" + result.stdout
    return result.returncode, output[-50000:]



def run_research_import(repo: Path) -> tuple[int, str]:
    """Import only the fully audited fixed 11-pair M15 dataset into Recovery."""
    worktree = repo.parent / ".forex-research-pipeline-worktree"
    branch_ref = "research/independent-market-data-pipeline"
    fetch = subprocess.run(
        ["git", "fetch", "origin", branch_ref], cwd=repo, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
    )
    output = "FETCH RESEARCH BRANCH\\n" + fetch.stdout
    if fetch.returncode:
        return fetch.returncode, output
    if not (worktree / ".git").exists():
        return 2, output + "\\nResearch worktree missing; run research-data-download first."
    sync = subprocess.run(
        ["git", "fetch", "origin", branch_ref], cwd=worktree, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
    )
    output += "\\nSYNC RESEARCH WORKTREE\\n" + sync.stdout
    if sync.returncode:
        return sync.returncode, output
    reset = subprocess.run(
        ["git", "reset", "--hard", "FETCH_HEAD"], cwd=worktree, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180,
    )
    output += reset.stdout
    if reset.returncode:
        return reset.returncode, output

    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    database_url, error = load_independent_recovery_database_url()
    if error:
        return 2, output + "\\n" + error
    env["DATABASE_URL"] = database_url
    env["REPO_DIR"] = str(worktree)
    command = ["bash", "tools/import_research_fx_universe.sh", str(Path.home() / "forex-research-universe")]
    result = subprocess.run(
        command, cwd=worktree, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10800,
    )
    output += "\\nFIXED RESEARCH IMPORT COMMAND: " + " ".join(command) + "\\n" + result.stdout
    return result.returncode, output[-50000:]



def run_research_once(repo: Path) -> tuple[int, str]:
    """Run one authorized 11-pair tournament without enabling the global runtime."""
    worktree = repo.parent / ".forex-research-pipeline-worktree"
    branch_ref = "research/independent-market-data-pipeline"
    fetch = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=repo, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output = "FETCH RESEARCH BRANCH\\n" + fetch.stdout
    if fetch.returncode:
        return fetch.returncode, output
    if not (worktree / ".git").exists():
        return 2, output + "\\nResearch worktree missing; import validated data first."
    sync = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=worktree, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output += "\\nSYNC RESEARCH WORKTREE\\n" + sync.stdout
    if sync.returncode:
        return sync.returncode, output
    reset = subprocess.run(["git", "reset", "--hard", "FETCH_HEAD"], cwd=worktree, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    output += reset.stdout
    if reset.returncode:
        return reset.returncode, output
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    database_url, error = load_independent_recovery_database_url()
    if error:
        return 2, output + "\\n" + error
    env["DATABASE_URL"] = database_url
    env["GIT_COMMIT_SHA"] = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=worktree, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
    ).stdout.strip()
    command = ["python", "tools/run_independent_research.py", "--one-shot"]
    result = subprocess.run(command, cwd=worktree, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10800)
    output += "\\nONE-SHOT RESEARCH-ONLY COMMAND: " + " ".join(command) + "\\n" + result.stdout
    return result.returncode, output[-50000:]


def run_research_audit(repo: Path) -> tuple[int, str]:
    """Audit the fixed local research dataset; no database or trading access."""
    worktree = repo.parent / ".forex-research-pipeline-worktree"
    branch_ref = "research/independent-market-data-pipeline"
    fetch = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=repo, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output = "FETCH RESEARCH BRANCH\n" + fetch.stdout
    if fetch.returncode: return fetch.returncode, output
    if not (worktree / ".git").exists(): return 2, output + "\nResearch worktree missing; download task must create it first."
    sync = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output += "\nSYNC RESEARCH WORKTREE\n" + sync.stdout
    if sync.returncode: return sync.returncode, output
    reset = subprocess.run(["git", "reset", "--hard", "FETCH_HEAD"], cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    output += reset.stdout
    if reset.returncode: return reset.returncode, output
    command = ["python", "tools/audit_research_fx_universe.py", str(Path.home() / "forex-research-universe")]
    result = subprocess.run(command, cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
    output += "\nCOMMAND: " + " ".join(command) + "\n" + result.stdout
    return result.returncode, output[-50000:]

def run_research_gap_diagnosis(repo: Path) -> tuple[int, str]:
    """Compare retained raw BID/ASK M1 files with generated M15 bars; read-only."""
    worktree = repo.parent / ".forex-research-pipeline-worktree"
    branch_ref = "research/independent-market-data-pipeline"
    fetch = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=repo, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output = "FETCH RESEARCH BRANCH\\n" + fetch.stdout
    if fetch.returncode: return fetch.returncode, output
    if not (worktree / ".git").exists(): return 2, output + "\\nResearch worktree missing; download task must create it first."
    sync = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output += "\\nSYNC RESEARCH WORKTREE\\n" + sync.stdout
    if sync.returncode: return sync.returncode, output
    reset = subprocess.run(["git", "reset", "--hard", "FETCH_HEAD"], cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    output += reset.stdout
    if reset.returncode: return reset.returncode, output
    command = ["python", "tools/diagnose_research_fx_gaps.py", str(Path.home() / "forex-research-universe")]
    result = subprocess.run(command, cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3600)
    output += "\\nCOMMAND: " + " ".join(command) + "\\n" + result.stdout
    return result.returncode, output[-50000:]



def run_research_recovery_plan(repo: Path) -> tuple[int, str]:
    """Summarize missing raw BID/ASK M1 minutes and contiguous gaps; read-only."""
    worktree = repo.parent / ".forex-research-pipeline-worktree"
    branch_ref = "research/independent-market-data-pipeline"
    fetch = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=repo, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output = "FETCH RESEARCH BRANCH\\n" + fetch.stdout
    if fetch.returncode: return fetch.returncode, output
    if not (worktree / ".git").exists(): return 2, output + "\\nResearch worktree missing; download task must create it first."
    sync = subprocess.run(["git", "fetch", "origin", branch_ref], cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    output += "\\nSYNC RESEARCH WORKTREE\\n" + sync.stdout
    if sync.returncode: return sync.returncode, output
    reset = subprocess.run(["git", "reset", "--hard", "FETCH_HEAD"], cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    output += reset.stdout
    if reset.returncode: return reset.returncode, output
    command = ["python", "tools/plan_research_fx_gap_recovery.py", str(Path.home() / "forex-research-universe")]
    result = subprocess.run(command, cwd=worktree, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3600)
    output += "\\nCOMMAND: " + " ".join(command) + "\\n" + result.stdout
    return result.returncode, output[-50000:]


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

    if task == "research-data-download":
        code, result = run_research_download(repo)
        return code, (output + "\n" + result)[-50000:]
    if task == "research-data-import":
        code, result = run_research_import(repo)
        return code, (output + "\n" + result)[-50000:]
    if task == "research-run-once":
        code, result = run_research_once(repo)
        return code, (output + "\n" + result)[-50000:]
    if task == "research-data-audit":
        code, result = run_research_audit(repo)
        return code, (output + "\n" + result)[-50000:]
    if task == "research-data-gap-diagnosis":
        code, result = run_research_gap_diagnosis(repo)
        return code, (output + "\n" + result)[-50000:]
    if task == "research-data-recovery-plan":
        code, result = run_research_recovery_plan(repo)
        return code, (output + "\n" + result)[-50000:]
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
