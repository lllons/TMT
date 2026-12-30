import agent_actions


def test_a_command_event_carries_its_output():
    event = agent_actions.action_event("bash", {"command": "x"}, "exit 0\n--- output ---\n5")
    assert event.detail["output"].endswith("5")


def test_an_edit_event_carries_its_diff():
    event = agent_actions.action_event(
        "patch_file", {"path": "c", "search": "a\nb", "replace": "a\nc"}, "Patched file: c")
    assert event.detail["diff"] == " a\n-b\n+c"
