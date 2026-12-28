"""V1-GAT-02: the admission bar per required check (infra-config gate.toml [admission]).

A check may block the queue only if it is fast: its median merge-queue run must stay under
`max_p50_minutes`, and no run may pass `max_minutes` (the queue already times a check out there,
`check_response_timeout_minutes`). `qqgate admission` measures each required check from its recent
merge-queue runs and flags the ones over the bar, so the scorecard can show them and the owner can
speed them up or move work to post-submit. Too few runs is "not measured", never "within the bar".

The backend lists the durations; this module only judges them.
"""
from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass

MIN_RUNS = 3   # fewer merge-queue runs than this is not a median worth judging


@dataclass(frozen=True)
class CheckBar:
    repo: str
    check: str
    runs: int
    p50_minutes: float | None
    max_minutes: float | None
    state: str        # "within" | "over" | "not-measured"
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)


def judge(repo: str, check: str, minutes: list[float], max_p50: float, hard_max: float) -> CheckBar:
    if len(minutes) < MIN_RUNS:
        return CheckBar(repo, check, len(minutes), None, None, "not-measured",
                        f"{len(minutes)} merge-queue run(s) found, {MIN_RUNS} needed")
    p50, worst = round(statistics.median(minutes), 1), round(max(minutes), 1)
    over = []
    if p50 > max_p50:
        over.append(f"median {p50} min is over the {max_p50} min bar")
    if worst > hard_max:
        over.append(f"slowest run {worst} min is over the {hard_max} min limit")
    if over:
        return CheckBar(repo, check, len(minutes), p50, worst, "over", "; ".join(over))
    return CheckBar(repo, check, len(minutes), p50, worst, "within",
                    f"median {p50} min (bar {max_p50}), slowest {worst} min (limit {hard_max})")
