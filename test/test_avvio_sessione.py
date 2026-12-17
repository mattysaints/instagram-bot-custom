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
