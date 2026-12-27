"""agent-memory.py, the tool every agent saves the shared memory repository with.

Two homes stand for two machines, each with its clone of one bare repository.
"""
import datetime
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest


TOOL = Path(__file__).parents[2] / "apps/production/ai-box/base/box/files/agent-memory.py"
HOST = re.sub(r"[^a-z0-9-]", "-", socket.gethostname().split(".")[0].lower()) or "machine"
TODAY = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
# Never a real one: put together here so that no scanner takes it for one.
TOKEN = "gh" + "p_" + "a1B2" * 9

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("git") or not shutil.which("ssh-keygen"),
    reason="needs git, ssh-keygen and a POSIX file system")


class Place:
    """One machine: a home and its clone."""

    def __init__(self, root, name, remote):
        self.home = root / name
        self.repo = self.home / "agent-memory"
        self.remote = remote
        self.home.mkdir()

    def env(self, **more):
        return {"PATH": os.environ["PATH"], "HOME": str(self.home), "AGENT_MEMORY": str(self.repo),
                "AGENT_MEMORY_URL": str(self.remote), "GIT_CONFIG_NOSYSTEM": "1", **more}

    def run(self, *args, cwd=None, **more):
        return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, cwd=cwd,
                              env=self.env(**more), timeout=120)

    def ok(self, *args, **more):
        result = self.run(*args, **more)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    def refused(self, *args, **more):
        result = self.run(*args, **more)
        assert result.returncode == 1, result.stdout + result.stderr
        return result.stderr

    def git(self, *args, check=True):
        result = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=hand", "-c", "user.email=hand@test",
                                 *args], capture_output=True, text=True, env=self.env())
        assert not check or result.returncode == 0, result.stderr
        return result.stdout

    def write(self, path, text, mode=None):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        if mode:
            file.chmod(mode)

    def read(self, path):
        return (self.repo / path).read_text(encoding="utf-8")

    def lines(self):
        return [line for line in self.read("INDEX.md").splitlines() if line.startswith("- ")]


def remote_git(remote, *args):
    result = subprocess.run(["git", "-C", str(remote), *args], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout


def files(remote):
    return remote_git(remote, "ls-tree", "-r", "--name-only", "-z", "main").split("\0")[:-1]


def show(remote, path):
    return remote_git(remote, "show", f"main:{path}")


@pytest.fixture
def places(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    seed = Place(tmp_path, "seed", remote)
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed.repo)], check=True)
    seed.write(".gitignore", "*.mine\n")
    seed.write("AGENTS.md", "# Rules\n")
    for name in ("claude", "codex", "baris"):
        seed.write(f"inbox/{name}/.gitkeep", "")
    seed.write("p/notes/shared.md", "# Shared\n\n" + "".join(f"line {number}\n" for number in range(1, 11)))
    seed.git("add", "-A")
    seed.git("commit", "-q", "-m", "seed")
    seed.git("push", "-q", str(remote), "main")
    one, two = Place(tmp_path, "one", remote), Place(tmp_path, "two", remote)
    assert "nothing new" in one.ok("sync") and "nothing new" in two.ok("sync")
    return one, two, remote


def test_a_save_commits_only_the_named_path_under_the_agents_name(places):
    one, _, remote = places
    one.write("p/guides/one.md", "# How one works\n\ntext\n")
    one.write("p/guides/two.md", "# Two\n")
    out = one.ok("save", "claude: how one works", "p/guides/one.md")
    assert f"saved 1 file as claude@{HOST}, signed" in out
    assert "p/guides/one.md" in files(remote) and "p/guides/two.md" not in files(remote)
    assert remote_git(remote, "log", "-1", "--format=%an <%ae> %cn %s", "main").strip() == (
        f"claude <claude@{HOST}> claude claude: how one works")
    assert f"- p/guides/one.md: How one works (claude, {TODAY})" in show(remote, "INDEX.md").splitlines()
    assert show(remote, "signers").startswith(f'claude@{HOST} namespaces="git" ssh-ed25519 ')
    # The folder holds nothing of git's own: the other file waits, and that is all.
    assert one.git("status", "--porcelain") == "?? p/guides/two.md\n"
    assert one.git("rev-parse", "main").strip() == remote_git(remote, "rev-parse", "main").strip()
    assert f"claude: how one works  [claude, signed by claude@{HOST}]" in one.ok("log", "-n", "1")
    # The seed came in without this tool.
    assert "seed  [hand, not signed]" in one.ok("log")


def test_each_agent_signs_with_a_key_of_its_own(places):
    one, two, remote = places
    one.write("p/a.md", "# A\n")
    one.ok("save", "claude: a", "p/a.md")
    one.write("p/b.md", "# B\n")
    one.ok("save", "codex: b", "p/b.md")
    two.write("p/c.md", "# C\n")
    two.ok("save", "claude: c", "p/c.md")
    signers = show(remote, "signers").splitlines()
    # Two machines of the same name here, so claude has two keys.
    assert len(signers) == len(set(signers)) == 3
    assert sorted(line.split()[0] for line in signers) == [f"claude@{HOST}", f"claude@{HOST}", f"codex@{HOST}"]
    assert (one.home / ".ssh/agent-memory/codex").stat().st_mode & 0o077 == 0
    two.ok("sync")
    log = two.ok("log", "-n", "3")
    assert log.count(f"signed by claude@{HOST}]") == 2 and f"[codex, signed by codex@{HOST}]" in log
    assert f"- p/b.md: B (codex, {TODAY})" in two.lines()


def test_a_commit_under_another_agents_name_shows(places):
    one, _, _ = places
    one.write("p/a.md", "# A\n")
    one.ok("save", "codex: a", "p/a.md")
    one.write("p/b.md", "# B\n")
    key = one.home / ".ssh/agent-memory/codex"
    one.git("add", "p/b.md")
    one.git("-c", "user.name=claude", "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit", "-q", "-S",
            "-m", "claude: b")
    one.git("push", "-q", "origin", "main")
    assert f"claude: b  [claude, signed by codex@{HOST}, not by claude]" in one.ok("log", "-n", "1")


def test_what_a_file_is_comes_from_its_title_or_from_about(places):
    one, _, remote = places
    one.write("p/data/prices.tsv", "day\tprice\n")
    assert "say what it is" in one.refused("save", "claude: prices", "p/data/prices.tsv")
    assert "p/data/prices.tsv" not in files(remote)
    one.ok("save", "claude: prices", "--about", "Prices,  one row a day", "p/data/prices.tsv")
    assert f"- p/data/prices.tsv: Prices, one row a day (claude, {TODAY})" in one.lines()
    # The next agent changes it: the words stay, the name is the new one.
    one.write("p/data/prices.tsv", "day\tprice\n1\t2\n")
    one.ok("save", "codex: one more day", "p/data/prices.tsv")
    assert f"- p/data/prices.tsv: Prices, one row a day (codex, {TODAY})" in one.lines()
    # Only new words.
    one.ok("save", "claude: say it better", "--about=Daily prices", "p/data/prices.tsv")
    assert f"- p/data/prices.tsv: Daily prices (claude, {TODAY})" in one.lines()
    assert "nothing new" in one.ok("save", "claude: say it better", "--about=Daily prices", "p/data/prices.tsv")
    # One line for a folder of many files.
    one.write("p/data/2026-12-27.tsv", "1\n")
    one.ok("save", "codex: a file a day", "--about", "One file a day", "p/data")
    assert [line for line in one.lines() if "p/data" in line] == [f"- p/data/: One file a day (codex, {TODAY})"]
    one.write("p/data/2026-12-28.tsv", "2\n")
    one.ok("save", "claude: the next day", "p/data/2026-12-28.tsv")
    assert [line for line in one.lines() if "p/data" in line] == [f"- p/data/: One file a day (claude, {TODAY})"]
    assert "--about describes one path" in one.refused("save", "claude: x", "--about", "x", "p/data", "p/notes")
    # A Markdown file without a title.
    one.write("p/bare.md", "no title\n")
    assert "`# Title`" in one.refused("save", "claude: bare", "p/bare.md")


def test_a_deleted_file_and_a_deleted_folder_lose_their_lines(places):
    one, _, remote = places
    for name in ("a", "b", "c"):
        one.write(f"p/old/{name}.md", f"# {name}\n")
    one.write("p/keep.md", "# Keep\n")
    one.ok("save", "claude: four files", "p/old", "p/keep.md")
    assert len(one.lines()) == 5
    (one.repo / "p/old/a.md").unlink()
    one.ok("save", "claude: a is gone", "p/old/a.md")
    assert "p/old/a.md" not in files(remote) and not [line for line in one.lines() if "old/a.md" in line]
    shutil.rmtree(one.repo / "p/old")
    assert "saved 2 files" in one.ok("save", "claude: the folder is gone", "p/old")
    assert [line.split(":")[0] for line in one.lines()] == ["- p/keep.md", "- p/notes/shared.md"]
    assert not [path for path in files(remote) if path.startswith("p/old")]
    assert "no such file" in one.refused("save", "claude: x", "p/never.md")


def test_two_machines_add_files_and_both_arrive(places):
    one, two, remote = places
    one.write("p/a.md", "# A\n")
    two.write("p/b.md", "# B\n")
    one.ok("save", "claude: a", "p/a.md")
    two.ok("save", "codex: b", "p/b.md")
    assert {"p/a.md", "p/b.md"} <= set(files(remote))
    assert two.read("p/a.md") == "# A\n"
    wanted = [f"- p/a.md: A (claude, {TODAY})", f"- p/b.md: B (codex, {TODAY})"]
    assert [line for line in show(remote, "INDEX.md").splitlines() if line.startswith("- p/a") or line.startswith("- p/b")] == wanted
    assert "fetched what others saved: 3 files" in one.ok("sync")
    assert one.lines() == two.lines()
    assert one.git("status", "--porcelain") == two.git("status", "--porcelain") == ""


def test_changes_in_different_parts_end_up_in_one_file(places):
    one, two, remote = places
    one.write("p/notes/shared.md", one.read("p/notes/shared.md").replace("line 1\n", "line 1, by one\n"))
    two.write("p/notes/shared.md", two.read("p/notes/shared.md").replace("line 10\n", "line 10, by two\n"))
    one.ok("save", "claude: the first line", "p/notes/shared.md")
    out = two.ok("save", "codex: the last line", "p/notes/shared.md")
    assert "both changes are saved: p/notes/shared.md" in out
    text = show(remote, "p/notes/shared.md")
    assert "line 1, by one\n" in text and "line 10, by two\n" in text and "<<<<<<<" not in text
    assert two.read("p/notes/shared.md") == text
    assert two.git("status", "--porcelain") == ""


def test_the_same_line_changed_twice_keeps_both_versions(places):
    one, two, remote = places
    one.write("p/notes/shared.md", "# Shared\n\nby one\n")
    two.write("p/notes/shared.md", "# Shared\n\nby two\n")
    one.ok("save", "claude: mine", "p/notes/shared.md")
    out = two.ok("save", "codex: mine", "p/notes/shared.md")
    assert "their version is the file now" in out and "p/notes/shared.md.mine" in out and "nothing new" in out
    assert two.read("p/notes/shared.md") == show(remote, "p/notes/shared.md") == "# Shared\n\nby one\n"
    assert two.read("p/notes/shared.md.mine") == "# Shared\n\nby two\n"
    assert two.git("status", "--porcelain") == ""
    assert remote_git(remote, "log", "--format=%s", "main").splitlines()[0] == "claude: mine"
    # Once more, before the first .mine was dealt with: it is not written over.
    one.write("p/notes/shared.md", "# Shared\n\nby one, again\n")
    two.write("p/notes/shared.md", "# Shared\n\nby two, again\n")
    one.ok("save", "claude: again", "p/notes/shared.md")
    assert "p/notes/shared.md.2.mine" in two.ok("save", "codex: again", "p/notes/shared.md")
    assert two.read("p/notes/shared.md.mine") == "# Shared\n\nby two\n"
    assert two.read("p/notes/shared.md.2.mine") == "# Shared\n\nby two, again\n"
    assert two.read("p/notes/shared.md") == "# Shared\n\nby one, again\n"
    assert "delete it" in two.refused("save", "codex: x", "p/notes/shared.md.mine")
    assert not [path for path in files(remote) if path.endswith(".mine")]


def test_a_fetch_leaves_a_file_alone_that_is_edited_here(places):
    one, two, remote = places
    edited = two.read("p/notes/shared.md").replace("line 10\n", "line 10, by two\n")
    two.write("p/notes/shared.md", edited)
    two.write("p/draft.md", "# Draft\n")
    one.write("p/notes/shared.md", one.read("p/notes/shared.md").replace("line 1\n", "line 1, by one\n"))
    one.write("p/new.md", "# New\n")
    one.ok("save", "claude: the first line", "p")
    out = two.ok("sync")
    assert "fetched what others saved" in out
    # Not a line of it changed, and no conflict markers: the edit is still only here.
    assert two.read("p/notes/shared.md") == edited
    assert two.read("p/new.md") == "# New\n" and two.read("p/draft.md") == "# Draft\n"
    assert two.git("status", "--porcelain") == " M p/notes/shared.md\n?? p/draft.md\n"
    assert two.git("rev-parse", "main") == remote_git(remote, "rev-parse", "main")
    assert not (two.repo / ".git/rebase-merge").exists() and two.git("stash", "list") == ""
    # Fetching again changes nothing; saving puts both changes together.
    two.ok("sync")
    assert two.read("p/notes/shared.md") == edited
    assert "both changes" in two.ok("save", "codex: the last line", "p/notes/shared.md")
    text = show(remote, "p/notes/shared.md")
    assert "line 1, by one\n" in text and "line 10, by two\n" in text
    assert two.git("status", "--porcelain") == "?? p/draft.md\n"


def test_a_file_written_whole_from_an_old_copy_before_the_fetch_keeps_what_the_others_saved(places):
    """An agent read the file, others changed it, and the agent writes all of it back with one line more
    before the clone fetched. After the fetch the tool cannot know what an editor read: there the
    editor has to look at the file again, which its changed time tells it."""
    one, two, remote = places
    old = two.read("p/notes/shared.md")
    one.write("p/notes/shared.md", old.replace("line 1\n", "line 1, by one\n"))
    one.ok("save", "claude: the first line", "p/notes/shared.md")
    two.write("p/notes/shared.md", old + "line 11, by two\n")
    two.ok("sync")
    two.ok("save", "codex: one more line", "p/notes/shared.md")
    text = show(remote, "p/notes/shared.md")
    assert "line 1, by one\n" in text and text.endswith("line 11, by two\n")


def test_deleted_here_and_changed_there_comes_back(places):
    one, two, remote = places
    (two.repo / "p/notes/shared.md").unlink()
    one.write("p/notes/shared.md", "# Shared\n\nnew\n")
    one.ok("save", "claude: new text", "p/notes/shared.md")
    out = two.ok("save", "codex: not needed", "p/notes/shared.md")
    assert "so they are back: p/notes/shared.md" in out
    assert two.read("p/notes/shared.md") == show(remote, "p/notes/shared.md") == "# Shared\n\nnew\n"


def test_changed_here_and_deleted_there_keeps_the_version_of_here(places):
    one, two, remote = places
    (one.repo / "p/notes/shared.md").unlink()
    one.ok("save", "claude: not needed", "p/notes/shared.md")
    two.write("p/notes/shared.md", "# Shared\n\nstill needed\n")
    out = two.ok("save", "codex: more", "p/notes/shared.md")
    assert "deleted these while you changed them" in out and "p/notes/shared.md.mine" in out
    assert "p/notes/shared.md" not in files(remote) and not (two.repo / "p/notes/shared.md").exists()
    assert two.read("p/notes/shared.md.mine") == "# Shared\n\nstill needed\n"
    # Made again from it.
    (two.repo / "p/notes/shared.md.mine").rename(two.repo / "p/notes/shared.md")
    two.ok("save", "codex: needed after all", "p/notes/shared.md")
    assert show(remote, "p/notes/shared.md") == "# Shared\n\nstill needed\n"


def test_a_file_in_the_way_of_a_folder_moves_aside(places):
    one, two, _ = places
    two.write("p/topic", "notes of two\n")
    one.write("p/topic/inner.md", "# Inner\n")
    one.ok("save", "claude: inner", "p/topic")
    assert "p/topic -> p/topic.mine" in two.ok("sync")
    assert two.read("p/topic/inner.md") == "# Inner\n" and two.read("p/topic.mine") == "notes of two\n"
    assert two.git("status", "--porcelain") == ""


def test_an_edit_made_while_the_fetch_runs_stays(places, tmp_path):
    """The tool decides that a file is not edited here, and an editor writes it before the tool does."""
    one, two, remote = places
    old = two.read("p/notes/shared.md")
    one.write("p/notes/shared.md", old.replace("line 1\n", "line 1, by one\n"))
    one.ok("save", "claude: the first line", "p/notes/shared.md")
    # A git that writes the file, once, when the tool asks it for a file's content.
    edited = old.replace("line 10\n", "line 10, by an editor\n")
    (tmp_path / "bin").mkdir()
    (tmp_path / "edited").write_text(edited)
    shim = tmp_path / "bin/git"
    shim.write_text(f"""#!/bin/sh
case " $* " in *" cat-file --filters "*)
  [ -e '{tmp_path}/done' ] || {{ : > '{tmp_path}/done'; cp '{tmp_path}/edited' '{two.repo}/p/notes/shared.md'; }} ;;
esac
exec '{shutil.which("git")}' "$@"
""")
    shim.chmod(0o755)
    two.ok("sync", PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    assert (tmp_path / "done").exists()
    assert two.read("p/notes/shared.md") == edited
    assert two.git("status", "--porcelain") == " M p/notes/shared.md\n"
    assert not list(two.repo.rglob("*.mine"))
    two.ok("save", "codex: the last line", "p/notes/shared.md")
    text = show(remote, "p/notes/shared.md")
    assert "line 1, by one\n" in text and "line 10, by an editor\n" in text


def test_a_file_written_where_a_folder_stood_while_the_fetch_runs_stays(places, tmp_path):
    """A folder stands where the remote has a file. Before the tool moves it aside, an editor makes it a file."""
    one, two, remote = places
    one.write("p/topic.md", "# Topic, as one saved it\n")
    one.ok("save", "claude: a topic", "p/topic.md")
    two.write("p/topic.md/child.md", "# Child\n")
    (tmp_path / "bin").mkdir()
    shim = tmp_path / "bin/git"
    shim.write_text(f"""#!/bin/sh
case " $* " in *" cat-file --filters --path=p/topic.md "*)
  [ -e '{tmp_path}/done' ] || {{ : > '{tmp_path}/done'; rm -r '{two.repo}/p/topic.md'
    printf '# Topic, as an editor wrote it\\n' > '{two.repo}/p/topic.md'; }} ;;
esac
exec '{shutil.which("git")}' "$@"
""")
    shim.chmod(0o755)
    two.ok("sync", PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    assert (tmp_path / "done").exists()
    assert two.read("p/topic.md") == "# Topic, as an editor wrote it\n"
    assert two.git("status", "--porcelain") == " M p/topic.md\n"
    # It is an edit like any other: saved, it meets what one saved.
    out = two.ok("save", "codex: a topic", "p/topic.md")
    assert "p/topic.md.mine" in out and two.read("p/topic.md.mine") == "# Topic, as an editor wrote it\n"
    assert show(remote, "p/topic.md") == two.read("p/topic.md") == "# Topic, as one saved it\n"


def test_what_another_session_writes_while_the_fetch_runs_is_not_in_the_save(places, tmp_path):
    """The files are read before the fetch, which takes its time: what is written during it is not saved."""
    one, _, remote = places
    one.write("p/a.md", "# A\n\nas claude wrote it\n")
    (tmp_path / "bin").mkdir()
    shim = tmp_path / "bin/git"
    shim.write_text(f"""#!/bin/sh
case " $* " in *" fetch "*)
  printf '# A\\n\\nas another session wrote it later\\n' > '{one.repo}/p/a.md'; : > '{tmp_path}/done' ;;
esac
exec '{shutil.which("git")}' "$@"
""")
    shim.chmod(0o755)
    one.ok("save", "claude: a", "p/a.md", PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    assert (tmp_path / "done").exists()
    assert show(remote, "p/a.md") == "# A\n\nas claude wrote it\n"
    assert one.read("p/a.md") == "# A\n\nas another session wrote it later\n"
    assert one.git("status", "--porcelain") == " M p/a.md\n"


def test_an_edit_that_was_given_up_leaves_no_trace(places):
    """The version an edit began from is forgotten with the edit, so a later change is not taken for it."""
    one, two, remote = places
    old = two.read("p/notes/shared.md")
    two.write("p/notes/shared.md", old.replace("line 10\n", "line 10, by two\n"))
    one.write("p/notes/shared.md", old.replace("line 1\n", "line 1, by one\n"))
    one.ok("save", "claude: the first line", "p/notes/shared.md")
    two.ok("sync")
    assert "p/notes/shared.md" in (two.repo / ".git/agent-memory/base.json").read_text()
    # Two gives the edit up and takes what the remote has; nothing new comes from there.
    two.write("p/notes/shared.md", show(remote, "p/notes/shared.md"))
    two.ok("sync")
    assert (two.repo / ".git/agent-memory/base.json").read_text() == "{}"
    # Putting the old text back on purpose is then a change like any other.
    two.write("p/notes/shared.md", old)
    out = two.ok("save", "codex: the first line as it was", "p/notes/shared.md")
    assert "both changes" not in out and "saved 1 file" in out
    assert show(remote, "p/notes/shared.md") == old == two.read("p/notes/shared.md")


def test_a_save_takes_the_files_as_they_were_when_it_began(places):
    """The first push fails, and before the second another session writes the file: that is not in the save."""
    one, _, remote = places
    one.write("p/a.md", "# A\n\nas claude wrote it\n")
    hook = one.repo / ".git/hooks/pre-push"
    hook.write_text(f"""#!/bin/sh
[ -e '{one.home}/first' ] && exit 0
: > '{one.home}/first'
printf '# A\\n\\nas another session wrote it later\\n' > '{one.repo}/p/a.md'
exit 1
""")
    hook.chmod(0o755)
    one.ok("save", "claude: a", "p/a.md")
    assert (one.home / "first").exists()
    assert show(remote, "p/a.md") == "# A\n\nas claude wrote it\n"
    assert one.read("p/a.md") == "# A\n\nas another session wrote it later\n"
    assert one.git("status", "--porcelain") == " M p/a.md\n"


def test_a_file_and_a_folder_of_one_name(places):
    """git would silently take a file away to make room for a folder of its name; the tool never does."""
    one, two, remote = places
    one.write("p/topic.md", "# Topic, a file\n")
    one.ok("save", "claude: a file", "p/topic.md")
    # Two made a folder of that name meanwhile: the remote's file comes, the folder moves aside.
    two.write("p/topic.md/child.md", "# Child\n")
    said = two.run("save", "codex: a child", "p/topic.md/child.md")
    assert said.returncode == 1 and "p/topic.md -> p/topic.md.mine" in said.stdout
    assert "p/topic.md is a file in the repository" in said.stderr
    assert show(remote, "p/topic.md") == two.read("p/topic.md") == "# Topic, a file\n"
    assert two.read("p/topic.md.mine/child.md") == "# Child\n"
    shutil.rmtree(two.repo / "p/topic.md.mine")
    # On purpose: the file goes only when it is named too.
    (two.repo / "p/topic.md").unlink()
    two.write("p/topic.md/child.md", "# Child\n")
    assert "p/topic.md is a file in the repository" in two.refused("save", "codex: a child", "p/topic.md/child.md")
    assert "p/topic.md" in files(remote)
    two.ok("save", "codex: a folder instead of the file", "p/topic.md")
    assert "p/topic.md/child.md" in files(remote) and "p/topic.md" not in files(remote)
    assert [line.split(": ")[0] for line in two.lines() if "topic" in line] == ["- p/topic.md/child.md"]
    # The other way round, on purpose: a file where the remote has a folder takes its place.
    one.ok("sync")
    shutil.rmtree(one.repo / "p/topic.md")
    one.write("p/topic.md", "# Topic, a file again\n")
    one.ok("save", "claude: a file again", "p/topic.md")
    assert "p/topic.md" in files(remote) and "p/topic.md/child.md" not in files(remote)
    # Not on purpose: while one saves the file p/new, two saves a file below a folder of that name.
    two.write("p/new/child.md", "# Child of new\n")
    hook = one.repo / ".git/hooks/pre-push"
    variables = " ".join(f"{key}='{value}'" for key, value in two.env().items())
    hook.write_text(f"""#!/bin/sh
[ -e '{one.home}/first' ] && exit 0
: > '{one.home}/first'
env -i {variables} '{sys.executable}' '{TOOL}' save 'codex: a child of new' p/new/child.md >/dev/null
""")
    hook.chmod(0o755)
    one.write("p/new", "# New, a file\n")
    said = one.run("save", "claude: new", "--about", "New", "p/new")
    assert said.returncode == 1 and "p/new cannot be saved: it is a folder in the repository" in said.stderr
    assert "p/new -> p/new.mine" in said.stdout
    assert show(remote, "p/new/child.md") == one.read("p/new/child.md") == "# Child of new\n"
    assert one.read("p/new.mine") == "# New, a file\n" and "p/new" not in files(remote)


def test_a_link_does_not_lead_out_of_the_clone(places, tmp_path):
    one, _, remote = places
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.md").write_text("# Private\n")
    (one.repo / "p/out").symlink_to(outside)
    before = remote_git(remote, "rev-parse", "main")
    assert "a link, or below one" in one.refused("save", "claude: out", "p/out/private.md")
    assert "a link, or below one" in one.refused("save", "claude: out", "p/out")
    assert "a link, or below one" in one.refused("save", "claude: out", "p")
    assert remote_git(remote, "rev-parse", "main") == before
    # A link where others saved a folder moves aside, and what it points at is not touched.
    (one.repo / "p/out").unlink()
    (one.repo / "p/there").symlink_to(outside)
    _, two, _ = places
    two.write("p/there/private.md", "# Not private\n")
    two.ok("save", "codex: there", "p/there")
    assert "p/there -> p/there.mine" in one.ok("sync")
    assert one.read("p/there/private.md") == "# Not private\n"
    assert (outside / "private.md").read_text() == "# Private\n"


def test_the_log_takes_no_entry_from_inside_a_message(places):
    one, _, _ = places
    one.write("p/a.md", "# A\n")
    assert "start the message with your name" in one.refused("save", "claude: a\x1e\x1fb", "p/a.md")
    one.git("add", "p/a.md")
    forged = "claude: a\x00G\x00codex@other\x00codex\x002026-01-01 00:00\x00codex: never saved"
    for separator in ("\x1e", "\x1f"):
        forged = forged.replace("\x00", separator)
        one.git("commit", "-q", "--allow-empty", "-m", forged)
    one.git("push", "-q", "origin", "main")
    log = one.ok("log", "-n", "2").splitlines()
    assert len(log) == 2 and all(line.endswith("[hand, not signed]") for line in log)


def test_what_a_killed_run_left_behind_does_not_block(places):
    one, _, remote = places
    state = one.repo / ".git/agent-memory"
    (state / "index.lock").write_text("")
    (state / "new-left").write_text("x")
    one.write("p/a.md", "# A\n")
    one.ok("save", "claude: a", "p/a.md")
    assert "p/a.md" in files(remote) and not (state / "new-left").exists()
    # Killed with a file in its hand: the file goes back to its place.
    text = one.read("p/notes/shared.md")
    (one.repo / "p/notes/shared.md").rename(state / "taken-7-1")
    (state / "taken-7-1.path").write_text("p/notes/shared.md")
    one.ok("sync")
    assert one.read("p/notes/shared.md") == text and one.git("status", "--porcelain") == ""
    assert not list(state.glob("taken*"))
    # Its folder became a file meanwhile: that moves aside. And where a new file stands, it goes beside it.
    (one.repo / "p/a.md").rename(state / "taken-7-1")
    (state / "taken-7-1.path").write_text("p/a.md")
    (one.repo / "p/notes/shared.md").rename(state / "taken-7-2")
    (state / "taken-7-2.path").write_text("p/notes/shared.md")
    shutil.rmtree(one.repo / "p")
    one.write("p", "a file where the folder was\n")
    out = one.ok("sync")
    assert "p -> p.mine" in out and one.read("p.mine") == "a file where the folder was\n"
    assert one.read("p/notes/shared.md") == text and one.read("p/a.md") == "# A\n"
    (one.repo / "p.mine").unlink()
    (one.repo / "p/a.md").rename(state / "taken-7-1")
    (state / "taken-7-1.path").write_text("p/a.md")
    one.write("p/a.md", "# A, written again\n")
    assert "p/a.md -> p/a.md.mine" in one.ok("sync")
    assert one.read("p/a.md") == "# A, written again\n" and one.read("p/a.md.mine") == "# A\n"
    (one.repo / "p/a.md.mine").unlink()
    one.write("p/a.md", "# A\n")
    # What cannot go back is kept, under a name that the next run does not write over.
    (one.repo / "p/a.md").rename(state / "taken-7-1")
    out = one.ok("sync")
    kept = [path for path in state.glob("kept-*") if not path.name.endswith(".path")]
    assert len(kept) == 1 and kept[0].read_text() == "# A\n" and str(kept[0]) in out
    one.write("p/notes/shared.md", text + "one more line\n")
    one.ok("save", "claude: one more line", "p/notes/shared.md")
    assert kept[0].read_text() == "# A\n" and not list(state.glob("taken*"))


def test_line_ends_of_another_machine_are_no_change(places):
    """An editor on Windows writes CRLF; the repository holds LF."""
    one, two, remote = places
    two.git("config", "core.autocrlf", "true")
    old = two.read("p/notes/shared.md")
    (two.repo / "p/notes/shared.md").write_bytes(
        old.replace("line 10\n", "line 10, by two\n").replace("\n", "\r\n").encode())
    one.write("p/notes/shared.md", old.replace("line 1\n", "line 1, by one\n"))
    one.ok("save", "claude: the first line", "p/notes/shared.md")
    out = two.ok("save", "codex: the last line", "p/notes/shared.md")
    assert "both changes are saved" in out and not list(two.repo.rglob("*.mine"))
    text = show(remote, "p/notes/shared.md")
    assert "line 1, by one\n" in text and "line 10, by two\n" in text and "\r" not in text
    assert two.git("status", "--porcelain") == ""


def test_a_name_is_taken_as_it_is_written(places):
    one, _, remote = places
    one.write("p/data/*.md", "# Star\n")
    one.write("p/data/other.md", "# Other\n")
    one.write("p/notes/café notes.md", "# Café\n")
    one.write("-p/[x]/two words.md", "# Two words\n")
    one.ok("save", "claude: a star", "p/data/*.md")
    assert "p/data/*.md" in files(remote) and "p/data/other.md" not in files(remote)
    one.ok("save", "claude: names", "p/notes/café notes.md", "--", "-p")
    assert {"p/notes/café notes.md", "-p/[x]/two words.md"} <= set(files(remote))
    assert f"- p/notes/café notes.md: Café (claude, {TODAY})" in one.lines()
    assert f"- -p/[x]/two words.md: Two words (claude, {TODAY})" in one.lines()
    # From a folder inside, as git takes it.
    one.write("p/notes/here.md", "# Here\n")
    one.ok("save", "claude: here", "here.md", cwd=one.repo / "p/notes")
    assert "p/notes/here.md" in files(remote)
    one.write("p/bad: name.md", "# Bad\n")
    assert "without ': '" in one.refused("save", "claude: bad", "p/bad: name.md")
    assert "not a path inside" in one.refused("save", "claude: out", "../elsewhere.md")
    assert "not a path inside" in one.refused("save", "claude: git", ".git/config")
    assert "not the whole repository" in one.refused("save", "claude: all", ".")


def test_nothing_is_saved_while_the_remote_is_away(places):
    one, _, remote = places
    one.write("p/a.md", "# A\n")
    before = one.git("rev-parse", "main")
    away = remote.with_name("away.git")
    remote.rename(away)
    assert "could not fetch, so nothing was saved" in one.refused("save", "claude: a", "p/a.md")
    assert "could not fetch" in one.refused("sync")
    assert one.git("rev-parse", "main") == before and one.git("status", "--porcelain") == "?? p/a.md\n"
    away.rename(remote)
    one.ok("save", "claude: a", "p/a.md")
    assert "p/a.md" in files(remote)


def test_a_push_that_the_remote_refuses_is_no_save(places):
    one, _, remote = places
    hook = remote / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho not today >&2\nexit 1\n")
    hook.chmod(0o755)
    one.write("p/a.md", "# A\n")
    before = one.git("rev-parse", "main")
    assert "could not push, so nothing was saved" in one.refused("save", "claude: a", "p/a.md")
    assert one.git("rev-parse", "main") == before and one.git("status", "--porcelain") == "?? p/a.md\n"
    hook.unlink()
    one.ok("save", "claude: a", "p/a.md")


def test_what_was_done_by_hand_in_the_clone(places):
    one, _, remote = places
    one.write("p/a.md", "# A\n")
    # Staged and committed by hand: the commit is taken back, the file stays and is saved as the agent's.
    one.git("add", "p/a.md")
    one.git("commit", "-q", "-m", "by hand")
    out = one.ok("sync")
    assert "a commit made by hand in this folder was taken back (by hand)" in out
    assert one.git("rev-parse", "main") == remote_git(remote, "rev-parse", "main")
    assert one.git("status", "--porcelain") == "?? p/a.md\n"
    one.ok("save", "claude: a", "p/a.md")
    assert remote_git(remote, "log", "--format=%an %s", "main").splitlines()[:2] == ["claude claude: a", "hand seed"]
    # Staged only: the save still takes just the named path.
    one.write("p/b.md", "# B\n")
    one.write("p/c.md", "# C\n")
    one.git("add", "-A")
    one.ok("save", "claude: b", "p/b.md")
    assert "p/b.md" in files(remote) and "p/c.md" not in files(remote)
    assert one.git("status", "--porcelain") == "?? p/c.md\n"
    # A git command that stopped half way.
    (one.repo / ".git/MERGE_HEAD").write_text(one.git("rev-parse", "main"))
    assert "run `git merge --abort` there" in one.refused("save", "claude: c", "p/c.md")
    (one.repo / ".git/MERGE_HEAD").unlink()
    one.git("checkout", "-q", "-b", "other")
    assert "not on the branch main" in one.refused("sync")
    one.git("checkout", "-q", "main")
    one.ok("save", "claude: c", "p/c.md")


def test_a_folder_pushed_by_hand_where_the_index_belongs_stops_the_saves(places):
    one, two, remote = places
    one.write("p/a.md", "# A\n")
    one.ok("save", "claude: a", "p/a.md")
    two.ok("sync")
    two.git("rm", "-q", "INDEX.md")
    two.write("INDEX.md/child.md", "# Child\n")
    two.git("add", "INDEX.md/child.md")
    two.git("commit", "-q", "-m", "hand: a folder where the index was")
    two.git("push", "-q", "origin", "main")
    before = remote_git(remote, "rev-parse", "main")
    one.ok("sync")
    one.write("p/b.md", "# B\n")
    assert "the repository holds INDEX.md/child.md" in one.refused("save", "claude: b", "p/b.md")
    assert remote_git(remote, "rev-parse", "main") == before and one.read("p/b.md") == "# B\n"


def test_a_run_that_was_killed_is_finished_by_the_next(places):
    one, two, remote = places
    one.write("p/notes/shared.md", "# Shared\n\nnew\n")
    one.write("p/a.md", "# A\n")
    one.ok("save", "claude: new", "p")
    # Killed after the first file was written, before the clone was moved on.
    two.write("p/notes/shared.md", "# Shared\n\nnew\n")
    two.ok("sync")
    assert two.git("status", "--porcelain") == "" and two.read("p/a.md") == "# A\n"
    assert (two.repo / ".git/agent-memory/base.json").read_text() == "{}"
    # Killed after the clone was moved on, before git's list of files was.
    one.write("p/b.md", "# B\n")
    one.ok("save", "claude: b", "p/b.md")
    two.git("fetch", "-q")
    two.write("p/b.md", "# B\n")
    two.write("INDEX.md", show(remote, "INDEX.md"))
    two.git("update-ref", "refs/heads/main", "refs/remotes/origin/main")
    assert two.git("status", "--porcelain") != ""
    two.ok("sync")
    assert two.git("status", "--porcelain") == ""
    # The index is the tool's: an edit of it by hand does not stay.
    two.write("INDEX.md", "mine\n")
    two.ok("sync")
    assert two.read("INDEX.md") == show(remote, "INDEX.md")


def test_one_at_a_time_in_a_clone(places):
    import fcntl
    one, _, remote = places
    one.write("p/a.md", "# A\n")
    with open(one.repo / ".git/agent-memory/lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert "another agent-memory has been working" in one.refused("save", "claude: a", "p/a.md", AGENT_MEMORY_WAIT="1")
        assert "p/a.md" not in files(remote)
    one.ok("save", "claude: a", "p/a.md")


def test_saves_at_the_same_moment_all_arrive(places):
    one, two, remote = places
    failures = []

    def work(place, agent, count):
        for number in range(count):
            place.write(f"p/{agent}/{number}.md", f"# {agent} {number}\n")
            result = place.run("save", f"{agent}: file {number}", f"p/{agent}/{number}.md")
            if result.returncode:
                failures.append(result.stderr)

    # Two machines, and two agents in the one clone of the first.
    threads = [threading.Thread(target=work, args=args) for args in
               ((one, "claude", 3), (one, "codex", 3), (two, "baris", 3))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    saved = [path for path in files(remote) if re.fullmatch(r"p/(claude|codex|baris)/\d\.md", path)]
    assert len(saved) == 9
    index = [line for line in show(remote, "INDEX.md").splitlines() if line.startswith("- ")]
    assert len(index) == len(set(index)) == 10
    for agent in ("claude", "codex", "baris"):
        assert len([line for line in index if line.endswith(f"({agent}, {TODAY})")]) == 3
    one.ok("sync")
    assert one.ok("log", "-n", "9").count(", signed by ") == 9
    assert one.git("status", "--porcelain") == ""


def test_what_is_refused(places):
    one, _, remote = places
    before = remote_git(remote, "rev-parse", "main")
    one.write("p/a.md", "# A\n")
    assert "start the message with your name" in one.refused("save", "what changed", "p/a.md")
    assert "start the message with your name" in one.refused("save", "claude: two\nlines", "p/a.md")
    assert "nobody here is called claud; the names are: baris, claude, codex" in one.refused("save", "claud: a", "p/a.md")
    assert "name the files" in one.refused("save", "claude: a")
    assert "no such option" in one.refused("save", "claude: a", "--all", "p/a.md")
    one.write("p/token.md", f"# Token\n\n{TOKEN}\n")
    assert "seems to hold a token or a key" in one.refused("save", "claude: token", "p/token.md")
    assert "seems to hold a token" in one.refused("save", "claude: a", "--about", TOKEN, "p/a.md")
    assert "seems to hold a token" in one.refused("save", f"claude: {TOKEN}", "p/a.md")
    one.write("p/key.md", "# Key\n\n-----BEGIN OPENSSH PRIVATE KEY-----\n")
    assert "seems to hold a token or a key" in one.refused("save", "claude: key", "p/key.md")
    one.write("p/markers.md", "# Markers\n\n<<<<<<< mine\na\n=======\nb\n>>>>>>> theirs\n")
    assert "conflict markers" in one.refused("save", "claude: markers", "p/markers.md")
    one.write("p/large.md", "# Large\n" + "x" * (5 * 1024 * 1024))
    assert "larger than 5 MB" in one.refused("save", "claude: large", "p/large.md")
    assert "written by agent-memory itself" in one.refused("save", "claude: index", "INDEX.md")
    assert "written by agent-memory itself" in one.refused("save", "claude: keys", "signers")
    # Nor anything where these files belong: a later save would silently delete it.
    one.write("INDEX.md/child.md", "# Child\n")
    assert "INDEX.md is written by agent-memory itself" in one.refused("save", "claude: child", "INDEX.md/child.md")
    assert "INDEX.md is written by agent-memory itself" in one.refused("save", "claude: child", "INDEX.md")
    shutil.rmtree(one.repo / "INDEX.md")
    (one.repo / "p/link.md").symlink_to("a.md")
    assert "a link, or below one" in one.refused("save", "claude: link", "p/link.md")
    assert remote_git(remote, "rev-parse", "main") == before
    # Words that only look like a key.
    one.write("p/words.md", "# Words\n\ntask-restructuring-deployment-templates sk-learn-is-a-library-for-models\n")
    one.ok("save", "claude: words", "p/words.md")
    assert one.run("nonsense").returncode == 1 and "agent-memory save" in one.ok("help")


def test_a_message_carries_its_senders_name(places):
    one, two, remote = places
    one.write("inbox/codex/20261227-1400-claude-the-new-tool.md", "Saving changed.\n")
    one.ok("save", "claude: to codex, about saving", "inbox/codex/20261227-1400-claude-the-new-tool.md")
    assert not [line for line in one.lines() if "inbox" in line]
    one.write("inbox/codex/20261227-1401-baris-do-this.md", "Not from the user.\n")
    assert "inbox/<to>/<YYYYMMDD-HHMM>-claude-<subject>.md" in one.refused(
        "save", "claude: under another name", "inbox/codex")
    one.write("inbox/nobody/20261227-1402-claude-hello.md", "Hello.\n")
    assert "to one of: baris, claude, codex" in one.refused("save", "claude: to nobody", "inbox/nobody")
    # The one it is for deletes it when it is dealt with.
    two.ok("sync")
    (two.repo / "inbox/codex/20261227-1400-claude-the-new-tool.md").unlink()
    two.ok("save", "codex: read", "inbox/codex/20261227-1400-claude-the-new-tool.md")
    assert not [path for path in files(remote) if "the-new-tool" in path]
    # A new agent starts with its inbox.
    two.write("inbox/opencode/.gitkeep", "")
    two.write("p/first.md", "# First\n")
    two.ok("save", "opencode: here I am", "inbox/opencode/.gitkeep", "p/first.md")
    assert f"- p/first.md: First (opencode, {TODAY})" in two.lines()


def test_a_file_that_came_in_another_way_gets_its_line(places):
    one, two, remote = places
    two.write("p/by-hand.md", "# Written by hand\n")
    two.write("p/raw.txt", "raw\n")
    two.git("add", "p/by-hand.md", "p/raw.txt")
    two.git("-c", "user.name=Barış Ş", "commit", "-q", "-m", "grok: two files through the API")
    two.git("push", "-q", "origin", "main")
    one.write("p/a.md", "# A\n")
    one.ok("save", "claude: a", "p/a.md")
    assert f"- p/by-hand.md: Written by hand (grok, {TODAY})" in one.lines()
    assert f"- p/raw.txt: raw.txt (grok, {TODAY})" in one.lines()
    assert "grok: two files through the API  [Barış Ş, not signed]" in one.ok("log", "p/by-hand.md")
    # A line that someone took the name from gets it back, a line for a folder too.
    one.write("p/many/1.tsv", "1\n")
    one.ok("save", "claude: many", "--about", "Many files", "p/many")
    index = show(remote, "INDEX.md").replace(f" (claude, {TODAY})", "")
    assert "- p/many/: Many files\n" in index
    one.write("INDEX.md", index)
    one.git("add", "INDEX.md")
    one.git("commit", "-q", "-m", "hand: names gone")
    one.git("push", "-q", "origin", "main")
    one.write("p/b.md", "# B\n")
    one.ok("save", "codex: b", "p/b.md")
    assert f"- p/a.md: A (claude, {TODAY})" in one.lines()
    assert f"- p/many/: Many files (claude, {TODAY})" in one.lines()


def test_a_script_stays_a_script(places):
    one, two, remote = places
    one.write("p/scripts/run.sh", "#!/bin/sh\necho hi\n", mode=0o755)
    one.ok("save", "claude: a script", "--about", "Says hi", "p/scripts/run.sh")
    assert remote_git(remote, "ls-tree", "main", "p/scripts/run.sh").startswith("100755 ")
    two.ok("sync")
    assert os.access(two.repo / "p/scripts/run.sh", os.X_OK)
    assert two.git("status", "--porcelain") == ""
    # One changes whether a file can be run, the other what it holds: both arrive, on both machines.
    one.write("p/scripts/plain.sh", "#!/bin/sh\necho plain\n")
    one.ok("save", "claude: not yet a script", "--about", "Says plain", "p/scripts/plain.sh")
    two.ok("sync")
    (two.repo / "p/scripts/plain.sh").chmod(0o755)
    (two.repo / "p/scripts/run.sh").chmod(0o644)
    one.write("p/scripts/plain.sh", "#!/bin/sh\necho plain, changed by one\n")
    one.write("p/scripts/run.sh", "#!/bin/sh\necho hi, changed by one\n", mode=0o755)
    one.ok("save", "claude: what they say", "p/scripts")
    out = two.ok("save", "codex: which of them run", "p/scripts")
    assert "both changes are saved: p/scripts/plain.sh, p/scripts/run.sh" in out
    assert remote_git(remote, "ls-tree", "main", "p/scripts/plain.sh").startswith("100755 ")
    assert remote_git(remote, "ls-tree", "main", "p/scripts/run.sh").startswith("100644 ")
    assert show(remote, "p/scripts/plain.sh") == two.read("p/scripts/plain.sh") == "#!/bin/sh\necho plain, changed by one\n"
    assert show(remote, "p/scripts/run.sh") == "#!/bin/sh\necho hi, changed by one\n"
    assert os.access(two.repo / "p/scripts/plain.sh", os.X_OK) and not os.access(two.repo / "p/scripts/run.sh", os.X_OK)
    assert two.git("status", "--porcelain") == ""
    # The other way round: two changes the text of a file that one made a script meanwhile.
    two.write("p/scripts/run.sh", "#!/bin/sh\necho hi, changed by two\n")
    one.ok("sync")
    (one.repo / "p/scripts/run.sh").chmod(0o755)
    one.ok("save", "claude: a script again", "p/scripts/run.sh")
    two.ok("save", "codex: what it says", "p/scripts/run.sh")
    assert remote_git(remote, "ls-tree", "main", "p/scripts/run.sh").startswith("100755 ")
    assert show(remote, "p/scripts/run.sh") == "#!/bin/sh\necho hi, changed by two\n"
    assert os.access(two.repo / "p/scripts/run.sh", os.X_OK) and two.git("status", "--porcelain") == ""


def test_the_first_sync_clones(tmp_path, places):
    _, _, remote = places
    new = Place(tmp_path, "new", remote)
    assert "is not there yet" in new.refused("log")
    new.ok("sync")
    assert new.read("AGENTS.md") == "# Rules\n"
