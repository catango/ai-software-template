"""A release that ships seeded files its manifest already named (`.github/dependabot.yml`, `.github/CODEOWNERS`, `SECURITY.md`) reaches a
project generated before the release: written once, never over a copy of the project, with `CODEOWNERS` made for the project's own
approver, and the result passes TC-1 and `owned-drift`.

The template here has its own three versions: A has the manifest patterns but not the three files (the state before they were seeded), B
adds them, C changes an owned file. Projects are generated from A or B by `scripts/initialize-project` with the second fixture configuration.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import syncfx
from syncfx import base, git, read, write

from pr_contract import markdown, template_rules  # noqa: E402
from test_sync_apply import _GitClient, _Pr, changed_files  # noqa: E402

THREE = (".github/dependabot.yml", ".github/CODEOWNERS", "SECURITY.md")
TEMPLATE_LINE = b"* @template-approver\n"  # what B ships: the approver of the template, not of any project
SYNC_FILES = {".template/state.toml", ".template/manifest.toml"}  # every sync writes both: the manifest carries the version
PROJECT_LINE = b"* @example-lead\n"  # approver_login of the second fixture configuration
PREVIOUS = Path(__file__).resolve().parent / "previous"
_cache = {}


def _template():
    """(directory that holds `<owner>/<name>`, {name: commit}) of a template with the versions A, B and C. Do not modify it."""
    if "template" not in _cache:
        scratch = Path(tempfile.mkdtemp(prefix="template-sync-seeded-"))
        _cache["scratch"] = scratch
        repo = scratch / "remotes" / syncfx.SOURCE
        base.export_template(repo)
        git(repo, "init", "-q", "-b", "main")
        write(repo, THREE[1], TEMPLATE_LINE)
        shipped = {rel: read(repo, rel) for rel in THREE}
        for rel in THREE:
            (repo / rel).unlink()
        syncfx.set_version(repo, "1.0.0")
        shas = {"A": syncfx.commit(repo, "A")}
        syncfx.set_tag(repo, "v1.0.0", shas["A"])
        for rel, data in shipped.items():
            write(repo, rel, data)
        syncfx.set_version(repo, "1.1.0")
        shas["B"] = syncfx.commit(repo, "B")
        syncfx.set_tag(repo, "v1.1.0", shas["B"])
        syncfx.edit(repo, ".claude/rules/bash.md", lambda t: t + "- A line that only version C has.\n")
        syncfx.set_version(repo, "1.2.0")
        shas["C"] = syncfx.commit(repo, "C")
        syncfx.set_tag(repo, "v1.2.0", shas["C"])
        git(repo, "repack", "-a", "-d", "-q")
        _cache["template"] = (scratch / "remotes", shas)
    return _cache["template"]


def tearDownModule():
    if "scratch" in _cache:
        shutil.rmtree(_cache["scratch"], True)


class Case(unittest.TestCase):
    """A private copy of the template history and a project generated from one of its tags."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="template-sync-seeded-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        root, self.shas = _template()
        self.remotes = self.tmp / "remotes"
        self.remote = self.remotes / syncfx.SOURCE
        shutil.copytree(root / syncfx.SOURCE / ".git", self.remote / ".git", symlinks=True)
        self.tree = self.tmp / "project"

    def generate(self, tag="v1.0.0", commit="A", old_project=True, previous_sync=False):
        """The project: generated from `tag`; `old_project` removes the CODEOWNERS that this checkout's initialize-project writes, as a
        project generated before it did that has none."""
        syncfx.archive(self.remote, tag, self.tree)
        if previous_sync:
            # the project's own sync script is the one from before the seeded files; init then records its hashes as the owned files
            for source in sorted(PREVIOUS.rglob("*.fixture")):
                target = self.tree / "scripts" / ("template-sync" if source.parent == PREVIOUS else f"lib/template_sync/{source.name}")
                target = target.with_suffix("") if target.suffix == ".fixture" else target
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                target.chmod(0o755 if target.name == "template-sync" else 0o644)
        args = ["--template-commit", self.shas[commit]] if commit else []
        done = base.run_init(self.tree, syncfx.CONFIG, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        if old_project and (self.tree / THREE[1]).exists():
            (self.tree / THREE[1]).unlink()
        git(self.tree, "init", "-q", "-b", "main")
        self.before = syncfx.commit(self.tree, "initial")

    def reset_project(self):
        shutil.rmtree(self.tree, ignore_errors=True)
        (self.remotes / "created-pr.json").unlink(missing_ok=True)

    def run_sync(self, *args):
        command = [sys.executable, "-B", str(self.tree / "scripts" / "template-sync"), *args, "--fixture", str(self.remotes)]
        return subprocess.run(command, cwd=self.tree, capture_output=True, text=True, env=syncfx.env())

    def body(self):
        return json.loads((self.remotes / "created-pr.json").read_text())["body"]


class NewSeededFilesAreAdded(Case):
    def setUp(self):
        super().setUp()
        self.generate()
        self.assertFalse(any((self.tree / rel).exists() for rel in THREE))
        self.done = self.run_sync("v1.1.0")

    def test_the_sync_succeeds_and_lists_the_three_files(self):
        self.assertEqual(self.done.returncode, 0, self.done.stderr + self.done.stdout)
        for rel in THREE:
            self.assertIn(rel, self.done.stdout)

    def test_dependabot_and_security_are_the_files_of_the_tag(self):
        tag_tree = syncfx.archive(self.remote, "v1.1.0", self.tmp / "b-tree")
        for rel in (THREE[0], THREE[2]):
            self.assertEqual(read(self.tree, rel), read(tag_tree, rel), rel)

    def test_codeowners_names_the_approver_of_the_project_and_not_the_one_of_the_tag(self):
        self.assertEqual(read(self.tree, THREE[1]), PROJECT_LINE)
        self.assertNotIn(b"template-approver", read(self.tree, THREE[1]))

    def test_the_sync_commit_holds_the_three_files_and_the_new_state(self):
        names = set(git(self.tree, "diff", "--name-only", self.before, "HEAD").splitlines())
        self.assertEqual(names, {*THREE, *SYNC_FILES})

    def test_the_body_lists_them_under_changed_files_by_class_and_the_result_passes_tc_1(self):
        parsed = markdown.parse(self.body())
        for rel in THREE:
            self.assertIn(rel, parsed.sections["Changed files by class"])
        files = changed_files(self.tree, self.before, "HEAD")
        self.assertEqual({f.path for f in files} - SYNC_FILES, set(THREE))
        self.assertEqual({f.status for f in files}, {"added", "modified"})
        pr = _Pr(self.before, git(self.tree, "rev-parse", "HEAD").strip(), "template-sync/v1.1.0")
        found = template_rules.check_template_sync(pr, files, _GitClient(self.tree), parsed)
        self.assertEqual([v.message for v in found], [])

    def test_tc_1_rejects_the_same_list_when_the_body_leaves_one_out(self):
        files = changed_files(self.tree, self.before, "HEAD")
        pr = _Pr(self.before, git(self.tree, "rev-parse", "HEAD").strip(), "template-sync/v1.1.0")
        parsed = markdown.parse(self.body().replace("SECURITY.md", "other.md"))
        found = template_rules.check_template_sync(pr, files, _GitClient(self.tree), parsed)
        self.assertEqual([v.message for v in found], ["added seeded path is not listed under 'Changed files by class': SECURITY.md"])

    def test_the_result_passes_owned_drift(self):
        done = subprocess.run(["bash", str(self.tree / "scripts/checks/owned-drift.sh")], input="", cwd=self.tree, capture_output=True, text=True,
                              env=syncfx.env({"GATE_BASE_REF": self.before, "GITHUB_HEAD_REF": "template-sync/v1.1.0"}))
        self.assertEqual((done.returncode, done.stdout + done.stderr), (0, ""))

    def test_a_second_sync_to_the_same_tag_after_the_merge_has_nothing_to_do(self):
        git(self.tree, "checkout", "-q", "main")
        git(self.tree, "merge", "-q", "--ff-only", "template-sync/v1.1.0")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("nothing to do", done.stdout)

    def test_the_gate_checks_of_the_seeded_files_pass_in_the_synced_project(self):
        for check in ("codeowners", "dependabot-config"):
            done = subprocess.run(["bash", str(self.tree / "scripts/quality-gate.sh"), "--only", check], cwd=self.tree, capture_output=True,
                                  text=True, env=syncfx.env())
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(f"PASS {check}", done.stdout)


class ExistingFilesOfTheProjectStay(Case):
    CUSTOM = {THREE[0]: b"version: 2\nupdates: []\n", THREE[1]: b"* @example-lead\n", THREE[2]: b"# Our own policy\n"}

    def test_a_copy_of_the_project_is_never_overwritten_and_not_listed(self):
        self.generate()
        for rel, data in self.CUSTOM.items():
            write(self.tree, rel, data)
        before = syncfx.commit(self.tree, "the project has its own files")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        for rel, data in self.CUSTOM.items():
            self.assertEqual(read(self.tree, rel), data, rel)
        self.assertEqual(set(git(self.tree, "diff", "--name-only", before, "HEAD").splitlines()), SYNC_FILES)
        for rel in THREE:
            self.assertNotIn(rel, done.stdout)

    def test_one_missing_file_is_added_and_the_other_two_stay(self):
        self.generate()
        for rel in (THREE[0], THREE[2]):
            write(self.tree, rel, self.CUSTOM[rel])
        before = syncfx.commit(self.tree, "two own files")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(read(self.tree, THREE[1]), PROJECT_LINE)
        for rel in (THREE[0], THREE[2]):
            self.assertEqual(read(self.tree, rel), self.CUSTOM[rel], rel)
        self.assertEqual(set(git(self.tree, "diff", "--name-only", before, "HEAD").splitlines()), {THREE[1], *SYNC_FILES})


class OnlyTheCheckedOutHistoryCounts(Case):
    """"The project had the file" means: a commit in the history of the checked-out commit changed it. Another branch, a fetched
    remote, or the stash may hold the file without the project ever having had it."""

    def test_an_unmerged_sync_branch_that_holds_the_files_does_not_hide_them_from_the_next_sync(self):
        self.generate()
        first = self.run_sync("v1.1.0")
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        self.assertTrue(all((self.tree / rel).is_file() for rel in THREE))
        # the pull request is closed unmerged: the branch stays, the project goes back to main
        git(self.tree, "checkout", "-q", "main")
        self.assertFalse(any((self.tree / rel).exists() for rel in THREE))
        self.assertIn("template-sync/v1.1.0", git(self.tree, "branch", "--list"))
        again = self.run_sync("v1.2.0")
        self.assertEqual(again.returncode, 0, again.stderr + again.stdout)
        self.assertTrue(all((self.tree / rel).is_file() for rel in THREE))
        self.assertEqual(read(self.tree, THREE[1]), PROJECT_LINE)
        for rel in THREE:
            self.assertIn(rel, again.stdout)

    def test_a_fetched_template_remote_that_has_the_files_does_not_hide_them(self):
        self.generate()
        git(self.tree, "remote", "add", "template", str(self.remote))
        git(self.tree, "fetch", "-q", "--no-tags", "template", "main")
        self.assertNotEqual(git(self.tree, "log", "--all", "--format=%H", "--", THREE[0]).strip(), "", "the fetched history has the file")
        self.assertEqual(git(self.tree, "log", "HEAD", "--format=%H", "--", THREE[0]).strip(), "")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertTrue(all((self.tree / rel).is_file() for rel in THREE))

    def test_a_file_that_the_checked_out_history_had_stays_deleted_whatever_other_branches_hold(self):
        self.generate("v1.1.0", "B", old_project=False)
        git(self.tree, "branch", "stale-without-the-file")
        (self.tree / "SECURITY.md").unlink()
        syncfx.commit(self.tree, "the project dropped its policy")
        done = self.run_sync("v1.2.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertFalse((self.tree / "SECURITY.md").exists())
        self.assertNotIn("SECURITY.md", done.stdout)


class FilesTheProjectRemovedAreNotAddedBack(Case):
    def test_a_file_that_the_recorded_commit_had_and_the_project_deleted_stays_deleted(self):
        self.generate("v1.1.0", "B", old_project=False)
        self.assertTrue(all((self.tree / rel).exists() for rel in THREE))
        (self.tree / "SECURITY.md").unlink()
        write(self.tree, THREE[1], b"* @example-lead\n")
        syncfx.commit(self.tree, "the project dropped its policy")
        done = self.run_sync("v1.2.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertFalse((self.tree / "SECURITY.md").exists())
        self.assertNotIn("SECURITY.md", done.stdout)


class ProjectWithThePreviousSyncCode(Case):
    """A project generated before this change runs its own copy of the sync script, which is the previous one (`previous/`). That code
    skips every path that the project's manifest already classes seeded, so the first sync cannot add the three files; it cannot be
    changed after the fact. What can be shown: what the first sync leaves, what the next sync does with the new code, and the ways
    that avoid the gap (the files added by hand before the first sync, or on the sync branch itself with a body that lists them)."""

    def merge(self, branch):
        git(self.tree, "checkout", "-q", "main")
        git(self.tree, "merge", "-q", "--ff-only", branch)

    def checks(self):
        """{check id: (exit status, output)} of the two checks of the project's own copy."""
        out = {}
        for check in ("codeowners", "dependabot-config"):
            done = subprocess.run(["bash", str(self.tree / "scripts" / "checks" / f"{check}.sh")], input=".github/CODEOWNERS\n.github/dependabot.yml\n",
                                  cwd=self.tree, capture_output=True, text=True, env=syncfx.env())
            out[check] = (done.returncode, done.stdout + done.stderr)
        return out

    def test_the_previous_code_is_what_it_claims_to_be(self):
        self.generate(previous_sync=True)
        self.assertIn('local_manifest.classify(path) == ["seeded"]', read(self.tree, "scripts/lib/template_sync/plan.py").decode())
        self.assertNotIn("ever_had", read(self.tree, "scripts/lib/template_sync/plan.py").decode())

    def test_the_first_sync_adds_none_of_the_three_files_and_the_new_checks_then_fail_with_missing(self):
        self.generate(previous_sync=True)
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertFalse(any((self.tree / rel).exists() for rel in THREE))
        # the sync brought the new sync code and the new checks (owned files) ...
        tag_tree = syncfx.archive(self.remote, "v1.1.0", self.tmp / "b-tree")
        self.assertEqual(read(self.tree, "scripts/lib/template_sync/plan.py"), read(tag_tree, "scripts/lib/template_sync/plan.py"))
        self.assertTrue((self.tree / "scripts/checks/codeowners.sh").is_file())
        # ... and the checks find the files missing, in the project's own PR and in the sync PR
        for check, (status, output) in self.checks().items():
            self.assertEqual(status, 1, check)
            self.assertIn("missing", output, check)

    def add_to_the_sync_branch(self):
        """The first sync with the previous code, then the three files committed on the sync branch itself. Returns (base, head, body)
        where the body lists them under "Changed files by class", as TC-1 asks for a new seeded path."""
        self.generate(previous_sync=True)
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        tag_tree = syncfx.archive(self.remote, "v1.1.0", self.tmp / "b-tree")
        for rel in (THREE[0], THREE[2]):
            write(self.tree, rel, read(tag_tree, rel))
        write(self.tree, THREE[1], PROJECT_LINE)
        head = syncfx.commit(self.tree, "the three seeded files, added to the sync branch")
        body = self.body()
        marker = "Seeded files that exist in the project are never changed or removed by a sync."
        self.assertIn(marker, body)
        listing = "".join(f"- `{rel}`\n" for rel in THREE)
        return self.before, head, body.replace(marker, "Added by hand on this branch, as new seeded paths:\n\n" + listing + "\n" + marker)

    def test_the_three_files_added_to_the_sync_branch_and_listed_in_the_body_pass_tc_1_owned_drift_and_the_checks(self):
        before, head, body = self.add_to_the_sync_branch()
        files = changed_files(self.tree, before, head)
        self.assertTrue({*THREE} <= {f.path for f in files})
        pr = _Pr(before, head, "template-sync/v1.1.0")
        found = template_rules.check_template_sync(pr, files, _GitClient(self.tree), markdown.parse(body))
        self.assertEqual([v.message for v in found], [])
        done = subprocess.run(["bash", str(self.tree / "scripts/checks/owned-drift.sh")], input="", cwd=self.tree, capture_output=True, text=True,
                              env=syncfx.env({"GATE_BASE_REF": before, "GITHUB_HEAD_REF": "template-sync/v1.1.0"}))
        self.assertEqual((done.returncode, done.stdout + done.stderr), (0, ""))
        for check, (status, output) in self.checks().items():
            self.assertEqual((status, output), (0, ""), check)

    def test_tc_1_rejects_the_same_commit_when_the_body_leaves_a_file_out(self):
        before, head, body = self.add_to_the_sync_branch()
        files = changed_files(self.tree, before, head)
        pr = _Pr(before, head, "template-sync/v1.1.0")
        for rel in THREE:
            with self.subTest(rel):
                found = template_rules.check_template_sync(pr, files, _GitClient(self.tree), markdown.parse(body.replace(f"- `{rel}`\n", "")))
                self.assertEqual([v.message for v in found], [f"added seeded path is not listed under 'Changed files by class': {rel}"])

    def test_the_next_sync_with_the_new_code_adds_them_once_and_the_checks_pass(self):
        # This needs the first sync PR, whose two new checks fail with "missing", to be merged: a decision of the approver, not a route.
        self.generate(previous_sync=True)
        self.assertEqual(self.run_sync("v1.1.0").returncode, 0)
        self.merge("template-sync/v1.1.0")
        before = git(self.tree, "rev-parse", "HEAD").strip()
        done = self.run_sync("v1.2.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(read(self.tree, THREE[1]), PROJECT_LINE)
        for rel in (THREE[0], THREE[2]):
            self.assertTrue((self.tree / rel).is_file(), rel)
        for check, (status, output) in self.checks().items():
            self.assertEqual((status, output), (0, ""), check)
        names = set(git(self.tree, "diff", "--name-only", before, "HEAD").splitlines())
        self.assertTrue({*THREE} <= names)

    def test_files_added_by_hand_before_the_first_sync_are_kept_and_the_checks_pass(self):
        self.generate(previous_sync=True)
        tag_tree = syncfx.archive(self.remote, "v1.1.0", self.tmp / "b-tree")
        for rel in (THREE[0], THREE[2]):
            write(self.tree, rel, read(tag_tree, rel))
        write(self.tree, THREE[1], PROJECT_LINE)
        by_hand = syncfx.commit(self.tree, "the three files by hand")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        for rel in THREE:
            self.assertNotIn(rel, done.stdout)
        self.assertEqual(set(git(self.tree, "diff", "--name-only", by_hand, "HEAD").splitlines()) & set(THREE), set())
        for check, (status, output) in self.checks().items():
            self.assertEqual((status, output), (0, ""), check)


class WhenTheHistoryOrTheApproverIsUnclear(Case):
    def test_the_recorded_commit_does_not_matter_only_the_history_of_the_project_does(self):
        self.generate(commit=None)
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertTrue(all((self.tree / rel).is_file() for rel in THREE))

    def test_in_a_shallow_clone_a_missing_file_is_not_added_and_the_plan_says_why(self):
        # a shallow clone cannot tell a file that the project deleted from one that it never had
        self.generate()
        write(self.tree, "docs/PROJECT.md", read(self.tree, "docs/PROJECT.md") + b"\nA later commit.\n")
        syncfx.commit(self.tree, "a second commit")
        shallow = self.tmp / "shallow"
        git(self.tmp, "clone", "-q", "--depth", "1", "--no-local", str(self.tree), str(shallow))
        self.assertEqual(git(shallow, "rev-parse", "--is-shallow-repository").strip(), "true")
        self.tree = shallow
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertFalse(any((shallow / rel).exists() for rel in THREE))
        for rel in THREE:
            self.assertIn(f"Note: {rel} is named as seeded but is missing; the history of the project is incomplete", done.stdout)

    def test_a_configuration_without_a_valid_approver_adds_the_other_two_and_says_why(self):
        self.generate()
        text = read(self.tree, "config/project.yaml").decode()
        write(self.tree, "config/project.yaml", text.replace('approver_login: "example-lead"', 'approver_login: "bad login"'))
        syncfx.commit(self.tree, "broken configuration")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertFalse((self.tree / THREE[1]).exists())
        self.assertTrue((self.tree / THREE[0]).is_file() and (self.tree / THREE[2]).is_file())
        self.assertIn("Note: .github/CODEOWNERS is new in the tag but was not added", done.stdout)
        self.assertIn("approver_login is not a valid account name", done.stdout)

    def test_a_malformed_key_next_to_a_valid_login_does_not_stop_codeowners(self):
        # only approver_login is read: a bad approver_id or machine_login is the business of other checks
        self.generate()
        text = read(self.tree, "config/project.yaml").decode()
        self.assertIn("approver_id: 2000002", text)
        write(self.tree, "config/project.yaml", text.replace("approver_id: 2000002", "approver_id: not-a-number"))
        syncfx.commit(self.tree, "malformed approver id")
        done = self.run_sync("v1.1.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(read(self.tree, THREE[1]), PROJECT_LINE)
        self.assertNotIn("Note:", done.stdout)

    def test_the_note_names_what_is_wrong_with_the_configuration(self):
        for name, change, cause in (
            ("no approver", lambda t: t.replace('  approver_login: "example-lead"\n', ""), "approver_login is missing or repeated"),
            ("no github block", lambda t: t.replace("github:\n", "forge:\n"), "the github block is missing or repeated"),
            ("trailing hyphen", lambda t: t.replace('"example-lead"', '"example-lead-"'), "approver_login is not a valid account name"),
        ):
            with self.subTest(name):
                self.reset_project()
                self.generate()
                write(self.tree, "config/project.yaml", change(read(self.tree, "config/project.yaml").decode()))
                syncfx.commit(self.tree, "configuration")
                done = self.run_sync("v1.1.0")
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertFalse((self.tree / THREE[1]).exists())
                self.assertIn(cause, done.stdout)


if __name__ == "__main__":
    unittest.main()
