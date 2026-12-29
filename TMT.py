"""Command-line entry point for TMT, the CLI coding agent."""

import argparse
import inspect
import sys
from pathlib import Path

# An editable install writes a fixed list of the modules it maps, built at
# install time. A module added to the project afterwards is invisible to it, so
# the console script loads this file and then fails importing a sibling that is
# sitting right beside it. Putting this file's own directory on the path first
# makes the siblings resolvable however TMT was started -- console script, -m,
# or the file directly -- and means a new module never needs a reinstall.
#
# First rather than last on purpose: TMT now runs inside arbitrary projects,
# and a project of its own with a file named agent_config.py would otherwise
# shadow TMT's.
_INSTALL_DIR = str(Path(__file__).resolve().parent)
if _INSTALL_DIR in sys.path:
    sys.path.remove(_INSTALL_DIR)
sys.path.insert(0, _INSTALL_DIR)

import os
import agent_config
import agent_history
import agent_images
import agent_menu
import agent_protocol
from agent_menu import (
    BottomPad, PromptBox, TypeAhead, clear_screen, opening_pad, render_command,
    render_status, render_task, run_startup,
)
from agent_config import (
    MUTATING_ACTIONS, console, default_workspace, set_workspace_root,
    workspace_needs_confirmation, workspace_refusal,
)
from agent_config import REQUIRED_KEYS
from agent_actions import authorizes_push, batch_summary, build_result_message, execute_action, trim_messages
# How a result message carries an image the model asked to look at.
# It answers with the plain string every caller built before images
# existed unless something actually attached one, so a turn that
# looked at nothing sends byte-for-byte the request it always sent.
from agent_actions import result_content
from agent_actions import READ_ONLY_ACTIONS, ACTION_LABELS, MAX_TURNS, action_event
# The two verbs that talk to the user, and the translation of the names
# they used to have. Imported rather than spelled out again: the loop's
# terminal check and the dispatcher's own branch must be the same string,
# and two copies of it are two chances for the turn to stop ending.
from agent_actions import END_CONVERSATION, SEND_MESSAGE, adopt_verb as _adopt_verb
from agent_actions import LEGACY_BLOCKED_KEY
# The paths an action named, taken from the request rather than parsed back
# out of the result. Imported rather than reimplemented: `note_work` needs
# exactly the list the transcript's own events are built from, and a second
# copy of that rule here would drift from the first without anything failing.
from agent_actions import _paths_named
from agent_model import (
    PARSE_FAILURE, ask_model, is_prose, is_synthetic, synthetic_reason,
)
from agent_ui import (
    OPENING_SUGGESTION, RUNNING_HINT, AgentEvent, LiveUI, ResponseHistory,
    Transcript, fallback_suggestion, render_response, validate_suggestion,
    wrap_lines,
)
import agent_checkpoint
import agent_git
import agent_ui
import agent_ci
import agent_commands
import agent_context
import agent_manager
import agent_panel
import agent_tips
import agent_tsui
from agent_session import Session
from agent_live_renderer import LiveRelay
from agent_setup import ensure_api_key, ensure_git_identity
from agent_splash import run_splash
from agent_prompt import get_system_prompt, invalidate_prompt, validate_action
from agent_execution import APP_REGISTRY, RUNNERS, open_app
from agent_file_ops import (
    append_file, copy_file, create_folder, delete_file, delete_folder, list_files,
    patch_file, read_file, read_lines, replace_lines, safe_path,
    write_file, write_files,
)

def stream_handler(live_ui, relay, state, transcript=None, session=None):
    """Turn model stream events into UI updates.

    Two destinations, and which one an event goes to is the whole distinction
    the interface rests on. The temporary ones -- the progress bar, the
    thinking word, the token and elapsed readout, the streamed reply -- go to
    `live_ui` and `relay`, which repaint one region in place. A progress
    message goes to the `transcript` instead, where it is printed once and
    kept: it is something the user is meant to still have at the end of the
    turn, and a row that gets repainted is exactly how it used to be lost.

    Progress is emitted here, as it arrives off the stream, rather than when
    the object finishes parsing. That is what makes it live.

    Only real generated content moves the UI on. Text never advances progress,
    so a long reply cannot produce one step per token.
    """
    def handle(event):
        kind, value = event
        if kind == "first_content":
            live_ui.meaningful_output()
        elif kind == "text":
            relay.feed(value)
        elif kind == "output":
            live_ui.add_output(value)
            # The same characters, to the same running total the meter reads,
            # so the readout climbs while the reply arrives instead of
            # standing still and then jumping when the turn ends.
            if session is not None:
                session.note_output(value)
        elif kind == "usage":
            live_ui.settle_tokens(value)
            # The provider's own count of what it generated. Kept so the
            # session's running total can be the exact figure rather than the
            # estimate it would otherwise have to fall back on.
            state["usage"] = value
        elif kind == "action":
            live_ui.intermediate_event(ACTION_LABELS.get(value, "Processing..."))
        elif kind == "progress":
            if transcript is not None and str(value).strip():
                transcript.emit_kind("progress", str(value).strip())
                state["progress_seen"].add(str(value).strip())
        elif kind == "next_step":
            # Held, not shown. It belongs immediately before the final block,
            # which has not been written yet.
            state["next_step"] = str(value)
        elif kind == "error":
            state["error"] = value
    return handle


def plain_text_in_force():
    """Whether the main agent's replies are read as plain text: tags only."""
    return (agent_protocol.normal(getattr(agent_config, "PROTOCOL", None))
            == agent_protocol.TAGS)


def _plain_kwargs(fn, plain):
    """`{"plain_text": True}` when asked for and `fn` can take it, else nothing.

    Nothing is passed under JSON, so that path calls `ask_model` exactly as it
    always did; and a stand-in written against the older signature keeps
    working rather than raising on a keyword it never heard of.
    """
    if not plain:
        return {}
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if "plain_text" in params or any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return {"plain_text": True}
    return {}


# How many unusable replies in a row a question may absorb before it is given
# up on. Unusable means the model produced nothing the loop could act on --
# JSON that would not parse, an action that failed validation, arguments the
# action itself rejected. Every one of those is handed back with the error so
# the model can correct it, which is a thing models are reliably good at, so
# the ceiling is here only to stop a model that cannot be corrected from being
# asked forever. It is deliberately not the round budget: a reply that could
# not be read is not a step of the user's work, and charging it as one meant a
# model with a comma out of place could exhaust a question it had not started.
MAX_INVALID_RETRIES = 6

# What the model is told about the SHAPE of a reply -- one that could not be
# read at all, prose where an action belonged, an action that would not
# validate or would not run -- lives in `agent_protocol.correction`, in both
# reply formats. Under JSON each sentence is byte for byte the one this module
# used to hold; under tags the same sentence states the tag contract, because
# a model asked for tags must never be corrected towards JSON. The unreadable
# one names the parser's own complaint, because "invalid JSON" without the
# position is a thing to guess at rather than a thing to fix; the one for an
# action that raised names the types, because `execute_action` reads its
# arguments straight off the object and a key of the wrong type is the mistake
# being made.
def _correction(kind, **fields):
    """A sentence about the shape of a reply, in the reply format in force now.

    Read at call time: Settings can change the format between two questions.
    """
    if plain_text_in_force():
        # The main agent under tags is taught plain text, so it is corrected
        # in plain text: no JSON, no "no prose", no old tags.
        return agent_protocol.correction(kind, agent_config.PROTOCOL,
                                         plain_text=True, **fields)
    return agent_protocol.correction(kind, agent_config.PROTOCOL, **fields)


# A tag parser's complaint quotes the model's own text back ("Text '...' sits
# loose inside ..."), and `console.print` reads square brackets as markup: a
# quoted "[/x]" is a closing tag with nothing open, which rich raises on. The
# JSON parser's complaints never carried the model's words, so this is new.
try:
    from rich.markup import escape as _escape_markup
except Exception:  # no rich: the plain console strips markup-shaped text itself
    def _escape_markup(text):
        return str(text)


# And what the turn records when the model never managed a usable reply. It
# says how many attempts it took rather than "it failed", because the next
# turn is shown this sentence and a count is a fact it can act on.
_UNUSABLE_OUTCOME = "the model could not produce a usable action in %d attempts"

# What the model is told after a `send_message`, so the turn goes on. It says
# the task is NOT finished in as many words, because the one mistake this verb
# invites is a model treating "I have told the user" as "I am done".
_MESSAGE_SENT = ("That was shown to the user. It did NOT end the task and the "
                 "task is not finished: send_message never ends anything. "
                 "Carry on with the work, and use end_conversation only when "
                 "you have actually finished.")

# The same, for the main agent under tags, whose final answer is plain text.
_MESSAGE_SENT_PLAIN = ("That was shown to the user. It did NOT end the task and "
                       "the task is not finished. Carry on with the work, and "
                       "give your final answer, in plain text with no action, "
                       "only when you have actually finished.")


def _plain_result(plain):
    """Keyword for `build_result_message`: nothing under JSON, so it is called as before."""
    return {"plain_text": True} if plain else {}


# What the USER is shown when a final answer is refused because the plan is
# not finished. One line, naming the step being waited on, because the plan
# itself is on screen a few columns to the right and repeating it here would
# say the same thing twice.
_PLAN_HELD = "Plan not finished - %d step%s outstanding, next is %s. Continuing."


def plan_block(session, obj):
    """The refusal for a terminal action the plan will not allow yet, or "".

    THE enforcement point for the planning contract, and the reason it is code
    in the loop rather than a line in the prompt: a rule the model is merely
    told about is a rule the model gets to decide it has satisfied. Here, a
    `respond` that arrives with steps outstanding is not executed at all. It
    is handed back as the model's own next input, with the outstanding steps
    named, and the turn carries on -- so a model that has decided it is
    finished simply finds itself still working.

    It cannot trap a session. Nothing here loops: the refusal costs a round
    from the turn's existing budget, and a model that keeps sending the same
    reply meets the identical-reply circuit breaker after three. Both of those
    end the turn with the reason recorded and the unfinished plan still on
    screen, which is the honest ending for work that was not finished.

    Three things are exempt, and each for its own reason.

    A turn with NO PLAN is not gated, which is most turns. The gate is a
    consequence of having made a plan, not a requirement to make one.

    A SYNTHETIC reply is one this program made up to report a failed call.
    There is no model behind it to send back to, and refusing it would hide a
    provider failure behind a plan the model never had the chance to finish.

    A PLAN THAT CANNOT ANSWER lets the answer through. Every other guard in
    this loop fails in that direction, and a broken plan object holding a
    finished piece of work hostage would be the worst outcome available.
    """
    if session is None or not isinstance(obj, dict):
        return ""
    action = obj.get("action")
    if not action or is_synthetic(obj):
        return ""
    try:
        import agent_plan
        return agent_plan.refusal(getattr(session, "plan", None), action)
    except Exception:
        return ""


def plan_held_line(session):
    """The one line the user is shown when an answer was held back."""
    outstanding = ()
    try:
        outstanding = session.plan.outstanding()
    except Exception:
        pass
    if not outstanding:
        return "Plan not finished. Continuing."
    return _PLAN_HELD % (len(outstanding), "" if len(outstanding) == 1 else "s",
                         "%s %s" % (outstanding[0].id, outstanding[0].title))


def review_block(session, obj):
    """The refusal for a terminal action the review will not allow yet, or "".

    The second half of the completion gate, sitting beside `plan_block` at
    both terminal sites and asked immediately after it. Two conditions, and
    NEITHER excuses the other: a complete plan does not excuse a review that
    failed, and a passed review does not excuse a plan with steps left. The
    brief asks for both to be enforced and this is what "both" means -- two
    questions asked in sequence, each able to hold the answer on its own.

    It is code and not a prompt rule for the reason the plan's gate is: a
    model told it must be reviewed is a model that can decide it has been.
    Here, a `respond` that arrives without a passing review is not executed at
    all. And it cannot be argued into passing either, because nothing the
    model writes reaches `ReviewState`: the only thing that moves that state
    is `agent_review.parse_result` over a reviewer agent's own output.

    Exempt on the same three grounds `plan_block` is exempt, and one more.
    A turn where no review is REQUIRED is not gated, which is most turns. A
    SYNTHETIC reply is a report this program made up about a failed call and
    there is no model behind it to send back to. A state object that RAISES
    lets the answer through. And a task that has been round the review loop
    its full number of times is released rather than held forever -- see
    `agent_review.limit_release`, which is the sentence that ending carries.
    """
    if session is None or not isinstance(obj, dict):
        return ""
    action = obj.get("action")
    if not action or is_synthetic(obj):
        return ""
    try:
        import agent_review
        return agent_review.refusal(getattr(session, "review", None),
                                    getattr(session, "plan", None), action)
    except Exception:
        return ""


def review_held_line(session):
    """The one line the user is shown when an answer was held for review."""
    try:
        import agent_review
        return agent_review.held_line(getattr(session, "review", None),
                                      getattr(session, "plan", None))
    except Exception:
        return "Review not finished. Continuing."


def verify_block(session, obj):
    """The refusal for a terminal action verification will not allow, or "".

    The third condition of the completion gate, and the one that is EVIDENCE
    rather than judgement. The plan says the work was done and the review says
    it looks right; neither of them ran anything. This one holds the answer
    until a command in this repository actually exited zero.

    It is code and not a prompt rule for the reason the other two are, and
    more so: a model told it must verify is a model that can decide it has.
    Here there is nothing to decide with. Nothing the model writes reaches
    `VerificationState` -- there is no key on the `verify` action that carries
    a status, and the only thing that moves that state is a process's exit
    code, read by `agent_verify_engine` from `subprocess`.

    Exempt on the same three grounds `plan_block` is exempt, and two more. A
    turn where no verification is REQUIRED is not gated, which is most turns.
    A task at the cycle limit is released rather than held forever. And a
    repository that offered NOTHING TO RUN is released too, because there is
    no evidence to be had there and a verifier that cannot verify holding
    finished work hostage is the worst outcome available -- see
    `agent_verify.limit_release`, which is the sentence either ending carries.
    """
    if session is None or not isinstance(obj, dict):
        return ""
    action = obj.get("action")
    if not action or is_synthetic(obj):
        return ""
    try:
        import agent_verify
        return agent_verify.refusal(getattr(session, "verify", None),
                                    getattr(session, "plan", None), action)
    except Exception:
        return ""


def verify_held_line(session):
    """The one line the user is shown when an answer was held for verification."""
    try:
        import agent_verify
        return agent_verify.held_line(getattr(session, "verify", None),
                                      getattr(session, "plan", None))
    except Exception:
        return "Verification not finished. Continuing."


# The actions whose whole purpose is to run something. Whether a run PROVED
# anything is not decided here and is not decidable here -- reading a
# program's output for the word "failed" is what once labelled a green test
# run a failure -- so what is recorded is the fact that it ran and what it
# was, and the reviewer is the one that reads the output and judges it.
#
# One verb rather than the two it used to be: `run_file` and `run_python` are
# gone and `bash` is the only way anything runs now.
_VERIFYING_ACTIONS = ("bash",)


def note_work(session, action, obj):
    """Tell the review state what this action actually did.

    The one place the runtime learns whether a task is substantial, and it
    learns it from actions that ran rather than from anything the model said
    about them. That is what makes `is_required` unarguable: a model can
    describe its work as small, and it cannot make `write_file` not have
    happened.

    Called after the action, beside the `MUTATING_ACTIONS` check that already
    knows which actions write, so the one place that knows which verbs mutate
    stays `agent_config` and `agent_review` stays pure state.

    Guarded to nothing. A session with no review state, or a state that
    raises, must not be able to end a turn that has already done its work.
    """
    if session is None:
        return
    if action == "multi_tool":
        # Once per call that RAN, under the call's own verb. A multi_tool is
        # whatever its calls were: a write inside one makes a passed review
        # stale exactly as the write would have on its own, a command inside
        # one is recorded as the run it was, and a list of reads leaves both
        # states exactly as they were. The ran list is `agent_multi`'s own
        # record of what happened, not the list that was asked for.
        try:
            import agent_multi
            pairs = agent_multi.ran(obj)
        except Exception:
            pairs = ()
        for call, _ in pairs:
            note_work(session, str(call.get("action", "")), call)
        return
    paths = None
    review = getattr(session, "review", None)
    if review is not None:
        try:
            # Not `elif`. Every other verb is one thing or the other -- a
            # write, or a run -- and `bash` is both: `make` rewrites the tree
            # AND is the run whose result the reviewer is shown. An `elif`
            # here made the first branch swallow it, so every command silently
            # stopped appearing under "WHAT VERIFICATION ACTUALLY RAN" the
            # moment `bash` joined MUTATING_ACTIONS. The two records answer
            # different questions and a verb is allowed to be in both.
            if action in MUTATING_ACTIONS:
                paths = _paths_named(action, obj)
                review.note_change(action, paths)
            if action in _VERIFYING_ACTIONS:
                # What ran, in the model's own words -- and only when it ran.
                #
                # The `path` fallback that used to sit behind `command` was
                # not the safety net it read as. A legacy `run_file` that
                # `adopt_verb` COULD translate always carries `command`, so
                # the fallback was never reached for it; the only object that
                # ever got there was one `adopt_verb` REFUSED -- an extension
                # with no runner -- which carries a path, carries no command,
                # and never ran at all. So the fallback's single live effect
                # was to record a refused command as verification, and that
                # record is quoted verbatim to the reviewer under the heading
                # "WHAT VERIFICATION ACTUALLY RAN". Fabricating a run in the
                # one readout whose whole job is to say what really happened
                # is the worst place in TMT to do it.
                detail = (obj or {}).get("command")
                if detail and not (obj or {}).get(LEGACY_BLOCKED_KEY):
                    review.note_run(action, str(detail))
        except Exception:
            pass
    # The same observation, to the state that gates on evidence. It has to be
    # told separately rather than sharing the review's record, because the two
    # go stale independently: a review passes over a diff and a verification
    # passes over a tree, and an edit after either one invalidates that one
    # whatever the other is doing. Guarded to nothing for the reason above --
    # a state that raises must not end a turn that has done its work.
    verify = getattr(session, "verify", None)
    if verify is not None:
        try:
            if action in MUTATING_ACTIONS:
                if paths is None:
                    paths = _paths_named(action, obj)
                verify.note_change(action, paths)
        except Exception:
            pass


def mutated(action, obj):
    """Whether this action changed the workspace: by its name, or by its calls.

    `MUTATING_ACTIONS` is read by verb name and is right for every verb but
    one. A `multi_tool` is whatever its calls were, and `agent_multi` records
    which of them ran, so it is asked rather than assumed -- a list of reads
    keeps the cached prompt and a passed review, and a list with one write in
    it drops both, exactly as the write would have on its own.

    A module that cannot answer reads as "it did", which is the safe
    direction here: a rebuilt prompt costs a walk, and a stale one describes
    files that are no longer there.
    """
    if action in MUTATING_ACTIONS:
        return True
    if action != "multi_tool":
        return False
    try:
        import agent_multi
        return bool(agent_multi.mutates(obj))
    except Exception:
        return True


def _panel_refresh(live_panel):
    """A callable that nudges whichever relay is current, or does nothing.

    Handed to the action context so a blocking action can make the right-hand
    column repaint while it works. It closes over the DICT rather than over a
    relay, so it goes on working when the next turn puts a new relay in --
    which is the same indirection `_panel_changed` already uses, for the same
    reason: a subscription per turn would stack a dead listener per question.

    Guarded to nothing. A repaint that fails is a repaint that did not happen,
    and it must never be able to fail the action that asked for it.
    """
    def refresh():
        relay = live_panel.get("relay")
        if relay is None:
            return
        try:
            relay.refresh()
        except Exception:
            pass
    return refresh


# How the approval question ends. The question itself is composed by
# `agent_bash`, which knows what is being asked; this is the half that knows
# what the keys are, and the two are kept apart on purpose -- a policy module
# that told the user which letter to press would be deciding a terminal's
# interface, and a terminal that restated the policy would be holding a second
# copy of it.
_APPROVE_KEYS = ("Type y and Enter to run it once, a to allow `%s` in this "
                 "project from now on, or anything else to refuse:")
# "allow it" rather than "run it": the same question is put for a command
# and for a deletion, and only one of those runs anything.
_APPROVE_ONCE = "Type y and Enter to allow it, or anything else to refuse:"


def _command_approval(prompt_box, live_panel, pad):
    """The callable that puts a bash command's ASK verdict to the user.

    It lives in the action context rather than being imported by `agent_bash`
    for the reason every other capability in that dict does: reading a terminal
    is the SESSION's, and a module that reached for one itself would be doing
    it from a background agent's thread, from a piped run and from the test
    suite as well -- where there is no terminal, no way to answer, and no
    per-test timeout to rescue a read that blocks forever. A context with no
    `approve` key is therefore the honest state of a run with nobody watching,
    and `agent_bash` answers an approval nobody can give with no.

    `is_interactive` is the same gate raw keyboard input goes through
    everywhere else in TMT, and it is asked first: any doubt that a human is
    there means no.

    The type-ahead reader is stopped for the length of the question and started
    again afterwards. That is not tidiness -- it is the one thing that would
    actually break: it reads stdin on its own thread for the whole of a turn,
    and two readers on one stdin take it in turns to swallow the user's
    characters. `delete_file` and `delete_folder` ask through this same
    callable now (`agent_actions._confirmation`), so their bare `input()` --
    which had exactly that defect, and printed its question past the live
    region as well -- is reached only by a caller with no session.

    The question goes through the live region's `ask_below`, which prints it
    permanently, takes the region DOWN with the caret restored, reads the
    answer, and paints the region again afterwards. Printing past a live
    region leaves its repaint arithmetic pointing at rows that have moved --
    and so does READING past one, which is the half that was still wrong:
    the terminal echoes the answer and the Enter that ends it, so the caret
    finished a row below where the region believed it was and one copy of its
    top row was orphaned in the scrollback per question. There was no caret
    on screen while the user typed, either.

    A Ctrl-C at the prompt is deliberately NOT caught: it means the user wants
    the turn to stop, and the loop already knows how to end one.
    """
    def approve(question, pattern=""):
        if not agent_menu.is_interactive(sys.stdout):
            return False
        typed = getattr(prompt_box, "typeahead", None)
        stopped = bool(typed is not None and typed.active and typed.stop())
        try:
            text = "%s\n%s" % (question, _APPROVE_KEYS % pattern
                               if pattern else _APPROVE_ONCE)
            # The question's rows, and one more for the row the answer is
            # typed on: the terminal echoes it and the Enter that ends it, so
            # that row is spent out of the scrollback exactly as a printed one
            # is. A pad that did not count it would put the region back one
            # row too low and scroll it off the foot of the window.
            pad.spend(text)
            pad.take(1)
            def read():
                # The raw answer, for `agent_bash` to read: it owns what "yes"
                # and "always" mean, and this returns what was typed rather
                # than an interpretation of it.
                return input().strip().lower()

            relay = live_panel.get("relay")
            if relay is not None:
                return relay.ask_below(text, read)
            console.print(text)
            return read()
        except (EOFError, OSError):
            # The terminal went away between the check and the read. Nothing
            # was approved.
            return False
        finally:
            if stopped:
                typed.start()
    return approve


def _question_asker(prompt_box, live_panel, pad):
    """The callable that puts an `ask_user` question to the user.

    It is in the action context rather than imported by `agent_ask` for the
    reason `approve` is: reading a terminal is the SESSION's, and only the
    session knows whether there is one. A context with no `choose` key is the
    honest state of a run with nobody watching -- which is exactly what a
    background agent's context looks like -- and `agent_actions` answers a
    question nobody can be asked with a refusal rather than a block.

    Everything structural here is `_command_approval`'s, deliberately, because
    the two do the same three things and getting any of them wrong looks
    identical: `is_interactive` is asked first and any doubt is no; the
    type-ahead reader is stopped for the length of the question and started
    again afterwards, because two readers on one stdin take it in turns to
    swallow the user's characters; and the block goes through the live
    region's `ask_below`, which prints it permanently and then takes the
    region DOWN for the read. Printing past a live region leaves its repaint
    arithmetic pointing at rows that have moved -- the defect that put ten
    stray box tops on a real terminal -- and so does reading past one.

    What differs is the read. An approval is a word and a line; this is ONE
    KEYSTROKE, so the answer arrives the instant it is pressed and the turn
    carries straight on. It also costs the pad nothing beyond the question
    itself: a raw key is not echoed, so no row of the scrollback is spent on
    the answer, where a typed line and its Enter spend one.

    Two keys are handled here rather than left to the caller:

      * Ctrl-C. `msvcrt` hands it back as an ordinary character and no signal
        is ever raised, so a loop reading raw keys would swallow the one
        gesture that stops a running turn. It is turned back into the
        exception the session loop already knows how to end a turn on --
        the same thing `TypeAhead.interrupt` exists to do.
      * Esc. It means the user was here and chose not to answer, and it
        returns "" so the question cannot take the session hostage.

    None and "" are different answers and both are used. None says the
    question was never put -- no terminal, or the input ended underneath it --
    and "" says a person was here and dismissed it. `agent_ask.answer` tells
    the model which, because "nobody was there" and "they said no" are
    entirely different facts and a model handed the wrong one reasons about a
    person who was never in the room.
    """
    def choose(text, keys):
        if not agent_menu.is_interactive(sys.stdout):
            return None
        accepted = tuple(str(key) for key in keys)
        typed = getattr(prompt_box, "typeahead", None)
        stopped = bool(typed is not None and typed.active and typed.stop())

        def read():
            while True:
                key = agent_menu.read_key(raw=True)
                # `read_key` coalesces a run of characters that were already
                # buffered into ONE string, because it is built for a field
                # being pasted into -- and a paste is exactly what a run of
                # fast keystrokes looks like from a console. A question wants
                # one key, so the first character of the run is the answer and
                # the rest is dropped. Without this, somebody typing "12"
                # quickly would answer neither 1 nor 2: the loop would compare
                # "12" against the offered keys, match nothing, and sit there.
                if key:
                    key = key[:1]
                if key is None:
                    # The input ended underneath the question. Nobody is
                    # going to answer it, which is the no-terminal case
                    # arriving late rather than a person declining.
                    return None
                if key == "\x03":
                    raise KeyboardInterrupt
                if key == "\x1b":
                    return ""
                if key == "\x04":
                    # End of transmission: the input is gone, not declined.
                    return None
                if key in accepted:
                    return key
                # Anything else is ignored and the question stays up. A
                # mistyped letter must not be read as a choice, and must not
                # count as a dismissal either.

        try:
            pad.spend(text)
            relay = live_panel.get("relay")
            if relay is not None:
                return relay.ask_below(text, read)
            console.print(text)
            return read()
        except (EOFError, OSError):
            # The terminal went away between the check and the read, so the
            # question was never really put.
            return None
        finally:
            if stopped:
                typed.start()
    return choose


def note_capability_choices(session):
    """Turn this turn's authorisation into the two states' completion rules.

    The one place a capability becomes a REQUIREMENT, and the reason it is one
    place is that the rule is one rule: a capability the user asked for must
    be satisfied before the answer goes out, and a capability they did not ask
    for must never hold an answer up.

    Both states already had exactly the right mechanism for this.
    `user_choice` is consulted first by `is_required` and is final in both
    directions, so setting it True means "this turn cannot end without one"
    and False means "nothing here can hold the answer". What changes is only
    where the answer comes from: it used to be read out of the task's PROSE --
    "please review this", "no need to run the tests" -- and it is now read
    from the capability commands, which are unambiguous and cannot be arrived
    at by accident. `agent_review.requests_review` and
    `agent_verify.requests_verification` still exist and still answer the
    question they always answered; they are simply no longer what authorises.
    That is the point of the feature: "verify this code" is a request to look
    at some code, and `/verify` is a request for the verification engine.

    Never None here, which is the other half of the change. Silence used to
    fall through to the runtime evidence -- enough changed files and a long
    enough plan turned a review on by itself -- and that is precisely the
    automatic activation the user is taking back. Silence now means no.

    The plan needs no equivalent. Its gate fires on a plan EXISTING with steps
    outstanding, and a plan can only exist if the `plan` action ran, which the
    runtime guard refuses without `/plan`. So an unauthorised plan cannot gate
    anything because it cannot be created in the first place.

    Called after `begin_turn`, never before, for the reason the two functions
    it replaces were: the retirement inside `begin_turn` resets every field on
    both states, so a choice recorded before it would be wiped by it. That is
    also where the capabilities themselves are adopted.
    """
    if session is None:
        return
    capabilities = getattr(session, "capabilities", None)
    review = getattr(session, "review", None)
    if review is not None:
        try:
            review.note_user_choice(
                bool(capabilities is not None and capabilities.review))
        except Exception:
            pass
    verify = getattr(session, "verify", None)
    if verify is not None:
        try:
            verify.note_user_choice(
                bool(capabilities is not None and capabilities.verify))
        except Exception:
            pass


def review_release_warning(session):
    """The line a released answer carries, or "" when nothing was released.

    Section 14 of the brief, and the half of it that is easy to get wrong. The
    cycle limit stops the review/fix loop; it must not also quietly stop the
    user being told. When an answer goes out with a review that never passed,
    this says so beside it.
    """
    try:
        import agent_review
        return agent_review.limit_release(getattr(session, "review", None))
    except Exception:
        return ""


def verify_release_warning(session):
    """The line a released answer carries when verification never passed."""
    try:
        import agent_verify
        return agent_verify.limit_release(getattr(session, "verify", None))
    except Exception:
        return ""


def release_warnings(session):
    """Every line a released answer has to carry, in pipeline order.

    Both gates can release for their own reasons and both releases have to be
    said. Silently letting an answer out under one of them would be exactly
    the failure the release mechanism exists to avoid -- an answer that reads
    as though the checks approved it.
    """
    return tuple(line for line in (verify_release_warning(session),
                                   review_release_warning(session)) if line)


def completion_block(session, obj):
    """The whole completion gate: (what to hand the model, what to show the user).

    ("", "") when the answer may go out. Asked at both terminal sites, before
    `execute_action` runs, so a refused `respond` leaves no trace of having
    happened -- it sets no `acted`, emits no event and reaches no user.

    The two conditions are asked in order and the FIRST to refuse decides,
    which is also how the pair is told apart: the line the user sees comes
    from whichever gate produced the refusal, rather than being guessed at
    afterwards from the refusal's wording. Asking the gates again a moment
    later could get a different answer -- a review settling on another thread
    is enough -- and a user shown "plan not finished" for a review that failed
    would go looking for the wrong thing.

    The plan comes first because it is the coarser statement: a turn with
    steps outstanding has not finished the work, and telling it what the
    review made of unfinished work would be answering a question nobody has
    reached yet.
    """
    held = plan_block(session, obj)
    if held:
        return held, plan_held_line(session)
    # Verification before review, which is the order of the pipeline and the
    # order the two are worth asking in. Verification is evidence and costs a
    # subprocess; review is judgement and costs a whole agent run -- and the
    # reviewer's brief carries what verification found, so a review requested
    # before anything ran is a review of unverified work. A model told about
    # the review first would go and get one, and then be told to verify, and
    # then need a second review because the fixes made the first one stale.
    held = verify_block(session, obj)
    if held:
        return held, verify_held_line(session)
    held = review_block(session, obj)
    if held:
        return held, review_held_line(session)
    return "", ""


def persist_context(session, task, history, transcript=None):
    """Write this task's real outcome into the project's memory. Returns "".

    Called at both `end_conversation` sites, and the position is the whole
    point: AFTER `completion_block` has let the ending through and AFTER
    `execute_action` has run it. So the order a task actually goes in is

        work -> verify -> review -> persist -> end

    and this can never release an answer that the plan, the verification or
    the review was holding. It is not asked until all three have agreed, and
    nothing looks at what it returns.

    It is deliberately NOT reached from `send_message`. A model saying "I have
    implemented the feature" is a sentence, not evidence, and a message that
    finalised the record would let a task be written down as finished halfway
    through doing it. What gets recorded here comes from the state objects --
    the plan's own steps, a verification result built from exit codes, a
    parsed review verdict -- and from the paths the transcript actually saw
    written.

    Guarded to "" whatever happens. A read-only checkout, a file somebody
    replaced with a directory, a memory module that will not import: none of
    them may stop an answer the user has already waited for.
    """
    try:
        wrote = agent_session_files(history)
        outcome = session.context.finalize(
            task, plan=session.plan, verify=session.verify,
            review=session.review, wrote=wrote)
    except Exception:
        return ""
    # Said only when it failed, and only then. A note written successfully is
    # housekeeping the user did not ask to watch; a note that could NOT be
    # written is the difference between this session being remembered and not.
    if transcript is not None and outcome.status == agent_context.FAILED:
        transcript.emit_kind("warning", str(outcome))
    return ""


def agent_session_files(history):
    """Which paths this turn measurably touched, from the transcript's events.

    `agent_session.files_touched` rather than a second walk of the same
    events: it is already the rule for "what did this turn do", it reads the
    events the transcript printed, and it contributes nothing rather than a
    guess for an event that names no path.
    """
    try:
        import agent_session
        return agent_session.files_touched(history)
    except Exception:
        return ()


def is_send_message(obj):
    """Whether this reply talks to the user WITHOUT ending the task.

    One shape means it and there is nothing else to check: the verb.
    `send_message` has no terminal meaning at all, so the turn cannot end on
    it however it is written, whatever other keys ride along, and whatever the
    model forgets. A `send_message` carrying `"final": true` is still a
    message; the key is not read here and is not read anywhere.

    That absence is the feature. This used to be two shapes -- `announce`, and
    `respond` with `final: false` -- and the second was a flag on the action
    that DOES end the task, so forgetting it failed silently in the worst
    direction: "I'll read the parser first" ending the turn with the parser
    unread, the work undone and the user having to ask again. There is no flag
    to forget now. The two meanings are two verbs, and neither can be written
    as the other.

    A reply using the old names never reaches this: `agent_actions.
    canonical_action` has already translated it, and it translates the MEANING
    -- a `respond` that carried `final: false` arrives here as a
    `send_message`, which is what it always meant.
    """
    return isinstance(obj, dict) and obj.get("action") == SEND_MESSAGE


def send_message(obj, transcript):
    """Show a message and return whether there was anything to show.

    It goes to the transcript, not through `finish_response`: it is permanent,
    it belongs in the scrollback with the rest of the turn, and it is not the
    answer, so it must not be drawn in the answer's box.
    """
    said = " ".join(str((obj or {}).get("message") or "").split())
    if not said:
        return False
    transcript.emit_kind("progress", said)
    return True


def declared_events(obj, transcript, state):
    """Emit the public events an action object declared, in order.

    Covers two cases the stream cannot. A blocking request has no stream, so
    its `progress` arrives only here; and the `events` array is read from the
    finished object because a partially parsed array entry is not yet a fact.
    Anything already shown live is skipped, so nothing appears twice.
    """
    if not isinstance(obj, dict):
        return
    progress = obj.get("progress")
    if isinstance(progress, str) and progress.strip() and progress.strip() not in state["progress_seen"]:
        transcript.emit_kind("progress", progress.strip())
        state["progress_seen"].add(progress.strip())
    declared = obj.get("events")
    if isinstance(declared, list):
        for payload in declared:
            transcript.emit(AgentEvent.from_payload(payload))
    step = obj.get("next_step")
    if isinstance(step, str) and step.strip() and not state.get("next_step"):
        state["next_step"] = step


def resolve_suggestion(state, history):
    """The next-step hint to show, guaranteed short and guaranteed true.

    Three sources, in order of preference: what the model offered, a shorter
    rewrite of it, and what the turn's own history says happened. The last of
    those is why the hint can never describe work that was not done -- it is
    read off the events, not invented.

    A hint is decoration. Nothing here may fail a turn, so every path ends in
    a usable string.
    """
    offered = state.get("next_step")
    ok, cleaned, _ = validate_suggestion(offered)
    if ok:
        return cleaned
    if cleaned:
        # Offered but too long. The truncation is already correct and already
        # relevant, which beats a generic line and costs no extra request.
        return cleaned
    return fallback_suggestion(history)

def _console_line():
    """One line from the console, or None when the input has ended.

    The prompt box falls back to this wherever raw keys cannot be read. It
    goes through the same console every other prompt in TMT uses rather than
    reading the stream directly, so encoding, history and interruption behave
    as they already do.
    """
    try:
        return console.input("")
    except (EOFError, KeyboardInterrupt):
        return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="tmtcode",
        description="A CLI coding agent that works on one project directory.",
        epilog="Run it inside a project and that project is the workspace. "
               "TMT's own installation is never the workspace unless you are "
               "standing in it.",
    )
    # ONE variadic positional, read differently in the two modes, because two
    # positionals cannot be told apart here: argparse would give
    # `tmtcode --ci run the tests` its first word as the workspace and leave
    # the rest as a task, silently, and the run would work on the wrong
    # directory. So the words are collected and `parse_args` decides what they
    # were, which is also where the error for two directories already lived.
    parser.add_argument(
        "words", nargs="*", default=[], metavar="PATH",
        help="without --ci: the project TMT may modify (default: the current "
             "directory). It selects a directory; it never creates one. "
             "With --ci: the task to run, and several words are joined so "
             "quoting is optional.",
    )
    parser.add_argument(
        "--dir", dest="dir_option", default=None, metavar="PATH",
        help="the same thing as the positional PATH, kept for existing use.",
    )
    # CI mode. One task, no screens, no questions, a hard bound on both how
    # long and how many turns, and an exit code to branch on. The flags are
    # validated in `agent_ci` rather than by argparse `type=`, so a bad value
    # is refused with a sentence saying what to write instead -- and so the
    # same check answers for a caller that builds the options itself.
    parser.add_argument(
        "--ci", action="store_true",
        help="run one task non-interactively and exit with a status code. "
             "No splash, no menu, no prompts: an approval nobody can give is "
             "refused rather than waited on.",
    )
    parser.add_argument(
        "--max-turns", dest="max_turns", default=None, metavar="N",
        help="CI only: how many turns the task may take (default %d)."
             % agent_ci.DEFAULT_MAX_TURNS,
    )
    parser.add_argument(
        "--timeout", dest="timeout", default=None, metavar="SECONDS",
        help="CI only: the wall clock for the whole run (default %g). It is "
             "checked between actions, so a command already running finishes "
             "under its own limit." % agent_ci.DEFAULT_TIMEOUT,
    )
    parser.add_argument(
        "--json", dest="as_json", action="store_true",
        help="CI only: print one JSON object to stdout with the result. "
             "Everything a person would read goes to stderr instead, so the "
             "object is the only thing on stdout and a pipeline can parse it.",
    )
    parser.add_argument(
        "--allow-push", dest="allow_push", action="store_true",
        help="CI only: permit `git push`. Off by default -- most CI jobs "
             "should fix and check without pushing, and a push from an "
             "unattended run is the one action nobody can take back.",
    )
    # The front end for THIS run only. Nothing is written: the saved choice is
    # the Settings row, and this flag (like TMT_UI) is the way back to Python
    # when the saved one cannot start. No default, so "not given" is None and
    # the environment and the saved setting get their turn.
    parser.add_argument(
        "--ui", dest="ui", choices=agent_config.UIS, default=None,
        help="the front end for this run: python (the default) or typescript. "
             "Overrides the saved Settings choice and the TMT_UI environment "
             "variable for one run.",
    )
    # Not for people. Set by the TypeScript front end when it starts this same
    # program as its backend: JSON lines over stdin and stdout, no terminal.
    parser.add_argument(
        "--backend-stdio", dest="backend_stdio", action="store_true",
        help=argparse.SUPPRESS,
    )
    # Not for people either. Set by the TypeScript front end to run the Python
    # startup screens (splash, menu, API key, git identity) on the real
    # terminal, once at launch and again after `/back`. See `run_prelude`.
    parser.add_argument(
        "--tui-prelude", dest="tui_prelude", action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    if args.tui_prelude and args.ci:
        # Screens are exactly what a CI run must never draw, so the two do not
        # combine: refused rather than one of them quietly winning.
        parser.error("--tui-prelude cannot be combined with --ci.")
    words = list(args.words or [])
    if args.ci:
        # Every word is the task; the workspace comes from --dir or from where
        # the run was started, exactly as it does with no argument at all.
        args.task_words = words
        args.project = None
    else:
        args.task_words = []
        if len(words) > 1:
            parser.error("PATH takes one directory; %d were given. A task on "
                         "the command line needs --ci." % len(words))
        args.project = words[0] if words else None
    if args.project and args.dir_option and args.project != args.dir_option:
        parser.error(
            "PATH and --dir name different directories; give only one."
        )
    args.directory = args.dir_option or args.project
    return args


def resolve_workspace(directory=None, ask=None):
    """Settle the workspace once, before anything can reach the disk.

    Returns the resolved root, or None when the run must not start. The checks
    are front-loaded on purpose: once TMT is running, every path it touches is
    judged against this root, so this is the decision that bounds the session.
    """
    candidate = directory or default_workspace()
    refusal = workspace_refusal(candidate)
    if refusal:
        console.print(f"[red]Not a usable workspace:[/red] {refusal}")
        console.print("Run TMT from inside a project, or name one with --dir.")
        return None
    root = set_workspace_root(candidate)
    if workspace_needs_confirmation(root):
        console.print(f"\n[yellow]{root}[/yellow] already has files in it and is not a git repository.")
        console.print("TMT can create, overwrite and delete files there, and nothing it does will be recoverable.")
        answer = (ask or console.input)("Use it as the workspace? (y/N): ")
        if answer.strip().lower() != "y":
            console.print("[yellow]Stopped. No files were touched.[/yellow]")
            return None
    return root


def run_ci(args):
    """One task, non-interactively, with a status code. Returns the exit code.

    The whole of CI mode's launch path, and it is deliberately a SHORTER
    version of `main`'s rather than a different one: the same workspace
    resolution, the same credential store, the same session loop, the same
    tools and the same policy. What it leaves out is everything that needs a
    person -- the splash, the menu, the setup form, the git-identity offer --
    and what it adds is a bound, an answer for the questions nobody is there to
    answer, and a summary.

    Nothing here raises at the caller. Every way a run can fail to start is a
    `CIError` carrying its own exit code, and every way it can fail once
    started is a status in the result.
    """
    real_stdout = sys.stdout
    try:
        options_error = None
        try:
            turns = agent_ci.check_turns(args.max_turns)
            timeout = agent_ci.check_timeout(args.timeout)
            task = agent_ci.read_task(args.task_words, sys.stdin)
        except agent_ci.CIError as error:
            options_error = error
        if options_error is not None:
            print(str(options_error), file=sys.stderr)
            return options_error.code
        # The workspace, on the same terms as an interactive run and with the
        # one question it can ask answered NO. `workspace_needs_confirmation`
        # asks out loud before adopting a directory that already holds files
        # and has no version control, and the thing it is warning about --
        # "nothing it does will be recoverable" -- is exactly what an
        # unattended run must not agree to on the user's behalf.
        root = resolve_workspace(args.directory, ask=lambda _: "n")
        if root is None:
            print("CI mode will not adopt that directory unattended. Run TMT "
                  "in a git repository, or name one with --dir.",
                  file=sys.stderr)
            return agent_ci.EXIT_USAGE
        agent_config.refresh_model()
        agent_config.refresh_effort()
        # Included here, unlike refresh_auto_update below, because it changes
        # what the model is asked to write -- a pipeline's reply format is part
        # of what it runs, not a preference about how TMT looks after itself.
        agent_config.refresh_protocol()
        agent_config.refresh_project_context()
        # Deliberately NOT refresh_auto_update: a CI run never updates itself.
        # `run_splash` is what performs an update and it is not called here, so
        # this is a statement of intent rather than a guard -- a pipeline that
        # rewrote its own agent mid-job would be a pipeline nobody could
        # reproduce.
        if not agent_config.OPENROUTER_API_KEY and not agent_menu.provider_is_configured():
            print(agent_ci.NO_KEY, file=sys.stderr)
            return agent_ci.EXIT_USAGE
        run = agent_ci.Run(task=task, workspace=str(root), max_turns=turns,
                           timeout=timeout, allow_push=bool(args.allow_push))
        if args.as_json:
            # Everything a person would read goes to stderr, so the object is
            # the only thing on stdout. Rebound rather than passed through the
            # loop because the loop prints through `console` and through
            # `safe_write(sys.stdout, ...)` in a dozen places, and threading a
            # stream through all of them would be a much larger change than
            # the one feature asked for.
            sys.stdout = sys.stderr
        try:
            _session_loop(root, ci=run)
        except KeyboardInterrupt:
            run.finish(outcome="you stopped it with Ctrl-C")
        except Exception as error:      # noqa: BLE001 - a crash is a result
            run.finish(error="%s: %s" % (type(error).__name__, error))
        result = run.result()
    finally:
        sys.stdout = real_stdout
    if args.as_json:
        sys.stdout.write(result.to_json())
        sys.stdout.flush()
    else:
        print(result.human(), file=sys.stderr)
    return result.exit_code()


def run_prelude(args):
    """The Python startup screens on the real terminal, for the TypeScript UI.

    `main` from the splash to just before `_session_loop`, run as a process of
    its own so the front end can reuse these screens instead of porting them.
    This process draws and reads the terminal itself (the front end has handed
    it over), exactly as the Python UI does, and returns an exit code:

        0   start the session: every screen was passed and the screen is clear.
        10  the user chose Exit (the splash, the menu or the API key form, or
            Ctrl-C on any of them). Nothing is started.
        2   the workspace was refused (missing, a file, a filesystem root, the
            home directory). The reason has been printed.
        1   an unexpected error. The traceback is on stderr.

    The workspace is settled but never asked about: the directory that already
    holds files and has no git is the backend's question, put to the front end
    as an `approval` event once the session starts, and this process has no
    business asking it on a terminal the front end is about to take back.

    It runs again on `/back`, in a new process each time. A successful update
    inside `run_splash` restarts the process with the same argument list, which
    carries `--tui-prelude` and so lands back here (see `agent_update.restart`).
    """
    try:
        candidate = args.directory or default_workspace()
        refusal = workspace_refusal(candidate)
        if refusal:
            console.print(f"[red]Not a usable workspace:[/red] {refusal}")
            console.print("Run TMT from inside a project, or name one with --dir.")
            return 2
        root = set_workspace_root(candidate)
        if run_splash() == "exit":
            return 10
        agent_config.refresh_model()
        agent_config.refresh_effort()
        agent_config.refresh_protocol()
        agent_config.refresh_auto_update()
        agent_config.refresh_project_context()
        if run_startup(workspace=root) == "exit":
            return 10
        if not ensure_api_key():
            return 10
        ensure_git_identity()
        clear_screen()
        return 0
    except KeyboardInterrupt:
        # Ctrl-C on a startup screen means the user did not want to start, which
        # is how `run_splash` already reads it.
        return 10
    except Exception:                   # noqa: BLE001 - reported, never raised
        import traceback
        traceback.print_exc(file=sys.stderr)
        return 1


def main(argv=None):
    args = parse_args(argv)
    if getattr(args, "ci", False):
        # Before everything below, because everything below is for somebody
        # sitting in front of it.
        return run_ci(args)
    if getattr(args, "backend_stdio", False):
        # The TypeScript front end's backend. Before the workspace is resolved
        # and before any screen, because this process must never draw or ask
        # on the terminal: it speaks JSON lines and the front end owns the
        # screen. Imported here rather than at the top so a checkout without
        # the module still starts every other way.
        try:
            import agent_backend
        except ImportError as error:
            print("tmtcode: --backend-stdio is unavailable (%s)." % error,
                  file=sys.stderr)
            return 2
        return agent_backend.run(args)
    if getattr(args, "tui_prelude", False):
        # The TypeScript front end borrowing the Python startup screens. Before
        # the UI dispatch for the same reason `--backend-stdio` is: it must not
        # be sent back to the front end that started it.
        return run_prelude(args)
    # The front end. `chosen_ui` is the flag, then TMT_UI, then the saved
    # setting, and anything unreadable is Python. A TypeScript front end that
    # cannot start (no Node, not built, not a terminal) answers None and the
    # Python one runs exactly as it always has, so no setting can stop TMT
    # starting. It sits before `resolve_workspace` because the front end
    # resolves the workspace itself, through its backend. Never reached by CI:
    # that returned above, whatever is chosen.
    if agent_tsui.chosen_ui(getattr(args, "ui", None)) == "typescript":
        code = agent_tsui.launch(sys.argv[1:] if argv is None else list(argv))
        if code is not None:
            return code
    root = resolve_workspace(args.directory)
    if root is None:
        return
    # The launch screen, and it is the first thing on screen on every launch.
    # It comes AFTER the workspace is settled and before everything else:
    # `resolve_workspace` can refuse, and can ask the user a question, and a
    # splash drawn in front of a run that is not going to start would be a
    # welcome to a program that then exits.
    #
    # It may not return. A successful update replaces this process with a
    # fresh one running the code it just pulled, which comes back through
    # here and draws the same screen again -- see agent_update for why that
    # cannot loop.
    #
    # It draws nothing at all and returns "start" when the terminal cannot be
    # driven, so every piped run, every script and the whole test suite reach
    # the agent exactly as they did before this screen existed.
    if run_splash() == "exit":
        return 0
    # Settings may have moved the model since import, and a request built from
    # a stale value would quietly use the wrong one.
    agent_config.refresh_model()
    # And the effort level, for the same reason: it is stored beside the model
    # and would otherwise be written but never read, so /effort would last a
    # session and quietly revert on the next launch.
    agent_config.refresh_effort()
    # And the reply format, for the same reason: it is stored beside the model
    # and the effort level, and a toggle in Settings that was written and never
    # re-read would last one session and quietly revert.
    agent_config.refresh_protocol()
    # And whether TMT checks itself for updates. Read here beside the other
    # two so a setting toggled in the menu is live on the next launch rather
    # than written and never read -- the exact bug refresh_effort exists for.
    agent_config.refresh_auto_update()
    # And the project context, beside them and for the same reason: a
    # setting written by the menu and never re-read lasts one session and
    # quietly reverts. It is read in BOTH places the other three are --
    # here at launch and again in `_return_to_menu` -- because Settings is
    # reachable mid-session through `/back`, and a toggle that only took
    # effect at the next launch would look like a switch that does nothing.
    agent_config.refresh_project_context()
    # Once per launch, and never again in this session. It returns immediately
    # when the terminal cannot drive a menu, so a piped or scripted run reaches
    # the agent exactly as it did before this screen existed.
    if run_startup(workspace=root) == "exit":
        return 0
    # THE CREDENTIAL, AND ONLY NOW. It used to be taken before the menu, so
    # the first thing a new user saw after the wordmark was a form asking for
    # an API key -- a question in front of a program they had not been shown
    # yet. The menu comes first now: Start is what asks, Settings is where
    # somebody can do it beforehand instead, and Exit never asks at all.
    #
    # The menu has usually settled it by the time this runs. `run_startup`
    # takes a provider and a key when Start is chosen and nothing is
    # configured, so this is a no-op on that path -- what it still answers for
    # is the installation with no credential store at all, and the piped run
    # that never drew a menu to choose Start from.
    if not ensure_api_key():
        return
    # Offered once, and never blocking: a missing co-author address stops
    # commits, not the session, and the refusal explains itself when it happens.
    ensure_git_identity()
    # The startup menu has just been on this screen. Clearing it puts the
    # session at the top of the window: the header first, then the questions,
    # the work and the answers reading downward from it in the order they
    # happened. Once the window is full the terminal scrolls and the prompt
    # box, always the last thing written, stays at the foot of it.
    clear_screen()
    return _session_loop(root)


# Shadow text for the second prompt a bare `/note` asks for. It states what
# the line is for, because the box it is drawn in looks exactly like the one
# that takes a task and nothing else on screen would say otherwise.
NOTE_PLACEHOLDER = "Ask one question about this workspace"


# What the status row says while a note is being answered. The note agent is a
# whole model round trip, so this row stands for seconds; it names what is
# happening rather than animating, because nothing about it is measurable.
_NOTE_STATUS = "Answering your note..."


def _blocking_command(run, prompt_box, pad, agent_rows=None):
    """Run a slow command with the screen still looking like a screen.

    `PromptBox.ask` clears its region the moment it returns, and for the five
    commands that only read settings that is invisible -- the answer is
    printed within a millisecond and the box is drawn again under it. `/note`
    is a model round trip, so the same code left the user looking at a
    terminal with no prompt box in it for several seconds, which reads as TMT
    having exited rather than as TMT thinking.

    An ordinary turn already solves this: it builds a `LiveRelay` whose footer
    is the box, so the bottom of the screen keeps its shape while the work
    happens. This gives a blocking command the same treatment. The region is
    taken down before the answer is printed, because `render_command` writes
    straight to the stream and printing past a live region leaves its repaint
    arithmetic pointing at rows that have moved.
    """
    # Drawn to the box's own stream rather than to sys.stdout. They are the
    # same thing in a session and are not in a test, and a live region
    # painting to a different terminal from the box it is drawing is a bug
    # waiting for the first person who redirects one of them.
    relay = LiveRelay(stream=getattr(prompt_box, "stream", None),
                      footer=lambda size=None: prompt_box.running_lines(
                          RUNNING_HINT, size=size),
                      # The same column a turn's region draws. The box itself
                      # no longer composes one when it is a footer -- the
                      # relay owns it -- so a region built without this hook
                      # would take the plan off the screen for the length of
                      # the command.
                      panel=lambda columns, rows: (
                          prompt_box.panel().frame(columns, rows)
                          if prompt_box.panel() else None),
                      pad=pad, agent_rows=agent_rows)
    try:
        relay.set_status(_NOTE_STATUS)
        return run()
    finally:
        # Whatever happened -- an answer, a timeout, or Ctrl-C -- the terminal
        # goes back before anything else is written to it.
        relay.abort()


def _dispatch_command(task, session, manager, slow=None):
    """Answer a slash command, giving the ones that need it the register.

    `agent_commands.dispatch` takes a session and no more, which is right for
    the five commands that only read settings. `/note` needs the session's own
    register instead of the private one it would otherwise build, so that the
    note it starts is the same note the panel and `/agents` can see, and so
    its events reach the live region like any other agent's.

    Anything that is not a command still returns None here, so an ordinary
    task -- including one that merely begins with a path -- goes to the model
    exactly as it always did.
    """
    # With no wrapper supplied a slow command is simply called, so this stays
    # drivable with no terminal at all -- which is what the tests do.
    if slow is None:
        slow = lambda run: run()
    parsed = agent_commands.parse(task)
    if parsed is not None:
        name, argument = parsed
        if name == "note" and argument:
            # The one command that blocks long enough to be noticed. `slow`
            # keeps the box on screen while it runs.
            return slow(lambda: agent_commands.run_note(argument, session,
                                                        manager))
        if name == "agents" and not argument:
            return agent_commands._agents(argument, session, manager)
        if name == "undo":
            # It needs the register for one question, asked before it reads
            # anything: is something still writing. A worker or a background
            # command running while the tree is rewritten under it would leave
            # the restore and the worker both wrong, with neither able to tell.
            return agent_commands._undo(argument, session, manager)
    return agent_commands.dispatch(task, session)


def _still_running(manager):
    """What is still working, as a phrase, or "" when nothing is.

    Everything a session can have out at once, not only the fleet: the note
    agent and the reviewer live in slots of their own and `active_count`
    counts neither, so asking it alone would offer Settings while a review was
    reading the tree. All three are reasons the provider and the model must
    not move underneath them.

    Guarded to "", which is the safe direction here rather than the cautious
    one: a register that cannot answer must not be able to lock the user out
    of Settings for the rest of the session.
    """
    if manager is None:
        return ""
    try:
        parts = []
        agents = int(manager.active_count())
        if agents:
            parts.append("%d agent%s" % (agents, "" if agents == 1 else "s"))
        for record, name in ((manager.note(), "a note"),
                             (manager.review(), "a review")):
            if record is not None and not record.is_terminal():
                parts.append(name)
        return ", ".join(parts)
    except Exception:
        return ""


def _return_to_menu(session, manager, prompt_box, pad, root):
    """Step out to the startup menu and come back. True to resume, False to quit.

    What `/back` is: the session is left exactly as it is -- the conversation,
    the plan, every running agent -- and the startup menu is drawn over it
    with Resume where Start was. Nothing here touches the session, and that is
    the whole feature; the only state that changes is the screen.

    The settings are re-read on the way back for the reason `main` reads them
    on the way in: the user may have just changed one, and a setting that is
    written and never re-read lasts until the next launch and then quietly
    reverts. That was a real bug once, which is what `refresh_effort` exists
    for.

    A run that cannot draw a menu -- a pipe, a script, the test suite --
    resumes at once without clearing anything. `run_startup` would return
    "start" there anyway; what this avoids is the clear and the second header
    that would follow it, which on a pipe is output nobody asked for.
    """
    if not agent_menu.is_interactive(sys.stdout):
        return True
    choice = run_startup(workspace=root, resuming=True,
                         busy=lambda: _still_running(manager))
    if choice == "exit":
        return False
    agent_config.refresh_model()
    agent_config.refresh_effort()
    # The reply format too: Settings is reachable from here, and the very next
    # task should be asked in whichever format the user just chose.
    agent_config.refresh_protocol()
    agent_config.refresh_auto_update()
    # And the project context, beside them and for the same reason. This is
    # the site that makes the toggle actually work mid-session: Settings is
    # reachable from here, so a user who turns the context off in the menu
    # they just came back from expects the very next task to obey it.
    agent_config.refresh_project_context()
    # The menu owned the screen and has just let it go. The session opens
    # again the way it opened the first time -- cleared, header at the top --
    # and the pad is counted again from the row the cursor is now on, which is
    # the one moment it is answerable.
    clear_screen()
    # A different tip from the one this session opened on. Coming back through
    # the menu is the second of the two moments the user meets this screen, so
    # it is the second of the two places the rotation steps: a header that
    # redrew the same advice every time would stop being read after the first.
    drawn = render_status(workspace=root, prompt=False,
                          tip=agent_tips.next_tip())
    pad.reset(opening_pad(drawn or 0))
    return True


def _session_loop(root, ci=None):
    """Ask, answer, repeat, until the user leaves.

    `ci` is an `agent_ci.Run` when this is a CI run and None otherwise, and
    None means byte-for-byte the loop that was here before it existed. It
    changes five things and nothing else: where the task comes from, how many
    rounds it gets, whether the wall clock has gone, what an approval and a
    question answer, and that there is exactly one task. The tools, the
    gates, the policy and the workspace bounds are the same object in both
    modes -- CI is a mode of this agent, not a second one.
    """
    # The header is drawn once, as the session opens: the wordmark, the date,
    # and the directory this run may write to. Those cannot change while the
    # loop is running, and repeating them before every prompt only pushed the
    # conversation up the screen. The facts that do change -- the clock, the
    # provider, the model -- are stated by the prompt box instead, which is
    # drawn again for every question anyway.
    #
    # And one tip, which is the one row of this header that IS different every
    # time: `next_tip` steps the stored cursor, so a session opens on the tip
    # after the one the session before it opened on. It is fetched here rather
    # than inside the renderer because stepping it is a write, and a write
    # belongs at the moment the screen is actually being shown to somebody --
    # not in a function that tests, panels and pads all compose frames with.
    drawn = render_status(workspace=root, prompt=False,
                          tip=agent_tips.next_tip())
    # Blank rows enough to put the first prompt box at the foot of the window.
    # They live inside the live region and are given up one at a time as
    # permanent output is printed into it, so the session fills the window
    # downward from the header while the box stays where the eye left it, and
    # once they are gone the terminal's own scrolling keeps it there.
    #
    # Worked out here because here is the one moment it is answerable: the
    # screen has just been cleared, so the cursor is on a row we know rather
    # than one we would have to guess.
    pad = BottomPad(opening_pad(drawn or 0))
    # One session object for the run, and the only place the conversation
    # lives. It is created here and dropped when this function returns, so
    # nothing it holds can reach the next launch.
    session = Session(workspace=root)
    # One register of background agents for the run, beside the session and
    # with the same lifetime. It is built here rather than lazily because two
    # separate things read it -- the delegation actions, through the context,
    # and the panel, through the prompt box -- and a register created on first
    # use would give them one each, so the panel would draw an empty list
    # while workers ran.
    #
    # Its threads are daemons, so a session that ends with workers still
    # running cannot hold the process open.
    manager = agent_manager.AgentManager()
    # One before-picture keeper for the run, beside the session and the
    # register and with the same lifetime. It takes at most one snapshot per
    # turn, immediately before the first action that could change anything, so
    # a turn that only reads costs nothing at all -- and a turn that wrote is
    # one `/undo` away from being put back.
    #
    # Built here rather than hung on the Session because nothing in a turn
    # reads it: the loop takes the snapshot, and `/undo` reads the store off
    # disk rather than this object. It is the loop's, like the register.
    checkpoints = agent_checkpoint.Checkpointer()
    # One box for the session. It draws its own frame each time it is asked,
    # so nothing needs redrawing between turns, and the console keeps being
    # the line reader on any run that cannot take raw keys -- a pipe, a
    # redirect, the test suite -- so a scripted run behaves as it always did.
    # What the user has already typed, in the two tiers Up walks back through.
    #
    # Both belong to the SESSION rather than to a box or to a turn's reader.
    # `pending` outlives every reader built for it: somebody who queued three
    # lines during one turn and wants to fix the third while the next turn
    # runs is asking about a line the current reader never saw. `typed` is the
    # lines that have already been answered, recorded as they are dispatched
    # so that a line is in exactly one of the two at any moment.
    #
    # Memory only. A task line carries whatever was pasted into it, and
    # writing that into INSTALL_DIR beside `.tmt_effort` is a decision the
    # user has not made.
    pending = agent_history.PendingQueue()
    typed_history = agent_history.History()
    prompt_box = PromptBox(line_reader=_console_line, session=session, pad=pad,
                           completer=agent_commands.completions,
                           completed=agent_commands.completed,
                           manager=manager, history=typed_history,
                           queue=pending)
    # Which live region the panel currently belongs to. A worker changing its
    # activity label happens on its own thread, and the relay repaints only
    # when the reply or the status row moves -- so without a nudge the panel
    # would sit still through everything the workers actually did and catch up
    # only when something else forced a frame.
    #
    # One subscription for the whole session, holding the CURRENT relay rather
    # than closing over one: a relay belongs to a single turn and is taken
    # down at the end of it. `refresh` only marks the region dirty, so this
    # stays a notification and never becomes a paint from a worker thread,
    # which is the rule the whole live surface depends on.
    # One builder for the rows drawn under the main progress bar, shared by
    # the turn's own live region and by any blocking command that has to
    # hold the screen. `visible_agents` rather than `list`, so a finished
    # agent's row stays for the retention window and then goes, exactly as
    # its card does -- the two are the same fact drawn twice and they must
    # disappear together.
    #
    # The reviewbot's rows go on the end of the same strip, because it is one
    # of these agents: same loop, same record, same background thread. What it
    # is not is one of the fleet -- it lives in the manager's own review slot
    # rather than in the register, so `visible_agents` never returns it and it
    # had no row at all until it was asked for by name. A review blocks the
    # whole session for as long as it takes, and for the whole of that time
    # the only thing on screen about it was the word "Running" in the column.
    #
    # Last rather than first: the fleet cannot be running at the same time --
    # `agent_actions._review` refuses to start a review while any worker is
    # live -- so in practice one of the two lists is always empty, and the
    # order only decides which way round they would appear if that ever
    # changed. The reviewer is the subordinate of the two.
    agent_rows = lambda columns: (
        agent_panel.agent_status_rows(manager.visible_agents(), columns,
                                      stream=sys.stdout)
        + agent_panel.reviewbot_rows(manager.review(), session.review, columns,
                                     stream=sys.stdout))
    # Lines the user typed while a turn was running are on `pending`, built
    # above. They are answered before the next question is asked, in the order
    # they were entered, and taken ONE AT A TIME rather than drained into a
    # list here -- a line still on the queue is a line the user can still
    # reach with Up and correct, and one lifted into a local list would be
    # waiting to run with no way back to it.
    live_panel = {"relay": None}

    def _panel_changed(name, record):
        relay = live_panel.get("relay")
        if relay is not None:
            relay.refresh()

    manager.subscribe(_panel_changed)
    placeholder = OPENING_SUGGESTION
    notice = ""
    if ci is not None:
        # The one task, put where a typed one would have gone. The loop takes
        # a queued line before it draws a box, and `render_task` echoes it into
        # the scrollback exactly as it echoes a typed one -- so the record
        # cannot tell them apart, which is right, because what happened is the
        # same thing. Nothing reads stdin on this path at all.
        pending.add(ci.task)
    while True:
        if pending.count():
            # Something the user typed while the last turn was running. It is
            # taken before the box is drawn, so a queued line is answered
            # rather than sitting behind a prompt nobody is looking at, and it
            # is echoed into the scrollback by `render_task` below exactly as
            # a typed one is -- the record must not be able to tell them
            # apart, because the user cannot either.
            answer = pending.pop()
            asked_at = None          # it runs now; the box stamped the earlier question
        elif ci is not None:
            # One task, and it has been answered. A CI run must never reach
            # `ask`: there is nothing on the other end of it, and a read that
            # blocked would be a pipeline that hung with no output.
            break
        else:
            # Shadow text, and nowhere else. The opening line on the first
            # question and the last turn's hint after that: `ask` returns what
            # was typed, and an untouched box returns the empty line it
            # actually holds, never the line drawn in it.
            answer = prompt_box.ask(notice or placeholder)
            asked_at = prompt_box.asked_at
            notice = ""
            if answer is None:
                break
            if prompt_box.cancelled:
                # Said inside the box, as shadow text for the next question
                # only: a line printed above it scrolled the header and stayed.
                notice = "Use 'quit' or 'exit' to close."
                continue
        task = answer.strip()
        if task.lower() in {"quit", "exit", "/quit", "/exit"}:
            break
        if not task:
            continue
        # It has left the queue and is about to run, so this is the moment it
        # stops being editable and becomes history. Recorded HERE rather than
        # at the box for that reason: a line recorded when it was typed would
        # be in both tiers at once, and an edit of it would leave the version
        # before the edit sitting underneath the corrected one.
        #
        # Slash commands are recorded too. `/model` and `/effort` take an
        # argument, and re-reaching one to change the argument is exactly what
        # a history is for.
        typed_history.record(task)
        # A slash command is answered here and never becomes a request. The
        # test is the parser's, not a prefix check: a task that happens to
        # start with a path is not a command and goes to the model exactly as
        # it always did.
        # Slow commands keep the prompt box on screen while they run.
        slow = lambda run: _blocking_command(run, prompt_box, pad,
                                             agent_rows=agent_rows)
        answered = _dispatch_command(task, session, manager, slow=slow)
        if answered is not None:
            render_task(task, moment=asked_at)
            # The rows just printed take blank rows from the pad, the same
            # as any other permanent output, so the box does not move. The
            # placeholder is left alone: asking what the model is does not
            # change what the last turn suggested doing next.
            pad.take(2 + (render_command(answered) or 0))
            # A command that needs a second line asks for it here, on the
            # same box, and its answer is printed like any other command's.
            # Only an interactive run can reach this: the piped reader takes
            # one task per line, so a two-stage prompt is unreachable from a
            # pipe or from the test suite -- which is exactly why the inline
            # `/note <question>` form is the one that works everywhere and
            # this is only the convenience on top of it.
            if answered.prompt_for == "note":
                asked = prompt_box.ask(NOTE_PLACEHOLDER)
                if asked is not None and asked.strip() and not prompt_box.cancelled:
                    render_task(asked.strip(), moment=asked_at)
                    answer = slow(lambda: agent_commands.run_note(
                        asked.strip(), session, manager))
                    pad.take(2 + (render_command(answer) or 0))
            # `/back`. The menu is drawn over the session and the session is
            # untouched behind it: nothing is cleared, nothing is cancelled,
            # no agent is waited for. Choosing Exit there ends TMT, which is
            # the same thing Exit has always meant on that screen.
            if getattr(answered, "to_menu", False):
                if not _return_to_menu(session, manager, prompt_box, pad, root):
                    break
                # The screen is new but the conversation is not, so the hint
                # the last turn left is still the right thing to suggest.
                continue
            continue
        # The question, into scrollback. The box that collected it is a live
        # region and has already been taken down, so this is the only record
        # of what was asked -- and it belongs above the work the answer came
        # out of, which is why it is written here rather than at the end.
        render_task(task, moment=asked_at)
        pad.take(2)              # the caption and the marker row it just wrote
        # Authority to push comes from this task's wording alone, decided once
        # here so nothing the model later writes can widen it.
        # The register goes in the context beside the push authority, because
        # that is how the delegation actions reach it. A context without the
        # key is the honest state of an install where background agents are
        # not available, and every one of those actions answers a missing
        # manager in words rather than raising -- which is also what a
        # background agent's own context looks like, so a worker asking to
        # spawn a worker is told it cannot.
        context = {# A push needs the user's own words, and in CI it needs the
                   # flag as well. Both, not either: `--allow-push` on a task
                   # that never mentioned pushing still does not push, and a
                   # task that says "push to main" run without the flag does
                   # not either. An unattended push is the one action nobody
                   # can take back, so it wants two statements of intent --
                   # one in the pipeline's configuration, one in the task.
                   "push_authorized": (authorizes_push(task)
                                       and (ci is None or ci.allow_push)),
                   "manager": manager,
                   # The plan for THIS task. The session holds one Plan for
                   # its whole life and empties it in `begin_turn`, which runs
                   # a few lines below this -- so the object put in here is
                   # the right one and it is empty by the time the model can
                   # reach it. That is why the session resets the plan in
                   # place rather than assigning a new one.
                   "plan": session.plan,
                   # The review for THIS task, put here for the same reason
                   # and with the same warning as the plan above: the session
                   # holds one ReviewState for its whole life and empties it
                   # in `begin_turn`, a few lines below. Rebinding it there
                   # would leave the review action writing into one object
                   # while the completion gate read another -- the gate
                   # silently off, with nothing anywhere to notice it by.
                   "review": session.review,
                   # The verification for THIS task, put here for the same
                   # reason and with the same warning as the two above: the
                   # session holds one VerificationState for its whole life
                   # and empties it in `begin_turn`, a few lines below.
                   "verify": session.verify,
                   # How the verify action tells the screen a check finished.
                   # `live_panel` is built before this dict and re-pointed at
                   # each turn's relay, exactly as the manager's own panel
                   # subscription is -- so this closure keeps working across
                   # turns without stacking a listener per question. A
                   # verification blocks the loop for as long as its commands
                   # take, and without this the column would stand still for
                   # the whole of it.
                   "refresh": _panel_refresh(live_panel),
                   # Which of the three higher-level capabilities this task's
                   # own wording authorised. Put here for the same reason and
                   # with the same warning as the three states above: the
                   # session holds one Capabilities for its whole life and
                   # re-reads it in `begin_turn`, a few lines below. Rebinding
                   # it there would leave `execute_action` asking a set of
                   # flags nothing writes to -- authorisation switched off,
                   # with no error and nothing on screen to notice it by.
                   #
                   # This is the object the runtime guard reads. It is filled
                   # from the user's typed line and from nothing the model,
                   # a worker or a tool result produced.
                   "capabilities": session.capabilities,
                   # This project's persistent memory, so the
                   # `project_context` action can reach it. Unlike the four
                   # above, this object is NOT retired by `begin_turn` and is
                   # the same one for the whole session -- it belongs to the
                   # project rather than to the task -- so the warning that
                   # goes with those four does not apply to it. It resolves
                   # its own root per call, so it needs nothing here to keep
                   # it pointed at the right workspace.
                   "context": session.context,
                   # The user's own words, verbatim. The reviewer treats this
                   # as the source of truth and checks the implementation
                   # against it, so it must be what was actually asked rather
                   # than the model's account of what was asked.
                   "task": task,
                   # How an ASK verdict from the command policy reaches a
                   # human. It is HERE, in the context, rather than imported
                   # by `agent_bash`, because reading a terminal is the
                   # session's and only the session knows whether there is
                   # one: a module that reached for stdin itself would do it
                   # from a background agent's thread, from a piped run and
                   # from the suite as well. A context without this key is
                   # the honest state of a run with nobody to ask -- which is
                   # exactly what a worker's own context looks like -- and
                   # `agent_bash` answers an approval nobody can give with no.
                   # In CI both of these are the run's own, which answer
                   # without reading anything: an approval is refused and a
                   # question reports that nobody is there. Substituted here
                   # rather than inside the two builders so the interactive
                   # callables keep exactly the shape they had, and so there
                   # is one place to read to find out what a CI run can be
                   # asked -- which is nothing.
                   "approve": (ci.approve if ci is not None
                               else _command_approval(prompt_box, live_panel, pad)),
                   # How `ask_user` puts a question to the person watching.
                   # Beside `approve` and for its reason exactly: reading a
                   # terminal is the session's, and a context without this key
                   # is the honest state of a run with nobody there -- a pipe,
                   # a script, the suite, a background agent's own context --
                   # where `agent_actions._ask_user` answers with a refusal
                   # that tells the model to decide for itself, rather than
                   # blocking on a keystroke that will never arrive.
                   "choose": (ci.choose if ci is not None
                              else _question_asker(prompt_box, live_panel, pad))}
        # The first-prompt initialisation, and it is HERE rather than at
        # launch on purpose: a directory appearing in somebody's project
        # because they started a program and then changed their mind is
        # litter. The user has now actually asked for something, the workspace
        # is settled, and this is the last moment before the prompt is built
        # -- which matters, because the prompt is built out of what this
        # writes.
        #
        # It runs on every turn and is cheap after the first: `ensure`
        # remembers the root it succeeded for and does nothing but compare it.
        # What it is NOT is once-per-session, because the user can delete the
        # directory while TMT is running, and because the context resolves its
        # own root per call -- so if the workspace ever did move, a new project
        # would get its own context rather than inheriting the last one's.
        # (Today nothing moves it mid-session: `set_workspace_root` has one
        # non-test call site, in `resolve_workspace`, and `/back` does not
        # touch it. The per-call resolution is what makes that safe to change
        # rather than a feature being exercised now.)
        started = session.context.ensure(task)
        if started.status == agent_context.CREATED:
            # Into the scrollback, like any other permanent line, and taking
            # its rows from the pad so the box does not move. A directory
            # appearing in the user's own project is a thing they are told
            # about once, on the turn it happens.
            pad.take(2 + (render_command(
                agent_commands.Result(started.message)) or 0))
        elif started.status == agent_context.FAILED and session.context.announce():
            # Said ONCE, and the task carries on regardless. A read-only
            # checkout is not a reason to refuse work the user asked for; it
            # is a reason to tell them nothing will be remembered -- and to
            # tell them that one time rather than at the top of every question
            # for the rest of the session, which is what a bare check here
            # would do, because a context that cannot be made fails again on
            # every turn.
            console.print(f"[yellow]{started.message}[/yellow]")
        # The authorisation is read BEFORE the prompt is built, because the
        # prompt is built out of it: an unauthorised capability is not
        # described at all. `begin_turn` adopts it as well, which is where it
        # belongs -- the capability's whole lifetime is one turn and that is
        # the turn boundary -- and doing it here too is not two sources of
        # truth but the same parser over the same line twice. It has to be
        # here because Python evaluates `get_system_prompt(...)` before the
        # call it is an argument to, so waiting for `begin_turn` would build
        # this turn's prompt from the LAST turn's permissions.
        session.capabilities.adopt(task)
        # A new turn for the before-pictures too. Nothing is read or written
        # here -- it only settles which task the next snapshot will be labelled
        # with and forgets the last turn's commands. The snapshot itself is
        # taken lazily, by `checkpoints.before` below, and only if something
        # that could change the workspace is actually about to run.
        checkpoints.begin(task)
        # The request the turn starts from: the system prompt, the earlier
        # questions and answers this session has already had, and then the new
        # task. `pinned` is how much of that the loop's own trimming must
        # leave alone -- everything up to and including the task.
        messages, pinned = session.begin_turn(
            task, get_system_prompt(session.capabilities, session.context))
        # After `begin_turn`, never before: retiring the review resets every
        # field on it, so a choice recorded a few lines earlier -- where the
        # push authority is decided -- would be wiped by the retirement that
        # runs between. Decided once from this task's wording alone, so
        # nothing the model later writes can turn a required review off.
        note_capability_choices(session)
        last_raw, identical_count = "", 0
        live_ui = LiveUI()
        # The live area for this turn, drawn as one block at the foot of the
        # window: the reply as it arrives, then the prompt box, then the
        # status row. The box is in the region rather than left behind above
        # it, so the whole of the bottom of the screen holds still while the
        # turn's permanent output scrolls past over it.
        # The panel rides in this region rather than owning a column of the
        # whole window, and it has to: the rows above are the terminal's own
        # scrollback, which is TMT's only permanent surface, and the two
        # escapes that would let a program take the whole screen (DECSTBM and
        # the alternate buffer) both destroy it. So the live area composes as
        # left content, a gutter, and the panel -- and the scrollback above
        # stays full width and is never redrawn.
        relay = LiveRelay(
            footer=lambda size=None: prompt_box.running_lines(RUNNING_HINT,
                                                              size=size),
            pad=pad,
            panel=lambda columns, rows: (prompt_box.panel().frame(columns, rows)
                                         if prompt_box.panel() else None),
            # One row per background agent, drawn under the main progress bar.
            agent_rows=agent_rows)
        # The one subscriber built before the loop is pointed at this turn's
        # relay. Assigned rather than subscribed again: a subscription per
        # turn would stack a listener for every question ever asked, and each
        # dead one would keep refreshing a region that had already been taken
        # down.
        live_panel["relay"] = relay
        # The turn's permanent record. It is written through the live region
        # rather than straight to the stream: the region is repainted in place
        # a few rows further down, and printing past it without telling it
        # would leave the repaint arithmetic pointing at rows that have moved.
        history = ResponseHistory()

        def write_permanently(text):
            # Every permanent line takes one of the blank rows holding the box
            # against the foot of the window, so the box does not move and the
            # line lands in the space the pad gave up. The count need not be
            # exact -- it only ever decreases, and being a row out means the
            # box sits a row off the bottom until the next line corrects it.
            pad.spend(text)
            return relay.write_above(text)

        transcript = Transcript(history=history, writer=write_permanently)
        # `acted` records whether anything has actually run this turn. It is
        # what tells an announcement apart from a summary: the same sentence
        # ("I'll check the files") means the model is about to start when
        # nothing has run yet, and means it is describing what it did when
        # something has.
        turn_state = {"next_step": "", "progress_seen": set(), "acted": False}
        suggestion = ""
        # Keys taken while this turn runs. The box stops being inert: the
        # user can write the next question, and Enter puts it on the queue
        # instead of interrupting the work. It reads nothing at all on a
        # run that has no raw keys to read, so a piped or scripted run is
        # exactly as it was.
        typeahead = TypeAhead(on_change=relay.refresh, queue=pending,
                              history=typed_history)
        prompt_box.typeahead = typeahead
        typeahead.start()
        live_ui.attach_sink(relay.set_status)
        live_ui.start()
        try:
            # Two budgets, because two different things can go wrong and only
            # one of them is the question's to pay for.
            #
            # `rounds` is the work, from the effort setting. Read here rather
            # than fixed, so /effort changes the next question rather than the
            # next launch. A step is spent when the model produced something
            # the loop could act on.
            #
            # `retries` is the model failing to produce anything usable at all
            # -- unreadable JSON, an action that does not validate, arguments
            # the action itself rejects. Those are handed back to be corrected
            # and cost no step: ending the question on one threw away the work
            # already done and made the user ask for it again. They are still
            # bounded, because a model that cannot be corrected must be
            # stopped rather than asked forever.
            rounds = agent_config.rounds_for_effort()
            if ci is not None:
                # The CI budget replaces the effort setting rather than
                # capping it, in both directions: a pipeline says how long a
                # task may take, and a machine that happens to have `/effort
                # low` stored must not silently give a CI job twelve rounds.
                rounds = ci.max_turns
            steps, retries = 0, 0

            def hand_back(said, feedback):
                """Give the model its own error back so it can correct it.

                Returns True when there is budget left to try again, and False
                when the model has had its attempts and the turn has to stop.
                The reply is kept in the conversation as the assistant's turn,
                with the complaint as the user's answer to it, so the model is
                looking at exactly what it wrote when it tries again -- and so
                nothing that already ran this turn is lost or repeated.
                """
                nonlocal retries
                retries += 1
                if retries > MAX_INVALID_RETRIES:
                    return False
                relay.reset()
                messages.extend([{"role": "assistant", "content": said},
                                 {"role": "user", "content": feedback}])
                return True

            while steps < rounds:
                if ci is not None and ci.expired():
                    # Checked at the round boundary, which is the last moment
                    # before another model request and another action. It
                    # cannot interrupt a command already running -- `bash` has
                    # its own timeout for that -- so the wall clock is enforced
                    # to the nearest action, and `docs/ci.md` says so.
                    turn_state["outcome"] = ("the run reached its %g second "
                                             "time limit" % ci.timeout)
                    break
                # Rebuilt from THIS turn's authorisation every round, so a
                # prompt dropped by a mutating action comes back teaching the
                # same capabilities it taught before rather than all of them.
                #
                # The project context goes with it, and this call site is the
                # one that matters more than the one above: a `project_context`
                # write in round three has to be visible to round four, or the
                # model reads its own note as missing and writes it again. The
                # cache key carries a hash of the block, so an unchanged
                # context still hits the cache exactly as it did before and a
                # changed one builds a new entry rather than serving the old.
                messages[0]["content"] = get_system_prompt(session.capabilities,
                                                           session.context)
                messages = trim_messages(messages, pinned)
                # Images out of everything but the last couple of
                # messages, and this is the only thing bounding what
                # one costs. The API is stateless, so every image
                # still in the array is re-sent on every round after
                # the one that read it; `trim_messages` would drop
                # the whole message eventually, but not until there
                # are twenty of them -- which for an image read in
                # round two is eighteen rounds carrying several
                # megabytes of base64. What replaces it SAYS it was
                # dropped and names the verb that brings it back,
                # rather than leaving the model reasoning about a
                # picture it can no longer see.
                messages = agent_images.prune(messages)
                state = {"error": None, "next_step": turn_state["next_step"],
                         "progress_seen": turn_state["progress_seen"],
                         "usage": None}
                # Counted before the request goes, because after it there is
                # no longer a list to measure. An estimate, and the readout
                # says so.
                session.record_request(messages)
                # Read once per reply (Settings can change it between two
                # questions). Plain text is the main agent under tags only.
                plain = plain_text_in_force()
                raw = ask_model(messages,
                                on_event=stream_handler(live_ui, relay, state,
                                                        transcript, session),
                                **_plain_kwargs(ask_model, plain))
                session.record_reply(raw, state["usage"])
                turn_state["next_step"] = state["next_step"] or turn_state["next_step"]
                live_ui.meaningful_output()
                if state["error"]:
                    relay.abort()
                    live_ui.attach_sink(None)
                    live_ui.stop()
                    console.print(f"[red]Stream failed:[/red] {state['error']}")
                    turn_state["outcome"] = "the stream failed"
                    break
                identical_count = identical_count + 1 if raw == last_raw else 0
                last_raw = raw
                if identical_count >= 3:
                    relay.release()
                    console.print("[bold red]Circuit Breaker Tripped:[/bold red] Identical response 3 times in a row. Stopping.")
                    turn_state["outcome"] = "the model repeated itself and was stopped"
                    break
                # Whatever is appended to what the model is handed back for
                # THIS reply when it came in the other reply format. Empty
                # until the reply has been read, so a reply that could not be
                # read is never told it "was accepted".
                drift_tail = ""
                try:
                    # Either protocol, whichever the text is: the prompt is
                    # strict about the format and the reader is not, so a JSON
                    # reply under tags (or tags under JSON) is read rather
                    # than refused. `raw` itself is left exactly as the model
                    # wrote it -- it is what the history echoes, what the
                    # breaker compares and what the session records.
                    obj = (agent_protocol.parse(raw, plain_text=True) if plain
                           else agent_protocol.parse(raw))
                    if not isinstance(obj, dict):
                        raise agent_protocol.ProtocolError(_correction("not_an_object"))
                except (ValueError, TypeError) as error:
                    # Handed back rather than fatal. An action that fails
                    # validation has always been returned to the model to be
                    # corrected; a reply that would not parse was not, and it
                    # ended the turn where it stood -- throwing away whatever
                    # the turn had already done and making the user ask the
                    # same question again. The two are the same kind of
                    # mistake and now get the same answer.
                    console.print("[yellow]Unreadable reply, asking again:[/yellow] "
                                  + _escape_markup(str(error)))
                    if hand_back(raw, _correction("unreadable", error=error)):
                        continue
                    relay.release()
                    console.print("[red]Gave up:[/red] the reply still could not be read.")
                    turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                    break
                # The reply was read, but in the format that is NOT in force.
                # Accepted -- never refused for this -- and said twice: one
                # row for the user, and one line on the result the model is
                # handed for this action, which is the `_MISSING_PROGRESS`
                # shape: it rides on a result, so it costs no step.
                came_as = (agent_protocol.detect(raw, plain_text=True) if plain
                           else agent_protocol.detect(raw))
                drifted = agent_protocol.drift(agent_config.PROTOCOL, came_as)
                if drifted:
                    transcript.emit_kind("warning", agent_protocol.drift_notice(
                        agent_config.PROTOCOL, came_as))
                    drift_tail = "\n" + drifted
                # A reply this program made up because it could not read what
                # the model sent. Which failure it stands for decides what to
                # do with it: a parse failure is the model's to correct, so it
                # is handed back like any other unreadable reply, and showing
                # it as the answer put a machine's report of a failure on
                # screen where the user was waiting for their work. A provider
                # failure is nobody's to correct -- the call itself did not
                # land, and asking again would not land either -- so that one
                # falls through and is shown, which is the safety valve.
                if synthetic_reason(obj) == PARSE_FAILURE:
                    complaint = str(obj.get("message") or "the reply could not be read")
                    console.print("[yellow]Unreadable reply, asking again:[/yellow] "
                                  + _escape_markup(complaint))
                    if hand_back(raw, _correction("unreadable", error=complaint)):
                        continue
                    relay.release()
                    turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                    break
                # The model wrote a sentence instead of an action. When it has
                # already done something this turn the sentence is its summary
                # of that work and ends the turn, which is what it has always
                # meant. When nothing has run yet it cannot be a summary -- it
                # is an announcement of work not started -- so it is shown and
                # the model is asked for the action it just described. Under
                # plain text a sentence IS a valid final answer, so this
                # hand-back is skipped and the reply ends the turn through
                # the same gates as any end_conversation.
                if is_prose(obj) and not turn_state["acted"] and not plain:
                    said = str(obj.get("message") or "").strip()
                    if said:
                        transcript.emit_kind("progress", said)
                    if hand_back(raw, _correction("prose_before_work")):
                        continue
                    relay.release()
                    turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                    break
                # Translated before anything looks at it, so every check
                # below -- the message test, the completion gates, the
                # terminal test, the dispatcher -- sees the two verbs in force
                # now and nothing else has to know the old names. A reply that
                # already uses them is returned untouched.
                _adopt_verb(obj)
                declared_events(obj, transcript, turn_state)
                if "actions" in obj:
                    batch = obj["actions"]
                    if not isinstance(batch, list) or not batch:
                        if hand_back(raw, _correction("actions_not_list")):
                            continue
                        relay.release()
                        turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                        break
                    live_ui.intermediate_event("Processing...")
                    results = []
                    invalid = ""
                    held = held_line = ""
                    for sub_obj in batch:
                        # Each entry in its own right: a batch is a list of
                        # actions and an old name can appear in any of them.
                        _adopt_verb(sub_obj)
                        invalid = validate_action(sub_obj)
                        if invalid:
                            # Handed back below so the model can correct it,
                            # exactly as a bad single action is. It used to
                            # break out of both loops onto the bare `break`,
                            # which threw the batch's results away, told the
                            # model nothing, printed nothing, and ended the
                            # turn where it stood -- work done and no word
                            # about why it had stopped.
                            break
                        sub_action = sub_obj["action"]
                        # A batch carries its progress on the entries, not on
                        # the object around them, and the stream only reports
                        # top-level values. Read here, before the action runs,
                        # so the message still arrives ahead of its work.
                        declared_events(sub_obj, transcript, turn_state)
                        # An announcement inside a batch is shown and stepped
                        # over. The entries after it are the work it announced,
                        # and ending the turn on it would leave every one of
                        # them unrun.
                        if is_send_message(sub_obj):
                            send_message(sub_obj, transcript)
                            results.append(f"{sub_action}: shown to the user")
                            continue
                        # The same gate the single-action path takes, in the
                        # same place: before the action runs. A batch that
                        # ends in a refused respond keeps everything it did
                        # before that entry -- those results are real work and
                        # are reported below with the refusal.
                        held, held_line = completion_block(session, sub_obj)
                        if held:
                            break
                        # The before-picture, on this path as well as on the
                        # single-action one. Both, deliberately: a batch is
                        # where a model puts its edits when it has several,
                        # so a hook only on the other path would miss exactly
                        # the turns most worth being able to undo. This
                        # repository has already been bitten twice by a branch
                        # rehearsed only in the rare case.
                        notice = checkpoints.before(sub_action, sub_obj)
                        if notice:
                            transcript.emit_kind("warning", notice)
                        try:
                            result = execute_action(sub_obj, context)
                        except Exception as error:
                            # An action whose arguments it could not read used
                            # to raise straight out of the loop and end the
                            # program. It is the model's mistake and the model
                            # can fix it, so it is handed back with the rest of
                            # the batch's results, exactly as a validation
                            # failure is.
                            invalid = _correction("action_raised", action=sub_action,
                                                  raised=type(error).__name__,
                                                  error=error)
                            break
                        turn_state["acted"] = True
                        session.count_event(
                            transcript.emit(action_event(sub_action, sub_obj, result)))
                        if mutated(sub_action, sub_obj):
                            invalidate_prompt()
                        note_work(session, sub_action, sub_obj)
                        if ci is not None and mutated(sub_action, sub_obj):
                            # Both dispatch paths, because a batch is where a
                            # model puts its edits when it has several -- a
                            # summary that only counted the single-action path
                            # would report `changed_files: []` for exactly the
                            # turns that changed the most.
                            ci.note_action(sub_action,
                                           _paths_named(sub_action, sub_obj))
                        if sub_action == END_CONVERSATION:
                            # The batch that ends the turn was a round, and the
                            # single-action path counts its own before this same
                            # test. This exit leaves by the bare `break` below
                            # the for loop and never reaches the `else` that
                            # counts a batch which goes on, so without this a
                            # turn whose only reply was one batch reported 0
                            # turns -- a figure nobody measured, in the CI
                            # summary's `turns`. Once, and only here: the other
                            # three batch exits count themselves.
                            steps += 1
                            # The project's memory, written before the answer
                            # goes out and after every gate has agreed to let
                            # it. Both terminal paths do this and neither can
                            # be reached without `completion_block` having
                            # returned an empty refusal a few lines above.
                            persist_context(session, task, history, transcript)
                            # Said before the answer, so an answer the review
                            # never approved is never read without the reason
                            # it was let out anyway.
                            for released in release_warnings(session):
                                transcript.emit_kind("warning", released)
                            suggestion = finish_response(live_ui, relay, result,
                                                         transcript, turn_state,
                                                         pad)
                            break
                        # The same reminder a single action gets, so a
                        # model that hides three silent reads inside a
                        # batch is told exactly as plainly as one that
                        # emits them one at a time.
                        results.append(build_result_message(
                            sub_action, f"{sub_action}: {result}", sub_obj,
                            **_plain_result(plain)))
                    else:
                        relay.reset()
                        # The batch ran and the model is asked what is next, so
                        # this round was work and costs a step.
                        steps += 1
                        retries = 0
                        messages.extend([{"role": "assistant", "content": raw},
                                         {"role": "user",
                                          "content": result_content(
                                              f"Batch results:\n{chr(10).join(results)}\nOutput your next action."
                                              + drift_tail,
                                              batch)}])
                        continue
                    if held:
                        # The batch did its work and was stopped at the
                        # answer. The results go back with the refusal so the
                        # model is not asked to redo what already ran.
                        transcript.emit_kind("warning", held_line)
                        relay.reset()
                        steps += 1
                        retries = 0
                        ran = chr(10).join(results) if results else "Nothing ran."
                        messages.extend([
                            {"role": "assistant", "content": raw},
                            {"role": "user",
                             "content": result_content(
                                 "Batch results:\n%s\n%s" % (ran, held) + drift_tail,
                                 batch)}])
                        continue
                    if invalid:
                        console.print(f"[red]Invalid action in batch:[/red] {invalid}")
                        ran = chr(10).join(results) if results else "Nothing ran."
                        if hand_back(raw, _correction("invalid_in_batch",
                                                      invalid=invalid, ran=ran)):
                            continue
                        relay.release()
                        turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                        break
                    break
                error = validate_action(obj)
                if error:
                    console.print(f"[red]Invalid action:[/red] {error}")
                    if hand_back(raw, _correction("invalid", error=error)):
                        continue
                    relay.release()
                    turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                    break
                action = obj["action"]
                # An announcement is shown and the loop goes on. This is the
                # whole of the progress fix: the model saying what it is about
                # to do used to be indistinguishable from the model saying what
                # it had done, so "I'll inspect the files first" ended the turn
                # with nothing inspected.
                if is_send_message(obj):
                    send_message(obj, transcript)
                    relay.reset()
                    live_ui.intermediate_event("Processing...")
                    steps += 1
                    retries = 0
                    messages.extend([{"role": "assistant", "content": raw},
                                     {"role": "user", "content": (_MESSAGE_SENT_PLAIN if plain else _MESSAGE_SENT) + drift_tail}])
                    continue
                # The plan's gate, and it is taken BEFORE the action runs.
                # `respond` has no side effect worth avoiding, but running it
                # would set `acted` and emit an event for work that was
                # refused -- and an action that is not allowed should not
                # leave a trace of having happened.
                held, held_line = completion_block(session, obj)
                if held:
                    transcript.emit_kind("warning", held_line)
                    relay.reset()
                    live_ui.intermediate_event("Processing...")
                    steps += 1
                    retries = 0
                    messages.extend([{"role": "assistant", "content": raw},
                                     {"role": "user", "content": held + drift_tail}])
                    continue
                # The before-picture, taken once per turn and only when
                # something that could change the workspace is about to run.
                # It is HERE rather than after the action for the one reason
                # that matters: afterwards there is nothing left to snapshot.
                notice = checkpoints.before(action, obj)
                if notice:
                    transcript.emit_kind("warning", notice)
                try:
                    result = execute_action(obj, context)
                except Exception as error:
                    # The one path that used to end the program rather than the
                    # turn: execute_action reads its arguments straight off the
                    # object, so a key of the wrong type raised through the loop
                    # and out of main. It is the model's mistake, so it is
                    # handed back like every other one.
                    console.print(f"[red]Action failed:[/red] {type(error).__name__}: {error}")
                    if hand_back(raw, _correction("action_raised", action=action,
                                                  raised=type(error).__name__,
                                                  error=error)):
                        continue
                    relay.release()
                    turn_state["outcome"] = _UNUSABLE_OUTCOME % retries
                    break
                turn_state["acted"] = True
                steps += 1
                retries = 0
                # Counted as it happens, not when the turn ends: the meter
                # has to move when the file is written, not two minutes
                # later when the answer lands.
                session.count_event(
                    transcript.emit(action_event(action, obj, result)))
                if action == END_CONVERSATION:
                    # A reply ask_model made up to report a failure is shown
                    # like any other, because the user has to be told. It is
                    # not recorded as the model's answer: the sentence in it
                    # is a machine's report about a failure, and carrying it
                    # forward told the next turn that the model had said
                    # "no JSON object found in response".
                    if is_synthetic(obj):
                        turn_state["outcome"] = str(result)
                    # The project's memory, in the same place relative to the
                    # answer as on the batch path: after every gate agreed,
                    # before the answer is drawn.
                    persist_context(session, task, history, transcript)
                    # The same warning the batch path gives, in the same place
                    # relative to the answer: before it.
                    for released in release_warnings(session):
                        transcript.emit_kind("warning", released)
                    suggestion = finish_response(live_ui, relay, result,
                                                 transcript, turn_state, pad)
                else:
                    relay.reset()
                    live_ui.intermediate_event(ACTION_LABELS.get(action, "Processing..."))
                if mutated(action, obj):
                    invalidate_prompt()
                note_work(session, action, obj)
                if ci is not None and mutated(action, obj):
                    # What the summary's `changed_files` is built from: the
                    # paths the ACTION named, never the model's account of
                    # what it changed. Same source `agent_review.note_change`
                    # reads, for its reason.
                    ci.note_action(action, _paths_named(action, obj))
                if action == END_CONVERSATION:
                    break
                messages.extend([{"role": "assistant", "content": raw},
                                 {"role": "user",
                                  "content": result_content(
                                      build_result_message(action, result, obj,
                                                           **_plain_result(plain))
                                      + drift_tail,
                                      [obj])}])
            else:
                # Thirty-five rounds and no final action. The work that did
                # happen is on screen; what is missing is the answer, and the
                # next question is told that rather than left to infer it.
                turn_state["outcome"] = "it ran out of steps before answering"
        except KeyboardInterrupt:
            relay.abort()
            live_ui.attach_sink(None)
            live_ui.stop()
            console.print("\n[yellow]Task cancelled. Returning to prompt.[/yellow]")
            turn_state["outcome"] = "you stopped it with Ctrl-C"
        except Exception:
            relay.abort()
            live_ui.attach_sink(None)
            live_ui.stop()
            # The one path out of this loop that does not reach the commit
            # below, and the one where the undo is worth most: a turn that
            # crashed half way through its edits is exactly the turn somebody
            # wants back. `commit` swallows its own failures, so this cannot
            # replace the exception being raised with one of its own.
            checkpoints.commit()
            raise
        else:
            relay.abort()
            live_ui.attach_sink(None)
            live_ui.stop()
        # The turn joins the session, and the next question is asked with it
        # already in front of the model. Every turn, however it ended: it used
        # to take an answer to be recorded at all, so a stream failure, a
        # circuit break, an unreadable reply or a turn that ran out of steps
        # dropped the user's question along with it, and the next question
        # arrived with no sign the exchange had happened. That is exactly what
        # "it has no context between prompts" looked like from outside. A turn
        # with no answer says so, in words, rather than being left out.
        answer = "" if turn_state.get("outcome") else turn_state.get("answer", "")
        # The reader is stopped BEFORE anything else reads stdin, and it is
        # waited on rather than abandoned: the next thing this loop does is
        # read keys on the main thread, and two readers on one stdin would
        # take it in turns to swallow the user's characters.
        typeahead.stop()
        prompt_box.typeahead = None
        # Nothing is drained here. The reader wrote straight onto the shared
        # queue as each line was entered, and the loop takes from that one
        # line at a time -- so a line queued three turns ago is still on it,
        # still in its own position, and still reachable with Up.
        # The turn's before-picture becomes a checkpoint, if one was taken.
        # At the END of the turn rather than when it was taken, because what
        # goes on the manifest includes the commands the turn ran, and those
        # are not known until they have run. However the turn ended: a turn
        # stopped by Ctrl-C or by a stream failure has still changed files, and
        # those are the turns somebody most wants back.
        saved = checkpoints.commit()
        # Opt-in: a turn that finished its work is committed, its files only.
        if saved and not turn_state.get("outcome") and os.environ.get("TMT_AUTOCOMMIT") == "1":
            changed = agent_checkpoint.plan(saved, checkpoints.root).touches()
            if changed and agent_git.commit_paths(changed, task, checkpoints.root or agent_config.ROOT_DIR):
                console.print(f"[dim]Committed {len(changed)} file(s).[/dim]")
        session.record(task, answer, history, turn_state.get("outcome", ""))
        if ci is not None:
            # The turn is over and this is everything measured about it: the
            # answer or the reason there is none, how many rounds it really
            # took, and what the verification engine settled at. Settled here,
            # inside the loop, because `steps` and `turn_state` are the loop's
            # and nothing outside it can see them.
            ci.finish(answer=turn_state.get("answer", ""),
                      outcome=turn_state.get("outcome", ""), turns=steps,
                      verify=agent_ci.verify_summary(
                          getattr(session, "verify", None)))
        # Carried to the next prompt as shadow text only. It is drawn in the
        # box and never put in the buffer, so pressing Enter on an untouched
        # prompt still submits nothing.
        placeholder = suggestion or OPENING_SUGGESTION

def finish_response(live_ui, relay, result, transcript=None, state=None, pad=None):
    """Close out a finished turn.

    The order is the point. The suggestion is settled first, then the live
    strip is retired, and only then does the final answer go up, so the strip
    is gone by the time the reply lands rather than sitting between the reply
    and the prompt.

    The suggestion is recorded and never printed. It is the shadow text of the
    next prompt box and nothing else -- announcing it in the reply as well
    would tell the user, in the answer, about a line they are one row away
    from reading under their own cursor.

    Returns the suggestion, which becomes that placeholder. It is a hint to
    look at, never a value: it is not put into the input.
    """
    live_ui.final_event()
    relay.finish()
    suggestion = ""
    if transcript is not None:
        suggestion = resolve_suggestion(state or {}, transcript.history)
        transcript.emit_kind("next_step_suggestion", suggestion)
    live_ui.attach_sink(None)
    live_ui.complete()
    render_response(str(result))
    if pad is not None:
        # The answer's own box: two borders and however many rows the reply
        # wrapped to. Measured from the reply rather than assumed, so a long
        # answer takes the room it actually used.
        pad.take(2 + len(wrap_lines(str(result), agent_ui.response_inner_width())))
    if transcript is not None:
        # Recorded, not drawn: render_response has already drawn it, and the
        # history is what the turn is answerable from afterwards.
        transcript.history.append(AgentEvent.make("final", str(result)))
    if state is not None:
        # Handed to the session by the loop once the turn has finished, so the
        # next question arrives with this answer already behind it.
        state["answer"] = str(result)
    return suggestion

if __name__ == "__main__":
    # The exit code, which used to be thrown away here. The console script
    # (`tmtcode = "TMT:main"`) is wrapped by the installer and has always
    # propagated it, but `bin/tmtcode.js` execs THIS file -- so an npm
    # install, which is the install the README leads with, could never report
    # one. `main` returns None on every interactive path and `sys.exit(None)`
    # is 0, so nothing that worked before changes.
    sys.exit(main())
