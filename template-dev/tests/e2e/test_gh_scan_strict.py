"""What the `gh` scan refuses to guess (T-27, grammar part; plan row 10): argument lists that are extended or rebuilt, `gh` at any position or in
shell text, and files the scan cannot read. Each case is one small tree with one call."""
import tempfile
import textwrap
import unittest
from pathlib import Path

import e2e_helpers as h

gh_scan = h.gh_scan


class StrictFixtures(unittest.TestCase):
    def scan(self, source, name="tool.py"):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "scripts" / name
            target.parent.mkdir(parents=True)
            target.write_text(textwrap.dedent(source), encoding="utf-8")
            return gh_scan.scan(tmp, h.grammar())

    def accepted(self, source, form=None):
        findings, used = self.scan(source)
        self.assertEqual(findings, [], source)
        if form:
            self.assertIn(form, used)

    def refused(self, source):
        findings, _ = self.scan(source)
        self.assertTrue(findings, source)
        for finding in findings:
            self.assertRegex(finding, r"^scripts/tool\.py:[0-9]+: ")

    def test_an_argument_list_that_is_extended_in_a_way_the_scan_cannot_read_is_a_finding(self):
        base = 'argv = ["gh", "api", "repos/a/b"]\n'
        cases = {
            "a rebinding with plus": base + 'argv = argv + ["--paginate"]\nrun(argv)',
            "a rebinding with a starred list": base + 'argv = [*argv, "--paginate"]\nrun(argv)',
            "a rebinding to another list": base + 'argv = ["gh", "pr", "merge", "1"]\nrun(argv)',
            "a loop target of the same name": base + 'for argv in other:\n    run(argv)',
            "a deletion": base + "del argv",
            "a copy into another name": base + 'other = argv\nother.append("--paginate")',
            "a concatenation into another name": base + 'cmd = argv + ["--paginate"]\nrun(cmd)',
            "a starred use": base + 'run([*argv, "--paginate"])',
            "an indexed use": base + "run(argv[:2])",
            "a return": base + "return argv",
            "a concatenation at the call": 'subprocess.run(["gh", "api", "repos/a/b"] + opts)',
            "a concatenation into a name": 'cmd = ["gh", "api", "repos/a/b"] + opts\nrun(cmd)',
            "a left concatenation": 'subprocess.run(opts + ["gh", "api", "repos/a/b"])',
            "a returned literal": 'def f():\n    return ["gh", "api", "repos/a/b"]',
            "a literal in a list": 'x = [["gh", "api", "repos/a/b"]]',
            "a multiplied literal": 'run(["gh", "api", "repos/a/b"] * 1)',
            "a prefix list": 'prefix = ["gh"]\nrun([*prefix, "api", "repos/a/b"])',
        }
        for name, source in cases.items():
            with self.subTest(name):
                self.refused(source)

    def test_gh_at_any_position_or_in_shell_text_is_a_finding(self):
        cases = {
            "after timeout": 'run(["timeout", "30", "gh", "pr", "merge", "1"])',
            "after env": 'run(["env", "X=1", "gh", "api", "repos/a/b"])',
            "second element": 'run(["x", "gh"])',
            "in a shell list": 'run(["sh", "-c", "gh pr merge 1"])',
            "in a shell list after other words": 'run(["bash", "-c", "cd x && gh pr merge 1"])',
            "in os.system": 'os.system("gh pr merge 1")',
            "in os.popen": 'os.popen("true; gh api repos/a/b")',
            "with shell=True": 'subprocess.run("echo x | gh pr merge 1", shell=True)',
            "an f-string with shell=True": 'subprocess.run(f"gh pr merge {n}", shell=True)',
            "a computed shell command": "os.system(command)",
            "a computed shell element": 'run(["sh", "-c", command])',
            "a computed command with shell=True": "subprocess.run(command, shell=True)",
            "concatenated": 'run("g" + "gh")',
            "bound to a name in a class": 'class A:\n    PROGRAM = "gh"',
            "a returned name": 'def f():\n    return "gh"',
        }
        for name, source in cases.items():
            with self.subTest(name):
                self.refused(source)

    def test_data_and_messages_that_mention_gh_are_not_commands(self):
        for source in (
            'if program == "gh":\n    pass',
            'if program != "gh" and kind in ("gh", "curl"):\n    pass',
            'if texts[0] in ["gh", "git"]:\n    pass',
            'name = shutil.which("gh")',
            'self.http(path, line, args, "gh")',
            'self.add(path, line, "gh api without a literal endpoint")',
            'raise ApiError("gh failed")',
            'RULES = {"gh": 1}',
            '"""Docstring: gh api repos/a/b and gh pr merge are described here."""\nx = 1',
            'subprocess.run(["git", "status"], shell=False)',
            'os.system("echo hello")',
            'run(["sh", "-c", "echo hello"])',
            'run(["bash", "script.sh"])',
        ):
            with self.subTest(source):
                self.accepted(source)

    def test_a_name_may_hold_a_gh_list_in_each_branch(self):
        self.accepted(
            """
            def call(ref):
                if ref is None:
                    path = ["gh", "api", f"repos/{repo}/contents/a"]
                else:
                    path = ["gh", "api", f"repos/{repo}/contents/a?ref={ref}"]
                return run(path)
            """, "rest-get")
        self.refused(
            """
            def call(ref):
                if ref is None:
                    path = ["gh", "api", f"repos/{repo}/contents/a"]
                else:
                    path = ["gh", "pr", "merge"]
                return run(path)
            """)

    def test_a_typed_field_may_be_a_number_and_a_raw_field_may_start_with_at(self):
        self.accepted('x = ["gh", "api", "graphql", "-f", "query=q", "-F", f"number={n}", "-F", "b=1"]', "graphql")
        self.accepted('x = ["gh", "api", "graphql", "-f", "query=q", "-f", "a=@not-a-file"]', "graphql")


class FileFixtures(unittest.TestCase):
    def test_files_the_scan_cannot_read_are_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            (scripts / "sub").mkdir(parents=True)
            (scripts / "latin.py").write_bytes(b"x = '\xe9'\n")
            (scripts / "binary.dat").write_bytes(b"\xff\xfe\x00")
            (scripts / "notes.md").write_text("gh api repos/a/b\n", encoding="utf-8")
            (scripts / "tool").write_text("#!/usr/bin/env perl\nsystem('gh pr merge 1');\n", encoding="utf-8")
            (scripts / "real.py").write_text("x = 1\n", encoding="utf-8")
            (scripts / "filelink.py").symlink_to(scripts / "real.py")
            (scripts / "dirlink").symlink_to(scripts / "sub", target_is_directory=True)
            findings, _ = gh_scan.scan(tmp, h.grammar())
            by_file = {f.split(":")[0]: f for f in findings}
            self.assertEqual(sorted(by_file), ["scripts/binary.dat", "scripts/dirlink", "scripts/filelink.py", "scripts/latin.py",
                                               "scripts/notes.md", "scripts/tool"])
            self.assertIn("UTF-8", by_file["scripts/latin.py"])
            self.assertIn("UTF-8", by_file["scripts/binary.dat"])
            self.assertIn("link", by_file["scripts/filelink.py"])
            self.assertIn("link", by_file["scripts/dirlink"])
            self.assertIn("kind", by_file["scripts/notes.md"])
            self.assertIn("kind", by_file["scripts/tool"])

    def test_toml_data_and_awk_scripts_are_the_kinds_of_the_real_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            (scripts / "data.toml").write_text('commands = ["gh pr merge", "gh api"]\n', encoding="utf-8")
            (scripts / "ok.awk").write_text("# gh api is only mentioned\n{ print $1 }\n", encoding="utf-8")
            self.assertEqual(gh_scan.scan(tmp, h.grammar()), ([], set()))
            (scripts / "bad.awk").write_text('BEGIN { system("gh pr merge 1") }\n', encoding="utf-8")
            findings, _ = gh_scan.scan(tmp, h.grammar())
            self.assertEqual(len(findings), 1)
            self.assertIn("scripts/bad.awk:1", findings[0])

    def test_the_real_tree_has_no_link_and_only_the_known_kinds(self):
        for path in (h.ROOT / "scripts").rglob("*"):
            if "__pycache__" not in path.parts:
                self.assertFalse(path.is_symlink(), path)
                if path.is_file():
                    self.assertIn(path.suffix, (".py", ".sh", ".awk", ".toml", ""), path)


if __name__ == "__main__":
    unittest.main()
