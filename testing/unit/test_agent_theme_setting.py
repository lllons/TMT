"""The TypeScript UI's theme setting (`Theme: TMT | Claude Code`).

`.tmt_ui_theme` is one word -- `tmt` or `claude` -- saying which look the
TypeScript front end draws on the NEXT start. It is a copy of the click-to-caret
switch (`test_agent_ui_setting`), so this file protects the same things for it:
the default, the forgiving read, the loud write, the refusal of an unknown name,
the refresh. It then protects what only exists once it is connected:

PERSISTENCE ACROSS RESTARTS. A value written here is read back by a fresh
process with fresh module state, not only by the module that wrote it.

THE SETTINGS ROW. Present only while the saved UI is TypeScript, directly under
the UI row, cycling `tmt` -> `claude` -> `tmt`, saying it takes effect next
start. With Python saved it is absent -- no dead control -- and moving the UI row
back to Python keeps the saved theme. The Python UI draws exactly what it drew
before.

THE `/config` LINE. A Theme line directly under the UI line, in the same case.

**Nothing here touches the real `.tmt_ui`, `.tmt_ui_theme` or `.tmt_mouse`.**
`Ui`, `Theme` and `Mouse` redirect the file into a temporary directory, check
the redirect took before a byte is written, and put the path and the live value
back. The protocol side (`ready.theme`, `ready.commands`) is checked on the wire
in `test_agent_backend_events`.
"""

import io
import subprocess
import sys
from pathlib import Path

import agent_commands
import agent_config
import agent_menu
import agent_ui

from test_agent_launch import Frames, Keys
from test_agent_ui_setting import Mouse, Ui, _Setting, _drive, _row, _rows

INSTALL_DIR = Path(agent_config.__file__).resolve().parent


class Theme(_Setting):
    FILE, VALUE, DEFAULT, NAME = ("THEME_FILE", "THEME", "DEFAULT_THEME",
                                  ".tmt_ui_theme")


# --- the vocabulary and the default -------------------------------------------

def test_the_themes_and_the_default_are_what_was_asked_for():
    """Spelled out as literals, not read back off the constants."""
    assert agent_config.THEMES == ("tmt", "claude"), agent_config.THEMES
    assert agent_config.DEFAULT_THEME == "tmt"
    assert agent_menu.THEME_LABELS == {"tmt": "TMT", "claude": "Claude Code"}


def test_a_missing_file_is_a_fresh_installation_and_reads_as_tmt():
    with Theme(None) as box:
        assert not box.path.exists()
        assert agent_config.read_saved_theme() == "tmt"
        assert agent_config.refresh_theme() == "tmt"
        assert agent_config.THEME == "tmt"


def test_a_file_that_cannot_be_read_is_tmt_and_never_an_error():
    """A directory where the file should be raises OSError, and a file that is
    not text raises ValueError on decode. Both are caught: a launch survives
    both, and neither is a request for the other theme."""
    with Theme(None) as box:
        box.aim_at(box.dir)                           # a directory: unreadable
        assert agent_config.read_saved_theme() == "tmt"
        box.aim_at(box.dir / "no" / "such" / "place" / box.NAME)
        assert agent_config.read_saved_theme() == "tmt"
    with Theme(None) as box:
        box.path.write_bytes(b"\xff\xfe\x00\x80 not text \xc3\x28")
        assert agent_config.read_saved_theme() == "tmt"
        assert agent_config.refresh_theme() == "tmt"


def test_an_unrecognised_value_is_tmt_and_not_the_other_theme():
    """Nonsense is a typo, not a request. In particular it must not read as
    `claude`: a hand-mangled file is not evidence of a choice."""
    for text in ("", "\n", "   ", "dark", "Claude Code", "claud", "claudes",
                 "tmt claude", "claude tmt", "1", "true", "on", "default",
                 "{\"theme\": \"claude\"}", "claude,tmt"):
        with Theme(None, contents=text) as box:
            assert box.path.exists()
            assert agent_config.read_saved_theme() == "tmt", repr(text)
            assert agent_config.refresh_theme() == "tmt", repr(text)


def test_the_stored_word_is_read_case_and_whitespace_insensitively():
    """An editor adds a newline and a person types however they like."""
    for text in ("claude", "CLAUDE", "Claude", " claude ", "claude\n",
                 "\tclaude\r\n"):
        with Theme(None, contents=text):
            assert agent_config.read_saved_theme() == "claude", repr(text)
    for text in ("tmt", "TMT", " Tmt\n"):
        with Theme(None, contents=text):
            assert agent_config.read_saved_theme() == "tmt", repr(text)


# --- setting it -----------------------------------------------------------------

def test_a_set_theme_is_stored_live_and_survives_a_fresh_read():
    """Every persistence assertion reads the file and `read_saved_theme()` rather
    than trusting the global the setter assigned: the point is the next launch."""
    with Theme(None) as box:
        assert agent_config.set_theme("claude") == "claude"
        assert agent_config.THEME == "claude"
        assert box.path.read_text(encoding="utf-8") == "claude\n"
        assert agent_config.read_saved_theme() == "claude"
        agent_config.THEME = "tmt"                    # as a fresh import would have it
        assert agent_config.refresh_theme() == "claude"
        assert agent_config.THEME == "claude"
        assert agent_config.set_theme("tmt") == "tmt"
        assert box.path.read_text(encoding="utf-8") == "tmt\n"
        assert agent_config.read_saved_theme() == "tmt"
        assert agent_config.set_theme("  Claude\n") == "claude"
        assert box.path.read_text(encoding="utf-8") == "claude\n"


def test_set_theme_refuses_an_unknown_name_and_names_the_options():
    """The refusal leaves the file and the live value exactly as they were, and
    has the wording shape every other setter in the module uses."""
    with Theme("tmt") as box:
        before = box.path.read_text(encoding="utf-8")
        for bad in ("dark", "Claude Code", "light", "", None, True, 0):
            raised = None
            try:
                agent_config.set_theme(bad)
            except ValueError as error:
                raised = error
            assert raised is not None, "accepted %r" % (bad,)
            assert "tmt" in str(raised) and "claude" in str(raised), str(raised)
            assert agent_config.THEME == "tmt", repr(bad)
            assert box.path.read_text(encoding="utf-8") == before, repr(bad)
        try:
            agent_config.set_theme("xml")
        except ValueError as error:
            assert str(error) == "Theme is one of tmt, claude; got 'xml'.", str(error)
        else:
            raise AssertionError("an unknown name was accepted")


def test_a_write_that_cannot_be_made_is_raised_rather_than_lost():
    """The one path that does NOT default quietly: a toggle that silently did
    not persist would show one value in Settings and be the other next launch.
    The live value must not move either."""
    with Theme("tmt") as box:
        box.aim_at(box.dir / "no" / "such" / "place" / box.NAME)
        raised = None
        try:
            agent_config.set_theme("claude")
        except OSError as error:
            raised = error
        assert raised is not None, "a failed write reported success"
        assert agent_config.THEME == "tmt"
    with Theme("tmt") as box:
        box.aim_at(box.dir)                           # a directory cannot be written
        raised = None
        try:
            agent_config.set_theme("claude")
        except OSError as error:
            raised = error
        assert raised is not None, "a failed write reported success"
        assert agent_config.THEME == "tmt"


def test_a_saved_theme_survives_a_restart():
    """Written by this process, read by another that has never seen it: a fresh
    interpreter, fresh module state, and nothing but the file between them. The
    child redirects only the PATH (the real file is the installation's), then
    does what a launch does: `refresh_theme`, and the backend's `settings`."""
    child = (
        "import sys; sys.path.insert(0, %r)\n"
        "from pathlib import Path\n"
        "import agent_config\n"
        "agent_config.THEME_FILE = Path(sys.argv[1])\n"
        "assert agent_config.THEME == 'tmt', 'fresh state starts at the default'\n"
        "print(agent_config.refresh_theme())\n"
        "import agent_backend\n"
        "print(agent_backend.settings()['theme'])\n" % str(INSTALL_DIR))

    def fresh_process(path):
        done = subprocess.run([sys.executable, "-I", "-c", child, str(path)],
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        return done.stdout.split()

    with Theme(None) as box:
        assert fresh_process(box.path) == ["tmt", "tmt"]       # nothing saved yet
        agent_config.set_theme("claude")
        assert fresh_process(box.path) == ["claude", "claude"]
        agent_config.set_theme("tmt")
        assert fresh_process(box.path) == ["tmt", "tmt"]
    # And through the Settings screen, which is how a person writes it.
    with Ui("typescript"), Theme(None) as box:
        _drive("theme")
        assert fresh_process(box.path) == ["claude", "claude"]


# --- where it lives -------------------------------------------------------------

def test_the_file_belongs_to_the_installation_and_is_git_ignored():
    """The suite does not redirect it, so the live attribute IS the product's.
    A per-install choice, beside `.tmt_ui`, and never source."""
    assert agent_config.THEME_FILE == INSTALL_DIR / ".tmt_ui_theme", agent_config.THEME_FILE
    lines = [line.strip() for line in
             (INSTALL_DIR / ".gitignore").read_text(encoding="utf-8").splitlines()]
    assert ".tmt_ui_theme" in lines, "`.tmt_ui_theme` is not ignored"
    assert ".tmt_ui" in lines, "the setting this was modelled on moved"


def test_the_sandbox_puts_the_path_and_value_back():
    path, value = agent_config.THEME_FILE, agent_config.THEME
    with Theme("claude") as box:
        assert agent_config.THEME_FILE == box.path
        assert agent_config.read_saved_theme() == "claude"
    assert agent_config.THEME_FILE == path and agent_config.THEME == value
    assert not box.dir.exists()


# --- the Settings row -------------------------------------------------------------

def _ids():
    return [item[0] for item in agent_menu.settings_items()]


def test_with_python_saved_the_theme_row_is_absent():
    """No dead control: Python has one look, so there is nothing to choose."""
    for saved in ("python", None):
        for theme in ("tmt", "claude"):
            with Ui(saved), Theme(theme):
                assert "theme" not in _ids(), saved
                assert agent_menu.settings_items() == agent_menu.SETTINGS_ITEMS
                assert not [row for row in _rows() if "Theme" in row], _rows()


def test_with_typescript_saved_the_theme_row_sits_directly_under_ui():
    with Ui("typescript"), Theme("tmt"):
        ids = _ids()
        assert ids.index("theme") == ids.index("ui") + 1, ids
        assert ids.index("mouse") == ids.index("theme") + 1, ids
        assert ids[-2:] == ["danger", "back"], ids
        assert len(ids) == len(agent_menu.SETTINGS_ITEMS) + 1
        labels = {item[0]: item[1] for item in agent_menu.settings_items()}
        details = {item[0]: item[2] for item in agent_menu.settings_items()}
        assert labels["theme"] == "Theme", labels
        assert "next start" in details["theme"].lower(), details["theme"]
        # Other tests count the rows that carry the word OFF or ON to find a switch.
        assert "OFF" not in details["theme"] and "ON" not in details["theme"]
        # And on screen: the Theme row is the very next line after the UI row.
        rows = _rows()
        at = [index for index, row in enumerate(rows) if "next start. Py" in row]
        assert len(at) == 1, rows
        assert "Theme" in rows[at[0] + 1], rows[at[0]:at[0] + 3]
        assert "Click To Place Caret" in rows[at[0] + 2], rows[at[0]:at[0] + 3]


def test_the_static_tuple_is_untouched_by_the_row_coming_and_going():
    before = agent_menu.SETTINGS_ITEMS
    with Ui("typescript"):
        agent_menu.settings_items()
    assert agent_menu.SETTINGS_ITEMS is before
    assert "theme" not in [item[0] for item in before]


def test_the_theme_row_reads_in_words_and_follows_the_file():
    with Ui("typescript"), Theme(None):
        assert agent_menu.theme_text() == "TMT"
        assert _row("Theme").rstrip().endswith("TMT")
    with Ui("typescript"), Theme("claude"):
        assert agent_menu.theme_text() == "Claude Code"
        assert _row("Theme").rstrip().endswith("Claude Code")


def test_the_theme_row_says_it_takes_effect_next_start_on_an_80_column_terminal():
    """The state is protected from trimming and the description is not, so the
    sentence has to be short enough to survive beside the LONGER state."""
    for value, shown in (("tmt", "TMT"), ("claude", "Claude Code")):
        with Ui("typescript"), Theme(value):
            for columns in (80, 100, 120):
                row = _row("Theme", columns)
                assert "next start" in row, (columns, row)
                assert row.rstrip().endswith(shown), (columns, row)


def test_every_row_still_fits_the_terminal_with_the_theme_row_in():
    """Measured, never counted: a row filled past the last column wraps and
    costs a screen line the repaint arithmetic does not know about."""
    with Ui("typescript"), Theme("claude"), Mouse("on"):
        for columns in (30, 40, 50, 60, 80, 120, 200):
            for selected in range(len(agent_menu.settings_items())):
                frame = agent_menu.render_settings_menu_frame(
                    selected, io.StringIO(), size=(columns, 40))
                for row in frame:
                    width = agent_ui.display_width(agent_ui.strip_ansi(row))
                    assert width <= columns - 1, (columns, width, row)


def test_enter_on_the_theme_row_cycles_tmt_claude_tmt_through_the_real_screen():
    """The wire between a keystroke and the file, through the real `_drive` loop:
    a cycle, not a one-way door, and only the theme file moves."""
    with Ui("typescript") as ui, Theme("tmt") as theme, Mouse("off") as mouse:
        for expected, shown in (("claude", "Claude Code"), ("tmt", "TMT"),
                                ("claude", "Claude Code")):
            region = _drive("theme")
            assert agent_config.read_saved_theme() == expected, expected
            assert theme.path.read_text(encoding="utf-8") == expected + "\n"
            # The very next frame already shows the new state on the row.
            last = [agent_ui.strip_ansi(row) for row in region.frames[-1]]
            assert any("Theme" in row and row.rstrip().endswith(shown)
                       for row in last), last
            # Nothing else was written.
            assert ui.path.read_text(encoding="utf-8") == "typescript\n"
            assert mouse.path.read_text(encoding="utf-8") == "off\n"


def test_a_fresh_installation_goes_to_the_other_theme_on_the_first_press():
    with Ui("typescript"), Theme(None):
        assert agent_menu.toggle_theme() == "Claude Code"
        assert agent_menu.toggle_theme() == "TMT"


def test_pressing_the_row_after_theme_still_flips_the_mouse_and_not_the_theme():
    """The row shifted everything under it by one; the keystroke arithmetic has
    to use the rows as drawn."""
    with Ui("typescript"), Theme("tmt") as theme, Mouse("off") as mouse:
        _drive("mouse")
        assert mouse.path.read_text(encoding="utf-8") == "on\n"
        assert theme.path.read_text(encoding="utf-8") == "tmt\n"
        keys_to_back = ["down"] * _ids().index("back") + ["enter"]
        agent_menu.settings_screen(stream=io.StringIO(), key_reader=Keys(*keys_to_back),
                                   region=Frames())
        assert theme.path.read_text(encoding="utf-8") == "tmt\n"
        assert mouse.path.read_text(encoding="utf-8") == "on\n"


def test_moving_ui_to_python_hides_the_row_and_keeps_the_saved_theme():
    with Ui("typescript") as ui, Theme("claude") as theme:
        assert "theme" in _ids()
        _drive("ui")                                  # TypeScript -> Python
        assert ui.path.read_text(encoding="utf-8") == "python\n"
        assert "theme" not in _ids()
        assert not [row for row in _rows() if "Theme" in row]
        assert theme.path.read_text(encoding="utf-8") == "claude\n", "the choice was lost"
        _drive("ui")                                  # and back
        assert ui.path.read_text(encoding="utf-8") == "typescript\n"
        assert "theme" in _ids()
        assert _row("Theme").rstrip().endswith("Claude Code")


def test_moving_ui_to_typescript_shows_the_row_with_the_saved_theme():
    with Ui("python"), Theme("claude"):
        assert "theme" not in _ids()
        _drive("ui")
        assert "theme" in _ids()
        assert _row("Theme").rstrip().endswith("Claude Code")


def test_the_python_ui_settings_screen_is_the_same_whatever_the_theme_says():
    """The one row aside, the Python UI draws what it always drew: with Python
    saved the frame cannot depend on the theme at all."""
    with Ui("python"), Theme("tmt"):
        first = _rows()
    with Ui("python"), Theme("claude"):
        second = _rows()
    assert first == second


def test_the_row_survives_a_settings_file_or_reader_that_fails():
    """A menu that could not be drawn because of a settings file would be the
    config file stopping TMT one screen later than the reader refuses to."""
    with Ui("typescript"), Theme("claude") as theme:
        theme.aim_at(theme.dir)
        assert agent_menu.theme_text() == "TMT"
        theme.aim_at(theme.dir / "no" / "such" / "place")
        assert agent_menu.theme_text() == "TMT"
        assert agent_menu.toggle_theme() == "TMT"      # a failed write: never raises
    real_theme, real_ui = agent_config.read_saved_theme, agent_config.read_saved_ui

    def explodes():
        raise RuntimeError("a reader that was documented never to raise")

    try:
        agent_config.read_saved_theme = explodes
        assert agent_menu.theme_text() == "TMT"
        agent_config.read_saved_theme = real_theme
        agent_config.read_saved_ui = explodes
        assert agent_menu.settings_items() == agent_menu.SETTINGS_ITEMS
    finally:
        agent_config.read_saved_theme, agent_config.read_saved_ui = real_theme, real_ui


def test_a_failed_write_leaves_the_row_where_it_was():
    with Ui("typescript"), Theme("tmt") as theme:
        theme.aim_at(theme.dir)                       # a directory: unwritable
        assert agent_menu.toggle_theme() == "TMT"
        _drive("theme")                               # and through the real loop
        assert agent_menu.theme_text() == "TMT"


def test_the_toggle_cycles_the_file_and_not_a_stale_live_value():
    """The row is drawn from DISK, so the press has to cycle what is on disk."""
    with Ui("typescript"), Theme("tmt") as box:
        agent_config.THEME = "claude"                 # the live value is behind the file
        assert agent_menu.theme_text() == "TMT"
        assert agent_menu.toggle_theme() == "Claude Code"
        assert box.path.read_text(encoding="utf-8") == "claude\n"


# --- /config ------------------------------------------------------------------------

def _config_lines():
    return agent_commands.dispatch("/config").text().splitlines()


def _first_words(lines):
    return [line.split()[0] if line.split() else "" for line in lines]


def test_config_shows_a_theme_line_directly_under_ui_when_typescript_is_saved():
    for saved, shown in (("tmt", "tmt"), ("claude", "claude")):
        with Ui("typescript"), Theme(saved), Mouse("off"):
            lines = _config_lines()
        words = _first_words(lines)
        assert words.count("Theme") == 1, lines
        at = words.index("Theme")
        assert words[at - 1] == "UI", lines
        assert words[at + 1] == "Click", lines
        assert lines[at].split()[1] == shown, lines[at]
        assert "(takes effect next start)" in lines[at], lines[at]
        assert "(takes effect next start)" in lines[at - 1], lines[at - 1]


def test_config_has_no_theme_line_when_python_is_saved_and_no_other_line_moves():
    with Ui("python"), Theme("claude"), Mouse("off"):
        lines = _config_lines()
    assert "Theme" not in _first_words(lines), lines
    assert "UI" in _first_words(lines)
    with Ui(None), Theme(None), Mouse("off"):
        assert "Theme" not in _first_words(_config_lines())
    # With typescript saved the only difference is the one added line.
    with Ui("typescript"), Theme("claude"), Mouse("off"):
        with_theme = [line for line in _config_lines() if line.split()[:1] != ["Theme"]]
    with Ui("python"), Theme("claude"), Mouse("off"):
        without = _config_lines()
    differing = [pair for pair in zip(with_theme, without) if pair[0] != pair[1]]
    assert len(differing) == 1 and differing[0][0].split()[:1] == ["UI"], differing


def test_config_reads_the_file_and_not_the_live_value():
    with Ui("typescript"), Theme("claude"):
        agent_config.THEME = "tmt"                    # the live value is behind the file
        lines = _config_lines()
    assert [line for line in lines if line.split()[:1] == ["Theme"]][0].split()[1] == "claude"
