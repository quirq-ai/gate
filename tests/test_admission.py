"""V1-GAT-02: the admission bar per required check."""
import json

from qqgate import admission
from qqgate.backends import github
from qqgate.cli import main
from tests.test_settings import apply_env  # noqa: F401  (fixture)


def test_judge():
    assert admission.judge("r", "c", [1, 2], 15, 40).state == "not-measured"
    ok = admission.judge("r", "c", [1, 2, 3], 15, 40)
    assert (ok.state, ok.p50_minutes, ok.max_minutes) == ("within", 2, 3)
    slow = admission.judge("r", "c", [16, 17, 2], 15, 40)
    assert slow.state == "over" and "median 16 min is over the 15" in slow.reason
    spike = admission.judge("r", "c", [1, 1, 41], 15, 40)
    assert spike.state == "over" and "slowest run 41 min" in spike.reason


def test_check_durations_counts_finished_jobs_by_check_name(monkeypatch):
    def send(method, url, token, body=None):
        assert method == "GET"
        if url.endswith("per_page=5"):
            assert "event=merge_group&status=completed" in url
            return {"workflow_runs": [{"id": 1}, {"id": 2}]}
        jobs = {"1": [{"name": "presubmit", "conclusion": "success",
                       "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T10:06:00Z"},
                      {"name": "other", "conclusion": "success",
                       "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T11:00:00Z"}],
                "2": [{"name": "presubmit", "conclusion": "failure",
                       "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T10:03:00Z"},
                      {"name": "presubmit", "conclusion": "skipped",
                       "started_at": "2026-12-01T10:00:00Z", "completed_at": "2026-12-01T10:00:01Z"}]}
        return {"jobs": jobs[url.split("/runs/")[1].split("/")[0]]}

    monkeypatch.setattr(github, "_send", send)
    assert github.check_durations("quirq-ai", "gate", ("presubmit",), None, runs=5) == {"presubmit": [6.0, 3.0]}


def test_cmd_admission(apply_env, config_root, capsys):
    from qqgate.errors import GateError

    def durations(owner, repo, checks, token, runs):
        if repo == "sync":
            raise GateError("403")
        return {c: [20, 21, 22] if repo == "toolchains" else [1, 2, 3] for c in checks}

    apply_env.setattr(github, "check_durations", durations)
    args = ["admission", "--config", str(config_root), "--repo", "gate", "--repo", "toolchains", "--json"]
    assert main(args) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["schema"] == "qq-admission/1"
    assert {(c["repo"], c["check"], c["state"]) for c in out["checks"]} == {
        ("gate", "presubmit", "within"), ("toolchains", "ci", "over"), ("toolchains", "promotion-gate", "over")}
    assert main(["admission", "--config", str(config_root), "--repo", "gate", "--repo", "sync"]) == 2
    assert main(["admission", "--config", str(config_root), "--repo", "gate"]) == 0
