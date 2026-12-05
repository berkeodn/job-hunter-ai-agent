from src.rate_limit import ModelLimits, RateLimiter, limits_for


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_rpm_waits_until_the_oldest_request_leaves_the_window() -> None:
    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=10), clock=clock)      # 9 after the margin
    for _ in range(9):
        assert lim.delay_for(0) == 0
        lim.record(0)
        clock.now += 1
    assert lim.delay_for(0) == 60 - 9                        # first call at t=1000, now t=1009
    clock.now += 51
    assert lim.delay_for(0) == 0


def test_tpm_waits_for_enough_tokens_to_expire() -> None:
    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=100, tpm=100_000), clock=clock)   # 90k tokens/min
    lim.record(50_000)
    clock.now += 10
    lim.record(30_000)
    clock.now += 10
    assert lim.delay_for(5_000) == 0                         # 85k <= 90k
    assert lim.delay_for(20_000) == 40                       # first 50k leave at t+60
    assert lim.delay_for(200_000) == 50                      # capped to the minute budget: both must leave


def test_daily_share() -> None:
    lim = RateLimiter(ModelLimits(rpm=100, rpd=10))           # 9 after the margin
    for _ in range(9):
        assert not lim.daily_share_used()
        lim.record(1)
    assert lim.daily_share_used()


def test_zero_limits_mean_unlimited() -> None:
    lim = RateLimiter(ModelLimits(rpm=0, tpm=0, rpd=0))
    for _ in range(1000):
        lim.record(10_000)
    assert lim.delay_for(10_000) == 0
    assert not lim.daily_share_used()


def test_limits_for_falls_back_to_default() -> None:
    table = {"a": {"rpm": 15, "tpm": 250_000, "rpd": 500}}
    assert limits_for("a", table, {"rpm": 5}) == ModelLimits(15, 250_000, 500)
    assert limits_for("b", table, {"rpm": 5, "rpd": 20}) == ModelLimits(5, 0, 20)


def test_marked_exhausted_limiter_reports_its_daily_share_used() -> None:
    limiter = RateLimiter(ModelLimits(rpm=10, rpd=1000))
    assert not limiter.daily_share_used()
    limiter.mark_exhausted()
    assert limiter.daily_share_used()


def test_reserve_books_the_next_free_slot() -> None:
    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=3), clock=clock)        # 2 per minute after the margin
    assert lim.reserve(0) == 0
    assert lim.reserve(0) == 0
    assert lim.reserve(0) == 60                                # third waits for the first to leave
    assert lim.reserve(0) == 60                                # shares that later minute (2 per minute)
    assert lim.reserve(0) == 120                               # booked slots count: the next minute is full


def test_reserve_is_safe_across_threads() -> None:
    import threading

    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=11), clock=clock)        # 9 per minute after the margin
    waits: list[float] = []
    lock = threading.Lock()

    def book() -> None:
        w = lim.reserve(0)
        with lock:
            waits.append(w)

    threads = [threading.Thread(target=book) for _ in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for w in waits if w == 0) == 9                # exactly the per-minute allowance


def test_reserve_respects_tokens_per_minute() -> None:
    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=100, tpm=10_000), clock=clock)   # 9,000 tokens/min after margin
    assert lim.reserve(5_000) == 0
    assert lim.reserve(5_000) == 60                            # 10,000 > 9,000: wait for the first


def test_pause_holds_every_caller_until_it_ends() -> None:
    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=100), clock=clock)
    lim.pause(30)
    assert lim.delay_for(0) == 30
    lim.pause(10)                                            # a shorter pause does not cut it short
    assert lim.delay_for(0) == 30
    assert lim.reserve(0) == 30
    clock.now += 31
    assert lim.delay_for(0) == 0


def test_booked_tokens_counts_the_current_window() -> None:
    clock = Clock()
    lim = RateLimiter(ModelLimits(rpm=100, tpm=100_000), clock=clock)
    lim.record(4_000)
    clock.now += 30
    lim.record(1_000)
    assert lim.booked_tokens() == 5_000
    clock.now += 31
    assert lim.booked_tokens() == 1_000
