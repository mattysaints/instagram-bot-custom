from datetime import datetime, timedelta
from types import SimpleNamespace

from GramAddict.plugins.interact_blogger import _bloggers_liberi

ORA = datetime.now()


class Storico:
    def __init__(self, visite, tolti=()):
        self.visite, self.tolti = visite, set(tolti)

    def was_unfollowed_before(self, nome):
        return nome in self.tolti

    def check_user_was_interacted(self, nome):
        quando = self.visite.get(nome)
        return quando is not None, quando

    def can_be_reinteract(self, quando, ore):
        return ORA - quando > timedelta(hours=ore)


ARGS = SimpleNamespace(blogger_reinteract_after="48", can_reinteract_after="168")


def test_tiene_solo_i_blogger_fuori_dalla_finestra():
    # 17/12 alle 16:05: Roberto ha estratto 8 blogger su 41, tutti visitati
    # nelle 48 ore prima, e non ha commentato nessuno.
    storico = Storico({
        "cbum": ORA - timedelta(hours=21),
        "jaycutler": ORA - timedelta(hours=45),
        "flex_lewis": ORA - timedelta(hours=60),
    })
    liberi = _bloggers_liberi(["cbum", "jaycutler", "flex_lewis", "jeffnippard"], storico, ARGS)
    assert liberi == ["flex_lewis", "jeffnippard"]


def test_se_sono_tutti_bloccati_lascia_la_lista_com_e():
    storico = Storico({"cbum": ORA - timedelta(hours=1), "jaycutler": ORA})
    assert _bloggers_liberi(["cbum", "jaycutler"], storico, ARGS) == ["cbum", "jaycutler"]


def test_chi_e_stato_tolto_dai_seguiti_non_e_libero():
    # 19/12: desire_cal, tolta dall'unfollow, veniva ripescata a ogni
    # sessione e saltata subito dal job, al posto di un blogger buono.
    storico = Storico({"desire_cal": ORA - timedelta(days=30)}, tolti={"desire_cal"})
    assert _bloggers_liberi(["desire_cal", "jeffnippard"], storico, ARGS) == ["jeffnippard"]


def test_ricerca_a_vuoto_conta_per_la_quarantena(monkeypatch):
    # 19/12: enzorusso_pt e altri non si trovano in ricerca, ma il job blogger
    # non lo registrava: restavano "liberi" e tornavano a ogni sessione.
    from unittest.mock import MagicMock
    from GramAddict.core import handle_sources

    monkeypatch.setattr(handle_sources, "nav_to_blogger", lambda *a: (False, None))
    monkeypatch.setattr(handle_sources, "last_nav_failure", lambda: None)
    storage = MagicMock()
    storage.is_user_in_blacklist.return_value = False
    storage.check_user_was_interacted.return_value = (False, None)
    handle_sources.handle_blogger(
        MagicMock(), None, SimpleNamespace(my_username="me"), "enzorusso_pt",
        "blogger", storage, None, None, None, None,
    )
    storage.source_stats.register_nav_failure.assert_called_once_with("blogger", "enzorusso_pt")
