"""The annotations of scripts/quality-gate.sh (CR-39, plan row 11, assertion S7.2 of the end-to-end run).

In GitHub Actions the gate writes one `::error` workflow command per printed finding, so the finding is a check-run annotation of the
job that runs the gate. Outside Actions nothing changes. The gate runs as a process, in a throwaway git repository that holds a copy
of the script and checks that print fixed text: the tests judge the gate's own output, not a check.

Real GitHub is not involved: that the runner turns these lines into annotations is GitHub's behaviour, and what the lines must look
like is the workflow-command syntax (escapes for `%`, CR and LF in the message; also `:` and `,` in a property).
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import ROOT

GATE = ROOT / "scripts" / "quality-gate.sh"
# The caps are read from the script, so the tests, the usage text and the documentation cannot drift from the one place that sets them.
MAX_ANNOTATIONS = int(re.search(r"^MAX_ANNOTATIONS=(\d+)$", GATE.read_text(), re.M).group(1))
MAX_FINDINGS = int(re.search(r"^MAX_FINDINGS=(\d+)$", GATE.read_text(), re.M).group(1))
GATE_DOC = ROOT / "template-dev" / "docs" / "gate.md"
OWNED = "scripts/quality-gate.sh:1: owned file changed without an entry in .template/overrides.toml"
GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "noreply",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "noreply"}
# Workflow commands that a finding must never be able to write (the runner reads a line that starts with "::").
COMMAND = re.compile(r"^::(?!error[ :])(?!warning::)", re.M)


def check_script(order, body):
    return f"#!/usr/bin/env bash\n# tool: none\n# order: {order}\n# class: generic\nset -euo pipefail\ncat >/dev/null\n{body}\n"


class GateAnnotationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "scripts" / "checks").mkdir(parents=True)
        shutil.copy2(GATE, self.repo / "scripts" / "quality-gate.sh")
        (self.repo / "README.md").write_text("x\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        self.order = 0

    def git(self, *args):
        env = {"PATH": os.environ["PATH"], **GIT_ENV}
        subprocess.run(["git", *args], cwd=self.repo, env=env, capture_output=True, text=True, check=True)

    def add_check(self, name, body):
        """A check that prints `body` (shell) and exits with the code in it; the files are tracked, as the gate lists tracked files."""
        self.order += 1
        path = self.repo / "scripts" / "checks" / f"{name}.sh"
        path.write_text(check_script(self.order, body))
        path.chmod(0o755)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)

    def printing(self, name, lines, code=1):
        """A check that prints `lines` byte for byte (from a data file next to it, so no shell quoting is involved) and exits `code`."""
        data = self.repo / "scripts" / "checks" / f"{name}.dat"
        data.write_bytes(("\n".join(lines) + "\n").encode())
        self.add_check(name, f"cat \"$(dirname \"${{BASH_SOURCE[0]}}\")/{name}.dat\"\nexit {code}")

    def run_gate(self, *args, actions=True, summary=None):
        env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "LANG": "C.UTF-8", **GIT_ENV}
        if actions:
            env["GITHUB_ACTIONS"] = "true"
        if summary:
            env["GITHUB_STEP_SUMMARY"] = str(summary)
        return subprocess.run(["./scripts/quality-gate.sh", *args], cwd=self.repo, env=env, capture_output=True, text=True)

    @staticmethod
    def annotations(stdout):
        return [line for line in stdout.splitlines() if line.startswith("::")]

    # -- the exact line
    def test_owned_drift_finding_is_an_error_annotation_with_file_line_and_the_full_message(self):
        self.printing("owned-drift", [OWNED])
        done = self.run_gate()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(self.annotations(done.stdout), [f"::error file=scripts/quality-gate.sh,line=1::{OWNED}"])

    def test_the_path_with_a_dot_directory_of_the_scenario(self):
        message = ".claude/rules/workflows.md:1: owned file changed without an entry in .template/overrides.toml"
        self.printing("owned-drift", [message])
        self.assertEqual(self.annotations(self.run_gate().stdout), [f"::error file=.claude/rules/workflows.md,line=1::{message}"])

    # -- outside Actions, and on a pass
    def test_no_annotation_outside_actions_and_the_output_is_the_same_otherwise(self):
        self.printing("owned-drift", [OWNED])
        local = self.run_gate(actions=False)
        actions = self.run_gate()
        self.assertEqual(self.annotations(local.stdout), [])
        self.assertEqual(local.returncode, actions.returncode)
        self.assertEqual(actions.stdout.replace(f"::error file=scripts/quality-gate.sh,line=1::{OWNED}\n", ""), local.stdout)
        self.assertEqual(local.stdout, f"FAIL owned-drift (1)\n  {OWNED}\nquality-gate: 1 failed, 0 passed, 0 skipped\n")

    def test_the_variable_must_be_exactly_true(self):
        self.printing("owned-drift", [OWNED])
        for value in ("false", "1", "TRUE", ""):
            with self.subTest(value=value):
                env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", **GIT_ENV, "GITHUB_ACTIONS": value}
                done = subprocess.run(["./scripts/quality-gate.sh"], cwd=self.repo, env=env, capture_output=True, text=True)
                self.assertEqual(self.annotations(done.stdout), [])

    def test_a_passing_run_writes_no_annotation(self):
        self.add_check("fine", "exit 0")
        self.add_check("nothing", "exit 77")
        done = self.run_gate()
        self.assertEqual(done.returncode, 0)
        self.assertEqual(self.annotations(done.stdout), [])
        self.assertEqual(done.stdout, "PASS fine\nSKIP nothing (no files)\nquality-gate: 0 failed, 1 passed, 1 skipped\n")

    def test_a_missing_tool_alone_is_no_annotation_and_keeps_exit_3(self):
        self.add_check("needs-tool", "exit 78")
        done = self.run_gate("--strict")
        self.assertEqual(done.returncode, 3)
        self.assertEqual(self.annotations(done.stdout), [])

    # -- findings without a location, crashes, escaping
    def test_a_finding_without_path_and_line_has_no_properties(self):
        self.printing("a", ["no location here", "path-only.sh: 12 missing colon", "file.txt:x: not a number"])
        self.assertEqual(self.annotations(self.run_gate().stdout), [
            "::error::no location here", "::error::path-only.sh: 12 missing colon", "::error::file.txt:x: not a number"])

    def test_a_crashed_check_is_annotated_without_properties(self):
        self.add_check("crash", "exit 9")
        done = self.run_gate()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.annotations(done.stdout), ["::error::check crashed (exit 9)"])
        self.assertIn("  check crashed (exit 9)\n", done.stdout)

    def test_a_failure_without_findings_is_annotated(self):
        self.add_check("silent", "exit 1")
        self.assertEqual(self.annotations(self.run_gate().stdout), ["::error::check failed without findings"])

    def test_comma_colon_and_percent_in_a_path_are_escaped_in_the_property_but_the_message_keeps_them(self):
        finding = "dir,one/a%b c.md:7: bad, really: 100% wrong"
        self.printing("a", [finding])
        # The property: "," is %2C and "%" is %25 ; a ":" inside a path would be %3A. The message escapes "%" only.
        self.assertEqual(self.annotations(self.run_gate().stdout), ["::error file=dir%2Cone/a%25b c.md,line=7::dir,one/a%25b c.md:7: bad, really: 100%25 wrong"])

    def test_a_path_with_a_colon_gets_no_location_but_keeps_the_whole_message(self):
        self.printing("a", ["dir/a:b.md:3: bad"])
        self.assertEqual(self.annotations(self.run_gate().stdout), ["::error::dir/a:b.md:3: bad"])

    def assert_only_gate_commands(self, stdout):
        """Every line that starts a command is an error annotation the gate wrote, whose message holds no "::"."""
        for line in stdout.splitlines():
            if line.startswith("::"):
                self.assertRegex(line, r"^::error( file=[^,:\n]+,line=[0-9]+)?::[^\n]*$")
                self.assertNotIn("::", line.split("::", 2)[2], line)
        self.assertEqual([line for line in stdout.splitlines() if COMMAND.match(line)], [], stdout)

    def test_a_finding_can_not_write_another_workflow_command(self):
        # "::" is neutralised (also in ":::"), so a command word in a finding stays text of one error annotation.
        self.printing("hostile", [
            "a.md:1: ::error::injected", "::add-mask::secret", "x ::set-output name=a::b", "::stop-commands::token",
            "a::b.md:2: path with double colon", "::error file=x,line=1::forged", "ok.md:5: ::warning::w", ":::add-mask::three",
            "ok.md:7::add-mask::glued", "%0A::add-mask::percent",
        ])
        done = self.run_gate()
        self.assertEqual(done.returncode, 1)
        self.assert_only_gate_commands(done.stdout)
        self.assertEqual(self.annotations(done.stdout), [
            "::error file=a.md,line=1::a.md:1: : :error: :injected",
            "::error::: :add-mask: :secret",
            "::error::x : :set-output name=a: :b",
            "::error::: :stop-commands: :token",
            "::error::a: :b.md:2: path with double colon",
            "::error::: :error file=x,line=1: :forged",
            "::error file=ok.md,line=5::ok.md:5: : :warning: :w",
            "::error::: : :add-mask: :three",
            "::error file=ok.md,line=7::ok.md:7: :add-mask: :glued",
            "::error::%250A: :add-mask: :percent",
        ])

    def test_control_characters_are_dropped_and_a_line_break_ends_a_finding(self):
        self.printing("hostile", ["ok.md:3: text\n::add-mask::after-newline", "ok.md:4: text\r::add-mask::after-return",
                                  "ok.md:6: \x1b[31m::debug::d", "bell\x07 and nul-free\x7f tab\tend"])
        done = self.run_gate()
        self.assert_only_gate_commands(done.stdout)
        self.assertEqual(self.annotations(done.stdout), [
            "::error file=ok.md,line=3::ok.md:3: text",
            "::error::: :add-mask: :after-newline",
            "::error file=ok.md,line=4::ok.md:4: text: :add-mask: :after-return",
            "::error file=ok.md,line=6::ok.md:6: [31m: :debug: :d",
            "::error::bell and nul-free tabend",
        ])

    def test_a_hostile_path_stays_inside_the_property(self):
        self.printing("hostile", ["a,line=9,file=b.md:4: x", "dir/::error::x.md:2: y", "p%2Cq.md:3: z"])
        done = self.run_gate()
        self.assert_only_gate_commands(done.stdout)
        self.assertEqual(self.annotations(done.stdout), [
            "::error file=a%2Cline=9%2Cfile=b.md,line=4::a,line=9,file=b.md:4: x",
            "::error::dir/: :error: :x.md:2: y",
            "::error file=p%252Cq.md,line=3::p%252Cq.md:3: z",
        ])

    # -- the cap
    def test_the_cap_is_shared_round_robin_and_written_in_printed_order_then_one_warning_with_the_count(self):
        self.printing("a", [f"f{i}.md:{i}: finding {i}" for i in range(1, MAX_ANNOTATIONS)])
        self.printing("b", [f"g{i}.md:{i}: finding {i}" for i in range(1, MAX_ANNOTATIONS)])
        done = self.run_gate()
        notes = self.annotations(done.stdout)
        first = (MAX_ANNOTATIONS + 1) // 2  # the first check takes the odd one
        second = MAX_ANNOTATIONS - first
        self.assertEqual(len(notes), MAX_ANNOTATIONS + 1)
        self.assertEqual(notes[:first], [f"::error file=f{i}.md,line={i}::f{i}.md:{i}: finding {i}" for i in range(1, first + 1)])
        self.assertEqual(notes[first:MAX_ANNOTATIONS], [f"::error file=g{i}.md,line={i}::g{i}.md:{i}: finding {i}" for i in range(1, second + 1)])
        left = 2 * (MAX_ANNOTATIONS - 1) - MAX_ANNOTATIONS
        self.assertEqual(notes[MAX_ANNOTATIONS], f"::warning::quality-gate: {left} findings have no annotation (see the log and the step summary)")
        # stdout stays complete
        for i in range(1, MAX_ANNOTATIONS):
            self.assertIn(f"  g{i}.md:{i}: finding {i}\n", done.stdout)

    def test_a_noisy_early_check_does_not_starve_a_late_one(self):
        # the owned-drift check has a late order; the checks before it have far more findings than the cap
        self.printing("a-noisy", [f"f{i}.md:{i}: finding {i}" for i in range(1, 3 * MAX_ANNOTATIONS)])
        self.printing("b-noisy", [f"g{i}.md:{i}: finding {i}" for i in range(1, 3 * MAX_ANNOTATIONS)])
        self.printing("owned-drift", [OWNED])
        done = self.run_gate()
        notes = self.annotations(done.stdout)
        self.assertIn(f"::error file=scripts/quality-gate.sh,line=1::{OWNED}", notes)
        self.assertEqual(notes.index(f"::error file=scripts/quality-gate.sh,line=1::{OWNED}"), MAX_ANNOTATIONS - 1, "printed order: the last check last")
        self.assertEqual(len([n for n in notes if n.startswith("::error ")]), MAX_ANNOTATIONS)
        self.assertEqual(sum(1 for n in notes if "finding" in n and n.startswith("::error ")), MAX_ANNOTATIONS - 1)

    def test_more_failed_checks_than_the_cap_get_one_annotation_each_for_the_first_ones(self):
        for i in range(MAX_ANNOTATIONS + 2):
            self.printing(f"c{i:02d}", [f"c{i}.md:1: finding of {i}"])
        notes = self.annotations(self.run_gate().stdout)
        self.assertEqual(notes[:MAX_ANNOTATIONS], [f"::error file=c{i}.md,line=1::c{i}.md:1: finding of {i}" for i in range(MAX_ANNOTATIONS)])
        self.assertEqual(notes[MAX_ANNOTATIONS:], ["::warning::quality-gate: 2 findings have no annotation (see the log and the step summary)"])

    def test_the_cap_has_one_source_the_usage_text_and_the_documentation_follow_it(self):
        usage = subprocess.run([str(self.repo / "scripts" / "quality-gate.sh"), "--help"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertIn(f"at most {MAX_ANNOTATIONS} per run", usage)
        self.assertEqual(int(re.search(r"`MAX_ANNOTATIONS` \((\d+)\)", GATE_DOC.read_text()).group(1)), MAX_ANNOTATIONS)

    def test_line_zero_and_other_non_lines_are_annotated_without_a_location(self):
        self.printing("a", ["z.md:0: zero", "z.md:00: zeros", "z.md:007: leading zeros", "z.md:1234567890: ten digits", "z.md:1: one"])
        self.assertEqual(self.annotations(self.run_gate().stdout), [
            "::error::z.md:0: zero", "::error::z.md:00: zeros", "::error::z.md:007: leading zeros", "::error::z.md:1234567890: ten digits",
            "::error file=z.md,line=1::z.md:1: one"])

    def test_exactly_the_cap_has_no_warning(self):
        self.printing("a", [f"f{i}.md:{i}: finding {i}" for i in range(1, MAX_ANNOTATIONS + 1)])
        notes = self.annotations(self.run_gate().stdout)
        self.assertEqual(len(notes), MAX_ANNOTATIONS)
        self.assertTrue(all(note.startswith("::error ") for note in notes))

    def test_the_findings_past_max_findings_of_a_check_are_not_annotated_but_counted_in_the_warning(self):
        self.printing("a", [f"f{i}.md:{i}: finding {i}" for i in range(1, MAX_FINDINGS + 6)])
        done = self.run_gate()
        self.assertEqual(len(self.annotations(done.stdout)), MAX_ANNOTATIONS + 1)
        self.assertIn("  ... 5 more (use --verbose)\n", done.stdout)
        self.assertEqual(self.annotations(done.stdout)[-1], f"::warning::quality-gate: {MAX_FINDINGS + 5 - MAX_ANNOTATIONS} findings have no annotation (see the log and the step summary)")

    def test_the_warning_for_hidden_findings_needs_actions(self):
        self.printing("a", [f"f{i}.md:{i}: finding {i}" for i in range(1, MAX_FINDINGS + 6)])
        self.assertEqual(self.annotations(self.run_gate(actions=False).stdout), [])

    def test_the_single_finding_of_the_scenario_is_not_lost_when_other_checks_pass(self):
        for name in ("a", "b", "c"):
            self.add_check(name, "exit 0")
        self.printing("owned-drift", [OWNED])
        self.assertEqual(self.annotations(self.run_gate().stdout), [f"::error file=scripts/quality-gate.sh,line=1::{OWNED}"])

    # -- summary, exit codes
    def test_the_step_summary_is_complete_and_exit_codes_are_unchanged(self):
        self.printing("a", [f"f{i}.md:{i}: finding {i}" for i in range(1, 13)])
        self.add_check("b", "exit 0")
        summary = Path(self.tmp.name) / "summary.md"
        actions = self.run_gate(summary=summary)
        text = summary.read_text()
        summary.unlink()
        local = self.run_gate(actions=False, summary=summary)
        self.assertEqual(summary.read_text(), text, "the step summary is the same with and without annotations")
        self.assertEqual((actions.returncode, local.returncode), (1, 1))
        for i in range(1, 13):
            self.assertIn(f"    f{i}.md:{i}: finding {i}\n", text)
        self.assertNotIn("::", text)

    def test_usage_error_and_list_are_unchanged(self):
        self.add_check("a", "exit 0")
        self.assertEqual(self.run_gate("--bogus").returncode, 2)
        listed = self.run_gate("--list")
        self.assertEqual(listed.returncode, 0)
        self.assertEqual(self.annotations(listed.stdout), [])


if __name__ == "__main__":
    unittest.main()
