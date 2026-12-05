"""The agent's loop guard: steps that only scroll or wait, whatever their amounts."""

from types import SimpleNamespace

from src.applicant.adapters.loop_watchdog import (
    ActionLoopWatchdog,
    RepeatGuard,
    idle_stop_reason,
    missing_index_stop_reason,
)


class _Action:
    def __init__(self, name: str, **params) -> None:
        self._data = {name: params}

    def model_dump(self, exclude_unset: bool = True) -> dict:
        return self._data


def _step(*actions: _Action) -> SimpleNamespace:
    return SimpleNamespace(action=list(actions))


def test_steps_that_only_scroll_or_wait_make_an_idle_streak() -> None:
    wd = ActionLoopWatchdog()
    wd.record_model_output(_step(_Action("scroll", down=True, pages=5.0, index=888)))
    wd.record_model_output(_step(_Action("scroll", down=False, pages=5.0, index=1326)))
    wd.record_model_output(_step(_Action("scroll", down=True, pages=3.0, index=None)))
    wd.record_model_output(_step(_Action("wait", seconds=3), _Action("scroll", down=True, pages=10.0)))
    assert wd.idle_streak == 4                        # different amounts and targets: still no progress


def test_a_step_that_fills_or_clicks_ends_the_streak() -> None:
    wd = ActionLoopWatchdog()
    for _ in range(3):
        wd.record_model_output(_step(_Action("scroll", down=True)))
    wd.record_model_output(_step(_Action("scroll", down=True), _Action("input", index=4, text="x")))
    assert wd.idle_streak == 0
    wd.record_model_output(_step(_Action("click", index=7)))
    assert wd.idle_streak == 0


def test_a_step_without_actions_leaves_the_streak_alone() -> None:
    wd = ActionLoopWatchdog()
    wd.record_model_output(_step(_Action("scroll")))
    wd.record_model_output(SimpleNamespace(action=[]))
    wd.record_model_output(None)
    assert wd.idle_streak == 1


def test_the_run_stops_once_the_streak_reaches_the_limit() -> None:
    assert idle_stop_reason(9, 10) is None
    reason = idle_stop_reason(10, 10)
    assert reason and "10" in reason and "scroll" in reason
    assert idle_stop_reason(50, 0) is None            # 0 = off


def test_the_agent_adapter_reminds_then_stops_an_idle_agent() -> None:
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text(encoding="utf-8")
    assert "watchdog.idle_streak == settings.agent_idle_steps_nudge" in src
    assert "idle_stop_reason(watchdog.idle_streak, settings.agent_idle_steps_stop)" in src
    # The idle stop is reported like browser-use's loop stop: failed, with Retry in Telegram.
    assert "browser_loop_stop[0] = idle" in src


def _result(text: str = "", error: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(extracted_content=text, error=error)


MISSING = "Element index 530 not available - page may have changed. Try refreshing browser state."


def test_missing_index_steps_are_counted_over_the_recent_steps_not_only_in_a_row() -> None:
    # Run 47314337259 clicked missing indices 517 and 530 with other steps in between: a streak never grew.
    wd = ActionLoopWatchdog(missing_index_window=8)
    wd.record_results([_result(MISSING)])
    wd.record_results([_result("Typed 'No'")])
    wd.record_results([_result("Clicked button"), _result(MISSING)])     # any missing index in the step counts
    assert wd.missing_index_recent == 2 and wd.missing_index_hit_now
    wd.record_results([_result("Typed 'No'")])
    assert wd.missing_index_recent == 2 and not wd.missing_index_hit_now


def test_missing_index_hits_older_than_the_window_drop_out() -> None:
    wd = ActionLoopWatchdog(missing_index_window=3)
    wd.record_results([_result(MISSING)])
    for _ in range(3):
        wd.record_results([_result("ok")])
    assert wd.missing_index_recent == 0


def test_no_results_leave_the_missing_index_count_alone() -> None:
    wd = ActionLoopWatchdog()
    wd.record_results([_result(MISSING)])
    wd.record_results(None)
    wd.record_results([])
    assert wd.missing_index_recent == 1


def test_the_run_stops_after_enough_missing_index_steps() -> None:
    assert missing_index_stop_reason(4, 5) is None
    reason = missing_index_stop_reason(5, 5)
    assert reason and "5" in reason and "index" in reason
    assert missing_index_stop_reason(9, 0) is None


def test_the_same_action_runs_at_most_limit_times_in_a_row() -> None:
    guard = RepeatGuard(3)
    typing = {"index": 2553, "text": "<secret>private_address_line</secret>", "clear": True}
    assert [guard.refusal("input", typing) for _ in range(3)] == [None, None, None]
    refused = guard.refusal("input", typing)
    assert refused and "3 times" in refused and "next field" in refused
    assert guard.refusal("input", typing)                                # still refused
    assert guard.refusal("input", {**typing, "index": 2560}) is None     # another field
    assert guard.refusal("input", typing) is None                        # the streak starts over


def test_scrolling_in_between_does_not_reset_the_repeat_count() -> None:
    guard = RepeatGuard(2)
    click = {"index": 517}
    assert guard.refusal("click", click) is None
    assert guard.refusal("scroll", {"down": True}) is None and guard.refusal("wait", {"seconds": 2}) is None
    assert guard.refusal("click", click) is None
    assert guard.refusal("click", click) is not None


def test_a_repeat_limit_of_zero_never_refuses() -> None:
    guard = RepeatGuard(0)
    assert all(guard.refusal("click", {"index": 1}) is None for _ in range(10))


def test_the_agent_adapter_warns_then_stops_on_missing_indices() -> None:
    from pathlib import Path

    raw = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text(encoding="utf-8")
    src = " ".join(raw.split()).replace("( ", "(")
    assert "watchdog.record_results(" in src
    assert ("watchdog.missing_index_hit_now and watchdog.missing_index_recent == settings.agent_missing_index_nudge"
            in src)
    assert "missing_index_stop_reason(watchdog.missing_index_recent, settings.agent_missing_index_stop)" in src
    assert "missing_index_window=settings.agent_missing_index_window" in src
    assert "FormSecretsTools(repeat_limit=settings.agent_repeat_action_limit)" in src
