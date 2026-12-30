# gate

Part of **quirq infra** ("qq"), quirq-ai's CI/CD system for repos in any language. This repo
decides what must pass before a change lands: the required checks, computed from
[infra-config](https://github.com/quirq-ai/infra-config) and each repo's manifest, and the merge
queue that verifies the exact merge result before it reaches `main`.

**Chromium counterpart:** LUCI CV (Change Verifier) and `commit-queue.cfg`. As there, the gate is
deterministic config, not judgment: no agent can override it, and every required check also runs
on the merge result (GitHub `merge_group`), not only on the proposed change.

## v0 scope

| Item | What | Needs |
| --- | --- | --- |
| V0-GAT-01 | Required checks computed from `gate.toml`, `pipelines.toml` and manifests | V0-CFG-02 |
| V0-ORG-03 | Merge queue and rulesets as code, with an apply script suraj runs | V0-GAT-01 |
| V0-GAT-02 | Agnosticism guard: no core file names a language, build tool or deploy target | V0-GAT-01 |
| V0-GAT-03 | Verification-surface rule: tests, quarantine and `infra/` need a non-author owner | V0-GAT-01, V0-ORG-02 |
| V0-GAT-04 | Gate timing (queue entry to verdict, p50 and p90 per repo) in scorecard v0 | V0-TST-02 |

Out of scope for v0: result reuse, admission-bar enforcement and tree status (v1); cross-repo
gating and a queue for Launchpad (v2).

## How it works (V0-GAT-01)

- Policy comes only from [infra-config](https://github.com/quirq-ai/infra-config), read at the
  commit in `pins.toml` through infra-config's own `qqcfg` (`qqcfg validate` must pass first, or the
  gate refuses to compute anything). Manifests (`infra/repo.toml`) are read only through
  [sync](https://github.com/quirq-ai/sync) (`qqsync`), also by pinned commit.
- `gate.toml [merge_queue] required = "blocking-builders"`: every builder in `pipelines.toml` with
  `blocking = true` for a repo is a required check, named after the builder.
- Each required check must run on the change and on the exact merge result (triggers `change` and
  `queue`, GitHub `pull_request` and `merge_group`). A blocking builder without `queue` is an error.
- A repo with no blocking builder is refused as ungated. With a manifest, every target's kind must
  be covered by a blocking builder, so no target lands unverified.
- Backend code sits in `qqgate/backends/<backend>.py`, picked by the `backend` field. `github`
  checks that infra-config generates a workflow whose job is each required check on both events,
  emits the ruleset's `required_status_checks` rule (checks must come from the GitHub Actions app),
  and reads a commit's check runs. `launchpad` is one new module.
- A verdict passes only when every required check reported `success`. Missing, running, skipped
  and neutral checks are refusals. Exit codes: 0 pass, 1 refused, 2 the gate could not decide,
  3 the repo is not in repos.toml (`required`, `rule` and `verdict`; with `--json`, stdout is `{"repo": ..., "onboarded": false}`).

```sh
qqgate required --config ../infra-config --repo xo-space [--manifest infra/repo.toml]
qqgate rule     --config ../infra-config --repo xo-space          # ruleset rule JSON (V0-ORG-03 applies it)
qqgate verdict  --config ../infra-config --repo xo-space --sha <commit>   # or --observed checks.json
```

Today: `xo-space` requires `xo-space-presubmit`, `innernet` requires `innernet-presubmit`, `website` requires `website-presubmit`, `xo` requires `xo-presubmit`.
xo-space's hand-written `tests` check is not required: the generated presubmit runs everything it
ran, and V0-ONB-01 deleted `tests.yml` (xo-space #217). `transitional_checks` in `settings/github.toml` can still add
a hand-written check after the generated ones.

"A red PR is refused" has two halves. CI here proves the gate's half: a red check on xo-space or innernet
gives a refusal (website and xo too). The live half needs the generated workflows delivered (xo-space #211, innernet
#37, website #1, xo #58), the rulesets applied (V0-ORG-03, suraj) and the manifests (V0-ONB-01/02). All four
products have their workflows and `infra/repo.toml` on `main`. The repo rulesets are applied for
xo-space, innernet and website; xo's wait on the next settings run. No live refusal of a red PR is
recorded yet.

## Merge queue and rulesets (V0-ORG-03)

`settings/github.toml` is the merge queue and rulesets as code, for all thirteen infra repos and
the four product repos (xo-space, innernet, website, xo). `qqgate settings plan` prints them, `verify` says which repos are safe to switch
on today (every required check must run on `pull_request` and `merge_group` there), and `apply`
creates or updates them by name for ready repos only. An org admin runs one command,
`scripts/apply.sh`; see [docs/apply-settings.md](docs/apply-settings.md).

A user org (the one-command setup, quirq-ai/setup) passes its own file with `--settings FILE`
(from [templates/user-org-settings.toml](templates/user-org-settings.toml)), `--config` its data-only
`qq-config` checkout, `--infra-config` infra-config at `qq-config`'s `qq.toml` pin
(`[infra-config] commit`) and, for `verify` and `apply`, `--config-commit`. Such a file gets only
`qq-main` and `qq-reserved-tags`, never for quirq-ai, and `apply.sh` never passes these flags.
`qqgate settings check --settings FILE` reads (GETs only) what already protects each of its repos.
Run qqgate from a gate checkout installed with `pip install -e`, as `apply.sh` does: it reads
`settings/` and `pins.toml` from that checkout.

## Agnosticism guard (V0-GAT-02)

`qqgate guard --repo <core repo> [ROOT]` fails if shipped code in a core repo (qq, sync, gate,
test-pipelines, gardener, release; plan §5.1) names a language, build tool or deploy target. Python
files are read with `ast` (identifiers, imports, strings) and `tokenize` (comments); other files are
grepped. Tests, docs and CI are not core code. The terms and the reviewed per-file exceptions (for
example qq's launcher, which starts qq's own Python) are in `guard/terms.toml`, a policy file;
there is no inline pragma. Registered media types (`application/vnd.docker...`) are formats, not
targets, and are skipped. Each core repo adds
`qqgate guard --repo <name> .` to its presubmit (qq, test-pipelines, gardener and release do;
sync does not yet). gate runs it in its own presubmit; this repo's `settings-drift` job sweeps the
other five.

## Admission bar (V1-GAT-02)

`qqgate admission --config DIR [--repo NAME] [--runs N] [--json]` measures every required check
from its newest completed merge-queue runs (20 by default; GitHub Actions jobs named like the check,
start to end, failures included) against infra-config `gate.toml [admission]`: the median must stay
under `max_p50_minutes` (15) and no run may pass `max_minutes` (40, also the queue's own timeout).
A check over the bar is `over` (exit 1); fewer than 3 runs is `not-measured`, never `within`; a
repo whose runs cannot be read exits 2. `--json` prints `qq-admission/1` for the scorecard. The
daily `drift` workflow prints it and warns on anything over the bar.

## Workflow guard

`qqgate workflows [ROOT...]` holds every GitHub Actions workflow to three rules, read from the YAML
(nothing runs): `permissions:` at the top granting nothing above read (a job asks for its own
writes); every `uses:` pinned to a full 40-hex commit (or a local `./` path with no ref and no `..`,
or an image by sha256 digest); every `actions/checkout` with `persist-credentials: false`, unless
that job's own `permissions:` grant `contents: write` (it checks out to push). The last two rules
also hold inside every composite action (`action.yml`) in the repo, since a `./` step runs it with
the job's token, and every `./` action a workflow uses is resolved and checked wherever it
lives; one with no `action.yml` there is a problem. A file that is not valid YAML, or that fails in
any other way, is a problem of its own and the sweep goes on. Exit 0
ok, 1 a problem, 2 a ROOT that does not exist or cannot be read. gate's presubmit runs it on gate
itself (required).

The org-wide sweep covers `qqgate repos --registry <infra-config main>/config/repos.toml`: every
repo in `settings/github.toml` plus every repo infra-config's registry names, so a product onboarded
there is swept even before gate's settings list it. The `settings-drift` presubmit job only warns.
The daily `drift` workflow has one job per question, so each is red on its own: `workflows` fails
until every repo fixes its files; `settings` fails on drift; `registry` fails while
infra-config's registry names a repo missing from `settings/github.toml` (`qqgate repos --check`).

## Settings drift

`qqgate settings drift --config DIR [--repo NAME]` compares what GitHub enforces on each repo
(rulesets, the merge queue, `allow_auto_merge`) with what `settings apply` would write, with GETs
only. Drift (exit 1) is a ruleset of ours that is missing or differs, a ruleset on the repo that
settings do not name, classic branch protection, or a setting that differs: a settings PR that was
merged but never applied, or a rule changed in the UI. A ruleset prints `ok` only when every field
of ours was read and matched. GitHub shows bypass actors, merge settings and classic protection
only to admins; with a lesser token those print as `unknown` with what was not checked, never as a
match, and the summary says so. A repo that cannot be read, or a ruleset whose enforcement, target,
conditions or rules are missing from GitHub's answer, exits 2. The daily `drift` workflow (05:23
UTC) runs it with the job's own read-only token, so bypass actors and `allow_auto_merge` are not
checked there; an admin's run of the same command checks them. To fix drift, an admin runs
`scripts/apply.sh` ([docs/apply-settings.md](docs/apply-settings.md)); the dry run shows the same
differences.

## Gate timing (V0-GAT-04)

Scorecard v0 (test-pipelines) reports gate time per repo as p50 and p90 of queue entry to verdict,
from each gate run's `Run.queued_at`. The merge_group payload carries no queue-entry time, so a gate
job runs `quirq-ai/gate/timing@<commit>` before the result sink: it reads the PR from the queue ref,
takes the newest `added_to_merge_queue` event on its timeline at or before the group was built, and
exports `QQ_QUEUED_AT` (RFC 3339 UTC) for the sink. If the timeline cannot be read it exports nothing
(the merge-group commit's time would understate the wait without anyone seeing it) and warns. It
never fails the job, and it installs nothing: it runs gate's own source on whatever `python3` is
first on PATH (3.11 or later; older warns and skips), isolated from site-packages, with the standard
library only. The job's token needs `pull-requests: read` (and
`contents: read`).

Scorecard caveats for v0: with several PRs in one group, the group is timed from the tip PR's queue
entry. Put the timing step and the sink only in the gate job that finishes last, so each gate run
is one sample.

## v0 status

| Item | PR | State |
| --- | --- | --- |
| bootstrap | #1 | merged |
| V0-GAT-01 | #2 | merged; no live refusal recorded yet |
| V0-ORG-03 | #3, #5, #9, #10, #13, #14, #15, #16, #17, #20, #23, #24, #25, #26, #28 | merged; suraj ran `scripts/apply.sh` ([docs/apply-settings.md](docs/apply-settings.md)) at 6610664, which applied the repo rulesets. The settings merged since (#25 toolchains' `promotion-gate`, #26 the release executor bypass, #28 website) take effect only when the command runs at a later commit, and no such run is recorded. #24 `allow_auto_merge` was set by hand on 2026-10-04: it is on in every repo but xo-space and website, and the next run sets website. Org rulesets are all off: quirq-ai is on GitHub Free and suraj chose no org-wide rules; the Dependabot branch rules wait |
| V0-GAT-02 | #4 | merged |
| V0-GAT-03 | | waits on V0-ORG-02 (suraj's owners) |
| V0-GAT-04 | #6 | merged; the sink reads QQ_QUEUED_AT (test-pipelines 1e3ddb1), and infra-config's generated gate builders run the timing step (infra-config #10, #20). The scorecard of 2026-10-07 shows gate time for xo-space (p50 2.1 min over 5 runs) and innernet (p50 0.9 min over 2 runs) |
| not-onboarded exit 3 (for qq) | #7 | merged |

## Known conflict

suraj cannot approve PRs opened under his own account, so an owner-review rule needs a second
human owner or a bot identity. TODO(suraj): pick one; the gate does not work around it.

## License

Apache License 2.0; see [LICENSE](LICENSE).
