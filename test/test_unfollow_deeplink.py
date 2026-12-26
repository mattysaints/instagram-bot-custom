"""Unfollow via deep-link: casi visti sui log e sugli emulatori il 15/12."""
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from GramAddict.core import views
from GramAddict.core.storage import FollowingStatus
from GramAddict.plugins import action_unfollow_followers as mod
from GramAddict.plugins.action_unfollow_followers import (
    ActionUnfollowFollowers,
    UnfollowRestriction,
)


class _Vista:
    def __init__(self, device, testo):
        self.device, self.testo = device, testo

    def exists(self, *a, **k):
        return self.testo is not None

    def click(self, *a, **k):
        self.device.click(self.testo)


class _Schermo:
    """Device finto: una lista di testi a schermo, cercati con textMatches."""

    def __init__(self, testi, dopo_click=None):
        self.testi, self.dopo_click, self.cliccati = testi, dopo_click or {}, []

    def find(self, textMatches=None, **k):
        trovato = None
        if textMatches:
            trovato = next((t for t in self.testi if re.search(textMatches, t)), None)
        return _Vista(self, trovato)

    def click(self, testo):
        self.cliccati.append(testo)
        self.testi = self.dopo_click.get(testo, self.testi)


@pytest.fixture
def plugin(monkeypatch):
    p = ActionUnfollowFollowers.__new__(ActionUnfollowFollowers)
    p.ResourceID = mod.resources("com.instagram.android")
    p.args = SimpleNamespace(unfollow_delay="2")
    p.session_state = SimpleNamespace(id="s")
    p.aperto = "anna"
    monkeypatch.setattr(p, "_open_profile_via_deeplink", lambda d, u: True)
    # globale di views.py, che il bot imposta all'avvio in load_config
    monkeypatch.setattr(views, "ResourceID", p.ResourceID, raising=False)
    monkeypatch.setattr(mod.ProfileView, "getUsername", lambda self: p.aperto)
    monkeypatch.setattr(mod, "random_sleep", lambda *a, **k: None)
    monkeypatch.setattr(mod, "save_crash", lambda d: None)
    monkeypatch.setattr(mod, "get_throttler",
                        lambda: SimpleNamespace(wait_if_needed=lambda a: None))
    monkeypatch.setattr(mod.UniversalActions, "detect_block", lambda d: None)
    return p


def apri(p, device):
    return p._open_and_unfollow_one(
        device, "anna", None,
        UnfollowRestriction.FOLLOWED_BY_SCRIPT_NON_FOLLOWERS, "rb.coach", "job")


@pytest.mark.parametrize("dopo_click", [
    {"Requested": ["Follow"]},                                   # ritirata al primo tocco
    {"Requested": ["Unfollow", "Cancel"], "Unfollow": ["Follow"]},  # con conferma
])
def test_richiesta_in_attesa_viene_ritirata(plugin, monkeypatch, dopo_click):
    # Profilo privato che non ha mai accettato: la sua lista non si puo'
    # aprire, quindi prima veniva saltato a ogni giro (8 su 46 in una sessione).
    monkeypatch.setattr(plugin, "_profile_follows_me",
                        lambda *a: pytest.fail("la lista di un privato non si apre"))
    device = _Schermo(["Requested", "This Account is Private"], dopo_click)
    assert apri(plugin, device) == "unfollowed"
    assert device.testi == ["Follow"]


def test_profilo_sbagliato_dopo_il_controllo_non_si_tocca(plugin, monkeypatch):
    # Un "indietro" di troppo riporta sul profilo aperto prima: quello che si
    # e' letto, e il pulsante "Following" a schermo, sono di un'altra persona.
    def controllo(device, mio_nome):
        plugin.aperto = "un_altro"
        return False

    monkeypatch.setattr(plugin, "_profile_follows_me", controllo)
    device = _Schermo(["Following"])
    assert apri(plugin, device) == "error"
    assert device.cliccati == []


def test_chi_segue_e_non_ricambia_si_toglie_come_prima(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "_profile_follows_me", lambda *a: False)
    device = _Schermo(["Following"], {"Following": ["Follow"]})
    assert apri(plugin, device) == "unfollowed"


def test_utente_inesistente_riconosciuto(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "_open_profile_via_deeplink", lambda d, u: False)
    assert apri(plugin, _Schermo(["User not found"])) == "not_found"
    assert apri(plugin, _Schermo([])) == "error"


@pytest.mark.parametrize("esito, giorni, candidato", [
    ("error", 3, True), ("not_found", 3, False), ("not_found", 31, True),
    ("follows_back", 3, False), ("follows_back", 31, True),
])
def test_chi_non_esiste_o_ricambia_si_ricontrolla_dopo_un_mese(plugin, esito, giorni, candidato):
    quando = datetime.now() - timedelta(days=giorni)
    storage = SimpleNamespace(
        interacted_users={"anna": {}},
        is_user_in_whitelist=lambda u: False,
        get_following_status=lambda u: FollowingStatus.FOLLOWED,
        check_user_was_interacted=lambda u: (True, datetime(2026, 1, 1)),
        can_be_unfollowed=lambda ultimo, g: True,
        get_last_unfollow_check=lambda u: (quando, esito),
    )
    assert plugin._build_unfollow_candidates(storage, None, 5) == (["anna"] if candidato else [])


def test_a_fine_finestra_smette_di_togliere(plugin, monkeypatch):
    # La finestra serale e' l'ultima prima di mezzanotte: l'unfollow non deve
    # sforare nella notte ne' accavallarsi con l'altro profilo.
    plugin.args = SimpleNamespace(
        unfollow_delay="2", working_hours=["21.56-22.51"], time_delta_session=0
    )
    plugin.session_state = SimpleNamespace(
        id="s", check_limit=lambda **k: False, Limit=SimpleNamespace(UNFOLLOWS=1)
    )
    monkeypatch.setattr(plugin, "_build_unfollow_candidates", lambda *a: ["anna", "bob"])
    aperti = []
    monkeypatch.setattr(plugin, "_open_and_unfollow_one", lambda d, u, *a: aperti.append(u))
    monkeypatch.setattr(
        mod.SessionState, "inside_working_hours",
        staticmethod(lambda wh, delta: (False, timedelta(hours=9))),
    )
    fatti = plugin.unfollow_via_search(
        None, 5, lambda: None, None, UnfollowRestriction.FOLLOWED_BY_SCRIPT_NON_FOLLOWERS,
        "me", "unfollow-non-followers",
    )
    assert (fatti, aperti) == (0, [])


def test_a_fine_finestra_niente_ripiego_sulla_lista(plugin, monkeypatch):
    # 17/12 23:53: finestra chiusa, eppure il bot e' passato a scorrere la
    # lista dei seguiti, che l'orario non lo guarda.
    plugin.args = SimpleNamespace(
        skipped_list_limit="5", fling_when_skipped="0", unfollow_via_search="true",
        working_hours=["22.57-23.52"], time_delta_session=0,
    )
    monkeypatch.setattr(plugin, "unfollow_via_search", lambda *a: 0)
    monkeypatch.setattr(
        mod.SessionState, "inside_working_hours",
        staticmethod(lambda wh, delta: (False, timedelta(hours=9))),
    )
    aperta = []
    monkeypatch.setattr(mod.ProfileView, "navigateToFollowing", lambda self: aperta.append(1))
    plugin.unfollow(
        None, 25, lambda: None, None,
        UnfollowRestriction.FOLLOWED_BY_SCRIPT_NON_FOLLOWERS, "me", "unfollow-non-followers",
    )
    assert aperta == []
