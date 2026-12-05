import threading

import pytest

from src.matcher.batch import ScoreTask
from src.matcher.gemini import ScoringBusy
from src.matcher.prepare import ScoringBudget, prepare_and_score
from src.scraper.linkedin_detail import DetailResult


def _task(needs: bool = True, description: str = "") -> ScoreTask:
    return ScoreTask(index=0, title="Data Engineer", company="c", location="Berlin", description=description,
                     url="https://www.linkedin.com/jobs/view/1", needs_description=needs)


def _run(task: ScoreTask, *, budget: ScoringBudget | None = None, detail: DetailResult | None = None,
         reject: str | None = None, score=None):
    fetched: list[str] = []
    scored: list[str] = []

    def fetch(url: str, title: str) -> DetailResult:
        fetched.append(url)
        return detail or DetailResult("ok", "Python, Spark", "Remote")

    def do_score(t: ScoreTask, description: str) -> dict:
        scored.append(description)
        return score(t, description) if score else {"score": 80}

    outcome = prepare_and_score(task, budget=budget or ScoringBudget(5), fetch=fetch,
                                reject=lambda title, description: reject, score=do_score)
    return outcome, fetched, scored


def test_linkedin_job_reads_its_description_then_scores_with_it() -> None:
    outcome, fetched, scored = _run(_task())
    assert outcome.status == "scored" and outcome.result == {"score": 80}
    assert outcome.description == "Python, Spark" and outcome.work_type == "Remote"
    assert fetched == ["https://www.linkedin.com/jobs/view/1"] and scored == ["Python, Spark"]


def test_job_with_a_stored_description_is_not_fetched() -> None:
    outcome, fetched, scored = _run(_task(needs=False, description="stored"))
    assert outcome.status == "scored" and outcome.description is None     # nothing new to save
    assert fetched == [] and scored == ["stored"]


def test_description_deal_breaker_drops_the_job_without_a_scoring_call() -> None:
    outcome, _, scored = _run(_task(), reject="requires German")
    assert outcome.status == "filtered" and outcome.description == "Python, Spark" and scored == []
    assert outcome.reason == "requires German"


def test_unreadable_description_leaves_the_job_for_the_next_run() -> None:
    outcome, _, scored = _run(_task(), detail=DetailResult("failed", reason="HTTP 429"))
    assert outcome.status == "no_description" and scored == []


def test_closed_posting() -> None:
    outcome, _, scored = _run(_task(), detail=DetailResult("closed"))
    assert outcome.status == "closed" and scored == []


def test_used_up_budget_defers_without_fetching() -> None:
    budget = ScoringBudget(0)
    outcome, fetched, scored = _run(_task(), budget=budget)
    assert outcome.status == "deferred" and fetched == [] and scored == []


def test_budget_is_given_back_when_scoring_fails() -> None:
    budget = ScoringBudget(1)

    def busy(t, d):
        raise ScoringBusy("503")

    with pytest.raises(ScoringBusy):
        _run(_task(), budget=budget, score=busy)
    assert budget.left()                                   # the retry after the outage can still score


def test_budget_is_shared_by_threads() -> None:
    budget = ScoringBudget(3)
    taken: list[bool] = []
    lock = threading.Lock()

    def take() -> None:
        ok = budget.take()
        with lock:
            taken.append(ok)

    threads = [threading.Thread(target=take) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert taken.count(True) == 3 and not budget.left()


def _in(location: str, needs: bool = False) -> ScoreTask:
    return ScoreTask(index=0, title="Data Engineer", company="c", location=location, description="d",
                     url="https://www.linkedin.com/jobs/view/1", needs_description=needs)


def test_budget_caps_each_country_and_the_total() -> None:
    budget = ScoringBudget(3, per_key=2, key=lambda t: t.location)
    berlin, austin = _in("Berlin"), _in("Austin")
    assert budget.take(berlin) and budget.take(berlin)
    assert not budget.left(berlin) and not budget.take(berlin)
    assert budget.take(austin) and not budget.left(austin)          # the run's 3 calls are used
    budget.give_back(berlin)
    assert budget.left(berlin) and budget.take(berlin)


def test_budget_stops_at_its_deadline() -> None:
    now = [0.0]
    budget = ScoringBudget(10, seconds=60, clock=lambda: now[0])
    assert budget.take()
    now[0] = 61.0
    assert not budget.left() and not budget.take()


def test_a_full_country_is_deferred_before_its_page_is_read() -> None:
    budget = ScoringBudget(5, per_key=1, key=lambda t: t.location)
    assert budget.take(_in("Berlin"))
    outcome, fetched, scored = _run(_in("Berlin", needs=True), budget=budget)
    assert outcome.status == "deferred" and fetched == [] and scored == []


def test_budget_stops_a_country_once_its_goal_can_be_met() -> None:
    budget = ScoringBudget(10, per_key=5, key=lambda t: t.location, goal=5, found={"Berlin": 3}, threshold=60)
    berlin = _in("Berlin")
    assert budget.take(berlin) and budget.take(berlin)
    assert not budget.take(berlin)                    # 3 found + 2 in flight could meet the goal
    budget.finish(berlin, {"score": 40})              # one fell short
    assert budget.take(berlin)
    budget.finish(berlin, {"score": 70})
    budget.finish(berlin, {"score": 80})
    assert not budget.left(berlin) and budget.left(_in("Austin"))


def test_a_scored_job_is_reported_back_to_the_budget() -> None:
    budget = ScoringBudget(5, per_key=5, key=lambda t: t.location, goal=1, threshold=60)
    outcome, _, _ = _run(_in("Berlin"), budget=budget, score=lambda t, d: {"score": 75})
    assert outcome.status == "scored" and not budget.left(_in("Berlin"))


def test_the_budget_counts_only_what_its_match_rule_accepts() -> None:
    takeable = lambda result: result.get("eligibility") == "relocation_visa"  # noqa: E731
    budget = ScoringBudget(10, per_key=5, key=lambda t: t.location, goal=1, threshold=60, is_match=takeable)
    berlin = _in("Berlin")
    assert budget.take(berlin)
    budget.finish(berlin, {"score": 95, "eligibility": "relocation_unclear"})    # not one the owner can take
    assert budget.take(berlin)
    budget.finish(berlin, {"score": 70, "eligibility": "relocation_visa"})
    assert not budget.left(berlin)
