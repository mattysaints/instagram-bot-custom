from datetime import datetime, timedelta
from types import SimpleNamespace

from GramAddict.plugins.interact_blogger import _bloggers_liberi

ORA = datetime.now()


class Storico:
    def __init__(self, visite):
        self.visite = visite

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
