"""Il bot commenta leggendo la caption intera, non la sola anteprima.

IG mostra solo l'inizio della caption, con "… more" in coda. Con l'anteprima
il modello rispondeva all'attacco del post e non al suo senso: sotto un post
che smonta un mito confermava il mito. Toccando la fine della caption IG la
apre sul posto (provato sull'emulatore il 20/12: da 104 a 709 caratteri).
"""
import pytest

from GramAddict.core.ai_comment import caption_is_cut
from GramAddict.core.device_facade import Location
from GramAddict.core.interaction import _espandi_caption

CORTA = "paolozottatrainer La PERFORMANCE, per molti è una questione di numeri, risultati e obiettivi raggi… more"
INTERA = (
    "paolozottatrainer La PERFORMANCE, per molti è una questione di numeri, risultati e obiettivi raggiunti.\n"
    "Per me è anche la capacità di adattarsi, imparare, cambiare direzione e continuare a evolvere."
)


@pytest.fixture(autouse=True)
def _resource_ids(monkeypatch):
    # a bot avviato lo imposta load_config
    from GramAddict.core import interaction
    from GramAddict.core.resources import ResourceID

    monkeypatch.setattr(
        interaction, "ResourceID", ResourceID("com.instagram.android"), raising=False
    )


class _Vista:
    def __init__(self, testo, device=None, dopo_il_tocco=None):
        self.testo = testo
        self.device = device
        self.dopo_il_tocco = dopo_il_tocco
        self.tocchi = []

    def exists(self):
        return self.testo is not None

    def get_text(self, error=True):
        return self.testo

    def click(self, mode=None, **k):
        self.tocchi.append(mode)
        self.device.schermo = self.dopo_il_tocco


class _Device:
    def __init__(self):
        self.schermo = None  # testo della caption a schermo, None se non c'e'
        self.indietro = 0

    def find(self, resourceId=None, **k):
        return _Vista(self.schermo)

    def back(self):
        self.indietro += 1


def test_riconosce_la_caption_tagliata():
    assert caption_is_cut(CORTA)
    assert caption_is_cut("Allenamento di oggi … altro")
    assert caption_is_cut("Allenamento di oggi... leggi tutto")
    assert not caption_is_cut("Allenamento di oggi 💪")
    assert not caption_is_cut("")


def test_la_caption_intera_non_si_tocca():
    dev = _Device()
    vista = _Vista("Allenamento di oggi 💪", dev)
    assert _espandi_caption(dev, vista, vista.testo) == "Allenamento di oggi 💪"
    assert vista.tocchi == []


def test_tocca_la_fine_della_caption_tagliata_e_la_rilegge():
    dev = _Device()
    vista = _Vista(CORTA, dev, dopo_il_tocco=INTERA)
    assert _espandi_caption(dev, vista, CORTA) == INTERA
    assert vista.tocchi == [Location.BOTTOMRIGHT]
    assert dev.indietro == 0


def test_se_il_tocco_porta_altrove_torna_indietro_e_tiene_l_anteprima():
    # un hashtag o una menzione sotto il dito aprono un'altra pagina
    dev = _Device()
    vista = _Vista(CORTA, dev, dopo_il_tocco=None)
    assert _espandi_caption(dev, vista, CORTA) == CORTA
    assert dev.indietro == 1


def test_se_il_testo_non_si_allunga_tiene_l_anteprima():
    dev = _Device()
    vista = _Vista(CORTA, dev, dopo_il_tocco=CORTA)
    assert _espandi_caption(dev, vista, CORTA) == CORTA
    assert dev.indietro == 0


def test_si_decide_sull_anteprima_e_si_commenta_sulla_caption_intera():
    # In coda i coach mettono "link in bio" o "scrivi nei commenti": sulla
    # caption intera i filtri pubblicita' e quiz scartavano quasi tutto.
    from GramAddict.core.ai_comment import caption_skip_reason
    from GramAddict.core.interaction import _caption_per_commento

    corta = "coach_x Tre esercizi per la mobilita dell'anca da fare ogni mattina… more"
    intera = (
        "coach_x Tre esercizi per la mobilita dell'anca da fare ogni mattina, "
        "bastano dieci minuti.\nScrivi nei commenti cosa ne pensi! Link in bio"
    )
    dev = _Device()
    vista = _Vista(corta, dev, dopo_il_tocco=intera)
    anteprima, completa = _caption_per_commento(dev, vista, "coach_x")
    assert anteprima == "Tre esercizi per la mobilita dell'anca da fare ogni…"
    assert completa.startswith("Tre esercizi") and completa.endswith("Link in bio")
    assert caption_skip_reason(anteprima, 3) is None
    assert caption_skip_reason(completa, 3) is not None  # per questo si guarda l'anteprima


def test_lo_sconto_in_inglese_in_fondo_alla_caption_si_vede():
    from GramAddict.core.interaction import _motivo_per_non_commentare

    anteprima = "Training is going really well lately and I think the biggest part…"
    intera = "Training is going really well lately. My Fundamentals Program is 50% off this week"
    assert _motivo_per_non_commentare(anteprima, intera, 3, True)
    assert _motivo_per_non_commentare(anteprima, "Training is going really well lately", 3, True) is None
    # 23/12, rb.coach: "Il codice JEN10 richiama subito l'energia del brand"
    for coda in ("In partnership with clothing", "Cod. JEN10", "#ad #exceedyourself", "#adv"):
        assert _motivo_per_non_commentare("Work on yourself, your body", f"Work on yourself, your body. {coda}", 3, True), coda
    assert _motivo_per_non_commentare("Una giornata sui monti", "Una giornata sui monti con mio padre #adventure", 3, True) is None
    # 25/12, rb.coach: "Contesto il tuo invito, aspetto la puntata"
    for coda in (
        "Commenta CONTESTO e ti mando la puntata completa", "Commenta con la parola “BANANA” qui sotto e riceverai",
        "scrivi “INFO” nei commenti", "Comment COMMUNITY and I’ll DM you", "COMMENTA GUIDA E TI MANDO IL PDF",
    ):
        assert _motivo_per_non_commentare("Tre esercizi per l'anca", f"Tre esercizi per l'anca. {coda}", 3, True), coda
    for coda in ("Commenta qui sotto cosa ne pensi", "Dimmelo nei commenti", "COMMENTA E DIMMI LA TUA"):
        assert _motivo_per_non_commentare("Tre esercizi per l'anca", f"Tre esercizi per l'anca. {coda}", 3, True) is None, coda
    # la coda italiana dei coach resta commentabile
    assert _motivo_per_non_commentare("Tre esercizi per l'anca", "Tre esercizi per l'anca. Link in bio", 3, True) is None


def test_un_commento_che_parla_di_sconti_non_esce():
    from GramAddict.core.interaction import _ripulisci_commento

    for c in (
        "Il codice sconto 10% è un incentivo utile.",
        "Il codice JEN10 richiama subito l'energia del brand.",
        "The 50% discount on the Fundamentals Program is a solid hook for new lifters.",
    ):
        assert _ripulisci_commento(c) == "", c
    buono = "Il circuito a 360° mette alla prova ogni fibra."
    assert _ripulisci_commento(buono) == buono


def test_un_commento_volgare_non_esce():
    from GramAddict.core.interaction import _ripulisci_commento

    for c in ("Circuito handstandocazz richiede vero controllo del core.", "Che stronzata di esercizio"):
        assert _ripulisci_commento(c) == "", c
    for c in ("Ragazze, che energia nel circuito.", "La puttanesca col tonno regge bene i macro."):
        assert _ripulisci_commento(c) == c
