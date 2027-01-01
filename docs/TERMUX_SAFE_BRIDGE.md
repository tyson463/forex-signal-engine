# Termux independent-research bridge

This helper lets the authorized GitHub actor queue a small, fixed set of tasks through issue #186. A Termux process polls that issue, synchronizes only the configured independent-research branch, runs an allowlisted task, and posts its output back to the issue.

## Strict separation from Render

- This bridge is for the standalone independent-research workflow only.
- It does not call Render APIs, Render URLs, deploy hooks, Render services, or Render databases.
- Research import and one-shot execution may connect only to the local credential file `~/.config/forex-signal-engine/research_database_url`, and the bridge verifies that its endpoint is a Neon host and its database name is `forex_engine`.
- An inherited `DATABASE_URL` environment variable is discarded. A Render database URL is rejected.
- The independent runner uses its own job records, outcome store, and lock. It does not merge with Render research jobs or results.
- No cTrader credentials, broker access, order placement, trading, or live-trading switch is exposed by this bridge.

## Security model

- No arbitrary shell text, command arguments, file editing, or user-selected branch refs are accepted from issue comments.
- Only the exact configured GitHub actor can trigger tasks.
- Commands are fixed in the script: `status`, `market-data-tests`, `all-tests`, `compile-check`, `install-test-deps`, `research-data-download`, `research-data-import`, `research-run-once`, `research-data-audit`, `research-data-gap-diagnosis`, and `research-data-recovery-plan`.
- Data download writes local files only. Import and one-shot research use the verified local Neon Recovery database. Audit, gap diagnosis, and recovery-plan tasks are read-only.
- The GitHub token is read from `GH_TOKEN` in the process environment and is never written to the repository. Give it only Issues read/write permission for this repository; do not grant Contents, Actions, Administration, or workflow permissions.

## One-time setup on Termux

Create a fine-grained GitHub token for `tyson463/forex-signal-engine` with **Issues: read and write** only. Store the Recovery database URL locally at `~/.config/forex-signal-engine/research_database_url` with file permissions `600`. The URL must point to the independent Neon `forex_engine` Recovery database. Never paste credentials into issue comments, GitHub files, or chat.

From the repository directory:

```bash
python -m pip install --upgrade pip
export GH_TOKEN='[set securely in this Termux session]'
python tools/termux_safe_bridge.py --repo "$HOME/forex-signal-engine" --branch research/independent-market-data-pipeline --issue 186 --actor tyson463
```

Keep the process running while you want the queue active. It does not run when Termux is stopped. Do not put the token in shell history; enter it using a hidden prompt and export it only in the current session.

## Queue a task

Add a comment to https://github.com/tyson463/forex-signal-engine/issues/186 containing exactly one supported command, for example:

- `!termux run status`
- `!termux run research-data-audit`
- `!termux run research-data-download`
- `!termux run research-data-import`
- `!termux run research-run-once`

The download task uses a fixed start date and ends on the latest completed UTC day. The one-shot task runs only the standalone independent research runner. It does not enable the global runtime switch or submit orders. The runner posts task status and output as a new issue comment and records the last processed comment ID in `~/.forex-termux-bridge-state.json`.

## Stop and revoke

Press Ctrl+C in Termux. Revoke the GitHub token in GitHub settings if the phone is lost or the token is exposed. This bridge is not direct ChatGPT access to the Android filesystem.
