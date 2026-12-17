from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from GramAddict.core import bot_flow


class Riprovato(BaseException):
    """BaseException: il setup inghiotte le Exception e riprova."""


@pytest.fixture
def avvio(monkeypatch):
    """start_bot con tutto finto: resta vero solo il ciclo di avvio."""
    for nome in (
        "Config", "configure_logger", "config_examples", "check_if_updated",
        "PersistentList", "load_filter", "load_interaction", "load_utils",
        "load_views", "check_adb_connection", "create_device", "set_time_delta",
        "SessionState", "pre_post_script", "assicura_atx_agent",
        "get_device_info", "check_screen_timeout", "head_up_notifications",
        "UniversalActions", "ProfileView", "AccountView", "TabBarView",
        "check_if_english", "save_crash", "sleep", "open_instagram",
        "print_telegram_reports", "print_full_report", "ask_for_a_donation",
        "_ensure_ig_foreground", "_scarta_sessione_incompiuta",
    ):
        monkeypatch.setattr(bot_flow, nome, MagicMock())
    monkeypatch.setattr(bot_flow, "get_instagram_version", lambda: "300.0.0")
    bot_flow.Config.return_value.args.total_sessions = -1
    bot_flow.Config.return_value.enabled = ["blogger"]
    bot_flow.SessionState.inside_working_hours.return_value = (True, timedelta(0))
    bot_flow.create_device.return_value.is_screen_locked.return_value = False
    return bot_flow


def test_profilo_non_aperto_riprova_invece_di_chiudere(avvio):
    # 17/12 17:36: rb.coach rimasto sulla Home, il bot e' uscito con 0 e
    # run-dynamic l'ha presa per una fine regolare: fermo per tre ore.
    avvio.AccountView.return_value.changeToUsername.side_effect = [False, Riprovato]
    with pytest.raises(Riprovato):
        avvio.start_bot(config="x")


def test_profilo_mai_aperto_esce_con_2(avvio, monkeypatch):
    avvio.AccountView.return_value.changeToUsername.return_value = False
    monkeypatch.setattr(bot_flow, "stop_bot", MagicMock(side_effect=SystemExit(2)))
    with pytest.raises(SystemExit) as uscita:
        avvio.start_bot(config="x")
    assert uscita.value.code == 2


def test_instagram_che_non_si_apre_esce_con_2(avvio):
    avvio.open_instagram.return_value = False
    with pytest.raises(SystemExit) as uscita:
        avvio.start_bot(config="x")
    assert uscita.value.code == 2


def _sessione_vista(avvio):
    """La prima SessionState creata ferma il ciclo e ricorda cosa ha visto."""
    visto = {}

    def sessione(configs):
        visto.update(args=configs.args, job=list(configs.enabled))
        raise Riprovato

    avvio.SessionState.side_effect = sessione
    return visto


@pytest.fixture
def serale(avvio, monkeypatch):
    principali = avvio.Config.return_value.args
    principali.working_hours = ["08.06-09.23"]
    principali.unfollow_hours = ["21.56-22.51"]
    principali.unfollow_config = "accounts/x/config-unfollow.yml"
    args_unfollow = MagicMock()
    monkeypatch.setattr(
        bot_flow, "_args_unfollow",
        MagicMock(return_value=(args_unfollow, ["unfollow-non-followers"])),
    )
    return principali, args_unfollow


def test_finestra_serale_lavora_con_la_config_di_unfollow(avvio, serale):
    principali, args_unfollow = serale
    avvio.SessionState.seconds_to_window_end.return_value = 600
    visto = _sessione_vista(avvio)
    with pytest.raises(Riprovato):
        avvio.start_bot(config="x")
    assert visto == {"args": args_unfollow, "job": ["unfollow-non-followers"]}
    # la finestra serale si aggiunge alle altre, cosi' il bot la aspetta
    assert principali.working_hours == ["08.06-09.23", "21.56-22.51"]


def test_le_altre_finestre_restano_quelle_di_sempre(avvio, serale):
    principali, _ = serale
    avvio.SessionState.seconds_to_window_end.return_value = None
    visto = _sessione_vista(avvio)
    with pytest.raises(Riprovato):
        avvio.start_bot(config="x")
    assert visto == {"args": principali, "job": ["blogger"]}


def test_args_unfollow_prende_job_e_limiti_ma_non_gli_orari(tmp_path):
    import configargparse
    from types import SimpleNamespace

    parser = configargparse.ArgumentParser()
    parser.add_argument("--config", is_config_file=True)
    for arg in ("--unfollow-non-followers", "--blogger", "--repeat",
                "--total-sessions", "--time-delta", "--unfollow-delay"):
        parser.add_argument(arg)
    parser.add_argument("--working-hours", nargs="+")
    config = tmp_path / "config-unfollow.yml"
    config.write_text(
        "unfollow-non-followers: 20-26\nunfollow-delay: 2\n"
        "repeat: 240-360\ntotal-sessions: 2\n",
        encoding="utf-8",
    )
    principali = SimpleNamespace(
        unfollow_config=str(config), working_hours=["08.06-09.23", "21.56-22.51"],
        time_delta="0-0", repeat="1-5", total_sessions="-1",
    )
    configs = SimpleNamespace(
        args=principali, parser=parser,
        actions={"unfollow-non-followers": 1, "blogger": 1},
    )
    args, job = bot_flow._args_unfollow(configs)
    assert job == ["unfollow-non-followers"]
    assert (args.unfollow_non_followers, args.unfollow_delay) == ("20-26", "2")
    # gli orari restano quelli della config principale: con repeat 240-360
    # la sessione successiva cadrebbe di notte
    assert (args.repeat, args.total_sessions) == ("1-5", "-1")
    assert args.working_hours is principali.working_hours
    # al caricamento set_time_delta non e' ancora passato: niente crash
    assert args.time_delta_session is None
