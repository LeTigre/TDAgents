#!/bin/bash
# One-time sign-in for the agents (Claude subscription). Credentials are kept
# separately from your normal Claude Code login (CLAUDE_CONFIG_DIR below).
cd "$(dirname "$0")/.."
export CLAUDE_CONFIG_DIR="$PWD/.claude-home"
mkdir -p "$CLAUDE_CONFIG_DIR"
CLI=$(.venv/bin/python -c "import claude_agent_sdk, pathlib; print(pathlib.Path(claude_agent_sdk.__file__).parent / '_bundled' / 'claude')")
"$CLI" auth login --claudeai && "$CLI" auth status
