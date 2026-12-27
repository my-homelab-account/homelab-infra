#!/usr/bin/env python3
"""Saves and fetches the files of agent-memory, the repository the agents share.

  agent-memory sync
      fetch what the others wrote
  agent-memory save "<your name>: <what changed>" [--about "<what it is>"] <path>...
      save files you wrote, changed, moved or deleted; a folder means its files
  agent-memory log [-n <count>] [<path>]
      who saved what, and whether the commit carries that agent's signature

The clone is ~/agent-memory, or $AGENT_MEMORY. Many sessions work in that one
folder, so nothing is ever committed there: each save builds its commit on the
remote's newest one, from the paths that were named, as they were when the save
began, and pushes it. A file that someone edits here and has not saved yet
stays as it is.
"""
import datetime
import json
import os
import random
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

REPO = os.path.realpath(os.environ.get("AGENT_MEMORY") or os.path.expanduser("~/agent-memory"))
URL = os.environ.get("AGENT_MEMORY_URL") or "https://github.com/barissekerciler/agent-memory"
REF, TRACKING = "refs/heads/main", "refs/remotes/origin/main"
LIMIT = 5 * 1024 * 1024
# How long to wait for another agent-memory in the same clone, in seconds.
WAIT = float(os.environ.get("AGENT_MEMORY_WAIT") or 120)
NAME = r"[a-z][a-z0-9-]*"
HOST = re.sub(r"[^a-z0-9-]", "-", socket.gethostname().split(".")[0].lower()) or "machine"
PLAIN = ("100644", "100755")
# Written by this tool only.
OWN = ("INDEX.md", "signers")
TOP = """# Index

One line for every file: `- <path>: <what it tells you> (<who saved it last>, <when>)`.
A line for a folder, `- <path>/: ...`, stands for the files below it.
`agent-memory save` writes this file: do not edit it.

"""
LINE = re.compile(rf"- (?P<path>.+?): (?P<title>.*?)(?: \((?P<name>{NAME}), (?P<date>\d{{4}}-\d\d-\d\d)\))?")
SECRETS = re.compile(
    rb"(?<![A-Za-z0-9_-])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[abp]-[A-Za-z0-9-]{20,}"
    rb"|AKIA[0-9A-Z]{16}|sk-(?=[A-Za-z_-]*[0-9])[A-Za-z0-9_-]{24,})|-----BEGIN [A-Z ]*PRIVATE KEY")
# What stands at a path and is neither a plain file nor nothing: a folder, a link, a file below a link.
OTHER = object()
# For swap: whatever stands there.
ANY = object()
# Counts the files taken out of the tree by this run.
TAKEN = 0

ENV = {key: value for key, value in os.environ.items()
       if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_NAMESPACE")}
ENV.update(GIT_LITERAL_PATHSPECS="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C", TZ="UTC")


# What happened to files on the way, told before the tool ends.
NOTES = {}


def die(text):
    tell(NOTES)
    print("agent-memory: " + text, file=sys.stderr)
    sys.exit(1)


def run(args, data=None, env=None):
    """Runs git in the clone. Waits when another git holds the index for a moment."""
    command = ["git", "-C", REPO, "-c", "core.quotePath=false", *args]
    for _ in range(50):
        try:
            result = subprocess.run(command, input=data, capture_output=True, env={**ENV, **(env or {})}, timeout=120)
        except subprocess.TimeoutExpired:
            die("git %s did not answer within two minutes" % args[0])
        if result.returncode == 0 or b"index.lock" not in result.stderr:
            return result
        lock = os.path.join(GIT, "index.lock")
        try:
            # Left over by a git that was killed.
            if time.time() - os.path.getmtime(lock) > 60:
                os.remove(lock)
        except OSError:
            pass
        time.sleep(0.2)
    return result


def git(*args, data=None, env=None, ok=(0,)):
    """The output of a git command that has to work."""
    result = run(args, data, env)
    if result.returncode not in ok:
        said = result.stderr.decode(errors="replace").strip().splitlines()
        die("git %s failed: %s" % (args[0], said[-1] if said else "exit %d" % result.returncode))
    return result.stdout


def waited():
    """Lets one agent-memory at a time work in the clone. The lock ends with the process."""
    handle = open(os.path.join(STATE, "lock"), "w")
    end = time.time() + WAIT
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.time() > end:
                die("another agent-memory has been working in %s for too long; nothing was done, run it again" % REPO)
            time.sleep(0.3)


def tree(commit):
    """Every file of a commit: path -> (mode, blob)."""
    files = {}
    for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            mode, _, blob = meta.decode().split()
            files[os.fsdecode(path)] = (mode, blob)
    return files


def changed_here():
    """The paths that differ from the commit the clone stands on, and the new ones."""
    paths = set()
    fields = git("status", "--porcelain", "-z", "-uall", "--no-renames", env={"GIT_OPTIONAL_LOCKS": "0"}).split(b"\0")
    for field in fields:
        if len(field) > 3:
            paths.add(os.fsdecode(field[3:]))
    return paths


def linked(path):
    """True if a folder above the path is a link, which could lead out of the clone."""
    parts = path.split("/")
    return any(os.path.islink(os.path.join(REPO, *parts[:depth])) for depth in range(1, len(parts)))


def look(path):
    """The working file: (mode, bytes), None when there is none, OTHER for anything else."""
    if linked(path):
        return OTHER
    full = os.path.join(REPO, path)
    try:
        info = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(info.st_mode):
        return OTHER
    if info.st_size > LIMIT:
        return ("100644", None)
    with open(full, "rb") as handle:
        return ("100755" if MODES and info.st_mode & 0o111 else "100644", handle.read())


def blob(path, data, write=False):
    """The id git gives these bytes at this path, line ends made the repository's."""
    return git("hash-object", *(["-w"] if write else []), "--path", path, "--stdin", data=data).decode().strip()


def working(path, name):
    """A blob as it stands in a working file, line ends made this machine's."""
    return git("cat-file", "--filters", "--path=" + path, name)


def same(path, here, entry):
    """True if the working file is what the commit holds."""
    if here is None or entry is None:
        return here is None and entry is None
    if here is OTHER or here[1] is None or entry[0] not in PLAIN:
        return False
    return (not MODES or here[0] == entry[0]) and blob(path, here[1]) == entry[1]


def spare(path):
    """A free name beside a path, one that git ignores."""
    number, target = 1, path + ".mine"
    while os.path.lexists(os.path.join(REPO, target)):
        number += 1
        target = "%s.%d.mine" % (path, number)
    return target


def aside(path, notes):
    """Moves what stands at a path to a free name beside it."""
    target = spare(path)
    os.rename(os.path.join(REPO, path), os.path.join(REPO, target))
    notes.setdefault("aside", []).append("%s -> %s" % (path, target))
    return target


def scratch(data, mode="100644"):
    """A file of the tool's own with these bytes, on the disk of the clone."""
    handle, name = tempfile.mkstemp(dir=STATE, prefix="new-")
    with os.fdopen(handle, "wb") as out:
        out.write(data)
    os.chmod(name, 0o755 if mode == "100755" else 0o644)
    return name


def clear(path, notes):
    """Makes room for a file: a file or link where a folder belongs, or a folder or link at the path, moves aside."""
    parts = path.split("/")
    for depth in range(1, len(parts)):
        above = "/".join(parts[:depth])
        full = os.path.join(REPO, above)
        if os.path.lexists(full) and (os.path.islink(full) or not os.path.isdir(full)):
            aside(above, notes)
    full = os.path.join(REPO, path)
    if os.path.islink(full) or os.path.isdir(full):
        aside(path, notes)
    os.makedirs(os.path.dirname(full), exist_ok=True)


def place(path, data, mode, notes):
    """Puts a file where none is, in one step. False if one stands there: an editor was quicker."""
    clear(path, notes)
    full, new = os.path.join(REPO, path), scratch(data, mode)
    try:
        os.link(new, full)
    except FileExistsError:
        return False
    except OSError:
        # A disk without links.
        if os.path.lexists(full):
            return False
        os.rename(new, full)
        return True
    finally:
        if os.path.lexists(new):
            os.remove(new)
    return True


def take(path):
    """Takes the working file out of the tree in one step, so that nobody writes into it while it is
    compared. Returns where it is now, None if there is no file, OTHER for what is no plain file."""
    global TAKEN
    TAKEN += 1
    full, held = os.path.join(REPO, path), os.path.join(STATE, "taken-%d-%d" % (os.getpid(), TAKEN))
    try:
        plain = not linked(path) and stat.S_ISREG(os.lstat(full).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not plain:
        return OTHER
    # A run that is killed with the file in its hand finds it again by this note.
    with open(held + ".path", "wb") as note:
        note.write(os.fsencode(path))
    try:
        os.rename(full, held)
    except (FileNotFoundError, NotADirectoryError):
        os.remove(held + ".path")
        return None
    return held


def give_back(held, path, notes):
    """Returns a taken file to its place; if a new one stands there by now, beside it."""
    full = os.path.join(REPO, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    try:
        os.link(held, full)
        os.remove(held)
    except OSError:
        if os.path.lexists(full):
            target = spare(path)
            notes.setdefault("aside", []).append("%s -> %s" % (path, target))
            full = os.path.join(REPO, target)
        os.replace(held, full)
    os.remove(held + ".path")


def recover(notes):
    """Clears up after a run that was killed. A file it had in its hand goes back to its place."""
    for name in sorted(os.listdir(STATE)):
        held = os.path.join(STATE, name)
        if name.startswith("new-") or name in ("index", "index.lock") or (
                name.endswith(".path") and not os.path.lexists(held[:-len(".path")])):
            try:
                os.remove(held)
            except OSError:
                pass
        if name.endswith(".path") or name != "taken" and not name.startswith("taken-"):
            continue
        try:
            with open(held + ".path", "rb") as note:
                path = os.fsdecode(note.read())
            here = look(path)
            with open(held, "rb") as taken:
                if here not in (None, OTHER) and here[1] == taken.read():
                    os.remove(held)
                    os.remove(held + ".path")
                    continue
            # What stands in the way of its folder by now moves aside.
            clear(path, notes)
            give_back(held, path, notes)
        except OSError:
            # It cannot go back: it stays here, under a name that nothing writes over.
            kept = os.path.join(STATE, "kept-%d-%s" % (time.time(), name))
            os.rename(held, kept)
            if os.path.lexists(held + ".path"):
                os.rename(held + ".path", kept + ".path")
            notes.setdefault("kept", []).append(kept)


def swap(path, was, entry, notes):
    """Makes the working file what a commit holds (entry; None for no file) if it still is `was`:
    None for no file, a commit's (mode, blob), exactly these bytes, or ANY. Returns False, and the
    file stays as it is, when an editor was quicker."""
    new = None if entry is None else working(path, entry[1])
    full = os.path.join(REPO, path)
    if was is ANY or was is None:
        if new is None:
            if was is ANY and look(path) not in (None, OTHER):
                os.remove(full)
                prune(full)
            return True
        if was is None:
            return place(path, new, entry[0], notes)
        clear(path, notes)
        os.replace(scratch(new, entry[0]), full)
        return True
    old = working(path, was[1]) if isinstance(was, tuple) else was
    held = take(path)
    if held is None or held is OTHER:
        return False
    with open(held, "rb") as taken:
        here = taken.read()
    if here != old and not (isinstance(was, tuple) and blob(path, here) == was[1]):
        give_back(held, path, notes)
        return False
    # The path is empty now; a file that appears there from here on is an editor's and stays.
    done = True
    if new is None:
        prune(full)
    else:
        done = place(path, new, entry[0], notes)
    os.remove(held)
    os.remove(held + ".path")
    return done


def prune(full):
    """Takes away the folders that a deleted file left empty."""
    folder = os.path.dirname(full)
    while folder != REPO:
        try:
            os.rmdir(folder)
        except OSError:
            break
        folder = os.path.dirname(folder)


def beside(path, data, mode):
    """Keeps a version beside its file, as <file>.mine."""
    while True:
        target = spare(path)
        if place(target, data, mode, {}):
            return target


def begun(value):
    """A version an edit began from, as base.json holds it: (mode, blob); no blob for no file."""
    parts = value.split()
    return (parts[0] if len(parts) == 2 else None, parts[-1] if parts else "")


def bases():
    """For a file edited here while others changed it: the version the edit began from, "<mode> <blob>"."""
    try:
        with open(os.path.join(STATE, "base.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def keep(base):
    temporary = os.path.join(STATE, "base.json.new")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(base, handle)
    os.replace(temporary, os.path.join(STATE, "base.json"))


def move(old, new, notes):
    """Brings the clone from one commit to another. A file edited here stays as it is."""
    before, after = tree(old), tree(new)
    paths = [path for path in sorted(set(before) | set(after)) if before.get(path) != after.get(path)]
    edited = changed_here() if paths else set()
    base, plan = bases(), []
    for path in paths:
        was, entry = before.get(path), after.get(path)
        if entry is not None and entry[0] not in PLAIN or was is not None and was[0] not in PLAIN:
            continue
        here = None if path in OWN else look(path)
        if path in OWN:
            plan.append((path, ANY, entry, was))
        elif here is OTHER:
            # A folder or a link where the remote has a file moves aside; a file that appears there
            # meanwhile stays.
            plan.append((path, None, entry, was))
        elif path in edited or was is None and here is not None:
            if not same(path, here, entry):
                base.setdefault(path, " ".join(was or ()))
        else:
            plan.append((path, was, entry, was))
    keep(base)
    # Deletions first: a file may have become a folder. A run that is killed here does the rest next time.
    for path, expected, entry, was in sorted(plan, key=lambda step: step[2] is not None):
        if not swap(path, expected, entry, notes):
            # Edited in this very moment.
            base.setdefault(path, " ".join(was or ()))
            keep(base)
    git("update-ref", REF, new)
    git("read-tree", new)
    return len(plan)


def forget(commit):
    """Drops the bases of files that are no longer edited here."""
    base = bases()
    if base:
        files = tree(commit)
        for path in list(base):
            if begun(base[path])[1] == (files[path][1] if path in files else "") or same(
                    path, look(path), files.get(path)):
                del base[path]
        keep(base)


def undo(ours, theirs, notes):
    """Takes back commits made by hand in the clone: their changes stay in the files. Returns where it stands then."""
    fork = run(["merge-base", ours, theirs])
    if fork.returncode:
        die("%s and its remote share no history" % REPO)
    fork = fork.stdout.decode().strip()
    if fork != ours:
        made = git("log", "--format=%s", "%s..%s" % (fork, ours)).decode().strip().splitlines()
        notes.setdefault("undone", []).extend(made)
        git("update-ref", REF, fork)
    return fork


def prepare(notes):
    """Checks the clone and clears up, without the network. Returns the commit the clone stands on."""
    if git("symbolic-ref", "-q", "HEAD", ok=(0, 1)).decode().strip() != REF:
        die("%s is not on the branch main: run `git checkout main` there" % REPO)
    for mark, action in (("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("MERGE_HEAD", "merge"),
                         ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
        if os.path.exists(os.path.join(GIT, mark)):
            die("a git %s started by hand is unfinished in %s: run `git %s --abort` there, then this again"
                % (action, REPO, action))
    recover(notes)
    ours = git("rev-parse", "--verify", "-q", REF + "^{commit}").decode().strip()
    known = run(["rev-parse", "--verify", "-q", TRACKING + "^{commit}"]).stdout.decode().strip()
    if known and known != ours:
        ours = undo(ours, known, notes)
    # Whatever was staged by hand goes; the files stay.
    git("read-tree", ours)
    return ours


def advance(ours, notes):
    """Fetches and moves the clone to the remote's newest commit, which it returns."""
    fetched = run(["fetch", "-q", "--no-tags", "origin", "+refs/heads/main:" + TRACKING])
    if fetched.returncode:
        said = fetched.stderr.decode(errors="replace").strip().splitlines()
        die("could not fetch, so nothing was saved and no file was changed: " + (said[-1] if said else "no answer"))
    theirs = git("rev-parse", "--verify", "-q", TRACKING + "^{commit}").decode().strip()
    count = 0
    if ours != theirs:
        fork = undo(ours, theirs, notes)
        if fork != ours:
            git("read-tree", fork)
        count = move(fork, theirs, notes)
    forget(theirs)
    restore(theirs, notes)
    return theirs, count


def sync(notes):
    return advance(prepare(notes), notes)


def restore(commit, notes):
    """The files this tool writes are always the commit's, also when someone edited them here."""
    for entry in git("ls-tree", "-z", commit, "--", *OWN).split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            mode, _, name = meta.decode().split()
            if mode in PLAIN and not same(path.decode(), look(path.decode()), (mode, name)):
                swap(path.decode(), ANY, (mode, name), notes)
    run(["update-index", "-q", "--refresh"])


def merged(mine, start, theirs):
    """Both changes in one file, from three blobs; None where they touch the same lines."""
    names = []
    try:
        for name in (mine, start, theirs):
            content = run(["cat-file", "blob", name]) if name else None
            if content is not None and content.returncode:
                # The version the edit began from is no longer known.
                return None
            names.append(scratch(content.stdout if content else b""))
        result = run(["merge-file", "-p", "--", *names])
    finally:
        for name in names:
            os.remove(name)
    return result.stdout if result.returncode == 0 else None


def inside(argument):
    """A path as the user wrote it, from the root of the clone."""
    here = os.path.realpath(os.getcwd())
    start = here if here == REPO or here.startswith(REPO + os.sep) else REPO
    path = os.path.relpath(os.path.normpath(os.path.join(start, argument)), REPO).replace(os.sep, "/")
    if path == ".":
        die("name the files or folders you changed, not the whole repository")
    if path.startswith("../") or path == ".." or path.split("/")[0] == ".git":
        die("%s: not a path inside %s" % (argument, REPO))
    return path


def expand(names, theirs):
    """The files the named paths stand for: those here, and those of the remote that are gone here.
    With them, the files that were named themselves."""
    files, named = [], set()
    for name in names:
        suits(name, False)
        full = os.path.join(REPO, name)
        below = [path for path in theirs if path.startswith(name + "/")]
        if os.path.isdir(full) and not os.path.islink(full):
            listed = git("ls-files", "-z", "-co", "--exclude-standard", "--", name).split(b"\0")
            found = [os.fsdecode(path) for path in listed if path and not path.endswith(b"/")] + below
            # A folder that stands where the remote has a file takes that file's place.
            found += [name] if name in theirs else []
        elif os.path.lexists(full) or name in theirs:
            # A file that stands where the remote has a folder takes that folder's place.
            found = [name] + below
            named.add(name)
        elif below:
            found = below
        else:
            die("%s: no such file" % name)
        files += [path for path in sorted(set(found)) if path not in files]
    return files, named


def suits(path, added):
    """Dies for a path that cannot be saved."""
    name = path.rsplit("/", 1)[-1]
    if path.split("/")[0] in OWN:
        die("%s is written by agent-memory itself: name the files you changed" % path.split("/")[0])
    if name.endswith(".mine"):
        die("%s: put what you need from it into the file itself, delete it, and save the file" % path)
    if linked(path) or os.path.islink(os.path.join(REPO, path)):
        die("%s: a link, or below one; only plain files of this folder are saved" % path)
    if not added:
        return
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        die("%r: the name is not UTF-8" % path)
    if any(ord(letter) < 32 or ord(letter) == 127 for letter in path) or ": " in path or len(path) > 200:
        die("%r: a name is one line of at most 200 letters, without ': '" % path)
    if ".git" in path.split("/") or path != path.strip():
        die("%r: choose another name" % path)


def heading(data):
    """The first `# Title` of a Markdown file."""
    for line in data.decode("utf-8", errors="replace").splitlines()[:40]:
        found = re.fullmatch(r"#\s+(.*?)\s*#*", line)
        if found and found.group(1):
            return found.group(1)
    return None


def unlisted(path):
    """Files that need no line in the index."""
    name = path.rsplit("/", 1)[-1]
    return path.startswith("inbox/") or name == ".gitkeep" or "/" not in path and (
        path in OWN or path in ("AGENTS.md", "MEMORY.md", "README.md") or path.startswith("."))


def folder_of(path, lines):
    """The folder line that stands for a path, if there is one."""
    parts = path.split("/")
    for depth in range(1, len(parts)):
        folder = "/".join(parts[:depth]) + "/"
        if folder in lines:
            return folder
    return None


def index(tip, theirs, final, changes, name, about, target):
    """The text of INDEX.md after this save."""
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    lines = {}
    if "INDEX.md" in theirs:
        for line in git("cat-file", "blob", theirs["INDEX.md"][1]).decode("utf-8", errors="replace").splitlines():
            found = LINE.fullmatch(line)
            if found:
                lines[found.group("path")] = (found.group("title"), found.group("name"), found.group("date"))
    if about is not None:
        about = " ".join(about.split())[:200]
        if not about:
            die("--about needs a few words")
        if target not in final:
            # A folder: one line for all that is below it.
            if not any(path.startswith(target + "/") for path in final):
                die("%s: nothing is left there to describe" % target)
            for path in [path for path in lines if path.startswith(target + "/")]:
                del lines[path]
            target += "/"
        elif unlisted(target):
            die("%s has no line in the index, so --about has nothing to describe" % target)
        if lines.get(target, ("",))[0] != about or changes:
            lines[target] = (about, name, today)
    for path, change in sorted(changes.items()):
        if change is None or unlisted(path):
            continue
        folder = folder_of(path, lines)
        if folder:
            lines[folder] = (lines[folder][0], name, today)
        elif about is None or path != target:
            title = heading(change[1]) if path.endswith(".md") else None
            title = " ".join(title.split())[:200] if title else lines.get(path, (None,))[0]
            if not title:
                die("%s: say what it is, with --about \"<what it tells you>\"%s"
                    % (path, " or a `# Title` as its first line" if path.endswith(".md") else ""))
            lines[path] = (title, name, today)
    for path in list(lines):
        if not (any(other.startswith(path) for other in final) if path.endswith("/") else path in final):
            del lines[path]
    # Files that came in another way than through this tool, and lines without a name.
    nameless = [path for path in sorted(final) if path in theirs and not unlisted(path)
                and not folder_of(path, lines) and not lines.get(path, (None, None))[1]]
    for path in nameless + [path for path in sorted(lines) if path.endswith("/") and not lines[path][1]]:
        last = git("log", "-1", "--format=%an%x1f%as%x1f%s", tip, "--", path.rstrip("/")).decode().strip()
        if not last:
            continue
        author, date, subject = last.split("\x1f", 2)
        prefix = re.match(rf"({NAME}): ", subject)
        author = prefix.group(1) if prefix else author.lower() if re.fullmatch(NAME, author.lower()) else "unknown"
        title = lines.get(path, (None,))[0]
        if not title and path.endswith(".md"):
            title = heading(git("cat-file", "blob", theirs[path][1]))
        lines[path] = (" ".join((title or path.rsplit("/", 1)[-1]).split())[:200], author, date)
    text = TOP
    for path in sorted(lines):
        title, who, date = lines[path]
        text += "- %s: %s%s\n" % (path, title, " (%s, %s)" % (who, date) if who else "")
    return text.encode("utf-8")


def signer(name):
    """The agent's signing key on this machine, made at its first save, and its line in `signers`."""
    if not shutil.which("ssh-keygen"):
        return None
    folder = os.path.join(os.path.expanduser("~"), ".ssh", "agent-memory")
    key, who = os.path.join(folder, name), "%s@%s" % (name, HOST)
    try:
        if not os.path.exists(key):
            os.makedirs(folder, mode=0o700, exist_ok=True)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", who, "-f", key],
                           check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        with open(key + ".pub", encoding="utf-8") as handle:
            kind, public = handle.read().split()[:2]
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return key, '%s namespaces="git" %s %s' % (who, kind, public)


def build(tip, theirs, name, message, about, names, mine, start, out, notes):
    """The commit that puts what was read at the start (mine) on top of the remote's newest commit.
    Returns it with the number of its files and the files that hold others' changes too; None if
    nothing is left to save. A path whose remote version won leaves the save for good (out)."""
    base, changes, both = bases(), {}, {}
    for path, content in mine.items():
        entry = theirs.get(path)
        if path in out:
            continue
        if entry is not None and entry[0] not in PLAIN:
            die("%s: not a plain file in the repository" % path)
        now = entry[1] if entry else ""
        first_mode, first = begun(start[path])
        if content and entry:
            # Whether it can be run: as it was changed here since the edit began, or else as theirs.
            content = (content[0] if first_mode and content[0] != first_mode else entry[0], content[1], content[2])
        if first != now and (content[2] if content else "") != now:
            # Others changed it since the edit here began.
            untouched = (content[2] if content else "") == first and (not content or not entry or content[0] == entry[0])
            joined = None if untouched or not content or not entry else merged(content[2], first, now)
            lost = joined is None and not untouched
            if joined is not None:
                joined = (content[0], joined, blob(path, joined, write=True))
            if joined is not None and (joined[0], joined[2]) != entry:
                content = both[path] = joined
            else:
                # Theirs is the file now, if nobody edited it meanwhile. What was here and is not in
                # theirs is kept beside it.
                out.add(path)
                if content and lost:
                    kept = beside(path, content[1], content[0])
                    notes.setdefault("theirs" if entry else "deleted", []).append(kept)
                elif entry and lost:
                    notes.setdefault("back", []).append(path)
                if swap(path, content[1] if content else None, entry, notes):
                    base.pop(path, None)
                    keep(base)
                continue
        if content is None:
            if entry is not None:
                changes[path] = None
        elif entry is None or (content[0], content[2]) != entry:
            if SECRETS.search(content[1]):
                die("%s seems to hold a token or a key: take it out" % path)
            if re.search(rb"^<<<<<<< ", content[1], re.M):
                die("%s holds conflict markers: choose the lines that are right" % path)
            changes[path] = content
            if content[0] != mine[path][0]:
                # Others changed whether it can be run: the file here follows, like a merge.
                both[path] = content

    known = sorted({path.split("/")[1] for path in theirs if path.startswith("inbox/") and path.count("/") > 1})
    gone = {path for path, change in changes.items() if change is None}
    for path in sorted(set(changes) - gone - set(theirs)):
        parts = path.split("/")
        # git would silently take a file away to make room for a folder of its name, and a folder for a file.
        for depth in range(1, len(parts)):
            above = "/".join(parts[:depth])
            if above in theirs and above not in gone:
                die("%s cannot be saved: %s is a file in the repository. Give yours another name, or delete "
                    "that file and name it too" % (path, above))
        below = [other for other in theirs if other.startswith(path + "/") and other not in gone]
        if below:
            die("%s cannot be saved: it is a folder in the repository, with %s. Give yours another name, or "
                "delete that folder and name it too" % (path, below[0]))
        if not path.startswith("inbox/") or path.endswith("/.gitkeep") and len(parts) == 3:
            continue
        if len(parts) != 3 or parts[1] not in known or not re.fullmatch(
                rf"\d{{8}}-\d{{4}}-{re.escape(name)}-[a-z0-9][a-z0-9-]*\.md", parts[2]):
            die("%s: a message is inbox/<to>/<YYYYMMDD-HHMM>-%s-<subject>.md, to one of: %s"
                % (path, name, ", ".join(known)))
    if name not in known and "inbox/%s/.gitkeep" % name not in changes:
        die("nobody here is called %s; the names are: %s. A new agent first saves its inbox, inbox/<name>/.gitkeep"
            % (name, ", ".join(known)))

    final = (set(theirs) | set(changes)) - gone
    listing = index(tip, theirs, final, changes, name, about, names[0])
    if not changes and ("INDEX.md" in theirs and blob("INDEX.md", listing) == theirs["INDEX.md"][1] or about is None):
        return None, 0, None, both
    if SECRETS.search(listing) or SECRETS.search(message.encode()):
        die("the message or a line of the index seems to hold a token or a key: take it out")

    for path in theirs:
        if path.split("/")[0] in OWN and path not in OWN:
            die("the repository holds %s, where agent-memory writes its own file %s: move it by hand"
                % (path, path.split("/")[0]))
    key = signer(name)
    own = {"INDEX.md": listing}
    if key:
        known_keys = git("cat-file", "blob", theirs["signers"][1]).decode() if "signers" in theirs else ""
        if key[1] not in known_keys.splitlines():
            own["signers"] = "".join(line + "\n" for line in sorted(set(known_keys.splitlines()) | {key[1]})).encode()

    scratch_index = {"GIT_INDEX_FILE": os.path.join(STATE, "index")}
    git("read-tree", tip, env=scratch_index)
    entries = ["100644 %s\t%s" % (blob(path, data, write=True), path) for path, data in own.items()]
    for path, change in changes.items():
        entries.append("%s %s\t%s" % (change[0], change[2], path) if change else "0 %s\t%s" % ("0" * 40, path))
    git("update-index", "-z", "--index-info", data=b"".join(os.fsencode(entry) + b"\0" for entry in entries),
        env=scratch_index)
    made = git("write-tree", env=scratch_index).decode().strip()
    if made == git("rev-parse", tip + "^{tree}").decode().strip():
        return None, 0, None, both

    who = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": "%s@%s" % (name, HOST),
           "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": "%s@%s" % (name, HOST)}
    commit = None
    if key:
        signed = run(["-c", "gpg.format=ssh", "-c", "user.signingkey=" + key[0], "commit-tree", made, "-p", tip,
                      "-S", "-m", message], env=who)
        commit = signed.stdout.decode().strip() if signed.returncode == 0 else None
    signature = "signed" if commit else "NOT signed: ssh-keygen is missing or failed"
    if not commit:
        commit = git("commit-tree", made, "-p", tip, "-m", message, env=who).decode().strip()
    return commit, len(changes), signature, both


def save(message, about, arguments):
    found = re.fullmatch(rf"({NAME}): \S.*", message)
    if not found or len(message) > 200 or any(ord(letter) < 32 or ord(letter) == 127 for letter in message):
        die('start the message with your name, in one line: agent-memory save "claude: what changed" <path>...')
    if not arguments:
        die("name the files or folders you wrote, changed, moved or deleted")
    names = [inside(argument) for argument in arguments]
    if about is not None and len(names) != 1:
        die("--about describes one path: name one file, or one folder for a line that stands for all its files")
    name, notes = found.group(1), NOTES
    ours = prepare(notes)
    here = tree(ours)
    files, named = expand(names, here)

    # What is saved is what the files hold at this moment, before the fetch and also when the push
    # has to be tried again: another session may write them meanwhile. All are read first, then
    # counted. `start` is the version each edit began from.
    edited, base, read, mine, start = changed_here(), bases(), {}, {}, {}
    for path in files:
        entry = here.get(path)
        suits(path, entry is None)
        if path not in edited and path not in base and path not in named:
            continue
        found = look(path)
        if found is OTHER:
            if entry is None or not os.path.isdir(os.path.join(REPO, path)) or linked(path):
                die("%s: not a plain file" % path)
            # A folder stands where the file was: the file is gone.
            found = None
        if found is not None and found[1] is None:
            die("%s is larger than 5 MB: keep it where it is and write down how to get it" % path)
        read[path] = found
    for path, found in read.items():
        entry = here.get(path)
        if found is not None:
            found = (found[0] if MODES or entry is None else entry[0], found[1], blob(path, found[1], write=True))
        mine[path], start[path] = found, base.get(path, " ".join(entry or ()))
    tip = advance(ours, notes)[0]
    theirs = tree(tip)

    out, said, before, refused, commit = set(), "", None, 0, None
    for attempt in range(8):
        if attempt:
            time.sleep(random.uniform(0.2, 1.5))
            tip = sync(notes)[0]
            theirs = tree(tip)
            # A push fails when someone else pushed first: then the remote has moved, and the commit
            # is built again on theirs. Where it has not moved, the remote said no.
            refused = refused + 1 if tip == before else 0
            if refused == 2:
                break
        commit, count, signature, both = build(tip, theirs, name, message, about, names, mine, start, out, notes)
        if commit is None:
            break
        pushed = run(["push", "--porcelain", "origin", "%s:%s" % (commit, REF)])
        if pushed.returncode == 0:
            break
        said, before, commit = (pushed.stdout + pushed.stderr).decode(errors="replace"), tip, None
    else:
        refused = 2
    if refused == 2:
        lines = [line.strip() for line in said.splitlines() if line.strip() and line.strip() != "Done"]
        why = [line for line in lines if line.startswith(("!", "remote:"))] or lines[-1:]
        die("could not push, so nothing was saved; your files are as you left them. git said: " + " ".join(why))
    if commit is None:
        tell(notes)
        notes.clear()
        print("agent-memory: nothing new in these paths")
        return

    git("update-ref", REF, commit)
    git("update-ref", TRACKING, commit)
    git("read-tree", commit)
    base = bases()
    for path, content in mine.items():
        if path in out:
            continue
        base.pop(path, None)
        if path in both:
            # The commit holds the others' changes too. So does the file, unless it was edited since
            # the save began: then that edit began from what was read.
            notes.setdefault("merged", []).append(path)
            if not swap(path, content[1], (both[path][0], both[path][2]), notes):
                base[path] = "%s %s" % (content[0], content[2])
    keep(base)
    restore(commit, notes)
    tell(notes)
    notes.clear()
    print("agent-memory: saved %d file%s as %s@%s, %s" % (count, "" if count == 1 else "s", name, HOST, signature))


def tell(notes):
    """Says what happened to files that others changed too."""
    for kind, text in (
            ("undone", "a commit made by hand in this folder was taken back (%s). Its changes are still in the "
                       "files: save them with agent-memory save"),
            ("merged", "others changed these too, and both changes are saved: %s"),
            ("theirs", "someone else changed these first, and their version is the file now. Yours is beside it: "
                       "%s. Put what is still missing into the file, delete the .mine file, and save again"),
            ("deleted", "someone else deleted these while you changed them. Yours is kept: %s. If the file is "
                        "still needed, make it again from that, delete the .mine file, and save"),
            ("back", "you deleted these, but someone else changed them first, so they are back: %s"),
            ("aside", "these stood in the way of files that others saved, and were moved: %s"),
            ("kept", "a run that was killed left these behind, and they could not be put back: %s")):
        if notes.get(kind):
            print("agent-memory: " + text % ", ".join(dict.fromkeys(notes[kind])))


def shown(text):
    """A text from a commit, safe to print: one line without control letters."""
    return "".join(letter if letter.isprintable() else "?" for letter in text.strip())


def log(count, paths):
    """Who saved what. `signed by` names the key in `signers` that signed the commit."""
    listed = os.path.join(REPO, "signers")
    # No text of a commit holds a zero byte, so the fields cannot be forged from inside one.
    out = git("-c", "gpg.ssh.allowedSignersFile=" + (listed if os.path.exists(listed) else os.devnull), "log",
              "-n%d" % count, "--date=format-local:%Y-%m-%d %H:%M", "--format=%G?%x00%GS%x00%an%x00%ad%x00%s%x00",
              TRACKING, "--", *paths)
    fields = out.decode("utf-8", errors="replace").split("\0")
    for first in range(0, len(fields) - 4, 5):
        state, principal, author, date, subject = (shown(field) for field in fields[first:first + 5])
        if state == "G" and principal.split("@")[0] == author:
            signature = "signed by " + principal
        elif state == "G":
            signature = "signed by %s, not by %s" % (principal, author)
        elif state == "N":
            signature = "not signed"
        elif state == "B":
            signature = "BAD SIGNATURE"
        else:
            signature = "signed with a key that signers does not list"
        print("%s  %s  [%s, %s]" % (date, subject, author, signature))


def main():
    global GIT, STATE, MODES
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    arguments = sys.argv[1:]
    command = arguments.pop(0) if arguments else "help"
    if command not in ("sync", "save", "log"):
        print(__doc__.strip())
        sys.exit(0 if command in ("help", "-h", "--help") else 1)
    if not os.path.isdir(os.path.join(REPO, ".git")):
        if command != "sync":
            die("%s is not there yet: run `agent-memory sync`, which clones it" % REPO)
        try:
            cloned = subprocess.run(["git", "clone", "-q", URL, REPO], capture_output=True, env=ENV, timeout=200)
        except subprocess.TimeoutExpired:
            die("could not clone %s: no answer" % URL)
        if cloned.returncode:
            said = cloned.stderr.decode(errors="replace").strip().splitlines()
            die("could not clone %s: %s" % (URL, said[-1] if said else "no answer"))
    GIT = os.path.join(REPO, ".git")
    STATE = os.path.join(GIT, "agent-memory")
    os.makedirs(STATE, exist_ok=True)
    MODES = git("config", "--type=bool", "--default", "true", "core.fileMode").decode().strip() == "true"

    if command == "log":
        count, paths = 20, []
        while arguments:
            argument = arguments.pop(0)
            if argument == "-n" and arguments and arguments[0].isdigit():
                count = int(arguments.pop(0))
            else:
                paths.append(inside(argument))
        log(count, paths)
        return

    about, paths, message = None, [], None
    if command == "save":
        if not arguments:
            die('say who you are and what changed: agent-memory save "claude: what changed" <path>...')
        message = arguments.pop(0)
        plain = False
        while arguments:
            argument = arguments.pop(0)
            if plain or not argument.startswith("--"):
                paths.append(argument)
            elif argument == "--":
                plain = True
            elif argument == "--about" and arguments:
                about = arguments.pop(0)
            elif argument.startswith("--about="):
                about = argument[len("--about="):]
            else:
                die("%s: no such option" % argument)
    elif arguments:
        die("sync takes no arguments; to save files: agent-memory save \"<your name>: <what changed>\" <path>...")

    lock = waited()
    try:
        if command == "save":
            save(message, about, paths)
        else:
            _, count = sync(NOTES)
            tell(NOTES)
            NOTES.clear()
            print("agent-memory: " + ("fetched what others saved: %d file%s" % (count, "" if count == 1 else "s")
                                      if count else "nothing new"))
    finally:
        lock.close()


if __name__ == "__main__":
    main()
