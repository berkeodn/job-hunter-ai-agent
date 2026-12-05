import threading
import time

from src.matcher.batch import ScoreTask, score_concurrently
from src.matcher.gemini import ScoringBusy, ScoringUnavailable


def _tasks(n: int) -> list[ScoreTask]:
    return [ScoreTask(index=i, title=f"t{i}", company="c", location="l", description="d") for i in range(n)]


def test_results_arrive_in_the_calling_thread() -> None:
    caller = threading.get_ident()
    seen: list[tuple[int, int]] = []

    def score(task: ScoreTask) -> dict:
        return {"score": task.index}

    def on_result(task: ScoreTask, result: dict) -> None:
        assert threading.get_ident() == caller       # DB writes stay on the main thread
        seen.append((task.index, result["score"]))

    assert score_concurrently(_tasks(6), score, workers=3, on_result=on_result) is None
    assert sorted(seen) == [(i, i) for i in range(6)]


def test_calls_overlap_up_to_the_worker_count() -> None:
    running, peak, lock = 0, 0, threading.Lock()

    def score(task: ScoreTask) -> dict:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return {}

    score_concurrently(_tasks(8), score, workers=4, on_result=lambda *_: None)
    assert peak == 4


def test_unavailable_scoring_stops_new_calls_and_is_reported() -> None:
    calls: list[int] = []
    lock = threading.Lock()

    def score(task: ScoreTask) -> dict:
        with lock:
            calls.append(task.index)
        if task.index == 0:
            raise ScoringUnavailable("all models busy")
        time.sleep(0.02)
        return {}

    done: list[int] = []
    message = score_concurrently(_tasks(20), score, workers=1, on_result=lambda t, _: done.append(t.index))
    assert message == "all models busy"
    assert calls == [0] and done == []


def test_an_unexpected_error_leaves_only_that_job_unscored() -> None:
    def score(task: ScoreTask) -> dict:
        if task.index == 1:
            raise RuntimeError("boom")
        return {}

    done: list[int] = []
    assert score_concurrently(_tasks(3), score, workers=2, on_result=lambda t, _: done.append(t.index)) is None
    assert sorted(done) == [0, 2]


def test_busy_models_are_waited_out_and_scoring_goes_on() -> None:
    # Google's "high demand" 503 passes in minutes: one outage must not end the run.
    attempts: dict[int, int] = {}
    sleeps: list[float] = []

    def score(task: ScoreTask) -> dict:
        attempts[task.index] = attempts.get(task.index, 0) + 1
        if task.index == 0 and attempts[0] < 3:
            raise ScoringBusy("503 UNAVAILABLE")
        return {"score": task.index}

    done: list[int] = []
    result = score_concurrently(_tasks(3), score, workers=1, on_result=lambda t, _: done.append(t.index),
                                outage_waits=(60.0, 120.0), sleep=sleeps.append)
    assert result is None
    assert sorted(done) == [0, 1, 2] and attempts[0] == 3
    assert sleeps == [60.0, 120.0]


def test_an_outage_longer_than_the_patience_stops_the_run() -> None:
    sleeps: list[float] = []

    def score(task: ScoreTask) -> dict:
        raise ScoringBusy("503 UNAVAILABLE")

    message = score_concurrently(_tasks(5), score, workers=1, on_result=lambda *_: None,
                                 outage_waits=(60.0,), sleep=sleeps.append)
    assert message == "503 UNAVAILABLE"
    assert sleeps == [60.0]                                  # tried once more, then gave up the run


def test_out_of_quota_stops_at_once_without_waiting() -> None:
    sleeps: list[float] = []

    def score(task: ScoreTask) -> dict:
        raise ScoringUnavailable("daily quota used")

    message = score_concurrently(_tasks(3), score, workers=1, on_result=lambda *_: None,
                                 outage_waits=(60.0,), sleep=sleeps.append)
    assert message == "daily quota used" and sleeps == []
