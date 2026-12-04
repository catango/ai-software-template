"""Loader, closed-schema validator, and edit engine of `template-dev/e2e/scenario.toml` (CR-39 design 15.2 and 15.5, plan row 10).

Standard library only. The schema is closed: a table, a key, or a placeholder that is not listed here is refused. The platform repository's
operator script reads the same file with a loader of its own; `template-dev/docs/e2e.md` is the description both follow, and the tests in
`template-dev/tests/e2e/` hold this loader to it.

    scenario = load(path)                  # validated, a plain dict; raises ScenarioError with the location of the first problem
    edited_paths(scenario["copy"]["edit"]) # the paths that a list of edits changes, sorted
    apply_edits(tree, edits, values)       # edits a directory in place; returns the paths it changed
"""
import re
import tomllib
from pathlib import Path

SCHEMA_VERSION = 1
MANIFEST = ".template/manifest.toml"
SCRIPTS = ("initialize-project", "pr-body", "pr-checkpoint", "review-threads", "template-sync")

# Placeholders per field. A placeholder is `{name}`; any other brace in a value is refused.
COPY_VALUES = ("version", "owner", "approver_login", "approver_id", "machine_login")
FORM_VALUES = ("config", "commit", "item", "pr", "thread", "tag")
PLACEHOLDERS = {
    "edit.with": COPY_VALUES,
    "edit.line": (),
    "violation.expected_message": ("path",),
    "violation.override_pr": ("pr",),
    "form.args": FORM_VALUES,
}

_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_ID = re.compile(r"[a-z][a-z0-9-]{0,39}")
_BRANCH = re.compile(r"change/[a-z0-9][a-z0-9-]{0,59}")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_ROLES = ("overwritten", "overridden")
_MAX_TEXT = 400


class ScenarioError(ValueError):
    """The scenario does not follow the schema, or an edit does not apply. The message names the location."""


def _fail(where, message):
    raise ScenarioError(f"{where}: {message}")


def _table(value, where, required, optional=()):
    if not isinstance(value, dict):
        _fail(where, "must be a table")
    for key in value:
        if key not in required and key not in optional:
            _fail(where, f"unknown key {key!r}")
    for key in required:
        if key not in value:
            _fail(where, f"missing key {key!r}")
    return value


def _text(value, where, field=None, allow_empty=False):
    if not isinstance(value, str) or (not value and not allow_empty) or len(value) > _MAX_TEXT:
        _fail(where, f"must be a non-empty string of at most {_MAX_TEXT} characters")
    if "\n" in value or "\r" in value or "\0" in value:
        _fail(where, "must be one line")
    allowed = PLACEHOLDERS.get(field, ()) if field else ()
    rest = _PLACEHOLDER.sub(lambda m: "" if m.group(1) in allowed else _fail(where, f"unknown placeholder {{{m.group(1)}}}"), value)
    if "{" in rest or "}" in rest:
        _fail(where, "a brace that is not a known placeholder")
    return value


def _path(value, where):
    _text(value, where)
    parts = value.split("/")
    if value.startswith("/") or "\\" in value or any(p in ("", ".", "..") for p in parts) or any(not p.strip() for p in parts):
        _fail(where, "must be a relative path with '/' separators inside the tree")
    return value


def _version(value, where):
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        _fail(where, "must be <MAJOR>.<MINOR>.<PATCH>")
    return tuple(int(part) for part in value.split("."))


def _path_list(value, where):
    if not isinstance(value, list) or len(value) > 50:
        _fail(where, "must be a list of at most 50 paths")
    for number, item in enumerate(value, start=1):
        _path(item, f"{where}[{number}]")
    if len(set(value)) != len(value) or value != sorted(value):
        _fail(where, "must be sorted and without duplicates")
    return value


def _edit(value, where, release):
    kind = value.get("kind") if isinstance(value, dict) else None
    if kind == "replace-line":
        _table(value, where, ("path", "kind", "pattern", "with"))
        try:
            re.compile(value["pattern"])
        except (re.error, TypeError):
            _fail(where, "pattern must be a regular expression")
        _text(value["pattern"], f"{where}.pattern")
        _text(value["with"], f"{where}.with", "edit.with", allow_empty=True)
    elif kind == "append-line":
        if not release:
            _fail(where, "append-line is only for the second release")
        _table(value, where, ("path", "kind", "line", "role"))
        _text(value["line"], f"{where}.line", "edit.line")
        if value["role"] not in _ROLES:
            _fail(where, f"role must be one of {', '.join(_ROLES)}")
    else:
        _fail(where, "kind must be replace-line or append-line")
    _path(value["path"], f"{where}.path")


def _edits(value, where, release):
    if not isinstance(value, list) or not value or len(value) > 40:
        _fail(where, "must be a non-empty list of at most 40 edits")
    for number, item in enumerate(value, start=1):
        _edit(item, f"{where}[{number}]", release)
    return value


def _manifest_edits(edits, where):
    found = [e for e in edits if e["path"] == MANIFEST]
    if len(found) != 1 or found[0]["kind"] != "replace-line" or found[0]["with"] != 'version = "{version}"':
        _fail(where, f'needs exactly one edit of {MANIFEST} that writes `version = "{{version}}"`')


def validate(data):
    """Check a parsed scenario against the closed schema and its cross-references; returns it."""
    _table(data, "scenario", ("schema_version", "copy", "violation", "release", "expected_sync", "form"))
    if data["schema_version"] != SCHEMA_VERSION or isinstance(data["schema_version"], bool):
        _fail("schema_version", f"must be {SCHEMA_VERSION}")

    copy = _table(data["copy"], "copy", ("first_version", "identity_files", "edit"))
    first = _version(copy["first_version"], "copy.first_version")
    _path_list(copy["identity_files"], "copy.identity_files")
    _edits(copy["edit"], "copy.edit", release=False)
    _manifest_edits(copy["edit"], "copy.edit")
    edited = {e["path"] for e in copy["edit"]}
    for path in copy["identity_files"]:
        if path not in edited:
            _fail("copy.identity_files", f"{path} has no declared edit")

    violation = _table(data["violation"], "violation", ("branch", "path", "add_line", "check", "expected_message", "override_reason", "override_pr"))
    if not isinstance(violation["branch"], str) or not _BRANCH.fullmatch(violation["branch"]):
        _fail("violation.branch", "must be change/<slug>")
    _path(violation["path"], "violation.path")
    _text(violation["add_line"], "violation.add_line", "edit.line")
    if not isinstance(violation["check"], str) or not _ID.fullmatch(violation["check"]):
        _fail("violation.check", "must be a check ID")
    _text(violation["expected_message"], "violation.expected_message", "violation.expected_message")
    _text(violation["override_reason"], "violation.override_reason")
    _text(violation["override_pr"], "violation.override_pr", "violation.override_pr")
    if violation["override_pr"] != "#{pr}":
        _fail("violation.override_pr", "must be #{pr}")

    release = _table(data["release"], "release", ("version", "edit"))
    second = _version(release["version"], "release.version")
    if second <= first:
        _fail("release.version", "must be greater than copy.first_version")
    _edits(release["edit"], "release.edit", release=True)
    _manifest_edits(release["edit"], "release.edit")
    roles = {}
    for edit in release["edit"]:
        if edit["kind"] == "append-line":
            roles.setdefault(edit["role"], []).append(edit["path"])
    if len(roles.get("overridden", [])) != 1 or roles["overridden"][0] != violation["path"]:
        _fail("release.edit", "exactly one append-line has the role overridden, and its path is violation.path")
    if len(roles.get("overwritten", [])) != 1 or roles["overwritten"][0] == violation["path"]:
        _fail("release.edit", "exactly one append-line has the role overwritten, and it is not the path of the violation")

    expected = _table(data["expected_sync"], "expected_sync", ("overwritten", "overrides_honoured", "seeded_files_changed"))
    for key in expected:
        _path_list(expected[key], f"expected_sync.{key}")
    if expected["overwritten"] != sorted([*roles["overwritten"], MANIFEST]):
        _fail("expected_sync.overwritten", "must be the overwritten file of release.edit and the manifest")
    if expected["overrides_honoured"] != [violation["path"]]:
        _fail("expected_sync.overrides_honoured", "must be [violation.path]")
    if expected["seeded_files_changed"]:
        _fail("expected_sync.seeded_files_changed", "must be empty: a release of the scenario changes no seeded file")

    forms = data["form"]
    if not isinstance(forms, list) or not forms or len(forms) > 60:
        _fail("form", "must be a non-empty list of at most 60 forms")
    seen = set()
    for number, form in enumerate(forms, start=1):
        where = f"form[{number}]"
        _table(form, where, ("id", "script", "args"))
        if not isinstance(form["id"], str) or not _ID.fullmatch(form["id"]) or form["id"] in seen:
            _fail(where, "id must be unique and of lower-case letters, digits, and hyphens")
        seen.add(form["id"])
        if form["script"] not in SCRIPTS:
            _fail(where, f"script must be one of {', '.join(SCRIPTS)}")
        if not isinstance(form["args"], list) or len(form["args"]) > 12:
            _fail(where, "args must be a list of at most 12 strings")
        for index, arg in enumerate(form["args"], start=1):
            _text(arg, f"{where}.args[{index}]", "form.args")
    return data


def load(path):
    """Read and validate the scenario file."""
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ScenarioError(f"{Path(path).name}: cannot be read as TOML ({type(error).__name__})") from None
    return validate(data)


_LOGIN = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_SEMVER = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
_TEXT = r"[^\x00-\x1f\x7f\"\\]"
# What a value may be, per placeholder. A value that does not match is refused: no line break, NUL, quote, or backslash reaches a file or a
# command line, so a value cannot add a line to a configuration file or end a quoted string.
VALUE_PATTERNS = {
    "version": _SEMVER,
    "owner": _LOGIN,
    "approver_login": _LOGIN,
    "machine_login": _LOGIN,
    "approver_id": r"[1-9][0-9]{0,18}",
    "config": _TEXT + "{1,500}",
    "commit": r"[0-9a-f]{40}",
    "item": _TEXT + "{1,200}",
    "pr": r"[1-9][0-9]{0,8}",
    "thread": r"PRRT_[A-Za-z0-9_-]{1,90}",
    "tag": "v" + _SEMVER,
    "path": r"[A-Za-z0-9._/-]{1,200}",
}


def substitute(text, values, allowed):
    """Replace each `{name}` of `allowed` with its value; a name without a value, or with a value its pattern refuses, is an error."""
    def one(match):
        name = match.group(1)
        if name not in allowed or name not in values:
            _fail("placeholder", f"no value for {{{name}}}")
        value = str(values[name])
        if not re.fullmatch(VALUE_PATTERNS[name], value):
            _fail("placeholder", f"the value of {{{name}}} is not of the form that the name allows")
        return value
    return _PLACEHOLDER.sub(one, text)


def render_form(form, values):
    """The argument list of one form of the scenario with its placeholders replaced."""
    return [substitute(arg, values, FORM_VALUES) for arg in form["args"]]


def edited_paths(edits):
    return sorted({edit["path"] for edit in edits})


def _file_in_tree(root, rel, where):
    """The regular file `rel` below `root`. No component below the root may be a link, and the resolved path must stay inside the root."""
    current = root
    for part in rel.split("/"):
        current = current / part
        if current.is_symlink():
            _fail(where, "a link is on the path")
    if not current.is_file():
        _fail(where, "is not a regular file")
    try:
        current.resolve().relative_to(root.resolve())
    except ValueError:
        _fail(where, "resolves outside the tree")
    return current


def apply_edits(tree, edits, values):
    """Apply the edits to the files of `tree` in order. A replace-line pattern must match exactly one whole line; an append-line adds one
    line at the end of a file that ends with a line break. A link among the components of a path below the root is refused, and so is a path
    that resolves outside the root. File modes are kept. Placeholder values must match `VALUE_PATTERNS`. Returns the sorted changed paths."""
    root = Path(tree)
    for number, edit in enumerate(edits, start=1):
        where = f"edit[{number}] {edit['path']}"
        path = _file_in_tree(root, edit["path"], where)
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            _fail(where, "is not UTF-8 text")
        if edit["kind"] == "replace-line":
            lines = text.split("\n")
            hits = [i for i, line in enumerate(lines) if re.fullmatch(edit["pattern"], line)]
            if len(hits) != 1:
                _fail(where, f"the pattern matches {len(hits)} lines, not 1")
            new = substitute(edit["with"], values, COPY_VALUES)
            if lines[hits[0]] == new:
                _fail(where, "the edit changes nothing")
            lines[hits[0]] = new
            result = "\n".join(lines)
        else:
            if not text.endswith("\n"):
                _fail(where, "does not end with a line break")
            result = text + edit["line"] + "\n"
        path.write_bytes(result.encode("utf-8"))
    return edited_paths(edits)
