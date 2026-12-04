"""The `gh` argument grammar and the static scan of `scripts/` against it (T-27, grammar part; plan row 10)."""
import copy
import tempfile
import textwrap
import unittest
from pathlib import Path

import e2e_helpers as h

gh_scan = h.gh_scan


class RealScriptsTest(unittest.TestCase):
    def test_every_gh_form_of_the_scripts_is_in_the_grammar(self):
        findings, _ = gh_scan.scan(h.ROOT, h.grammar())
        self.assertEqual(findings, [])

    def test_the_grammar_is_no_wider_than_the_scripts(self):
        _, used = gh_scan.scan(h.ROOT, h.grammar())
        self.assertEqual(used, {form["id"] for form in h.grammar()["form"]})

    def test_the_scan_is_not_vacuous(self):
        # the scripts of this repository start gh in these files; if the scan stopped reading them, the two tests above would pass for nothing
        _, used = gh_scan.scan(h.ROOT, h.grammar())
        self.assertGreaterEqual(len(used), 4)


class Fixtures(unittest.TestCase):
    """Small trees with one gh call each."""

    def scan(self, source, name="tool.py", grammar=None):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "scripts" / name
            target.parent.mkdir(parents=True)
            target.write_text(textwrap.dedent(source), encoding="utf-8")
            return gh_scan.scan(tmp, grammar or h.grammar())

    def accepted(self, source, form=None, **kwargs):
        findings, used = self.scan(source, **kwargs)
        self.assertEqual(findings, [], source)
        if form:
            self.assertIn(form, used)

    def refused(self, source, fragment=None, **kwargs):
        findings, _ = self.scan(source, **kwargs)
        self.assertTrue(findings, source)
        if fragment:
            self.assertIn(fragment, findings[0])
        for finding in findings:
            self.assertRegex(finding, r"^scripts/[a-z.]+:[0-9]+: ")

    def test_the_forms_of_the_grammar_are_accepted(self):
        self.accepted('x = ["gh", "api", f"repos/{repo}/pulls/{number}"]', "rest-get")
        self.accepted('x = ["gh", "api", f"repos/{repo}/pulls?state=open&head={head}&per_page=10"]', "rest-get")
        self.accepted('x = ["gh", "api", "-X", "POST", f"repos/{repo}/pulls", "--input", "-"]', "rest-write-input")
        self.accepted('x = ("gh", "api", "-X", "PATCH", f"repos/{repo}/pulls/{n}", "--input", "-")', "rest-write-input")
        self.accepted('x = ["gh", "api", "-X", "POST", f"repos/{repo}/issues/{n}/labels", "-f", f"labels[]={name}"]', "rest-write-field")
        self.accepted('x = ["gh", "api", "graphql", "-f", "query={ viewer { id } }", "-f", f"owner={o}", "-F", f"number={n}"]', "graphql")

    def test_pieces_added_with_plus_equals_are_read(self):
        self.accepted('''
            def call(cursor):
                argv = ["gh", "api", "graphql", "-f", "query=query { a }", "-F", f"number={1}"]
                if cursor:
                    argv += ["-f", f"after={cursor}"]
                return run(argv)
            ''', "graphql")
        self.refused('''
            def call(cursor):
                argv = ["gh", "api", "graphql", "-f", "query=query { a }"]
                if cursor:
                    argv += ["--paginate"]
                return run(argv)
            ''', "not in the grammar")

    def test_forms_that_the_grammar_lacks_are_refused(self):
        cases = {
            "an option": 'x = ["gh", "api", "--paginate", f"repos/{r}/pulls"]',
            "a method": 'x = ["gh", "api", "-X", "DELETE", f"repos/{r}", "--input", "-"]',
            "the merge method": 'x = ["gh", "api", "-X", "PUT", f"repos/{r}/pulls/{n}/merge", "--input", "-"]',
            "another command": 'x = ["gh", "pr", "create", "--draft"]',
            "a bare gh": 'x = ["gh"]',
            "a host": 'x = ["gh", "api", "https://api.example.org/repos/a/b"]',
            "a leading slash": 'x = ["gh", "api", "/repos/a/b"]',
            "a path that is not a repository": 'x = ["gh", "api", "user"]',
            "a path that is a variable": 'x = ["gh", "api", path]',
            "a dot-dot": 'x = ["gh", "api", "repos/a/../b"]',
            "a dot segment": 'x = ["gh", "api", "repos/a/./b"]',
            "an encoded dot-dot": 'x = ["gh", "api", "repos/a/%2e%2E/b"]',
            "a trailing dot-dot": 'x = ["gh", "api", "repos/a/b/.."]',
            "a write without a body": 'x = ["gh", "api", "-X", "POST", f"repos/{r}/pulls"]',
            "a body that is a file": 'x = ["gh", "api", "-X", "POST", f"repos/{r}/pulls", "--input", "body.json"]',
            "a computed field key": 'x = ["gh", "api", "graphql", "-f", "query=q", "-f", f"{k}=v"]',
            "a GraphQL document with a hole": 'x = ["gh", "api", "graphql", "-f", f"query={doc}"]',
            "a GraphQL call without a query": 'x = ["gh", "api", "graphql", "-f", "owner=a"]',
            "a field on a read": 'x = ["gh", "api", f"repos/{r}/pulls", "-f", "state=open"]',
            "an odd trailing option": 'x = ["gh", "api", "graphql", "-f", "query=q", "-f"]',
            "a raw field with a bad key": 'x = ["gh", "api", "graphql", "-f", "query=q", "-F", "1x=2"]',
            "a typed field that reads a file": 'x = ["gh", "api", "graphql", "-f", "query=q", "-F", "a=@/etc/passwd"]',
            "a typed field that reads a file, by name": 'x = ["gh", "api", "graphql", "-f", "query=q", "-F", f"a=@{name}"]',
            "a typed field that reads standard input": 'x = ["gh", "api", "graphql", "-f", "query=q", "-F", "a=@-"]',
        }
        for name, source in cases.items():
            with self.subTest(name):
                self.refused(source)

    def test_calls_the_scan_cannot_read_are_findings(self):
        cases = {
            "a starred element": ('x = ["gh", "api", *rest]', "starred"),
            "the string bound to a name": ('GH = "gh"\nx = [GH, "api", "repos/a/b"]', "bound to a name"),
            "an append": ('a = ["gh", "api", "repos/a/b"]\na.append("--paginate")', "cannot follow"),
            "an extend": ('a = ["gh", "api", "repos/a/b"]\na.extend(more)', "cannot follow"),
            "a plus equals of a variable": ('a = ["gh", "api", "repos/a/b"]\na += more', "cannot follow"),
            "an item assignment": ('a = ["gh", "api", "repos/a/b"]\na[1] = "pr"', "cannot follow"),
            "too many pieces": ('a = ["gh", "api", "repos/a/b"]\na += ["-f", "a=1"]\na += ["-f", "b=1"]\na += ["-f", "c=1"]\na += ["-f", "d=1"]', "pieces"),
            "a file that does not parse": ("def (:\n", "cannot be parsed"),
        }
        for name, (source, fragment) in cases.items():
            with self.subTest(name):
                self.refused(source, fragment)

    def test_a_comparison_with_the_string_is_not_a_command(self):
        self.accepted('if program == "gh":\n    pass\nname = shutil.which("gh")\n')

    def test_shell_scripts_that_start_gh_are_findings(self):
        self.refused("#!/usr/bin/env bash\nset -euo pipefail\ngh api repos/a/b\n", "shell or awk", name="run.sh")
        self.refused("#!/usr/bin/env bash\nx=$(gh pr list)\n", "shell or awk", name="run")
        self.refused("#!/bin/sh\nif true; then gh api x; fi\n", "shell or awk", name="run")
        self.accepted("#!/usr/bin/env bash\n# gh api is not called here\nRE='gh[pousr]_[A-Za-z0-9]+'\necho 'ghost'\n", name="run.sh")

    def test_findings_name_no_argument_text(self):
        findings, _ = self.scan('x = ["gh", "api", "--secret-looking-option-value", f"repos/{r}"]')
        self.assertEqual(len(findings), 1)
        self.assertNotIn("secret-looking", findings[0])

    def test_bytecode_is_not_scanned(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            (scripts / "__pycache__").mkdir(parents=True)
            (scripts / "__pycache__" / "x.py").write_text('x = ["gh", "pr"]', encoding="utf-8")
            self.assertEqual(gh_scan.scan(tmp, h.grammar()), ([], set()))


class GrammarSchemaTest(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gh-grammar.toml"
            path.write_text(text, encoding="utf-8")
            return gh_scan.load_grammar(path)

    def test_the_file_loads_and_is_closed(self):
        self.assertEqual({f["id"] for f in h.grammar()["form"]}, {"rest-get", "rest-write-input", "rest-write-field", "graphql"})
        base = h.GRAMMAR.read_text(encoding="utf-8")
        for name, mutated in {
            "an unknown top key": base + "\nsurprise = 1\n",
            "an unknown kind": base.replace("[kind.method]", "[kind.surprise]\nvalues = []\n[kind.method]"),
            "an unknown form key": base.replace('id = "rest-get"', 'id = "rest-get"\nsurprise = 1'),
            "an unknown token kind": base.replace('"{method}"', '"{verb}"'),
            "a duplicate id": base.replace('id = "rest-write-input"', 'id = "rest-get"'),
            "a form that does not start with api": base.replace('argv = ["api", "{path}"]', 'argv = ["pr", "{path}"]'),
            "a bad pattern": base.replace("pattern = 'query=.+'", "pattern = '('"),
            "a bad schema version": base.replace("schema_version = 1", "schema_version = 2"),
            "not TOML": "schema_version = [",
        }.items():
            with self.subTest(name), self.assertRaises(gh_scan.GrammarError):
                self.load(mutated)


if __name__ == "__main__":
    unittest.main()
