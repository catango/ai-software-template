"""The argument forms of the scenario are accepted by the scripts' own parsers (T-31 support; plan row 10).

The scenario names the forms in which the end-to-end run starts the template's scripts. A form that a script refuses would fail the real
run, so each one is read here by the parser of the script it names (or the script is run, where it works offline)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import e2e_helpers as h

sys.path.insert(0, str(h.ROOT / "template-dev" / "tests"))
import helpers  # noqa: E402
from cr_tools import checkpoint, review  # noqa: E402
from template_sync import cli  # noqa: E402

VALUES = {
    "config": str(helpers.NEUTRAL),
    "commit": "0123456789abcdef0123456789abcdef01234567",
    "item": "1",
    "pr": "12",
    "thread": "PRRT_example0",
    "tag": "v0.0.2",
}


def parse(script, args):
    """The namespace that the script's own parser makes of the arguments; raises when it refuses them."""
    if script == "pr-checkpoint":
        return checkpoint.build_parser().parse_args(args)
    if script == "review-threads":
        return review.build_parser(bool(args) and args[0] == "reply").parse_args(args)
    if script == "template-sync":
        return cli.build_parser().parse_args(args)
    raise AssertionError(script)


class FormsTest(unittest.TestCase):
    def setUp(self):
        self.forms = h.scenario()["form"]

    def rendered(self, form):
        return h.e2e_scenario.render_form(form, VALUES)

    def test_the_parsers_accept_every_form_they_are_named_for(self):
        count = 0
        for form in self.forms:
            if form["script"] in ("pr-checkpoint", "review-threads", "template-sync"):
                with self.subTest(form["id"]):
                    parse(form["script"], self.rendered(form))
                count += 1
        self.assertGreaterEqual(count, 7)

    def test_the_parsers_refuse_what_they_should(self):
        for script, args in (("pr-checkpoint", ["tick"]), ("pr-checkpoint", ["merge", "12"]), ("review-threads", ["reply", "x", "y"]),
                             ("review-threads", ["12", "--bogus"]), ("template-sync", ["--bogus"]), ("template-sync", ["v1.0.0", "--page", "2"])):
            with self.subTest(script=script, args=args), self.assertRaises(Exception):
                parse(script, args)

    def test_pr_body_and_initialize_project_run_in_their_forms(self):
        for form in self.forms:
            if form["script"] == "pr-body":
                with self.subTest(form["id"]):
                    done = subprocess.run([str(h.ROOT / "scripts" / "pr-body"), *self.rendered(form)], capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertIn("<!--", done.stdout)
        form = next(f for f in self.forms if f["id"] == "init-dry-run")
        with tempfile.TemporaryDirectory(prefix="e2e-forms-") as tmp:
            tree = helpers.export_template(Path(tmp) / "tree")
            before = helpers.snapshot(tree)
            done = subprocess.run([sys.executable, "-B", str(tree / "scripts" / "initialize-project"), *self.rendered(form)],
                                  cwd=tree, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(helpers.snapshot(tree), before, "the dry run writes nothing")

    def test_every_script_has_a_form_and_the_ids_are_the_ones_the_design_names(self):
        self.assertEqual({f["script"] for f in self.forms}, set(h.e2e_scenario.SCRIPTS))
        self.assertEqual(len(self.forms), 11)

    def test_a_form_that_starts_a_script_never_carries_a_token_or_identity_argument(self):
        for form in self.forms:
            for arg in form["args"]:
                self.assertNotRegex(arg, r"(?i)token|password|secret|@")


if __name__ == "__main__":
    unittest.main()
