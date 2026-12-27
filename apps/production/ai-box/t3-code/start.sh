#!/usr/bin/env bash
# Prepares the box and its five agents, then keeps T3 Code's server running.
set -u
. /opt/box/setup.sh

command -v t3 >/dev/null || curl -fsSL https://t3.codes/install.sh | sh
command -v t3 >/dev/null || { echo "t3 is missing" >&2; exit 1; }
t3 update --yes || echo "t3 update failed; continuing with the installed version" >&2

# Grok Build is part of T3 Code. T3 Code updates the others while they are idle.
command -v claude >/dev/null || curl -fsSL https://claude.ai/install.sh | bash
command -v codex >/dev/null || curl -fsSL https://chatgpt.com/codex/install.sh | CODEX_NON_INTERACTIVE=1 sh
command -v agy >/dev/null || curl -fsSL https://antigravity.google/cli/install.sh | bash
command -v opencode >/dev/null || npm install -g @opencode/cli@2
for cli in claude codex agy opencode; do
  command -v "$cli" >/dev/null || echo "$cli is missing; its agent does not work" >&2
done

# Prints the instructions of the agent $1, its name in agent-memory filled in.
instructions() { sed "s/@NAME@/$1/g" /opt/box/agent.md; cat /opt/box/box.md; }
# Writes the box's settings $1 into $2 and keeps what else is there.
merge() {
  [ -s "$2" ] || echo '{}' > "$2"
  if jq -s '.[0] * .[1]' "$2" "$1" > "$2.new"; then mv "$2.new" "$2"; else echo "could not write $2" >&2; fi
}
# Takes the server $1 out of the settings $2.
without() {
  [ -s "$2" ] || return 0
  if jq "del($1)" "$2" > "$2.new"; then mv "$2.new" "$2"; else echo "could not write $2" >&2; fi
}
mkdir -p "$HOME/.claude" "$HOME/.codex" "$HOME/.gemini" "$HOME/.cursor" "$HOME/.config/opencode" \
  "$HOME/.t3/userdata" "$dir/.cursor/rules"

# The memory and inbox the agents share: a git repository in ~/agent-memory.
# `agent-memory` clones it, fetches it and saves to it; it comes from this
# repository and not from that one, which every agent can write to. Fetched
# every five minutes, so that a new thread finds what the others wrote. The
# agents left Tahta's MCP server for it: each part below takes that server out,
# also one added by hand.
mkdir -p "$HOME/.local/bin"
ln -sf /opt/box/agent-memory.py "$HOME/.local/bin/agent-memory"
(
  # When the box stops, the fetch that runs stops with it: timeout passes the
  # signal on to the tool and its git. The next start finishes what it left.
  trap 'kill "$run" 2>/dev/null; exit 0' TERM INT
  while true; do
    timeout 240 /opt/box/agent-memory.py sync >/dev/null &
    run=$!
    wait "$run"
    sleep 300 &
    run=$!
    wait "$run"
  done
) &

# Claude Code
instructions claude > "$HOME/.claude/box.md"
grep -qxF '@~/.claude/box.md' "$HOME/.claude/CLAUDE.md" 2>/dev/null || echo '@~/.claude/box.md' >> "$HOME/.claude/CLAUDE.md"
# Commits may name Claude as co-author; PRs and session links stay off.
merge <(echo '{"attribution": {"pr": "", "sessionUrl": false}}') "$HOME/.claude/settings.json"
claude mcp remove -s user playwright >/dev/null 2>&1
claude mcp add -s user --transport http playwright "http://$BROWSER_HOST/mcp" >/dev/null \
  || echo "could not add the playwright MCP server to Claude Code" >&2
claude mcp remove -s user tahta >/dev/null 2>&1

# Codex; its settings are /etc/codex/config.toml.
instructions codex > "$HOME/.codex/AGENTS.md"
codex mcp remove tahta >/dev/null 2>&1

# Antigravity
instructions antigravity > "$HOME/.gemini/GEMINI.md"
agy mcp add --type http playwright "http://$BROWSER_HOST/mcp" >/dev/null \
  || echo "could not add the playwright MCP server to Antigravity" >&2
agy mcp remove tahta >/dev/null 2>&1

# Grok Build has no instructions file for the whole home. An AGENTS.md in the
# project would reach the other agents too.
{ printf -- '---\nalwaysApply: true\n---\n'; instructions grok-build; } > "$dir/.cursor/rules/box.mdc"
merge /opt/box/grok-mcp.json "$HOME/.cursor/mcp.json"
without .mcpServers.tahta "$HOME/.cursor/mcp.json"

# OpenCode
instructions opencode > "$HOME/.config/opencode/AGENTS.md"
merge /opt/box/opencode.json "$HOME/.config/opencode/opencode.json"
without .mcp.servers.tahta "$HOME/.config/opencode/opencode.json"

# First start only: later the settings belong to the user.
[ -e "$HOME/.t3/userdata/settings.json" ] || cp --no-preserve=mode /opt/box/t3-settings.json "$HOME/.t3/userdata/settings.json"
# Fails when the project is already there.
t3 project add "$dir" >/dev/null 2>&1

trap 'kill $(jobs -p) 2>/dev/null; wait; exit 0' TERM INT
while true; do
  /opt/box/wait-for-browser.sh
  t3 serve &
  wait $!
  echo "t3 exited; starting again in 10 s"
  sleep 10 &
  wait $!
done
