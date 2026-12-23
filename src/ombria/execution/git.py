"""
Git for the project folder, as an editor offers it: status, stage, commit and branches.

These commands run on this computer, outside the sandbox, started by this program and never by code of the model.
The window calls them for the user. The ``git`` tool of the model calls only a few of them, and filters what they print
by the level of every file before it goes to the provider. Only plain ``git`` is used, with no prompts, so a missing
identity or credential becomes an error message instead of a hang.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from ombria.config.files import without_key_variables

# Git can be told to look for its hooks in a folder that does not exist, so none runs.
NO_HOOKS = ("-c", "core.hooksPath=/dev/null")

# a command that takes longer than this is stopped; the ones that use the network get more time
GIT_TIMEOUT_SECONDS = 20
GIT_NETWORK_TIMEOUT_SECONDS = 120

# the diff of a very large file is cut, so the window stays responsive
MAX_DIFF_BYTES = 200_000

# the two letters of a short status, in the order index then work tree
STATE_NAMES = {
    "M": "modified",
    "A": "added",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "U": "conflict",
    "?": "untracked",
}


class Git:
    """
    Run git in a working folder.

    :ivar root: the resolved working folder
    :ivar hooks: whether the hooks of the repository may run
    """

    def __init__(self, root: Path, hooks: bool = True) -> None:
        """
        Remember the folder.

        :param root: the resolved working folder
        :param hooks: false to run no hook: a hook is a program started with the rights of the user, and a repository
            can keep its hooks in a folder that the model may write, so the commands of the model never run them
        """
        # the same environment for every command: no prompts, English messages, no API keys
        self.root = root
        self.hooks = hooks
        self._env = {**without_key_variables(os.environ), "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        self._env["GIT_OPTIONAL_LOCKS"] = "0"

    def run(
        self, *args: str, check: bool = True, timeout: int = GIT_TIMEOUT_SECONDS
    ) -> subprocess.CompletedProcess[str]:
        """
        Run one git command in the folder.

        :param args: the arguments after ``git``
        :param check: whether a failure raises
        :param timeout: seconds before the command is stopped
        :return: the finished process
        :raises ValueError: if git fails, with its first message line, or is not installed
        """
        # git is called by name, never through a shell
        try:
            done = subprocess.run(
                ["git", "-C", str(self.root), *(() if self.hooks else NO_HOOKS), *args],
                capture_output=True,
                text=True,
                env=self._env,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise ValueError("git is not installed") from error
        except subprocess.TimeoutExpired as error:
            raise ValueError("git took too long") from error
        if check and done.returncode:
            lines = (done.stderr or done.stdout).strip().splitlines()
            raise ValueError(lines[0] if lines else "git failed")
        return done

    def is_repo(self) -> bool:
        """
        Tell whether the folder is inside a work tree.

        :return: true when it is
        """
        # git itself decides, so a parent folder with a repository counts too
        try:
            return self.run("rev-parse", "--is-inside-work-tree", check=False).stdout.strip() == "true"
        except ValueError:
            return False

    def status(self) -> dict[str, Any]:
        """
        Describe the repository: branch, distance from the remote, and the changed files.

        :return: ``available``, ``repo``, ``branch``, ``ahead``, ``behind``, ``staged`` and ``changes``
        """
        # no git, or no repository: the panel offers to create one
        try:
            subprocess.run(["git", "--version"], capture_output=True, check=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return {"available": False, "repo": False}
        if not self.is_repo():
            return {"available": True, "repo": False}

        # the repository may be a parent of the folder: only paths below the folder are shown
        prefix = self.run("rev-parse", "--show-prefix").stdout.strip()
        raw = self.run("status", "--porcelain=v1", "-z", "-b", "--untracked-files=all").stdout
        entries = raw.split("\0")
        branch, ahead, behind = self._branch_line(entries[0])
        staged: list[dict[str, str]] = []
        changes: list[dict[str, str]] = []
        index = 1
        while index < len(entries):
            entry = entries[index]
            index += 1
            if len(entry) < 4:
                continue
            code, path = entry[:2], entry[3:]

            # a rename lists the old path next; it is skipped
            if code[0] in "RC":
                index += 1
            if not path.startswith(prefix):
                continue
            path = path[len(prefix) :]
            if code == "??":
                changes.append({"path": path, "state": "?"})
                continue
            conflict = code in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
            if conflict:
                changes.append({"path": path, "state": "U"})
                continue
            if code[0] != " ":
                staged.append({"path": path, "state": code[0]})
            if code[1] != " ":
                changes.append({"path": path, "state": code[1]})
        return {
            "available": True,
            "repo": True,
            "branch": branch,
            "ahead": ahead,
            "behind": behind,
            "staged": staged,
            "changes": changes,
            "remote": self.has_remote(),
        }

    @staticmethod
    def _branch_line(line: str) -> tuple[str, int, int]:
        """
        Read the first line of ``status -b``.

        :param line: for example ``## main...origin/main [ahead 1, behind 2]``
        :return: the branch name, and how far ahead and behind it is
        """
        # an unborn branch, a detached head and a normal branch each look different
        text = line.removeprefix("## ")
        if text.startswith("No commits yet on "):
            return text.removeprefix("No commits yet on "), 0, 0
        if text.startswith("HEAD (no branch)"):
            return "HEAD (detached)", 0, 0
        name = text.split("...")[0].split(" ")[0]
        ahead = re.search(r"ahead (\d+)", text)
        behind = re.search(r"behind (\d+)", text)
        return name, int(ahead.group(1)) if ahead else 0, int(behind.group(1)) if behind else 0

    def stage(self, paths: list[str]) -> None:
        """
        Add files, including their deletion, to the next commit.

        :param paths: paths relative to the folder
        :return: nothing
        """
        # `-A` with explicit paths also records removed files
        if paths:
            self.run("add", "-A", "--", *paths)

    def unstage(self, paths: list[str]) -> None:
        """
        Take files out of the next commit, keeping the changes in the work tree.

        :param paths: paths relative to the folder
        :return: nothing
        """
        # `reset` works also before the first commit
        if paths:
            self.run("reset", "-q", "--", *paths)

    def commit(self, message: str) -> str:
        """
        Commit what is staged.

        :param message: the message, which cannot be empty
        :return: the short hash of the new commit
        :raises ValueError: if the message is empty, nothing is staged, or git has no identity
        """
        # an empty message or an empty commit is the user's mistake, said plainly
        if not message.strip():
            raise ValueError("write a commit message")
        if not self.run("diff", "--cached", "--name-only").stdout.strip():
            raise ValueError("nothing is staged")
        self.run("commit", "-m", message)
        return self.run("rev-parse", "--short", "HEAD").stdout.strip()

    def staged_outside(self) -> bool:
        """
        Tell whether something is staged outside the folder, when the folder is only a part of a larger repository.

        A commit takes everything that is staged, so the files outside the folder would go with it unseen.

        :return: true when the index holds a change that is not under the folder
        """
        # the same list twice: all the staged paths, and only those under the folder
        everything = self.run("diff", "--cached", "--name-only", "-z").stdout.split("\0")
        inside = self.run("diff", "--cached", "--name-only", "--relative", "-z").stdout.split("\0")
        return len(everything) != len(inside)

    def branches(self) -> list[str]:
        """
        List the local branches.

        :return: the names, the current one included
        """
        # an unborn repository has none yet
        done = self.run("branch", "--format=%(refname:short)", check=False)
        return [line.strip() for line in done.stdout.splitlines() if line.strip()]

    def checkout(self, name: str, create: bool = False) -> None:
        """
        Switch to a branch, or create it and switch.

        :param name: the branch name
        :param create: true to create it from the current commit
        :return: nothing
        :raises ValueError: if the name is not valid, or git refuses because of local changes
        """
        # `check-ref-format` rejects names that git would treat as options or paths
        self._valid_branch(name)
        self.run("checkout", "-b", name) if create else self.run("checkout", name)

    def init(self) -> None:
        """
        Create a repository in the folder.

        :return: nothing
        """
        # a plain `git init`, with `main` as the first branch
        self.run("init", "-q", "-b", "main")

    def diff(self, path: str, staged: bool, untracked: bool) -> str:
        """
        Show the changes of one file as a unified diff.

        :param path: the file, relative to the folder
        :param staged: true for what is staged, false for the work tree
        :param untracked: true for a new file, shown as all added
        :return: the diff text, cut when it is very long
        """
        # a new file has nothing to compare with: it is compared with an empty file, where exit code 1 is normal
        if untracked:
            done = self.run("diff", "--no-index", "--", "/dev/null", path, check=False)
        else:
            done = self.run("diff", *(["--cached"] if staged else []), "--", path)
        text = done.stdout
        if len(text.encode("utf-8")) > MAX_DIFF_BYTES:
            text = text.encode("utf-8")[:MAX_DIFF_BYTES].decode("utf-8", "ignore") + "\n… diff cut here"
        return text or "No textual changes (binary file or only the mode changed)."

    def log(self, count: int, path: str = "") -> list[str]:
        """
        List the latest commits, one line each, with no author and no file names.

        :param count: how many commits at most
        :param path: a file or folder to follow, relative to the folder, or an empty text for the whole history
        :return: lines with the short hash, the date and the subject; empty when there is no commit yet
        """
        # an unborn branch has no history, which is not a failure
        args = ["log", f"-{count}", "--date=short", "--format=%h %ad %s"]
        done = self.run(*args, *(["--", path] if path else []), check=False)
        return done.stdout.splitlines() if done.returncode == 0 else []

    def discard(self, path: str) -> None:
        """
        Throw away the work tree changes of a tracked file, restoring it from the last commit.

        :param path: the file, relative to the folder
        :return: nothing
        """
        # staged changes are kept: only the work tree goes back
        self.run("restore", "--", path)

    def has_remote(self) -> bool:
        """
        Tell whether a remote is configured.

        :return: true when there is at least one
        """
        # an empty list means there is nothing to fetch from or push to
        return bool(self.run("remote", check=False).stdout.strip())

    def fetch(self) -> None:
        """
        Download what is new on the remote, without changing any file.

        :return: nothing
        :raises ValueError: if there is no remote or it cannot be reached
        """
        # a failure says why: no remote, no network, no credentials
        self._need_remote()
        self.run("fetch", "--prune", timeout=GIT_NETWORK_TIMEOUT_SECONDS)

    def pull(self) -> None:
        """
        Bring in the remote changes of the current branch, only when no merge commit is needed.

        :return: nothing
        :raises ValueError: if the branches diverged, so the user decides how to join them
        """
        # fast-forward only: a real merge is a decision for the user
        self._need_remote()
        self.run("pull", "--ff-only", timeout=GIT_NETWORK_TIMEOUT_SECONDS)

    def push(self) -> None:
        """
        Send the commits of the current branch, creating the remote branch the first time.

        :return: nothing
        :raises ValueError: if there is no remote, or it refuses
        """
        # the first push of a branch sets its upstream
        self._need_remote()
        upstream = self.run("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
        args = ["push"] if upstream.returncode == 0 else ["push", "-u", "origin", "HEAD"]
        self.run(*args, timeout=GIT_NETWORK_TIMEOUT_SECONDS)

    def merge(self, name: str) -> None:
        """
        Merge a branch into the current one.

        :param name: the branch to bring in
        :return: nothing
        :raises ValueError: if the name is not valid, or the merge stops on conflicts
        """
        # a conflict leaves the markers in the files for the user to resolve and commit
        self._valid_branch(name)
        self.run("merge", "--no-edit", name)

    def delete_branch(self, name: str) -> None:
        """
        Delete a branch that is already merged.

        :param name: the branch
        :return: nothing
        :raises ValueError: if it is the current branch, or it has commits that are not merged
        """
        # `-d`, never `-D`: unmerged work is not thrown away
        self._valid_branch(name)
        self.run("branch", "-d", name)

    def _need_remote(self) -> None:
        """
        Fail with a clear message when there is no remote.

        :return: nothing
        :raises ValueError: if no remote is configured
        """
        # `git pull` would say the same in a longer way
        if not self.has_remote():
            raise ValueError("this repository has no remote")

    def _valid_branch(self, name: str) -> None:
        """
        Refuse names that git would read as options or that are not branch names.

        :param name: the branch name
        :return: nothing
        :raises ValueError: if it is not valid
        """
        # same check as for checkout
        if name.startswith("-") or self.run("check-ref-format", "--branch", name, check=False).returncode:
            raise ValueError(f"not a valid branch name: {name}")
