"""Workspace-safe file operations exposed by the agent."""

import ast
import os
import re
import shutil
import threading
from pathlib import Path

import agent_config
from agent_config import LIST_FILES_MAX, WORKSPACE_MAX_SCAN

# One lock for every write this module performs, so that a single write is
# atomic however many threads are working at once. Background workers run the
# same primitives the main agent does, and several of them are read-modify-
# write -- patch_file and replace_lines read a file, work out the new text and
# write it back, and two workers interleaving there produce a file in which
# one of the two edits has silently vanished.
#
# It is deliberately ONE lock rather than one per path. A lock manager keyed by
# file is a transaction system in miniature, and it buys nothing here: writes
# are short, and the case it would speed up -- many workers writing many
# different files at the same instant -- is not a case that happens. What the
# system needs instead is to be told afterwards that two workers wrote the same
# file, and the manager records the paths for that.
#
# RLock, not Lock, because write_files calls write_file for each entry and
# would otherwise deadlock against itself on the second one.
#
# It guards writes only. It is NOT a substitute for safe_path, which still
# refuses an escape from the workspace for every caller, and it makes no claim
# about a file being unchanged between two separate actions.
WRITE_LOCK = threading.RLock()

# Directories that are machinery rather than work. Pruned during the walk, not
# filtered afterwards, so a node_modules or a .git is never descended into at
# all -- that descent is the whole cost on a real project.
WORKSPACE_SKIP = {
    ".git", ".hg", ".svn", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".venv", "venv", "env", "node_modules", ".idea",
    ".vscode", ".gradle", "target", "dist", "build", ".next", ".cache",
    ".terraform", "vendor", ".DS_Store", ".eggs",
}


def workspace():
    """The workspace root, read at call time.

    Startup resolves it and the tests move it, so binding it at import would
    freeze whichever value happened to exist when this module first loaded.
    """
    return agent_config.ROOT_DIR


def _ignored_dirs(root):
    """(anywhere, rooted): the folders `root/.gitignore` names, to be pruned too.

    shortcut: plain names and paths from the root file only -- no wildcards, `!`
    or nested .gitignore. Ask git when a project needs those.
    """
    anywhere, rooted = set(), set()
    try:
        lines = (root / ".gitignore").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return anywhere, rooted
    for line in lines:
        line = line.strip()
        if not line or line[0] in "#!" or any(c in line for c in "*?["):
            continue
        name = line.rstrip("/")
        (rooted if "/" in name else anywhere).add(name.lstrip("/"))
    return anywhere, rooted


def iter_workspace_entries(root=None, limit=WORKSPACE_MAX_SCAN, include_dirs=False):
    """Yield (relative, absolute) for workspace entries, pruning machinery.

    The one walk in TMT. `iter_workspace_files` is this with the directories
    left out and `glob` is this with them in, because two traversals would be
    two sets of pruning rules, two scan ceilings and two answers to what counts
    as machinery -- and only one of the two would be updated the day any of
    those changes.

    Paths come back relative to `root`, which is the workspace unless a caller
    narrowed it. Returns early once `limit` entries have been examined; the
    caller is told by comparing what it received against the limit, because a
    truncated view that claims to be complete is worse than no view.

    A directory counts against the budget only when it is being yielded, so
    the files-only walk examines exactly what it always did.
    """
    root = Path(root or workspace())
    scanned = 0
    anywhere, rooted = _ignored_dirs(root)
    anywhere |= WORKSPACE_SKIP
    for current, dirnames, filenames in os.walk(root):
        # Pruned in place, before anything below is yielded, so a node_modules
        # or a .git is never descended into and never named.
        under = os.path.relpath(current, root).replace("\\", "/")
        under = "" if under == "." else under + "/"
        dirnames[:] = sorted(d for d in dirnames
                             if d not in anywhere and under + d not in rooted)
        names = list(dirnames) if include_dirs else []
        names += sorted(filenames)
        for name in names:
            scanned += 1
            if scanned > limit:
                return
            path = Path(current) / name
            try:
                yield path.relative_to(root), path
            except ValueError:
                continue


def iter_workspace_files(root=None, limit=WORKSPACE_MAX_SCAN):
    """Yield (relative, absolute) for workspace files, pruning machinery.

    The walk itself is `iter_workspace_entries`. This is kept as its own name
    and its own signature because the prompt's workspace snapshot goes through
    it on every request TMT makes, and a change here is a change to every one
    of them.
    """
    return iter_workspace_entries(root, limit)

def safe_path(user_path):
    root = workspace()
    target = (root / user_path).resolve()
    if root != target and root not in target.parents:
        raise ValueError(f"Blocked unsafe path: {user_path}")
    return target


def within_workspace(p):
    """True when p really lives inside the workspace once symlinks are resolved.

    The containment test `safe_path` makes, with the refusal taken off: the
    same question, answered as a bool. `safe_path` is for a path a caller NAMED
    and must be refused; this is for an entry a walk arrived at, where the
    honest answer is to leave it out. A directory symlink pointing out of the
    tree is the case it exists for -- os.walk does not follow one, but a file
    symlink is read where it points, and neither a search result nor a glob row
    may ever name something outside the workspace.

    It never raises. An OSError from resolve() -- a broken link, a path too
    long, a parent that cannot be read -- reads as False, which is the safe
    direction: an entry that cannot be shown to be inside is treated as
    outside.
    """
    try:
        target = Path(p).resolve()
    except (OSError, ValueError, TypeError):
        return False
    root = workspace()
    return root == target or root in target.parents

def _decode_content(content):
    return content.replace("\\n", "\n").replace("\\t", "\t")

def write_file(path, content):
    # The whole body is inside the lock, not just the write call: the
    # existence check below is read back out in the answer, and a concurrent
    # writer between the check and the write would make that answer wrong.
    with WRITE_LOCK:
        p = safe_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        content = _decode_content(content)
        if p.suffix == ".py":
            try:
                ast.parse(content)
            except SyntaxError as error:
                return f"SyntaxError in generated code: {error}. File NOT written. Please fix."
        # Asked before the write, because afterwards there is no way to tell.
        # The two cases are genuinely different facts and the interface reports
        # them differently: a file that did not exist gained every line it now
        # has and lost none, and both halves of that are known. A file that did
        # exist lost a number of lines nobody can count any more, so only what
        # was written is ever claimed for it.
        existed = p.exists()
        p.write_text(content, encoding="utf-8")
        return f"Wrote file: {path}" if existed else f"Created file: {path}"

def append_file(path, content):
    # Read-modify-write, so the read and the write have to be one step. Two
    # appends interleaving here would each read the same original text and the
    # second would write over the first's addition.
    with WRITE_LOCK:
        p = safe_path(path)
        if not p.exists():
            return f"File not found: {path}"
        existing = p.read_text(encoding="utf-8")
        separator = "\n" if existing and not existing.endswith("\n") else ""
        p.write_text(existing + separator + _decode_content(content), encoding="utf-8")
        return f"Appended to: {path}"

def write_files(files):
    if not isinstance(files, list):
        return "Error: 'files' must be a list of {path, content} objects"
    # Held across the whole batch so a multi-file write lands as one set rather
    # than as several that another worker can be interleaved between. This is
    # the re-entrant case WRITE_LOCK is an RLock for: write_file takes it again
    # on every entry.
    with WRITE_LOCK:
        results = []
        for entry in files:
            path = entry.get("path", "")
            if path:
                results.append(write_file(path, entry.get("content", "")))
            else:
                results.append("Skipped entry with no path")
        return "\n".join(results)

def patch_file(path, search_text, replace_text):
    # Read-modify-write again, and the one where a race is least visible: the
    # search text is found in a version of the file that a concurrent write
    # may already have replaced, and the patch then rewrites the whole file
    # from that stale copy.
    with WRITE_LOCK:
        p = safe_path(path)
        if not p.exists():
            return f"File not found: {path}"
        content = p.read_text(encoding="utf-8")
        search_text, replace_text = _decode_content(search_text), _decode_content(replace_text)
        if search_text not in content:
            return f"Search text not found in {path}"
        new_content = content.replace(search_text, replace_text, 1)
        if p.suffix == ".py":
            try:
                ast.parse(new_content)
            except SyntaxError as error:
                return f"SyntaxError introduced by patch: {error}. Patch aborted."
        p.write_text(new_content, encoding="utf-8")
        return f"Patched file: {path}"

def _confirmed(question, confirm):
    """Whether the user agreed to `question`, through `confirm` or the console.

    `confirm(question) -> bool` is the session's own way of asking -- it
    writes the question inside the live region and reads the answer with the
    type-ahead reader stopped -- and it is what the dispatcher hands every
    deletion. The bare `input()` is kept for a caller with no session: a test,
    a script, a direct call. It used to be the only path, and in a running
    session it printed the question PAST the live region, where the next
    repaint drew over it and left one stray box top in the scrollback per
    question -- nine of them for nine deletions in one multi_tool -- while
    the type-ahead reader on its own thread competed with it for stdin.
    """
    if confirm is not None:
        return bool(confirm(question))
    return input(f"{question} (y/N): ").strip().lower() == "y"


def delete_file(path, confirm=None):
    p = safe_path(path)
    if not p.exists():
        return f"File not found: {path}"
    if p.is_dir():
        return f"Refusing to delete directory: {path}"
    if not _confirmed(f"Delete {path}?", confirm):
        return "Delete cancelled"
    # The lock is taken for the removal and deliberately not for the
    # confirmation above. A lock held across a read of stdin is a lock held
    # until a human answers it, and every other write in the process would
    # queue behind that prompt.
    with WRITE_LOCK:
        p.unlink()
        return f"Deleted file: {path}"

def _unreadable_document(head, path):
    """The words for a document this cannot read, or "" for anything else.

    Guarded and lazy for `_run_tool`'s reason: an editable install freezes its
    module list, so `agent_documents` can be absent from a `tmtcode` that has
    the source for it -- and a missing module must cost a better error
    message, never the read itself.
    """
    try:
        import agent_documents
        return agent_documents.unreadable_as_text(head, str(path))
    except Exception:
        return ""


def _example_action(obj):
    """An action written in the reply format in force, or None.

    Read when the sentence is BUILT, never at import: the reply format is a
    setting the user can change between two turns, and a hint that taught the
    other shape would be teaching the model to leave the one it was asked to
    use. Lazy for `_unreadable_document`'s reason. Only TAGS goes through
    `agent_protocol`; JSON hints below are written by hand, exactly as they
    always were, so what a model has been told under JSON does not move.
    """
    if agent_config.PROTOCOL != "tags":
        return None
    try:
        import agent_protocol
        return agent_protocol.example(obj, "tags")
    except Exception:
        return None


def _flag_hint(name):
    """One flag set to true, as the model should write it: `"apply": true`
    under JSON, `/apply/ true //apply/` under tags. A key on its own, because
    the rest of the action is whatever the model already wrote."""
    if agent_config.PROTOCOL == "tags":
        return f"/{name}/ true //{name}/"
    return f'"{name}": true'


def _path_action(action, path):
    """`action` reading `path`, as the model should write it back to us."""
    return (_example_action({"action": action, "path": path})
            or f'{{"action":"{action}","path":"{path}"}}')


def read_file(path):
    """The whole of a text file, or a sentence saying why it is not text.

    A binary file used to be a UnicodeDecodeError raised out of here, which
    the session loop caught and handed back as "the action failed to run" --
    true, unhelpful, and wrong about whose mistake it was. It is now answered
    in words, and for an image the words name the verb that CAN open it:
    `view_image` attaches the picture to the model's next message, which is
    the thing a model reaching for `read_file` on a screenshot actually wants.
    """
    p = safe_path(path)
    if not p.exists():
        return f"File not found: {path}"
    try:
        with p.open("rb") as handle:
            head = handle.read(BINARY_SNIFF_BYTES)
    except OSError as error:
        return f"{path} could not be read: {error}"
    # The image question is asked FIRST and independently of the NUL sniff.
    # `_looks_binary` is a heuristic -- a NUL near the front -- and a small
    # image need not have one in its first bytes, which would send a PNG down
    # the text path and raise the decode error this exists to answer.
    # `agent_images.kind` reads a signature, which is a fact rather than a
    # guess, so it is the better question and it goes first.
    try:
        import agent_images
        media = agent_images.kind(head)
    except Exception:
        media = ""
    if media:
        return (f"{path} is a {media.split('/')[-1].upper()} image, not text. "
                f"Use view_image to look at it: "
                f'{_path_action("view_image", path)}')
    # And the same question again for a document. Asked before the NUL sniff
    # for the reason the image question is: `sniff` reads a signature, which
    # is a fact, and `_looks_binary` is a heuristic. It is asked SECOND
    # because an image is the commoner case and because `agent_documents`
    # answers "" for an image rather than claiming it.
    document = _unreadable_document(head, path)
    if document:
        return (f"{path} is {document}, not text. Use read_document to read "
                f"it -- it converts the file to Markdown: "
                f'{_path_action("read_document", path)}')
    if _looks_binary(head):
        return (f"{path} is a binary file, not text. read_file only reads "
                f"text. If it is an image use view_image, and if it is a "
                f"document use read_document; otherwise there is nothing "
                f"here to read.")
    return p.read_text(encoding="utf-8")

def list_files():
    """Every file in the workspace, up to a fixed ceiling.

    Capped independently of the prompt snapshot: this is the action a model
    reaches for when it wants a complete picture, so it must say plainly when
    the picture it is handing back is not complete.
    """
    names = [str(relative) for relative, _ in iter_workspace_files()]
    if not names:
        return "(empty workspace)"
    shown = names[:LIST_FILES_MAX]
    if len(names) <= LIST_FILES_MAX:
        return "\n".join(shown)
    return "\n".join(shown) + (
        f"\n... truncated: {len(shown)} of {len(names)}+ files shown. "
        "Use glob, or list a subfolder, to see the rest."
    )

def create_folder(path):
    p = safe_path(path)
    if p.exists():
        return f"Already exists: {path}"
    p.mkdir(parents=True, exist_ok=True)
    return f"Created folder: {path}"

def read_lines(path, start=1, end=None):
    p = safe_path(path)
    if not p.exists():
        return f"File not found: {path}"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    try:
        start = max(1, int(start))
        end = len(lines) if end in (None, "") else min(len(lines), int(end))
    except (TypeError, ValueError):
        return "start and end must be whole numbers"
    if start > len(lines):
        return f"{path} has only {len(lines)} lines"
    return "\n".join(f"{i:>5} | {lines[i - 1]}" for i in range(start, end + 1))

def replace_lines(path, start, end, content):
    # The line numbers are only meaningful against the version of the file
    # that was read, so the read and the write have to be one step. A write
    # landing in between would move every line the range names.
    with WRITE_LOCK:
        p = safe_path(path)
        if not p.exists():
            return f"File not found: {path}"
        lines = p.read_text(encoding="utf-8").splitlines()
        try:
            start, end = int(start), int(end)
        except (TypeError, ValueError):
            return "start and end must be whole numbers"
        if start < 1 or start > end or end > len(lines):
            return f"Invalid range {start}-{end}; {path} has {len(lines)} lines"
        new_content = "\n".join(lines[:start - 1] + _decode_content(content).splitlines() + lines[end:]) + "\n"
        if p.suffix == ".py":
            try:
                ast.parse(new_content)
            except SyntaxError as error:
                return f"SyntaxError introduced by replace_lines: {error}. Aborted."
        p.write_text(new_content, encoding="utf-8")
        return f"Replaced lines {start}-{end} in {path}"

# --- bulk replace, and the pieces the search tools are built from ------------
#
# `replace_across` is here, and so are the small helpers it shares with
# `agent_grep` and `agent_glob`: the walk's target selection, the binary sniff,
# the newline flattening, the glob compiler, the counted noun and the POSIX
# path. They live here because this is the module that owns the workspace, and
# because a second copy of any of them would be a second answer to a question
# that has to have one -- what counts as binary, what `**` means, which files a
# `glob` selects. The public names for them are a block further down.

REPLACE_LIST_MAX = 200          # per-file rows listed; the counts stay whole
BINARY_SNIFF_BYTES = 4096       # how much of a file is examined for a NUL


def _looks_binary(data):
    """A NUL byte near the front, which is what actually separates the two.

    Cheap and good enough: a .png or a .pyc rendered into a search result is
    unreadable noise, and one handed to a bulk replace is a corrupted file.
    """
    return b"\x00" in data[:BINARY_SNIFF_BYTES]


def _to_lf(text):
    """Newlines flattened so a multi-line needle can be matched at all.

    A block copied out of a CRLF file and pasted into a query arrives with the
    carriage returns still in it, or with them already gone; either way the
    match has to happen. Nothing is written from this form -- replace_across
    re-expresses its needle in the file's own endings before touching it.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _glob_to_regex(pattern):
    """A path glob compiled once, with `**` meaning what people expect.

    fnmatch cannot do this: its `*` crosses directory separators, so
    `src/*.py` would quietly match `src/deep/nested/thing.py`. Here `*` stops
    at a separator and `**/` is the "any depth, including none" segment, so
    `src/**/*.py` covers `src/a.py` as well as `src/deep/a.py`.
    """
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _glob_filter(pattern):
    """A predicate over workspace-relative paths, or one that lets all through."""
    if not pattern:
        return lambda relative: True
    matcher = _glob_to_regex(str(pattern).replace("\\", "/"))
    # A pattern with no separator in it is meant as "anywhere", not "in the
    # workspace root only" -- `*.py` from a model means every Python file.
    anywhere = "/" not in str(pattern).replace("\\", "/")

    def keep(relative):
        text = str(relative).replace("\\", "/")
        if matcher.match(text):
            return True
        return anywhere and bool(matcher.match(text.rsplit("/", 1)[-1]))
    return keep


def search_targets(path, glob):
    """(files, hit_the_scan_ceiling) as (relative, absolute) pairs.

    safe_path's ValueError is allowed straight out: a caller that asked for
    somewhere outside the workspace must be refused, not handed an empty
    result set that reads as "there is nothing there".
    """
    root = safe_path(path) if path else workspace()
    if not root.exists():
        return None, False
    keep = _glob_filter(glob)
    here = workspace()
    if root.is_file():
        found = [root]
        capped = False
    else:
        found = [p for _, p in iter_workspace_files(root)]
        # iter_workspace_files stops dead at its ceiling, so a full basket is
        # the only signal that the walk may have been cut short.
        capped = len(found) >= WORKSPACE_MAX_SCAN
    targets = []
    for p in found:
        try:
            relative = p.relative_to(here)
        except ValueError:
            continue
        if keep(relative):
            targets.append((relative, p))
    return targets, capped


def _plural(count, word, plural=None):
    """Counted noun. `plural` exists because "4 matchs" reads as a bug in the
    tool rather than as an English mistake, and the header is the first thing
    anyone reads."""
    if count == 1:
        return f"{count} {word}"
    return f"{count} {plural or word + 's'}"


def _posix(relative):
    """One separator in every result, whatever platform produced the path."""
    return str(relative).replace("\\", "/")


# --- the same helpers, under names another module may use --------------------
#
# `agent_grep` and `agent_glob` are separate modules and are still built out of
# this one's answers: the same binary sniff, the same newline flattening, the
# same glob compiler, the same counted noun. A private name imported across a
# module boundary is a private name in name only, so the shared ones are given
# public spellings here and the private ones are left exactly as they are for
# the callers inside this file.
#
# They forward rather than alias so that the private name stays the single
# definition. An alias would freeze whichever function object existed at import
# time, which quietly breaks the tests that substitute one to watch the lock.
#
# This is the shape `agent_context` used to borrow `agent_memory._scrub`: thin
# wrappers, no behaviour of their own, nothing inside this module changed.


def glob_to_regex(pattern):
    """A path glob compiled to a regex. See `_glob_to_regex`."""
    return _glob_to_regex(pattern)


def glob_filter(pattern):
    """A predicate over workspace-relative paths. See `_glob_filter`."""
    return _glob_filter(pattern)


def looks_binary(data):
    """Whether these bytes are binary. See `_looks_binary`."""
    return _looks_binary(data)


def to_lf(text):
    """Newlines flattened to LF. See `_to_lf`."""
    return _to_lf(text)


def plural(count, word, plural=None):
    """A counted noun. See `_plural`."""
    return _plural(count, word, plural)


def posix(relative):
    """One separator in every result. See `_posix`."""
    return _posix(relative)


def decode_content(content):
    """A model's escaped `\\n` and `\\t` turned into the real characters."""
    return _decode_content(content)


def replace_across(search, replace, glob=None, path=None, apply=False):
    """Literal find-and-replace over many files. Preview unless apply is true.

    The asymmetry is deliberate and is the whole safety of the thing: a bulk
    edit nobody looked at first is how a repository gets wrecked in one action.
    Preview computes exactly what apply would compute -- including the syntax
    check that refuses a file -- so the two reports describe the same set of
    files, and a preview that lists a file is a promise apply will change it.
    """
    if not search:
        return ("replace_across needs a non-empty 'search'. Refusing rather "
                "than guessing: an empty needle matches between every pair of "
                "characters in every file.")
    needle = _to_lf(_decode_content(search))
    if not needle:
        return ("replace_across needs a non-empty 'search'. Refusing rather "
                "than guessing: an empty needle matches between every pair of "
                "characters in every file.")
    payload = _to_lf(_decode_content(replace or ""))

    targets, scan_capped = search_targets(path, glob)
    if targets is None:
        return f"Path not found: {path}"

    changed, broken, total, skipped_binary = [], [], 0, 0
    for relative, p in targets:
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        # Bytes in, bytes out. Text mode with universal newlines would rewrite
        # every line ending in the file on the way through, and this repo has
        # core.autocrlf set: a whole-file ending flip buries the one real
        # change under a diff of every line.
        if _looks_binary(data):
            skipped_binary += 1
            continue
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError:
            skipped_binary += 1
            continue

        # The file's own endings decide the shape of the needle, so everything
        # outside the replaced span comes back byte for byte -- a mixed file
        # is left mixed rather than tidied.
        crlf = raw.count("\r\n")
        uses_crlf = crlf > 0 and crlf >= raw.count("\n") - crlf
        wanted = needle.replace("\n", "\r\n") if uses_crlf else needle
        putting = payload.replace("\n", "\r\n") if uses_crlf else payload
        count = raw.count(wanted)
        if not count:
            continue
        updated = raw.replace(wanted, putting)
        if p.suffix == ".py":
            try:
                ast.parse(_to_lf(updated))
            except SyntaxError as error:
                broken.append((relative, error))
                continue
        if apply:
            # Built whole first, then written in one call: a failure while
            # working the text out leaves the file exactly as it was, rather
            # than half rewritten.
            #
            # The lock is taken per file rather than around the whole walk.
            # A bulk replace can touch hundreds of files, and holding the one
            # process-wide write lock for the length of that would stall every
            # other worker for as long as the scan takes. Each individual file
            # is still written atomically, which is the guarantee that matters:
            # nobody sees a half-written file, and the count reported is the
            # count written.
            with WRITE_LOCK:
                p.write_bytes(updated.encode("utf-8"))
        changed.append((relative, count))
        total += count

    verb = "changed" if apply else "would change"
    if not changed:
        head = "0 occurrences: no file was changed."
        if broken:
            head = ("0 occurrences changed. Every file that matched was "
                    "skipped; see below.")
    else:
        head = (f"{_plural(total, 'occurrence')} in "
                f"{_plural(len(changed), 'file')} {verb}.")
        if not apply:
            head = "Preview only, nothing written. " + head
    out = [head]
    for relative, count in changed[:REPLACE_LIST_MAX]:
        out.append(f"  {_posix(relative)}: "
                   f"{_plural(count, 'occurrence')} {verb}")
    if len(changed) > REPLACE_LIST_MAX:
        out.append(f"  ... and {len(changed) - REPLACE_LIST_MAX} more files, "
                   f"listed to the {REPLACE_LIST_MAX}-file limit. The counts "
                   "above the list cover all of them.")
    for relative, error in broken:
        out.append(f"  SKIPPED {_posix(relative)}: the replacement would not "
                   f"parse ({error}). Not written.")
    if skipped_binary:
        out.append(f"  {_plural(skipped_binary, 'binary or non-UTF-8 file')} "
                   "skipped.")
    if scan_capped:
        out.append(f"  The walk stopped at {WORKSPACE_MAX_SCAN} entries, so "
                   "files beyond that were never examined.")
    if changed and not apply:
        out.append(f"Nothing on disk was touched. Re-run with {_flag_hint('apply')} "
                   "to make these changes.")
    return "\n".join(out)


def copy_file(path, dest):
    if not dest:
        return "copy_file needs a 'to' path"
    # The refusal to overwrite is the reason the whole body is locked: checked
    # outside, it is a promise another thread can break between the check and
    # the copy, and the one thing this function says it will never do is
    # overwrite a file that already existed.
    with WRITE_LOCK:
        src, dst = safe_path(path), safe_path(dest)
        if not src.exists():
            return f"File not found: {path}"
        if src.is_dir():
            return f"Refusing to copy a directory: {path}"
        if dst.exists():
            return f"Refusing to overwrite existing file: {dest}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return f"Copied {path} to {dest}"

def delete_folder(path, recursive=False, confirm=None):
    p = safe_path(path)
    if p == workspace():
        return "Refusing to delete the workspace root"
    if not p.exists():
        return f"Folder not found: {path}"
    if not p.is_dir():
        return f"Not a folder: {path} — use delete_file instead"
    contents = list(p.rglob("*"))
    if contents and not recursive:
        # JSON hints at the key, as ever; tags show the whole action, which
        # is what a model acts on.
        retry = _example_action({"action": "delete_folder", "path": path,
                                 "recursive": True}) or '"recursive": true'
        return f"{path} is not empty ({len(contents)} items). Retry with {retry} to delete everything inside."
    label = f"{path} and {len(contents)} items inside" if contents else path
    if not _confirmed(f"Delete {label}?", confirm):
        return "Delete cancelled"
    # Same reasoning as delete_file: the removal is locked, the confirmation
    # is not, because a lock held across a prompt is held until it is answered.
    with WRITE_LOCK:
        shutil.rmtree(p)
        return f"Deleted folder: {path}"
