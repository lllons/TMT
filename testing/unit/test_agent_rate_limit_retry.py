"""A 429 is waited out and sent again; a spent daily allowance is not."""

from unittest import mock

import agent_providers


class _Response:
    def __init__(self, status_code, text="", headers=None):
        self.status_code, self.text, self.headers = status_code, text, headers or {}


def _send(replies):
    session = mock.Mock()
    session.post.side_effect = replies
    with mock.patch.object(agent_providers, "_session", return_value=session), \
            mock.patch.object(agent_providers.time, "sleep") as sleep:
        response = agent_providers._send("https://openrouter.ai/api/v1/chat/completions", {}, {}, "k")
    return response.status_code, [call.args[0] for call in sleep.call_args_list]


def test_waits_then_succeeds_honouring_retry_after():
    replies = [_Response(429, "slow down", {"retry-after": "7"}), _Response(429), _Response(200)]
    assert _send(replies) == (200, [7, 8])


def test_gives_up_after_the_last_wait():
    assert _send([_Response(429)] * 4) == (429, [2, 8, 20])


def test_a_daily_limit_is_not_waited_for():
    assert _send([_Response(429, "Rate limit exceeded: free-models-per-day")]) == (429, [])
