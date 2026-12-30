"""Every Settings field that takes text, fed through the real console reader.

A key is echoed as one `*` per character and never drawn, typed or pasted.
"""

import io
import sys
import types
from unittest import mock

import agent_menu

SECRET = "tvly-QZXJ1234567890"


class _Console:
    """msvcrt standing in: each chunk is waiting at once, then a gap."""

    def __init__(self, *chunks):
        self.chunks = [list(chunk) for chunk in chunks]
        self.idle = 0

    def kbhit(self):
        if self.chunks and self.chunks[0]:
            return True
        # A gap long enough that the next chunk is not part of this read.
        self.idle += 1
        if self.chunks and self.idle > 30:
            self.chunks.pop(0)
            self.idle = 0
        elif self.idle > 100:
            # Nothing left and the screen still waiting: end it, not spin.
            raise EOFError("the script ran out")
        return False

    def getwch(self):
        self.idle = 0
        return self.chunks[0].pop(0)


class _Out(io.StringIO):
    encoding = "utf-8"


def _drive(screen, chunks, **more):
    console = _Console(*chunks)
    fake = types.ModuleType("msvcrt")
    fake.kbhit, fake.getwch = console.kbhit, console.getwch
    out, frames = _Out(), []
    region = agent_menu.LiveRegion(out)
    # Every whole frame the screen asked for, before the region diffs it.
    region.paint = frames.append
    with mock.patch.dict(sys.modules, {"msvcrt": fake}), \
            mock.patch.object(agent_menu, "_pending_keys", []):
        result = screen(stream=out, region=region,
                        key_reader=agent_menu._default_text_reader(), **more)
    return result, str(frames) + out.getvalue()


def _check_secret(screen, stored_by, **more):
    typed = list(SECRET) + ["\b", SECRET[-1]]
    for chunks in (typed + ["\r", "\r"], [SECRET + "\r\n", "\r", "\r"]):
        saved = []
        with mock.patch.object(agent_menu, stored_by,
                               lambda name, key: (saved.append(key) or "Saved.", True)):
            result, frames = _drive(screen, chunks, **more)
        assert saved == [SECRET] and result, (saved, result)
        assert "QZXJ" not in frames
        assert "*" * len(SECRET) in frames and "*" * (len(SECRET) + 1) not in frames


def test_the_api_key_field_takes_typed_and_pasted_keys_as_asterisks():
    _check_secret(agent_menu.api_key_screen, "_store_key", provider_id="openrouter")


def test_the_search_key_field_takes_typed_and_pasted_keys_as_asterisks():
    _check_secret(agent_menu.search_key_screen, "_store_search_key", backend="tavily")


def test_the_uninstall_field_takes_the_word():
    ran = []
    plan = __import__("agent_uninstall").plan()
    assert plan.possible, plan.refusal
    module = types.SimpleNamespace(plan=lambda: plan, execute=lambda p: ran.append(p))
    _drive(agent_menu.uninstall_screen, list("nope") + ["\r"] + list("uninstall") + ["\r"], module=module)
    assert ran == [plan]
