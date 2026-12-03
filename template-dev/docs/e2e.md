# End-to-end scenario (plan row 10)

An implementation note for plan row 10 (`e2e-scenario`) of CR-39. It records what the row built, the schema of the scenario file, what
the automated end-to-end run relies on in this template, how the `gh` grammar is kept honest, and the points where the design and the
code at `v0.1.0` differ. It changes no decision and edits no design record. The run itself (the engine, the guards, the fake GitHub, the
operator script) is in the platform repository (plan rows 11 to 14, design 15.2 option C): nothing here holds a credential or calls GitHub.

## What the row built

| Area | Files | Class |
|---|---|---|
| The scenario, as data | `template-dev/e2e/scenario.toml` | template-only |
| The `gh` argument grammar (the template's copy) | `template-dev/e2e/gh-grammar.toml` | template-only |
| Loader, closed-schema validator, edit engine | `template-dev/lib/e2e_scenario.py` | template-only |
| The grammar loader and the static scan of `scripts/` | `template-dev/lib/gh_scan.py` | template-only |
| Tests (`template-dev/run-tests.sh e2e`, also in `all`) | `template-dev/tests/e2e/` | template-only |
| CI | the job `e2e-offline` (both architectures) in `.github/workflows/template-ci.yml`; the aggregate `template-ci` needs it | template-only |

No payload file changed: a generated repository is the same as before.

## The scenario file

Parsed with `tomllib`. The schema is closed: a table, a key, a placeholder, an edit kind, or a role that this section does not list is
refused, and so is a cross-reference that does not hold. The file holds no login, id, address, or token; a run supplies them through
placeholders. Placeholders are `{name}` and are replaced by the engine; a brace that is not a placeholder of the field is refused.

| Table | Keys | Meaning |
|---|---|---|
| (root) | `schema_version` (1), `copy`, `violation`, `release`, `expected_sync`, `form` | |
| `copy` | `first_version`, `identity_files`, `edit` | The throwaway template copy (design 15.5): the pinned commit's tree plus these edits and nothing else. `identity_files` are the files that name the template's own identity; each has a declared edit, and the run scans them for the production logins and ids afterwards |
| `[[copy.edit]]` | `path`, `kind = "replace-line"`, `pattern`, `with` | One whole line that the regular expression matches **exactly once** becomes `with`. Placeholders: `{version}` `{owner}` `{approver_login}` `{approver_id}` `{machine_login}`. A brace in a pattern is refused. An edit that changes nothing is refused |
| `violation` | `branch`, `path`, `add_line`, `check`, `expected_message`, `override_reason`, `override_pr` | Design S7: the change PR appends `add_line` to the owned file `path`; the gate check `check` fails it with `expected_message` (placeholder `{path}`); the run then adds an entry to `.template/overrides.toml` (`path`, `override_reason`, `override_pr` = `#{pr}`) |
| `release` | `version`, `edit` | The second release (design 15.5 step 4), made after the project exists |
| `[[release.edit]]` | the same, or `kind = "append-line"`, `line`, `role` | `append-line` adds one line to a file that ends with a line break. `role = "overwritten"`: an owned file that sync overwrites. `role = "overridden"`: the file of the violation, which the project has an override for. Exactly one of each; the manifest `version` line is edited once |
| `expected_sync` | `overwritten`, `overrides_honoured`, `seeded_files_changed` | What `template-sync --to` prints for the release (T-31). Checked against the edits: `overwritten` is the overwritten file and the manifest, `overrides_honoured` is the violation's file, no seeded file |
| `[[form]]` | `id`, `script`, `args` | An argument form in which the run starts one of `initialize-project`, `pr-body`, `pr-checkpoint`, `review-threads`, `template-sync`. Placeholders: `{config}` `{commit}` `{item}` `{pr}` `{thread}` `{tag}` |

The edit engine (`apply_edits`) keeps file modes (so scripts stay executable), refuses a link, a missing file, a file that is not UTF-8, and
a pattern that matches no line or more than one. The engine of the platform repository has a loader of its own that follows this table;
`test_scenario.py` holds this one to it.

## The `gh` grammar and the static scan

`gh-grammar.toml` lists the argument forms of `gh` that the scripts use, after `gh`: a read `api <path>`, a write
`api -X <POST|PATCH> <path> --input -`, a field write `api -X POST <path> -f <key=value>`, and `api graphql -f query=<literal>` followed by any
number of `-f` and `-F` fields. A path starts with `repos/`, has no host, no leading slash, and no `.` or `..` segment. A GraphQL document is a
string literal and no field key is computed. Everything else is refused. It is the template's copy of the grammar of the `gh` stand-in
(design 15.3, Q25).

`gh_scan.scan` reads every Python and shell file under `scripts/`. It finds each list literal that starts with `"gh"`, reads strings as
themselves and each computed part as a hole, follows `argv += [...]` pieces, and requires every variant to match a form. It refuses what it
cannot read (a starred element, the string bound to a name, `append` or `extend` on the list, a file that does not parse) and any `gh`
command in a shell script. A finding is `path:line: message` and names no argument text. The test also requires that **every form of the
grammar is used** by some script, so the grammar is no wider than the scripts. The scan stops where the gate check `forbidden-api` takes
over: that check judges what a call may do, this one whether the stand-in could carry it.

**Moving the pin** (a change PR of the platform repository, design 15.2): compare this file with the stand-in's grammar there, form by form
(`id`, `argv`, `more`, and the three patterns and the method list), and record the comparison in the PR. A difference in either direction is a defect: a
form the stand-in lacks fails the run, a form the scripts do not use is a hole in the stand-in.

## What the end-to-end run relies on

Each row is pinned by the test named, so a template change that breaks the run fails here first.

| The run relies on | Pinned by |
|---|---|
| One `version = "..."` line in `.template/manifest.toml`, and one line each for the identity values of `config/project.yaml` and `.github/CODEOWNERS` (the edits match exactly once) | `test_scenario.py` (CopyEditsTest) |
| After the edits no identity file holds the template's own owner, approver, machine login, or approver id (read at run time from the template's own configuration) | `test_scenario.py` |
| The violation's file and the release's two files are owned, the identity files are seeded | `test_scenario.py` |
| `initialize-project --config FILE --dry-run` writes nothing; `--config FILE --template-commit SHA` generates; the configuration names `template.source` | `test_forms.py`, `test_offline.py` |
| `pr-body init` and `pr-body change` print the PR template; the parsers of `pr-checkpoint`, `review-threads`, and `template-sync` accept the forms | `test_forms.py` |
| `quality-gate.sh --strict` passes on a generated tree; a run with `--base main` judges a branch | `test_offline.py` |
| `owned-drift` fails an edit of an owned file with `<path>:1: owned file changed without an entry in .template/overrides.toml`, and only that check fails; `.template/overrides.toml` does not exist after `initialize-project`, the project creates it with `path`, `reason`, `pr` | `test_offline.py` |
| `template-sync` from a tag: `--check` says `behind by 1 release`; the plan lists `Owned files changed by the template` and `Overrides honoured`; the branch is `template-sync/v<version>`; the branch changes the overwritten files and `.template/state.toml` only; the gate passes on it with `GATE_HEAD_REF`; a second run says `Nothing to do`; a downgrade exits 1 with `downgrade` | `test_offline.py` |
| The `gh` argument forms of `scripts/` are in the grammar | `test_gh_scan.py` |

Where the run starts `template-sync` against GitHub it gives no option; the offline test uses the repository's own `--fixture DIR` and local
git repositories as the template source, which is the same code path for everything but the transport.

## Criteria

| Criterion | Where |
|---|---|
| T-31 scenario offline, on both architectures | `test_offline.py`; the job `e2e-offline` (matrix `amd64`, `arm64`) |
| T-27, the grammar part: a static scan of `scripts/` finds no `gh` form that the grammar lacks | `test_gh_scan.py` against the real scripts, and fixtures for each refusal |
| T-30, the edits part: the copy equals the pinned commit plus the declared edits, the edited paths are listed and compared, the manifest `version` equals the tag for both tags, no production login or id is in an identity file | `test_scenario.py`, `test_offline.py` |

The rest of T-27 and T-30 (tokens, the copy being public, a template, with Actions disabled, the second tag after the project) is the
platform repository's, on the fake GitHub.

## Points for the approver

Where the design text and the code at `v0.1.0` differ, the scenario follows the code and says so here. None is decided beyond what the data
needs; the first two ask the engine (plan row 11) and the design to agree with the code.

1. **`template-sync --from-dir` does not exist.** Design 12 (a) step 6 and T-31 name it. The script has `--fixture DIR` (the template source
   is the local repository `DIR/<owner>/<name>`; nothing is pushed; the PR is written to `DIR/created-pr.json`). The offline test uses
   `--fixture`. Adding the option would change an owned script and need a release.
2. **The downgrade of S9 is not one at that point.** Design S9 runs `--to v0.0.1` after `--check` and before the sync to `v0.0.2`, with the
   project recorded at `v0.0.1`. The script treats a target equal to the recorded version as a sync with nothing to change: exit 0, a branch,
   and a draft PR. A downgrade is refused only once the recorded version is `v0.0.2` (after the sync PR merges, S10). The forms carry no
   phase, so the scenario is unaffected; the engine's phase table has to run the refusal after the merge. `test_offline.py` does.
3. **The plan lists two overwritten files, not one.** `template-sync` overwrites `.template/manifest.toml` too, since its `version` changes
   with the release (design 15.5 step 2 and 4 require that). `expected_sync.overwritten` has both; `state.toml` is a seeded file that every
   sync updates, so "no seeded file changed" means no other.
4. **A `gh` form with `-f` on a REST path.** The design's grammar names `-f` and `-F` for `graphql`. The code also adds a label with
   `gh api -X POST repos/<repo>/issues/<n>/labels -f labels[]=<name>` (`cr-context`), so the grammar has the form `rest-write-field`; without it
   the scan finds a form the stand-in would lack.
5. **A fourth identity line in `config/project.yaml`.** Design 15.5 step 2 names the approver role. The file also names the owner, the
   machine account, and, in `workflow.design_repos`, the template owner's platform repository. The run's scan for production logins would
   find the last one, so the scenario retargets it to `{owner}/design-records`. The design does not say what that entry should become.
6. **Which files the scan covers.** `template-dev/provenance.toml`, `template-dev/docs/`, and a test also name the template owner. They are
   template-only and removed from a generated project, so the scenario's `identity_files` are the two seeded files of the design.
7. **`initialize-project --dry-run` alone** (design S5) is refused: `--config` is required. The form is `--config {config} --dry-run`.
8. **No `.template/overrides.toml` after `initialize-project`.** The manifest classes it as seeded, but the script does not write it. The run
   creates it with the one entry in S7.

## Not verified here

The real `gh`, GitHub, and anything with a token (design 15.1 and 15.9, "what only the real run shows"); the grammar's agreement with the
stand-in, which does not exist until plan row 11; the platform repository's loader of this file. The `arm64` leg of `e2e-offline` runs only
in CI.
