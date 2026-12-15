import logging
import uuid
from datetime import datetime, timedelta
from enum import Enum, auto
from json import JSONEncoder

from GramAddict.core.utils import get_value

logger = logging.getLogger(__name__)


def _safe_int(val, default=0):
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


class SessionState:
    id = None
    args = {}
    my_username = None
    my_posts_count = None
    my_followers_count = None
    my_following_count = None
    totalInteractions = {}
    successfulInteractions = {}
    totalFollowed = {}
    totalLikes = 0
    totalComments = 0
    totalPm = 0
    totalWatched = 0
    totalUnfollowed = 0
    removedMassFollowers = []
    totalScraped = 0
    totalCrashes = 0
    startTime = None
    finishTime = None

    def __init__(self, configs):
        self.id = str(uuid.uuid4())
        self.args = configs.args
        self.my_username = None
        self.my_posts_count = None
        self.my_followers_count = None
        self.my_following_count = None
        self.totalInteractions = {}
        self.successfulInteractions = {}
        self.totalFollowed = {}
        self.totalLikes = 0
        self.totalComments = 0
        self.totalPm = 0
        self.totalWatched = 0
        self.totalUnfollowed = 0
        self.removedMassFollowers = []
        self.totalScraped = {}
        self.totalCrashes = 0
        self.startTime = datetime.now()
        self.finishTime = None
        self._budget = None
        self._budget_salvato = {}

    def add_interaction(self, source, succeed, followed, scraped):
        if self.totalInteractions.get(source) is None:
            self.totalInteractions[source] = 1
        else:
            self.totalInteractions[source] += 1

        if self.successfulInteractions.get(source) is None:
            self.successfulInteractions[source] = 1 if succeed else 0
        else:
            if succeed:
                self.successfulInteractions[source] += 1

        if self.totalFollowed.get(source) is None:
            self.totalFollowed[source] = 1 if followed else 0
        else:
            if followed:
                self.totalFollowed[source] += 1
        if self.totalScraped.get(source) is None:
            self.totalScraped[source] = 1 if scraped else 0
            self.successfulInteractions[source] = 1 if scraped else 0
        else:
            if scraped:
                self.totalScraped[source] += 1
                self.successfulInteractions[source] += 1

    def set_limits_session(
        self,
    ):
        """set the limits for current session"""
        self.args.current_likes_limit = get_value(
            self.args.total_likes_limit, None, 300
        )
        self.args.current_follow_limit = get_value(
            self.args.total_follows_limit, None, 50
        )
        self.args.current_unfollow_limit = get_value(
            self.args.total_unfollows_limit, None, 50
        )
        self.args.current_comments_limit = get_value(
            self.args.total_comments_limit, None, 10
        )
        self.args.current_pm_limit = get_value(self.args.total_pm_limit, None, 10)
        self.args.current_watch_limit = get_value(
            self.args.total_watches_limit, None, 50
        )
        self.args.current_success_limit = get_value(
            self.args.total_successful_interactions_limit, None, 100
        )
        self.args.current_total_limit = get_value(
            self.args.total_interactions_limit, None, 1000
        )
        self.args.current_scraped_limit = get_value(
            self.args.total_scraped_limit, None, 200
        )
        self.args.current_crashes_limit = get_value(
            self.args.total_crashes_limit, None, 5
        )

    def apply_daily_budget(self, daily_budget) -> None:
        """Clip per-session limits to whatever remains of the daily caps.

        Called *after* :meth:`set_limits_session`. If a daily cap is reached,
        the corresponding ``current_*_limit`` is forced to 0, which makes the
        existing session-level checks short-circuit naturally (no follow / like
        / etc.) without changing the rest of GramAddict's flow.

        Parameters
        ----------
        daily_budget : DailyBudget
            Persistent counter loaded from ``accounts/<user>/daily_budget.json``.
        """
        if daily_budget is None:
            return
        self._budget = daily_budget

        caps = {
            "follows": _safe_int(getattr(self.args, "daily_follows_cap", 0)),
            "likes": _safe_int(getattr(self.args, "daily_likes_cap", 0)),
            "unfollows": _safe_int(getattr(self.args, "daily_unfollows_cap", 0)),
            "comments": _safe_int(getattr(self.args, "daily_comments_cap", 0)),
            "pms": _safe_int(getattr(self.args, "daily_pm_cap", 0)),
        }
        # If user disabled all caps, nothing to do.
        if not any(v > 0 for v in caps.values()):
            return

        mapping = {
            "follows": "current_follow_limit",
            "likes": "current_likes_limit",
            "unfollows": "current_unfollow_limit",
            "comments": "current_comments_limit",
            "pms": "current_pm_limit",
        }

        logger.info("[daily-budget] Today's usage so far:")
        for action, cap in caps.items():
            used = daily_budget.used(action)
            if cap <= 0:
                logger.info(f"  - {action:<10} {used} (no daily cap)")
                continue
            remaining = max(0, cap - used)
            attr = mapping[action]
            session_lim = _safe_int(getattr(self.args, attr, 0))
            new_lim = min(session_lim, remaining) if session_lim else remaining
            new_lim = max(0, new_lim)
            setattr(self.args, attr, str(new_lim))
            mark = "REACHED" if remaining == 0 else "OK"
            logger.info(
                f"  - {action:<10} {used}/{cap}  remaining={remaining}  "
                f"session_limit {session_lim} -> {new_lim}  [{mark}]"
            )

    def salva_budget(self, fine_sessione=False) -> None:
        """Scrive in daily_budget.json le azioni fatte dall'ultimo salvataggio.

        Prima si scriveva solo a fine sessione: se il processo moriva a meta',
        quelle azioni non risultavano e il riavvio automatico ripartiva con il
        tetto giornaliero quasi intero.
        """
        if self._budget is None:
            return
        totali = {
            "followed": sum(self.totalFollowed.values()),
            "liked": self.totalLikes,
            "unfollowed": self.totalUnfollowed,
            "commented": self.totalComments,
            "pm": self.totalPm,
        }
        nuove = {k: v - self._budget_salvato.get(k, 0) for k, v in totali.items()}
        if fine_sessione or any(nuove.values()):
            self._budget.add_session_totals(**nuove, fine_sessione=fine_sessione)
            self._budget_salvato = totali

    def check_limit(self, limit_type=None, output=False):
        """Returns True if limit reached - else False"""
        # Si passa di qui prima di ogni nuova azione: e' il punto unico in cui
        # quelle gia' fatte si possono mettere al sicuro.
        self.salva_budget()
        limit_type = SessionState.Limit.ALL if limit_type is None else limit_type
        # check limits
        total_likes = self.totalLikes >= int(self.args.current_likes_limit)
        total_followed = sum(self.totalFollowed.values()) >= int(
            self.args.current_follow_limit
        )
        total_unfollowed = self.totalUnfollowed >= int(self.args.current_unfollow_limit)
        total_comments = self.totalComments >= int(self.args.current_comments_limit)
        total_pm = self.totalPm >= int(self.args.current_pm_limit)
        total_watched = self.totalWatched >= int(self.args.current_watch_limit)
        total_successful = sum(self.successfulInteractions.values()) >= int(
            self.args.current_success_limit
        )
        total_interactions = sum(self.totalInteractions.values()) >= int(
            self.args.current_total_limit
        )

        total_scraped = sum(self.totalScraped.values()) >= int(
            self.args.current_scraped_limit
        )

        total_crashes = self.totalCrashes >= int(self.args.current_crashes_limit)

        session_info = [
            "Checking session limits:",
            f"- Total Likes:\t\t\t\t{'Limit Reached' if total_likes else 'OK'} ({self.totalLikes}/{self.args.current_likes_limit})",
            f"- Total Comments:\t\t\t\t{'Limit Reached' if total_comments else 'OK'} ({self.totalComments}/{self.args.current_comments_limit})",
            f"- Total PM:\t\t\t\t\t{'Limit Reached' if total_pm else 'OK'} ({self.totalPm}/{self.args.current_pm_limit})",
            f"- Total Followed:\t\t\t\t{'Limit Reached' if total_followed else 'OK'} ({sum(self.totalFollowed.values())}/{self.args.current_follow_limit})",
            f"- Total Unfollowed:\t\t\t\t{'Limit Reached' if total_unfollowed else 'OK'} ({self.totalUnfollowed}/{self.args.current_unfollow_limit})",
            f"- Total Watched:\t\t\t\t{'Limit Reached' if total_watched else 'OK'} ({self.totalWatched}/{self.args.current_watch_limit})",
            f"- Real Interactions (like/follow/cmt/dm):\t{'Limit Reached' if total_successful else 'OK'} ({sum(self.successfulInteractions.values())}/{self.args.current_success_limit})",
            f"- Profiles Visited (visits, also skipped):\t{'Limit Reached' if total_interactions else 'OK'} ({sum(self.totalInteractions.values())}/{self.args.current_total_limit})",
            f"- Total Crashes:\t\t\t\t{'Limit Reached' if total_crashes else 'OK'} ({self.totalCrashes}/{self.args.current_crashes_limit})",
            f"- Total Successful Scraped Users:\t\t{'Limit Reached' if total_scraped else 'OK'} ({sum(self.totalScraped.values())}/{self.args.current_scraped_limit})",
        ]

        if limit_type == SessionState.Limit.ALL:
            if output is not None:
                if output:
                    for line in session_info:
                        logger.info(line)
                else:
                    for line in session_info:
                        logger.debug(line)

            return (
                total_likes
                and self.args.end_if_likes_limit_reached
                or total_followed
                and self.args.end_if_follows_limit_reached
                or total_watched
                and self.args.end_if_watches_limit_reached
                or total_comments
                and self.args.end_if_comments_limit_reached
                or total_pm
                and self.args.end_if_pm_limit_reached,
                total_unfollowed,
                total_interactions or total_successful or total_scraped,
            )

        elif limit_type == SessionState.Limit.LIKES:
            if output:
                logger.info(session_info[1])
            else:
                logger.debug(session_info[1])
            return total_likes

        elif limit_type == SessionState.Limit.COMMENTS:
            if output:
                logger.info(session_info[2])
            else:
                logger.debug(session_info[2])
            return total_comments

        elif limit_type == SessionState.Limit.PM:
            if output:
                logger.info(session_info[3])
            else:
                logger.debug(session_info[3])
            return total_pm

        elif limit_type == SessionState.Limit.FOLLOWS:
            if output:
                logger.info(session_info[4])
            else:
                logger.debug(session_info[4])
            return total_followed

        elif limit_type == SessionState.Limit.UNFOLLOWS:
            if output:
                logger.info(session_info[5])
            else:
                logger.debug(session_info[5])
            return total_unfollowed

        elif limit_type == SessionState.Limit.WATCHES:
            if output:
                logger.info(session_info[6])
            else:
                logger.debug(session_info[6])
            return total_watched

        elif limit_type == SessionState.Limit.SUCCESS:
            if output:
                logger.info(session_info[7])
            else:
                logger.debug(session_info[7])
            return total_successful

        elif limit_type == SessionState.Limit.TOTAL:
            if output:
                logger.info(session_info[8])
            else:
                logger.debug(session_info[8])
            return total_interactions

        elif limit_type == SessionState.Limit.CRASHES:
            if output:
                logger.info(session_info[9])
            else:
                logger.debug(session_info[9])
            return total_crashes

        elif limit_type == SessionState.Limit.SCRAPED:
            if output:
                logger.info(session_info[10])
            else:
                logger.debug(session_info[10])
            return total_scraped

    @staticmethod
    def inside_working_hours(working_hours, delta_sec):
        def time_in_range(start, end, x):
            if start <= end:
                return start <= x <= end
            else:
                return start <= x or x <= end

        in_range = False
        time_left_list = []
        current_time = datetime.now()
        delta = timedelta(seconds=delta_sec)
        for n in working_hours:
            today = current_time.strftime("%Y-%m-%d")
            inf_value = f"{n.split('-')[0]} {today}"
            inf = datetime.strptime(inf_value, "%H.%M %Y-%m-%d") + delta
            sup_value = f"{n.split('-')[1]} {today}"
            sup = datetime.strptime(sup_value, "%H.%M %Y-%m-%d") + delta
            if sup - inf + timedelta(minutes=1) == timedelta(
                days=1
            ) or sup - inf + timedelta(minutes=1) == timedelta(days=0):
                logger.debug("Whole day mode.")
                return True, 0
            if time_in_range(inf.time(), sup.time(), current_time.time()):
                in_range = True
                return in_range, 0
            else:
                time_left = inf - current_time
                if time_left >= timedelta(0):
                    time_left_list.append(time_left)
                else:
                    time_left_list.append(time_left + timedelta(days=1))

        return (
            in_range,
            min(time_left_list) if len(time_left_list) > 1 else time_left_list[0],
        )

    @staticmethod
    def seconds_to_window_end(working_hours, delta_sec):
        """Secondi che mancano alla fine della finestra di working-hours in
        cui siamo ADESSO (con lo stesso delta usato da inside_working_hours),
        oppure None se non siamo in nessuna finestra o se il config e' in
        modalita' "tutto il giorno". Serve a fare UNA sessione per finestra:
        se la sessione finisce prima (limiti raggiunti) il bot aspetta la
        finestra successiva invece di ricominciare nella stessa."""
        now = datetime.now()
        delta = timedelta(seconds=delta_sec)
        today = now.strftime("%Y-%m-%d")
        for n in working_hours:
            inf = datetime.strptime(f"{n.split('-')[0]} {today}", "%H.%M %Y-%m-%d") + delta
            sup = datetime.strptime(f"{n.split('-')[1]} {today}", "%H.%M %Y-%m-%d") + delta
            if sup - inf + timedelta(minutes=1) in (timedelta(days=1), timedelta(days=0)):
                return None
            if sup < inf:
                # finestra a cavallo della mezzanotte (es. 22.40-00.06)
                if now >= inf:
                    sup += timedelta(days=1)
                elif now <= sup:
                    inf -= timedelta(days=1)
                else:
                    continue
            if inf <= now <= sup:
                return (sup - now).total_seconds()
        return None

    def is_finished(self):
        return self.finishTime is not None

    class Limit(Enum):
        ALL = auto()
        LIKES = auto()
        COMMENTS = auto()
        PM = auto()
        FOLLOWS = auto()
        UNFOLLOWS = auto()
        WATCHES = auto()
        SUCCESS = auto()
        TOTAL = auto()
        SCRAPED = auto()
        CRASHES = auto()


class SessionStateEncoder(JSONEncoder):
    def default(self, session_state: SessionState):
        return {
            "id": session_state.id,
            "total_interactions": sum(session_state.totalInteractions.values()),
            "successful_interactions": sum(
                session_state.successfulInteractions.values()
            ),
            "total_followed": sum(session_state.totalFollowed.values()),
            "total_likes": session_state.totalLikes,
            "total_comments": session_state.totalComments,
            "total_pm": session_state.totalPm,
            "total_watched": session_state.totalWatched,
            "total_unfollowed": session_state.totalUnfollowed,
            "total_scraped": session_state.totalScraped,
            "start_time": str(session_state.startTime),
            "finish_time": str(session_state.finishTime),
            "args": session_state.args.__dict__,
            "profile": {
                "posts": session_state.my_posts_count,
                "followers": session_state.my_followers_count,
                "following": session_state.my_following_count,
            },
        }
