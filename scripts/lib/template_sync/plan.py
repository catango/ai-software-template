"""The plan of a sync: what each path of the tag does to the project, decided before anything is written.

For every path of the tag that its own manifest classes `owned`, the project's file is overwritten (also when it was changed locally
and no entry of `.template/overrides.toml` names it), added, or kept as it is because an entry names it. A path recorded in `state.toml`
that the tag no longer ships as owned is removed. A `seeded` file is never changed or removed; a seeded path that is new to the project
and absent from the tree is added once. "New" means that the project's own manifest has no seeded pattern for the path, or lists it
by its exact name and no commit in the history of the checked-out commit ever changed it (a manifest names a file before a release
ships it; other branches and fetched remotes do not count; a file that the project had and deleted is not added back; in a shallow clone the answer is unknown and the plan says so). `.github/CODEOWNERS`
is written from the `approver_login` of the project's own `config/project.yaml`, never from the tag's file, which names the template's
approver. Template-only paths never arrive, and neither does `.template/state.toml` or `.template/overrides.toml` from the tag. A change
that rule TC-1 would reject is refused, not made.
"""
import hashlib
import os
import re
import stat
from collections import namedtuple
from pathlib import Path

from . import fsops, settings, state as state_module, uses_drift
from .errors import Refused

STATE = ".template/state.toml"
OVERRIDES = ".template/overrides.toml"
SETTINGS = ".claude/settings.json"
DENY_LIST = ".claude/deny.platform.txt"
CODEOWNERS = ".github/CODEOWNERS"
PROJECT_CONFIG = "config/project.yaml"
# The login form of the gate check `codeowners` (it also ends in a letter or digit).
CODEOWNERS_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
WORKFLOW_PREFIXES = (".github/workflows/", ".github/actions/")
REGULAR = ("100644", "100755")
CAP = 10

Plan = namedtuple("Plan", "changes writes removals honoured unused notes new_state")
Change = namedtuple("Change", "path kind")

KINDS = ("added", "changed", "drift", "uses", "removed", "seeded")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _many(paths):
    shown = ", ".join(paths[:CAP])
    return shown + (f" and {len(paths) - CAP} more" if len(paths) > CAP else "")


def _local(tree, path):
    """(bytes, executable) of a regular file of the project, None when there is none; Refused for a link or a directory."""
    target = Path(tree) / path
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{path} is a symbolic link or a directory in the project; the template ships a file there")
    return target.read_bytes(), bool(info.st_mode & 0o111)


_GITHUB_BLOCK = re.compile(r"github:(?: +#.*)?")
_APPROVER_KEY = re.compile(r" +approver_login:(?: +(?P<rest>.*))?")
_APPROVER_VALUE = re.compile(r"(?P<q>[\"']?)(?P<v>[A-Za-z0-9][A-Za-z0-9-]*)(?P=q)(?: +#.*)?")


def _approver_login(text):
    """(login, None) from the `github:` block of the configuration text, or (None, cause). Only `approver_login` is read: another key
    of the block that is malformed does not matter here. The login has the form of the gate check `codeowners`."""
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    starts = [number for number, line in enumerate(lines) if _GITHUB_BLOCK.fullmatch(line)]
    if len(starts) != 1:
        return None, "the github block is missing or repeated"
    found = []
    for line in lines[starts[0] + 1:]:
        if line.strip(" ") == "" or line.lstrip(" ").startswith("#"):
            continue
        if line[0] != " ":
            break
        match = _APPROVER_KEY.fullmatch(line)
        if match is not None:
            found.append(match.group("rest") or "")
    if len(found) != 1:
        return None, "approver_login is missing or repeated"
    value = _APPROVER_VALUE.fullmatch(found[0])
    if value is None or not CODEOWNERS_LOGIN.fullmatch(value.group("v")):
        return None, "approver_login is not a valid account name"
    return value.group("v"), None


def _codeowners(tree):
    """(the bytes of the one CODEOWNERS line for the approver of the project's configuration, None) or (None, the cause)."""
    local = _local(tree, PROJECT_CONFIG)
    if local is None:
        return None, f"{PROJECT_CONFIG} is missing"
    try:
        text = local[0].decode("utf-8")
    except UnicodeDecodeError:
        return None, f"{PROJECT_CONFIG} is not text"
    login, cause = _approver_login(text)
    if login is None:
        return None, cause
    return f"* @{login}\n".encode(), None


def _is_new_seeded(path, local_manifest, ever_had):
    """Whether a seeded path of the tag that the project lacks is new to it: "yes", "no", or "unknown" (the history is incomplete).
    It is new when the project's manifest has no seeded pattern for it, or lists it by its exact name and no commit in the history of
    the checked-out commit ever changed it, so the project never had it (a manifest can name a file before a release ships it). Other
    branches, the stash, and fetched remotes do not count. A file that the project had and deleted is the project's choice, and a file
    inside a seeded directory that the project has is never added."""
    if local_manifest.classify(path) != ["seeded"]:
        return "yes"
    if path not in local_manifest.classes.get("seeded", ()):
        return "no"
    had = ever_had(path)
    return "unknown" if had is None else "no" if had else "yes"


def build(tree, state, entries, local_manifest, release, ever_had=lambda path: None):
    """The Plan for syncing the project in `tree` (recorded `state`, `entries` of overrides.toml, `local_manifest` of the project) to
    `release` (a source.Release). `ever_had(path)` says whether the history of the checked-out commit ever held a path (True, False, or None
    when the history cannot say). Raises Refused."""
    target = release.manifest
    classes, bad_class, bad_type = {}, {"none": [], "many": []}, []
    for path, (mode, kind, _) in release.entries.items():
        try:
            fsops.check_path(path)
        except ValueError:
            raise Refused(f"the tag has a path that is not a plain relative path: {path.encode('ascii', 'replace').decode()[:60]}") from None
        found = target.classify(path)
        if not found:
            bad_class["none"].append(path)
        elif len(found) > 1:
            bad_class["many"].append(path)
        classes[path] = found
    if bad_class["none"]:
        raise Refused(f"no class in the manifest of the tag: {_many(sorted(bad_class['none']))}")
    if bad_class["many"]:
        raise Refused(f"more than one class in the manifest of the tag: {_many(sorted(bad_class['many']))}")
    for path, (mode, kind, _) in release.entries.items():
        if classes[path][0] in ("owned", "seeded") and mode not in REGULAR:
            what = "a symbolic link" if mode == "120000" else "a submodule" if mode == "160000" else "an entry that is not a regular file"
            raise Refused(f"the tag has {what} at {path}, which the manifest classes {classes[path][0]}")
    owned_target = sorted(p for p, c in classes.items() if c == ["owned"])
    seeded_target = sorted(p for p, c in classes.items() if c == ["seeded"])

    blobs = release.reader.read_many(owned_target + [p for p in seeded_target if p not in (STATE, OVERRIDES)])
    deny_platform = ""
    local_deny = _local(tree, DENY_LIST)
    if local_deny is not None:
        deny_platform = local_deny[0].decode("utf-8", "replace")
    if SETTINGS in blobs and SETTINGS not in entries:
        try:
            blobs[SETTINGS] = settings.regenerate(blobs[SETTINGS], deny_platform)
        except ValueError as error:
            raise Refused(str(error)) from None

    changes, writes, removals, collisions = [], {}, [], []
    new_owned, new_overrides, honoured, notes = {}, {}, [], []
    for path in owned_target:
        data = blobs[path]
        executable = release.entries[path][0] == "100755"
        digest = sha256(data)
        new_owned[path] = digest
        if path in entries:
            honoured.append(path)
            new_overrides[path] = state_module.OVERRIDE
            continue
        local = _local(tree, path)
        if local is None:
            changes.append(Change(path, "added"))
        else:
            if local_manifest.classify(path) != ["owned"]:
                collisions.append(path)
                continue
            if sha256(local[0]) == digest and local[1] == executable:
                continue
            if state.owned.get(path) == sha256(local[0]) or sha256(local[0]) == digest:
                kind = "changed"  # only the template changed it (or only its executable bit differs)
            elif uses_drift.applies_to(path) and _uses_only(local[0], data):
                kind = "uses"
            else:
                kind = "drift"
            changes.append(Change(path, kind))
        writes[path] = (data, executable)
    if collisions:
        raise Refused(f"{_many(collisions)}: the project has this file, its manifest does not class it owned, and the tag ships it as owned")

    for path in sorted(state.owned):
        if path in classes and classes[path] == ["owned"]:
            continue
        if local_manifest.classify(path) != ["owned"]:
            notes.append(f"{path} is recorded as owned but its manifest does not class it owned: left alone")
            continue
        if path in entries:
            honoured.append(path)
            new_overrides[path] = state_module.OVERRIDE
        elif classes.get(path) == ["seeded"]:
            notes.append(f"{path} is a seeded file in the tag: kept, no longer synced")
        elif _local(tree, path) is not None:
            changes.append(Change(path, "removed"))
            removals.append(path)

    for path in seeded_target:
        if path in (STATE, OVERRIDES) or _local(tree, path) is not None:
            continue
        new = _is_new_seeded(path, local_manifest, ever_had)
        if new == "unknown":
            notes.append(f"{path} is named as seeded but is missing; the history of the project is incomplete (a shallow clone), so it "
                         "cannot be told from a file the project deleted, and it was not added")
        if new != "yes":
            continue
        data = blobs[path]
        if path == CODEOWNERS:
            data, cause = _codeowners(tree)
            if data is None:
                notes.append(f"{path} is new in the tag but was not added: it is written from {PROJECT_CONFIG}, and {cause}")
                continue
        writes[path] = (data, release.entries[path][0] == "100755")
        changes.append(Change(path, "seeded"))

    unused = sorted(path for path in entries if path not in honoured)
    new_text = state_module.render(state.source, _version_text(release), release.commit, new_owned, new_overrides)
    return Plan(sorted(changes, key=lambda c: (KINDS.index(c.kind), c.path)), writes, removals, sorted(honoured), unused, notes, new_text)


def _uses_only(local_bytes, target_bytes):
    try:
        return uses_drift.is_uses_only(local_bytes.decode("utf-8"), target_bytes.decode("utf-8"))
    except UnicodeDecodeError:
        return False


def _version_text(release):
    return release.tag[1:]


def changed_paths(plan):
    return [change.path for change in plan.changes]


def workflow_paths(plan):
    return [p for p in changed_paths(plan) if p.startswith(WORKFLOW_PREFIXES)]
