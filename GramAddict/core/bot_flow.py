import logging
import random
import sys
from datetime import datetime, timedelta
from time import sleep

from colorama import Fore, Style

from GramAddict import __tested_ig_version__
from GramAddict.core.config import Config
from GramAddict.core.daily_budget import DailyBudget
from GramAddict.core.action_throttler import init_throttler
from GramAddict.core.device_facade import DeviceFacade, create_device, get_device_info
from GramAddict.core.fbr_refresh import maybe_refresh_fbr
from GramAddict.core.filter import Filter
from GramAddict.core.filter import load_config as load_filter
from GramAddict.core.interaction import load_config as load_interaction
from GramAddict.core.log import (
    configure_logger,
    is_log_file_updated,
    update_log_file_name,
)
from GramAddict.core.navigation import check_if_english
from GramAddict.core.persistent_list import PersistentList
from GramAddict.core.report import print_full_report
from GramAddict.core.session_state import SessionState, SessionStateEncoder
from GramAddict.core.storage import Storage
from GramAddict.core.utils import (
    ask_for_a_donation,
    can_repeat,
    check_adb_connection,
    check_if_updated,
    check_screen_timeout,
    close_instagram,
    config_examples,
    countdown,
    get_instagram_version,
    get_value,
    head_up_notifications,
    kill_atx_agent,
)
from GramAddict.core.utils import load_config as load_utils
from GramAddict.core.utils import (
    move_usernames_to_accounts,
    open_instagram,
    pre_post_script,
    print_telegram_reports,
    assicura_atx_agent,
    save_crash,
    set_time_delta,
    show_ending_conditions,
    stop_bot,
    wait_for_next_session,
)
from GramAddict.core.views import AccountView, ProfileView, TabBarView, UniversalActions
from GramAddict.core.views import load_config as load_views


def _esci_per_setup_irrecuperabile(device, sessions, session_state, quanti: int) -> None:
    """Esce dal processo dopo troppi fallimenti di setup consecutivi.

    Non basta chiamare stop_bot: quella chiamata sta DENTRO il try del setup, e
    stop_bot prima di uscire fa close_instagram -> app_stop, che su un device
    morto alza. L'eccezione risalirebbe dritta nell'`except Exception` del
    setup, che la tratterebbe come l'ennesimo fallimento e riprenderebbe il
    ciclo: l'uscita verrebbe ingoiata proprio nel caso per cui esiste, cioe'
    device irraggiungibile.

    Qui la chiusura pulita e' un tentativo, non una condizione: se fallisce si
    esce lo stesso. SystemExit non discende da Exception, quindi una volta
    sollevata nessun `except Exception` la intercetta.
    """
    logger = logging.getLogger(__name__)
    logger.error(
        f"Setup fallito {quanti} volte di fila: esco, cosi' il supervisore "
        "riavvia tutto (emulatore compreso) invece di continuare a girare a vuoto."
    )
    try:
        stop_bot(device, sessions, session_state, was_sleeping=False)
    except SystemExit:
        raise
    except Exception as e:
        logger.warning(f"Chiusura pulita non riuscita ({e}): esco comunque.")
        sys.exit(2)


def _scarta_sessione_incompiuta(sessions, session_state) -> bool:
    """Toglie dalla lista una sessione che non e' mai partita davvero.

    La sessione viene appesa a `sessions` PRIMA che il setup sia riuscito,
    perche' serve gia' durante il setup (stop_bot, wait_for_next_session la
    vogliono). Se pero' il setup fallisce si fa `continue`, ne nasce una
    nuova, e quella abbandonata resta nella lista per sempre con finishTime
    a None.

    Il danno lo fa il report: print_full_report calcola
    `session.finishTime or datetime.now()`, quindi a una sessione mai chiusa
    assegna una durata che CRESCE a ogni stampa. Nel log del 03/09 la stessa
    sessione #6 risultava prima di 3h12 e poco dopo di 4h57, sempre con zero
    interazioni: non erano ore di lavoro perse, erano ore che non sono mai
    esistite. Con due orfane su dieci sessioni il riepilogo diventa
    inutilizzabile per capire come sta andando il bot.

    Restituisce True se ha scartato qualcosa.
    """
    if sessions and sessions[-1] is session_state and session_state.finishTime is None:
        sessions.pop()
        # in questo modulo `logger` non e' un globale: ogni funzione se lo
        # prende da sola (vedi _ensure_ig_foreground)
        logging.getLogger(__name__).debug(
            "Sessione mai avviata scartata dal riepilogo."
        )
        return True
    return False


def _ensure_ig_foreground(device, configs, max_attempts: int = 4) -> bool:
    """Guarantee Instagram is in the foreground before we touch its UI.

    open_instagram() returns once IG is up, but a transient between then and
    the first find() (a BACK press from close_keyboard, a system popup, a
    launcher flash on a slow emulator) can pull IG out of foreground. The next
    find() would then raise AppHasCrashed and, at startup, kill the whole bot.
    Poll the current package and reopen IG if it dropped.
    """
    logger = logging.getLogger(__name__)
    app_id = configs.args.app_id
    for attempt in range(1, max_attempts + 1):
        try:
            current = device.deviceV2.app_current().get("package")
        except Exception as e:
            logger.debug(f"_ensure_ig_foreground: app_current failed: {e}")
            current = None
        if current == app_id:
            return True
        logger.warning(
            f"Instagram not in foreground (current: {current}). "
            f"Reopening... ({attempt}/{max_attempts})"
        )
        # Se davanti c'e' il dialogo "l'app non risponde", riaprire Instagram
        # non serve: quel dialogo e' di 'android' e resta sopra. Va chiuso
        # prima, altrimenti si consumano tutti i tentativi a vuoto.
        try:
            if device.dismiss_anr(preferisci="close" if attempt > 1 else "wait"):
                sleep(5)
                continue
        except Exception as e:
            logger.debug(f"_ensure_ig_foreground: dismiss_anr failed: {e}")
        if not open_instagram(device):
            sleep(3)
    try:
        return device.deviceV2.app_current().get("package") == app_id
    except Exception:
        return False


def _percorso_segnale_login(username: str):
    from pathlib import Path as _Path

    return _Path("logs") / "deploy" / f"login-richiesto_{username}.flag"


def segna_login_richiesto(username: str) -> None:
    """Scrive il segnale "questo account ha bisogno di un login a mano".
    Lo legge deploy/status.ps1: senza, l'unico modo per accorgersene e'
    aprire il log e leggerlo riga per riga."""
    try:
        p = _percorso_segnale_login(username)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            f"{datetime.now():%Y-%m-%d %H:%M:%S} login manuale richiesto su Instagram" + chr(10),
            encoding="utf-8",
        )
    except Exception as e:
        logging.getLogger(__name__).debug(
            f"Non riesco a scrivere il segnale di login: {e}"
        )


def pulisci_segnale_login(username: str) -> None:
    """Toglie il segnale quando la sessione riesce a partire."""
    try:
        _percorso_segnale_login(username).unlink(missing_ok=True)
    except Exception as e:
        logging.getLogger(__name__).debug(
            f"Non riesco a togliere il segnale di login: {e}"
        )


def _max_time_delta_sec(time_delta) -> int:
    """Slittamento massimo (in secondi) che set_time_delta puo' applicare alle
    working-hours: il limite alto di 'time-delta' (es. '0-15' -> 15 min) piu'
    i 59 secondi casuali che aggiunge sempre."""
    try:
        minuti = int(str(time_delta).split("-")[-1])
    except (TypeError, ValueError):
        minuti = 0
    return abs(minuti) * 60 + 59


# Chiavi che decidono QUANDO si lavora: nella finestra serale restano quelle
# della config principale. La config di unfollow ha repeat 240-360 e
# total-sessions 2, pensati per lanciarla a mano: qui farebbero cadere la
# sessione successiva di notte.
CHIAVI_ORARI = (
    "working_hours", "time_delta", "time_delta_session", "repeat", "total_sessions",
)


def _args_unfollow(configs):
    """Args e job della config indicata da unfollow-config, per la finestra
    serale di solo unfollow. Gli orari restano quelli della config principale."""
    percorso = configs.args.unfollow_config
    args, _ = configs.parser.parse_known_args(args=["--config", percorso])
    for chiave in CHIAVI_ORARI:
        # time_delta_session non c'e' ancora: la calcola set_time_delta a
        # ogni giro, e il ciclo la ricopia prima di ogni sessione serale.
        setattr(args, chiave, getattr(configs.args, chiave, None))
    with open(percorso, encoding="utf-8") as f:
        chiavi = [riga.split(":")[0].strip() for riga in f]
    job = [
        k for k in chiavi
        if k in configs.actions and getattr(args, k.replace("-", "_"), None) is not None
    ]
    return args, job


def start_bot(**kwargs):
    # Logging initialization
    logger = logging.getLogger(__name__)

    # Pre-Load Config
    configs = Config(first_run=True, **kwargs)
    configure_logger(configs.debug, configs.username)
    if not kwargs:
        if "--config" not in configs.args:
            logger.info(
                "It's strongly recommend to use a config.yml file. Follow these links for more details: https://docs.gramaddict.org/#/configuration and https://github.com/GramAddict/bot/tree/master/config-examples",
                extra={"color": f"{Fore.GREEN}{Style.BRIGHT}"},
            )
            sleep(3)

    # Config-example hint
    config_examples()

    # Check for updates
    check_if_updated()

    # Move username folders to a main directory -> accounts
    if "--move-folders-in-accounts" in configs.args:
        move_usernames_to_accounts()

    # Global Variables
    sessions = PersistentList("sessions", SessionStateEncoder)

    # Load Config
    configs.load_plugins()
    configs.parse_args()
    # Some plugins need config values without being passed
    # through. Because we do a weird config/argparse hybrid,
    # we need to load the configs in a weird way
    load_filter(configs)
    load_interaction(configs)
    load_utils(configs)
    load_views(configs)

    if not configs.args or not check_adb_connection():
        # Uscita con codice diverso da zero: senza device non e' una giornata
        # finita, e' un guasto. Con return (exit 0) il watchdog lo scambiava
        # per un'uscita regolare e rilanciava ogni 15 minuti invece di
        # applicare il backoff.
        raise SystemExit(2)

    if len(configs.enabled) < 1:
        logger.error(
            "You have to specify one of these actions: " + ", ".join(configs.actions)
        )
        return
    device = create_device(configs.device_id, configs.app_id)
    session_state = None
    if str(configs.args.total_sessions) != "-1":
        total_sessions = get_value(configs.args.total_sessions, None, -1)
    else:
        total_sessions = -1

    # init
    analytics_at_end = False
    telegram_reports_at_end = False
    followers_now = None
    following_now = None
    # Quante volte di fila il setup e' fallito. Serve un tetto: il retry era
    # infinito, e ogni giro con uiautomator che non parte costa 8-10 minuti.
    # Il rilevatore di stallo del watchdog non puo' accorgersene, perche'
    # guarda se il log AVANZA e questo ciclo scrive a ogni giro (l'errore, lo
    # zip di crash, "retrying after 30s"). Un bot bloccato che parla non
    # sembra bloccato.
    setup_falliti = 0
    MAX_SETUP_FALLITI = 5

    # Finestra serale di solo unfollow (unfollow-hours + unfollow-config): si
    # aggiunge alle working-hours, cosi' il bot la aspetta come le altre, e
    # quando ci si e' dentro la sessione gira con job e limiti dell'altra config.
    args_principali, job_principali = configs.args, list(configs.enabled)
    finestre_unfollow = list(getattr(configs.args, "unfollow_hours", None) or [])
    if finestre_unfollow and getattr(configs.args, "unfollow_config", None):
        configs.args.working_hours = list(configs.args.working_hours) + finestre_unfollow
        args_unfollow, job_unfollow = _args_unfollow(configs)
    else:
        finestre_unfollow = []

    while True:
        configs.args, configs.enabled = args_principali, list(job_principali)
        set_time_delta(configs.args)
        inside_working_hours, time_left = SessionState.inside_working_hours(
            configs.args.working_hours, configs.args.time_delta_session
        )
        if not inside_working_hours:
            wait_for_next_session(time_left, session_state, sessions, device)
        if finestre_unfollow and SessionState.seconds_to_window_end(
            finestre_unfollow, args_principali.time_delta_session
        ) is not None:
            args_unfollow.time_delta_session = args_principali.time_delta_session
            configs.args, configs.enabled = args_unfollow, list(job_unfollow)
            logger.info(
                "Finestra serale: sessione di solo unfollow con "
                f"{args_principali.unfollow_config}."
            )
        pre_post_script(path=configs.args.pre_script)
        if configs.args.restart_atx_agent and not assicura_atx_agent(device):
            logger.error(
                "Il servizio di controllo dell'emulatore non riparte: esco, "
                "cosi' run-dynamic (o il watchdog) riavvia l'emulatore."
            )
            sys.exit(2)
        get_device_info(device)
        session_state = SessionState(configs)
        session_state.set_limits_session()
        sessions.append(session_state)
        check_screen_timeout()
        device.wake_up()
        head_up_notifications(enabled=False)
        logger.info(
            "-------- START: "
            + str(session_state.startTime.strftime("%H:%M:%S - %Y/%m/%d"))
            + " --------",
            extra={"color": f"{Style.BRIGHT}{Fore.YELLOW}"},
        )

        if not device.get_info()["screenOn"]:
            device.press_power()
        if device.is_screen_locked():
            device.unlock()
            if device.is_screen_locked():
                logger.error(
                    "Can't unlock your screen. There may be a passcode on it. If you would like your screen to be turned on and unlocked automatically, please remove the passcode."
                )
                stop_bot(device, sessions, session_state, was_sleeping=False)

        logger.info("Device screen ON and unlocked.")
        if open_instagram(device):
            try:
                running_ig_version = get_instagram_version()
                logger.info(f"Instagram version: {running_ig_version}")
                if tuple(running_ig_version.split(".")) > tuple(
                    __tested_ig_version__.split(".")
                ):
                    logger.warning(
                        f"You have a newer version of IG then the one tested! (Tested version: {__tested_ig_version__}).",
                        extra={"color": f"{Style.BRIGHT}"},
                    )
                    logger.warning(
                        "Using an untested version of IG would cause unexpected behavior because some elements in the user interface may have been changed. Any crashes that occur with an untested version are not taken into account."
                    )
                    if not configs.args.allow_untested_ig_version:
                        logger.warning(
                            "If you press ENTER, you are aware of this and will not ask for support in case of a crash."
                        )
                        logger.warning(
                            "If you want to avoid pressing ENTER next run, add allow-untested-ig-version: true in your config.yml file. (read the docs for more info)"
                        )
                        input()

            except Exception as e:
                logger.error(f"Error retrieving the IG version. Exception: {e}")

            UniversalActions.close_keyboard(device)
        else:
            # Codice 2, non break: con break il bot usciva con 0, che per
            # run-dynamic e' una fine regolare, e nessuno lo rilanciava.
            logger.error("Instagram non si apre: esco, cosi' run-dynamic riavvia l'emulatore.")
            sys.exit(2)
        try:
            # close_keyboard() above can press BACK; on a slow emulator IG may
            # momentarily fall back to the launcher. Building the views below
            # calls find(), which raises AppHasCrashed when IG isn't in
            # foreground — and at this startup point that exception is fatal
            # (it's exactly the line that was killing the bot). Make sure IG is
            # up (reopening if it dropped) and create the views INSIDE this try,
            # so a transient is recovered by the except below (save_crash + 30s
            # + continue) instead of crashing the whole process.
            if not _ensure_ig_foreground(device, configs):
                logger.error(
                    "Instagram won't stay in foreground at startup; "
                    "retrying session setup after 30s..."
                )
                _scarta_sessione_incompiuta(sessions, session_state)
                setup_falliti += 1
                if setup_falliti >= MAX_SETUP_FALLITI:
                    _esci_per_setup_irrecuperabile(
                        device, sessions, session_state, setup_falliti
                    )
                sleep(30)
                continue
            profile_view = ProfileView(device)
            account_view = AccountView(device)
            tab_bar_view = TabBarView(device)
            account_view.navigate_to_main_account()
            check_if_english(device)
            if configs.args.username is not None:
                success = account_view.changeToUsername(configs.args.username)
                if not success:
                    # Si riprova, non break: il 17/12 alle 17:36 il tocco
                    # sulla scheda del profilo e' andato perso, il bot e'
                    # uscito con 0 e rb.coach e' rimasto fermo tre ore.
                    logger.error(
                        f"Not able to change to {configs.args.username}."
                    )
                    save_crash(device)
                    device.back()
                    _scarta_sessione_incompiuta(sessions, session_state)
                    setup_falliti += 1
                    if setup_falliti >= MAX_SETUP_FALLITI:
                        _esci_per_setup_irrecuperabile(
                            device, sessions, session_state, setup_falliti
                        )
                    logger.info(
                        f"Profilo non aperto ({setup_falliti}/{MAX_SETUP_FALLITI}), "
                        "riprovo tra 30s..."
                    )
                    sleep(30)
                    continue
            account_view.refresh_account()
            (
                session_state.my_username,
                session_state.my_posts_count,
                session_state.my_followers_count,
                session_state.my_following_count,
            ) = profile_view.getProfileInfo()
        except DeviceFacade.LoginRequired:
            # Non e' un crash: nessuno zip da salvare, nessun contatore da
            # incrementare. Serve una persona davanti al device, quindi si
            # lascia un segnale che status.ps1 sa leggere e si riprova piu'
            # tardi: appena il login c'e', la sessione riparte da sola.
            logger.error(
                "Instagram is asking for the password on this device: the bot "
                "never types credentials. Log in on the emulator "
                f"({configs.device_id}) and it will resume by itself."
            )
            segna_login_richiesto(configs.args.username or "account")
            from time import sleep as _sleep

            _scarta_sessione_incompiuta(sessions, session_state)
            _sleep(300)
            continue
        except Exception as e:
            logger.error(f"Exception: {e}")
            try:
                save_crash(device)
            except Exception as save_e:
                logger.warning(f"save_crash failed (device unreachable?): {save_e}")
            # Do NOT break: retry the session loop after a short sleep.
            # A break here would terminate the entire bot process.
            # Transient device errors (RemoteDisconnected, AdbTimeout) during
            # the setup phase should be recovered by restarting the loop.
            _scarta_sessione_incompiuta(sessions, session_state)
            setup_falliti += 1
            if setup_falliti >= MAX_SETUP_FALLITI:
                _esci_per_setup_irrecuperabile(
                    device, sessions, session_state, setup_falliti
                )
            logger.info(
                f"Setup phase failed ({setup_falliti}/{MAX_SETUP_FALLITI}), "
                "retrying after 30s..."
            )
            from time import sleep as _sleep
            _sleep(30)
            continue

        if (
            session_state.my_username is None
            or session_state.my_posts_count is None
            or session_state.my_followers_count is None
            or session_state.my_following_count is None
        ):
            logger.critical(
                "Could not get one of the following from your profile: username, # of posts, # of followers, # of followings. This is typically due to a soft-ban. Review the crash screenshot to see if this is the case."
            )
            logger.critical(
                f"Username: {session_state.my_username}, Posts: {session_state.my_posts_count}, Followers: {session_state.my_followers_count}, Following: {session_state.my_following_count}"
            )
            save_crash(device)
            stop_bot(device, sessions, session_state)

        if not is_log_file_updated():
            try:
                update_log_file_name(session_state.my_username)
            except Exception as e:
                logger.error(
                    f"Failed to update log file name. Will continue anyway. {e}"
                )
        pulisci_segnale_login(session_state.my_username)
        report_string = f"Hello, @{session_state.my_username}! You have {session_state.my_followers_count} followers and {session_state.my_following_count} followings so far."
        logger.info(report_string, extra={"color": f"{Style.BRIGHT}{Fore.GREEN}"})
        if configs.args.repeat:
            logger.info(
                f"You have {total_sessions + 1 - len(sessions) if total_sessions > 0 else 'infinite'} session(s) left. You can stop the bot by pressing CTRL+C in console.",
                extra={"color": f"{Style.BRIGHT}{Fore.BLUE}"},
            )
            sleep(3)
        if configs.args.shuffle_jobs:
            jobs_list = random.sample(configs.enabled, len(configs.enabled))
        else:
            jobs_list = configs.enabled

        if "analytics" in jobs_list:
            jobs_list.remove("analytics")
            if configs.args.analytics:
                analytics_at_end = True
        if "telegram-reports" in jobs_list:
            jobs_list.remove("telegram-reports")
            if configs.args.telegram_reports:
                telegram_reports_at_end = True
        print_limits = True
        # Setup riuscito: il conteggio dei fallimenti riparte da zero, cosi'
        # il tetto vale solo per fallimenti CONSECUTIVI.
        setup_falliti = 0
        unfollow_jobs = [x for x in jobs_list if "unfollow" in x]
        logger.info(
            f"There is/are {len(jobs_list)-len(unfollow_jobs)} active-job(s) and {len(unfollow_jobs)} unfollow-job(s) scheduled for this session."
        )
        storage = Storage(session_state.my_username)
        # Expose storage on the session so deep code paths (e.g. the follow
        # action inside core/interaction.py) can run the "never re-follow
        # previously unfollowed users" safety check without having to thread
        # storage through every plugin signature.
        session_state.storage = storage
        filters = Filter(storage)

        # Daily budget: persistent counter shared across ALL sessions of the
        # current calendar day. Clips per-session limits so manual restarts
        # cannot blow past Instagram's anti-spam thresholds.
        daily_budget = DailyBudget(storage.account_path)
        session_state.apply_daily_budget(daily_budget)
        # Action throttler: enforces a hard floor between consecutive actions
        # of the same type (follow/like/comment/pm/unfollow) so the bot can't
        # accidentally fire bursts that look automated.
        init_throttler(configs.args)
        # snapshot of "before" so we can compute the delta of THIS session.
        budget_before = {
            "follows": daily_budget.used("follows"),
            "likes": daily_budget.used("likes"),
            "unfollows": daily_budget.used("unfollows"),
            "comments": daily_budget.used("comments"),
            "pms": daily_budget.used("pms"),
        }

        # Auto follow-back-rate refresh: scrape our own followers once (gated by
        # interval) and recompute per-source FBR BEFORE the interact jobs run,
        # so this session's source selection is already driven by fresh data.
        try:
            maybe_refresh_fbr(device, configs, storage, session_state)
        except Exception as e:
            logger.warning(f"[auto-fbr] Skipped due to error: {e}")

        show_ending_conditions()
        if not configs.args.debug:
            countdown(10, "Bot will start in: ")
        for plugin in jobs_list:
            inside_working_hours, time_left = SessionState.inside_working_hours(
                configs.args.working_hours, configs.args.time_delta_session
            )
            if not inside_working_hours:
                logger.info(
                    "Outside of working hours. Ending session.",
                    extra={"color": f"{Fore.CYAN}"},
                )
                break
            (
                active_limits_reached,
                unfollow_limit_reached,
                actions_limit_reached,
            ) = session_state.check_limit(
                limit_type=session_state.Limit.ALL, output=print_limits
            )
            if actions_limit_reached:
                logger.info(
                    "At last one of these limits has been reached: interactions/successful or scraped. Ending session.",
                    extra={"color": f"{Fore.CYAN}"},
                )
                break
            if profile_view.getUsername() != session_state.my_username:
                logger.debug("Not in your main profile.")
                tab_bar_view.navigateToProfile()
            if plugin in unfollow_jobs:
                if configs.args.scrape_to_file is not None:
                    logger.warning(
                        "Scraping in unfollow-jobs doesn't make any sense. SKIP. "
                    )
                    continue
                if unfollow_limit_reached:
                    logger.warning(
                        f"Can't perform {plugin} job because the unfollow limit has been reached. SKIP."
                    )
                    print_limits = None
                    continue
                logger.info(
                    f"Current unfollow-job: {plugin}",
                    extra={"color": f"{Style.BRIGHT}{Fore.BLUE}"},
                )
                configs.actions[plugin].run(
                    device, configs, storage, sessions, filters, plugin
                )
                unfollow_jobs.remove(plugin)
                print_limits = True
            else:
                if active_limits_reached:
                    logger.warning(
                        f"Can't perform {plugin} job because a limit for active-jobs has been reached."
                    )
                    print_limits = None
                    if unfollow_jobs:
                        continue
                    else:
                        logger.info(
                            "No other jobs can be done cause of limit reached. Ending session.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                        break

                logger.info(
                    f"Current active-job: {plugin}",
                    extra={"color": f"{Style.BRIGHT}{Fore.BLUE}"},
                )
                if configs.args.scrape_to_file is not None:
                    logger.warning(
                        "You're in scraping mode! That means you're only collection data without interacting!"
                    )
                configs.actions[plugin].run(
                    device, configs, storage, sessions, filters, plugin
                )
                print_limits = True

        # save the session in sessions.json
        session_state.finishTime = datetime.now()
        sessions.persist(directory=session_state.my_username)

        # Persist daily budget delta so the next session/restart sees today's
        # accumulated actions and clips its limits accordingly.
        try:
            session_state.salva_budget(fine_sessione=True)
            logger.info(
                "[daily-budget] Updated daily totals: "
                f"follows {budget_before['follows']}->{daily_budget.used('follows')}, "
                f"likes {budget_before['likes']}->{daily_budget.used('likes')}, "
                f"unfollows {budget_before['unfollows']}->{daily_budget.used('unfollows')}, "
                f"comments {budget_before['comments']}->{daily_budget.used('comments')}, "
                f"pms {budget_before['pms']}->{daily_budget.used('pms')}."
            )
        except Exception as e:
            logger.warning(f"[daily-budget] Failed to persist session totals: {e}")

        # print reports
        if telegram_reports_at_end:
            logger.info("Going back to your profile..")
            profile_view.click_on_avatar()
            if profile_view.getFollowingCount() is None:
                profile_view.click_on_avatar()
            account_view.refresh_account()
            (
                _,
                _,
                followers_now,
                following_now,
            ) = profile_view.getProfileInfo()

        if analytics_at_end:
            configs.actions["analytics"].run(
                device, configs, storage, sessions, "analytics"
            )

        # turn off bot
        close_instagram(device)
        if configs.args.screen_sleep:
            device.screen_off()
            logger.info("Screen turned off for sleeping time.")

        if configs.args.kill_atx_agent:
            kill_atx_agent(device)
        head_up_notifications(enabled=True)
        logger.info(
            "-------- FINISH: "
            + str(session_state.finishTime.strftime("%H:%M:%S - %Y/%m/%d"))
            + " --------",
            extra={"color": f"{Style.BRIGHT}{Fore.YELLOW}"},
        )
        pre_post_script(pre=False, path=configs.args.post_script)

        if configs.args.repeat and can_repeat(len(sessions), total_sessions):
            print_full_report(sessions, configs.args.scrape_to_file)
            inside_working_hours, time_left = SessionState.inside_working_hours(
                configs.args.working_hours, configs.args.time_delta_session
            )
            if inside_working_hours:
                time_left = (
                    get_value(configs.args.repeat, "Sleep for {} minutes.", 180) * 60
                )
                # UNA sessione per finestra di working-hours. Se la sessione
                # e' finita prima della fine della finestra (limiti
                # raggiunti), con un repeat breve il bot ricomincerebbe
                # nella stessa finestra: si aspetta invece che la finestra
                # chiuda. Il margine copre il time-delta, che viene
                # ri-estratto a ogni giro e potrebbe allungare la finestra.
                alla_fine = SessionState.seconds_to_window_end(
                    configs.args.working_hours, configs.args.time_delta_session
                )
                if alla_fine is not None:
                    margine = (
                        _max_time_delta_sec(configs.args.time_delta)
                        - configs.args.time_delta_session
                        + random.randint(30, 120)
                    )
                    if alla_fine + margine > time_left:
                        time_left = alla_fine + margine
                        logger.info(
                            "One session per working-hours window: the current "
                            f"window ends in {int(alla_fine // 60)} minutes, the next "
                            "session will start in the next window."
                        )
                print_telegram_reports(
                    configs,
                    telegram_reports_at_end,
                    followers_now,
                    following_now,
                    time_left,
                )
                logger.info(
                    f'Next session will start at: {(datetime.now() + timedelta(seconds=time_left)).strftime("%H:%M:%S (%Y/%m/%d)")}.'
                )
                try:
                    sleep(time_left)
                except KeyboardInterrupt:
                    stop_bot(
                        device,
                        sessions,
                        session_state,
                        was_sleeping=True,
                    )
            else:
                print_telegram_reports(
                    configs,
                    telegram_reports_at_end,
                    followers_now,
                    following_now,
                    time_left.total_seconds(),
                )
                wait_for_next_session(
                    time_left,
                    session_state,
                    sessions,
                    device,
                )
        else:
            break
    print_telegram_reports(
        configs,
        telegram_reports_at_end,
        followers_now,
        following_now,
    )
    print_full_report(sessions, configs.args.scrape_to_file)
    ask_for_a_donation()
