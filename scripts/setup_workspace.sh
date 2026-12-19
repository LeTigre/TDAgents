#!/bin/bash
# Make the agents' working copy of a Unity project (APFS clone: instant, no extra disk),
# install the AgentBridge scripts, put it under a local git with a "baseline" tag.
#   scripts/setup_workspace.sh /path/to/UnityProject
set -euo pipefail
SRC="${1:?path to the Unity project}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WS="${TD_WORKSPACE:-$ROOT/workspace/TowerDefence}"
rm -rf "$WS" && mkdir -p "$WS"
for d in Assets Packages ProjectSettings Library; do cp -cR "$SRC/$d" "$WS/" 2>/dev/null || cp -R "$SRC/$d" "$WS/"; done
# no sound from the agents' playtests
sed -i '' 's/m_DisableAudio: 0/m_DisableAudio: 1/' "$WS/ProjectSettings/AudioManager.asset"
mkdir -p "$WS/Assets/AgentBridge" && cp -R "$ROOT/unity_bridge/Editor" "$ROOT/unity_bridge/Runtime" "$WS/Assets/AgentBridge/"
cd "$WS"
printf 'Library/\nTemp/\nLogs/\nBuilds/\nobj/\nUserSettings/\n*.csproj\n*.sln*\nAssets/Resources/PerformanceTestRun*\n' > .gitignore
git init -q && git add -A && git -c user.name=tdagents -c user.email=agents@local commit -qm "baseline" && git tag baseline
echo "workspace ready: $WS"
