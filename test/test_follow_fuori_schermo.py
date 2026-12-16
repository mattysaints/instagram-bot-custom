import pytest

from GramAddict.core import interaction

FOLLOW = {"text": "Follow", "clickable": True, "resource_id": "", "bounds": {"left": 0, "top": 0, "right": 1, "bottom": 1}}


class Dispositivo:
    def __init__(self, schermate):
        self.schermate = list(schermate)

    def nodes_from_dump(self):
        return self.schermate.pop(0) if len(self.schermate) > 1 else self.schermate[0]


class Azioni:
    def __init__(self):
        self.swipe = 0

    def _swipe_points(self, **kwargs):
        self.swipe += 1


@pytest.fixture(autouse=True)
def senza_attese(monkeypatch):
    monkeypatch.setattr(interaction, "sleep", lambda s: None)


def test_dopo_il_like_risale_e_trova_il_bottone_follow():
    # Il 16/12 su franchinotraining: like riuscito, profilo rimasto a meta',
    # bottone Follow fuori schermo e follow perso.
    azioni = Azioni()
    nodo, stato = interaction._cerca_follow_risalendo(Dispositivo([[], [FOLLOW]]), azioni)
    assert (nodo, stato) == (FOLLOW, "follow")
    assert azioni.swipe == 1


def test_bottone_gia_a_schermo_non_scrolla():
    azioni = Azioni()
    assert interaction._cerca_follow_risalendo(Dispositivo([[FOLLOW]]), azioni)[1] == "follow"
    assert azioni.swipe == 0


def test_senza_bottone_si_arrende_dopo_due_risalite():
    azioni = Azioni()
    assert interaction._cerca_follow_risalendo(Dispositivo([[]]), azioni) == (None, None)
    assert azioni.swipe == 2
