from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from GramAddict.core import handle_sources

ID_NOME = "com.instagram.android:id/follow_list_username"


class Arrivato(Exception):
    """Il giro e' arrivato ad aprire il profilo."""


class Riga:
    def __init__(self, schermo):
        self.schermo = schermo

    def get_height(self):
        return 120

    def child(self, **kwargs):
        return self

    def exists(self, *args):
        return self.schermo.nome is not None

    def get_text(self, error=True):
        return self.schermo.nome

    def click_retry(self):
        raise Arrivato(self.schermo.nome)


class Schermo:
    """Lista follower le cui righe prendono il nome dopo `letture` dump."""

    device_id = "emulator-5556"

    def __init__(self, letture):
        self.letture = letture
        self.dump = 0
        self.nome = None

    def find(self, **kwargs):
        if "resourceIdMatches" in kwargs:
            return [Riga(self)]
        return MagicMock()

    def nodes_from_dump(self):
        self.dump += 1
        if self.letture is not None and self.dump >= self.letture:
            self.nome = "mario_rossi"
        return [{"resource_id": ID_NOME, "text": self.nome or ""}]


def _scorri(monkeypatch, schermo):
    orologio = SimpleNamespace(t=0.0)
    monkeypatch.setattr(handle_sources, "monotonic", lambda: orologio.t)
    monkeypatch.setattr(
        handle_sources, "sleep", lambda s: setattr(orologio, "t", orologio.t + s), raising=False
    )
    monkeypatch.setattr(handle_sources, "inspect_current_view", lambda righe: (120, 1))
    monkeypatch.setattr(handle_sources, "_resume_enabled", lambda args: False)
    monkeypatch.setattr(handle_sources, "_get_scroll_skip_start", lambda *a: 0)
    monkeypatch.setattr(handle_sources, "_hot_zone_params", lambda args: (0, 0, 0))
    storage = MagicMock()
    storage.is_user_in_blacklist.return_value = False
    storage.check_user_was_interacted.return_value = (False, None)
    job = SimpleNamespace(
        args=MagicMock(),
        ResourceID=SimpleNamespace(
            FOLLOW_LIST_CONTAINER="c", ROW_SEARCH_EDIT_TEXT="s", LIST="l",
            USER_LIST_CONTAINER="u", FOLLOW_LIST_USERNAME=ID_NOME,
            ROW_LOAD_MORE_BUTTON="m",
        ),
    )
    handle_sources.iterate_over_followers(
        job, schermo, None, None, storage, None, False, MagicMock(), MagicMock(),
        "blogger-followers", "dilorenzoifbbpro", target_followers_count=55_900,
    )


def test_aspetta_i_nomi_invece_di_abbandonare_la_sorgente(monkeypatch):
    # 17/12: @dr.massimo.spattini (132k follower) e @dilorenzoifbbpro (55,9k)
    # lasciati dopo 2-3 minuti di scorrimento senza guardare un profilo.
    with pytest.raises(Arrivato, match="mario_rossi"):
        _scorri(monkeypatch, Schermo(letture=3))


def test_se_i_nomi_non_arrivano_lascia_la_sorgente(monkeypatch):
    schermo = Schermo(letture=None)
    _scorri(monkeypatch, schermo)
    assert 0 < schermo.dump < 60
