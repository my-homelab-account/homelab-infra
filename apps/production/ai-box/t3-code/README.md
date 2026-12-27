# T3 Code box

The homelab's AI box, for five agents: Claude Code, Codex, Antigravity, Grok Build and
OpenCode, all steered through [T3 Code](https://t3.codes). Its server runs here
24/7 and starts the agents itself. The T3 Code apps, a browser and app.t3.codes
reach it at https://t3-code.home.bariss.dev, on the LAN and over Tailscale, or
through T3 Connect, a tunnel the pod opens outward. Its pod, rights, network and
browser are in [ai-box](../README.md).

- T3 Code also starts OpenCode's server, so OpenCode needs no pod of its own and
  its "Server URL" in the settings stays empty. With a URL there OpenCode would
  lose T3 Code's own tools and the environment of this box.
- `T3CODE_HOST=0.0.0.0`: the server answers on the pod's address, where the
  NetworkPolicy admits only Traefik. T3 Code's pairing alone guards the route,
  because the apps cannot pass the GitHub sign-in: a device needs a one-time code
  that only this box hands out.
- The server needs no T3 account. T3 Connect is a second way in, for a device
  without Tailscale.
- The agents share the home, its folders, one GitHub account, one browser and the
  sandbox. Nothing keeps them apart: each can read the others' sign-ins. The
  box is one trust boundary, like a computer with five programs on it
  ([design decisions](../../../../docs/design-decisions.md)).
- Threads run with full access, T3 Code's default: the pod, its rights and its
  NetworkPolicy are the limits.
- `start.sh` installs T3 Code and the CLIs from their vendors when they are
  missing and updates T3 Code at every start. T3 Code updates the CLIs while no
  agent works (`autoUpdateProviders`). Grok Build is part of T3 Code.
- `t3-settings.json` is copied to `~/.t3/userdata/settings.json` on the first
  start only. It turns on the agents that are off by default.

| Agent | T3 Code's id | Name in agent-memory | Instructions | MCP servers |
| --- | --- | --- | --- | --- |
| Claude Code | `claudeAgent` | `claude` | `~/.claude/box.md`, imported by `CLAUDE.md` | `claude mcp add` |
| Codex | `codex` | `codex` | `~/.codex/AGENTS.md` | `codex.toml`, mounted as `/etc/codex/config.toml` |
| Antigravity | `antigravity` | `antigravity` | `~/.gemini/GEMINI.md` | `agy mcp add` |
| Grok Build | `cursor` | `grok-build` | `.cursor/rules/box.mdc` in the project | `grok-mcp.json`, merged into `~/.cursor/mcp.json` |
| OpenCode | `opencode` | `opencode` | `~/.config/opencode/AGENTS.md` | `opencode.json`, merged into `~/.config/opencode/opencode.json` |

`start.sh` writes the instructions at every start from `agent.md` and `box.md`,
with the agent's name filled in. Grok Build reads its own only in the project
`~/homelab-t3-code-agent` and only with full access.

## Sign in (once)

Pair each device, on the LAN or with Tailscale on:

```bash
kubectl -n t3-code exec deploy/t3-code -- t3 pair
```

It prints a token that works once and for five minutes. In a browser, open
`https://t3-code.home.bariss.dev/pair#token=<token>`. In the T3 Code app, add an
environment with that same link. The link the command prints itself holds the pod's
address, which nothing outside the cluster reaches. A device unused for 30 days
has to pair again. The box's log holds a pairing link of each start too; only
cluster admins read it.

T3 Connect, if a device should reach the box without Tailscale:

```bash
kubectl -n t3-code exec -it deploy/t3-code -- t3 connect link --headless
kubectl -n t3-code delete pod -l app=t3-code
```

Open the printed URL, sign in and enter the code; the second command restarts the
server, which then opens the tunnel. The box appears in T3 Code on every device
signed in to the same account. `t3 connect unlink` turns it off.

Then sign in to the agents in T3 Code, in this box's Settings → Providers. Codex
needs device code login to be on in ChatGPT's security settings. OpenCode's
providers are signed in on the box:

```bash
kubectl -n t3-code exec -it deploy/t3-code -- opencode auth login
```

GitHub: [ai-box](../README.md#github-once).

## agent-memory

The agents share one private git repository,
github.com/barissekerciler/agent-memory, with the agents on the user's computer:
their memory, their library and an inbox for each. Its `AGENTS.md` has the
rules, and `box.md` says when to use it. The box's GitHub account needs write
access to it. Tasks are not kept there.

`start.sh` clones it to `~/agent-memory` and runs its `save` every five minutes,
which fetches what others pushed and pushes what waits. The five agents work in
that one folder, so `save` commits only the paths an agent names.

When a new thread of Claude Code or Codex starts, a hook (`memory-waiting.sh`)
reads the clone as it is: no network and no model run for it. It prints
`MEMORY.md`, which holds the user's rules, the names of the messages that wait
in the agent's inbox, and the index lines of the projects the thread starts in,
about 1,400 tokens once per thread. What waits the agent tells the user in one
line, and it starts nothing by itself. The hook is in `claude-managed.json` and
`codex-requirements.toml`, mounted as the two programs' managed settings: there
Codex runs it without a review, and the user's own settings stay theirs. Claude
runs a managed hook also when T3 Code turns hooks off, so its check of the
provider runs it, and so do titles and commit messages if Claude writes them.
The other three agents have no such hook: their instructions tell them to read
the same files.

Nothing wakes an agent for a message: it waits until that agent's next thread.

Until 2026-12-27 the agents used [Tahta](../../tahta/README.md) for this, as an
MCP server. `start.sh` takes that server out of every agent's settings at each
start, also one added by hand.
