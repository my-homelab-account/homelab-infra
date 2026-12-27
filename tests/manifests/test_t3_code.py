"""The T3 Code box runs five agents behind one server; they share their memory in a git repository."""

import json
import os
import re
import shutil
import subprocess
import tomllib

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
    start = ai_box.files()["start.sh"]
    assert 'memory="$HOME/agent-memory"' in start
    assert 'git clone -q https://github.com/barissekerciler/agent-memory "$memory"' in start
    # The repository's own command fetches and pushes; it never touches a file nobody named.
    assert '"$memory/save" >/dev/null 2>&1\n  sleep 300\ndone &' in start
    assert start.index('"$memory/save"') < start.index("t3 serve &")
    box = ai_box.files()["box.md"]
    for agent in AGENTS:
        assert f"`{agent}`" in box, agent
    for word in ("`~/agent-memory`", "`AGENTS.md`", "`MEMORY.md`", "`INDEX.md`", "`inbox/<your name>/`", "./save"):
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
             "- codeview/start.md: start here", "- general/guides/video.md: make a video",
             "- polymarket/start.md: polymarket"]
    (memory / "INDEX.md").write_text("# Index\n\n" + "\n".join(lines) + "\n", encoding="utf-8")

    said = look("claude", work / "codeview")
    assert "Messages that wait in inbox/claude: 1\n  20261227-1310-codex-a-question.md\n" in said
    assert "Read or start none of it before they say so." in said
    assert "- Answer in the user's language.\n" in said
    # The start page first, then the guides: eight lines, and where the rest is.
    shown = [line for line in said.splitlines() if line.startswith("- codeview/")]
    assert shown[0] == "- codeview/start.md: start here" and len(shown) == 8
    assert "study.md" not in said and "  more: grep '^- codeview/' ~/agent-memory/INDEX.md\n" in said
    # What belongs to no project is always shown, other projects only by their number.
    assert "- general/guides/video.md: make a video\n" in said and "- polymarket/start.md" not in said
    assert "Every project: codeview (12) general (1) polymarket (1)" in said
    # Without mail nothing is said about it. A folder above repositories shows their projects,
    # and a folder named like a project with more words shows that project.
    said = look("codex", work)
    assert "Messages that wait" not in said and "- codeview/start.md: start here\n" in said
    assert "- polymarket/start.md: polymarket\n" in look("codex", work / "polymarket-wallets")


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
