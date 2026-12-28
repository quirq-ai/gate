"""The workflow guard (`qqgate workflows`): read-only top permissions, pinned `uses:`, no persisted
checkout credentials unless the job writes contents."""
import textwrap

import pytest

from qqgate.backends import github
from qqgate.cli import main
from qqgate.errors import GateError

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def repo(tmp_path, files: dict[str, str]):
    for name, text in files.items():
        p = tmp_path / ".github" / "workflows" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text))
    return tmp_path


GOOD = f"""\
    name: presubmit
    on: [pull_request, merge_group]
    permissions:
      contents: read
    jobs:
      test:
        runs-on: ubuntu-24.04
        steps:
          - uses: actions/checkout@{SHA} # v7.0.1
            with:
              persist-credentials: false
          - uses: ./local-action
          - run: true
"""


def messages(root):
    return [p.message for p in github.workflow_problems(root)]


def test_a_good_workflow_passes(tmp_path):
    assert messages(repo(tmp_path, {"presubmit.yml": GOOD})) == []


@pytest.mark.parametrize("perm", ["{}", "read-all", "\n  contents: read\n  pull-requests: read", "\n  contents: none"])
def test_read_only_top_permissions_pass(tmp_path, perm):
    text = GOOD.replace("permissions:\n      contents: read", "permissions: " + perm.replace("\n", "\n    "))
    assert messages(repo(tmp_path, {"a.yml": text})) == []


@pytest.mark.parametrize("perm,needle", [
    (None, "no top-level `permissions:`"),
    ("write-all", "grants more than read"),
    ("\n  contents: write", "grants contents: write"),
    ("\n  contents: read\n  issues: write", "grants issues: write"),
])
def test_top_permissions_above_read_fail(tmp_path, perm, needle):
    if perm is None:
        text = GOOD.replace("    permissions:\n      contents: read\n", "")
    else:
        text = GOOD.replace("permissions:\n      contents: read", "permissions: " + perm.replace("\n", "\n    "))
    [m] = messages(repo(tmp_path, {"a.yml": text}))
    assert needle in m


@pytest.mark.parametrize("uses", ["actions/checkout@v7", "actions/checkout@main", f"actions/checkout@{SHA[:12]}",
                                  "docker://alpine:3", f"actions/checkout@{SHA.upper()}"])
def test_unpinned_uses_fail(tmp_path, uses):
    text = GOOD.replace(f"actions/checkout@{SHA}", uses)
    found = messages(repo(tmp_path, {"a.yml": text}))
    assert any("is not pinned to a full 40-hex commit" in m for m in found)


def test_pinned_paths_and_images_pass(tmp_path):
    text = GOOD.replace("- uses: ./local-action", f"- uses: quirq-ai/gate/timing@{SHA}\n          - uses: "
                        f"docker://ghcr.io/x/y@sha256:{'a' * 64}")
    assert messages(repo(tmp_path, {"a.yml": text})) == []


def test_reusable_workflow_job_must_be_pinned(tmp_path):
    text = GOOD + """\
      call:
        uses: quirq-ai/infra-config/.github/workflows/x.yml@main
      local:
        uses: ./.github/workflows/y.yml
"""
    [m] = messages(repo(tmp_path, {"a.yml": text}))
    assert m.startswith("job call: `uses: quirq-ai/infra-config/.github/workflows/x.yml@main`")


def test_checkout_that_keeps_credentials_fails(tmp_path):
    text = GOOD.replace("            with:\n              persist-credentials: false\n", "")
    [p] = github.workflow_problems(repo(tmp_path, {"a.yml": text}))
    assert "persist-credentials: false" in p.message and p.line == 9


def test_quoted_false_counts(tmp_path):
    text = GOOD.replace("persist-credentials: false", "persist-credentials: 'false'")
    assert messages(repo(tmp_path, {"a.yml": text})) == []


def test_a_job_that_writes_contents_may_keep_credentials(tmp_path):
    text = GOOD.replace("            with:\n              persist-credentials: false\n", "").replace(
        "        runs-on: ubuntu-24.04\n", "        runs-on: ubuntu-24.04\n        permissions:\n          contents: write\n")
    assert messages(repo(tmp_path, {"a.yml": text})) == []


def test_lines_follow_each_step(tmp_path):
    two = GOOD.replace("          - uses: ./local-action\n",
                       f"          - uses: actions/checkout@{SHA} # v7.0.1\n            with:\n              repository: a/b\n")
    [p] = github.workflow_problems(repo(tmp_path, {"a.yml": two}))
    assert p.line == 12


def test_bad_yaml_is_an_error(tmp_path):
    root = repo(tmp_path, {"a.yml": "jobs: [\n"})
    with pytest.raises(GateError, match="not valid YAML"):
        github.workflow_problems(root)
    assert main(["workflows", str(root)]) == 2


def test_cli_exit_codes(tmp_path, capsys):
    good = repo(tmp_path / "good", {"a.yml": GOOD})
    bad = repo(tmp_path / "bad", {"a.yml": GOOD.replace(SHA, "v7")})
    assert main(["workflows", str(good)]) == 0
    assert main(["workflows", str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert "good: workflows ok" in out and "bad: .github/workflows/a.yml:9: job test" in out


def test_this_repo_keeps_the_rules():
    from tests.conftest import ROOT
    assert github.workflow_problems(ROOT) == []
