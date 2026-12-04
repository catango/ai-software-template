"""The `gh` argument grammar and the static scan of `scripts/` against it (CR-39 design 15.3, T-27 grammar part, plan row 10).

Standard library only, read-only. `template-dev/e2e/gh-grammar.toml` lists the argument forms of `gh` that the scripts use; this module
loads it (a closed schema), reads every file under `scripts/`, and reports each `gh` call that no form accepts and each thing it cannot read.

What the scan reads, and what it refuses to guess:

* Python, the argument list: a list or tuple literal whose first element is the string `gh`. A string element is itself, an f-string is its
  literal text with one hole per expression, anything else is a hole. The list must be an argument of a call, a keyword value, or the value
  of a plain assignment to a name. For a name, the scan follows `name += [literal]` (the base list and every subset of such pieces must match
  a form) and refuses every other use of the name: a rebinding, a concatenation, a starred use, an `append`, an item assignment, a return.
  A list that is concatenated, starred, returned, or otherwise not directly a call argument is a finding.
* Python, the string `gh`: at any position other than the first of an argument list, bound to a name, concatenated, or returned, it is a
  finding (`["timeout", "30", "gh", ...]`). A comparison, a call argument such as `shutil.which("gh")`, and a dictionary entry are not commands.
  A gh command anywhere in a string that reaches a shell (`os.system`, `os.popen`, a call with `shell=True`, a list that starts with `sh`,
  `bash`, ...) is a finding, and so is a computed command for such a call. A message that merely starts with the word is not a command.
* A starred element, a file that does not parse, an argument list changed in a way the scan cannot read: findings.
* Shell and awk scripts: a command line that starts a `gh` command is a finding (the scripts use none; a new one needs the scan to learn it).
* Files: a link, a file that cannot be read as UTF-8 text, and a file of a kind the scan does not read are findings. Read: Python (`.py` or
  a python shebang), shell (`.sh` or a shell shebang), awk (`.awk`). Data that holds no command and is skipped: `.toml`.

A finding is `path:line: message` and names no argument text. `scan` returns `(findings, used)`: `used` is the set of form IDs that at least
one call matched, so a test can require that the grammar is no wider than the scripts.
"""
import ast
import itertools
import os
import re
import tomllib
from pathlib import Path

HOLE = "\0"
_KINDS = ("path", "method", "field", "typed", "query")
_TOKEN = re.compile(r"\{([a-z]+)\}")
_SHELL_GH = re.compile(r"(?:^|[\s;&|(`\"'])gh\s+\S")
_MAX_FRAGMENTS = 3


class GrammarError(ValueError):
    pass


def _closed(value, where, required, optional=()):
    if not isinstance(value, dict) or set(value) - set(required) - set(optional) or set(required) - set(value):
        raise GrammarError(f"{where}: needs exactly the keys {', '.join(required)}" + (f" (and optionally {', '.join(optional)})" if optional else ""))


def load_grammar(path):
    """Read and validate `gh-grammar.toml`; returns {"kind": {...}, "form": [...]} with the patterns compiled."""
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise GrammarError(f"{Path(path).name}: cannot be read as TOML ({type(error).__name__})") from None
    _closed(data, "grammar", ("schema_version", "kind", "form"))
    if data["schema_version"] != 1:
        raise GrammarError("schema_version must be 1")
    kinds = data["kind"]
    _closed(kinds, "kind", _KINDS)
    compiled = {}
    for name in ("path", "field", "typed", "query"):
        _closed(kinds[name], f"kind.{name}", ("pattern",))
        try:
            compiled[name] = re.compile(kinds[name]["pattern"], re.DOTALL)
        except (re.error, TypeError):
            raise GrammarError(f"kind.{name}.pattern is not a regular expression") from None
    _closed(kinds["method"], "kind.method", ("values",))
    methods = kinds["method"]["values"]
    if not isinstance(methods, list) or not methods or not all(isinstance(m, str) and re.fullmatch(r"[A-Z]{3,7}", m) for m in methods):
        raise GrammarError("kind.method.values must be a list of HTTP method names")
    forms, seen = [], set()
    if not isinstance(data["form"], list) or not data["form"]:
        raise GrammarError("form must be a non-empty list")
    for number, form in enumerate(data["form"], start=1):
        where = f"form[{number}]"
        _closed(form, where, ("id", "argv"), ("more",))
        if not isinstance(form["id"], str) or not re.fullmatch(r"[a-z][a-z-]{0,39}", form["id"]) or form["id"] in seen:
            raise GrammarError(f"{where}: id must be unique, of lower-case letters and hyphens")
        seen.add(form["id"])
        argv, more = form["argv"], form.get("more", [])
        if not isinstance(argv, list) or not argv or argv[0] != "api" or not all(isinstance(a, str) and a for a in argv):
            raise GrammarError(f"{where}: argv must be a list of non-empty strings that starts with api")
        if not isinstance(more, list) or not all(isinstance(g, list) and len(g) == 2 and all(isinstance(a, str) for a in g) for g in more):
            raise GrammarError(f"{where}: more must be a list of pairs of strings")
        for token in [*argv, *(t for g in more for t in g)]:
            found = _TOKEN.fullmatch(token)
            if token.startswith("{") and (not found or found.group(1) not in _KINDS):
                raise GrammarError(f"{where}: unknown token kind {token}")
        forms.append({"id": form["id"], "argv": argv, "more": more})
    return {"patterns": compiled, "methods": set(methods), "form": forms}


def _token_ok(spec, token, grammar):
    kind = _TOKEN.fullmatch(spec)
    if not kind:
        return token == spec
    kind = kind.group(1)
    if kind == "method":
        return token in grammar["methods"]
    if kind in ("field", "typed", "query") and HOLE in token.split("=", 1)[0]:
        return False  # the key of a field is never computed
    if kind == "query" and HOLE in token:
        return False  # a GraphQL document is a literal
    return grammar["patterns"][kind].fullmatch(token.replace(HOLE, "x")) is not None


def match(tokens, grammar):
    """(form id, None) when a form accepts the tokens after `gh`, else (None, position of the first token that no form accepts)."""
    best = 0
    for form in grammar["form"]:
        argv, more = form["argv"], form["more"]
        for index, spec in enumerate(argv):
            if index >= len(tokens) or not _token_ok(spec, tokens[index], grammar):
                best = max(best, index)
                break
        else:
            rest = tokens[len(argv):]
            if len(rest) % 2 == 0:
                bad = next((len(argv) + i for i in range(0, len(rest), 2)
                            if not any(rest[i] == a and _token_ok(b, rest[i + 1], grammar) for a, b in more)), None)
                if bad is None:
                    return form["id"], None
                best = max(best, bad)
            else:
                best = max(best, len(argv))
    return None, best


def _normalise(node):
    """The text of one element, with a hole for each part that is computed; None for a starred element."""
    if isinstance(node, ast.Starred):
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(p.value if isinstance(p, ast.Constant) and isinstance(p.value, str) else HOLE for p in node.values)
    return HOLE


def _tokens(elements):
    tokens = [_normalise(e) for e in elements]
    return None if any(t is None for t in tokens) else tokens


def _scope(node, parents):
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
            return node
    return node


_COMMANDS = ("api|pr|issue|repo|run|workflow|release|auth|secret|variable|ruleset|label|gist|project|codespace|config|alias|extension|search|"
             "status|browse|cache|org|ssh-key|gpg-key|attestation|completion|agent-task|copilot|preview|-")
_SHELL_TEXT = re.compile(rf"(?:^|[\s;&|(`$\"'])gh\s+(?:{_COMMANDS})")
_SHELLS = {"sh", "bash", "dash", "zsh", "ksh", "ash", "fish", "csh", "tcsh"}
_OS_SHELL_CALLS = {"system", "popen", "popen2", "popen3", "popen4", "spawnlp", "spawnvp"}
_UNFOLLOWED = "an argument list of gh is used in a way the scan cannot follow"


def _in_compare(node, parents):
    while node in parents:
        parent = parents[node]
        if isinstance(parent, ast.Compare):
            return True
        if not isinstance(parent, (ast.List, ast.Tuple, ast.Set)):
            return False
        node = parent
    return False


def _is_call_argument(node, parents):
    parent = parents.get(node)
    if isinstance(parent, ast.Call):
        return True
    return isinstance(parent, ast.keyword) and isinstance(parents.get(parent), ast.Call)


def _strings(node):
    """Every literal text under a node (the literal parts of f-strings too)."""
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            yield child


def _computed(node):
    if isinstance(node, ast.Constant):
        return False
    return not (isinstance(node, ast.JoinedStr) and not any(isinstance(p, ast.FormattedValue) for p in node.values))


def _is_shell_call(call):
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in _OS_SHELL_CALLS and isinstance(func.value, ast.Name) and func.value.id == "os":
        return True
    if any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in call.keywords):
        return True
    first = call.args[0] if call.args else None
    return (isinstance(first, (ast.List, ast.Tuple)) and first.elts and isinstance(first.elts[0], ast.Constant)
            and first.elts[0].value in _SHELLS)


def _starts_with_gh(node):
    return (isinstance(node, (ast.List, ast.Tuple)) and bool(node.elts) and isinstance(node.elts[0], ast.Constant)
            and node.elts[0].value == "gh")


def _name_uses(name, scope, parents, findings, rel):
    """The pieces added to the variable `name` with `+= [literal]`; a finding for every other use of the name in `scope`."""
    pieces = []
    for node in ast.walk(scope):
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            tokens = _tokens(node.value.elts) if isinstance(node.op, ast.Add) and isinstance(node.value, ast.List) else None
            if tokens is None:
                findings.append(f"{rel}:{node.lineno}: {_UNFOLLOWED}")
            else:
                pieces.append(tokens)
        elif isinstance(node, ast.Name) and node.id == name:
            parent = parents.get(node)
            if isinstance(parent, ast.AugAssign) and parent.target is node:
                continue
            if isinstance(node.ctx, ast.Store):
                if not (isinstance(parent, ast.Assign) and _starts_with_gh(parent.value)):
                    findings.append(f"{rel}:{node.lineno}: {_UNFOLLOWED} (the name is bound again)")
            elif isinstance(node.ctx, ast.Del):
                findings.append(f"{rel}:{node.lineno}: {_UNFOLLOWED}")
            elif not _is_call_argument(node, parents):
                findings.append(f"{rel}:{node.lineno}: {_UNFOLLOWED} (the name is used other than as a call argument)")
    return pieces


def _argument_list(node, parents, grammar, findings, used, rel):
    """One list or tuple literal that starts with the string gh."""
    tokens = _tokens(node.elts[1:])
    if tokens is None:
        findings.append(f"{rel}:{node.lineno}: a starred element in an argument list of gh")
        return
    holder = parents.get(node)
    pieces = []
    if isinstance(holder, ast.Assign) and len(holder.targets) == 1 and isinstance(holder.targets[0], ast.Name) and holder.value is node:
        pieces = _name_uses(holder.targets[0].id, _scope(node, parents), parents, findings, rel)
    elif not _is_call_argument(node, parents):
        findings.append(f"{rel}:{node.lineno}: {_UNFOLLOWED} (it is not an argument of a call or the value of an assignment to a name)")
        return
    if len(pieces) > _MAX_FRAGMENTS:
        findings.append(f"{rel}:{node.lineno}: more than {_MAX_FRAGMENTS} pieces are added to one argument list of gh")
        return
    variants = [tokens]
    for size in range(1, len(pieces) + 1):
        for chosen in itertools.combinations(pieces, size):
            variants.append(tokens + [t for piece in chosen for t in piece])
    for variant in variants:
        form, bad = match(variant, grammar)
        if form:
            used.add(form)
        else:
            findings.append(f"{rel}:{node.lineno}: the gh argument form is not in the grammar (no form accepts argument {bad + 1})")


def scan_python(text, rel, grammar):
    findings, used = [], set()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [f"{rel}:1: cannot be parsed, so its gh calls cannot be checked"], used
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_shell_call(node):
            for text_node in _strings(node):
                if _SHELL_TEXT.search(text_node.value):
                    findings.append(f"{rel}:{text_node.lineno}: a gh command in text that reaches a shell")
            command = node.args[0] if node.args else None
            parts = command.elts if isinstance(command, (ast.List, ast.Tuple)) else [command]
            if any(part is not None and _computed(part) for part in parts):
                findings.append(f"{rel}:{node.lineno}: text that reaches a shell is computed, so a gh command in it cannot be read")
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        parent = parents.get(node)
        if node.value == "gh":
            if isinstance(parent, (ast.List, ast.Tuple)) and parent.elts[0] is node:
                if not _in_compare(parent, parents):  # `kind in ("gh", "curl")` is a comparison, not a command
                    _argument_list(parent, parents, grammar, findings, used, rel)
            elif isinstance(parent, (ast.List, ast.Tuple)):
                if not _in_compare(parent, parents):
                    findings.append(f"{rel}:{node.lineno}: the string gh at a position other than the first of an argument list")
            elif isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                findings.append(f"{rel}:{node.lineno}: the string gh is bound to a name, so the argument lists that use it cannot be read")
            elif isinstance(parent, (ast.BinOp, ast.Return, ast.Yield, ast.Starred)):
                findings.append(f"{rel}:{node.lineno}: the string gh is combined or returned, so the command that uses it cannot be read")
    return sorted(set(findings)), used


def scan_shell(text, rel):
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.lstrip().startswith("#") and _SHELL_GH.search(line):
            findings.append(f"{rel}:{number}: a gh command in a shell or awk script; the grammar covers Python calls only")
    return findings


def _kind(path, text):
    first = text.split("\n", 1)[0]
    if path.suffix == ".py" or (first.startswith("#!") and "python" in first):
        return "python"
    if path.suffix in (".sh", ".awk") or (first.startswith("#!") and re.search(r"\b(?:ba)?sh\b", first)):
        return "shell"
    if path.suffix == ".toml":
        return "data"
    return None


def scan(root, grammar, directory="scripts"):
    """Scan `root/directory`; returns (sorted findings, set of form IDs used)."""
    base = Path(root)
    findings, used = [], set()
    for current, dirs, files in os.walk(base / directory):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted([*files, *(d for d in dirs if (Path(current) / d).is_symlink())]):
            path = Path(current) / name
            rel = path.relative_to(base).as_posix()
            if path.is_symlink():
                findings.append(f"{rel}:1: a link is not followed, so what it reaches is not checked")
                continue
            if not path.is_file():
                findings.append(f"{rel}:1: not a regular file")
                continue
            try:
                text = path.read_bytes().decode("utf-8")
            except (UnicodeDecodeError, OSError):
                findings.append(f"{rel}:1: cannot be read as UTF-8 text, so its gh calls cannot be checked")
                continue
            kind = _kind(path, text)
            if kind == "python":
                found, ids = scan_python(text, rel, grammar)
                findings += found
                used |= ids
            elif kind == "shell":
                findings += scan_shell(text, rel)
            elif kind is None:
                findings.append(f"{rel}:1: a file of a kind the scan does not read (python, shell, awk, or toml data)")
    return sorted(set(findings)), used
