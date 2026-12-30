"""Configuration and optional dependency compatibility for the local agent."""

import importlib
import importlib.util
import json
import os
import re
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

class _Lazy:
    """Builds the real object on first attribute use. `requests` and `rich`
    are ~250 ms of startup that nothing needs until a model call or a print."""

    def __init__(self, build):
        self.__dict__["_build"] = build

    def __getattr__(self, name):
        real = self.__dict__.get("_real")
        if real is None:
            real = self.__dict__["_real"] = self._build()
        return getattr(real, name)


HAS_REQUESTS = importlib.util.find_spec("requests") is not None
if HAS_REQUESTS:
    requests = _Lazy(lambda: importlib.import_module("requests"))
else:
    class _Response:
        def __init__(self, response):
            self._response = response
            self.status_code = response.status
            self.text = response.read().decode("utf-8", errors="replace")

        def raise_for_status(self):
            if self.status_code >= 400:
                raise urllib.error.HTTPError(
                    self._response.url, self.status_code, self.text, None, None
                )

        def json(self):
            return json.loads(self.text)

    class _Session:
        def post(self, url, headers=None, json=None, timeout=None, verify=True):
            request = urllib.request.Request(
                url, data=json_module.dumps(json).encode("utf-8"),
                headers=headers or {}, method="POST"
            )
            try:
                return _Response(urllib.request.urlopen(request, timeout=timeout))
            except urllib.error.HTTPError as error:
                return _Response(error)

        def mount(self, *args, **kwargs):
            return None

    class _HTTPAdapter:
        pass

    class _Adapters:
        HTTPAdapter = _HTTPAdapter

    class _RequestsCompat:
        Session = _Session
        adapters = _Adapters
        HTTPError = urllib.error.HTTPError

    requests = _RequestsCompat()

if importlib.util.find_spec("rich") is not None:
    def Console():
        return _Lazy(lambda: importlib.import_module("rich.console").Console())
else:
    def _remove_console_markup(value):
        return re.sub(r"\[/?[A-Za-z][^\]]*\]", "", str(value))

    class Console:
        def print(self, *objects, **kwargs):
            print(*(_remove_console_markup(obj) for obj in objects))

        def input(self, prompt=""):
            return input(_remove_console_markup(prompt))

        @contextmanager
        def status(self, *args, **kwargs):
            yield

json_module = json
console = Console()
# The three directories TMT keeps apart, and must never conflate:
#
#   INSTALL_DIR   where TMT's own code and state live. Derived from this
#                 module's location, so it is right however TMT was launched
#                 and wherever it was installed.
#   ROOT_DIR      the project TMT may modify. Chosen once at startup.
#   Path.cwd()    consulted only to derive ROOT_DIR at startup, never after.
#
# Conflating the first two is the failure this design exists to prevent: it
# would make TMT edit its own source whenever it was run from its own folder,
# and lose track of its key and identity whenever it was run from anywhere
# else.
INSTALL_DIR = Path(__file__).resolve().parent

# The workspace TMT may modify: the directory it was started in, unless a path
# argument names another. Settled once at startup by set_workspace_root(), after the
# arguments that should decide it have been read. Nothing is created here --
# importing a module must not make directories on disk, and the workspace is
# somewhere the user already chose rather than somewhere TMT provides.
def default_workspace():
    """The directory TMT was started in.

    Read when startup asks for it rather than when this module is imported, so
    the answer cannot be decided before the arguments that should decide it.
    """
    return Path.cwd().resolve()


# A placeholder until startup replaces it. Anything importing agent_config
# outside a TMT session (the tests, tooling) gets a real directory rather than
# None, and no directory is created either way.
ROOT_DIR = default_workspace()


def set_workspace_root(path):
    """Point TMT at the workspace it may modify.

    Call once, at startup. Modules read agent_config.ROOT_DIR at call time
    rather than binding it on import, so this reaches all of them.
    """
    global ROOT_DIR
    ROOT_DIR = Path(path).expanduser().resolve()
    return ROOT_DIR


def _is_filesystem_root(path):
    return path.parent == path


def in_git_repo(path):
    """Whether `path` sits inside a git working tree.

    A filesystem check rather than a git call: this runs before anything else
    at startup, and the answer only decides how loudly to ask.
    """
    path = Path(path)
    for candidate in [path] + list(path.parents):
        if (candidate / ".git").exists():
            return True
    return False


def workspace_refusal(path):
    """Why `path` must never be a workspace, or "" if it may be one.

    A filesystem root or a home directory is not a project. Pointing something
    that can overwrite and delete at either is a mistake no confirmation
    should be able to talk anyone into, so these refuse rather than prompt.
    """
    try:
        path = Path(path).expanduser().resolve()
    except (OSError, RuntimeError) as error:
        return f"that path cannot be resolved ({error})."
    if not path.exists():
        return f"{path} does not exist. TMT selects a workspace; it does not create one."
    if not path.is_dir():
        return f"{path} is a file, not a directory."
    if _is_filesystem_root(path):
        return f"{path} is a filesystem root, which is never a project."
    if path == Path.home().resolve():
        return f"{path} is your home directory, which is never a project."
    return ""


def workspace_needs_confirmation(path):
    """Whether this workspace should be confirmed out loud before starting.

    A git repository is its own undo, so it starts silently. A directory that
    already holds files and has no version control has no such safety net, and
    is also the shape of an accidental run from the wrong place.
    """
    path = Path(path).expanduser().resolve()
    if in_git_repo(path):
        return False
    try:
        return any(path.iterdir())
    except OSError:
        return True

# Installation state, deliberately anchored to the TMT modules and NOT to the
# workspace. The key and TMT's git identity belong to the installation, so they
# are the same wherever TMT is run from. Moving them alongside the workspace
# would scatter credentials across the filesystem and give TMT a different
# identity in every directory it visited. They must not follow the CWD.
KEY_FILE = INSTALL_DIR / ".tmt_key"

def read_saved_key():
    """The API key stored by first-launch setup, or "" when there is none."""
    try:
        return KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""

def save_api_key(key):
    """Store the key for future launches and make it live for this one."""
    global OPENROUTER_API_KEY
    OPENROUTER_API_KEY = key.strip()
    KEY_FILE.write_text(OPENROUTER_API_KEY + "\n", encoding="utf-8")
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass
    return OPENROUTER_API_KEY

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "") or read_saved_key()

# TMT's git identity lives in two files beside the modules. The tracked one
# ships with the project, so every clone commits under the same TMT identity
# instead of each user inventing an address; the ".local" one is git-ignored
# and overrides it on a single machine. A commit email is public metadata
# printed in every commit, not a credential, which is why the shipped file can
# be tracked. Credentials belong in neither file.
GIT_IDENTITY_FILE = INSTALL_DIR / ".tmt_git"
GIT_IDENTITY_LOCAL_FILE = INSTALL_DIR / ".tmt_git.local"
_DEFAULT_GIT_IDENTITY_FILE = GIT_IDENTITY_FILE
_DEFAULT_GIT_IDENTITY_LOCAL_FILE = GIT_IDENTITY_LOCAL_FILE

GIT_NAME_DEFAULT = "TMT code"

# The names the git_identity diagnostic reports a value's origin by.
GIT_SOURCE_ENV = "environment"
GIT_SOURCE_LOCAL_FILE = ".tmt_git.local"
GIT_SOURCE_TRACKED_FILE = ".tmt_git"
GIT_SOURCE_DEFAULT = "built-in default"
GIT_SOURCE_UNSET = "not set"

# Both spellings are accepted so a file written for either convention loads.
_GIT_IDENTITY_KEYS = {
    "name": "name", "tmt_git_name": "name",
    "email": "email", "tmt_git_email": "email",
}

def read_git_identity_file(path):
    """The name and email in one identity file, or {} when it is absent.

    key=value lines, keys matched case-insensitively in either the
    TMT_GIT_NAME/TMT_GIT_EMAIL or the shorter name/email spelling. Blank lines,
    "#" comments and unrecognised lines are ignored so a hand-edited file still
    loads.
    """
    values = {}
    try:
        contents = Path(path).read_text(encoding="utf-8")
    except OSError:
        return values
    for line in contents.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        field = _GIT_IDENTITY_KEYS.get(key.strip().lower())
        if field:
            values[field] = value.strip()
    return values

def local_git_identity_path():
    """Where the per-machine override lives.

    It follows a redirected GIT_IDENTITY_FILE, so pointing the tracked file at
    a temporary directory cannot leave a real .tmt_git.local on the machine
    still deciding the answer.
    """
    local = Path(GIT_IDENTITY_LOCAL_FILE)
    if local != Path(_DEFAULT_GIT_IDENTITY_LOCAL_FILE):
        return local
    tracked = Path(GIT_IDENTITY_FILE)
    if tracked != Path(_DEFAULT_GIT_IDENTITY_FILE):
        return tracked.with_name(tracked.name + ".local")
    return local

def read_saved_git_identity():
    """The name and email from the tracked .tmt_git file, or {}."""
    return read_git_identity_file(GIT_IDENTITY_FILE)

def resolve_git_identity():
    """The identity TMT commits under and where each half of it came from.

    Returns {"name", "name_source", "email", "email_source"}, read at call time
    so a value changed after import is honoured. Precedence, highest first: the
    TMT_GIT_* environment variables, the git-ignored .tmt_git.local, the
    tracked .tmt_git, then a built-in default name.

    There is deliberately no default email. An unset email must fail loudly
    rather than let TMT commit as the human whose git config happens to be on
    the machine.
    """
    local = read_git_identity_file(local_git_identity_path())
    tracked = read_git_identity_file(GIT_IDENTITY_FILE)
    layers = (
        (GIT_SOURCE_ENV,
         os.environ.get("TMT_GIT_NAME", ""), os.environ.get("TMT_GIT_EMAIL", "")),
        (GIT_SOURCE_LOCAL_FILE, local.get("name", ""), local.get("email", "")),
        (GIT_SOURCE_TRACKED_FILE, tracked.get("name", ""), tracked.get("email", "")),
    )
    name, name_source = GIT_NAME_DEFAULT, GIT_SOURCE_DEFAULT
    email, email_source = "", GIT_SOURCE_UNSET
    for source, candidate, _ in layers:
        if candidate and candidate.strip():
            name, name_source = candidate.strip(), source
            break
    for source, _, candidate in layers:
        if candidate and candidate.strip():
            email, email_source = candidate.strip(), source
            break
    return {"name": name, "name_source": name_source,
            "email": email, "email_source": email_source}

_saved_git_identity = resolve_git_identity()
TMT_GIT_NAME = _saved_git_identity["name"]
TMT_GIT_EMAIL = _saved_git_identity["email"]
# Overrides repository discovery when TMT must work outside the folder it lives in.
def save_git_email(email):
    """Store TMT's co-author address for this machine and make it live now.

    Written to .tmt_git.local rather than the tracked .tmt_git, because an
    address typed on one machine is that machine's answer: committing it would
    push one user's setup onto every clone.
    """
    global TMT_GIT_EMAIL
    address = (email or "").strip()
    TMT_GIT_EMAIL = address
    existing = read_git_identity_file(GIT_IDENTITY_LOCAL_FILE)
    existing["email"] = address
    lines = ["# TMT's co-author identity on this machine. Identity only:",
             "# never put tokens, passwords or keys in this file."]
    for key, value in sorted(existing.items()):
        lines.append(f"TMT_GIT_{key.upper()}={value}")
    GIT_IDENTITY_LOCAL_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return address


TMT_GIT_ROOT = os.environ.get("TMT_GIT_ROOT", "")

# The active model. agent_models owns the catalogue and the persisted choice;
# this is kept as the name the rest of the project already reads, and is
# refreshed by agent_models.set_model. Read it through agent_config.MODEL rather
# than binding it on import, or a change made in Settings will not be seen.
# THIS LITERAL MUST MATCH `agent_models.DEFAULT_MODEL`, and it is spelled out
# rather than imported because `agent_models` imports THIS module -- reaching
# the other way would close the cycle. It is the second place a default lives,
# so a catalogue change that stops here leaves a fresh install pointing at
# whatever used to be first. `test_the_two_places_a_default_model_lives_agree`
# is what catches that.
MODEL = (os.environ.get("OPENROUTER_MODEL", "").strip()
         or "nvidia/nemotron-3-ultra-550b-a55b:free")


def refresh_model():
    """Re-read the selected model. Called once at startup, after imports.

    agent_models imports agent_config, so agent_config cannot import it back at
    module scope; the lookup is deferred to here instead of inverting the
    dependency for one value.
    """
    global MODEL
    try:
        import agent_models
        MODEL = agent_models.current_model()
    except Exception:
        pass
    return MODEL


# --- effort ----------------------------------------------------------------
#
# How much work TMT is willing to spend on one task, in the two places that
# actually cost anything: how long a reply the provider is asked for, and how
# many rounds of the agent loop a single question may take.
#
# Those two and nothing else. A reasoning-effort field would be the obvious
# thing to send, but only some models on some providers accept one and the
# rest reject the request outright, so it would turn a setting into a
# provider-specific failure. `max_tokens` is understood by all four adapters
# and the loop bound is TMT's own, so both are real everywhere.
#
# Kept beside the model choice in INSTALL_DIR: it belongs to the installation,
# not to whichever project happens to be open.
EFFORT_FILE = INSTALL_DIR / ".tmt_effort"
DEFAULT_EFFORT = "medium"

# (max_tokens asked of the provider, rounds of the agent loop per question).
# Medium is exactly what TMT did before this setting existed, so a user who
# never touches it sees no change at all.
#
# 4096 is a floor, not a starting point: low spends fewer rounds but asks for
# replies of the same length. Every reply here is one JSON object, and the
# ones that matter carry a file's whole contents inside it -- so a max_tokens
# small enough to bite does not make the model terser, it cuts the object off
# mid-string. What comes back then is unparseable, the write never happens,
# and the work is lost. On Anthropic the field is documented as a hard stop
# rather than a ceiling, which is the same thing said out loud.
EFFORT_LEVELS = {
    "low": {"max_tokens": 4096, "rounds": 12},
    "medium": {"max_tokens": 4096, "rounds": 35},
    "high": {"max_tokens": 8192, "rounds": 60},
}

EFFORT = DEFAULT_EFFORT


def read_saved_effort():
    """The effort level stored on disk, or the default.

    Anything unrecognised is the default rather than an error: a settings file
    that has been edited by hand should not stop TMT starting.
    """
    try:
        stored = EFFORT_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return DEFAULT_EFFORT
    return stored if stored in EFFORT_LEVELS else DEFAULT_EFFORT


def refresh_effort():
    """Re-read the stored effort. Called at startup, beside refresh_model."""
    global EFFORT
    EFFORT = read_saved_effort()
    return EFFORT


def set_effort(level):
    """Persist an effort level and make it live.

    Raises ValueError for anything not offered, so a typo cannot become the
    active setting and surface much later as a request that behaves oddly.
    """
    global EFFORT
    level = str(level or "").strip().lower()
    if level not in EFFORT_LEVELS:
        # Named in the order they mean something in, not alphabetically:
        # "high, low, medium" reads as a list of unrelated words.
        raise ValueError("Effort is one of %s; got %r."
                         % (", ".join(effort_names()), level))
    EFFORT_FILE.write_text(level + "\n", encoding="utf-8")
    EFFORT = level
    return level


# Whether TMT checks its own checkout for a newer version when it launches.
#
# Kept beside the model and the effort level in INSTALL_DIR, and for exactly
# the same reason: it belongs to the installation rather than to whichever
# project happens to be open, and a user who turns it off has turned it off
# for TMT, not for one directory.
#
# **It does NOT control the launch screen.** The splash is shown on every
# launch whatever this says; this decides only what happens after Enter. That
# distinction is the one thing about this setting that is easy to get wrong,
# so it is written here as well as in the menu that toggles it.
AUTO_UPDATE_FILE = INSTALL_DIR / ".tmt_autoupdate"

# On. TMT updates itself from the checkout it is running from, and a coding
# agent that silently runs an old version of itself is a worse default than
# one that keeps current -- especially as every path through the updater is
# non-destructive and refuses rather than risks anything. An installation that
# is not a git checkout, has no upstream or has local changes is refused
# safely, so the default costs those users nothing but one fetch they can turn
# off here.
DEFAULT_AUTO_UPDATE = True

AUTO_UPDATE = DEFAULT_AUTO_UPDATE

# What counts as off and as on in the file. Written as one word so the file is
# readable and editable by hand, and read forgivingly for the same reason.
_AUTO_UPDATE_OFF = ("off", "0", "false", "no", "disabled")
_AUTO_UPDATE_ON = ("on", "1", "true", "yes", "enabled")


def read_saved_auto_update():
    """Whether auto-update is on, from disk, defaulting to on.

    Every failure is the default, which is the rule `read_saved_effort`
    already follows: a missing file is a fresh installation, an unreadable one
    is somebody's permissions, and a file edited by hand into nonsense is a
    typo. None of the three is a reason to stop TMT starting, and none of them
    is evidence that the user wanted the feature off -- so an unrecognised
    value reads as the default rather than as "off".
    """
    try:
        stored = AUTO_UPDATE_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return DEFAULT_AUTO_UPDATE
    if stored in _AUTO_UPDATE_OFF:
        return False
    if stored in _AUTO_UPDATE_ON:
        return True
    return DEFAULT_AUTO_UPDATE


def refresh_auto_update():
    """Re-read the stored setting. Called at startup, beside refresh_effort."""
    global AUTO_UPDATE
    AUTO_UPDATE = read_saved_auto_update()
    return AUTO_UPDATE


def set_auto_update(enabled):
    """Persist the setting and make it live. Returns what was stored.

    Takes anything truthy rather than validating a vocabulary, because unlike
    the effort level there is no wrong value here: a boolean has two states
    and both of them are offered.

    A write that fails is reported by raising, not swallowed. Every OTHER path
    through this setting defaults quietly, and that is right for a read -- but
    a toggle the user just pressed that silently did not persist would show ON
    in the menu and be OFF on the next launch, which is worse than an error
    they can see.
    """
    global AUTO_UPDATE
    value = bool(enabled)
    AUTO_UPDATE_FILE.write_text(("on" if value else "off") + "\n",
                                encoding="utf-8")
    AUTO_UPDATE = value
    return value


# --- persistent project context ---------------------------------------------
#
# Whether TMT keeps a TMT_Context/ directory in the project it is working on:
# notes.md, which is how the project works, and progress.md, which is what has
# been done and what remains. The files themselves live in the WORKSPACE, which
# is the one piece of state here that deliberately does not follow the rule the
# rest of this section keeps -- they are notes about the user's project, in the
# user's project, meant to be read, edited and committed by them. The SETTING
# lives here, beside the others, because it is TMT's and applies everywhere.

PROJECT_CONTEXT_FILE = INSTALL_DIR / ".tmt_context"

# On. The whole value of the feature is in the second session, so an opt-in
# default would mean nobody ever reached the session where it paid -- and what
# it costs when nobody wants it is one directory of two readable markdown files
# that a user can delete with no consequence at all.
DEFAULT_PROJECT_CONTEXT = True

PROJECT_CONTEXT = DEFAULT_PROJECT_CONTEXT

# The same two vocabularies the auto-update setting reads, and the same reason:
# the file is one word so it can be read and edited by hand, and it is read
# forgivingly so hand-editing it is not a trap.
_PROJECT_CONTEXT_OFF = ("off", "0", "false", "no", "disabled")
_PROJECT_CONTEXT_ON = ("on", "1", "true", "yes", "enabled")


def read_saved_project_context():
    """Whether the project context is on, from disk, defaulting to on.

    Every failure is the default, which is the rule `read_saved_effort` and
    `read_saved_auto_update` already follow: a missing file is a fresh
    installation, an unreadable one is somebody's permissions, and a file
    edited by hand into nonsense is a typo. None is a reason to stop TMT
    starting, and none is evidence that the user wanted the feature off.
    """
    try:
        stored = PROJECT_CONTEXT_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return DEFAULT_PROJECT_CONTEXT
    if stored in _PROJECT_CONTEXT_OFF:
        return False
    if stored in _PROJECT_CONTEXT_ON:
        return True
    return DEFAULT_PROJECT_CONTEXT


def refresh_project_context():
    """Re-read the stored setting. Called at startup, beside refresh_effort."""
    global PROJECT_CONTEXT
    PROJECT_CONTEXT = read_saved_project_context()
    return PROJECT_CONTEXT


def set_project_context(enabled):
    """Persist the setting and make it live. Returns what was stored.

    Raises on a failed write, exactly as `set_auto_update` does and for the
    same reason: every OTHER path through this setting defaults quietly, which
    is right for a read, but a toggle the user just pressed that silently did
    not persist would show ON in the menu and be OFF on the next launch.

    Turning it OFF stops TMT creating, reading or updating any TMT_Context
    directory. It deletes nothing: files already written belong to the project
    and to whoever wrote them, and a setting is not consent to remove them.
    """
    global PROJECT_CONTEXT
    value = bool(enabled)
    PROJECT_CONTEXT_FILE.write_text(("on" if value else "off") + "\n",
                                    encoding="utf-8")
    PROJECT_CONTEXT = value
    return value


# --- the model reply format -------------------------------------------------
#
# How the model is asked to write its actions: "tags", blocks like
# `/read_file/ ... //read_file/`, or "json", one JSON object per action.
#
# **This is NOT `USE_JSON_MODE`**, which sits further down and is a different
# question entirely. That one is a flag sent to the PROVIDER asking it to
# constrain a reply to valid JSON; this one is the wire format the MODEL is
# taught to write, whatever the provider is asked. Asking a provider to force
# JSON on a model that was told to write tags would fight the setting, so one
# of the two has to give way -- which one is decided where the request is
# built, not here. This section only knows where the choice lives and which
# values are allowed.
#
# What each value means to a prompt and a parser belongs to `agent_protocol`:
# two modules, one rule each, the split `TIP_FILE` and `agent_tips` already
# keep. `PROTOCOLS` is therefore spelled in both places -- this module cannot
# import that one without closing a cycle -- and a test asserts they agree.
#
# Kept in INSTALL_DIR beside the model and the effort level, for the reason
# they are there: it belongs to the installation, not to whichever project
# happens to be open.
PROTOCOL_FILE = INSTALL_DIR / ".tmt_protocol"

# Tags are what a fresh installation speaks. JSON stays offered because it is
# what TMT spoke before this setting existed, and a user whose model does
# better with it should be one keypress from it.
DEFAULT_PROTOCOL = "tags"

# The two values, in the order Settings offers them.
PROTOCOLS = ("tags", "json")

# The live value, re-read by `refresh_protocol` at startup.
PROTOCOL = DEFAULT_PROTOCOL


def protocol_names():
    """The reply formats, in the order they are offered."""
    return list(PROTOCOLS)


def read_saved_protocol():
    """The reply format stored on disk, or the default. Never raises.

    Every failure is the default, which is the rule `read_saved_effort` already
    follows: a missing file is a fresh installation, an unreadable one is
    somebody's permissions, and a file edited by hand into nonsense is a typo.
    None of the three is a reason to stop TMT starting. A file that is not text
    at all raises ValueError rather than OSError when it is decoded, so both
    are caught.
    """
    try:
        stored = PROTOCOL_FILE.read_text(encoding="utf-8").strip().lower()
    except (OSError, ValueError):
        return DEFAULT_PROTOCOL
    return stored if stored in PROTOCOLS else DEFAULT_PROTOCOL


def refresh_protocol():
    """Re-read the stored reply format. Called at startup, beside refresh_effort."""
    global PROTOCOL
    PROTOCOL = read_saved_protocol()
    return PROTOCOL


def set_protocol(name):
    """Persist a reply format and make it live. Returns what was stored.

    Raises ValueError for anything not offered, so a typo cannot become the
    active setting and surface much later as a model being taught a format
    nothing can parse.

    A write that fails is reported by raising, not swallowed, exactly as
    `set_auto_update` does and for the same reason: every OTHER path through
    this setting defaults quietly, which is right for a read -- but a toggle
    the user just pressed that silently did not persist would show one value
    in the menu and be the other on the next launch.
    """
    global PROTOCOL
    name = str(name or "").strip().lower()
    if name not in PROTOCOLS:
        raise ValueError("Reply format is one of %s; got %r."
                         % (", ".join(protocol_names()), name))
    PROTOCOL_FILE.write_text(name + "\n", encoding="utf-8")
    PROTOCOL = name
    return name


# --- the front end ----------------------------------------------------------
#
# Which user interface TMT draws: "python", the hand-written renderer that has
# always been here, or "typescript", an optional front end run by Node
# (`tui/`, started by `agent_tsui`). Both talk to the same agent; this section
# only knows where the choice lives and which values are allowed.
#
# **It is read once, at launch, and never acted on live.** A session cannot
# change its own front end halfway through -- the terminal belongs to exactly
# one of them -- so Settings says "takes effect next start" and the value
# below is what the NEXT process will read. `--ui` and `TMT_UI` override it for
# one run without writing anything, which is the way back to Python when the
# saved choice cannot start.
#
# Every read failure is "python", the rule the reply format follows and for the
# stronger reason: the default is the UI that is always installed, so an
# unreadable file must land somewhere that works.
#
# Kept in INSTALL_DIR beside the other per-installation choices.
UI_FILE = INSTALL_DIR / ".tmt_ui"

DEFAULT_UI = "python"

# The two values, in the order Settings offers them.
UIS = ("python", "typescript")

# The live value, re-read by `refresh_ui`.
UI = DEFAULT_UI


def ui_names():
    """The front ends, in the order they are offered."""
    return list(UIS)


def read_saved_ui():
    """The front end stored on disk, or the default. Never raises.

    The same forgiving read as `read_saved_protocol`: a missing file is a fresh
    installation, an unreadable one is somebody's permissions, a file that is
    not text raises ValueError when decoded, and one edited into nonsense is a
    typo. None of them is a reason to stop TMT starting, and none is a request
    for the TypeScript front end.
    """
    try:
        stored = UI_FILE.read_text(encoding="utf-8").strip().lower()
    except (OSError, ValueError):
        return DEFAULT_UI
    return stored if stored in UIS else DEFAULT_UI


def refresh_ui():
    """Re-read the stored front end. Called at startup, beside refresh_protocol."""
    global UI
    UI = read_saved_ui()
    return UI


def set_ui(name):
    """Persist a front end and make it live. Returns what was stored.

    Raises ValueError for anything not offered, and lets a failed write raise,
    for the reasons `set_protocol` gives: a typo must not become the setting,
    and a toggle that silently did not persist would show one value in
    Settings and be the other on the next launch.
    """
    global UI
    name = str(name or "").strip().lower()
    if name not in UIS:
        raise ValueError("UI is one of %s; got %r."
                         % (", ".join(ui_names()), name))
    UI_FILE.write_text(name + "\n", encoding="utf-8")
    UI = name
    return name


# --- committing each finished turn ------------------------------------------
#
# Off by default: it writes into the user's repository. Read from disk when a
# turn ends, so flipping it in Settings needs no restart.
AUTOCOMMIT_FILE = INSTALL_DIR / ".tmt_autocommit"


def read_saved_autocommit():
    """True when Settings has Auto Commit on. Never raises."""
    try:
        return AUTOCOMMIT_FILE.read_text(encoding="utf-8").strip().lower() == "on"
    except (OSError, ValueError):
        return False


def set_autocommit(on):
    """Persist the setting. A failed write raises."""
    AUTOCOMMIT_FILE.write_text("on\n" if on else "off\n", encoding="utf-8")


# --- clicking to place the caret --------------------------------------------
#
# "on" lets the TypeScript front end move the input caret to where the mouse is
# clicked; "off" leaves the terminal's own text selection alone. It is off by
# default because asking a terminal to report the mouse is exactly what takes
# selecting and copying text away from it -- a cost the user should choose.
#
# Only the TypeScript front end reads it; the Python UI never turns mouse
# reporting on. Stored beside `.tmt_ui` and read the same forgiving way.
MOUSE_FILE = INSTALL_DIR / ".tmt_mouse"

DEFAULT_MOUSE = "off"

# The two values, in the order Settings offers them.
MOUSES = ("off", "on")

# The live value, re-read by `refresh_mouse`.
MOUSE = DEFAULT_MOUSE


def read_saved_mouse():
    """The click-to-place-caret setting stored on disk, or "off". Never raises."""
    try:
        stored = MOUSE_FILE.read_text(encoding="utf-8").strip().lower()
    except (OSError, ValueError):
        return DEFAULT_MOUSE
    return stored if stored in MOUSES else DEFAULT_MOUSE


def refresh_mouse():
    """Re-read the stored setting. Called at startup, beside refresh_ui."""
    global MOUSE
    MOUSE = read_saved_mouse()
    return MOUSE


def set_mouse(name):
    """Persist the setting and make it live. Returns what was stored.

    Raises ValueError for anything but "on" or "off" and lets a failed write
    raise, exactly as `set_ui` does and for the same reasons.
    """
    global MOUSE
    name = str(name or "").strip().lower()
    if name not in MOUSES:
        raise ValueError("Click to place caret is one of %s; got %r."
                         % (", ".join(MOUSES), name))
    MOUSE_FILE.write_text(name + "\n", encoding="utf-8")
    MOUSE = name
    return name


# --- the TypeScript UI's theme ----------------------------------------------
#
# Which look the TypeScript front end draws: "tmt", the signal-rail look and the
# default, or "claude", a look that resembles Claude Code. One word in a
# dotfile, read once at launch by the front end -- never switched live, so
# Settings says "takes effect next start" -- and only the TypeScript front end
# reads it; the Python UI has one look and ignores it. Stored beside `.tmt_ui`
# and read the same forgiving way: a missing, empty, unknown or unreadable
# value is "tmt" and never stops TMT starting.
THEME_FILE = INSTALL_DIR / ".tmt_ui_theme"

DEFAULT_THEME = "tmt"

# The two values, in the order Settings cycles them.
THEMES = ("tmt", "claude")

# The live value, re-read by `refresh_theme`.
THEME = DEFAULT_THEME


def read_saved_theme():
    """The theme stored on disk, or "tmt". Never raises."""
    try:
        stored = THEME_FILE.read_text(encoding="utf-8").strip().lower()
    except (OSError, ValueError):
        return DEFAULT_THEME
    return stored if stored in THEMES else DEFAULT_THEME


def refresh_theme():
    """Re-read the stored setting. Called at startup, beside refresh_mouse."""
    global THEME
    THEME = read_saved_theme()
    return THEME


def set_theme(name):
    """Persist the setting and make it live. Returns what was stored.

    Raises ValueError for anything but "tmt" or "claude" and lets a failed write
    raise, exactly as `set_ui` does and for the same reasons.
    """
    global THEME
    name = str(name or "").strip().lower()
    if name not in THEMES:
        raise ValueError("Theme is one of %s; got %r."
                         % (", ".join(THEMES), name))
    THEME_FILE.write_text(name + "\n", encoding="utf-8")
    THEME = name
    return name


# --- the tip cursor ---------------------------------------------------------
#
# Which tip the session header shows next. One integer, stored beside the
# model and the effort level for the reason all of them are there: it belongs
# to the installation and not to whichever project happens to be open, and a
# user who has read six tips has read them, whichever directory they were
# standing in at the time.
#
# It is state rather than a setting -- nothing offers it in Settings and there
# is nothing here to choose -- which is why there is no default to argue about
# and no vocabulary to read forgivingly. A fresh installation starts at the
# first tip; so does an installation whose cursor file has been deleted,
# corrupted or edited into a word, and none of those is worth telling anybody
# about.
#
# What is stored is read and written here and stepped on in `agent_tips`,
# which owns the rotation. Two modules, one rule each: this one knows where
# the number lives, that one knows what the number means.

TIP_FILE = INSTALL_DIR / ".tmt_tip"


def read_saved_tip_cursor():
    """The stored cursor, or 0. Never raises.

    Every failure is 0, which is the rule `read_saved_effort` already follows,
    reached here for a smaller reason: this is a decoration, and a missing,
    unreadable or hand-mangled file is not evidence of anything except that
    the next header should open the catalogue at the top.
    """
    try:
        stored = TIP_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return 0
    try:
        return int(stored)
    except ValueError:
        return 0


def set_tip_cursor(position):
    """Store the cursor. Returns what was stored, or None when it was not.

    **This is the one piece of state here that does NOT raise on a failed
    write**, and the difference from `set_auto_update` is the difference
    between a switch and a rotation. A toggle the user just pressed that
    silently did not persist would show ON in the menu and be OFF next launch,
    which is worth an error they can see; a cursor that did not persist shows
    the same tip twice. Nothing about a tip is worth an exception raised in
    the middle of drawing the session header.
    """
    try:
        value = int(position)
    except (TypeError, ValueError):
        return None
    try:
        TIP_FILE.write_text(str(value) + "\n", encoding="utf-8")
    except OSError:
        return None
    return value


# Where the before-pictures live: one snapshot per turn that changed anything,
# so `/undo` has something to put back. In INSTALL_DIR beside `.tmt_index/` and
# `.tmt_memory/`, and for their reason exactly -- nothing of TMT's goes in the
# workspace, a cache keyed by an absolute path is worthless to anybody else,
# and when TMT is run ON TMT the install and the workspace are the same
# directory, so a store that followed the workspace would be committed.
#
# Named here rather than in `agent_checkpoint` so it sits with the rest of the
# per-install state and so the test that none of it follows the workspace can
# name it. What the DIRECTORY is belongs here; what is IN it belongs there.
CHECKPOINT_DIR = INSTALL_DIR / ".tmt_checkpoints"


def effort_names():
    """The levels, in the order they escalate rather than alphabetically."""
    return sorted(EFFORT_LEVELS,
                  key=lambda name: (EFFORT_LEVELS[name]["rounds"],
                                    EFFORT_LEVELS[name]["max_tokens"]))


def effort_settings(level=None):
    """What an effort level actually changes, read at request time."""
    return dict(EFFORT_LEVELS[(level or EFFORT) if (level or EFFORT) in EFFORT_LEVELS
                              else DEFAULT_EFFORT])


def max_tokens_for_effort(level=None):
    return effort_settings(level)["max_tokens"]


def rounds_for_effort(level=None):
    return effort_settings(level)["rounds"]


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# The app's own name. It is sent to OpenRouter as X-Title, so it is what
# requests are attributed to there as well as what TMT calls itself.
APP_TITLE = "TMT"
APP_URL = "http://localhost"
# Ask the provider to constrain the reply to a syntactically valid JSON
# object: no prose, no markdown fences, no stray text around it. This is a
# grammar constraint only -- our action schema is enforced by the system
# prompt and validate_action. Models that reject response_format fall back
# automatically (see JSON_MODE_REJECTIONS in agent_model).
# This is the PROVIDER-side response_format flag. PROTOCOL (above) is the wire
# format the model is taught to write; they are different questions, and a
# later step gates one on the other.
USE_JSON_MODE = True
_json_mode_ok = USE_JSON_MODE
# Live relay: stream model output as it is generated. Requires the real
# requests package (the urllib fallback shim above cannot stream responses).
STREAM_ENABLED = HAS_REQUESTS and os.environ.get("TMT_STREAM", "1").lower() not in {"0", "false", "no", "off"}
FORCE_IPV4 = True
VERIFY_SSL = True

def _new_session():
    class _IPv4Adapter(requests.adapters.HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            kwargs["source_address"] = ("0.0.0.0", 0)
            return super().init_poolmanager(*args, **kwargs)

    session = requests.Session()
    if FORCE_IPV4:
        session.mount("https://", _IPv4Adapter())
    if not VERIFY_SSL:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return session


_session = _Lazy(_new_session)

# A workspace can be a real project rather than a scratch folder, so every
# reader of it needs a ceiling. Without one, a large tree either floods the
# model's context or spends seconds being walked on every turn.
SNAPSHOT_MAX_FILES = 60          # files inlined into the prompt
SNAPSHOT_MAX_BYTES = 40000       # total inlined characters
SNAPSHOT_MAX_FILE_BYTES = 8000   # per-file ceiling, as before
WORKSPACE_MAX_SCAN = 20000       # directory entries examined before giving up
LIST_FILES_MAX = 400             # paths returned by list_files

MUTATING_ACTIONS = {
    "write_file", "append_file", "write_files", "patch_file", "delete_file",
    "rename_file", "replace_lines", "copy_file", "delete_folder",
    # Only when it is actually applied, but the set is consulted by action
    # name alone and a preview that needlessly invalidates the cached prompt
    # costs one rebuild, while an applied replacement that did not would leave
    # the model reasoning about files it had itself just rewritten.
    "replace_across",
    # For `replace_across`'s reason exactly, and more so. The set is consulted
    # by action NAME, and most of what `bash` is used for writes: `make`, a
    # build, a formatter, `> file`, a script the model just wrote. TMT cannot
    # tell those from `ls` by the name alone, and `TMT.note_work` reads this
    # set to make a passed review and a passed verification STALE -- so
    # leaving it out means a command that rewrote the tree leaves a review
    # standing that approved the tree before it.
    #
    # The cost is the same cost the preview above accepts: an `ls` re-gates an
    # answer it did not need to re-gate, and rebuilds a prompt cache it did
    # not need to rebuild. That is a wasted round; the other way round is a
    # review whose subject moved underneath it, which is the thing the gate
    # exists to prevent. `run_file` was left out of this set and its whole
    # blast radius was one file with one known runner; `bash` is not that.
    "bash",
}

REQUIRED_KEYS = {
    "write_file": ["path", "content"], "append_file": ["path", "content"],
    "write_files": ["files"], "patch_file": ["path", "search", "replace"],
    "delete_file": ["path"], "read_file": ["path"], "rename_file": ["path"],
    "create_folder": ["path"],
    "open_app": ["app"], "list_files": [],
    "read_lines": ["path"], "replace_lines": ["path", "start", "end", "content"],
    "copy_file": ["path"],
    "delete_folder": ["path"],
    # The one way a model runs anything. It replaced `run_file` and
    # `run_python`, which ran ONE FILE by its extension from a fixed table --
    # the wrong shape for almost everything a coding agent actually has to do,
    # and the reason a model that wanted to run a build had nowhere to go.
    #
    # NO REQUIRED KEYS, and that is the `plan` precedent rather than an
    # omission. Which keys an operation needs depends on which operation it is:
    # `run` and `start` need a `command`, and `status`, `logs` and `stop` need
    # an `id` instead. Requiring `command` here would refuse three of the five
    # outright, and requiring `operation` would refuse the commonest shape there
    # is -- `{"action":"bash","command":"pytest"}`, where the operation is the
    # default. So REQUIRED_KEYS answers the one question it can answer for
    # every operation at once (nothing is universally required) and
    # `agent_bash` names the missing key for the operation actually asked for.
    #
    # Deliberately NOT in MUTATING_ACTIONS, exactly as `run_file` was not. A
    # command CAN write -- a build writes, a test run writes caches -- but that
    # set is also what `TMT.note_work` reads to make a passed review and a
    # passed verification stale, so putting `bash` in it would re-gate the final
    # answer on every `ls` and every `git log`. What a command did to the
    # workspace is visible in its own output, which the model has just read.
    #
    # Registered here and dispatched in agent_actions; refused outright to every
    # background agent by `agent_worker.WORKER_FORBIDDEN`, and absent from
    # `agent_delegation.READ_ONLY_ACTIONS` -- a read-only worker running a build
    # is not read-only, and a worker cannot be asked to approve anything.
    "bash": [],
    # The one action whose result is not only text. It reads an image file
    # from the workspace and attaches it to the message the model is answered
    # with, so the model LOOKS at a screenshot, a mockup or a diagram instead
    # of being told a file exists that it cannot open.
    #
    # `path` is required and is the whole of it. There is deliberately no key
    # that names a format, a size or a scale: the format is read off the
    # file's own first bytes (an extension is the model's claim, the magic
    # number is the file's), the size is refused rather than resized because
    # resizing needs a decoder and TMT takes no dependencies, and there is
    # nothing to scale.
    #
    # NOT in MUTATING_ACTIONS: it reads one file and changes nothing, so a
    # passed review and a passed verification both survive it, exactly as
    # `read_file` leaves them standing.
    #
    # Dispatched in agent_actions. Available to the main agent and to a
    # delegated worker -- a worker sent to fix a layout is exactly the agent
    # that needs to see it -- and refused to the note agent and the reviewer,
    # which is the split `web_search` already has and for the same reason:
    # neither of those two jobs is looking at pictures.
    "view_image": ["path"],
    # Reading a document that is not text: PDF, Word, PowerPoint, Excel,
    # OpenDocument, EPUB, HTML, CSV, JSON, XML, RTF and ZIP, converted to
    # Markdown. `read_file` is a UTF-8 read, so every one of those was a file
    # TMT could not open -- which is wrong about a specification, a datasheet
    # or an exported report, and those are frequently what the task is about.
    #
    # `path` is the only required key. `pages` is optional and means something
    # for a PDF and for slides alone; on anything else it is REFUSED rather
    # than ignored, because a key that is quietly dropped is a request the
    # model believes was honoured.
    #
    # NOT in MUTATING_ACTIONS: it reads one file and changes nothing, exactly
    # as `read_file` and `view_image` leave a passed review standing.
    #
    # Dispatched in agent_actions, and unlike `view_image` it is available to
    # EVERY agent -- the main one, a worker, the note agent and the reviewer.
    # It is a read of one workspace file that answers with text, which is what
    # all four already do with `read_file`; what holds the other two out of
    # `view_image` is that an image is not text and changes the shape of the
    # request, and out of `web_search` that it reaches the network. Neither
    # applies here, so it is taught in ACTION_REFERENCE with the other reads.
    "read_document": ["path"],
    # A question with numbered options, answered by one keystroke, whose
    # result goes back to the model like any other action's -- so the turn
    # carries straight on with the answer instead of ending to ask for it.
    #
    # Both keys are required, and that is the difference from `bash` above: a
    # question with no options is not a question, and options with no question
    # are a list nobody can read. There is no shape here where one of them is
    # optional, so REQUIRED_KEYS can answer for both.
    #
    # Dispatched in agent_actions and refused to every background agent by
    # `agent_worker.WORKER_NEEDS_TERMINAL` -- a worker has no terminal to be
    # asked at, which is the same reason the two delete verbs are in that set
    # rather than in the flat forbidden one. NOT in MUTATING_ACTIONS: it reads
    # a keystroke and changes nothing.
    "ask_user": ["question", "options"],
    # The two verbs that talk to the user, and the whole of the difference
    # between them is in their names. Both take one key and both send its text
    # to the screen; only one of them ends anything.
    #
    # `send_message` says something and the turn goes on -- a progress note, a
    # finding, a warning, anything the user should read while the work
    # continues. It CANNOT end a task, whatever else rides along on it, and
    # that is enforced in the loop rather than asked for in the prompt.
    #
    # `end_conversation` is the answer and the ending, and it is the only verb
    # that ends one. It is what the completion gates hold: a plan with
    # outstanding steps, a review that has not passed and a verification that
    # has not run all refuse it and hand the model back a sentence saying so.
    #
    # They were `announce` and `respond`, and `respond` carried a `final` flag
    # that made it mean either. A flag on the action that ends the task fails
    # silently in the worst direction when it is forgotten -- "I'll read the
    # parser first" ending the turn with the parser unread -- so the two
    # meanings are two verbs now and neither can be written as the other.
    # `agent_actions.canonical_action` still understands the old names.
    "send_message": ["message"],
    "end_conversation": ["message"],
    "git_status": [], "git_identity": [], "git_diff": [],
    "git_commit": ["message"], "git_push": [],
    # Understanding a repository before editing it. Each of these is the
    # narrowest tool for one question, which is what the prompt tells the
    # model to choose on: the shape of the project, an exact string, a
    # definition, a relationship, what to re-run, what was learned before.
    # The task's own plan. One verb with an "operation", rather than six
    # verbs, because every one of them acts on the same single object and a
    # model choosing between `plan_create` and `plan_update` would be choosing
    # between two spellings of the same thing.
    #
    # Registered here and dispatched in agent_actions, but documented ONLY in
    # agent_prompt.PLAN_REFERENCE, which get_system_prompt includes and the two
    # background prompts do not -- the plan is the main agent's contract with
    # the user, and a worker has no user to make one with. agent_worker
    # refuses it outright as well, so the isolation is code and not wording.
    "plan": ["operation"],
    # The independent review of this task's work. No required keys: a review
    # is of everything that changed, and the optional "scope" only narrows it.
    # Asking for one is all there is to ask -- there is deliberately no key
    # that carries a verdict, because a verdict the model could write is a
    # verdict the model could write for itself.
    #
    # Registered here and dispatched in agent_actions, documented ONLY in
    # agent_prompt.REVIEW_REFERENCE, and refused outright by agent_worker:
    # the same two-sided isolation `plan` has, and for a sharper reason. A
    # review is the independent check on the main agent's work, so an agent
    # that could review its own diff would be exactly the thing this feature
    # exists to replace.
    "review": [],
    # The reviewbot's readout: the checklist it declares before it starts and
    # ticks off as it goes. One verb with an "operation" for the reason `plan`
    # has one -- every operation acts on the same single object, and a model
    # choosing between `agenda_create` and `agenda_update` would be choosing
    # between two spellings of one thing.
    #
    # Registered here so `validate_action` knows it exists, documented ONLY in
    # agent_subprompts.REVIEW_AGENDA_REFERENCE, and APPLIED only inside
    # `agent_worker`'s loop -- which is where the reviewer's own record is.
    # `execute_action` answers it with a sentence saying so, because the main
    # agent has no agenda to write to and a silent "Unknown action" would send
    # a model looking for a spelling mistake.
    "review_agenda": ["operation"],
    # The two network tools. Research, not browsing: `web_search` asks a
    # search backend about an error message or an API, and `web_fetch` reads
    # one page of documentation as text. Both are READ-ONLY and neither is in
    # MUTATING_ACTIONS -- they change nothing in the workspace, so a search
    # must not make a passed review or a passed verification stale, and must
    # not throw away the cached system prompt.
    #
    # `query` and `url` are required because, unlike `bash` and `plan`, there
    # is exactly one operation each and it is meaningless without its subject.
    # Everything else ("max_results", "recency", "timeout") only narrows.
    #
    # Registered here and dispatched in agent_actions through `_run_tool`, so
    # an install whose frozen module list predates agent_web says so in a
    # sentence rather than raising. Permitted to delegated workers -- both are
    # in agent_delegation.READ_ONLY_ACTIONS -- and absent from
    # agent_worker.NOTE_ACTIONS and REVIEW_ACTIONS, so the note agent and the
    # reviewer cannot reach the network: one answers a question about THIS
    # workspace and the other judges a diff, and neither job is research.
    "web_search": ["query"],
    "web_fetch": ["url"],
    # Several calls in one action: a list of ordinary action objects, run in
    # order, every result handed back under a numbered header. An entry with
    # "for_each" is a template run once per file the pattern matches. Only
    # the list is required; "limit" widens the ceiling on how many calls.
    #
    # Deliberately NOT in MUTATING_ACTIONS, and the reason is the opposite of
    # `bash`'s: that set is read by verb NAME, and `bash` went in because
    # nothing can tell `make` from `ls` by the name alone. Here the inner
    # verbs are known -- `agent_multi` records which calls ran -- so
    # `TMT.mutated` asks it, and a multi_tool of reads leaves a passed review
    # standing while one carrying a write makes it stale exactly as the write
    # would have on its own.
    #
    # Registered here and dispatched in agent_actions through `_run_tool`.
    # Available to every kind of agent: it is in every whitelist, and the
    # calls INSIDE it are checked against that agent's whitelist one by one
    # before any of them runs, in agent_worker. A worker is refused a write
    # inside a multi_tool by the same sentence that refuses it outside one.
    "multi_tool": ["calls"],
    # The evidence half of the completion gate. No required keys, for the
    # reason `review` has none: a verification is of whatever changed, and the
    # optional keys ("scope", "paths", "level", "full", "timeout") only narrow
    # or widen it. There is deliberately NO key that carries a status --
    # nothing a model can write moves verification state, because the only
    # thing that moves it is a process exiting zero.
    #
    # Registered here and dispatched in agent_actions, documented ONLY in
    # agent_prompt.VERIFY_REFERENCE, and refused outright by agent_worker: the
    # same two-sided isolation `plan` and `review` have. A worker that could
    # verify would be producing the evidence for its own work.
    "verify": [],
    # The project's own persistent memory: TMT_Context/notes.md, which is how
    # this project works, and TMT_Context/progress.md, which is what has been
    # done and what remains. One verb with an "operation" for the reason `plan`
    # has one -- every operation acts on the same pair of files, and a model
    # choosing between `context_note` and `context_progress` would be choosing
    # between two spellings of one thing.
    #
    # NOT a capability. `plan`, `review` and `verify` are authorised per prompt
    # by the user's own words because each of them spends real money or real
    # minutes; this writes two markdown files. It is governed by a SETTING
    # instead -- agent_config.PROJECT_CONTEXT, default on -- which is the right
    # shape for something that should be on all the time and off for the whole
    # of a session when it is off at all.
    #
    # Registered here and dispatched in agent_actions, documented in
    # agent_prompt.CONTEXT_REFERENCE, and refused to background agents by
    # agent_worker: a worker recording a decision the main agent had not
    # reached would be writing the project's memory from inside a subtask.
    "project_context": ["operation"],
    # The two search verbs, and the whole of the difference between them is in
    # what they look at: `glob` finds FILES BY PATH, `grep` finds TEXT INSIDE
    # FILES. They replaced `search_files` and `find_text`, which split the same
    # job along the wrong seam -- both searched contents, one loosely and one
    # exactly, so a model had to choose between two spellings of one question
    # and nothing at all answered "which files are there?".
    #
    # Only the needle is required. Everything that narrows the search -- a
    # path, a glob, a kind, a limit, case sensitivity, context lines -- is
    # optional, because a search with nothing to look for is the only one that
    # cannot be run at all.
    #
    # `agent_actions.canonical_action` still understands the two old names, and
    # nothing teaches them.
    "grep": ["query"], "glob": ["pattern"],
    "tree": [], "find_symbol": ["name"],
    "replace_across": ["search", "replace"], "code_map": ["target"],
    "related_tests": [], "remember": ["note"], "recall": [],
    # Delegating work to background agents. Only the main agent is taught
    # these -- they are documented in agent_prompt.ORCHESTRATION_REFERENCE,
    # which get_system_prompt includes and the two background prompts do not.
    # A background agent's action context carries no manager, so each of them
    # reports itself unavailable there rather than letting a worker spawn
    # workers of its own.
    # `spawn_agent` still needs only a task, which is what keeps every
    # delegation written before contracts existed valid: "constraints" is
    # optional, and an omitted one is the unconstrained delegation a worker
    # has always been. Its shape is validated by `agent_delegation.parse`
    # rather than here, because REQUIRED_KEYS answers "is this key present"
    # and a contract needs "is this key's object well formed" -- which comes
    # back as a sentence the model can correct, before any worker is
    # registered.
    "spawn_agent": ["task"], "agent_status": [], "agent_result": ["id"],
    "wait_for_agent": ["id"], "wait_for_agents": [], "kill_agent": ["id"],
    # The verb a background agent ends on, and the one place the isolation is
    # deliberately asymmetric: it is registered here, so validate_action knows
    # it exists and the dispatcher has somewhere to send it, but it is
    # documented ONLY in agent_subprompts. The main agent's prompt never
    # mentions it, and the main loop's terminal check is
    # `action == "end_conversation"` -- which this is not -- so a main model
    # that somehow emitted one gets an ordinary action result and the turn
    # carries on rather than ending on a worker's private report.
    "internal_response": ["response"],
}
