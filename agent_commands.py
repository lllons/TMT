"""Slash commands: the five things the user can ask TMT about itself.

A line that begins with `/` is answered here and never reaches the model. It is
the same input box, the same keystrokes and the same screen; the only thing
this module adds is a fork taken before a task is built, and a small table of
what each command does.

Nothing here owns any state. The provider comes from agent_credentials, the
model from agent_models, the workspace and the effort setting from
agent_config, the conversation from the Session the loop already holds. A
command reads them and writes back through the same functions Settings uses,
so `/model` and the Settings screen cannot disagree about what is selected.

**Nothing here ever prints a credential.** `/config` and `/context` are the two
places a key would be most convenient to show and the two places it would be
most damaging to: they are read over shoulders and pasted into bug reports.
Where a command has to say anything about a key at all it says whether one is
set, and never the value or any part of it.
"""

import re
import sys

import agent_config
import agent_models

# What makes a line a command: a leading slash and then one plain word. A
# slash on its own is somebody who has typed a slash and stopped, and
# "/usr/bin/python is broken" is a task that happens to start with a path.
# Neither is a command, and both go to the model exactly as they always did.
PREFIX = "/"
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")

# What a command may be given after its name. Held here rather than parsed by
# each handler so the error for a stray argument reads the same everywhere.
_TAKES_ARGUMENT = ("effort", "model", "note", "undo")

# The three commands that are also capability authorisations. Alone on a line
# each is the read-only report it has always been; followed by anything else
# the line is a task that turned that capability on, and `dispatch` hands it
# back to the model rather than refusing it.
#
# Taken from agent_capabilities rather than spelled out again, so the set the
# input box highlights, the set the runtime authorises and the set this module
# steps out of the way for cannot disagree. Guarded because an editable
# install freezes its module list and a module that is invisible to the entry
# point must not take the whole command table down with it -- without
# agent_capabilities these three simply behave as they did before.
try:
    import agent_capabilities as _capabilities_module
    _CAPABILITY_COMMANDS = frozenset(_capabilities_module.CAPABILITIES)
except Exception:
    _CAPABILITY_COMMANDS = frozenset()

# How long /note waits for its answer before giving up and saying so. Shorter
# than a delegated worker's ten minutes because a note is a question somebody
# is sitting and waiting for: after five minutes of a blank screen the honest
# thing is to say it is still going, not to keep the prompt hostage.
NOTE_TIMEOUT = 300.0


class Result:
    """What a command produced: a title, some rows, and whether it worked.

    `rows` are (label, value) pairs for a fact, or a bare string for a line of
    prose. The renderer decides how they are drawn; a handler decides only what
    is true.

    `prompt_for` is the one thing here the session loop acts on rather than
    draws: a command that needs a second line of input names what it is asking
    for, and the loop asks again with a placeholder that says so. It is a
    convenience for an interactive run and never the only path -- `dispatch`
    returns a Result and never reads input, and the piped reader takes one task
    per line, so a command that could ONLY be reached by prompting twice would
    be unreachable from a pipe and from the test suite.
    """

    __slots__ = ("title", "rows", "ok", "note", "prompt_for", "to_menu")

    def __init__(self, title, rows=(), ok=True, note="", prompt_for="",
                 to_menu=False):
        self.title = str(title)
        self.rows = list(rows)
        self.ok = bool(ok)
        self.note = str(note or "")
        self.prompt_for = str(prompt_for or "")
        # The second thing the loop ACTS on rather than draws, beside
        # `prompt_for`, and it is a flag rather than a screen for the reason
        # this module has no screens at all: a handler decides what is true,
        # and drawing the startup menu -- raw keys, a live region, a terminal
        # that has to be put back afterwards -- is the session loop's to do.
        # A command that returned a menu would make this module depend on the
        # whole interface to answer one question.
        self.to_menu = bool(to_menu)

    def __repr__(self):
        return "Result(title=%r, rows=%d, ok=%s)" % (self.title, len(self.rows), self.ok)

    def text(self):
        """The whole result as plain text, for tests and for a piped run."""
        lines = [self.title]
        for row in self.rows:
            if isinstance(row, tuple):
                lines.append("%s  %s" % row)
            else:
                lines.append(str(row))
        if self.note:
            lines.append(self.note)
        return "\n".join(lines)


def parse(text):
    """(name, argument) for a slash command, or None for an ordinary task.

    Case-insensitive on the name and never on the argument: `/MODEL GLM-5.2`
    is the model called GLM-5.2, asked for in a shout.

    Returns None -- not an error -- for anything that is not a command, so the
    caller's test is `parse(line) is None` and every other line goes to the
    model exactly as it did before this module existed.
    """
    if not isinstance(text, str):
        return None
    line = text.strip()
    if not line.startswith(PREFIX) or line == PREFIX:
        return None
    body = line[len(PREFIX):]
    name, _, argument = body.partition(" ")
    name = name.strip()
    if not name or not _NAME_RE.match(name):
        # "/ something" is a slash and then prose, and "/usr/bin/python is
        # broken" is a task that happens to start with a path. Neither is a
        # command, and both go to the model exactly as they always did. A
        # command name is one plain word; anything else is not one at all,
        # which is a better answer than "unknown command" to a sentence.
        return None
    return name.lower(), argument.strip()


def names():
    """Every command name, in the order they are offered."""
    return tuple(_HANDLERS)


def complete(text):
    """The command names a partly typed line could still become.

    `/` offers all of them, `/mo` offers `/model`, and a name already complete
    offers itself. Anything that is not the start of a command offers nothing,
    which is how a path or a task beginning with a slash stays silent.
    """
    if not isinstance(text, str):
        return ()
    line = text.lstrip()
    if not line.startswith(PREFIX):
        return ()
    typed = line[len(PREFIX):].split(" ")[0].lower()
    if " " in line.strip():
        # The name is settled and an argument is being typed; there is nothing
        # left to complete.
        return (typed,) if typed in _HANDLERS else ()
    return tuple(name for name in _HANDLERS if name.startswith(typed))


def completions(text):
    """(name, summary) for every command a partly typed line could become.

    What the prompt box draws under the line being typed. It is a plain
    function of the text: the box calls it while building a frame, and two
    frames of the same text must be equal or the repaint -- and the caret --
    starts moving on its own.
    """
    return tuple((PREFIX + name, SUMMARY[name]) for name in complete(text))


def completed(text):
    """The line as it would be after accepting the completion, or "".

    One match completes to it. Several complete as far as they agree, which
    is what a shell does and is never a guess: every character added is one
    every candidate has. Nothing to add returns "" and the key does nothing.
    """
    matches = complete(text)
    if not matches:
        return ""
    shared = matches[0]
    for name in matches[1:]:
        while not name.startswith(shared):
            shared = shared[:-1]
    if not shared:
        return ""
    line = text.lstrip()
    typed = line[len(PREFIX):]
    if len(shared) <= len(typed):
        # Already there. One match and nothing left to add means the name is
        # complete, so the space that would follow it is worth adding.
        return PREFIX + shared + " " if len(matches) == 1 and not text.endswith(" ") else ""
    return PREFIX + shared + (" " if len(matches) == 1 else "")


def suggestion(text):
    """The single completion to draw beside a partly typed command, or "".

    Only when it is unambiguous. Two candidates and nothing is drawn: a
    suggestion that guesses is worse than none, because the user reads it as
    what will happen if they press Tab.
    """
    matches = complete(text)
    if len(matches) != 1:
        return ""
    typed = text.lstrip()[len(PREFIX):]
    if typed.lower() == matches[0] or " " in text.strip():
        return ""
    return matches[0][len(typed):]


def dispatch(text, session=None):
    """Run a slash command. Returns a Result, or None for an ordinary task.

    The one entry point the agent loop calls. `session` is the loop's own
    Session; a command that does not need it works without one, so this module
    can be exercised on its own.
    """
    parsed = parse(text)
    if parsed is None:
        return None
    name, argument = parsed
    handler = _HANDLERS.get(name)
    if handler is None:
        return _unknown(name)
    if argument and name in _CAPABILITY_COMMANDS:
        # `/plan` is two things and the difference is whether anything follows
        # it. Alone on the line it is the report below -- what TMT is working
        # through, printed as text -- and it has meant that since the plan
        # column existed. With a task after it, `/plan Build the login page`,
        # it is the user authorising planning FOR that task, and the line is
        # an ordinary task that happens to open with the command.
        #
        # Returning None hands it back to the loop as a task, which is exactly
        # what the same words further along the line already were:
        # "Build the login page /plan" never reached this module at all,
        # because `parse` only looks at a leading slash. So this makes the two
        # orderings mean the same thing, which is what the user would expect
        # and what the command being positionless requires.
        #
        # Nothing that worked before behaves differently. This shape was an
        # ERROR until now -- "/plan takes no argument" -- so no line that
        # previously did something useful has changed its meaning, and the
        # three commands that take an argument, the ones that do not, and
        # every unknown name are all untouched below.
        return None
    if argument and name not in _TAKES_ARGUMENT:
        return Result("/%s takes no argument" % name,
                      ["It was given %r." % argument,
                       "Usage: %s" % USAGE[name]], ok=False)
    return handler(argument, session)


def _unknown(name):
    """A command that does not exist, and the nearest ones that do."""
    near = [offered for offered in _HANDLERS if offered.startswith(name[:2])]
    rows = ["TMT has no /%s command." % name]
    if near:
        rows.append("Did you mean: " + ", ".join("/" + one for one in near) + "?")
    rows.append("Available: " + ", ".join("/" + one for one in _HANDLERS))
    return Result("Unknown command", rows, ok=False)


# --- the commands ----------------------------------------------------------

def _provider_text(provider):
    """The provider as the menus name it, with the Claude route when that is how it is reached."""
    if not provider:
        return "not set"
    try:
        import agent_menu
        return agent_menu.provider_display(provider)
    except Exception:
        return provider


def _facts(session):
    """Provider, model and workspace, from the modules that own them."""
    provider = model = ""
    try:
        import agent_credentials
        provider = agent_credentials.selected_provider() or ""
    except Exception:
        provider = ""
    try:
        model = agent_models.current_model(provider or None)
    except Exception:
        model = ""
    workspace = getattr(session, "workspace", None) or agent_config.ROOT_DIR
    return provider, model, workspace


def _model_label(model_id, provider_id):
    try:
        label = agent_models.describe(model_id, provider_id or None)
    except Exception:
        label = ""
    if label and label != model_id:
        return "%s  (%s)" % (label, model_id)
    return model_id or "not set"


def _context(argument, session):
    """What the conversation looks like right now."""
    provider, model, workspace = _facts(session)
    rows = [("Model", _model_label(model, provider)),
            ("Provider", _provider_text(provider)),
            ("Workspace", str(workspace))]
    if session is None:
        rows.append("No session is running, so there is no conversation yet.")
        return Result("Context", rows)

    turns = session.turns
    rows.append(("Turns", "%d asked, %d carried into the next request"
                 % (len(turns), len(session.carried()))))
    window = session.context_window()
    budget = session.carry_budget()
    used = sum(turn.size() for turn in session.carried())
    # Labelled an estimate because it is one: no provider counts a request
    # before it is sent, and this is characters over a constant.
    rows.append(("Carried", "~%s of ~%s tokens budgeted (%s window)"
                 % (_count(used), _count(budget), _count(window))))
    # Two figures, said apart, because they answer different questions and
    # were once one number answering neither. The first is how big the last
    # request was -- how full the window is. The second is every request added
    # up, which is larger by however many steps the questions took, because a
    # stateless API is sent the whole prompt again for each one.
    rows.append(("Tokens", "~%s in the last request, ~%s sent in all, %s%s out"
                 % (_count(session.tokens_in), _count(session.tokens_sent),
                    "" if session.tokens_out_exact and not session.streaming else "~",
                    _count(session.tokens_out))))
    rows.append(("Lines", "+%d  -%d" % (session.lines_added, session.lines_removed)))
    if turns:
        rows.append("")
        rows.append("Most recent first:")
        for turn in reversed(turns[-5:]):
            rows.append("  " + _one_line(turn.task, 60))
    return Result("Context", rows)


def _config(argument, session):
    """The settings a request runs under. No secrets, by construction."""
    provider, model, workspace = _facts(session)
    ui = agent_config.read_saved_ui()
    # The theme is the TypeScript front end's alone, so it is only reported
    # when that is the front end saved: a line for a setting nothing will read
    # is a line asking to be misread. It sits directly under the UI line.
    theme = ([("Theme", "%s  (takes effect next start)"
               % agent_config.read_saved_theme())] if ui == "typescript" else [])
    rows = [("Model", _model_label(model, provider)),
            ("Provider", _provider_text(provider)),
            ("Effort", "%s  (%d max tokens, %d rounds per task)"
             % (agent_config.EFFORT,
                agent_config.max_tokens_for_effort(),
                agent_config.rounds_for_effort())),
            ("Streaming", "on" if agent_config.STREAM_ENABLED else "off"),
            ("Reply format", agent_config.PROTOCOL),
            ("JSON mode", "off (tags)"
             if getattr(agent_config, "PROTOCOL", "json") == "tags"
             else ("on" if agent_config.USE_JSON_MODE else "off")),
            # The saved front end and click-to-caret choice, read from the file
            # and not from a live value: a front end is chosen at launch and
            # never swapped under a running session, so the file is the one
            # thing that says what the NEXT start will do.
            ("UI", "%s  (takes effect next start)" % ui),
            *theme,
            ("Click to place caret", agent_config.read_saved_mouse()),
            ("Workspace", str(workspace)),
            ("Install", str(agent_config.INSTALL_DIR))]
    # Whether a key exists. Not the key, and not a masked form of it either:
    # this row is read over shoulders and pasted into bug reports, and the
    # only thing anyone needs from it is whether one is configured. The
    # Settings screen shows the masked form, where the user went looking for
    # it deliberately.
    try:
        import agent_credentials
        if agent_credentials.anthropic_route() == "subscription" and provider == "anthropic":
            rows.append(("API key", "not needed (Claude subscription)"))
        else:
            rows.append(("API key", "set" if agent_credentials.credential(provider or None)
                         else "not set"))
    except Exception:
        rows.append(("API key", "unavailable"))
    if agent_models.is_overridden():
        rows.append("OPENROUTER_MODEL is set, so it overrides the saved model.")
    return Result("Configuration", rows)


def _help(argument, session):
    """Every command, and the keys that are not commands."""
    del argument, session
    rows = [(PREFIX + name, SUMMARY[name]) for name in _HANDLERS if name != "exit"]
    rows.append("")
    rows.append("Enter sends the line, Esc clears it, Tab completes a command,")
    rows.append("Up recalls what you typed, and Ctrl-C stops a running turn.")
    return Result("Commands", rows)


def _quit(argument, session):
    """Close TMT. The session loop acts on the word itself; this is the answer when asked directly."""
    del argument, session
    return Result("Closing TMT")


def _clear(argument, session):
    """Forget the conversation. Everything else is left exactly as it was."""
    if session is None:
        return Result("Nothing to clear", ["No session is running."], ok=False)
    before = len(session)
    provider, model, workspace = _facts(session)
    session.clear()
    rows = [("Cleared", "%d turn%s" % (before, "" if before == 1 else "s")),
            ("Model", _model_label(model, provider)),
            ("Effort", agent_config.EFFORT),
            ("Workspace", str(workspace))]
    return Result("Conversation cleared", rows,
                  note="The next question starts fresh. No files were touched.")


def _back(argument, session):
    """Step out to the startup menu. The session is left exactly as it is.

    Nothing is ended, cleared, cancelled or waited for: the conversation is
    still the conversation, any background agents go on running, and the menu
    that opens offers Resume where it offered Start. That is the whole of what
    this command means -- it is a way to reach Settings and Help without
    losing a session, which before this was only reachable by quitting.

    The work of drawing the menu is the session loop's; this says the user
    asked for it and reports what is being left behind, so a piped run -- which
    has no menu to draw and skips it -- still gets an answer that says what
    happened.
    """
    del argument
    rows = []
    if session is not None:
        turns = len(session)
        rows.append(("Session", "%d turn%s, kept"
                     % (turns, "" if turns == 1 else "s")))
        provider, model, workspace = _facts(session)
        rows.append(("Model", _model_label(model, provider)))
        rows.append(("Workspace", str(workspace)))
    return Result("Back to the menu", rows, to_menu=True,
                  note="Choose Resume to come back to this session. Nothing "
                       "has been stopped or forgotten.")


def _effort(argument, session):
    """Show or set how much work TMT will spend on one task."""
    levels = agent_config.effort_names()
    if not argument:
        rows = [("Effort", agent_config.EFFORT)]
        for level in levels:
            settings = agent_config.EFFORT_LEVELS[level]
            marker = "> " if level == agent_config.EFFORT else "  "
            rows.append("%s%-7s %d max tokens, %d rounds per task"
                        % (marker, level, settings["max_tokens"], settings["rounds"]))
        rows.append("")
        rows.append("Usage: %s" % USAGE["effort"])
        return Result("Effort", rows)
    try:
        chosen = agent_config.set_effort(argument)
    except ValueError as error:
        return Result("That is not an effort level",
                      [str(error), "Usage: %s" % USAGE["effort"]], ok=False)
    settings = agent_config.effort_settings(chosen)
    return Result("Effort set to %s" % chosen,
                  [("Max tokens", str(settings["max_tokens"])),
                   ("Rounds per task", str(settings["rounds"]))],
                  note="It applies from the next question.")


def _model(argument, session):
    """Show or change the model the next request goes to."""
    provider, current, _ = _facts(session)
    try:
        catalogue = agent_models.catalogue(provider or None)
    except Exception:
        catalogue = []
    if not argument:
        rows = [("Model", _model_label(current, provider)),
                ("Provider", _provider_text(provider))]
        if catalogue:
            rows.append("")
            rows.append("Offered by this provider:")
            for entry in catalogue:
                marker = "> " if entry["id"] == current else "  "
                rows.append("%s%s  %s" % (marker, entry.get("label") or entry["id"],
                                          entry["id"]))
        rows.append("")
        rows.append("Usage: %s" % USAGE["model"])
        return Result("Model", rows)
    try:
        chosen = agent_models.set_model(_resolve(argument, catalogue), provider or None)
    except ValueError as error:
        rows = [str(error)]
        if catalogue:
            rows.append("Offered: " + ", ".join(entry["id"] for entry in catalogue))
        return Result("That is not a model TMT offers", rows, ok=False)
    except OSError as error:
        return Result("The model could not be saved", [str(error)], ok=False)
    # agent_config.MODEL is what the rest of the project reads; set_model keeps
    # it in step for the selected provider, and this covers the rest.
    agent_config.refresh_model()
    return Result("Model set", [("Model", _model_label(chosen, provider)),
                                ("Provider", _provider_text(provider))],
                  note="It applies from the next request.")


def _resolve(argument, catalogue):
    """A model id from what the user typed.

    An exact id wins. Failing that a label match, case-insensitively, so
    `/model GLM 5.2` finds the model the menu calls GLM 5.2. Anything else is
    passed through untouched for agent_models.set_model to refuse by name,
    which keeps one place deciding what is offered.
    """
    typed = argument.strip()
    folded = typed.casefold()
    for entry in catalogue or ():
        if entry.get("id") == typed:
            return typed
    for entry in catalogue or ():
        if str(entry.get("label", "")).casefold() == folded:
            return entry["id"]
    for entry in catalogue or ():
        if str(entry.get("id", "")).casefold() == folded:
            return entry["id"]
    return typed


def _notes(argument, session):
    """What TMT remembers about THIS PROJECT, as opposed to this conversation.

    Deliberately not `/context`, and the two are worth telling apart in the
    user's head: `/context` is how full the model's window is right now and
    goes away when the session does; this is two markdown files in the
    project's own root that outlive the session, the process and the machine.
    Folding the second into the first would have put a permanent thing and a
    momentary one under one heading.

    Read-only, like `/plan` and `/review`. The files are ordinary markdown and
    the user's editor is a better place to change them than a slash command --
    and unlike the plan there is nothing to refuse, because they are theirs.
    """
    try:
        import agent_context
    except Exception as error:
        # Reported in words for the reason `_plan` gives: an editable install
        # freezes its module list, and a module that is invisible to the entry
        # point must not take a slash command down with it.
        return Result("Project context is unavailable",
                      ["The project context module could not be loaded.",
                       str(error)], ok=False)
    context = getattr(session, "context", None) if session is not None else None
    if context is None:
        context = agent_context.ProjectContext()
    return Result("Project Context",
                  [line for line in context.describe().splitlines()])


def _agents(argument, session, manager=None):
    """What the background agents are doing, as text rather than as a panel.

    The unambiguous way in. The panel opens on Right Arrow at the end of the
    line, which is a gesture with nowhere to open into on a terminal too
    narrow to hold two columns -- and a gesture nobody has been told about is
    not a way in at all. This is the same information printed once into the
    scrollback, so it also survives being scrolled back to, which the panel
    deliberately does not.

    `manager` is passed by the session loop. Without one this still answers,
    because `agents_report` handles a missing register itself and saying "none
    are running" is the truth on an install where none can.
    """
    try:
        import agent_panel
    except Exception as error:
        # Reported in words for the reason agent_actions._run_tool gives: an
        # editable install freezes its module list, so a module sitting in the
        # source tree can be invisible to the installed entry point, and that
        # must not take a slash command down with it.
        return Result("Agents are unavailable",
                      ["The panel module could not be loaded.", str(error)],
                      ok=False)
    # The console the report will be printed on, so a long task is cut with a
    # marker that console can actually encode. The panel's own rows are told
    # the same thing; without it this one readout drew a `?` where every other
    # one degraded, which reads as a fault rather than as a narrow window.
    report = agent_panel.agents_report(manager, stream=sys.stdout)
    return Result("Agents", [line for line in report.splitlines()])


def _plan(argument, session):
    """The plan for the task being worked on, as text rather than as a column.

    The unambiguous way in, and the only one on a terminal too narrow to hold
    two columns -- the plan column is refused below that width rather than
    swallowing the prompt box, so this is not a convenience there, it is the
    whole of the access.

    Read-only. The plan is the model's to write; a user editing it from here
    would be changing a contract the model is being held to without the model
    ever seeing that it had changed.
    """
    try:
        import agent_panel
    except Exception as error:
        # Reported in words for the reason `_agents` gives: an editable
        # install freezes its module list, and a module that is invisible to
        # the entry point must not take a slash command down with it.
        return Result("Plan is unavailable",
                      ["The panel module could not be loaded.", str(error)],
                      ok=False)
    plan = getattr(session, "plan", None) if session is not None else None
    report = agent_panel.plan_report(plan)
    return Result("Plan", [line for line in report.splitlines()])


def _review(argument, session):
    """What the independent review found, as text rather than as a block.

    The unambiguous way in, and the only one on a terminal too narrow for two
    columns -- and it is more than a convenience even on a wide one, because
    the block is three rows and a review's findings are the part that does not
    fit in three rows.

    Read-only, and firmly so. A user cannot pass or fail a review from here
    any more than the model can: the state moves only when a reviewer agent
    reports, which is the whole property the feature rests on.
    """
    del argument
    try:
        import agent_panel
    except Exception as error:
        # Reported in words for the reason `_agents` gives: an editable
        # install freezes its module list, and a module that is invisible to
        # the entry point must not take a slash command down with it.
        return Result("Review is unavailable",
                      ["The panel module could not be loaded.", str(error)],
                      ok=False)
    review = getattr(session, "review", None) if session is not None else None
    report = agent_panel.review_report(review)
    # Prose rows rather than (label, value) pairs, and wrapped for the reason
    # `/note` is wrapped: `render_command` fits every row with `fit_to_width`,
    # which truncates, and a finding cut at the right-hand edge is half an
    # answer presented as the answer.
    return Result("Review", _wrapped_rows(report))


def _verify(argument, session):
    """What verification actually ran, as text rather than as a block.

    The unambiguous alternate to the column, and the only way in on a terminal
    too narrow for two columns -- and more than a convenience even on a wide
    one, because the block is six rows and a failing command's output is the
    part that does not fit in six rows.

    Read-only, and firmly so. A user cannot pass or fail a verification from
    here any more than the model can: the state moves only when a command
    exits, which is the whole property the feature rests on.
    """
    del argument
    try:
        import agent_panel
    except Exception as error:
        # Reported in words for the reason `_agents` gives: an editable
        # install freezes its module list, and a module that is invisible to
        # the entry point must not take a slash command down with it.
        return Result("Verify is unavailable",
                      ["The panel module could not be loaded.", str(error)],
                      ok=False)
    verify = getattr(session, "verify", None) if session is not None else None
    report = agent_panel.verify_report(verify)
    # Prose rows, wrapped, for the reason `/review` and `/note` are wrapped:
    # `render_command` fits every row with `fit_to_width`, which truncates,
    # and a failing command's output cut at the right-hand edge is half an
    # answer presented as the answer.
    return Result("Verify", _wrapped_rows(report))


def _note(argument, session):
    """Answer one question about the workspace, without disturbing anything.

    The question comes on the same line: `/note where is the retry limit set`.
    Bare `/note` asks for it, which only an interactive run can do, so the
    inline form is the one that works everywhere and the one the tests drive.
    """
    if not argument:
        return Result(
            "Note",
            ["A note answers one question about this workspace by reading it.",
             "Nothing is created, changed or deleted, and whatever is already "
             "running carries on untouched.",
             "",
             "Usage: %s" % USAGE["note"],
             "Example: /note which module owns the prompt box?"],
            prompt_for="note")
    return run_note(argument, session)


def run_note(question, session=None, manager=None, timeout=None):
    """Run the note agent on one question and return its answer as a Result.

    The public entry point for `/note`, exposed for the session loop to call
    again with a question collected on a second prompt. `manager` is the
    session's own register when there is one; without one a private register
    is made for this question alone, so `/note` works in a piped run that
    never wired background agents in at all. Either way the note agent does
    not count against the five-worker cap and does not touch the main agent.

    It blocks -- somebody typed a question and is waiting for the answer --
    but never forever: `timeout` seconds and it says the note is still running
    rather than holding the prompt.
    """
    text = " ".join(str(question or "").split())
    if not text:
        return Result("Note", ["Ask a question: %s" % USAGE["note"]], ok=False)
    try:
        import agent_manager
        import agent_worker
    except Exception as error:
        # Imported at call time and reported in words, for the reason
        # agent_actions._run_tool gives: an editable install freezes its module
        # list, so a module in the source tree can be invisible to the
        # installed entry point, and that must degrade to a message rather
        # than an exception out of a slash command.
        return Result("Notes are unavailable",
                      ["The background-agent modules could not be loaded.",
                       str(error)], ok=False)
    register = manager if manager is not None else agent_manager.AgentManager()
    record = register.spawn(text, kind="note")
    if register.start(record, lambda rec, mgr: agent_worker.run_note(rec, mgr)) is None:
        return Result("Note", ["The note agent could not be started."], ok=False)
    seconds = NOTE_TIMEOUT if timeout is None else float(timeout)
    finished = register.wait([record.id], timeout=seconds)
    if record.id not in finished:
        return Result(
            "Note still running",
            ["It has been %d seconds and the answer has not come back." % int(seconds),
             "Its last activity was %r." % (record.activity or "none",),
             "Nothing was changed; ask again, or carry on."], ok=False)
    if record.status != agent_manager.Status.COMPLETED:
        return Result("The note did not finish",
                      [record.error or "It stopped without saying why."],
                      ok=False)
    answer = register.result(record.id).strip()
    if not answer:
        return Result("The note came back empty",
                      ["The note agent finished without writing an answer."],
                      ok=False)
    # Prose rows, not (label, value) pairs: this is an answer to a question,
    # and the renderer draws a bare string as a line of text.
    #
    # Wrapped here, and it has to be. `render_command` fits every row to the
    # terminal with `fit_to_width`, which TRUNCATES -- exactly right for the
    # settled facts every other command returns, where a row is a short label
    # and a short value, and exactly wrong for a paragraph. An unwrapped
    # answer lost everything past the right-hand edge, so the one command
    # whose whole output is prose was the one command that could not show it.
    # This is the same failure the transcript's "never fabricate" rule guards
    # against from the other side: half an answer presented as the answer.
    #
    # The agent's own line breaks are kept and each line is wrapped inside
    # them, so a paragraph it meant to break stays broken.
    return Result("Note", _wrapped_rows(answer),
                  note="Nothing in the workspace was changed.")


def _wrapped_rows(text, columns=None):
    """An answer as rows that fit, keeping the breaks the agent wrote.

    Six columns are held back for the three-space indent `render_command`
    adds, the margin either side, and the spare column every row in TMT
    leaves so a full line cannot reach the terminal's auto-wrap.
    """
    import shutil
    import agent_menu
    width = columns if columns else shutil.get_terminal_size((80, 24)).columns
    inner = max(20, int(width) - 6)
    rows = []
    for line in str(text).splitlines():
        if not line.strip():
            rows.append("")
            continue
        # Broken on spaces, not at the column. `agent_ui.wrap_lines` clips by
        # measured width wherever the width runs out, which is right for the
        # streaming reply box -- that one must not reflow content it is
        # relaying -- and wrong for an answer somebody is reading: it split
        # "1844" across two rows and cut "clear_screen" in half. `_wrap_words`
        # is the same measurement with a word boundary preferred, and it
        # still falls back to the clipper for a single word too long to fit,
        # so nothing can overflow the row either way.
        rows.extend(agent_menu._wrap_words(line, inner))
    return rows


# --- small helpers ---------------------------------------------------------

def _count(value):
    """A token figure at the size a row can carry."""
    value = max(0, int(value or 0))
    if value >= 1000000:
        return "%.1fM" % (value / 1000000.0)
    if value >= 1000:
        return "%dk" % (value // 1000)
    return str(value)


def _one_line(text, limit):
    """One line of a question, for a list of them."""
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + "…"


# How many paths an /undo preview names before it stops naming them. A preview
# exists to be read before it is agreed to, and four hundred rows scrolling
# past is not read -- but the COUNT is always exact, so what is hidden is which
# files rather than how many.
_PREVIEW_PATHS = 40

# The word. Spelled out rather than taken from a `y`, for `replace_across`'s
# reason: this rewrites and deletes files across the whole workspace, and the
# deliberateness belongs in the typing.
_CONFIRM = "confirm"

_UNDO_BUSY = ("Work is still running (%s). An undo would race whatever it is "
              "writing, so it is refused until that finishes.")


def _checkpoint_module():
    """agent_checkpoint, or a Result saying why not.

    The guard `_plan` and `_agents` both use, for the reason `_run_tool`
    gives: an editable install freezes its module list at install time, so a
    module sitting in the source tree can be invisible to the entry point, and
    that must not take a slash command down with it.
    """
    try:
        import agent_checkpoint
        return agent_checkpoint, None
    except Exception as error:
        return None, Result("Undo is unavailable",
                            ["The checkpoint module could not be loaded.",
                             str(error)], ok=False)


def _checkpoints(argument, session):
    """Every before-picture TMT holds for this workspace, newest first.

    Read-only, and the way to find the id `/undo` takes. It reads the store
    rather than the session, so it answers about turns from earlier runs as
    well as this one -- which is the point: the turn somebody wants back is
    usually not the one they just watched.
    """
    module, refused = _checkpoint_module()
    if refused is not None:
        return refused
    try:
        known = module.history()
    except Exception as error:
        return Result("Checkpoints", ["The store could not be read.",
                                      str(error)], ok=False)
    if not known:
        return Result("Checkpoints",
                      ["Nothing yet. TMT takes one before the first action of "
                       "a turn that could change the workspace, so a session "
                       "that has only read files has none.",
                       "Usage: %s" % USAGE["undo"]])
    rows = ["%d kept, newest first. TMT keeps the last %d."
            % (len(known), module.MAX_TURNS), ""]
    for snapshot in known:
        marks = []
        if not snapshot.complete:
            marks.append("cannot be restored")
        if snapshot.restored:
            marks.append("already restored")
        if snapshot.commands:
            marks.append("ran %d command%s" % (len(snapshot.commands),
                                               "" if len(snapshot.commands) == 1 else "s"))
        rows.append("%s  %s  %s" % (snapshot.id, snapshot.when(),
                                    _one_line(snapshot.label or "(no task)", 60)))
        if marks:
            rows.append("      " + ", ".join(marks))
    rows.append("")
    rows.append("Usage: %s" % USAGE["undo"])
    return Result("Checkpoints", rows)


def _undo(argument, session, manager=None):
    """Put the workspace back to before a turn changed it. Previews first.

    **Saying nothing changes nothing**, which is `replace_across`'s rule
    reached for the same reason: this is the most destructive thing TMT does
    to a tree -- it overwrites files and deletes others across the whole
    workspace -- and a bulk change nobody looked at first is how a repository
    gets wrecked. `/undo` shows exactly what would move; `/undo confirm` moves
    it.

    Confirming through a typed word rather than through `context["approve"]`
    is what keeps this reachable from a pipe and from the suite: a command
    that could only be answered by a terminal would be a command a scripted
    run could never use, and `dispatch` returns a Result and never reads
    input.
    """
    module, refused = _checkpoint_module()
    if refused is not None:
        return refused
    words = str(argument or "").split()
    apply = bool(words) and words[-1].lower() == _CONFIRM
    if apply:
        words = words[:-1]
    if len(words) > 1:
        return Result("/undo takes one checkpoint",
                      ["It was given %r." % argument,
                       "Usage: %s" % USAGE["undo"]], ok=False)
    identifier = words[0] if words else ""
    # Asked before anything is read, because the answer is about right now
    # rather than about the checkpoint: a worker writing while the tree is
    # rewritten under it would leave both the restore and the worker wrong,
    # and neither would know.
    busy = _still_running_phrase(manager)
    if busy:
        return Result("Undo refused", [_UNDO_BUSY % busy], ok=False)
    snapshot = module.find(identifier)
    if snapshot is None:
        return Result("Undo refused",
                      [module._UNKNOWN % identifier if identifier else module._NOTHING],
                      ok=False)
    try:
        plan = module.plan(snapshot)
    except Exception as error:
        return Result("Undo refused",
                      ["That checkpoint could not be read (%s: %s), so TMT "
                       "will not restore it."
                       % (type(error).__name__, error)], ok=False)
    if plan.refusal:
        return Result("Undo refused", [plan.refusal], ok=False)
    if plan.empty():
        return Result("Nothing to undo",
                      ["The workspace already matches checkpoint %s (%s)."
                       % (snapshot.id, snapshot.label or "no task"),
                       "%d file%s checked." % (plan.unchanged,
                                               "" if plan.unchanged == 1 else "s")])
    if not apply:
        return Result("Undo would change %d file%s"
                      % (len(plan.touches()), "" if len(plan.touches()) == 1 else "s"),
                      _preview_rows(module, snapshot, plan))
    try:
        outcome = module.restore(plan)
    except module.CheckpointError as error:
        return Result("Undo refused", [str(error)], ok=False)
    except Exception as error:
        return Result("Undo failed",
                      ["The restore stopped part way (%s: %s)."
                       % (type(error).__name__, error),
                       "Run /undo again to see what the workspace looks like now."],
                      ok=False)
    return Result("Undone" if outcome.ok() else "Undone, with failures",
                  _result_rows(snapshot, outcome), ok=outcome.ok())


def _preview_rows(module, snapshot, plan):
    """What restoring would do, as rows. Names the paths; changes nothing."""
    rows = ["Checkpoint %s, taken %s: %s"
            % (snapshot.id, snapshot.when(), snapshot.label or "(no task)"), ""]
    for title, paths in (("Put back", plan.overwrite),
                         ("Restore (deleted since)", plan.recreate),
                         ("DELETE (created since)", plan.delete)):
        if not paths:
            continue
        rows.append("%s  %d" % (title, len(paths)))
        for path in paths[:_PREVIEW_PATHS]:
            rows.append("   " + path)
        if len(paths) > _PREVIEW_PATHS:
            rows.append("   ... and %d more" % (len(paths) - _PREVIEW_PATHS))
        rows.append("")
    rows.append("%d file%s already match%s." % (plan.unchanged,
                                                "" if plan.unchanged == 1 else "s",
                                                "es" if plan.unchanged == 1 else ""))
    if snapshot.commands:
        rows.append(module.COMMAND_CAVEAT % ", ".join(
            "`%s`" % one for one in snapshot.commands[:3]))
    if plan.delete:
        rows.append(module.DIRECTORY_CAVEAT)
    rows.append("")
    rows.append("Nothing has changed. Run `/undo %s%s` to do it."
                % ((snapshot.id + " ") if snapshot.id else "", _CONFIRM))
    return rows


def _result_rows(snapshot, outcome):
    """What the restore actually did. Every path, because it already happened."""
    rows = ["Checkpoint %s: %s" % (snapshot.id, snapshot.label or "(no task)"), ""]
    for title, paths in (("Put back", outcome.restored), ("Deleted", outcome.deleted)):
        if not paths:
            continue
        rows.append("%s  %d" % (title, len(paths)))
        for path in paths:
            rows.append("   " + path)
        rows.append("")
    if outcome.failed:
        rows.append("Could not be changed  %d" % len(outcome.failed))
        for path, why in outcome.failed:
            rows.append("   %s  (%s)" % (path, why))
        rows.append("")
    for note in outcome.notes:
        rows.append(note)
    if outcome.checkpoint is not None:
        rows.append("The workspace as it was a moment ago is checkpoint %s, so "
                    "this undo can itself be undone."
                    % outcome.checkpoint.id)
    return rows


def _still_running_phrase(manager):
    """What is still working, as a phrase, or "".

    The same question `TMT._still_running` asks before it offers Settings, and
    it is asked again here rather than shared because the two are reached from
    different places -- this module must answer with no session loop at all,
    which is how the tests drive it.

    Guarded to "" for the reason that one gives: a register that cannot answer
    must not be able to refuse the user their undo forever. The restore's own
    preview is the second look, so a wrong "" here is a wasted question rather
    than a wrecked tree.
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


# The order commands are offered in, and it is deliberate rather than
# alphabetical: the five that read the session come first, then the two that
# reach the background agents, which are the newest and the least often
# wanted. `/agents` sits beside `/note` because they are the same subject.
_HANDLERS = {
    "help": _help,
    "context": _context,
    "config": _config,
    "clear": _clear,
    "effort": _effort,
    "model": _model,
    "note": _note,
    # Beside `/note` because both are about what TMT knows rather than about
    # what it is doing, and their names sit next to each other for a reason
    # worth stating: `/note` ASKS a question about the workspace, `/notes`
    # READS what was already worked out about it in earlier sessions.
    "notes": _notes,
    "agents": _agents,
    "back": _back,
    "plan": _plan,
    # Beside `/plan` because it is the same subject, and in pipeline order:
    # the plan is what TMT said it would do, the verification is what it ran
    # to find out whether it worked, and the review is what an independent
    # agent made of having done it.
    "verify": _verify,
    "review": _review,
    # Last, and the two of them together, because they are the only commands
    # here that can CHANGE anything -- everything above reads. `/checkpoints`
    # is how the id `/undo` takes is found, so it sits beside it for the reason
    # `/notes` sits beside `/note`.
    "undo": _undo,
    "checkpoints": _checkpoints,
    # Last: they end the session rather than ask about it. The loop answers
    # them itself, before a command is looked up, so these handlers only run
    # when something else dispatches the line.
    "quit": _quit,
    "exit": _quit,
}

SUMMARY = {
    "help": "the commands and keys",
    "quit": "close TMT",
    "exit": "close TMT",
    "agents": "what the background agents are doing",
    "back": "step out to the menu, keeping the session",
    "context": "what the conversation looks like now",
    "config": "the settings a request runs under",
    "clear": "forget the conversation, keep everything else",
    "effort": "how much work TMT spends on one task",
    "model": "which model answers",
    "note": "ask about the workspace without changing it",
    "notes": "what TMT remembers about this project between sessions",
    "plan": "the steps TMT is working through for this task",
    "verify": "what was actually run to check this task's work",
    "review": "what the independent review found",
    "undo": "put the workspace back to before a turn changed it",
    "checkpoints": "the turns TMT can put the workspace back to",
}

USAGE = {
    "help": "/help",
    "quit": "/quit",
    "exit": "/exit",
    "agents": "/agents",
    "back": "/back",
    "context": "/context",
    "config": "/config",
    "clear": "/clear",
    "effort": "/effort [low|medium|high]",
    "model": "/model [<model id or name>]",
    "note": "/note <question about this workspace>",
    "notes": "/notes",
    "plan": "/plan",
    "verify": "/verify",
    "review": "/review",
    "undo": "/undo [<checkpoint>] [confirm]",
    "checkpoints": "/checkpoints",
}
