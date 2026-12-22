from datetime import timedelta
from types import SimpleNamespace

import pytest

from GramAddict.core import utils


def _powershell_risponde(monkeypatch, testo):
    chiamate = []

    def finto_run(cmd, **kwargs):
        chiamate.append(cmd)
        return SimpleNamespace(stdout=testo, returncode=0)

    monkeypatch.setattr(utils.os, "name", "nt")
    monkeypatch.setattr(utils.subprocess, "run", finto_run)
    return chiamate


@pytest.mark.parametrize(
    "uscita, atteso",
    [
        # 16/12: l'emulatore di Roberto, acceso da 38 ore, era a 5,2 GB con
        # 2 GB di RAM Android, quasi tutti finiti su disco.
        ("5196 2280", True),
        ("5196 60", False),  # appena riavviato: non si riavvia di nuovo
        ("4424 2600", True),  # rb.coach, stesso giorno
        ("3343 2280", False),  # a regime, appena sopra la partenza
        ("", False),  # emulatore non trovato: non si tocca niente
        ("errore", False),
    ],
)
def test_riavvio_solo_se_l_emulatore_e_gonfio_da_tempo(monkeypatch, uscita, atteso):
    chiamate = _powershell_risponde(monkeypatch, uscita)
    assert utils.emulatore_da_rinfrescare("emulator-5556") is atteso
    assert "5556" in " ".join(chiamate[0])


def test_fuori_da_windows_o_senza_emulatore_non_misura(monkeypatch):
    chiamate = _powershell_risponde(monkeypatch, "9999 9999")
    assert utils.emulatore_da_rinfrescare("192.168.1.5:5555") is False
    monkeypatch.setattr(utils.os, "name", "posix")
    assert utils.emulatore_da_rinfrescare("emulator-5556") is False
    assert chiamate == []


@pytest.mark.parametrize("gonfio, minuti, riaccende", [(True, 100, True), (True, 5, False), (False, 100, False)])
def test_si_riaccende_all_inizio_della_pausa_e_non_prima_di_lavorare(monkeypatch, gonfio, minuti, riaccende):
    # Dopo la riaccensione Android resta intasato per piu' di 7 minuti: si fa
    # quando c'e' davanti una pausa lunga, mai a ridosso della sessione.
    dormite = []
    monkeypatch.setattr(utils, "args", SimpleNamespace(kill_atx_agent=False), raising=False)
    monkeypatch.setattr(utils, "sleep", dormite.append)
    monkeypatch.setattr(utils, "emulatore_da_rinfrescare", lambda serial: gonfio and serial == "emulator-5554")
    device = SimpleNamespace(device_id="emulator-5554")
    aspetta = lambda: utils.wait_for_next_session(timedelta(minutes=minuti), None, [], device)
    if riaccende:
        with pytest.raises(SystemExit) as uscita:
            aspetta()
        assert uscita.value.code == 2 and dormite == []
    else:
        aspetta()
        assert dormite == [minuti * 60]


@pytest.mark.parametrize("acceso_da_tempo", [True, False])
def test_nella_pausa_notturna_si_riaccende_due_ore_prima_di_lavorare(monkeypatch, acceso_da_tempo):
    # 22/12: a 3961 MB, sotto il limite, l'emulatore era gia' lento il doppio.
    dormite = []
    monkeypatch.setattr(utils, "args", SimpleNamespace(kill_atx_agent=False), raising=False)
    monkeypatch.setattr(utils, "sleep", dormite.append)
    _powershell_risponde(monkeypatch, "3500 600" if acceso_da_tempo else "3500 60")
    device = SimpleNamespace(device_id="emulator-5556")
    aspetta = lambda: utils.wait_for_next_session(timedelta(hours=9), None, [], device)
    if acceso_da_tempo:
        with pytest.raises(SystemExit) as uscita:
            aspetta()
        assert uscita.value.code == 2 and dormite == [7 * 3600]
    else:
        aspetta()
        assert dormite == [7 * 3600, 2 * 3600]


def test_senza_blogger_liberi_non_si_apre_nessuno():
    assert list(utils.sample_sources([], "6-8", job_name="blogger")) == []
