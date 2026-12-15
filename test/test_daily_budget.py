"""Il tetto giornaliero deve reggere anche se la sessione muore a meta'."""
from types import SimpleNamespace

import pytest

from GramAddict.core.daily_budget import DailyBudget
from GramAddict.core.session_state import SessionState


@pytest.fixture
def sessione(tmp_path):
    def nuova():
        args = SimpleNamespace(
            daily_unfollows_cap="50", daily_likes_cap="130",
            total_likes_limit="130", total_follows_limit="50",
            total_unfollows_limit="26", total_comments_limit="10",
            total_pm_limit="0", total_watches_limit="0",
            total_successful_interactions_limit="100",
            total_interactions_limit="1000", total_scraped_limit="200",
            total_crashes_limit="3")
        s = SessionState(SimpleNamespace(args=args))
        s.set_limits_session()
        s.apply_daily_budget(DailyBudget(str(tmp_path)))
        return s
    return nuova


def usati(tmp_path, azione):
    return DailyBudget(str(tmp_path)).used(azione)


def test_sessione_interrotta_conta_le_azioni_gia_fatte(sessione, tmp_path):
    # 15/12: il totale si salvava solo a fine sessione. Se il bot cadeva e
    # ripartiva da solo, ripartiva anche il tetto.
    s = sessione()
    s.totalUnfollowed = 26
    s.totalLikes = 4
    s.add_interaction("sorgente", succeed=True, followed=True, scraped=False)
    s.check_limit(limit_type=SessionState.Limit.UNFOLLOWS)
    # qui il processo muore, senza arrivare alla fine della sessione
    assert (usati(tmp_path, "unfollows"), usati(tmp_path, "likes"),
            usati(tmp_path, "follows")) == (26, 4, 1)
    assert sessione().args.current_unfollow_limit == "24"


def test_fine_sessione_non_conta_due_volte(sessione, tmp_path):
    s = sessione()
    for _ in range(3):
        s.totalUnfollowed += 1
        s.check_limit(limit_type=SessionState.Limit.UNFOLLOWS)
    s.totalUnfollowed += 1
    s.salva_budget(fine_sessione=True)
    budget = DailyBudget(str(tmp_path))
    assert budget.used("unfollows") == 4
    assert budget.state["sessions_today"] == 1


def test_check_limit_senza_budget_funziona_come_prima():
    s = SessionState(SimpleNamespace(args=SimpleNamespace(
        total_likes_limit="1", total_follows_limit="1", total_unfollows_limit="1",
        total_comments_limit="1", total_pm_limit="1", total_watches_limit="1",
        total_successful_interactions_limit="1", total_interactions_limit="1",
        total_scraped_limit="1", total_crashes_limit="1")))
    s.set_limits_session()
    assert not s.check_limit(limit_type=SessionState.Limit.UNFOLLOWS)
