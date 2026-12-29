"""TMT_AUTOCOMMIT commits the turn's files and nothing else."""

import subprocess
import tempfile
from pathlib import Path

import agent_git


def test_commits_only_the_named_files():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)

        def git(*args):
            return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout

        git("init", "-q")
        git("config", "user.name", "u")
        git("config", "user.email", "u@example.invalid")
        (root / ".gitignore").write_text("secret\n", encoding="utf-8")
        for name in ("mine.txt", "theirs.txt", "secret"):
            (root / name).write_text("x", encoding="utf-8")
        git("add", "theirs.txt")

        assert agent_git.commit_paths(["mine.txt", "secret", "gone.txt"], "add mine\nmore", root)
        assert git("log", "-1", "--pretty=%s", "--name-only").split("\n")[:3] == ["TMT: add mine", "", "mine.txt"]
        assert "A  theirs.txt" in git("status", "--porcelain")
        assert not agent_git.commit_paths(["mine.txt"], "again", root)
