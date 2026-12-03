"""The `gh` argument grammar and the static scan of `scripts/` against it (CR-39 design 15.3, T-27 grammar part, plan row 10).

Standard library only, read-only. `template-dev/e2e/gh-grammar.toml` lists the argument forms of `gh` that the scripts use; this module
loads it (a closed schema), reads every Python and shell file under `scripts/`, and reports each `gh` call that no form accepts.

What the scan reads, and what it refuses to guess:

* Python: every list or tuple literal whose first element is the string `gh`. A string element is itself, an f-string is its literal text
  with one hole per expression, anything else is a hole. A starred element, the string `gh` assigned to a name (so that `[NAME, "api"]`
  would hide it; a comparison or a call argument is not a command), or an argument list that is changed in a way the scan cannot read (`append`, `extend`, an item assignment, an augmented assignment that is not a list literal) is a
  finding. `argv += [...]` with a list literal is read: the base list and the base with each subset of such pieces must match a form.
* Shell and other executable text of the scripts: a command line that starts a `gh` command is a finding (the scripts use none; a new one
  needs the scan to learn it first).

A finding is `path:line: message` and names no argument text. `scan` returns `(findings, used)`: `used` is the set of form IDs that at least
one call matched, so a test can require that the grammar is no wider than the scripts.
"""
import ast
import itertools
import re
import tomllib
from pathlib import Path

HOLE = "\0"
_KINDS = ("path", "method", "field", "query")
_TOKEN = re.compile(r"\{([a-z]+)\}")
_SHELL_GH = re.compile(r"(?:^|[\s;&|(`])gh\s+\S")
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
    for name in ("path", "field", "query"):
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
    if kind in ("field", "query") and HOLE in token.split("=", 1)[0]:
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


_MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "reverse", "sort"}


def _fragments(name, scope, findings, rel):
    """The list-literal pieces added to the variable `name` with `+=` in `scope`; findings for any other change of it."""
    pieces = []
    for node in ast.walk(scope):
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            tokens = _tokens(node.value.elts) if isinstance(node.op, ast.Add) and isinstance(node.value, ast.List) else None
            if tokens is None:
                findings.append(f"{rel}:{node.lineno}: an argument list of gh is changed in a way the scan cannot read")
            else:
                pieces.append(tokens)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _MUTATORS \
                and isinstance(node.func.value, ast.Name) and node.func.value.id == name:
            findings.append(f"{rel}:{node.lineno}: an argument list of gh is changed in a way the scan cannot read")
        elif isinstance(node, (ast.Assign, ast.Delete)):
            targets = node.targets
            if any(isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == name for t in targets):
                findings.append(f"{rel}:{node.lineno}: an argument list of gh is changed in a way the scan cannot read")
    return pieces


def scan_python(text, rel, grammar):
    findings, used = [], set()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [f"{rel}:1: cannot be parsed, so its gh calls cannot be checked"], used
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and node.value == "gh"):
            continue
        parent = parents.get(node)
        if not (isinstance(parent, (ast.List, ast.Tuple)) and parent.elts[0] is node):
            if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                findings.append(f"{rel}:{node.lineno}: the string gh is bound to a name, so the argument lists that use it cannot be read")
            continue
        tokens = _tokens(parent.elts[1:])
        if tokens is None:
            findings.append(f"{rel}:{node.lineno}: a starred element in an argument list of gh")
            continue
        pieces = []
        holder = parents.get(parent)
        if isinstance(holder, ast.Assign) and len(holder.targets) == 1 and isinstance(holder.targets[0], ast.Name):
            pieces = _fragments(holder.targets[0].id, _scope(parent, parents), findings, rel)
        if len(pieces) > _MAX_FRAGMENTS:
            findings.append(f"{rel}:{node.lineno}: more than {_MAX_FRAGMENTS} pieces are added to one argument list of gh")
            continue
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
    return findings, used


def scan_shell(text, rel):
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.lstrip().startswith("#") and _SHELL_GH.search(line):
            findings.append(f"{rel}:{number}: a gh command in a shell script; the grammar covers Python calls only")
    return findings


def _kind(path, text):
    first = text.split("\n", 1)[0]
    if path.suffix == ".py" or (first.startswith("#!") and "python" in first):
        return "python"
    if path.suffix == ".sh" or (first.startswith("#!") and re.search(r"\b(?:ba)?sh\b", first)):
        return "shell"
    return None


def scan(root, grammar, directory="scripts"):
    """Scan `root/directory`; returns (sorted findings, set of form IDs used)."""
    base = Path(root)
    findings, used = [], set()
    for path in sorted((base / directory).rglob("*")):
        rel = path.relative_to(base).as_posix()
        if "__pycache__" in path.parts or path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        kind = _kind(path, text)
        if kind == "python":
            found, ids = scan_python(text, rel, grammar)
            findings += found
            used |= ids
        elif kind == "shell":
            findings += scan_shell(text, rel)
    return findings, used
