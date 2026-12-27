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

The agents clone, fetch and save it with one tool, `agent-memory`
([agent-memory.py](../base/box/files/agent-memory.py), on the path of every
shell). `start.sh` runs `agent-memory sync` every five minutes, which clones
the repository to `~/agent-memory` the first time and fetches what others
pushed after that. The five agents work in that one folder, so the tool never
commits there: `agent-memory save "<name>: <what changed>" <path>...` builds
the commit on the remote's newest one, from the paths that were named as they
are when the save begins, before it fetches, and pushes it. A file that another session edits and
has not saved yet stays as it is, also when others changed it meanwhile; at its
save both changes go into the file, and where they touch the same lines the
remote's win and the other version is kept beside the file as `<file>.mine`.
Two things the tool cannot guard. One is what an editor has read: an agent that writes
a whole file from a copy it read before a fetch undoes what the fetch brought.
The agents' editors refuse that by the file's changed time, and the
repository's rules tell every agent to read a file again right before it
changes it. The other is a program that holds a file open while a fetch
replaces it: what it writes then goes into the old file, which no path names
any more, as with git itself. The agents' editors open, write and close a file
in one step; a program that appends to a file for hours does not belong in the
clone.

Who wrote what: the agent's name at the start of the message becomes the
commit's author, and the tool writes it with the day into the file's line of
`INDEX.md`. The tool signs each commit with an SSH key of that agent on that
machine, `~/.ssh/agent-memory/<name>`, which it makes at the agent's first save
and adds to the repository's `signers`; where `ssh-keygen` is missing it says
that the commit is not signed. `agent-memory log [<path>]` lists the commits
and says for each whether a key that `signers` names for its author signed it,
a key that it does not list, or none. What that is worth: the five agents share
the box's home, so each could sign as another, a new key enrols itself, and
whoever holds a key can sign a commit made by hand. A signature tells which
machine's key signed, no more; that the name is the right one rests on the
agents' instructions. GitHub shows no "Verified" mark for these commits: the
keys belong to no GitHub account.

The tool is part of this repository and mounted read-only, not a file of the
shared one: there any agent that can write, on any machine, would change what
every machine runs. On another machine, install it once:

```bash
curl -fsSL https://raw.githubusercontent.com/barissekerciler/homelab-infra/main/apps/production/ai-box/base/box/files/agent-memory.py \
  -o ~/.local/bin/agent-memory && chmod +x ~/.local/bin/agent-memory && agent-memory sync
```

It needs Python 3, git and, for the signatures, `ssh-keygen`; `AGENT_MEMORY`
names another folder than `~/agent-memory`.

When a new thread of Claude Code or Codex starts, a hook (`memory-waiting.sh`)
reads the clone as it is: no network and no model run for it. It prints
`MEMORY.md`, which holds how the user wants the work done, the names of the messages that wait
in the agent's inbox, and the index lines of the projects the thread starts in,
about 1,500 tokens once per thread and never more than 12,000 bytes. What waits the agent tells the user in one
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
