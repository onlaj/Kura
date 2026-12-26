"""Reliability estimated from the votes themselves, and the service that feeds the tabs."""
import os
import random

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication

from core.reliability_calculator import ReliabilityCalculator
from core.reliability_estimator import ReliabilityEstimate, estimate, find_repeats, summarize
from core.reliability_worker import ReliabilityService
from db.database import Database


def _votes(n, count, consistency, seed=0):
    """Votes on random nearby pairs; the higher index wins with the given probability."""
    rng = random.Random(seed)
    winners, losers = [], []
    for _ in range(count):
        a = rng.randrange(n - 1)
        b = min(n - 1, a + rng.randint(1, 4))
        up = rng.random() < consistency
        winners.append(b if up else a)
        losers.append(a if up else b)
    return winners, losers


# --- Estimator --------------------------------------------------------------

def test_consistent_voter_reads_higher_than_an_erratic_one():
    steady = estimate(*_votes(30, 600, 1.0), 30)
    erratic = estimate(*_votes(30, 600, 0.6), 30)
    assert steady.reliability > 94
    assert erratic.reliability < 85
    assert steady.agreed == steady.repeats > 100
    assert erratic.agreed < 0.7 * erratic.repeats


def test_random_answers_do_not_look_reliable():
    assert estimate(*_votes(30, 600, 0.5), 30).reliability < 80


def test_same_votes_give_the_same_figure():
    votes = _votes(30, 200, 0.8)
    assert estimate(*votes, 30) == estimate(*votes, 30)


def test_no_estimate_without_votes_or_items_or_when_cancelled():
    assert estimate([], [], 5) is None
    assert estimate([0], [0], 1) is None
    assert estimate([0], [1], 5, cancelled=lambda: True) is None


def test_items_without_votes_count_as_undecided():
    # 1 of 190 pairs voted on: the rest is a coin flip, not "unchanged"
    assert estimate([0], [1], 20).reliability < 65


def test_find_repeats():
    # (a, b), (b, c), (b, a) differs, (b, c) agrees; an immediate repeat is
    # how old versions stored a double vote, so it does not count
    assert find_repeats([0, 1, 1, 1, 1], [1, 2, 0, 2, 2]) == ([1, 1], [0, 2], 1)


# --- What is shown ------------------------------------------------------------

def test_shown_figure_is_the_lower_of_curve_and_estimate():
    curve = ReliabilityCalculator.calculate_reliability(50, 500)
    assert summarize(50, 500, "glicko2", ReliabilityEstimate(99, 0, 0, 500))[0] == curve
    shown, target, remaining = summarize(50, 500, "glicko2", ReliabilityEstimate(88, 0, 0, 500))
    assert (shown, target) == (88, 94)
    assert remaining == 1500  # error 12 -> 6 needs about 4 times the votes


def test_no_target_once_94_is_reached():
    assert summarize(50, 1000, "glicko2", ReliabilityEstimate(96, 0, 0, 1000))[1:] == (None, 0)


# --- Service --------------------------------------------------------------------

@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


@pytest.fixture
def service(app, db):
    reliability_service = ReliabilityService(db.db_path)
    yield reliability_service
    reliability_service.shutdown()


def _fill(db, album_id, n, votes):
    db.cursor.executemany("INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
                          [(f"/{album_id}/{i}.jpg", album_id) for i in range(n)])
    ids = [r[0] for r in db.cursor.execute("SELECT id FROM media WHERE album_id = ?", (album_id,))]
    db.cursor.executemany("INSERT INTO votes (winner_id, loser_id, album_id) VALUES (?, ?, ?)",
                          [(ids[w], ids[l], album_id) for w, l in zip(*votes)])
    db.conn.commit()


def _wait(service, count=1):
    """Run the event loop until `count` updates arrived; returns their album IDs."""
    seen, loop = [], QEventLoop()

    def on_update(album_id):
        seen.append(album_id)
        if len(seen) >= count:
            loop.quit()

    service.updated.connect(on_update)
    QTimer.singleShot(10_000, loop.quit)
    loop.exec()
    service.updated.disconnect(on_update)
    assert len(seen) == count
    return seen


def test_describes_calculating_then_the_estimate(db, service):
    _fill(db, 1, 30, _votes(30, 600, 0.7))
    assert service.describe(1, 30, 600, "glicko2") == ("Reliability: calculating...", "", "")
    _wait(service)
    reliability, votes, consistency = service.describe(1, 30, 600, "glicko2")
    expected = estimate(*_votes(30, 600, 0.7), 30)
    assert reliability == f"Reliability: {expected.reliability:.1f}%"
    assert votes.startswith("Votes to ")
    agreed, repeats = db.get_vote_consistency(1)
    assert consistency == f"Same choice on repeated pairs: {100 * agreed / repeats:.0f}% of {repeats}"


def test_albums_without_votes_or_items_need_no_estimate(service):
    assert service.describe(1, 10, 0, "elo")[0] == "Reliability: 50.0%"
    assert service.describe(1, 1, 0, "elo")[1] == "Add media to calculate reliability"
    assert service._worker is None


def test_refreshes_only_after_enough_new_votes_unless_exact(db, service):
    _fill(db, 1, 10, _votes(10, 40, 1.0))
    service.get(1, 10, 40)
    _wait(service)
    service.get(1, 10, 49)
    assert service._worker is None
    service.get(1, 10, 39)  # votes were deleted
    assert service._worker is not None
    _wait(service)
    service.get(1, 10, 40, exact=True)
    assert service._worker is not None
    _wait(service)


def test_switching_albums_while_busy_estimates_the_latest_one(db, service):
    other = db.create_album("other", "elo")
    _fill(db, 1, 30, _votes(30, 600, 1.0))
    _fill(db, other, 10, _votes(10, 50, 1.0))
    service.get(1, 30, 600)
    service.get(other, 10, 50)
    assert _wait(service, 2) == [1, other]


def test_result_of_an_invalidated_run_is_dropped(db, service):
    _fill(db, 1, 30, _votes(30, 600, 1.0))
    service.get(1, 30, 600)
    service.invalidate()
    service.get(1, 30, 600)
    assert service._next is not None
    _wait(service)
    assert service.get(1, 30, 600)[0] is not None


def test_shutdown_stops_a_running_estimate(db, service):
    _fill(db, 1, 30, _votes(30, 600, 1.0))
    service.get(1, 30, 600)
    service.shutdown()
    assert service._worker.isFinished()


def test_failure_is_reported_instead_of_a_vote_count_figure(service):
    service.db_path = "/nonexistent/dir/x.db"
    service.get(1, 5, 5)
    _wait(service)
    assert service.describe(1, 5, 5, "elo")[0] == "Reliability: unavailable"
