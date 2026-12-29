"""The workspace walk skips the folders the root .gitignore names."""

import tempfile
import unittest
from pathlib import Path

import agent_file_ops


class GitignoreWalkTests(unittest.TestCase):
    def test_named_folders_are_pruned_and_a_narrowed_walk_still_enters_them(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".gitignore").write_text("/app/\nout/\nsrc/gen\n*.log\n!keep/\n", encoding="utf-8")
            for name in ("app/a.py", "sub/app/b.py", "x/out/c.py", "src/gen/d.py", "src/e.py", "keep/f.py"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("", encoding="utf-8")

            def files(top):
                return {path.as_posix() for path, _ in agent_file_ops.iter_workspace_files(top)}

            # `/app/` has a leading slash but no inner one, so only the root one is meant.
            self.assertEqual({".gitignore", "sub/app/b.py", "src/e.py", "keep/f.py"}, files(root))
            self.assertEqual({"a.py"}, files(root / "app"))


if __name__ == "__main__":
    unittest.main()
