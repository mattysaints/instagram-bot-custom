from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from uiautomator2.exceptions import GatewayError

from GramAddict.core import decorators, utils


def test_failed_automation_stops_without_more_device_calls(monkeypatch):
    device = Mock()
    state = SimpleNamespace(my_username="rb.coach")
    sessions = MagicMock()
    sessions.__getitem__.return_value = state
    configs = SimpleNamespace()
    restart = Mock()
    monkeypatch.setattr(decorators, "restart", restart)

    @decorators.run_safely(device, "emulator-5554", sessions, state, False, configs)
    def job():
        raise GatewayError("Uiautomator started failed.")

    with pytest.raises(SystemExit) as exc:
        job()

    assert exc.value.code == 2
    sessions.persist.assert_called_once_with(directory="rb.coach")
    restart.assert_not_called()
    device.assert_not_called()
    assert not device.mock_calls


def test_other_gateway_errors_keep_existing_recovery(monkeypatch):
    state = SimpleNamespace(my_username="rb.coach")
    sessions = MagicMock()
    sessions.__getitem__.return_value = state
    restart = Mock()
    monkeypatch.setattr(decorators, "restart", restart)

    @decorators.run_safely(Mock(), "emulator-5554", sessions, state, False, SimpleNamespace())
    def job():
        raise GatewayError("temporary gateway error")

    job()
    restart.assert_called_once()
    sessions.persist.assert_not_called()


class _Servizio:
    """deviceV2 finto: risponde solo dopo `riavvii_necessari` riavvii."""

    def __init__(self, riavvii_necessari):
        self.mancano = riavvii_necessari

    @property
    def info(self):
        if self.mancano > 0:
            raise GatewayError("Uiautomator started failed.")
        return {"sdkInt": 29}


@pytest.mark.parametrize("necessari, riavvii, esito", [
    (0, 0, True),    # risponde: non si tocca
    (1, 1, True),    # bloccato: un riavvio basta
    (9, 2, False),   # non si riprende: serve riavviare l'emulatore
])
def test_servizio_riavviato_solo_se_non_risponde(monkeypatch, necessari, riavvii, esito):
    # Prima si spegneva e riaccendeva prima di OGNI sessione: 182 blocchi su
    # 737 sessioni, contro 2 su 33 degli unfollow che non lo facevano.
    servizio = _Servizio(necessari)
    fatti = []

    def riavvia(device):
        fatti.append(1)
        servizio.mancano -= 1

    monkeypatch.setattr(utils, "restart_atx_agent", riavvia)
    assert utils.assicura_atx_agent(SimpleNamespace(deviceV2=servizio)) is esito
    assert len(fatti) == riavvii
