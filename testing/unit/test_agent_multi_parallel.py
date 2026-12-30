import threading

import agent_actions
import agent_multi


def test_neighbouring_reads_run_together_and_a_write_stays_between():
    barrier, order = threading.Barrier(2, timeout=5), []

    def dispatch(call):
        if call["action"] == "read_file":
            barrier.wait()  # breaks unless both reads of a group are in flight
        order.append(call["path"])
        return call["path"]

    calls = [{"action": "read_file", "path": "a"}, {"action": "read_file", "path": "b"},
             {"action": "write_file", "path": "w", "content": ""},
             {"action": "read_file", "path": "c"}, {"action": "read_file", "path": "d"}]
    obj = {"action": "multi_tool", "calls": calls}
    real = agent_actions.execute_action
    agent_actions.execute_action = lambda call, context=None: dispatch(call)
    try:
        out = agent_multi.run(obj)
    finally:
        agent_actions.execute_action = real
    assert order.index("w") == 2
    assert [call["path"] for call, _ in agent_multi.ran(obj)] == ["a", "b", "w", "c", "d"]
    assert "BrokenBarrier" not in out
