import importlib.util
import sys
import types
from pathlib import Path

import pytest

# run-dynamic importa GramAddict solo per il bootstrap dell'ambiente: qui non
# serve, e cosi' il test gira anche senza le dipendenze del bot.
try:
    import GramAddict  # noqa: F401
except ImportError:
    sys.modules["GramAddict"] = types.ModuleType("GramAddict")

_PATH = Path(__file__).resolve().parent.parent / "run-dynamic.py"
_spec = importlib.util.spec_from_file_location("run_dynamic", _PATH)
rd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rd)


@pytest.fixture
def adb_finto(monkeypatch):
    """5556 ancora in boot (missing), 5554 acceso e pronto con l'altro account."""
    monkeypatch.setattr(rd, "_adb_device_state", lambda serial: "missing")
    monkeypatch.setattr(rd, "_ready_serials", lambda: ["emulator-5554"])
    monkeypatch.setattr(rd.time, "sleep", lambda s: None)


def test_avd_appena_avviato_non_ripiega_sull_emulatore_dell_altro_account(adb_finto):
    # Con --avd il serial e' legato da -port: l'emulatore sta ancora facendo
    # il boot, e 5554 e' quello di rb.coach. Prenderlo vorrebbe dire far
    # lavorare il bot di un account sull'Instagram dell'altro.
    assert rd.wait_for_adb_device("emulator-5556", timeout_s=0.05, adotta_altri=False) is None


def test_senza_avd_adotta_l_unico_emulatore_pronto(adb_finto):
    # Comportamento di prima, invariato: emulatore acceso a mano su altra porta.
    assert rd.wait_for_adb_device("emulator-5556", timeout_s=0.05) == "emulator-5554"


class _Esito:
    def __init__(self, returncode):
        self.returncode = returncode


@pytest.fixture
def lancio_finto(monkeypatch):
    """Esiti del bot in sequenza; ogni giro 'dura' durata_s secondi."""
    stato = {"esiti": [], "durata_s": 3600, "orologio": 0.0, "riavvii": 0, "pause": []}

    def run(cmd, check=False, env=None):
        stato["orologio"] += stato["durata_s"]
        return _Esito(stato["esiti"].pop(0))

    def riavvia(avd, serial, timeout_s):
        stato["riavvii"] += 1
        return True

    monkeypatch.setattr(rd.subprocess, "run", run)
    monkeypatch.setattr(rd, "_riavvia_emulatore", riavvia)
    monkeypatch.setattr(rd.time, "monotonic", lambda: stato["orologio"])
    monkeypatch.setattr(rd.time, "sleep", lambda s: stato["pause"].append(s))
    return stato


def test_servizio_morto_riavvia_emulatore_e_riparte(lancio_finto):
    # 01/12: uiautomator non riparte, il bot esce con 2 e da PyCharm nessuno
    # lo rilanciava piu'. Ora si riavvia l'emulatore e si riparte da soli.
    lancio_finto["esiti"] = [2, 0]
    assert rd.esegui_bot(["run.py"], {}, "emulator-5556", "robertobuo", 300) == 0
    assert lancio_finto["riavvii"] == 1


def test_altro_errore_riparte_dopo_una_pausa_senza_toccare_l_emulatore(lancio_finto):
    lancio_finto["esiti"] = [1, 0]
    assert rd.esegui_bot(["run.py"], {}, "emulator-5556", "robertobuo", 300) == 0
    assert lancio_finto["riavvii"] == 0
    assert lancio_finto["pause"] == [rd.PAUSA_DOPO_ERRORE_S]


def test_errori_a_raffica_si_arrende(lancio_finto):
    # Se il bot muore subito ogni volta (Instagram bloccato, config rotta)
    # insistere peggiora: dopo MAX_ERRORI_RAPIDI esce col codice del bot.
    lancio_finto["durata_s"] = 60
    lancio_finto["esiti"] = [1] * 10
    assert rd.esegui_bot(["run.py"], {}, "emulator-5556", "robertobuo", 300) == 1
    assert len(lancio_finto["pause"]) == rd.MAX_ERRORI_RAPIDI - 1


def test_senza_avd_non_riavvia_l_emulatore(lancio_finto):
    # Senza --avd non sappiamo quale AVD accendere: si riparte e basta.
    lancio_finto["esiti"] = [2, 0]
    assert rd.esegui_bot(["run.py"], {}, "emulator-5556", None, 300) == 0
    assert lancio_finto["riavvii"] == 0


def test_pulizia_tmp_adb_cancella_solo_i_file_vecchi(tmp_path, monkeypatch):
    # L'emulatore scrive l'output di ogni comando adb in tmpAdbCmds e non lo
    # cancella mai: al 14/12 erano 92 GB e il disco aveva 7 GB liberi.
    # L'AVD 'rbcoach' vive in Pixel_4.avd: il percorso va letto dal .ini.
    import os
    cartella = tmp_path / "Pixel_4.avd"
    tmp = cartella / "tmpAdbCmds"
    tmp.mkdir(parents=True)
    (tmp_path / "rbcoach.ini").write_text(f"path={cartella}\n", encoding="utf-8")
    vecchio, nuovo = tmp / "adbcommand-vecchio", tmp / "adbcommand-nuovo"
    vecchio.write_text("x")
    nuovo.write_text("x")
    due_ore_fa = rd.time.time() - 7200
    os.utime(vecchio, (due_ore_fa, due_ore_fa))
    monkeypatch.setenv("ANDROID_AVD_HOME", str(tmp_path))

    assert rd.pulisci_tmp_adb("rbcoach") == 1
    assert not vecchio.exists()
    assert nuovo.exists()


def test_pulizia_tmp_adb_avd_sconosciuto_non_fa_niente(tmp_path, monkeypatch):
    monkeypatch.setenv("ANDROID_AVD_HOME", str(tmp_path))
    assert rd.pulisci_tmp_adb("inesistente") == 0


def test_unfollow_passa_dal_riavvio_senza_toccare_gli_orari(tmp_path, monkeypatch):
    # 15/12: l'unfollow partiva da run.py diretto, quindi se cadeva restava
    # fermo. Passando da run-dynamic con --orari-del-config prende il riavvio
    # automatico, e il config (senza working-hours: lavora tutto il giorno,
    # due sessioni distanziate da repeat) non viene riscritto.
    config = tmp_path / "config-unfollow.yml"
    testo = "username: rb.coach\ndevice: emulator-5554\nrepeat: 240-360\ntotal-sessions: 2\n"
    config.write_text(testo, encoding="utf-8")
    lanci = []
    monkeypatch.setattr(rd, "prendi_device", lambda *a, **k: None)
    monkeypatch.setattr(rd, "_adb_device_state", lambda serial: "device")
    monkeypatch.setattr(rd, "wait_for_adb_device", lambda serial, **k: serial)
    monkeypatch.setattr(rd, "_avvia_pulizia_tmp_adb", lambda avd: None)
    monkeypatch.setattr(rd, "esegui_bot", lambda cmd, env, serial, avd, t: lanci.append((cmd[-1], serial, avd)) or 0)
    monkeypatch.setattr(sys, "argv", ["run-dynamic.py", "--config", str(config),
                                      "--orari-del-config", "--avd", "rbcoach"])
    with pytest.raises(SystemExit) as uscita:
        rd.main()
    assert uscita.value.code == 0
    assert lanci == [(str(config), "emulator-5554", "rbcoach")]
    assert config.read_text(encoding="utf-8") == testo
