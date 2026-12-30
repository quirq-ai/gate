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
    act = tmp_path / "local-action" / "action.yml"   # what GOOD's `uses: ./local-action` runs
    act.parent.mkdir(parents=True, exist_ok=True)
    act.write_text("name: local\nruns:\n  using: node20\n  main: index.js\n")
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
    [m] = messages(repo(tmp_path, {"a.yml": text, "y.yml": GOOD}))
    assert m.startswith("job call: `uses: quirq-ai/infra-config/.github/workflows/x.yml@main`")


def _action(root, rel, text):
    p = root / rel / "action.yml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))


def test_every_local_action_a_workflow_uses_is_resolved_and_checked(tmp_path):
    wf = GOOD.replace("          - uses: ./local-action\n",
                      "          - uses: ./local-action\n          - uses: ./node_modules/hidden\n"
                      "          - uses: ./missing\n          - uses: ./caps\n")
    root = repo(tmp_path, {"a.yml": wf})
    _action(root, "node_modules/hidden", """\
        runs:
          using: composite
          steps:
            - uses: ./nested
    """)
    _action(root, "nested", """\
        runs:
          using: composite
          steps:
            - uses: evil/nested@main
    """)
    _action(root, "caps", """\
        runs:
          using: Composite
          steps:
            - uses: evil/caps@v1
    """)
    msgs = messages(root)
    assert any("evil/nested@main" in m for m in msgs)            # reached through a skipped folder
    assert any("evil/caps@v1" in m for m in msgs)                # `using: Composite`
    assert any("`uses: ./missing` names no action.yml" in m for m in msgs)
    assert len(msgs) == 3


def test_an_odd_error_in_one_file_does_not_stop_the_sweep(tmp_path, monkeypatch):
    root = repo(tmp_path, {"a.yml": GOOD, "b.yml": GOOD.replace(SHA, "v7")})
    real = github.workflow_file_problems

    def boom(path, rel=None, local=None):
        if path.name == "a.yml":
            raise RecursionError("too deep")
        return real(path, rel, local)

    monkeypatch.setattr(github, "workflow_file_problems", boom)
    msgs = messages(root)
    assert any("could not be checked: RecursionError" in m for m in msgs)
    assert any("`uses: actions/checkout@v7`" in m for m in msgs)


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


def test_bad_yaml_is_a_problem_and_the_sweep_goes_on(tmp_path, capsys):
    broken = repo(tmp_path / "broken", {"a.yml": "jobs: [\n", "b.yml": GOOD.replace(SHA, "v7")})
    later = repo(tmp_path / "later", {"a.yml": GOOD.replace(SHA, "main")})
    msgs = messages(broken)
    assert any("not valid YAML, so not checked" in m for m in msgs) and any("`uses: actions/checkout@v7`" in m
                                                                           for m in msgs)
    assert main(["workflows", str(broken), str(later)]) == 1
    assert "later: 1 workflow problem(s)" in capsys.readouterr().out


def test_a_with_that_is_not_a_mapping_is_a_problem_not_a_crash(tmp_path):
    bad = GOOD.replace("            with:\n              persist-credentials: false\n", "            with: foo\n")
    assert len(messages(repo(tmp_path, {"a.yml": bad}))) == 1


def test_a_missing_root_is_not_a_pass(tmp_path, capsys):
    good = repo(tmp_path / "good", {"a.yml": GOOD})
    assert main(["workflows", str(tmp_path / "nope")]) == 2
    assert main(["workflows", str(tmp_path / "nope"), str(good)]) == 2
    out = capsys.readouterr().out
    assert "nope: not checked" in out and "good: workflows ok" in out
    with pytest.raises(GateError, match="no such directory"):
        github.workflow_problems(tmp_path / "nope")


def test_yaml_extension_is_read_too(tmp_path):
    assert len(messages(repo(tmp_path, {"a.yaml": GOOD.replace(SHA, "v7")}))) == 1


def test_a_job_with_read_permissions_must_still_drop_credentials(tmp_path):
    keep = GOOD.replace("            with:\n              persist-credentials: false\n", "").replace(
        "        runs-on:", "        permissions:\n          contents: read\n          pull-requests: write\n"
                           "        runs-on:")
    assert len(messages(repo(tmp_path, {"a.yml": keep}))) == 1


def test_a_write_all_job_may_keep_credentials_but_a_write_all_top_fails(tmp_path):
    keep = GOOD.replace("            with:\n              persist-credentials: false\n", "").replace(
        "        runs-on:", "        permissions: write-all\n        runs-on:")
    assert messages(repo(tmp_path / "job", {"a.yml": keep})) == []
    top = GOOD.replace("permissions:\n      contents: read", "permissions: write-all")
    assert len(messages(repo(tmp_path / "top", {"a.yml": top}))) == 1


@pytest.mark.parametrize("uses", [f"Actions/Checkout@{SHA}", f"actions/checkout/.@{SHA}"])
def test_checkout_is_matched_whatever_its_case_or_subpath(tmp_path, uses):
    keep = GOOD.replace("            with:\n              persist-credentials: false\n", "").replace(
        f"actions/checkout@{SHA}", uses)
    assert len(messages(repo(tmp_path, {"a.yml": keep}))) == 1


@pytest.mark.parametrize("uses", ["./../../other/action@main", "./x@main", "./a/../../b"])
def test_a_local_path_may_not_carry_a_ref_or_climb_out(tmp_path, uses):
    wf = GOOD.replace("./local-action", uses)
    [m] = messages(repo(tmp_path, {"a.yml": wf}))
    assert "is not pinned" in m


def test_composite_actions_keep_rules_two_and_three(tmp_path):
    root = repo(tmp_path, {"a.yml": GOOD})
    act = root / ".github" / "actions" / "foo" / "action.yml"
    act.parent.mkdir(parents=True)
    act.write_text(textwrap.dedent(f"""\
        name: foo
        runs:
          using: composite
          steps:
            - uses: evil/action@main
            - uses: actions/checkout@{SHA}
            - uses: actions/checkout@{SHA}
              with:
                persist-credentials: false
            - run: true
              shell: bash
    """))
    (root / "node_modules" / "x").mkdir(parents=True)
    (root / "node_modules" / "x" / "action.yml").write_text("runs:\n  using: composite\n  steps:\n    - uses: a/b@v1\n")
    (root / "js").mkdir()
    (root / "js" / "action.yaml").write_text("runs:\n  using: node20\n  main: index.js\n")
    ps = github.workflow_problems(root)
    assert [(p.path, p.line) for p in ps] == [(".github/actions/foo/action.yml", 5),
                                              (".github/actions/foo/action.yml", 6)]
    assert "evil/action@main" in ps[0].message and "keeps the token" in ps[1].message


def test_control_characters_from_the_file_are_escaped(tmp_path):
    wf = GOOD.replace("./local-action", '"a/b@v1\\n::stop-commands::x"')
    [m] = messages(repo(tmp_path, {"a.yml": wf}))
    assert "\n" not in m and "\\n::stop-commands::" in m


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


def test_an_odd_local_path_is_its_own_problem_and_the_sweep_goes_on(tmp_path):
    wf = GOOD.replace("./local-action", '"./a\\0b"')
    r = repo(tmp_path, {"a.yml": wf, "b.yml": GOOD.replace("persist-credentials: false", "persist-credentials: true")})
    problems = github.workflow_problems(r)
    assert any("could not be checked" in p.message and "a\\x00b" in p.message for p in problems)
    assert any(p.path.endswith("b.yml") for p in problems)


def test_admission_output_is_escaped(capsys):
    from qqgate.cli import _github_safe
    assert _github_safe("x\n::error file=a::injected") == "x\\n::error file=a::injected"
