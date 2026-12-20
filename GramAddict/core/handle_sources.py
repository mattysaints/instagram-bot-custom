import logging
import os
import re
from functools import partial
from os import path
from time import monotonic, sleep

from atomicwrites import atomic_write
from colorama import Fore

from GramAddict.core.device_facade import DeviceFacade, Direction, Timeout
from GramAddict.core.navigation import (
    nav_to_blogger,
    nav_to_feed,
    nav_to_hashtag_or_place,
    nav_to_post_likers,
)
from GramAddict.core.resources import ClassName
from GramAddict.core.storage import FollowingStatus
from GramAddict.core.utils import (
    EmptyList,
    get_value,
    inspect_current_view,
    random_choice,
    random_sleep,
)
from GramAddict.core.views import (
    NAV_FAIL_TYPING,
    FollowingView,
    LikeMode,
    OpenedPostView,
    Owner,
    PostsViewList,
    ProfileView,
    SwipeTo,
    TabBarView,
    UniversalActions,
    case_insensitive_re,
    last_nav_failure,
)

logger = logging.getLogger(__name__)


def _record_nav_result(storage, job, source, ok: bool) -> None:
    """Feed the dead-source quarantine: on a failed navigation bump the
    failure counter (and quarantine after N in a row), on success reset it.
    Best-effort — never let stats bookkeeping break the run."""
    stats = getattr(storage, "source_stats", None)
    if stats is None or not job or not source:
        return
    try:
        if ok:
            stats.register_nav_success(job, source)
        else:
            if last_nav_failure() == NAV_FAIL_TYPING:
                # La searchbar non ha ricevuto il testo (glitch adb/IME): la
                # sorgente non c'entra, non le facciamo pagare uno strike di
                # quarantena. Storicamente erano 14 strike immeritati su handle
                # vivi (vitastrong_ita, il.pump.quotidiano, ...).
                logger.warning(
                    f"[source-stats] '{source}': navigazione fallita per digitazione "
                    "persa, NON conto lo strike di quarantena."
                )
                return
            tripped = stats.register_nav_failure(job, source)
            if tripped:
                logger.warning(
                    f"[source-stats] '{source}' messo in QUARANTENA "
                    f"(troppe ricerche a vuoto): non verra' piu' campionato per "
                    f"qualche giorno. Rimuovilo dal config se e' un account morto."
                )
    except Exception as e:
        logger.debug(f"[source-stats] _record_nav_result failed: {e}")


def _get_scroll_skip_start(args, label: str) -> int:
    """Read --scroll-skip-start from args and resolve to an int (supports ranges).

    Returns 0 if the option is missing/disabled.
    """
    raw = getattr(args, "scroll_skip_start", None)
    if raw is None or str(raw) == "0":
        return 0
    try:
        n = get_value(str(raw), f"Skip first {{}} {label} from source list", 0)
    except Exception as e:
        logger.debug(f"scroll-skip-start parse error: {e}")
        return 0
    if n is None:
        return 0
    return max(0, int(n))


def _resume_enabled(args) -> bool:
    return bool(getattr(args, "resume_from_last_position", False))


def _resume_search_limit(args) -> int:
    raw = getattr(args, "resume_anchor_search_limit", None)
    if raw is None:
        return 50
    try:
        return max(0, int(get_value(str(raw), None, 50)))
    except Exception:
        return 50


def _resume_cooldown_days(args) -> int:
    raw = getattr(args, "resume_cooldown_days", None)
    if raw is None:
        return 14
    try:
        return max(0, int(get_value(str(raw), None, 14)))
    except Exception:
        return 14


def _hot_zone_params(args):
    """Return (screens_threshold, flings_per_jump, max_jumps). 0 screens disables the feature."""
    def _read(name, default):
        raw = getattr(args, name, None)
        if raw is None:
            return default
        try:
            return max(0, int(get_value(str(raw), None, default)))
        except Exception:
            return default

    return (
        _read("hot_zone_screens", 3),
        _read("hot_zone_jump_flings", 4),
        _read("hot_zone_max_jumps", 2),
    )


def _seek_anchor_in_followers(
    self_obj, device, list_view, anchors, max_scrolls: int
):
    """Scroll the followers list down looking for any of the given anchor usernames.

    Returns (found: bool, anchor: Optional[str], scrolls_done: int).
    Stops early if the list does not advance (end reached / list shorter than anchor position).

    NOTE: when the anchor is found we do NOT scroll past it. The main iteration
    loop will process the current screen starting from wherever the anchor appears,
    so no users are skipped. (Previously an extra scroll was done here, losing the
    first screenful of fresh users after the anchor position.)
    """
    if not anchors:
        return False, None, 0
    anchors_set = set(anchors)
    prev_first = None
    for i in range(max_scrolls):
        try:
            user_list = device.find(
                resourceIdMatches=self_obj.ResourceID.USER_LIST_CONTAINER,
            )
            visible_usernames = []
            first_username = None
            try:
                for it in user_list:
                    # per id, con ripiego posizionale: vedi nota nel ciclo
                    # principale (la catena per posizione fallisce su una
                    # delle due istanze di uiautomator)
                    uname_view = it.child(
                        resourceId=self_obj.ResourceID.FOLLOW_LIST_USERNAME
                    )
                    if not uname_view.exists():
                        uname_view = it.child(index=1).child(index=0).child()
                    if not uname_view.exists():
                        continue
                    name = uname_view.get_text()
                    visible_usernames.append(name)
                    if first_username is None:
                        first_username = name
            except Exception:
                pass

            for name in visible_usernames:
                if name in anchors_set:
                    # Anchor found on this screen. Do NOT scroll further: the main
                    # iteration loop starts from the current visible screen, which
                    # includes users right after the anchor position.
                    # (The anchor itself will be skipped by the "already interacted"
                    # check in the main loop, costing at most 1 row read.)
                    return True, name, i + 1

            # se non muove piu', siamo a fondo lista -> anchor superato o lista corta
            if first_username is not None and prev_first == first_username:
                return False, None, i
            prev_first = first_username

            list_view.scroll(Direction.DOWN)
            random_sleep(0.3, 0.9, modulable=False)
        except Exception as e:
            logger.debug(f"_seek_anchor_in_followers interrupted: {e}")
            return False, None, i
    return False, None, max_scrolls


def interact(
    storage,
    is_follow_limit_reached,
    username,
    interaction,
    device,
    session_state,
    current_job,
    target,
    on_interaction,
):
    can_follow = False
    if is_follow_limit_reached is not None:
        can_follow = not is_follow_limit_reached() and storage.get_following_status(
            username
        ) in [FollowingStatus.NONE, FollowingStatus.NOT_IN_LIST]

    (
        interaction_succeed,
        followed,
        requested,
        scraped,
        pm_sent,
        number_of_liked,
        number_of_watched,
        number_of_comments,
    ) = interaction(device, username=username, can_follow=can_follow)

    add_interacted_user = partial(
        storage.add_interacted_user,
        session_id=session_state.id,
        job_name=current_job,
        target=target,
    )

    add_interacted_user(
        username,
        followed=followed,
        is_requested=requested,
        scraped=scraped,
        liked=number_of_liked,
        watched=number_of_watched,
        commented=number_of_comments,
        pm_sent=pm_sent,
    )
    # NB: il follow viene registrato in source_stats da
    # storage.add_interacted_user (storage.py): registrarlo anche qui
    # raddoppiava follows_done su ogni sorgente (140 contati vs 70 reali
    # il 22-24/08), falsando FBR e rotazione delle sorgenti.
    return on_interaction(
        succeed=interaction_succeed,
        followed=followed,
        scraped=scraped,
    )


def _back_to_list(device, rid, tentativi: int = 3) -> bool:
    """Dal profilo di un utente torna alla lista (follower/likers) da cui era
    stato aperto, verificando di esserci arrivati.

    Un solo back "alla cieca" bastava finche' il profilo era l'unica cosa
    sopra la lista. Se pero' resta aperto un dialogo o il viewer delle
    storie, quel back chiude solo quello, il bot crede di essere sulla lista
    mentre e' ancora sul profilo, e la sorgente si perde ("Could not get item
    height", "Cannot find the list of followers"). Qui: indietro, poi si
    guarda l'albero completo; se c'e' ancora il profilo (schede dei post,
    avatar) si preme di nuovo, al massimo `tentativi` volte.
    """
    for _ in range(tentativi):
        device.back()
        nodi = device.nodes_from_dump()
        if not nodi:
            return False
        # ATTENZIONE all'ordine: anche la pagina del profilo contiene un
        # android:id/list (e' lo scroller dei contenuti, visto sul dump di
        # _bendg_). "C'e' la lista" da solo non dice nulla: prima si esclude
        # il profilo, poi si accetta la lista.
        if _on_profile(device, rid, nodi):
            logger.debug("Still on the profile after back: pressing back again.")
            continue
        if device.node_in_dump(nodi, rid.LIST) is not None:
            return True
        # Un back di troppo porta alla schermata di ricerca: da li' la lista
        # non si recupera premendo altri back (si finirebbe fuori da
        # Instagram). Si dice chiaramente dove siamo finiti e si lascia
        # decidere al recupero della sorgente, che sa riprendere dall'ancora
        # alla sessione successiva.
        if device.node_in_dump(nodi, rid.ACTION_BAR_SEARCH_EDIT_TEXT) is not None:
            logger.info(
                "Un back di troppo ci ha riportati alla ricerca: la lista non "
                "e' piu' nello stack, chiudo la sorgente (riprendera' "
                "dall'ancora)."
            )
            return False
        # ne' lista ne' profilo: schermata sconosciuta, meglio fermarsi
        # e lasciare che il recupero della lista decida
        logger.debug(
            "Back pressed but neither list nor profile on screen. "
            f"[{device.screen_summary(nodi)}]"
        )
        return False
    return False


def _on_profile(device, rid, nodi) -> bool:
    """True se nel dump ci sono gli elementi propri della pagina profilo
    (schede dei post, avatar): quelli che una lista follower/likers non ha."""
    profilo_re = "|".join([
        rid.PROFILE_TABS_CONTAINER,
        rid.PROFILE_HEADER_AVATAR_CONTAINER_TOP_LEFT_STUB,
        rid.ROW_PROFILE_HEADER_IMAGEVIEW,
    ])
    return device.node_in_dump(nodi, profilo_re) is not None


def _list_in_dump(device, rid, nodi):
    """Bounds della lista follower/likers nel dump, oppure None se non c'e'
    o se la schermata e' in realta' un profilo (che ha un suo android:id/list)."""
    if _on_profile(device, rid, nodi):
        return None
    b = device.bounds_from_dump(rid.LIST, nodi)
    if b is not None and (b["bottom"] - b["top"]) > 200:
        return b
    return None


def handle_blogger(
    self,
    device,
    session_state,
    blogger,
    current_job,
    storage,
    profile_filter,
    on_interaction,
    interaction,
    is_follow_limit_reached,
):
    # Blacklist e cooldown si leggono dallo storage: deciderli PRIMA di
    # navigare evita la ricerca completa in SEARCH (~35-45s) solo per
    # scoprire lo skip. Il 22-24/08 il job ha fatto 62 navigazioni a vuoto
    # in 3 giorni tra i due account, tutte chiuse con "already interacted".
    can_interact = False
    if storage.is_user_in_blacklist(blogger):
        logger.info(f"@{blogger} is in blacklist. Skip.")
    else:
        interacted, interacted_when = storage.check_user_was_interacted(blogger)
        if interacted:
            if storage.was_unfollowed_before(blogger):
                logger.info(
                    f"@{blogger}: previously unfollowed - will NOT be re-followed. Skip."
                )
            else:
                # Il job blogger ha una finestra sua. Sui big ripassare ogni
                # paio di giorni e' normale (sono 12-20 account presidiati di
                # proposito), mentre can-reinteract-after e' globale e sui
                # follower deve restare lungo per non risultare insistenti con
                # le stesse persone. Con i soli 168h globali, il 24/08 il job
                # trovava 6 sorgenti su 8 in quarantena e commentava ~2 volte
                # al giorno contro un daily-comments-cap di 40.
                reinteract_after = (
                    getattr(self.args, "blogger_reinteract_after", None)
                    or self.args.can_reinteract_after
                )
                can_reinteract = storage.can_be_reinteract(
                    interacted_when, get_value(reinteract_after, None, 0)
                )
                logger.info(
                    f"@{blogger}: already interacted on {interacted_when:%Y/%m/%d %H:%M:%S}. {'Interacting again now' if can_reinteract else 'Skip'}."
                )
                if can_reinteract:
                    can_interact = True
        else:
            can_interact = True

    if can_interact:
        # Conta anche qui per la quarantena: un blogger che la ricerca non
        # trova non risulta mai visitato e tornava a ogni sessione (19/12).
        nav_ok = nav_to_blogger(device, blogger, session_state.my_username)[0]
        _record_nav_result(storage, current_job, blogger, ok=nav_ok)
        if not nav_ok:
            return
        logger.info(
            f"@{blogger}: interact",
            extra={"color": f"{Fore.YELLOW}"},
        )
        if not interact(
            storage=storage,
            is_follow_limit_reached=is_follow_limit_reached,
            username=blogger,
            interaction=interaction,
            device=device,
            session_state=session_state,
            current_job=current_job,
            target=blogger,
            on_interaction=on_interaction,
        ):
            return


def handle_blogger_from_file(
    self,
    device,
    parameter_passed,
    current_job,
    storage,
    on_interaction,
    interaction,
    is_follow_limit_reached,
):
    need_to_refresh = True
    on_following_list = False
    limit_reached = False

    filename: str = os.path.join(storage.account_path, parameter_passed.split(" ")[0])
    try:
        amount_of_users = get_value(parameter_passed.split(" ")[1], None, 10)
    except IndexError:
        amount_of_users = 10
        logger.warning(
            f"You didn't passed how many users should be processed from the list! Default is {amount_of_users} users."
        )
    if path.isfile(filename):
        with open(filename, "r", encoding="utf-8") as f:
            usernames = [line.replace(" ", "") for line in f if line != "\n"]
        len_usernames = len(usernames)
        if len_usernames < amount_of_users:
            amount_of_users = len_usernames
        logger.info(
            f"In {filename} there are {len_usernames} entries, {amount_of_users} users will be processed."
        )
        not_found = []
        processed_users = 0
        try:
            for line, username_raw in enumerate(usernames, start=1):
                username = username_raw.strip()
                can_interact = False
                if current_job == "unfollow-from-file":
                    unfollowed = do_unfollow_from_list(
                        device, username, on_following_list
                    )
                    on_following_list = True
                    if unfollowed:
                        storage.add_interacted_user(
                            username, self.session_state.id, unfollowed=True
                        )
                        self.session_state.totalUnfollowed += 1
                        limit_reached = self.session_state.check_limit(
                            limit_type=self.session_state.Limit.UNFOLLOWS
                        )
                        processed_users += 1
                    else:
                        not_found.append(username_raw)
                    if limit_reached:
                        logger.info("Unfollows limit reached.")
                        break
                    if processed_users == amount_of_users:
                        logger.info(
                            f"{processed_users} users have been unfollowed, going to the next job."
                        )
                        break
                else:
                    if storage.is_user_in_blacklist(username):
                        logger.info(f"@{username} is in blacklist. Skip.")
                    else:
                        (
                            interacted,
                            interacted_when,
                        ) = storage.check_user_was_interacted(username)
                        if interacted:
                            can_reinteract = storage.can_be_reinteract(
                                interacted_when,
                                get_value(self.args.can_reinteract_after, None, 0),
                            )
                            logger.info(
                                f"@{username}: already interacted on {interacted_when:%Y/%m/%d %H:%M:%S}. {'Interacting again now' if can_reinteract else 'Skip'}."
                            )
                            if can_reinteract:
                                can_interact = True
                        else:
                            can_interact = True

                    if not can_interact:
                        continue
                    if need_to_refresh:
                        search_view = TabBarView(device).navigateToSearch()
                    profile_view = search_view.navigate_to_target(username, current_job)
                    need_to_refresh = False
                    if not profile_view:
                        not_found.append(username_raw)
                        continue

                    if not interact(
                        storage=storage,
                        is_follow_limit_reached=is_follow_limit_reached,
                        username=username,
                        interaction=interaction,
                        device=device,
                        session_state=self.session_state,
                        current_job=current_job,
                        target=username,
                        on_interaction=on_interaction,
                    ):
                        return
                    device.back()
                    processed_users += 1
                    if processed_users == amount_of_users:
                        logger.info(
                            f"{processed_users} users have been interracted, going to the next job."
                        )
                        return
        finally:
            if not_found:
                with open(
                    f"{os.path.splitext(filename)[0]}_not_found.txt",
                    mode="a+",
                    encoding="utf-8",
                ) as f:
                    f.writelines(not_found)
            if self.args.delete_interacted_users and len_usernames != 0:
                with atomic_write(filename, overwrite=True, encoding="utf-8") as f:
                    f.writelines(usernames[line:])
    else:
        logger.warning(
            f"File {filename} not found. You have to specify the right relative path from this point: {os.getcwd()}"
        )
        return

    logger.info(f"Interact with users in {filename} completed.")
    device.back()


def do_unfollow_from_list(device, username, on_following_list):
    if not on_following_list:
        ProfileView(device).click_on_avatar()
        if ProfileView(device).navigateToFollowing() and UniversalActions(
            device
        ).search_text(username):
            return FollowingView(device).do_unfollow_from_list(username)
    else:
        if username is not None:
            UniversalActions(device).search_text(username)
        return FollowingView(device).do_unfollow_from_list(username)


# I post "Top" di un hashtag possono avere anni: i loro likers sono gente che
# ha messo un cuore nel 2019 e oggi magari non usa piu' Instagram. Per poterli
# saltare serve sapere DOVE Instagram scrive la data del post: il resource-id
# cambia da versione a versione e non si inventa. Questa diagnostica lo cerca
# UNA volta per avvio, sul primo post di un hashtag che il bot apre davvero,
# e lo scrive nel log; da li' si implementa il filtro con l'id giusto.
_diagnostica_data_fatta = False
_TESTO_DATA_RE = re.compile(
    r"(?i)^\s*("
    r"\d+\s*(m|h|d|w|min|ore|giorni|settimane|sett)(?![\w])|"   # 3d, 12 ore, 2 settimane
    r".*(?<![\d])(19|20)\d{2}(?![\d]).*|"                        # 14 May 2019
    r".*(gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|"
    r"settembre|ottobre|novembre|dicembre|january|february|march|april|"
    r"may|june|july|august|september|october|november|december).*"
    r")\s*$"
)


def _diagnostica_eta_post(device, current_job: str) -> None:
    """Una riga di log con i nodi che sembrano una data, la prima volta che
    si apre un post di un hashtag. Non tocca lo schermo: legge e basta."""
    global _diagnostica_data_fatta
    if _diagnostica_data_fatta or not str(current_job).startswith("hashtag"):
        return
    _diagnostica_data_fatta = True
    try:
        nodi = device.nodes_from_dump()
    except Exception as e:
        logger.debug(f"[diagnostica-data] dump non riuscito: {e}")
        return
    candidati = [
        (n["resource_id"].split(":id/")[-1], n["text"][:40])
        for n in nodi
        if n.get("text") and _TESTO_DATA_RE.match(n["text"].strip())
    ]
    if candidati:
        logger.info(f"[diagnostica-data] nodi con testo da data sul post: {candidati[:8]}")
    else:
        logger.info(
            "[diagnostica-data] nessun testo da data sul post. "
            f"[{device.screen_summary(nodi, max_testi=10, max_ids=25)}]"
        )


def handle_likers(
    self,
    device,
    session_state,
    target,
    current_job,
    storage,
    profile_filter,
    posts_end_detector,
    on_interaction,
    interaction,
    is_follow_limit_reached,
):
    _stats = getattr(storage, "source_stats", None)
    has_history = bool(
        _stats is not None and _stats.follows_done(current_job, target) > 0
    )
    if current_job == "blogger-post-likers":
        nav_ok = nav_to_post_likers(device, target, session_state.my_username)
    else:
        nav_ok = nav_to_hashtag_or_place(
            device, target, current_job, source_has_history=has_history
        )
    _record_nav_result(storage, current_job, target, ok=nav_ok)
    if not nav_ok:
        logger.warning(f"⛔ handle_likers: navigazione fallita per {target!r} ({current_job}). Sorgente saltata.")
        return False
    logger.info(f"📋 handle_likers: inizio scansione likers di {target!r} ({current_job})")
    post_description = ""
    nr_same_post = 0
    nr_same_posts_max = 3
    consecutive_errors = 0
    max_consecutive_errors = 3
    while True:
        try:
            flag, post_description, _, _, _, _ = PostsViewList(device)._check_if_last_post(
                post_description, current_job
            )
            has_likers, number_of_likers = PostsViewList(device)._find_likers_container()
            consecutive_errors = 0  # reset su successo
        except Exception as e:
            consecutive_errors += 1
            logger.warning(
                f"⚠️  handle_likers: eccezione durante check post di {target!r} "
                f"({consecutive_errors}/{max_consecutive_errors}): {e}"
            )
            if consecutive_errors >= max_consecutive_errors:
                logger.error(
                    f"❌ handle_likers: troppi errori consecutivi su {target!r}. Abbandono sorgente."
                )
                try:
                    device.back()
                except Exception:
                    pass
                return False
            try:
                PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
            except Exception:
                pass
            continue
        if flag:
            nr_same_post += 1
            logger.info(f"Warning: {nr_same_post}/{nr_same_posts_max} repeated posts.")
            if nr_same_post == nr_same_posts_max:
                logger.info(
                    f"Scrolled through {nr_same_posts_max} posts with same description and author. Finish.",
                    extra={"color": f"{Fore.CYAN}"},
                )
                break
        else:
            nr_same_post = 0

        _diagnostica_eta_post(device, current_job)

        if (
            has_likers
            and profile_filter.is_num_likers_in_range(number_of_likers)
            and number_of_likers != 1
        ):
            # -1 = IG non mostra il numero ("... e altri"), non e' un conteggio
            # negativo: e' il sentinella di "sconosciuto, ma piu' di 1".
            likers_label = (
                "numero sconosciuto di" if number_of_likers == -1 else f"{number_of_likers}"
            )
            logger.info(f"👍 Post di {target!r}: {likers_label} likers — apro lista.")
            try:
                PostsViewList(device).open_likers_container()
            except DeviceFacade.AppHasCrashed:
                raise
            except DeviceFacade.JsonRpcError as e:
                # I click dentro open_likers_container leggono i bounds prima di
                # toccare: se l'elemento sparisce sollevano. Proseguiamo: la
                # lista non si aprira' e il ramo qui sotto fa la recovery.
                logger.warning(
                    f"⚠️  Apertura likers fallita per elemento sparito ({e})."
                )
        else:
            if not has_likers:
                logger.info(f"⏭️  Post di {target!r}: nessun likers visibile — skip post.")
            elif number_of_likers == 1:
                logger.info(f"⏭️  Post di {target!r}: solo 1 liker — skip post.")
            else:
                logger.info(f"⏭️  Post di {target!r}: {number_of_likers} likers fuori range filtro — skip post.")
            PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
            continue

        posts_end_detector.notify_new_page()

        likes_list_view = OpenedPostView(device)._getListViewLikers()
        if likes_list_view is None:
            logger.warning(f"⚠️  Lista likers non caricata per post di {target!r}. Passo al post successivo.")
            # Il click su "likers" e' stato fatto: possiamo essere finiti su una
            # schermata a meta' (bottom sheet vuoto). Torniamo sulla lista dei
            # post prima di scrollare, come fa il ramo che i likers li itera.
            # Se il feed non si ritrova, ABBANDONIAMO la sorgente: senza questa
            # uscita il while esterno continuerebbe a scrollare a vuoto per
            # sempre (nessuna delle guardie esistenti scatta fuori dal feed:
            # nr_same_post e consecutive_errors si azzerano a ogni giro).
            if not PostsViewList(device)._ensure_on_posts_list():
                logger.error(
                    f"❌ handle_likers: lista post persa su {target!r}. Abbandono sorgente."
                )
                try:
                    device.back()
                except Exception:
                    pass
                return False
            PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
            continue
        prev_screen_iterated_likers = []

        # --- Random skip start on likers list ---
        skip_n = _get_scroll_skip_start(self.args, "likers")
        if skip_n > 0:
            logger.info(
                f"Skipping first {skip_n} likers of {target} (random start).",
                extra={"color": f"{Fore.CYAN}"},
            )
            actually_skipped = 0
            prev_first = None
            for i in range(skip_n):
                try:
                    uc = OpenedPostView(device)._getUserContainer()
                    first_uname = None
                    if uc is not None:
                        try:
                            for it in uc:
                                uname_view = OpenedPostView(device)._getUserName(it)
                                if uname_view.exists():
                                    first_uname = uname_view.get_text()
                                    break
                        except Exception:
                            pass
                    likes_list_view.scroll(Direction.DOWN)
                    random_sleep(0.3, 0.9, modulable=False)
                    if first_uname is not None and prev_first == first_uname:
                        logger.info(
                            f"Likers list didn't move while skipping (skipped {actually_skipped}/{skip_n}). Stop.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                        break
                    prev_first = first_uname
                    actually_skipped += 1
                except Exception as e:
                    logger.debug(f"Skip-start (likers) interrupted: {e}")
                    break
            logger.info(
                f"Skipped {actually_skipped} likers, starting iteration here.",
                extra={"color": f"{Fore.CYAN}"},
            )

        while True:
            logger.info("Iterate over visible likers.")
            screen_iterated_likers = []
            opened = False
            user_container = OpenedPostView(device)._getUserContainer()
            if user_container is None:
                logger.warning(f"⚠️  Lista likers scomparsa durante iterazione di {target!r}. Torno ai post.")
                device.back()
                PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
                break
            try:
                row_height, n_users = inspect_current_view(user_container)
            except EmptyList:
                logger.info(
                    "Likers view is empty (reached end of likers list). Moving on.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                device.back()
                PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
                break
            try:
                for item in user_container:
                    try:
                        cur_row_height = item.get_height()
                    except DeviceFacade.AppHasCrashed:
                        raise
                    except Exception:
                        # riga riciclata dalla lista mentre la leggevamo
                        logger.debug("Could not get item height, skipping item.")
                        continue
                    if cur_row_height < row_height:
                        continue
                    element_opened = False
                    username_view = OpenedPostView(device)._getUserName(item)
                    if not username_view.exists(Timeout.MEDIUM):
                        logger.info(
                            "Next item not found: probably reached end of the screen.",
                            extra={"color": f"{Fore.GREEN}"},
                        )
                        break

                    username = username_view.get_text(error=False)
                    if not username:
                        logger.debug("Riga senza username leggibile, la salto.")
                        continue
                    screen_iterated_likers.append(username)
                    posts_end_detector.notify_username_iterated(username)
                    can_interact = False
                    if storage.is_user_in_blacklist(username):
                        logger.info(f"@{username} is in blacklist. Skip.")
                    else:
                        (
                            interacted,
                            interacted_when,
                        ) = storage.check_user_was_interacted(username)
                        if interacted:
                            if storage.was_unfollowed_before(username):
                                logger.info(
                                    f"@{username}: previously unfollowed - will NOT be re-followed. Skip."
                                )
                            else:
                                can_reinteract = storage.can_be_reinteract(
                                    interacted_when,
                                    get_value(self.args.can_reinteract_after, None, 0),
                                )
                                logger.info(
                                    f"@{username}: already interacted on {interacted_when:%Y/%m/%d %H:%M:%S}. {'Interacting again now' if can_reinteract else 'Skip'}."
                                )
                                if can_reinteract:
                                    can_interact = True
                        else:
                            can_interact = True

                    if can_interact:
                        logger.info(
                            f"@{username}: interact",
                            extra={"color": f"{Fore.YELLOW}"},
                        )
                        element_opened = username_view.click_retry()

                        if element_opened and not interact(
                            storage=storage,
                            is_follow_limit_reached=is_follow_limit_reached,
                            username=username,
                            interaction=interaction,
                            device=device,
                            session_state=session_state,
                            current_job=current_job,
                            target=target,
                            on_interaction=on_interaction,
                        ):
                            return
                    if element_opened:
                        opened = True
                        logger.info("Back to likers list.")
                        # _back_to_list sa gia' dire se NON e' tornato alla
                        # lista, ma il valore veniva buttato via: si continuava
                        # a ciclare su `item` presi da uno schermo che non c'e'
                        # piu', toccando coordinate a caso su quello che e'
                        # rimasto davanti (il profilo). Meglio abbandonare lo
                        # schermo: il while esterno rifa' _getUserContainer(),
                        # che se siamo altrove torna None e chiude pulito.
                        if not _back_to_list(device, self.ResourceID):
                            logger.warning(
                                "Non sono tornato alla lista dei likers: "
                                "rifaccio il punto invece di iterare righe che "
                                "non sono piu' a schermo."
                            )
                            break

            except DeviceFacade.AppHasCrashed:
                raise
            except (IndexError, DeviceFacade.JsonRpcError):
                # JsonRpcError = la schermata si e' mossa sotto di noi (riga
                # riciclata, sheet chiusa). Stessa recovery del fine-schermata:
                # si rilegge la lista al giro dopo, senza bruciare un crash.
                logger.info(
                    "Cannot get next item: probably reached end of the screen.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                break
            go_back = False
            if screen_iterated_likers == prev_screen_iterated_likers:
                logger.info(
                    "Iterated exactly the same likers twice.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                go_back = True
            if go_back:
                prev_screen_iterated_likers.clear()
                prev_screen_iterated_likers += screen_iterated_likers
                logger.info(
                    f"Back to {target}'s posts list.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                device.back()
                logger.info("Going to the next post.")
                PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
                break
            if posts_end_detector.is_fling_limit_reached():
                logger.info(
                    "Reached fling limit. Fling to see other likers.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                try:
                    likes_list_view.fling(Direction.DOWN)
                except DeviceFacade.AppHasCrashed:
                    raise
                except DeviceFacade.JsonRpcError as e:
                    logger.warning(
                        f"⚠️  Lista likers sparita durante il fling ({e}). Passo al post successivo."
                    )
                    device.back()
                    PostsViewList(device)._ensure_on_posts_list()
                    PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
                    break
            else:
                logger.info(
                    "Scroll to see other likers.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                try:
                    likes_list_view.scroll(Direction.DOWN)
                except DeviceFacade.AppHasCrashed:
                    raise
                except DeviceFacade.JsonRpcError as e:
                    logger.warning(
                        f"⚠️  Lista likers sparita durante lo scroll ({e}). Passo al post successivo."
                    )
                    device.back()
                    PostsViewList(device)._ensure_on_posts_list()
                    PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
                    break

            prev_screen_iterated_likers.clear()
            prev_screen_iterated_likers += screen_iterated_likers
            if posts_end_detector.is_the_end():
                device.back()
                PostsViewList(device).swipe_to_fit_posts(SwipeTo.NEXT_POST)
                break
            if not opened:
                logger.info(
                    "All likers skipped.",
                    extra={"color": f"{Fore.GREEN}"},
                )
                posts_end_detector.notify_skipped_all()
                if posts_end_detector.is_skipped_limit_reached():
                    posts_end_detector.reset_skipped_all()
                    return


def handle_posts(
    self,
    device,
    session_state,
    target,
    current_job,
    storage,
    profile_filter,
    on_interaction,
    interaction,
    is_follow_limit_reached,
    interact_percentage,
    scraping_file,
):
    skipped_posts_limit = get_value(
        self.args.skipped_posts_limit,
        "Skipped post limit: {}",
        5,
    )
    if current_job == "feed":
        if scraping_file:
            logger.warning(
                "Scraping and interacting with own feed doesn't make any sense. Skip."
            )
            return
        nav_to_feed(device)
        count_feed_limit = get_value(
            self.args.feed,
            "Feed interact count: {}",
            10,
        )
        count = 0
        PostsViewList(device)._refresh_feed()
    elif not nav_to_hashtag_or_place(device, target, current_job):
        return

    post_description = ""
    likes_failed = 0
    nr_same_post = 0
    nr_same_posts_max = 3
    nr_consecutive_already_interacted = 0
    already_liked_count = 0
    already_liked_count_limit = 20
    post_view_list = PostsViewList(device)
    opened_post_view = OpenedPostView(device)
    # --- Random skip start on posts (hashtag/place). Disabled for feed. ---
    if current_job != "feed":
        skip_n = _get_scroll_skip_start(self.args, "posts")
        # Per sorgenti vergini (mai visitate) cappare lo skip a max 5:
        # non ha senso saltare 75 post su un hashtag mai visto prima.
        if skip_n > 0:
            try:
                rec = storage.get_explored_segments_record(current_job, target) if hasattr(storage, "get_explored_segments_record") else None
                rec_iters = rec.get("total_iterations", 0) if rec else 0
                rec_anchor = rec.get("last_anchor") if rec else None
                is_virgin = rec_iters == 0 and rec_anchor is None
                if is_virgin and skip_n > 5:
                    logger.info(
                        f"[skip-start] Prima visita a {target}: capping skip "
                        f"{skip_n} -> 5 (sorgente vergine, non ha senso saltare post non visti).",
                        extra={"color": f"{Fore.CYAN}"},
                    )
                    skip_n = 5
            except Exception as e:
                logger.debug(f"skip-start cap (posts) check failed: {e}")
        if skip_n > 0:
            logger.info(
                f"Skipping first {skip_n} posts of {target} (random start).",
                extra={"color": f"{Fore.CYAN}"},
            )
            actually_skipped = 0
            for i in range(skip_n):
                try:
                    post_view_list.swipe_to_fit_posts(SwipeTo.NEXT_POST)
                    random_sleep(0.4, 1.0, modulable=False)
                    actually_skipped += 1
                except Exception as e:
                    logger.debug(f"Skip-start (posts) interrupted: {e}")
                    break
            logger.info(
                f"Skipped {actually_skipped} posts, starting iteration here.",
                extra={"color": f"{Fore.CYAN}"},
            )
    while True:
        (
            is_same_post,
            post_description,
            username,
            is_ad,
            is_hashtag,
            has_tags,
        ) = post_view_list._check_if_last_post(post_description, current_job)
        has_likers, number_of_likers = post_view_list._find_likers_container()
        already_liked, _ = opened_post_view._is_post_liked()
        if not (is_ad or is_hashtag):
            if already_liked_count == already_liked_count_limit:
                logger.info(
                    f"Limit of {already_liked_count_limit} already liked posts limit reached, finish."
                )
                break
            if is_same_post:
                nr_same_post += 1
                logger.info(
                    f"Warning: {nr_same_post}/{nr_same_posts_max} repeated posts."
                )
                if nr_same_post == nr_same_posts_max:
                    logger.info(
                        f"Scrolled through {nr_same_posts_max} posts with same description and author. Finish."
                    )
                    break
            else:
                nr_same_post = 0
            if already_liked:
                logger.info(
                    "Post already liked, SKIP.", extra={"color": f"{Fore.CYAN}"}
                )
                already_liked_count += 1
            elif random_choice(interact_percentage):
                can_interact = False
                if storage.is_user_in_blacklist(username):
                    logger.info(f"@{username} is in blacklist. Skip.")
                else:
                    likes_in_range = profile_filter.is_num_likers_in_range(
                        number_of_likers
                    )
                    if current_job != "feed":
                        interacted, interacted_when = storage.check_user_was_interacted(
                            username
                        )
                        if interacted:
                            if storage.was_unfollowed_before(username):
                                logger.info(
                                    f"@{username}: previously unfollowed - will NOT be re-followed. Skip."
                                )
                                nr_consecutive_already_interacted += 1
                            else:
                                can_reinteract = storage.can_be_reinteract(
                                    interacted_when,
                                    get_value(self.args.can_reinteract_after, None, 0),
                                )
                                logger.info(
                                    f"@{username}: already interacted on {interacted_when:%Y/%m/%d %H:%M:%S}. {'Interacting again now' if can_reinteract else 'Skip'}."
                                )
                                if can_reinteract:
                                    can_interact = True
                                    nr_consecutive_already_interacted = 0
                                else:
                                    nr_consecutive_already_interacted += 1
                        else:
                            can_interact = True
                            nr_consecutive_already_interacted = 0
                    else:
                        can_interact = True

                if nr_consecutive_already_interacted == skipped_posts_limit:
                    logger.info(
                        f"Reached the limit of already interacted {skipped_posts_limit}. Going to the next source/job!"
                    )
                    break
                if can_interact and (likes_in_range or not has_likers):
                    logger.info(
                        f"@{username}: interact", extra={"color": f"{Fore.YELLOW}"}
                    )
                    if scraping_file is None:
                        opened_post_view.start_video()
                        if not session_state.check_limit(
                            limit_type=session_state.Limit.LIKES, output=True
                        ):
                            if has_tags:
                                post_view_list._like_in_post_view(LikeMode.SINGLE_CLICK)
                            else:
                                post_view_list._like_in_post_view(LikeMode.DOUBLE_CLICK)
                            UniversalActions.detect_block(device)
                            liked = post_view_list._check_if_liked()
                            if not liked:
                                post_view_list._like_in_post_view(
                                    LikeMode.SINGLE_CLICK, already_watched=True
                                )
                                UniversalActions.detect_block(device)
                                liked = post_view_list._check_if_liked()
                            if liked:
                                session_state.totalLikes += 1
                                if current_job == "feed":
                                    count += 1
                                    logger.info(
                                        f"Interacted feed bloggers: {count}/{count_feed_limit}"
                                    )
                                    likes_limit = self.session_state.check_limit(
                                        limit_type=self.session_state.Limit.LIKES
                                    )
                                    success_limit = self.session_state.check_limit(
                                        limit_type=self.session_state.Limit.SUCCESS
                                    )
                                    total_limit = self.session_state.check_limit(
                                        limit_type=self.session_state.Limit.TOTAL
                                    )
                                    if likes_limit or success_limit or total_limit:
                                        logger.info("Limit reached, finish.")
                                        break
                                    if count >= count_feed_limit:
                                        logger.info(
                                            f"Interacted {count} bloggers in feed, finish."
                                        )
                                        break
                            else:
                                likes_failed += 1
                    if current_job != "feed":
                        opened, _, _ = post_view_list._post_owner(
                            current_job, Owner.OPEN, username
                        )
                        if opened:
                            if not interact(
                                storage=storage,
                                is_follow_limit_reached=is_follow_limit_reached,
                                username=username,
                                interaction=interaction,
                                device=device,
                                session_state=session_state,
                                current_job=current_job,
                                target=target,
                                on_interaction=on_interaction,
                            ):
                                break
                            device.back()
            else:
                logger.info(
                    f"Skipped because your interact % is {interact_percentage}/100 and {username}'s post was unlucky!"
                )
        if likes_failed == 10:
            logger.warning("You failed to do 10 likes! Soft-ban?!")
            return
        post_view_list.swipe_to_fit_posts(SwipeTo.HALF_PHOTO)
        post_view_list.swipe_to_fit_posts(SwipeTo.NEXT_POST)
    TabBarView(device).navigateToProfile()


def handle_followers(
    self,
    device,
    session_state,
    username,
    current_job,
    storage,
    on_interaction,
    interaction,
    is_follow_limit_reached,
    scroll_end_detector,
    profile_filter=None,
):
    is_myself = username == session_state.my_username
    # A source with follow history is real (just slow to load in search); give
    # it a longer retry instead of failing fast. done==0/unknown -> fail fast.
    _stats = getattr(storage, "source_stats", None)
    has_history = bool(
        _stats is not None
        and not is_myself
        and _stats.follows_done(current_job, username) > 0
    )
    nav_ok, target_followers_count = nav_to_blogger(
        device, username, current_job, source_has_history=has_history
    )
    if not is_myself:
        _record_nav_result(storage, current_job, username, ok=nav_ok)
    if not nav_ok:
        return

    iterate_over_followers(
        self,
        device,
        interaction,
        is_follow_limit_reached,
        storage,
        on_interaction,
        is_myself,
        scroll_end_detector,
        session_state,
        current_job,
        username,
        profile_filter=profile_filter,
        target_followers_count=target_followers_count,
    )


# Attesa massima perche' le righe della lista follower mostrino il nome, e
# quante volte riprovarci prima di lasciare la sorgente.
ATTESA_NOMI_S = 15
MAX_RIPROVE_NOMI = 2


def _aspetta_nomi(device, id_nome: str) -> bool:
    """Aspetta che la lista follower mostri almeno un nome.

    Dopo lo scorrimento veloce iniziale le righe ci sono ma il nome puo' non
    esserci ancora. Fra il 15 e il 17/12 Roberto ha lasciato cosi' 7 sorgenti
    su 23 senza aprire un profilo, dopo 2-3 minuti spesi per arrivarci.
    Legge il dump e non i selettori, che a volte negano righe a schermo."""
    inizio = monotonic()
    while True:
        nodi = device.nodes_from_dump()
        if any(n["resource_id"] == id_nome and n["text"] for n in nodi):
            logger.info(
                f"Righe senza nome: i nomi sono a schermo dopo {monotonic() - inizio:.0f}s, rileggo la lista.",
                extra={"color": f"{Fore.CYAN}"},
            )
            return True
        if monotonic() - inizio >= ATTESA_NOMI_S:
            visti = sorted({n["resource_id"].split("/")[-1] for n in nodi if n["resource_id"]})
            logger.warning(f"Righe senza nome anche dopo {ATTESA_NOMI_S}s. A schermo: {visti[:25]}")
            return False
        sleep(2)


def iterate_over_followers(
    self,
    device,
    interaction,
    is_follow_limit_reached,
    storage,
    on_interaction,
    is_myself,
    scroll_end_detector,
    session_state,
    current_job,
    target,
    profile_filter=None,
    target_followers_count=None,
):
    device.find(
        resourceId=self.ResourceID.FOLLOW_LIST_CONTAINER,
        className=ClassName.LINEAR_LAYOUT,
    ).wait(Timeout.LONG)

    def scrolled_to_top():
        row_search = device.find(
            resourceId=self.ResourceID.ROW_SEARCH_EDIT_TEXT,
            className=ClassName.EDIT_TEXT,
        )
        return row_search.exists()

    # --- Resume + Skip start: avoid always analyzing the same users at top of list ---
    explored = getattr(storage, "explored_segments", None) if not is_myself else None
    resumed_from_anchor = False
    if explored is not None and _resume_enabled(self.args) and _resume_search_limit(self.args) > 0:
        try:
            cooldown = _resume_cooldown_days(self.args)
            if explored.should_resume(current_job, target, cooldown):
                anchors = explored.get_anchors_fallback(current_job, target)
                if anchors:
                    list_view = device.find(
                        resourceId=self.ResourceID.LIST,
                        className=ClassName.LIST_VIEW,
                    )
                    if list_view.exists():
                        max_scrolls = _resume_search_limit(self.args)
                        # Su liste enormi l'anchor e' sepolto troppo in profondita':
                        # il seek a scroll lenti fallisce quasi sempre e spreca
                        # minuti. Falliamo prima e lasciamo lavorare lo skip-start
                        # (ora veloce, scrolla per schermate).
                        if (
                            target_followers_count is not None
                            and target_followers_count >= 30_000
                        ):
                            max_scrolls = min(max_scrolls, 12)
                        logger.info(
                            f"[resume] Looking for last anchor of @{target} (up to {max_scrolls} scrolls). Candidates: {anchors[:3]}{'...' if len(anchors)>3 else ''}",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                        found, matched, scrolls_done = _seek_anchor_in_followers(
                            self, device, list_view, anchors, max_scrolls
                        )
                        if found:
                            logger.info(
                                f"[resume] Found anchor @{matched} after {scrolls_done} scrolls -> resuming from here.",
                                extra={"color": f"{Fore.CYAN}"},
                            )
                            explored.reset_anchor_misses(current_job, target)
                            resumed_from_anchor = True
                            # Do one extra scroll so the first iterated screen
                            # is the one AFTER the anchor position, not the
                            # screen containing the (already-seen) anchor user.
                            # This avoids the "first screen post-resume is all
                            # already-interacted" hot-zone false positive.
                            try:
                                list_view.scroll(Direction.DOWN)
                                random_sleep(0.3, 0.7, modulable=False)
                            except Exception as _se:
                                logger.debug(f"[resume] post-anchor scroll failed: {_se}")
                        else:
                            misses = explored.register_anchor_miss(
                                current_job, target
                            )
                            logger.info(
                                f"[resume] Anchor not found after {scrolls_done} scrolls (miss #{misses}). Falling back to scroll-skip-start.",
                                extra={"color": f"{Fore.CYAN}"},
                            )
            else:
                # should_resume() ha ritornato False. Due possibili cause:
                #   1) sorgente vergine (no anchor, no exhausted_at)
                #   2) sorgente esaurita ed entro il cooldown
                # Distinguiamo i due casi nel log per non confondere l'utente.
                _rec = explored._get_record(current_job, target) if hasattr(explored, "_get_record") else {}
                if _rec.get("exhausted_at"):
                    logger.info(
                        f"[resume] Source @{target} is in cooldown after exhaustion. Skipping resume.",
                        extra={"color": f"{Fore.CYAN}"},
                    )
                else:
                    logger.info(
                        f"[resume] Source @{target} has no anchor yet (virgin or reset). Falling back to scroll-skip-start.",
                        extra={"color": f"{Fore.CYAN}"},
                    )
        except Exception as e:
            logger.warning(f"[resume] Error while seeking anchor: {e}")

    if not is_myself and not resumed_from_anchor:
        skip_n = _get_scroll_skip_start(self.args, "followers")
        # Per sorgenti MAI viste prima (record vuoto), un random skip troppo
        # grande puo' portare oltre la fine della lista (rendering vuoto =
        # "no followers iterated"). Cap a 10 per il primo contatto.
        # Se la sorgente ha gia' fallito 1+ volte come "first visit empty",
        # azzera lo skip per partire dal TOP della lista.
        if skip_n > 0 and explored is not None:
            try:
                rec_iters = 0
                rec_anchor = None
                empty_visits = 0
                if hasattr(explored, "_get_record"):
                    _rec = explored._get_record(current_job, target)
                    rec_iters = int(_rec.get("total_iterations", 0))
                    rec_anchor = _rec.get("last_anchor")
                    empty_visits = int(
                        _rec.get("consecutive_empty_first_visits", 0)
                    )
                is_virgin = rec_iters == 0 and rec_anchor is None
                if is_virgin and empty_visits >= 1:
                    logger.info(
                        f"[skip-start] @{target} previously failed empty page "
                        f"x{empty_visits}: starting from TOP (skip=0).",
                        extra={"color": f"{Fore.CYAN}"},
                    )
                    skip_n = 0
                elif is_virgin and skip_n > 10:
                    capped = min(skip_n, 10)
                    logger.info(
                        f"[skip-start] First time on @{target}: capping skip "
                        f"{skip_n} -> {capped} to avoid overshooting list end.",
                        extra={"color": f"{Fore.CYAN}"},
                    )
                    skip_n = capped
                elif not is_virgin and rec_anchor is None:
                    # Anchor miss: anchor was reset after consecutive misses.
                    # The source has been visited before but the previous anchor
                    # username disappeared (user deleted/blocked/left followers).
                    # Use half the configured skip to land roughly mid-list without
                    # risking "List didn't move" on short followers lists.
                    halved = max(10, skip_n // 2)
                    if halved < skip_n:
                        logger.info(
                            f"[skip-start] @{target} anchor reset (missed too many times): "
                            f"halving skip {skip_n} -> {halved} to avoid overshooting.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                        skip_n = halved
            except Exception as e:
                logger.debug(f"first-time skip cap check failed: {e}")
        if skip_n > 0:
            list_view = device.find(
                resourceId=self.ResourceID.LIST, className=ClassName.LIST_VIEW
            )
            if list_view.exists():
                logger.info(
                    f"Skipping first {skip_n} followers of @{target} (random start).",
                    extra={"color": f"{Fore.CYAN}"},
                )
                actually_skipped = 0
                prev_first_username = None
                # IMPORTANTE: scrollare per SCHERMATE, non per follower. Ogni
                # scroll avanza ~una schermata (= users_per_screen follower),
                # NON un singolo follower. Il vecchio loop faceva skip_n scroll
                # (1 follower == 1 scroll) -> saltava ~6x troppi e sprecava
                # minuti (113 -> 113 scroll -> ~7 min). Ora: ~ceil(skip_n/screen).
                try:
                    _probe = device.find(
                        resourceIdMatches=self.ResourceID.USER_LIST_CONTAINER
                    )
                    _, users_per_screen = inspect_current_view(_probe)
                except Exception:
                    users_per_screen = 0
                if not users_per_screen or users_per_screen < 1:
                    users_per_screen = 6  # default ragionevole per la lista follower IG
                scrolls_needed = max(
                    1, (skip_n + users_per_screen - 1) // users_per_screen
                )
                done_scrolls = 0
                for i in range(scrolls_needed):
                    try:
                        user_list = device.find(
                            resourceIdMatches=self.ResourceID.USER_LIST_CONTAINER,
                        )
                        first_username = None
                        try:
                            for it in user_list:
                                uname_view = it.child(index=1).child(index=0).child()
                                if uname_view.exists():
                                    first_username = uname_view.get_text()
                                    break
                        except Exception:
                            pass
                        list_view.scroll(Direction.DOWN)
                        random_sleep(0.3, 0.9, modulable=False)
                        done_scrolls += 1
                        if (
                            first_username is not None
                            and prev_first_username == first_username
                        ):
                            logger.info(
                                f"List didn't move while skipping (~{actually_skipped}/{skip_n}). Stop.",
                                extra={"color": f"{Fore.CYAN}"},
                            )
                            break
                        prev_first_username = first_username
                        actually_skipped += users_per_screen
                    except Exception as e:
                        logger.debug(f"Skip-start interrupted: {e}")
                        break
                logger.info(
                    f"Skipped ~{actually_skipped} followers in {done_scrolls} scrolls, "
                    "starting iteration here.",
                    extra={"color": f"{Fore.CYAN}"},
                )

    # --- Hot-zone state ---
    hz_screens_threshold, hz_flings_per_jump, hz_max_jumps = _hot_zone_params(
        self.args
    )

    # --- Large-target early-break ---
    # Su profili molto grossi (>= 30k follower) la lista contiene migliaia di
    # utenti gia' processati nelle sessioni precedenti; scrollare per ore per
    # trovare il prossimo fresh user e' uno spreco di tempo e aumenta la
    # superficie anti-ban (azioni a vuoto). Comprimiamo le soglie hot-zone
    # cosi' il bot abbandona la sorgente DOPO MENO schermate vuote e passa al
    # prossimo blogger della lista, dove probabilmente trovera' yield > 0.
    LARGE_TARGET_THRESHOLD = 15_000  # [yield-tune v3] da 30k: anche le medie 15-30k
    # (es. liste sature di already-interacted/unfollowed, basso rendimento e costose
    # da scrollare) vengono abbandonate prima invece di consumare la sessione.
    HUGE_TARGET_THRESHOLD = 100_000
    is_large_target = (
        target_followers_count is not None
        and target_followers_count >= LARGE_TARGET_THRESHOLD
    )
    is_huge_target = (
        target_followers_count is not None
        and target_followers_count >= HUGE_TARGET_THRESHOLD
    )
    if is_huge_target:
        # 100k+ : taglia ancora di piu' (basta 1 schermata vuota + 1 jump)
        original = (hz_screens_threshold, hz_max_jumps)
        hz_screens_threshold = max(1, min(hz_screens_threshold, 1))
        hz_max_jumps = max(1, min(hz_max_jumps, 1))
        logger.info(
            f"[large-target] @{target} ha {target_followers_count:,} follower "
            f"(>= {HUGE_TARGET_THRESHOLD:,}): comprimo hot-zone "
            f"screens_threshold {original[0]}->{hz_screens_threshold}, "
            f"max_jumps {original[1]}->{hz_max_jumps} per abbandonare prima.",
            extra={"color": f"{Fore.CYAN}"},
        )
    elif is_large_target:
        # 30k-100k : compressione moderata
        original = (hz_screens_threshold, hz_max_jumps)
        hz_screens_threshold = max(1, min(hz_screens_threshold, 2))
        hz_max_jumps = max(1, min(hz_max_jumps, 2))
        logger.info(
            f"[large-target] @{target} ha {target_followers_count:,} follower "
            f"(>= {LARGE_TARGET_THRESHOLD:,}): comprimo hot-zone "
            f"screens_threshold {original[0]}->{hz_screens_threshold}, "
            f"max_jumps {original[1]}->{hz_max_jumps} per abbandonare prima.",
            extra={"color": f"{Fore.CYAN}"},
        )

    hot_zone_enabled = (
        not is_myself
        and hz_screens_threshold > 0
        and hz_flings_per_jump > 0
    )
    consecutive_zero_fresh = 0
    jumps_done = 0
    # Track how many screens contain ONLY permanently-skipped users (unfollowed,
    # blacklisted). These do not count toward the hot-zone "already interacted"
    # detection — they are structurally unavoidable and will always be there.
    screen_permanent_skip_count = 0
    # Quante volte di fila si e' dovuto "recuperare" la lista con uno swipe a
    # mano. Serve un tetto: quel ramo faceva `continue` senza contatore, e se a
    # schermo resta qualcosa che espone un id/list ma NON e' la lista follower
    # (la schermata di ricerca, per dire) il ciclo gira all'infinito a ~3
    # secondi per giro, senza interagire con nessuno. E' il candidato migliore
    # per le ore a zero interazioni: il log continua a scorrere, quindi nemmeno
    # il rilevatore di stallo del watchdog se ne accorge.
    recuperi_swipe = 0
    riprove_nomi = 0
    MAX_RECUPERI_SWIPE = 8

    while True:
        logger.info("Iterate over visible followers.")
        screen_iterated_followers = []
        screen_skipped_followers_count = 0
        screen_fresh_count = 0
        screen_permanent_skips = 0  # unfollowed / blacklisted on this screen
        righe_senza_nome = 0
        scroll_end_detector.notify_new_page()
        user_list = device.find(
            resourceIdMatches=self.ResourceID.USER_LIST_CONTAINER,
        )
        try:
            row_height, n_users = inspect_current_view(user_list)
        except EmptyList:
            # Vista senza utenti: tipicamente abbiamo scrollato/skippato oltre
            # la fine di una lista followers molto corta (es. profilo con 7
            # follower e skip-start di 10). NON è un errore fatale: trattiamo
            # come "fine lista" lasciando user_list vuoto, così il for-loop non
            # itera e il flusso ricade nel ramo "No followers were iterated,
            # finish" in fondo al while (che marca la sorgente come esaurita).
            logger.info(
                "Current view has no users (likely scrolled past the end of a "
                "short follower list). Finishing this source gracefully.",
                extra={"color": f"{Fore.GREEN}"},
            )
            row_height, n_users, user_list = 0, 0, []
        try:
            for item in user_list:
                try:
                    cur_row_height = item.get_height()
                except Exception:
                    logger.debug("Could not get item height, skipping item.")
                    continue
                if cur_row_height < row_height:
                    continue
                # Prima per resource-id, poi per posizione. La catena
                # child(index=1).child(index=0).child() dipende da come
                # l'istanza di uiautomator numera i figli: sull'emulatore del
                # profilo personale restituiva "non esiste" su OGNI riga, con
                # un albero identico a quello dell'altro emulatore dove invece
                # funzionava. Risultato: 4 sorgenti su 4 "vuote" e zero azioni.
                # L'id follow_list_username e' lo stesso su entrambi.
                user_name_view = item.child(
                    resourceId=self.ResourceID.FOLLOW_LIST_USERNAME
                )
                if not user_name_view.exists():
                    user_info_view = item.child(index=1)
                    user_name_view = user_info_view.child(index=0).child()
                if not user_name_view.exists():
                    # Una riga senza username NON implica "fine lista": dopo uno
                    # skip profondo o un anchor-miss, la prima riga visibile puo'
                    # essere parziale/sticky. Saltiamo SOLO questa riga e
                    # proviamo le successive visibili, invece di abortire l'intera
                    # schermata. Era la causa di "0 iterated -> exhausted" su
                    # sorgenti enormi (@leonardopratoo 9k, @vecchi_mattia 293k):
                    # dopo lo skip la 1a riga falliva e bruciavamo la sorgente.
                    logger.debug(
                        "Item without username (partial/sticky row), skip it."
                    )
                    righe_senza_nome += 1
                    continue

                username = user_name_view.get_text(error=False)
                if not username:
                    logger.debug("Riga senza username leggibile, la salto.")
                    continue
                screen_iterated_followers.append(username)
                scroll_end_detector.notify_username_iterated(username)

                # --- Pre-flight username filter (no profile open) ---
                if profile_filter is not None:
                    pre_skip = profile_filter.pre_filter_username(username)
                    if pre_skip:
                        logger.info(
                            f"@{username} pre-filter skip: {pre_skip}.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                        screen_skipped_followers_count += 1
                        continue

                can_interact = False
                if storage.is_user_in_blacklist(username):
                    logger.info(f"@{username} is in blacklist. Skip.")
                    screen_skipped_followers_count += 1
                    screen_permanent_skips += 1
                else:
                    interacted, interacted_when = storage.check_user_was_interacted(
                        username
                    )
                    if interacted:
                        if storage.was_unfollowed_before(username):
                            logger.info(
                                f"@{username}: previously unfollowed - will NOT be re-followed. Skip."
                            )
                            screen_skipped_followers_count += 1
                            # Permanently unavailable: does NOT drive hot-zone
                            screen_permanent_skips += 1
                        else:
                            can_reinteract = storage.can_be_reinteract(
                                interacted_when,
                                get_value(self.args.can_reinteract_after, None, 0),
                            )
                            logger.info(
                                f"@{username}: already interacted on {interacted_when:%Y/%m/%d %H:%M:%S}. {'Interacting again now' if can_reinteract else 'Skip'}."
                            )
                            if can_reinteract:
                                can_interact = True
                            else:
                                screen_skipped_followers_count += 1
                    else:
                        can_interact = True
                        screen_fresh_count += 1

                if can_interact:
                    logger.info(
                        f"@{username}: interact", extra={"color": f"{Fore.YELLOW}"}
                    )
                    element_opened = user_name_view.click_retry()

                    if element_opened:
                        if not interact(
                            storage=storage,
                            is_follow_limit_reached=is_follow_limit_reached,
                            username=username,
                            interaction=interaction,
                            device=device,
                            session_state=session_state,
                            current_job=current_job,
                            target=target,
                            on_interaction=on_interaction,
                        ):
                            # Session limit reached mid-screen: save the last
                            # interacted username as anchor so next session
                            # resumes from here (not just from end of screen).
                            if (
                                not is_myself
                                and explored is not None
                                and _resume_enabled(self.args)
                            ):
                                try:
                                    explored.set_anchor(current_job, target, username)
                                    logger.debug(
                                        f"[resume] Saved mid-screen anchor @{username} before session end."
                                    )
                                except Exception as _ae:
                                    logger.debug(f"set_anchor (mid-screen) failed: {_ae}")
                            return
                    if element_opened:
                        logger.info("Back to followers list")
                        if not _back_to_list(device, self.ResourceID):
                            logger.warning(
                                "Non sono tornato alla lista dei follower: "
                                "rifaccio il punto invece di iterare righe che "
                                "non sono piu' a schermo."
                            )
                            break

        except DeviceFacade.AppHasCrashed:
            raise
        except (IndexError, DeviceFacade.JsonRpcError):
            # JsonRpcError = riga riciclata dalla lista mentre la leggevamo:
            # chiudiamo la schermata e la rileggiamo, senza bruciare un crash.
            logger.info(
                "Cannot get next item: probably reached end of the screen.",
                extra={"color": f"{Fore.GREEN}"},
            )

        # --- Hot-zone detector: troppi schermi consecutivi senza utenti FRESH ---
        if hot_zone_enabled and len(screen_iterated_followers) > 0:
            if screen_fresh_count == 0:
                # Distinguish: screen with ONLY permanently-skipped users
                # (previously unfollowed / blacklisted) is not a "hot zone" —
                # it is a structural dead zone that exists in every pass and does
                # not indicate we're stuck in a recently-interacted region.
                # Only count screens where the skips are "already interacted"
                # (temporary) as hot-zone evidence.
                transient_skips = screen_skipped_followers_count - screen_permanent_skips
                all_permanent = (
                    screen_permanent_skips == len(screen_iterated_followers)
                    or (screen_permanent_skips > 0 and transient_skips == 0)
                )
                if all_permanent:
                    logger.debug(
                        f"[hot-zone] Screen has only permanently-skipped users "
                        f"({screen_permanent_skips} unfollowed/blacklisted). "
                        f"Not counting toward hot-zone."
                    )
                else:
                    consecutive_zero_fresh += 1
                    logger.info(
                        f"[hot-zone] No fresh users on this screen ({consecutive_zero_fresh}/{hz_screens_threshold}).",
                        extra={"color": f"{Fore.CYAN}"},
                    )
            else:
                if consecutive_zero_fresh > 0 or jumps_done > 0:
                    logger.info(
                        f"[hot-zone] Fresh users found ({screen_fresh_count}). Reset hot-zone counters.",
                        extra={"color": f"{Fore.CYAN}"},
                    )
                consecutive_zero_fresh = 0
                jumps_done = 0

            if consecutive_zero_fresh >= hz_screens_threshold:
                if jumps_done >= hz_max_jumps:
                    logger.info(
                        f"[hot-zone] Already attempted {jumps_done} jumps on @{target} without finding fresh users. Abandoning source.",
                        extra={"color": f"{Fore.CYAN}"},
                    )
                    if (
                        explored is not None
                        and _resume_enabled(self.args)
                        and len(screen_iterated_followers) > 0
                    ):
                        try:
                            explored.set_anchor(
                                current_job, target, screen_iterated_followers[-1]
                            )
                        except Exception as e:
                            logger.debug(f"set_anchor (hot-zone abandon) failed: {e}")
                    return
                jumps_done += 1
                logger.info(
                    f"[hot-zone] Hot zone detected: doing {hz_flings_per_jump} flings to escape (jump {jumps_done}/{hz_max_jumps}).",
                    extra={"color": f"{Fore.CYAN}"},
                )
                lv = device.find(
                    resourceId=self.ResourceID.LIST,
                    className=ClassName.LIST_VIEW,
                )
                # exists(MEDIUM), non exists(): mentre Instagram carica la
                # pagina successiva della lista il contenitore sparisce per
                # un attimo. Con il controllo istantaneo i 6 fling venivano
                # saltati in blocco (1 secondo in tutto nel log), la
                # schermata riletta era la stessa e la sorgente abbandonata.
                if lv.exists(Timeout.MEDIUM):
                    for _f in range(hz_flings_per_jump):
                        try:
                            lv.fling(Direction.DOWN)
                            random_sleep(0.5, 1.0, modulable=False)
                        except Exception as e:
                            logger.debug(f"[hot-zone] fling interrupted: {e}")
                            break
                consecutive_zero_fresh = 0
                # Salta la logica scroll standard: ricomincia il while con la
                # nuova posizione di lista raggiunta dai fling.
                continue

        # Salva l'ultimo username della schermata come anchor (resume).
        if (
            not is_myself
            and explored is not None
            and _resume_enabled(self.args)
            and len(screen_iterated_followers) > 0
        ):
            try:
                explored.set_anchor(
                    current_job, target, screen_iterated_followers[-1]
                )
            except Exception as e:
                logger.debug(f"set_anchor failed: {e}")

        if is_myself and scrolled_to_top():
            logger.info("Scrolled to top, finish.", extra={"color": f"{Fore.GREEN}"})
            return
        elif len(screen_iterated_followers) > 0:
            riprove_nomi = 0
            load_more_button = device.find(
                resourceId=self.ResourceID.ROW_LOAD_MORE_BUTTON
            )
            load_more_button_exists = load_more_button.exists()

            if scroll_end_detector.is_the_end():
                if (
                    not is_myself
                    and explored is not None
                    and _resume_enabled(self.args)
                ):
                    try:
                        marked = explored.mark_exhausted(current_job, target)
                        if marked:
                            logger.info(
                                f"[resume] @{target} list exhausted -> marked. Will be skipped for cooldown.",
                                extra={"color": f"{Fore.CYAN}"},
                            )
                    except Exception as e:
                        logger.debug(f"mark_exhausted failed: {e}")
                return

            need_swipe = screen_skipped_followers_count == len(
                screen_iterated_followers
            )
            list_view = device.find(
                resourceId=self.ResourceID.LIST, className=ClassName.LIST_VIEW
            )
            # stessa cosa: la lista "sparisce" per un attimo quando Instagram
            # carica altre righe; un controllo istantaneo la dava per persa e
            # chiudeva la sorgente dopo UN profilo (12 volte in un pomeriggio)
            if list_view.exists(Timeout.MEDIUM):
                # lista vista dal selettore: il recupero e' riuscito, si
                # riparte da zero
                recuperi_swipe = 0
            else:
                # Il selettore nega la lista, ma l'albero completo la riporta?
                # E' il caso visto in smoke: nessun back da fare, la lista e'
                # li'. Si scrolla a mano dentro i suoi bounds e si rilegge la
                # schermata al giro successivo del while. (Se invece siamo
                # rimasti sul profilo, _list_in_dump dice None: li' l'unica
                # cosa giusta e' il back.)
                nodi = device.nodes_from_dump()
                b = _list_in_dump(device, self.ResourceID, nodi)
                if b is not None:
                    logger.warning(
                        "[recover] List not seen by the selector but present in the "
                        f"hierarchy dump at {b}: swiping manually instead of pressing back."
                    )
                    recuperi_swipe += 1
                    if recuperi_swipe > MAX_RECUPERI_SWIPE:
                        logger.warning(
                            f"[recover] {recuperi_swipe} recuperi a vuoto di fila su "
                            "questa sorgente: quello che vedo non e' la lista "
                            "follower. Chiudo la sorgente invece di continuare a "
                            "scorrere il nulla.",
                            extra={"color": f"{Fore.YELLOW}"},
                        )
                        return
                    x = (b["left"] + b["right"]) // 2
                    device.swipe_points(x, b["bottom"] - 120, x, b["top"] + 120)
                    random_sleep(2, 3, modulable=False)
                    continue
                logger.error(
                    "Cannot find the list of followers. Trying to press back again. "
                    f"[{device.screen_summary(nodi)}]"
                )
                # UN SOLO back non basta: sullo stesso emulatore i tap si
                # perdono di continuo (vedi i timeout di adb nel log del
                # 03/09), e un indietro non registrato faceva buttare via
                # l'INTERA sorgente, cioe' decine di profili gia' filtrati.
                # Se ne provano fino a tre, controllando dopo ognuno.
                lista_ricomparsa = False
                for tentativo in (1, 2, 3):
                    device.back()
                    list_view = device.find(
                        resourceId=self.ResourceID.LIST,
                        className=ClassName.LIST_VIEW,
                    )
                    # Dopo il back la lista puo' metterci qualche secondo a
                    # ricomparire, e il selettore puo' negarla anche quando
                    # c'e' (dj.lug, rb.coach 22/08: back dal profilo, lista a
                    # schermo, controllo istantaneo fallito, sorgente chiusa
                    # dopo 8 profili). Si aspetta, e si guarda l'albero
                    # completo.
                    if list_view.exists(Timeout.MEDIUM):
                        lista_ricomparsa = True
                        break
                    if _list_in_dump(device, self.ResourceID, device.nodes_from_dump()) is not None:
                        logger.warning(
                            "[recover] List back on screen (seen in the hierarchy "
                            "dump): resuming the iteration."
                        )
                        random_sleep(2, 3, modulable=False)
                        lista_ricomparsa = True
                        break
                    # Se siamo usciti da Instagram, altri back peggiorano:
                    # ci porterebbero fuori dall'app invece che indietro.
                    try:
                        corrente = device.deviceV2.app_current().get("package")
                        if corrente != device.app_id:
                            logger.warning(
                                "[recover] Instagram non e' piu' in primo piano "
                                f"(ora c'e' {corrente}): smetto di premere indietro."
                            )
                            break
                    except Exception as e:
                        logger.debug(f"[recover] app_current non leggibile: {e}")
                    logger.debug(
                        f"[recover] lista ancora assente dopo il back #{tentativo}."
                    )
                if lista_ricomparsa:
                    continue

            # Se la lista NON c'e' nemmeno dopo il back (tipico quando le storie
            # hanno spostato la view), NON scrollare una lista morta: era la
            # causa del crash JsonRpcError "scrollToEnd su UiSelector ... id/list".
            # Chiudiamo la sorgente in modo pulito, senza crashare la sessione.
            if not list_view.exists():
                logger.warning(
                    "[recover] Lista follower introvabile anche dopo back: "
                    "chiudo la sorgente senza crash.",
                    extra={"color": f"{Fore.YELLOW}"},
                )
                return

            if is_myself:
                logger.info("Need to scroll now", extra={"color": f"{Fore.GREEN}"})
                list_view.scroll(Direction.UP)
            else:
                pressed_retry = False
                if load_more_button_exists:
                    retry_button = load_more_button.child(
                        className=ClassName.IMAGE_VIEW,
                        descriptionMatches=case_insensitive_re("Retry"),
                    )
                    if retry_button.exists():
                        random_sleep()
                        """It exist but can disappear without pressing on it"""
                        if retry_button.exists():
                            logger.info('Press "Load" button and wait few seconds.')
                            retry_button.click_retry()
                            random_sleep(5, 10, modulable=False)
                            pressed_retry = True

                if need_swipe and not pressed_retry:
                    scroll_end_detector.notify_skipped_all()
                    if scroll_end_detector.is_skipped_limit_reached():
                        return
                    if scroll_end_detector.is_fling_limit_reached():
                        logger.info(
                            "Limit of all followers skipped reached, let's fling.",
                            extra={"color": f"{Fore.GREEN}"},
                        )
                        list_view.fling(Direction.DOWN)
                    else:
                        logger.info(
                            "All followers skipped, let's scroll.",
                            extra={"color": f"{Fore.GREEN}"},
                        )
                        list_view.scroll(Direction.DOWN)
                else:
                    logger.info("Need to scroll now", extra={"color": f"{Fore.GREEN}"})
                    list_view.scroll(Direction.DOWN)
        elif righe_senza_nome and riprove_nomi < MAX_RIPROVE_NOMI:
            riprove_nomi += 1
            if not _aspetta_nomi(device, self.ResourceID.FOLLOW_LIST_USERNAME):
                # Uno scorrimento all'indietro fa ridisegnare le righe.
                device.find(
                    resourceId=self.ResourceID.LIST, className=ClassName.LIST_VIEW
                ).scroll(Direction.UP)
        else:
            logger.info(
                "No followers were iterated, finish.",
                extra={"color": f"{Fore.GREEN}"},
            )
            # Una sorgente con MOLTI follower non puo' essere "esaurita" da una
            # singola schermata vuota: dopo uno skip profondo / anchor-miss la
            # prima schermata puo' arrivare vuota per un glitch di rendering.
            # NON marcare esaurito: preserva la sorgente e riprovala la prossima
            # sessione (altrimenti bruciamo blogger da 9k/293k follower con 0
            # interazioni, per giorni di cooldown).
            if (
                target_followers_count is not None
                and target_followers_count >= 2000
            ):
                logger.info(
                    f"[empty-page] @{target} ha {target_followers_count:,} "
                    "follower: schermata vuota trattata come glitch, NON marco "
                    "esaurito (riprovo la prossima sessione).",
                    extra={"color": f"{Fore.CYAN}"},
                )
                return
            if (
                not is_myself
                and explored is not None
                and _resume_enabled(self.args)
            ):
                try:
                    # Tracker per sorgenti vergini che continuano a fallire
                    # con empty page: dopo N fallimenti consecutivi, marcamo
                    # exhausted comunque (non esistono utenti scrollabili).
                    rec_iters = 0
                    if hasattr(explored, "_get_record"):
                        _rec = explored._get_record(current_job, target)
                        rec_iters = int(_rec.get("total_iterations", 0))
                    if rec_iters == 0 and hasattr(
                        explored, "mark_first_visit_empty"
                    ):
                        empty_count = explored.mark_first_visit_empty(
                            current_job, target
                        )
                        logger.info(
                            f"[empty-page] @{target} virgin source empty page "
                            f"#{empty_count}/3.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                        if empty_count >= 3:
                            # 3 fallimenti consecutivi su sorgente vergine =
                            # blogger fantasma (lista followers inaccessibile)
                            explored.mark_exhausted(
                                current_job, target, force=True
                            )
                            # mark_exhausted con iters==0 e' bloccato dal guard.
                            # Forziamo settando direttamente exhausted_at.
                            try:
                                _rec["exhausted_at"] = (
                                    __import__("datetime").datetime.now().isoformat(
                                        timespec="seconds"
                                    )
                                )
                                explored._flush()
                            except Exception:
                                pass
                            logger.info(
                                f"[empty-page] @{target} reached 3 empty "
                                f"failures: marked exhausted (ghost blogger).",
                                extra={"color": f"{Fore.CYAN}"},
                            )
                            return

                    marked = explored.mark_exhausted(
                        current_job, target, force=True
                    )
                    if marked:
                        logger.info(
                            f"[resume] @{target} reached empty page -> marked exhausted.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                    else:
                        logger.info(
                            f"[resume] @{target} empty page rejected by guard. "
                            f"Source preserved for next session.",
                            extra={"color": f"{Fore.CYAN}"},
                        )
                except Exception as e:
                    logger.debug(f"mark_exhausted failed: {e}")
            return
