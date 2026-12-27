"""The T3 Code box runs five agents behind one server; they share their memory in a git repository."""

import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

import test_ai_box as ai_box
from adguard_rules import CLUSTER, resolve


# The agents' names in agent-memory.
AGENTS = ("claude", "codex", "antigravity", "grok-build", "opencode")
BROWSER = "http://t3-code-browser.t3-code.svc.cluster.local:8931/mcp"


def container():
    [row] = ai_box.pod()["containers"]
    return row


def test_only_traefik_and_t3_connect_lead_to_the_server():
    env = ai_box.env(container())
    assert env["T3CODE_HOST"] == "0.0.0.0"
    assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert {port["name"]: port["containerPort"] for port in container()["ports"]} == {"http": 3773}
    service = ai_box.one("Service", "t3-code")["spec"]
    assert service["selector"] == {"app": "t3-code"}
    assert service["ports"] == [{"name": "http", "port": 3773, "targetPort": "http"}]
    # The server starts without a T3 account.
    assert "t3 connect" not in ai_box.files()["start.sh"]


def test_the_route_serves_the_lan_and_the_tailnet_over_https():
    ingress = ai_box.one("Ingress", "t3-code")
    # A name under home.bariss.dev, which the Cloudflare tunnel answers with 404.
    [rule] = ingress["spec"]["rules"]
    assert rule["host"] == "t3-code.home.bariss.dev"
    [path] = rule["http"]["paths"]
    assert path["backend"] == {"service": {"name": "t3-code", "port": {"name": "http"}}}
    assert ingress["metadata"]["annotations"] == {
        "traefik.ingress.kubernetes.io/router.entrypoints": "websecure",
        "traefik.ingress.kubernetes.io/router.middlewares": "t3-code-t3-code-https@kubernetescrd",
        "traefik.ingress.kubernetes.io/router.tls": "true"}
    # Traefik's own "wss" for a WebSocket makes T3 Code refuse the paired apps.
    middleware = ai_box.one("Middleware", "t3-code-https")
    assert middleware["spec"] == {"headers": {"customRequestHeaders": {"X-Forwarded-Proto": "https"}}}
    for client in ("local", "tailscale"):
        assert resolve(rule["host"], client) == CLUSTER[client], client


def test_the_agents_come_from_their_vendors():
    start = ai_box.files()["start.sh"]
    for install in ("curl -fsSL https://t3.codes/install.sh | sh",
                    "curl -fsSL https://claude.ai/install.sh | bash",
                    "curl -fsSL https://chatgpt.com/codex/install.sh | CODEX_NON_INTERACTIVE=1 sh",
                    "curl -fsSL https://antigravity.google/cli/install.sh | bash",
                    "npm install -g @opencode/cli@2"):
        assert install in start, install


def test_every_agent_has_the_browser():
    files = ai_box.files()
    codex = tomllib.loads(files["codex.toml"])
    assert codex["mcp_servers"] == {"playwright": {"url": BROWSER}}
    assert codex["features"] == {"apps": False} and codex["allow_login_shell"] is False
    assert codex["projects"] == {"/home/vscode/homelab-t3-code-agent": {"trust_level": "trusted"}}
    assert {"name": "box", "mountPath": "/etc/codex/config.toml", "subPath": "codex.toml",
            "readOnly": True} in container()["volumeMounts"]
    assert json.loads(files["grok-mcp.json"])["mcpServers"] == {"playwright": {"url": BROWSER}}
    assert json.loads(files["opencode.json"])["mcp"]["servers"] == {
        "playwright": {"type": "remote", "url": BROWSER, "oauth": False}}


def test_nothing_of_tahta_is_left_in_the_box():
    """No key, no webhook and no MCP server: the agents share a git repository instead."""
    assert not [name for name in ai_box.env(container()) if "TAHTA" in name or "WAKE" in name]
    files = ai_box.files()
    assert not {"wake.sh", "wake.mjs", "tahta-waiting.sh"} & set(files)
    for name, text in files.items():
        assert "TAHTA" not in text and "tahta.tahta.svc" not in text and "open_session" not in text, name
    assert "wake.mjs" not in files["setup.sh"]
    # A server that was added by hand goes at the next start too.
    start = files["start.sh"]
    for line in ("claude mcp remove -s user tahta", "codex mcp remove tahta", "agy mcp remove tahta",
                 'without .mcpServers.tahta "$HOME/.cursor/mcp.json"',
                 'without .mcp.servers.tahta "$HOME/.config/opencode/opencode.json"'):
        assert line in start, line


@pytest.mark.skipif(not shutil.which("jq") or os.name == "nt", reason="needs jq and a Linux shell")
def test_a_restart_takes_tahta_out_of_settings_and_keeps_the_rest(tmp_path):
    start = ai_box.files()["start.sh"]
    functions = start[start.index("# Writes the box's settings"):start.index("mkdir -p")]
    settings = tmp_path / "mcp.json"
    settings.write_text(json.dumps({"mcpServers": {"tahta": {"command": "x"}, "mine": {"url": "y"}}, "other": 1}))
    box = tmp_path / "box.json"
    box.write_text(json.dumps({"mcpServers": {"playwright": {"url": BROWSER}}}))
    script = f'{functions}\nmerge "{box}" "{settings}"\nwithout .mcpServers.tahta "{settings}"\nwithout .mcpServers.tahta "{tmp_path}/none.json"\n'
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
    assert (result.returncode, result.stderr) == (0, "")
    assert json.loads(settings.read_text()) == {
        "mcpServers": {"mine": {"url": "y"}, "playwright": {"url": BROWSER}}, "other": 1}
    assert not (tmp_path / "none.json").exists()


def test_the_box_keeps_a_clone_of_the_shared_memory_fresh():
    files = ai_box.files()
    start = files["start.sh"]
    # The tool comes with the box, read-only: the repository it saves to holds no code that the box runs.
    assert 'URL = os.environ.get("AGENT_MEMORY_URL") or "https://github.com/barissekerciler/agent-memory"' in files["agent-memory.py"]
    assert 'ln -sf /opt/box/agent-memory.py "$HOME/.local/bin/agent-memory"' in start
    assert "    timeout 240 /opt/box/agent-memory.py sync >/dev/null &\n" in start and "    sleep 300 &\n" in start
    assert start.index("/opt/box/agent-memory.py sync") < start.index("t3 serve &")
    assert "agent-memory/save" not in start and "git clone" not in start
    box = files["box.md"]
    for agent in AGENTS:
        assert f"`{agent}`" in box, agent
    for word in ("`~/agent-memory`", "`AGENTS.md`", "`MEMORY.md`", "`INDEX.md`", "`inbox/<your name>/`",
                 '`agent-memory save "<your name>: <what changed>" <path>...`', "`agent-memory sync`",
                 "`agent-memory log <path>`"):
        assert word in box, word


def test_a_new_thread_of_claude_and_codex_looks_at_the_shared_memory():
    files = ai_box.files()
    look = {"type": "command", "command": "/opt/box/memory-waiting.sh claude", "timeout": 5}
    # Only a new thread: after "resume" and "compact" the agent has heard it.
    assert json.loads(files["claude-managed.json"]) == {
        "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [look]}]}}
    # T3 Code turns hooks off where it needs only a title, so Codex must not pin them on.
    assert tomllib.loads(files["codex-requirements.toml"]) == {"hooks": {
        "managed_dir": "/opt/box",
        "SessionStart": [{"matcher": "startup", "hooks": [
            {**look, "command": "/opt/box/memory-waiting.sh codex"}]}]}}
    for path, name in (("/etc/claude-code/managed-settings.json", "claude-managed.json"),
                       ("/etc/codex/requirements.toml", "codex-requirements.toml")):
        assert {"name": "box", "mountPath": path, "subPath": name,
                "readOnly": True} in container()["volumeMounts"], path


@pytest.mark.skipif(os.name == "nt", reason="needs a Linux shell")
def test_a_new_thread_hears_the_memory_its_mail_and_its_projects(tmp_path):
    """The hook reads the clone as it is, without the network; without a clone nothing is said."""
    script = tmp_path / "look.sh"
    script.write_text(ai_box.files()["memory-waiting.sh"], encoding="utf-8")
    home, work = tmp_path / "home", tmp_path / "work"
    for folder in (home, work / "codeview" / ".git", work / "polymarket-wallets"):
        folder.mkdir(parents=True)

    def look(agent, cwd):
        result = subprocess.run(["bash", str(script), agent], cwd=cwd, capture_output=True, text=True, timeout=20,
                                env={"PATH": os.environ["PATH"], "HOME": str(home)})
        assert (result.returncode, result.stderr) == (0, "")
        return result.stdout

    assert look("claude", work / "codeview") == ""
    memory = home / "agent-memory"
    for folder in ("inbox/claude", "inbox/codex", "codeview", "general", "polymarket"):
        (memory / folder).mkdir(parents=True)
    (memory / "inbox/claude/20261227-1310-codex-a-question.md").write_text("# A question\n", encoding="utf-8")
    (memory / "MEMORY.md").write_text("# Memory\n\n- Answer in the user's language.\n", encoding="utf-8")
    lines = ["- codeview/research/study.md: a study", *(f"- codeview/guides/g{n}.md: guide {n}" for n in range(10)),
             "- codeview/start.md: start here (claude, 2026-12-27)", "- general/guides/video.md: make a video",
             "- polymarket/start.md: polymarket", "- codeviewer/start.md: another project",
             "- a.b/start.md: a dot", "- aXb/start.md: no dot", "- two words/start.md: two words",
             "- -dash/start.md: a dash", "- bad[/start.md: a bracket"]
    (memory / "INDEX.md").write_text("# Index\n\n" + "\n".join(lines) + "\n", encoding="utf-8")

    said = look("claude", work / "codeview")
    assert "Messages that wait in inbox/claude: 1\n  20261227-1310-codex-a-question.md\n" in said
    assert "Read or start none of it before they say so." in said
    assert "- Answer in the user's language.\n" in said
    # The start page first, then the guides: eight lines, and where the rest is.
    shown = [line for line in said.splitlines() if line.startswith("- codeview/")]
    assert shown[0] == "- codeview/start.md: start here (claude, 2026-12-27)" and len(shown) == 8
    assert "study.md" not in said and "  more: grep -F -- '- codeview/' ~/agent-memory/INDEX.md\n" in said
    # The line it offers works as it stands.
    more = subprocess.run(["bash", "-c", "grep -F -- '- codeview/' ~/agent-memory/INDEX.md"], capture_output=True,
                          text=True, env={"PATH": os.environ["PATH"], "HOME": str(home)})
    assert more.stdout.count("\n") == 12 and more.stderr == ""
    # What belongs to no project is always shown, other projects only by their number.
    assert "- general/guides/video.md: make a video\n" in said and "- polymarket/start.md" not in said
    assert "- codeviewer/" not in said
    assert "Every project: codeview (12) -dash (1) a.b (1) aXb (1) bad[ (1) codeviewer (1) general (1) polymarket (1) two words (1)" in said
    # Without mail nothing is said about it. A folder above repositories shows their projects,
    # and a folder named like a project with more words shows that project.
    said = look("codex", work)
    assert "Messages that wait" not in said and "- codeview/start.md: start here (claude, 2026-12-27)\n" in said
    assert "- polymarket/start.md: polymarket\n" in look("codex", work / "polymarket-wallets")
    assert look("no such agent", work) == look("../claude", work) == ""
    # A name is taken as it is written: no pattern, no option, no second word lost.
    for name, other in (("a.b", "aXb"), ("two words", "two"), ("-dash", "dash"), ("bad[", "bad")):
        for folder in (name, other):
            (memory / folder).mkdir(exist_ok=True)
            (work / folder).mkdir(exist_ok=True)
        said = look("codex", work / name)
        assert f"- {name}/start.md: " in said, name
        assert [line for line in said.splitlines() if line.startswith("- ")][-1].startswith(f"- {name}/"), name
    # A name with a quote in it still gives a line that a shell takes.
    (memory / "it's").mkdir()
    (work / "it's").mkdir()
    with (memory / "INDEX.md").open("a", encoding="utf-8") as index:
        index.write("".join(f"- it's/guides/g{n}.md: guide {n}\n" for n in range(9)))
    offered = [line.strip() for line in look("codex", work / "it's").splitlines() if "more: grep" in line and "it" in line]
    assert len(offered) == 1
    more = subprocess.run(["bash", "-c", offered[0].removeprefix("more: ")], capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], "HOME": str(home)})
    assert more.stdout.count("\n") == 9 and more.stderr == ""
    assert "- aXb/start.md: no dot\n" in look("codex", work / "aXb") and "- a.b/" not in look("codex", work / "aXb")


@pytest.mark.skipif(os.name == "nt", reason="needs a Linux shell")
def test_the_look_at_the_memory_stays_short_and_quick(tmp_path):
    """Four hundred projects with long lines, a long memory and much mail: still a page, within the hook's time."""
    script = tmp_path / "look.sh"
    script.write_text(ai_box.files()["memory-waiting.sh"], encoding="utf-8")
    memory, work = tmp_path / "home/agent-memory", tmp_path / "work/p7"
    work.mkdir(parents=True)
    lines = []
    for project in range(400):
        (memory / f"p{project}").mkdir(parents=True)
        lines += [f"- p{project}/guides/g{n}.md: " + "uzun şey " * 200 for n in range(10)]
    (memory / "INDEX.md").write_text("# Index\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    (memory / "MEMORY.md").write_text("# Memory\n" + "- çok önemli bir kural\n" * 5000, encoding="utf-8")
    (memory / "inbox/claude").mkdir(parents=True)
    for number in range(300):
        (memory / f"inbox/claude/20261227-{number:04}-codex-{'x' * 100}.md").write_text("x\n")
    began = time.monotonic()
    result = subprocess.run(["bash", str(script), "claude"], cwd=work, capture_output=True, timeout=20,
                            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")})
    assert (result.returncode, result.stderr) == (0, b"")
    assert time.monotonic() - began < 3
    # Cut by bytes, and still text: no half letter is left.
    said = result.stdout.decode("utf-8")
    assert len(result.stdout) <= 12_000 and "Messages that wait in inbox/claude: 300\n" in said
    assert "- p7/guides/g0.md: uzun şey" in said


@pytest.mark.skipif(os.name == "nt" or not shutil.which("timeout"), reason="needs a Linux shell and timeout")
def test_a_fetch_that_runs_stops_with_the_box(tmp_path):
    """The loop that fetches the shared memory leaves no process behind when the box is told to stop."""
    start = ai_box.files()["start.sh"]
    loop = start[start.index("(\n  # When the box stops"):start.index(") &\n", start.index("(\n  # When the box stops")) + 4]
    tool = tmp_path / "tool"
    tool.write_text(f"#!/bin/sh\nsleep 300 &\necho $$ $! > '{tmp_path}/pids'\nwait\n")
    tool.chmod(0o755)
    script = tmp_path / "start.sh"
    script.write_text(loop.replace("/opt/box/agent-memory.py", str(tool))
                      + "trap 'kill $(jobs -p) 2>/dev/null; wait; exit 0' TERM INT\nsleep 300 &\nwait $!\n")
    box = subprocess.Popen(["bash", str(script)])
    try:
        for _ in range(100):
            if (tmp_path / "pids").exists() and len((tmp_path / "pids").read_text().split()) == 2:
                break
            time.sleep(0.1)
        pids = [int(pid) for pid in (tmp_path / "pids").read_text().split()]
        box.terminate()
        assert box.wait(timeout=10) == 0
        for _ in range(50):
            alive = [pid for pid in pids if Path(f"/proc/{pid}").exists()
                     and "Z" not in Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]]
            if not alive:
                break
            time.sleep(0.1)
        assert alive == []
    finally:
        box.kill()


def test_every_agent_reads_its_own_name():
    files = ai_box.files()
    assert re.findall(r"^(?!#).*\binstructions ([\w-]+)[ ;]", files["start.sh"], re.M) == list(AGENTS)
    assert "`@NAME@`" in files["agent.md"]
    # Antigravity cuts its instructions off at 24,000 bytes.
    assert len((files["agent.md"] + files["box.md"]).encode()) < 24_000
    # The other agents would read an AGENTS.md in the project as well.
    assert "$dir/AGENTS.md" not in files["start.sh"]


def test_the_agents_that_are_off_by_default_are_turned_on():
    seed = json.loads(ai_box.files()["t3-settings.json"])["providerInstances"]
    # Claude and Codex are on by default.
    assert {name for name, row in seed.items() if row == {"driver": name, "enabled": True}} == {
        "antigravity", "cursor", "opencode"}
