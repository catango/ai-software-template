"""The scenario file: its closed schema, and its declared edits of the throwaway template copy (T-30, edits part; plan row 10)."""
import copy
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

import e2e_helpers as h

sys.path.insert(0, str(h.ROOT / "template-dev" / "tests"))
import helpers  # noqa: E402

e2e_scenario = h.e2e_scenario


def production_values(tree):
    """The login and id that the template's own configuration names (what the run must not leave in the copy)."""
    text = (Path(tree) / "config" / "project.yaml").read_text(encoding="utf-8")
    found = {}
    for key in ("owner", "approver_login", "approver_id", "machine_login"):
        match = re.search(rf"^  {key}: \"?([^\"\n]+)\"?$", text, re.M)
        found[key] = match.group(1) if match else None
    return {value for value in found.values() if value}


class SchemaTest(unittest.TestCase):
    def setUp(self):
        self.data = h.scenario()

    def refused(self, mutate, fragment=None):
        data = copy.deepcopy(self.data)
        mutate(data)
        with self.assertRaises(e2e_scenario.ScenarioError) as caught:
            e2e_scenario.validate(data)
        if fragment:
            self.assertIn(fragment, str(caught.exception))

    def test_the_file_is_valid_and_loads(self):
        self.assertEqual(self.data["schema_version"], 1)
        self.assertEqual({f["script"] for f in self.data["form"]}, set(e2e_scenario.SCRIPTS))

    def test_an_unknown_key_is_refused_in_every_table(self):
        tables = {
            "root": lambda d: d,
            "copy": lambda d: d["copy"],
            "copy.edit": lambda d: d["copy"]["edit"][0],
            "violation": lambda d: d["violation"],
            "release": lambda d: d["release"],
            "release.edit": lambda d: d["release"]["edit"][1],
            "expected_sync": lambda d: d["expected_sync"],
            "form": lambda d: d["form"][0],
        }
        for name, get in tables.items():
            with self.subTest(table=name):
                self.refused(lambda d, get=get: get(d).update({"surprise": "x"}), "unknown key")

    def test_a_missing_key_is_refused_in_every_table(self):
        for name, get, key in (
            ("root", lambda d: d, "release"),
            ("copy", lambda d: d["copy"], "identity_files"),
            ("violation", lambda d: d["violation"], "expected_message"),
            ("release", lambda d: d["release"], "version"),
            ("expected_sync", lambda d: d["expected_sync"], "overwritten"),
            ("form", lambda d: d["form"][0], "args"),
        ):
            with self.subTest(table=name):
                self.refused(lambda d, get=get, key=key: get(d).pop(key), "missing key")

    def test_a_placeholder_must_be_known_for_its_field(self):
        self.refused(lambda d: d["copy"]["edit"][1].update({"with": "* @{pr}"}), "unknown placeholder")
        self.refused(lambda d: d["copy"]["edit"][1].update({"with": "* @{nobody}"}), "unknown placeholder")
        self.refused(lambda d: d["copy"]["edit"][1].update({"with": "* @{approver_login"}), "brace")
        self.refused(lambda d: d["form"][0]["args"].append("{version}"), "unknown placeholder")
        self.refused(lambda d: d["violation"].update({"expected_message": "{owner}"}), "unknown placeholder")
        self.refused(lambda d: d["violation"].update({"override_pr": "#12"}), "#{pr}")
        self.refused(lambda d: d["release"]["edit"][1].update({"line": "{version}"}), "unknown placeholder")

    def test_paths_stay_inside_the_tree(self):
        for bad in ("/etc/passwd", "../x", "a/../b", "a//b", "a\\b", "./a", ""):
            with self.subTest(path=bad):
                self.refused(lambda d, bad=bad: d["violation"].update({"path": bad}))

    def test_kinds_and_roles_are_closed(self):
        self.refused(lambda d: d["copy"]["edit"][0].update({"kind": "delete-file"}), "kind")
        self.refused(lambda d: d["release"]["edit"][1].update({"role": "removed"}), "role")
        self.refused(lambda d: d["copy"]["edit"][0].update({"kind": "append-line", "line": "x", "role": "overwritten"}), "second release")
        self.refused(lambda d: d["copy"]["edit"][0].update({"pattern": "("}), "regular expression")

    def test_the_cross_references_are_checked(self):
        self.refused(lambda d: d["release"].update({"version": d["copy"]["first_version"]}), "greater")
        self.refused(lambda d: d["copy"]["edit"].pop(0), "manifest")
        self.refused(lambda d: d["copy"].update({"identity_files": [".github/CODEOWNERS", "README.md", "config/project.yaml"]}), "no declared edit")
        self.refused(lambda d: d["release"]["edit"][2].update({"path": ".claude/rules/docs.md"}), "overridden")
        self.refused(lambda d: d["release"]["edit"][1].update({"path": d["violation"]["path"]}), "overwritten")
        self.refused(lambda d: d["expected_sync"].update({"overwritten": [".template/manifest.toml"]}), "overwritten")
        self.refused(lambda d: d["expected_sync"].update({"overrides_honoured": []}), "overrides_honoured")
        self.refused(lambda d: d["expected_sync"].update({"seeded_files_changed": ["README.md"]}), "empty")
        self.refused(lambda d: d["form"].append(dict(d["form"][0])), "unique")
        self.refused(lambda d: d["form"][0].update({"script": "gh"}), "script")

    def test_the_file_holds_no_identity(self):
        text = h.SCENARIO.read_text(encoding="utf-8")
        for value in production_values(h.ROOT):
            self.assertNotIn(value, text)
        self.assertIsNone(re.search(r"https?://|@[a-z0-9-]+\.[a-z]{2,}|\b\d{1,3}(\.\d{1,3}){3}\b", text))

    def test_a_file_that_is_not_toml_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scenario.toml"
            path.write_text("schema_version = [", encoding="utf-8")
            with self.assertRaises(e2e_scenario.ScenarioError):
                e2e_scenario.load(path)


class CopyEditsTest(unittest.TestCase):
    """The tree of the copy is the pinned commit plus the declared edits and nothing else."""

    def setUp(self):
        self.data = h.scenario()
        self.tmp = tempfile.TemporaryDirectory(prefix="e2e-copy-")
        self.addCleanup(self.tmp.cleanup)
        self.tree = helpers.export_template(Path(self.tmp.name) / "tree")
        self.before = helpers.snapshot(self.tree)

    def apply(self, edits=None, values=None):
        return e2e_scenario.apply_edits(self.tree, edits or self.data["copy"]["edit"], values or h.copy_values(self.data))

    def test_the_edits_change_exactly_the_declared_paths(self):
        declared = e2e_scenario.edited_paths(self.data["copy"]["edit"])
        self.assertEqual(self.apply(), declared)
        after = helpers.snapshot(self.tree)
        changed = sorted(p for p in after if after[p] != self.before.get(p))
        self.assertEqual(changed, declared)
        self.assertEqual(set(after), set(self.before))

    def test_each_edit_changes_its_file_and_keeps_the_mode(self):
        edits = self.data["copy"]["edit"]
        modes = {rel: os.stat(self.tree / rel).st_mode for rel in e2e_scenario.edited_paths(edits)}
        for number, edit in enumerate(edits):
            with self.subTest(number=number + 1, path=edit["path"]):
                before = (self.tree / edit["path"]).read_bytes()
                e2e_scenario.apply_edits(self.tree, [edit], h.copy_values(self.data))
                self.assertNotEqual((self.tree / edit["path"]).read_bytes(), before)
        for rel, mode in modes.items():
            self.assertEqual(os.stat(self.tree / rel).st_mode, mode, rel)

    def test_the_manifest_version_comes_from_first_version_and_the_second_from_the_release(self):
        self.assertEqual(h.copy_values(self.data)["version"], self.data["copy"]["first_version"])
        self.assertEqual(h.release_values(self.data)["version"], self.data["release"]["version"])
        self.apply()
        manifest = (self.tree / e2e_scenario.MANIFEST).read_text(encoding="utf-8")
        self.assertIn(f'\nversion = "{self.data["copy"]["first_version"]}"\n', manifest)
        self.assertNotIn(f'version = "{self.data["release"]["version"]}"', manifest)
        # a version that is not the scenario's is a different file: nothing else writes the line
        other = {**h.copy_values(self.data), "version": "9.9.9"}
        e2e_scenario.apply_edits(self.tree, [self.data["copy"]["edit"][0]], other)
        self.assertIn('\nversion = "9.9.9"\n', (self.tree / e2e_scenario.MANIFEST).read_text(encoding="utf-8"))

    def test_no_identity_file_keeps_a_production_login_or_id(self):
        production = production_values(self.tree)
        self.assertTrue(production, "the template's configuration names an owner, an approver, and a machine account")
        identity = self.data["copy"]["identity_files"]
        for rel in identity:
            text = (self.tree / rel).read_text(encoding="utf-8")
            self.assertTrue(any(value in text for value in production), f"{rel} names the template's identity before the edits")
        self.apply()
        for rel in identity:
            text = (self.tree / rel).read_text(encoding="utf-8")
            for value in production:
                self.assertNotIn(value, text, rel)
            self.assertTrue(any(value in text for value in h.VALUES.values()), rel)

    def test_the_edited_identity_files_still_parse_as_the_test_approver(self):
        self.apply()
        codeowners = (self.tree / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
        self.assertEqual(codeowners, f"* @{h.VALUES['approver_login']}\n")
        config = (self.tree / "config" / "project.yaml").read_text(encoding="utf-8")
        self.assertIn(f'  approver_login: "{h.VALUES["approver_login"]}"\n', config)
        self.assertIn(f"  approver_id: {h.VALUES['approver_id']}\n", config)

    def test_an_edit_that_matches_no_line_or_many_lines_or_nothing_new_is_refused(self):
        def edit(pattern, with_text):
            return [{"path": "config/project.yaml", "kind": "replace-line", "pattern": pattern, "with": with_text}]
        for pattern, with_text, fragment in (("no such line", "x", "0 lines"), (r"  [a-z_]+: .*", "x", "lines, not 1"),
                                             (r"  owner: .*", "  owner: \"{owner}\"", "nothing")):
            with self.subTest(pattern=pattern), self.assertRaises(e2e_scenario.ScenarioError) as caught:
                text = (self.tree / "config" / "project.yaml").read_text(encoding="utf-8")
                self.apply(edit(pattern, with_text), {**h.copy_values(self.data), "owner": re.search(r'  owner: "(.*)"', text).group(1)})
            self.assertIn(fragment, str(caught.exception))

    def test_a_missing_value_and_a_missing_file_are_refused(self):
        with self.assertRaises(e2e_scenario.ScenarioError):
            self.apply(values={"version": "0.0.1"})
        with self.assertRaises(e2e_scenario.ScenarioError):
            self.apply([{"path": "no/such/file", "kind": "replace-line", "pattern": "x", "with": "y"}])

    def test_the_violation_and_the_release_edit_owned_files_only(self):
        manifest = helpers.template_manifest.parse_manifest((h.ROOT / e2e_scenario.MANIFEST).read_text(encoding="utf-8"))
        paths = [self.data["violation"]["path"], *e2e_scenario.edited_paths(self.data["release"]["edit"])]
        for rel in paths:
            self.assertEqual(manifest.classify(rel), ["owned"], rel)
        for rel in self.data["copy"]["identity_files"]:
            self.assertEqual(manifest.classify(rel), ["seeded"], rel)

    def test_the_release_edits_apply_to_the_copy(self):
        self.apply()
        changed = e2e_scenario.apply_edits(self.tree, self.data["release"]["edit"], h.release_values(self.data))
        self.assertEqual(changed, e2e_scenario.edited_paths(self.data["release"]["edit"]))
        manifest = (self.tree / e2e_scenario.MANIFEST).read_text(encoding="utf-8")
        self.assertIn(f'\nversion = "{self.data["release"]["version"]}"\n', manifest)

    def test_a_link_on_the_path_is_refused_and_nothing_outside_the_tree_is_written(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "f.txt").write_text("line\n", encoding="utf-8")
        (self.tree / "link").symlink_to(outside, target_is_directory=True)
        (self.tree / "filelink").symlink_to(outside / "f.txt")
        (self.tree / "real").mkdir()
        (self.tree / "real" / "inner").symlink_to(outside, target_is_directory=True)
        for rel in ("link/f.txt", "filelink", "real/inner/f.txt"):
            with self.subTest(path=rel), self.assertRaises(e2e_scenario.ScenarioError) as caught:
                e2e_scenario.apply_edits(self.tree, [{"path": rel, "kind": "append-line", "line": "x", "role": "overwritten"}], {})
            self.assertIn("link", str(caught.exception))
        self.assertEqual((outside / "f.txt").read_text(encoding="utf-8"), "line\n")

    def test_a_value_that_is_not_what_its_name_allows_is_refused(self):
        edit = [self.data["copy"]["edit"][2]]  # the owner line of config/project.yaml
        before = (self.tree / "config" / "project.yaml").read_bytes()
        bad = ['a"\n  approver_login: "evil', "a\nb", "a\x00b", 'a"b', "a\\b", "", "a b", "-a", "a" * 40, "a/b"]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(e2e_scenario.ScenarioError):
                self.apply(edit, {**h.copy_values(self.data), "owner": value})
        for name, value in (("approver_id", "12\n"), ("approver_id", "0"), ("approver_id", "1x"), ("version", "1.2"), ("version", "1.2.3\n"),
                            ("approver_login", "a\n"), ("machine_login", 'x"')):
            with self.subTest(name=name, value=value), self.assertRaises(e2e_scenario.ScenarioError):
                e2e_scenario.substitute("{%s}" % name, {name: value}, e2e_scenario.COPY_VALUES)
        self.assertEqual((self.tree / "config" / "project.yaml").read_bytes(), before)

    def test_the_values_of_the_forms_are_checked_too(self):
        good = {"config": "/tmp/x/config.toml", "commit": "0" * 40, "item": "1", "pr": "12", "thread": "PRRT_a1", "tag": "v0.0.2"}
        for name, value in good.items():
            self.assertEqual(e2e_scenario.substitute("{%s}" % name, good, e2e_scenario.FORM_VALUES), value)
        for name, value in (("commit", "0" * 39), ("commit", "G" * 40), ("pr", "0"), ("pr", "1 2"), ("thread", "x"), ("tag", "0.0.2"),
                            ("tag", "v0.0.2\n"), ("config", "a\nb"), ("item", 'a"b'), ("item", "")):
            with self.subTest(name=name, value=value), self.assertRaises(e2e_scenario.ScenarioError):
                e2e_scenario.substitute("{%s}" % name, {**good, name: value}, e2e_scenario.FORM_VALUES)


if __name__ == "__main__":
    unittest.main()
