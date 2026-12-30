import tempfile
from pathlib import Path

import agent_actions
import agent_config


def test_a_broken_edit_says_so_and_a_good_one_stays_quiet():
    old = agent_config.ROOT_DIR
    with tempfile.TemporaryDirectory() as folder:
        agent_config.ROOT_DIR = Path(folder).resolve()
        try:
            run = agent_actions.execute_action
            assert "line 1" in run({"action": "write_file", "path": "a.py", "content": "def (:\n"})
            assert "Syntax" not in run({"action": "write_file", "path": "a.py", "content": "x = 1\n"})
            assert "b.json line 1" in run({"action": "write_files", "files": [{"path": "b.json", "content": "{"}]})
            assert "Syntax" not in run({"action": "write_file", "path": "tsconfig.json", "content": "// c\n{}"})
        finally:
            agent_config.ROOT_DIR = old
