from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from GramAddict.core import handle_sources


class Cercato(BaseException):
    """BaseException: il giro inghiotte le Exception della ricerca."""


class Saltato(Exception):
    """Non ha cercato: passa al salto casuale."""


def _alza(errore):
    def f(*args, **kwargs):
        raise errore

    return f


@pytest.mark.parametrize("limite, atteso", [("0", Saltato), ("5", Cercato)])
def test_con_limite_zero_non_cerca_il_punto_di_ripresa(monkeypatch, limite, atteso):
    monkeypatch.setattr(
        handle_sources, "_seek_anchor_in_followers", _alza(Cercato())
    )
    monkeypatch.setattr(handle_sources, "_get_scroll_skip_start", _alza(Saltato()))
    storage = MagicMock()
    storage.explored_segments.get_anchors_fallback.return_value = ["mario_rossi"]
    job = MagicMock()
    job.args = SimpleNamespace(
        resume_from_last_position=True, resume_anchor_search_limit=limite,
        resume_cooldown_days="5",
    )
    with pytest.raises(atteso):
        handle_sources.iterate_over_followers(
            job, MagicMock(), None, None, storage, None, False, MagicMock(),
            MagicMock(), "blogger-followers", "dilorenzoifbbpro",
        )
