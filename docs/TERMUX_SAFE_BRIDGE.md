# Safe Termux development bridge

This helper lets ChatGPT queue a **small, fixed set of development checks** through GitHub issue #186. A Termux process polls the issue, synchronizes the configured research branch with `git pull --ff-only`, runs one allowlisted check, and posts its output back to the issue.

It is deliberately not remote shell access:
- No arbitrary shell text, file editing, package installation, or command arguments from comments.
- No cTrader/broker credentials, trading, order placement, Neon/database access, research-run toggles, or deployment.
- Only the exact configured GitHub actor can trigger tasks.
- Commands are limited to status, the market-data unit tests, the full pytest suite, and Python compile-check.
- The GitHub token is read from `GH_TOKEN` in the process environment and is never written to the repository.

## One-time setup on Termux

Create a fine-grained GitHub token for `tyson463/forex-signal-engine` with **Issues: read and write** only. The repository is public, so branch synchronization does not need repository write access. Do not grant Contents write, Actions, Administration, or workflow permissions. Keep it private.

From the repository directory:

```bash
python -m pip install --upgrade pip
export GH_TOKEN='PASTE_TOKEN_HERE'
python tools/termux_safe_bridge.py --repo "$HOME/forex-signal-engine" --branch research/independent-market-data-pipeline --issue 186 --actor tyson463
```

Keep that process running. For a more persistent session, run it inside `tmux` if installed. Do not put the token in shell history: instead enter it with a hidden prompt and export it in the current session.

## Queue a task

Add a comment to https://github.com/tyson463/forex-signal-engine/issues/186 containing exactly one of:

- `!termux run status`
- `!termux run market-data-tests`
- `!termux run all-tests`
- `!termux run compile-check`

The runner posts the result as a new comment on that issue. It processes each comment once using a cursor stored in `~/.forex-termux-bridge-state.json`.

## Stop

Press Ctrl+C in Termux. Revoke the GitHub token in GitHub settings if the phone is lost or the token is exposed.

This bridge is for development verification only. It does not give ChatGPT direct access to the Android filesystem and it cannot operate while the Termux process is stopped.
