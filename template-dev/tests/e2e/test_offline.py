"""The scenario offline (T-31, plan row 10; design 15.9 "Scenario offline").

One story, run once: a throwaway template copy is built from this checkout with the declared edits (version 0.0.1), a project is generated from
it with the scenario's forms, and then the scenario plays on that tree without GitHub:

* the gate passes on the generated tree (the dry run of design section 12 (a));
* the known violation fails `owned-drift` with the message the scenario expects, and only that check; the override entry clears it;
* the second release is made after the project exists; `template-sync` (the repository's own copy, against local git repositories, through
  its `--fixture` option) gives the expected plan: the overwritten files, the honoured override, no seeded file; its branch passes the gate;
* after the merge a second run changes nothing, and a downgrade is refused.

Needs the gate tools on PATH (CI installs them from the CI manifest, like the `generate` job); a missing tool fails the test."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import e2e_helpers as h

sys.path.insert(0, str(h.ROOT / "template-dev" / "tests" / "sync"))
import syncfx as fx  # noqa: E402
from template_sync import state as state_module  # noqa: E402

e2e_scenario = h.e2e_scenario
PR_NUMBER = "7"


def plan_sections(output):
    """{heading: [paths]} of a template-sync plan: a line `Heading (n):` followed by indented paths."""
    sections, current = {}, None
    for line in output.splitlines():
        header = re.fullmatch(r"(.+?) \((\d+)\):", line)
        if header:
            current = sections.setdefault(header.group(1), [])
        elif line.startswith("  ") and current is not None:
            current.append(line.strip())
        else:
            current = None
    return sections


class Story:
    """Plays the scenario once and records what each step did."""

    def __init__(self, scratch):
        self.scratch = Path(scratch)
        self.data = h.scenario()
        self.results = {}
        self.forms = {f["id"]: f for f in self.data["form"]}
        (self.scratch / "home").mkdir()
        self.run()

    # -- helpers
    def env(self, **extra):
        env = fx.env({"HOME": str(self.scratch / "home"), "PYTHONDONTWRITEBYTECODE": "1", "XDG_CACHE_HOME": str(self.scratch / "home" / "cache")})
        env.update(extra)
        return env

    def gate(self, *args, head_ref=None, actions=False):
        extra = {"GATE_HEAD_REF": head_ref} if head_ref else {}
        if actions:
            extra["GITHUB_ACTIONS"] = "true"  # as in CI: the gate also writes the annotations that the platform's S7.2 reads
        done = subprocess.run(["./scripts/quality-gate.sh", "--strict", *args], cwd=self.tree, capture_output=True, text=True, env=self.env(**extra))
        failed = set(re.findall(r"^FAIL (\S+)", done.stdout, re.M))
        return {"rc": done.returncode, "out": done.stdout, "err": done.stderr, "failed": failed}

    def script(self, name, form_id, values, tree=None, extra=()):
        tree = Path(tree or self.tree)
        args = e2e_scenario.render_form(self.forms[form_id], values)
        command = [sys.executable, "-B", str(tree / "scripts" / name), *args, *extra]
        done = subprocess.run(command, cwd=tree, capture_output=True, text=True, env=self.env())
        return {"rc": done.returncode, "out": done.stdout, "err": done.stderr}

    def git(self, *args):
        return fx.git(self.tree, *args)

    def sync(self, form_id, **values):
        return self.script("template-sync", form_id, values, extra=("--fixture", str(self.remotes)))

    # -- the story
    def run(self):
        data, scratch = self.data, self.scratch
        first, second = data["copy"]["first_version"], data["release"]["version"]
        values = h.copy_values(data)

        # the copy: this checkout with the declared edits, version 0.0.1, tagged
        self.remotes = scratch / "remotes"
        self.copy = self.remotes / fx.SOURCE
        fx.base.export_template(self.copy)
        before = fx.base.snapshot(self.copy)
        fx.git(self.copy, "init", "-q", "-b", "main")
        edited = e2e_scenario.apply_edits(self.copy, data["copy"]["edit"], values)
        after = fx.base.snapshot(self.copy)
        self.results["copy_changed"] = sorted(p for p in after if after[p] != before.get(p))
        self.results["copy_declared"] = edited
        self.first_commit = fx.commit(self.copy, "first release")
        fx.set_tag(self.copy, f"v{first}", self.first_commit)

        # the project, generated from the tag with the scenario's forms
        self.tree = fx.archive(self.copy, f"v{first}", scratch / "project")
        form_values = {"config": str(fx.CONFIG), "commit": self.first_commit}
        snapshot = fx.base.snapshot(self.tree)
        self.results["init_dry"] = self.script("initialize-project", "init-dry-run", form_values)
        self.results["init_dry"]["unchanged"] = fx.base.snapshot(self.tree) == snapshot
        self.results["init"] = self.script("initialize-project", "init", form_values)
        fx.git(self.tree, "init", "-q", "-b", "main")
        fx.commit(self.tree, "initial")
        self.results["gate_before"] = self.gate()
        self.results["gate_before"]["clean"] = fx.git(self.tree, "status", "--porcelain", "--untracked-files=all") == ""

        # the known violation, then its override
        violation = data["violation"]
        self.git("checkout", "-q", "-b", violation["branch"])
        fx.edit(self.tree, violation["path"], lambda text: text + violation["add_line"] + "\n")
        fx.commit(self.tree, "change an owned file")
        self.results["violation"] = self.gate("--base", "main", head_ref=violation["branch"], actions=True)
        entry = (f'\n[[override]]\npath = "{violation["path"]}"\nreason = "{violation["override_reason"]}"\n'
                 f'pr = "{e2e_scenario.substitute(violation["override_pr"], {"pr": PR_NUMBER}, ("pr",))}"\n')
        fx.write(self.tree, ".template/overrides.toml", entry)
        fx.commit(self.tree, "declare the override")
        self.results["override"] = self.gate("--base", "main", head_ref=violation["branch"])
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", violation["branch"])

        # the second release, made after the project exists
        e2e_scenario.apply_edits(self.copy, data["release"]["edit"], h.release_values(data))
        second_commit = fx.commit(self.copy, "second release")
        fx.set_tag(self.copy, f"v{second}", second_commit)
        self.results["second_commit"] = second_commit

        # template-sync: lag, dry run, real run
        tag = {"tag": f"v{second}"}
        self.results["check_before"] = self.sync("sync-check")
        head, snapshot = self.git("rev-parse", "HEAD"), fx.base.snapshot(self.tree)
        self.results["dry"] = self.sync("sync-dry-run", **tag)
        self.results["dry"]["unchanged"] = fx.base.snapshot(self.tree) == snapshot and self.git("rev-parse", "HEAD") == head
        main_files = fx.base.snapshot(self.tree)
        self.results["sync"] = self.sync("sync", **tag)
        self.results["sync"]["branch"] = self.git("rev-parse", "--abbrev-ref", "HEAD").strip()
        self.results["sync"]["changed"] = sorted(self.git("diff", "--name-only", "main", "HEAD").split())
        record = self.remotes / "created-pr.json"
        self.results["sync"]["pr"] = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
        sync_files = fx.base.snapshot(self.tree)
        self.results["sync"]["files_changed"] = sorted(p for p in sync_files if sync_files[p] != main_files.get(p)) + sorted(set(main_files) - set(sync_files))
        self.results["gate_sync"] = self.gate("--base", "main", head_ref=self.results["sync"]["branch"])
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", self.results["sync"]["branch"])

        # after the merge: up to date, a second run changes nothing, a downgrade is refused
        self.results["check_after"] = self.sync("sync-check")
        head, snapshot, branches = self.git("rev-parse", "HEAD"), fx.base.snapshot(self.tree), self.git("branch", "--list")
        self.results["again"] = self.sync("sync", **tag)
        self.results["again"]["unchanged"] = (self.git("rev-parse", "HEAD") == head and fx.base.snapshot(self.tree) == snapshot
                                              and self.git("branch", "--list") == branches
                                              and self.git("status", "--porcelain", "--untracked-files=all") == "")
        self.results["downgrade"] = self.sync("sync", tag=f"v{first}")
        self.results["downgrade"]["unchanged"] = (self.git("rev-parse", "HEAD") == head and fx.base.snapshot(self.tree) == snapshot
                                                  and self.git("branch", "--list") == branches)
        self.results["state"] = state_module.parse(fx.read(self.tree, ".template/state.toml").decode())
        manifest = fx.base.template_manifest.parse_manifest(fx.read(self.tree, ".template/manifest.toml").decode())
        seeded = [p for p in main_files if manifest.classify(p) == ["seeded"] and p != ".template/state.toml"]
        self.results["seeded"] = {"count": len(seeded), "changed": [p for p in seeded if sync_files.get(p) != main_files[p]]}


class ScenarioOfflineTest(unittest.TestCase):
    story = None

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="e2e-offline-")
        cls.addClassCleanup(tmp.cleanup)
        cls.story = Story(tmp.name)
        cls.r = cls.story.results
        cls.data = cls.story.data

    def assertGatePassed(self, result, name):
        if result["rc"] == 3:
            self.fail(f"{name}: a gate tool is missing ({result['err'].strip() or result['out'].strip()[-300:]})")
        self.assertEqual(result["rc"], 0, f"{name}: {result['out'][-1500:]}")
        self.assertEqual(result["failed"], set(), name)

    def test_the_declared_edits_are_all_that_the_copy_changed(self):
        self.assertEqual(self.r["copy_changed"], self.r["copy_declared"])
        self.assertEqual(self.r["copy_declared"], e2e_scenario.edited_paths(self.data["copy"]["edit"]))

    def test_the_project_is_generated_with_the_forms_of_the_scenario(self):
        self.assertEqual(self.r["init_dry"]["rc"], 0, self.r["init_dry"]["err"])
        self.assertTrue(self.r["init_dry"]["unchanged"])
        self.assertEqual(self.r["init"]["rc"], 0, self.r["init"]["err"])
        self.assertEqual(self.r["state"].source, fx.SOURCE)

    def test_the_gate_passes_on_the_generated_tree(self):
        self.assertGatePassed(self.r["gate_before"], "gate before")
        self.assertTrue(self.r["gate_before"]["clean"], "the gate leaves the repository as it was")

    def test_the_known_violation_fails_owned_drift_with_the_expected_message(self):
        violation, result = self.data["violation"], self.r["violation"]
        self.assertEqual(result["rc"], 1, result["out"][-1500:])
        self.assertEqual(result["failed"], {violation["check"]}, result["out"][-1500:])
        message = e2e_scenario.substitute(violation["expected_message"], {"path": violation["path"]}, ("path",))
        self.assertIn(message, result["out"])

    def test_the_known_violation_is_also_an_annotation_of_the_gate_in_actions(self):
        violation, result = self.data["violation"], self.r["violation"]
        message = e2e_scenario.substitute(violation["expected_message"], {"path": violation["path"]}, ("path",))
        self.assertIn(f"::error file={violation['path']},line=1::{message}\n", result["out"], result["out"][-1500:])
        self.assertEqual(result["out"].count("::error"), 1, "one finding, one annotation")

    def test_the_override_entry_clears_the_violation(self):
        self.assertGatePassed(self.r["override"], "gate with the override")

    def test_the_sync_from_the_first_to_the_second_version_gives_the_expected_plan(self):
        expected = self.data["expected_sync"]
        self.assertEqual(self.r["check_before"]["rc"], 0, self.r["check_before"]["err"])
        self.assertIn("behind by 1 release", self.r["check_before"]["out"])
        for name in ("dry", "sync"):
            with self.subTest(name):
                self.assertEqual(self.r[name]["rc"], 0, self.r[name]["err"] + self.r[name]["out"])
                self.assertEqual(plan_sections(self.r[name]["out"]),
                                 {"Owned files changed by the template": expected["overwritten"], "Overrides honoured": expected["overrides_honoured"]})
        self.assertTrue(self.r["dry"]["unchanged"], "the dry run writes nothing")
        self.assertIn(f"dry run v{self.data['copy']['first_version']} -> v{self.data['release']['version']}: "
                      f"{len(expected['overwritten'])} file(s), {len(expected['overrides_honoured'])} override(s)", self.r["dry"]["out"])

    def test_the_sync_changes_the_overwritten_files_the_state_and_nothing_else(self):
        sync, expected = self.r["sync"], self.data["expected_sync"]
        self.assertEqual(sync["branch"], f"template-sync/v{self.data['release']['version']}")
        self.assertEqual(sync["changed"], sorted([*expected["overwritten"], ".template/state.toml"]))
        self.assertEqual(sync["files_changed"], sync["changed"])
        self.assertNotIn(self.data["violation"]["path"], sync["changed"], "the overridden file is the project's")
        self.assertGreater(self.r["seeded"]["count"], 5)
        self.assertEqual(self.r["seeded"]["changed"], self.data["expected_sync"]["seeded_files_changed"])
        pr = sync["pr"]
        self.assertIs(pr["draft"], True)
        self.assertEqual(pr["head"], sync["branch"])
        self.assertIn(self.data["violation"]["path"], pr["body"], "the honoured override is listed in the body")

    def test_the_sync_branch_passes_the_gate(self):
        self.assertGatePassed(self.r["gate_sync"], "gate on the sync branch")

    def test_after_the_merge_the_project_is_up_to_date_and_a_second_run_changes_nothing(self):
        self.assertIn("up to date", self.r["check_after"]["out"])
        self.assertEqual(self.r["again"]["rc"], 0, self.r["again"]["err"])
        self.assertIn("nothing to do", self.r["again"]["out"].lower())
        self.assertTrue(self.r["again"]["unchanged"])
        self.assertEqual(self.r["state"].version, self.data["release"]["version"])
        self.assertEqual(self.r["state"].commit, self.r["second_commit"])
        self.assertEqual(dict(self.r["state"].overrides), {self.data["violation"]["path"]: "override"})

    def test_a_downgrade_is_refused(self):
        result = self.r["downgrade"]
        self.assertEqual(result["rc"], 1, result["out"] + result["err"])
        self.assertIn("downgrade", result["out"] + result["err"])
        self.assertTrue(result["unchanged"])


if __name__ == "__main__":
    unittest.main()
