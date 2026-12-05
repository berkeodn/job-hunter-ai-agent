import threading

from src.scraper.pacing import Pacer


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _pacer(clock: Clock, gap: float = 3.0) -> Pacer:
    return Pacer(gap, gap, clock=clock, sleep=clock.sleep, rand=lambda lo, hi: lo)


def test_first_request_goes_at_once_then_requests_are_spaced() -> None:
    clock = Clock()
    pacer = _pacer(clock)
    pacer.wait()
    pacer.wait()
    pacer.wait()
    assert clock.slept == [3.0, 3.0]


def test_time_already_passed_counts_toward_the_gap() -> None:
    clock = Clock()
    pacer = _pacer(clock)
    pacer.wait()
    clock.now += 2.0
    pacer.wait()
    assert clock.slept == [1.0]


def test_hold_pushes_back_every_caller() -> None:
    clock = Clock()
    pacer = _pacer(clock)
    pacer.wait()                       # next slot at +3
    pacer.hold(5.0)                    # a 429: nobody before +5
    pacer.wait()
    assert clock.slept == [5.0]
    pacer.hold(1.0)                    # shorter than the next gap: no change
    pacer.wait()
    assert clock.slept == [5.0, 3.0]


def test_threads_get_distinct_slots() -> None:
    clock = Clock()
    lock = threading.Lock()
    slots: list[float] = []

    def sleep(seconds: float) -> None:
        with lock:
            slots.append(seconds)

    pacer = Pacer(2.0, 2.0, clock=clock, sleep=sleep, rand=lambda lo, hi: lo)
    threads = [threading.Thread(target=pacer.wait) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(slots) == [2.0, 4.0, 6.0]          # one goes at once, the rest 2 s apart
