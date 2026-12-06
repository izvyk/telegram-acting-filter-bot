"""Two Telegram clients in one process.

- `user`: a Telegram account logged in on the server (`casting-filter login`).
  Ideally a separate reader account that joins the actor's shared folder; it
  can also be the actor's own account, then the folder is simply his.
- `bot`: the actor's bot. Talks only to him: his profile, the link to his
  folder, and the castings that may fit.

Leaning towards sending: a missed casting is worse than an extra message.
"""

import asyncio
import datetime as dt
import getpass
import hashlib
import html
import logging
import os
import re
import signal
import sys
import time
from dataclasses import dataclass, field

import openai
from telethon import TelegramClient, errors, events, functions, types, utils
from telethon.sessions import SQLiteSession

from .config import Config
from .llm import Classifier
from .store import Store

log = logging.getLogger("casting_filter")

# How the session shows up in the account's Settings → Devices.
USER_DEVICE = {"device_model": "Casting filter", "system_version": "NixOS", "app_version": "0.1"}
# Telethon's default gives up after 5 reconnects a second apart and stays
# disconnected: a 5-minute home internet outage would kill both clients.
# Retry forever instead, every 5 s. raise_last_call_error: after its own
# retries Telethon otherwise raises a bare ValueError instead of the
# ServerError it got, and that would count against the post.
RECONNECT = {"connection_retries": None, "retry_delay": 5, "raise_last_call_error": True}
SESSION_SAVE_INTERVAL = 3600  # s; see QuietSession

POLL_INTERVAL = 300  # s
CATCHUP_HOURS = 24  # on the very first run only
CHANNELS_REFRESH = 600  # s between re-reads of the folder
FETCH_LIMIT = 200  # messages per channel per poll
MAX_AGE = 3 * 86400  # s; older posts are skipped (e.g. after the server was off)
MIN_TEXT = 15  # chars; shorter posts without photos are chatter ("+", "спасибо")
PHOTO_TEXT_DEDUP = 200  # chars; a photo post's text this long identifies the casting
MAX_ATTEMPTS = 3  # counted failures per post, then it's sent unchecked (see give_up)
HOLD_MAX = 6 * 3600  # s; a post failing this long while others work is sent unchecked
MAX_FAILS_PER_POLL = 3  # failed posts per channel per poll; the rest wait for the next poll
MAX_IMAGES = 3  # per post, for the model
MAX_PHOTO_BYTES = 1_000_000  # the largest JPEG size of a photo we download
EXCERPT = 900  # chars of the post quoted in the bot's message
MAX_REASON = 500  # chars of the model's reason; a message may have 4096
AUTH_CHECK_TIMEOUT = 15  # s; /start and /status don't wait longer
NOTIFY_TIMEOUT = 60  # s; a message to the owner that takes longer counts as not sent
TG_CONCURRENCY = 3  # parallel history requests
LLM_CONCURRENCY = 4
# Failed classifications in a poll with none good, after which the model
# isn't asked again until the next poll: a model that hangs (~9 min a
# request) would otherwise hold the poll, and his warning, for an hour.
LLM_BREAKER = 4
# s of polls that didn't read everything before the owner is told; short
# outages (home internet, a model hiccup) pass by themselves.
TROUBLE_WARN = 1800
# s without progress in a running poll before it counts as stuck. Telethon
# waits forever for an unreachable DC; one model request takes up to ~9 min.
STUCK = 900

# A shared folder link: https://t.me/addlist/<slug> or tg://addlist?slug=<slug>
ADDLIST = re.compile(r"(?:t\.me/addlist/|tg://addlist\?slug=)([\w-]+)")

COMMANDS = [
    ("profile", "Показать или изменить профиль"),
    ("status", "Что происходит"),
]

HELP = """\
Я смотрю каналы из твоей папки и присылаю кастинги, которые могут тебе подойти \
по твоему профилю. Если сомневаюсь — тоже присылаю.

/profile — показать профиль; /profile и текст — заменить его
/status — что происходит
Ссылка на папку — смотреть эту папку"""

PROFILE_HOWTO = """\
Пришли /profile и дальше текст целиком, своими словами. Я учитываю только то, что \
в нём написано, и ничего не додумываю. В первую очередь напиши:
• пол, возраст (реальный и игровой), рост, внешность, типаж;
• в каком городе ищешь кастинги и готов ли ездить в другие;
• что присылать не надо (например, массовку или бесплатные съёмки).
Можно добавить навыки, опыт и всё, что поможет отбору. Например:

/profile Парень, 20 лет, играю 18–25. Рост 180, шатен, карие глаза, славянская \
внешность. Ищу кастинги в Москве и Подмосковье, в другие города не езжу. \
Умею кататься на скейте, английский B2. Массовку не присылай."""

FOLDER_HOWTO = """\
Пришли ссылку на папку с каналами кастингов. В Telegram: Настройки → Папки → \
твоя папка → «Поделиться папкой» → «Создать ссылку». Ссылка выглядит так: \
t.me/addlist/… Каналы, которые ты потом добавишь в папку, я подхвачу сам."""

NOT_CONNECTED = (
    "Я сейчас не подключён к Telegram, поэтому не вижу каналы. "
    "Напиши тому, кто держит сервер."
)

# What the owner is told when posts are not being checked. He doesn't see
# the server's log: he hears of every lasting problem, once per kind of
# problem, and the technical detail goes along for whoever fixes it. These
# headlines are also the keys of what he was told (trouble_told).
LLM_DOWN = (
    "Модель, которая проверяет посты, сейчас не работает, поэтому новые посты я "
    "пока не проверяю. Напиши тому, кто держит сервер."
)
TROUBLE_PART = "Что-то сломалось: часть постов я сейчас не проверяю. Напиши тому, кто держит сервер."
TROUBLE_ALL = "Что-то сломалось: я сейчас вообще не проверяю посты. Напиши тому, кто держит сервер."
FOLDER_GONE = "Я больше не вижу твою папку. Пришли ссылку на неё ещё раз."
FOLDER_EMPTY = (
    "В твоей папке нет ни одного канала, который я могу читать. "
    "Добавь в неё каналы или пришли ссылку на другую папку."
)
NOT_LOST = f"Посты не потеряются, если всё заработает в течение {MAX_AGE // 86400} дней."
RECOVERED = "Всё снова работает. Отложенные посты проверяю."
UNBLOCKED = (
    "Ты меня разблокировал. Пока я был заблокирован, кастинги не приходили: "
    "сейчас проверю отложенные посты."
)

# LLM errors that concern every post and won't go away on retry: key, balance, model name.
LLM_FATAL_STATUS = (401, 402, 403, 404)


class QuietSession(SQLiteSession):
    """Telethon's SQLite session, written to disk only when it matters.

    Telethon commits the session every minute whether anything changed or
    not (it rewrites its own entry with a new timestamp): two clients, a
    journal and an fsync each time came to about 1 GB a day on btrfs. Here
    the session table (auth key, DC) is committed at once, the rest (update
    state, cached entities) at most every SESSION_SAVE_INTERVAL and on a
    clean stop, when disconnect() closes the session. After a crash the bot
    catches up from an older update state, so it may answer an owner's
    message from the last hour a second time.
    """

    def __init__(self, path: str | None = None):
        # The default: SQLiteSession.clone() calls the class without arguments.
        self._saved_at = time.monotonic()
        super().__init__(path)

    def _update_session_table(self) -> None:
        super()._update_session_table()
        self._commit()

    def save(self) -> None:
        if time.monotonic() - self._saved_at >= SESSION_SAVE_INTERVAL:
            self._commit()

    def _commit(self) -> None:
        if self._conn is not None:
            self._conn.commit()
        self._saved_at = time.monotonic()


@dataclass
class Post:
    """One channel post; an album is one post."""

    peer: int
    entity: object
    msg_ids: list[int] = field(default_factory=list)
    date: dt.datetime | None = None
    text: str = ""
    photos: list = field(default_factory=list)
    # Original of a forward: the same casting reposted from another channel.
    fwd_key: str | None = None


def _text_hash(text: str) -> str | None:
    t = text.lower()
    t = re.sub(r"https?://\S+|t\.me/\S+|@\w+", " ", t)
    t = re.sub(r"\W+", " ", t).strip()
    # Short texts ("Актуально!", "+") would collide across unrelated posts.
    if len(t) < 40:
        return None
    return "t:" + hashlib.sha256(t.encode()).hexdigest()


def _group(peer: int, entity, msgs) -> list[Post]:
    posts: list[Post] = []
    albums: dict[int, Post] = {}
    for m in msgs:
        if getattr(m, "action", None):  # service message
            continue
        if m.grouped_id and m.grouped_id in albums:
            post = albums[m.grouped_id]
        else:
            post = Post(peer, entity, date=m.date)
            posts.append(post)
            if m.grouped_id:
                albums[m.grouped_id] = post
        post.msg_ids.append(m.id)
        if m.raw_text:
            post.text = f"{post.text}\n\n{m.raw_text}".strip()
        # Real photos only: Message.photo also returns link-preview images,
        # whose download may be a whole video.
        if isinstance(m.media, types.MessageMediaPhoto) and m.media.photo:
            post.photos.append(m)
        fwd = m.fwd_from
        if post.fwd_key is None and fwd and fwd.from_id and fwd.channel_post:
            post.fwd_key = f"f:{utils.get_peer_id(fwd.from_id)}:{fwd.channel_post}"
    return [p for p in posts if p.photos or len(p.text) >= MIN_TEXT]


def _keys(post: Post) -> list[str]:
    """Dedup keys: the post itself, the original of a forward, the text."""
    keys = [f"f:{post.peer}:{post.msg_ids[0]}"]
    if post.fwd_key:
        keys.append(post.fwd_key)
    # Image castings often share a short boilerplate caption that says
    # nothing about which casting it is; a long text does.
    if not post.photos or len(post.text) >= PHOTO_TEXT_DEDUP:
        if text_key := _text_hash(post.text):
            keys.append(text_key)
    return keys


def _photo_size(photo) -> str | None:
    """Type of the largest JPEG size up to MAX_PHOTO_BYTES, else the smallest one.

    Never Telethon's default: that picks the largest of all sizes, which for
    a photo with an animation is an mp4.
    """
    sizes = []
    for s in photo.sizes or []:
        if isinstance(s, types.PhotoSize):
            sizes.append((s.size, s.type))
        elif isinstance(s, types.PhotoSizeProgressive) and s.sizes:
            sizes.append((max(s.sizes), s.type))
    if not sizes:
        return None
    fitting = [x for x in sizes if x[0] <= MAX_PHOTO_BYTES]
    return (max(fitting) if fitting else min(sizes))[1]


def _link(entity, msg_id: int) -> str | None:
    name = getattr(entity, "username", None)
    if not name:
        name = next((u.username for u in getattr(entity, "usernames", None) or [] if u.active), None)
    if name:
        return f"https://t.me/{name}/{msg_id}"
    if isinstance(entity, types.Channel):
        return f"https://t.me/c/{entity.id}/{msg_id}"  # works for members
    return None


def _title(title) -> str:
    # Folder titles are TextWithEntities in newer layers, plain str in older ones.
    return getattr(title, "text", title) or ""


def _describe(e: BaseException | None) -> str:
    """An error, short, for the owner to pass on."""
    if e is None:
        return "unknown error"
    return f"{type(e).__name__}: {e}"[:300]


def _ago(seconds: float) -> str:
    minutes = int(seconds) // 60
    if minutes < 120:
        return f"{minutes} мин"
    if minutes < 48 * 60:
        return f"{minutes // 60} ч"
    return f"{minutes // 1440} дн"


# A channel that some poll could not check: its title, whether it could
# not be read at all (else a post in it is held), and the error.
Failed = dict[int, tuple[str, bool, BaseException]]
MAX_LISTED = 10


def _channel_lines(failed: Failed) -> str:
    lines = [
        f"«{title}»: " + (
            "не получается его читать. Если канал больше не нужен, убери его из папки."
            if unread else "в нём есть пост, который не получается проверить."
        )
        for title, unread, _ in list(failed.values())[:MAX_LISTED]
    ]
    if len(failed) > MAX_LISTED:
        lines.append(f"И ещё каналов: {len(failed) - MAX_LISTED}.")
    return "\n".join(lines)


def _channel_details(failed: Failed) -> str:
    return "; ".join(f"{peer}: {_describe(e)}" for peer, (_, _, e) in list(failed.items())[:MAX_LISTED])


class ModelSkipped(Exception):
    """The model was not asked: it failed on everything else this poll."""


def _per_post_error(e: BaseException) -> bool:
    """Whether the error may be this one post's fault, rather than an outage.

    Outages (network, rate limits, server errors, bad key or balance, Telegram
    flood waits or a revoked session) hold every post back until they pass.
    Anything else counts against the post.
    """
    if isinstance(e, ModelSkipped):
        return False
    if isinstance(e, (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)):
        return False
    if isinstance(e, openai.APIStatusError) and e.status_code in LLM_FATAL_STATUS:
        return False
    if isinstance(e, (errors.FloodWaitError, errors.UnauthorizedError, errors.ServerError,
                      errors.TimedOutError, errors.AuthKeyError, errors.AuthKeyNotFound,
                      ConnectionError, OSError, asyncio.TimeoutError)):
        return False
    return True


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(cfg.state_dir / "state.db")
        self.llm = Classifier(cfg)
        # catch_up: the owner's messages sent while the service was down
        # (deploy, reboot, login) are handled after the start, not dropped.
        self.bot = TelegramClient(
            QuietSession(str(cfg.state_dir / "bot")), cfg.api_id, cfg.api_hash,
            catch_up=True, **RECONNECT,
        )
        # Reads channel history by polling; its updates are not needed.
        self.user = TelegramClient(
            QuietSession(str(cfg.state_dir / "user")), cfg.api_id, cfg.api_hash,
            **USER_DEVICE, **RECONNECT,
        )
        self.tg_sem = asyncio.Semaphore(TG_CONCURRENCY)
        self.llm_sem = asyncio.Semaphore(LLM_CONCURRENCY)
        self.wake = asyncio.Event()

        # The folder as last read.
        self.channels: dict[int, object] = {}
        self.channels_at = 0.0
        self.folder_missing = False
        # Joining the channels added to the folder failed at the last refresh.
        self.folder_error: Exception | None = None
        # Channels in the folder that can't be read (closed, deleted).
        self.unreadable = 0

        # The last poll that read every channel.
        self.last_ok_poll: float | None = None
        # What the last incomplete poll ran into, for /status. When the trouble
        # started and what the owner was told are kept in the store, so even
        # a crash loop gets reported.
        self.trouble: str | None = None
        # The running poll, for the watchdog (progress_at is monotonic).
        self.poll_task: asyncio.Task | None = None
        self.poll_started = 0.0
        self.progress_at = 0.0
        self.stage = ""
        self.stuck_cancelled = False
        # A channel returned a full page: there's more to read next poll.
        self.poll_backlog = False
        # poll_failed and poll_ok run from the poll loop and the watchdog.
        self.trouble_lock = asyncio.Lock()
        # Messages to the owner still on their way, by key (see notify).
        self.sending: dict[str, asyncio.Future] = {}
        # This poll's classifications: tell a model outage from a bad post.
        self.poll_llm_ok = 0
        self.poll_llm_fail = 0
        self.poll_llm_error: BaseException | None = None
        # Channels whose history this poll could read at all.
        self.poll_read_ok = 0
        self.poll_read: set[int] = set()
        # Channels the last poll could not check (for /status), and since
        # when each has failed poll after poll (a single failure is a hiccup).
        self.failed_channels: Failed = {}
        self.fail_since: dict[int, float] = {}
        # Which channels a trouble message still on its way names (see poll_failed).
        self.sending_channels: dict[str, set[int]] = {}
        # Whether the model's last answer was a good one (None: not asked yet).
        self.llm_last_ok: bool | None = None
        # Polls in a row in which the model answered 401/402/403/404.
        self.llm_fatal_polls = 0
        # When a post was last classified and dealt with: proof that the
        # model and Telegram work (see give_up).
        self.handled_at = 0.0
        # Sending to the owner failed because he blocked the bot.
        self.owner_blocked = False
        # Posts older than MAX_AGE when first seen, not yet reported to him;
        # the number in the message on its way, and which message that is.
        # Kept in the store too: the posts are marked as counted there.
        self.skipped_old = int(self.store.get("skipped_old") or 0)
        self.skipped_pending: int | None = None
        self.skipped_batch = 0

        self.stopping = False
        self.poller: asyncio.Task | None = None
        self.poller_failed = False
        self.watchdog_task: asyncio.Task | None = None
        # Dedup keys of posts being classified right now, in any channel.
        self.inflight: set[str] = set()
        # Per post (peer, msg_id): counted failures and the time of the
        # first one; a restart just allows a few more.
        self.attempts: dict[tuple[int, int], tuple[int, float]] = {}
        # Verdicts of posts whose delivery failed: not asked of the model again.
        self.verdicts: dict[tuple[int, int], object] = {}

    @property
    def owner(self) -> int:
        return self.cfg.owner_id

    @property
    def profile(self) -> str | None:
        return self.store.get("profile")

    @property
    def folder_id(self) -> int | None:
        value = self.store.get("folder_id")
        return int(value) if value else None

    def progress(self) -> None:
        # Monotonic: a clock step (NTP after boot) must not look like a hang.
        self.progress_at = time.monotonic()

    async def authorized(self) -> bool:
        """Whether the reader account's session works right now.

        Asks Telegram every time: Telethon's is_user_authorized() keeps its
        first answer, so a session revoked later (Devices, or the account
        gone) would still count as logged in.

        During a network outage this waits until Telegram is reachable.
        """
        try:
            if not self.user.is_connected():
                await self.user.connect()
            await self.user(functions.updates.GetStateRequest())
        except (errors.UnauthorizedError, errors.AuthKeyError, errors.AuthKeyNotFound):
            return False
        return True

    async def authorized_now(self) -> bool | None:
        """authorized() for the owner's commands: None if it can't be told
        right now (no answer within AUTH_CHECK_TIMEOUT, or another error)."""
        check = asyncio.ensure_future(self.authorized())
        # On a timeout it finishes in the background; retrieve its exception
        # so asyncio doesn't log it as never retrieved.
        check.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            return await asyncio.wait_for(asyncio.shield(check), AUTH_CHECK_TIMEOUT)
        except asyncio.TimeoutError:
            return None
        except Exception as e:
            log.warning("reader account check failed: %r", e)
            return None

    # Messages to the owner

    async def notify(self, key: str, text: str, **kwargs) -> None:
        """Send a message to the owner; raises if it wasn't delivered.

        Gives up waiting after NOTIFY_TIMEOUT (Telethon would wait for an
        unreachable DC forever) but never sends the same message twice: a
        request can't be taken back from Telethon's queue, it goes out once
        the connection is back. So the send stays pending under its key,
        and the next call for that key waits for the same one.
        """
        send = self.sending.get(key)
        if send is None:
            send = asyncio.ensure_future(self.bot.send_message(self.owner, text, **kwargs))
            # Its error is read below, or never if nobody asks again.
            send.add_done_callback(lambda t: t.cancelled() or t.exception())
            self.sending[key] = send
        done, _ = await asyncio.wait({send}, timeout=NOTIFY_TIMEOUT)
        if not done:
            raise TimeoutError(f"not delivered within {NOTIFY_TIMEOUT} s, still trying")
        self.sending.pop(key, None)
        try:
            send.result()
        except (errors.UserIsBlockedError, errors.InputUserDeactivatedError):
            self.owner_blocked = True
            raise
        self.owner_blocked = False

    async def tell(self, key: str, text: str) -> bool:
        try:
            await self.notify(key, text, parse_mode=None)
        except Exception as e:
            log.warning("could not tell the owner %s: %r", key, e)
            return False
        return True

    def _went_out(self, prefix: str) -> bool:
        """Whether a message whose key starts with prefix went out after
        nobody waited for it any more, or is still on its way (Telethon
        sends it once it can). Forgets those messages: they count as sent."""
        found = False
        for key, send in list(self.sending.items()):
            if key.startswith(prefix) and (not send.done() or (not send.cancelled() and send.exception() is None)):
                found = True
                del self.sending[key]
        return found

    def _told(self) -> set[str]:
        return set(filter(None, (self.store.get("trouble_told") or "").split("\n")))

    def record_trouble(self, detail: str, since: float) -> float:
        """Note that posts aren't all being checked; returns when that began."""
        self.trouble = detail
        self.failed_channels = {}
        start = self.store.get("trouble_since")
        if start is None:
            start = str(since)
            self.store.set("trouble_since", start)
        return float(start)

    async def poll_failed(self, headline: str, detail: str, urgent: bool = False,
                          since: float | None = None, not_lost: bool = True,
                          channels: Failed | None = None) -> None:
        """A poll that didn't read everything; posts wait for the next one.

        Until the next poll that reads every channel (poll_ok), the owner
        hears of each kind of problem (headline) once: at once if it is
        urgent (needs someone to act), else once the trouble has lasted
        TROUBLE_WARN. If the message can't be sent, the next call tries again.

        channels: the ones that failed, named so that he can act (one that
        can't be read may just be removed from the folder). Each is named
        once; one that starts failing later is told on its own once it has
        failed poll after poll for TROUBLE_WARN.
        """
        async with self.trouble_lock:  # the watchdog may call this too
            old = self.store.get("trouble_since")
            if old is not None and self._went_out(f"recovered:{old}"):
                # "All works again" is on its way, late: that episode is
                # over, this is a new one, told anew.
                self.store.delete("trouble_since")
                self.store.delete("trouble_told")
            start = self.record_trouble(detail, since if since is not None else time.time())
            self.failed_channels = channels or {}
            now = time.time()
            told = self._told()
            fresh = {p: c for p, c in self.failed_channels.items() if f"channel:{p}" not in told}
            if headline in told:
                fresh = {p: c for p, c in fresh.items() if now - self.fail_since.get(p, now) >= TROUBLE_WARN}
                if not fresh:
                    return
                named = sum(t.startswith("channel:") for t in told)
                key = f"trouble:{start}:{headline}:{named}"
                text = (
                    "Ещё не проверяю посты из каналов:\n" + _channel_lines(fresh)
                    + f"\n\nДля того, кто держит сервер: {_channel_details(fresh)}"
                )
            else:
                if not urgent and now - start < TROUBLE_WARN:
                    return
                key = f"trouble:{start}:{headline}"
                text = (
                    headline + (f" {NOT_LOST}" if not_lost else "")
                    + (f"\n\nКаналы:\n{_channel_lines(fresh)}" if fresh else "")
                    + "\n\nДля того, кто держит сервер: "
                    + (_channel_details(fresh) if fresh else detail)
                )
            # A message still on its way (see notify) is waited for, not
            # rewritten: what counts as told is the channels it names.
            if key not in self.sending:
                self.sending_channels[key] = set(fresh)
            if await self.tell(key, text):
                told.add(headline)
                told.update(f"channel:{p}" for p in self.sending_channels.pop(key, set(fresh)))
                self.store.set("trouble_told", "\n".join(sorted(told)))

    async def poll_ok(self) -> None:
        """A poll that read every channel: the trouble, if any, is over."""
        async with self.trouble_lock:
            self.last_ok_poll = time.time()
            self.trouble = None
            self.failed_channels = {}
            self.sending_channels.clear()
            start = self.store.get("trouble_since")
            if start is None:
                return
            # A trouble message that went out late, or is still on its way
            # (sent once the connection was back), was told all the same.
            told = self._went_out(f"trouble:{start}:") or bool(self._told())
            if told and not await self.tell(f"recovered:{start}", RECOVERED):
                return
            self.store.delete("trouble_since")
            self.store.delete("trouble_told")

    async def tell_folder_state(self) -> None:
        """Problems with some channels of the folder. They don't keep the
        other channels from being read, so they're told on their own."""
        if self.folder_error is None:
            since = self.store.get("folder_error_since")
            if since is not None:
                # Told also if the message went out late or is on its way.
                told = self._went_out(f"folder_error:{since}") or self.store.get("told_folder_error")
                if told and not await self.tell(
                    f"folder_fixed:{since}", "Каналы, которые добавили в папку, подключил: их тоже смотрю."
                ):
                    return
                self.store.delete("folder_error_since")
                self.store.delete("told_folder_error")
        else:
            # A failed join may be a hiccup that the next refresh gets over:
            # told only once it has lasted TROUBLE_WARN.
            since = self.store.get("folder_error_since")
            if since is not None and self._went_out(f"folder_fixed:{since}"):
                # "Fixed" is on its way, late: this is a new failure.
                self.store.delete("folder_error_since")
                self.store.delete("told_folder_error")
                since = None
            if since is None:
                since = str(time.time())
                self.store.set("folder_error_since", since)
            if (not self.store.get("told_folder_error")
                    and time.time() - float(since) >= TROUBLE_WARN
                    and await self.tell(
                        f"folder_error:{since}",
                        "Не получилось подключить каналы, которые добавили в папку: их я пока не смотрю, "
                        "а посты, которые выйдут в них до подключения, не увижу. "
                        "Напиши тому, кто держит сервер.\n\n"
                        f"Для него: {_describe(self.folder_error)}",
                    )):
                self.store.set("told_folder_error", "1")
        told = int(self.store.get("told_unreadable") or 0)
        if self.unreadable > told:
            if await self.tell(
                f"unreadable:{self.unreadable}",
                f"Каналов в папке, которые я не могу читать (закрыты или удалены): {self.unreadable}. "
                "Остальные смотрю.",
            ):
                self.store.set("told_unreadable", str(self.unreadable))
        elif self.unreadable < told:
            self.store.set("told_unreadable", str(self.unreadable))

    async def tell_skipped_old(self) -> None:
        self.store.set("skipped_old", str(self.skipped_old))  # no write if unchanged
        if self.skipped_pending is None:
            # Once the backlog is read: one message with the total, not one per page.
            if not self.skipped_old or self.poll_backlog:
                return
            self.skipped_pending = self.skipped_old
            self.skipped_batch += 1
        n = self.skipped_pending
        if await self.tell(
            f"skipped:{self.skipped_batch}",
            f"Постов, которые я не успел проверить, пока не работал, и которые уже старше "
            f"{MAX_AGE // 86400} дней: {n}. Их я пропустил.",
        ):
            self.skipped_old -= n
            self.skipped_pending = None
            self.store.set("skipped_old", str(self.skipped_old))

    # Startup and shutdown

    async def start(self) -> None:
        # Before start(): with catch_up the messages missed while down may
        # arrive right after the login.
        self.bot.add_event_handler(
            self.on_message, events.NewMessage(incoming=True, func=lambda e: e.is_private)
        )
        await self.bot.start(bot_token=self.cfg.bot_token)

        # systemctl stop: disconnect cleanly, so the sessions get saved.
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop)
        # Nothing that talks to the reader account's DC before this: if it
        # is unreachable, the poll hangs, and the watchdog notices.
        self.poller = asyncio.create_task(self.poll_loop())
        self.poller.add_done_callback(self._poller_done)
        self.watchdog_task = asyncio.create_task(self.watchdog())
        try:
            try:
                await self.bot(
                    functions.bots.SetBotCommandsRequest(
                        scope=types.BotCommandScopeDefault(),
                        lang_code="",
                        commands=[types.BotCommand(c, d) for c, d in COMMANDS],
                    )
                )
                me = await self.bot.get_me()
                log.info("bot @%s up, owner %s", me.username, self.owner)
            except asyncio.CancelledError:
                # stop() disconnected the bot under the request: a clean stop.
                if not self.stopping:
                    raise
            except Exception:
                # Only the command menu and a log line: not worth a restart loop.
                log.exception("bot setup failed, carrying on")
            try:
                await self.bot.run_until_disconnected()
            except (asyncio.CancelledError, ConnectionError):
                # Stopped before or during its first request: a clean stop.
                if not self.stopping:
                    raise
        finally:
            self.stopping = True
            tasks = [t for t in (self.poller, self.watchdog_task) if t is not None]
            for t in tasks:
                t.cancel()
            for t in tasks:
                try:
                    await t
                except BaseException:
                    pass
            await self.bot.disconnect()
            await self.user.disconnect()
            self.store.close()
        if self.poller_failed:
            raise SystemExit(1)  # systemd restarts the service

    def stop(self) -> None:
        log.info("stopping")
        self.stopping = True
        # The poller first: a poll finishing against a disconnected bot
        # would record trouble that isn't there.
        for t in (self.poller, self.watchdog_task):
            if t is not None:
                t.cancel()
        asyncio.ensure_future(self.bot.disconnect())

    def _poller_done(self, task: asyncio.Task) -> None:
        # poll_loop never returns by itself and handles its own errors; if
        # it ends anyway, the bot would only look alive: restart.
        if self.stopping:
            return
        error = None if task.cancelled() else task.exception()
        log.error("the poll loop has stopped (%r), restarting", error or "cancelled")
        self.poller_failed = True
        asyncio.ensure_future(self._poller_died(error))

    async def _poller_died(self, error: BaseException | None) -> None:
        # Recorded as trouble, so a loop of such restarts reaches the owner.
        try:
            await asyncio.wait_for(
                self.poll_failed(TROUBLE_ALL, f"the poll loop stopped: {_describe(error)}"), 2 * NOTIFY_TIMEOUT
            )
        except Exception:
            log.exception("could not record the stopped poll loop")
        finally:
            self.stop()

    async def watchdog(self) -> None:
        """A poll that hangs never fails by itself (Telethon waits for an
        unreachable DC forever): recorded as trouble after STUCK, so he
        hears of it after TROUBLE_WARN, and cancelled after 2 * STUCK, so the
        next poll tries afresh."""
        while True:
            await asyncio.sleep(60)
            try:
                task = self.poll_task
                if task is None or task.done():
                    continue
                stalled = time.monotonic() - self.progress_at
                if stalled < STUCK:
                    continue
                await self.poll_failed(
                    TROUBLE_ALL, f"no progress for {_ago(stalled)} while {self.stage}",
                    since=time.time() - stalled,
                )
                if stalled >= 2 * STUCK and task is self.poll_task and not task.done():
                    log.warning("poll stuck for %s while %s: cancelling it", _ago(stalled), self.stage)
                    self.stuck_cancelled = True
                    task.cancel()
            except Exception:
                log.exception("watchdog")

    # Bot: messages from the owner

    async def on_message(self, ev) -> None:
        if ev.sender_id != self.owner:
            log.info("message from %s, who is not the owner", ev.sender_id)
            return
        text = (ev.raw_text or "").strip()
        m = re.match(r"^(/\w+)(?:@\w+)?\s*(.*)$", text, re.S)
        cmd, arg = (m.group(1).lower(), m.group(2).strip()) if m else ("", "")
        try:
            if cmd == "/profile":
                await self.cmd_profile(ev, arg)
            elif cmd == "/status":
                await self.cmd_status(ev)
            elif not cmd and (link := ADDLIST.search(text)):
                await self.cmd_folder(ev, link.group(1))
            else:  # /start, anything else
                await self.cmd_start(ev)
        except Exception as e:
            log.exception("handling %r failed", text[:50])
            await ev.respond(
                "Что-то сломалось, команду я не выполнил. Напиши тому, кто держит сервер.\n\n"
                f"Для него: {_describe(e)}",
                parse_mode=None,
            )

    async def cmd_start(self, ev) -> None:
        steps = []
        if not self.profile:
            steps.append("Расскажи о себе, чтобы я знал, какие кастинги присылать.\n\n" + PROFILE_HOWTO)
        if self.folder_id is None:
            steps.append(FOLDER_HOWTO)
        if await self.authorized_now() is False:
            steps.append(NOT_CONNECTED)
        elif self.store.get("trouble_since") is not None:
            steps.append("Сейчас что-то не так. Подробности: /status")
        await ev.respond("\n\n".join(["Привет!", *steps, HELP]))

    async def cmd_profile(self, ev, arg: str) -> None:
        if not arg:
            current = self.profile or "(пока пусто)"
            # parse_mode=None: his text as he wrote it, ** and _ included.
            await ev.respond(f"Твой профиль:\n\n{current}\n\nЧтобы изменить: " + PROFILE_HOWTO,
                             parse_mode=None)
            return
        self.store.set("profile", arg)
        self.wake.set()
        await ev.respond("Профиль сохранён. Новые посты буду проверять по нему.")

    async def cmd_status(self, ev) -> None:
        """Only what is known to be true right now."""
        day = self.store.stats(int(time.time()) - 86400)
        configured = bool(self.profile) and self.folder_id is not None
        connected = await self.authorized_now()
        lines = [
            {True: "Подключение к Telegram: есть",
             False: NOT_CONNECTED,
             None: "Подключение к Telegram: сейчас не отвечает"}[connected],
            "Профиль: есть" if self.profile else "Профиль: пусто, нужен /profile",
        ]
        if self.folder_id is None:
            lines.append("Папка: не задана, пришли ссылку на неё")
        elif self.folder_missing:
            lines.append("Папка: не вижу её, пришли ссылку ещё раз")
        elif self.channels_at:
            lines.append(
                f"Папка «{self.store.get('folder_title')}»: смотрю каналов {len(self.channels)}"
                + (f", не могу читать {self.unreadable}" if self.unreadable else "")
            )
        if self.folder_error is not None:
            lines.append("Новые каналы папки подключить не получилось, их я пока не смотрю")
        # A poll counts only if it read every channel.
        if self.last_ok_poll:
            lines.append(f"Все каналы проверены {_ago(time.time() - self.last_ok_poll)} назад")
        elif configured:
            lines.append("После запуска ещё ни разу не удалось проверить все каналы")
        if (since := self.store.get("trouble_since")) is not None:
            lines.append(
                f"Что-то не так уже {_ago(time.time() - float(since))}: не все посты проверяются"
                + (f" ({self.trouble})" if self.trouble else "")
            )
            if self.failed_channels:
                names = [
                    f"«{title}» ({'не читается' if unread else 'пост не проверяется'})"
                    for title, unread, _ in list(self.failed_channels.values())[:MAX_LISTED]
                ]
                more = len(self.failed_channels) - MAX_LISTED
                lines.append("Не проверяю: " + ", ".join(names) + (f" и ещё {more}" if more > 0 else ""))
        lines.append(
            f"За сутки: просмотрено {sum(day.values())}, прислал {day.get('yes', 0) + day.get('maybe', 0)}"
        )
        await ev.respond("\n".join(lines), parse_mode=None)

    async def cmd_folder(self, ev, slug: str) -> None:
        """Join the shared folder behind the link (or find it, if it's this account's own)."""
        connected = await self.authorized_now()
        if connected is not True:
            await ev.respond(
                NOT_CONNECTED if connected is False
                else "Сейчас нет связи с Telegram. Пришли ссылку ещё раз чуть позже."
            )
            return
        try:
            invite = await self.user(functions.chatlists.CheckChatlistInviteRequest(slug=slug))
            if isinstance(invite, types.chatlists.ChatlistInviteAlready):
                # Joined before, or it's this account's own folder.
                folder_id, missing = invite.filter_id, invite.missing_peers
            else:
                folder_id, missing = None, invite.peers
            updates = None
            if missing:
                peers = [await self.user.get_input_entity(p) for p in missing]
                updates = await self.user(
                    functions.chatlists.JoinChatlistInviteRequest(slug=slug, peers=peers)
                )
                if folder_id is None:
                    folder_id = next(
                        (u.id for u in getattr(updates, "updates", []) if isinstance(u, types.UpdateDialogFilter)),
                        None,
                    )
        except errors.FloodWaitError:
            raise
        except errors.RPCError as e:
            log.warning("folder link %s: %r", slug, e)
            await ev.respond(
                "Не получилось открыть эту ссылку. Создай новую ссылку на папку и пришли ещё раз. "
                f"(Ошибка Telegram: {e.message})"
            )
            return
        if folder_id is None:
            log.error("joined folder %s, but found no folder id in %r", slug, updates)
            await ev.respond("Вступил в каналы папки, но саму папку не нашёл. Напиши тому, кто держит сервер.")
            return

        self.store.set("folder_id", str(folder_id))
        self.channels = {}
        await self.refresh_channels()
        if self.folder_missing:
            await ev.respond("Вступил в каналы папки, но саму папку не вижу. Напиши тому, кто держит сервер.")
            return
        await ev.respond(
            f"Готово, смотрю папку «{self.store.get('folder_title')}», каналов: {len(self.channels)}. "
            "Если добавишь в неё новые каналы, я их подхвачу сам."
            + ("" if self.profile else "\n\nОсталось рассказать о себе: /profile")
        )
        self.wake.set()

    # Reading the folder

    async def poll_loop(self) -> None:
        while True:
            started = self.poll_started = time.time()
            self.progress()
            flood = 0
            self.stuck_cancelled = False
            # A task of its own, so the watchdog can cancel a stuck poll;
            # cancelling the poll loop (stop) cancels it too.
            self.poll_task = asyncio.ensure_future(self.poll_once())
            try:
                await self.poll_task
            except errors.FloodWaitError as e:
                log.warning("flood wait: %s s", e.seconds)
                flood = e.seconds
                await self.poll_failed(TROUBLE_ALL, f"Telegram flood wait {e.seconds} s",
                                       urgent=e.seconds >= TROUBLE_WARN, since=started)
            except errors.UnauthorizedError as e:
                # Revoked under Devices, or the account is gone.
                log.error("the Telegram session is no longer valid: run casting-filter-login")
                await self.poll_failed(NOT_CONNECTED, f"reader account: {_describe(e)}",
                                       urgent=True, since=started)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise  # stopping
                # The watchdog cancelled a stuck poll, or Telethon dropped a
                # client's pending requests when it disconnected it (e.g. the
                # session was revoked): a failed poll, not the end of polling.
                what = "the poll was stuck and cancelled" if self.stuck_cancelled else "a Telegram request was dropped"
                log.warning("poll interrupted: %s", what)
                if self.stuck_cancelled:
                    # A cancel in the middle of connect() can leave the
                    # reader's client half set up: the next poll starts afresh.
                    try:
                        await asyncio.wait_for(self.user.disconnect(), NOTIFY_TIMEOUT)
                    except Exception:
                        log.exception("disconnecting the reader account")
                await self.poll_failed(TROUBLE_ALL, what, since=started)
            except Exception as e:
                if _per_post_error(e):
                    log.exception("poll failed")
                else:  # network outage and the like: just try again next time
                    log.warning("poll postponed: %r", e)
                await self.poll_failed(TROUBLE_ALL, _describe(e), since=started)
            if flood:
                await asyncio.sleep(flood + 5)
                continue
            try:
                await asyncio.wait_for(self.wake.wait(), POLL_INTERVAL)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    async def poll_once(self) -> None:
        # Nothing to do before /profile and the folder link; /start says what's missing.
        if not self.profile or self.folder_id is None:
            return
        started = self.poll_started or time.time()  # set by poll_loop
        self.poll_llm_ok = self.poll_llm_fail = self.poll_read_ok = 0
        self.poll_read = set()
        self.poll_llm_error = None
        self.poll_backlog = False

        if self.owner_blocked:
            # Nothing reaches him, and reading on would only ask the model
            # about the same posts again and again. The first message that
            # gets through means he has unblocked the bot.
            try:
                await self.notify("unblocked", UNBLOCKED)
            except Exception as e:
                self.record_trouble(f"the owner has blocked the bot: {_describe(e)}", started)
                return

        self.stage = "checking the reader account"
        if not await self.authorized():
            await self.poll_failed(
                NOT_CONNECTED, "reader account not logged in: casting-filter-login",
                urgent=True, since=started,
            )
            return
        self.progress()

        problems: list[BaseException] = []
        if not self.channels or time.monotonic() - self.channels_at > CHANNELS_REFRESH:
            self.stage = "reading the folder"
            try:
                await self.refresh_channels()
            except (errors.FloodWaitError, errors.UnauthorizedError):
                raise
            except Exception as e:
                if not self.channels:
                    raise
                # The channels known from before are still worth reading.
                log.warning("folder refresh failed: %r", e)
                problems.append(e)
            self.progress()
        if self.folder_missing:
            await self.poll_failed(FOLDER_GONE, f"folder {self.folder_id} not found",
                                   urgent=True, since=started, not_lost=False)
            return
        if not self.channels:
            await self.poll_failed(FOLDER_EMPTY, f"no readable channel in folder {self.folder_id}",
                                   urgent=True, since=started, not_lost=False)
            return
        await self.tell_folder_state()

        self.stage = "reading the channels"
        items = list(self.channels.items())
        results = await asyncio.gather(
            *(self.poll_channel(peer, entity) for peer, entity in items), return_exceptions=True
        )
        postponed: list[BaseException] = []
        failed: Failed = {}
        for (peer, entity), result in zip(items, results):
            if isinstance(result, (errors.FloodWaitError, errors.UnauthorizedError)):
                raise result
            if isinstance(result, BaseException):
                problems.append(result)
                title = getattr(entity, "title", None) or str(peer)
                failed[peer] = (title, peer not in self.poll_read, result)
                if _per_post_error(result):
                    log.error("channel %s (%s): %r", peer, getattr(entity, "title", "?"), result)
                else:
                    postponed.append(result)
        if postponed:
            # One line for an outage, not one per channel.
            log.warning("%d channels postponed to the next poll: %r", len(postponed), postponed[0])
        now = time.time()
        self.fail_since = {p: self.fail_since.get(p, now) for p in failed}
        self.store.prune()
        await self.tell_skipped_old()

        if not problems:
            self.llm_fatal_polls = 0
            if not self.store.get("caught_up"):
                # The first catch-up is done; channels added later start from now.
                self.store.set("caught_up", "1")
            if LLM_DOWN in self._told() and self.llm_last_ok is False:
                # He was told the model is down, and its last answer was a
                # failure (the held posts may just have aged out): no "all
                # works again" until the model has checked a post.
                self.last_ok_poll = time.time()
                self.trouble = "the model hasn't answered since the outage; the next post will show"
                self.failed_channels = {}
                return
            await self.poll_ok()
            return

        # From this poll's own requests: the model failed on everything it
        # was asked, and on more than one post (one post the gateway refuses
        # is not a model outage; held posts are retried every poll, so a
        # real outage soon fails on several).
        error = self.poll_llm_error
        status = getattr(error, "status_code", None)
        model_down = self.poll_llm_ok == 0 and self.poll_llm_fail >= 2
        if model_down:
            # A bad key, balance or model name won't pass by itself: say so
            # at once, once it repeats (one 403 can be a gateway's hiccup).
            self.llm_fatal_polls = self.llm_fatal_polls + 1 if status in LLM_FATAL_STATUS else 0
            await self.poll_failed(LLM_DOWN, f"model: {_describe(error)}",
                                   urgent=self.llm_fatal_polls >= 2, since=started)
        else:
            self.llm_fatal_polls = 0
            # "Not checking at all" only if no channel could even be read:
            # a held post in a channel that reads fine is only part.
            if self.poll_read_ok == 0:
                await self.poll_failed(TROUBLE_ALL, _describe(problems[0]), since=started)
            else:
                await self.poll_failed(TROUBLE_PART, _describe(problems[0]), since=started, channels=failed)

    async def _folder(self):
        res = await self.user(functions.messages.GetDialogFiltersRequest())
        filters = getattr(res, "filters", res)
        return next((f for f in filters if getattr(f, "id", None) == self.folder_id), None)

    async def refresh_channels(self) -> None:
        folder = await self._folder()
        if folder is None:
            self.folder_missing = True
            self.channels = {}
            return
        self.folder_missing = False
        self.store.set("folder_title", _title(folder.title))

        # Someone else's shared folder: join the channels added to it since.
        # If that fails (flood wait, channel limit), keep reading the channels
        # already joined rather than none; tell_folder_state reports it.
        # folder_error changes only here, once the join has run either way.
        if isinstance(folder, types.DialogFilterChatlist) and not folder.has_my_invites:
            chatlist = types.InputChatlistDialogFilter(filter_id=folder.id)
            try:
                updates = await self.user(functions.chatlists.GetChatlistUpdatesRequest(chatlist=chatlist))
                if updates.missing_peers:
                    peers = [await self.user.get_input_entity(p) for p in updates.missing_peers]
                    await self.user(functions.chatlists.JoinChatlistUpdatesRequest(chatlist=chatlist, peers=peers))
                    log.info("joined %d channels added to the folder", len(peers))
                    folder = await self._folder() or folder
                self.folder_error = None
            except errors.UnauthorizedError:
                raise
            except Exception as e:
                log.warning("could not join the channels added to the folder: %r", e)
                self.folder_error = e
        else:
            self.folder_error = None

        channels: dict[int, object] = {}
        unreadable = 0
        for peer in [*getattr(folder, "pinned_peers", []), *getattr(folder, "include_peers", [])]:
            if isinstance(peer, types.InputPeerUser):  # people and bots
                continue
            self.progress()  # a big folder takes a while; it isn't stuck
            try:
                entity = await self.user.get_entity(peer)
            except (errors.ChannelPrivateError, errors.ChannelInvalidError) as e:
                # Gone for good (banned, deleted, left). Anything else, like a
                # dropped connection, aborts the refresh: dropping a channel
                # by mistake would reset its cursor.
                log.warning("can't read %s: %r", peer, e)
                unreadable += 1
                continue
            channels[utils.get_peer_id(entity)] = entity
        self.unreadable = unreadable

        added = set(channels) - set(self.channels)
        if added:
            log.info("folder: %d chats, new: %s", len(channels),
                     ", ".join(getattr(channels[p], "title", str(p)) for p in added))
        # A channel taken out of the folder loses its cursor, so if it comes
        # back later it starts from new posts, like any added channel.
        self.store.forget_channels(set(channels))
        self.channels = channels
        self.channels_at = time.monotonic()

    async def poll_channel(self, peer: int, entity) -> None:
        last = self.store.last_id(peer)
        async with self.tg_sem:
            if last is None and self.store.get("caught_up"):
                # Added to the folder later: its old posts are not news.
                latest = await self.user.get_messages(entity, limit=1)
                self.store.set_last_id(peer, latest[0].id if latest else 0)
                self.poll_read_ok += 1
                self.poll_read.add(peer)
                return
            if last is None:
                # Very first run: show what was posted in the last hours.
                since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=CATCHUP_HOURS)
                msgs = [m async for m in self.user.iter_messages(
                    entity, offset_date=since, reverse=True, limit=FETCH_LIMIT)]
                if not msgs:
                    latest = await self.user.get_messages(entity, limit=1)
                    self.store.set_last_id(peer, latest[0].id if latest else 0)
                    self.poll_read_ok += 1
                    self.poll_read.add(peer)
                    return
            else:
                msgs = [m async for m in self.user.iter_messages(
                    entity, min_id=last, reverse=True, limit=FETCH_LIMIT)]
                msgs = [m for m in msgs if m.id > last]
        self.progress()
        self.poll_read_ok += 1
        self.poll_read.add(peer)
        if len(msgs) == FETCH_LIMIT:
            self.poll_backlog = True
        if not msgs:
            return
        # A full page may end in the middle of an album: leave its tail for
        # the next poll so the album stays one post.
        if len(msgs) == FETCH_LIMIT and msgs[-1].grouped_id:
            tail = msgs[-1].grouped_id
            while msgs and msgs[-1].grouped_id == tail:
                msgs.pop()
            if not msgs:
                return
        fresh_after = time.time() - MAX_AGE

        # In order. A post that fails holds the cursor, so the next poll
        # starts from it again, but the posts after it are still tried: one
        # bad post mustn't hold back the channel, and they show whether the
        # model works. Next time those are skipped as seen.
        error: BaseException | None = None
        failures = 0
        now = time.time()
        for post in _group(peer, entity, msgs):
            key = (peer, post.msg_ids[0])
            held = self.attempts.get(key)
            if (post.date is not None and post.date.timestamp() < fresh_after
                    and (held is None or now - held[1] >= MAX_AGE)):
                # Too old when first seen (the service was off for days), or
                # failing for that long: no longer news. He's told how many.
                # Its own mark (not the seen key: a later forward of it is a
                # new post), so it isn't counted again while the cursor is
                # held before it.
                self.attempts.pop(key, None)
                self.verdicts.pop(key, None)
                mark = f"old:{peer}:{key[1]}"
                if not self.store.seen(mark) and not any(self.store.seen(k) for k in _keys(post)):
                    self.skipped_old += 1
                    self.store.mark_seen(mark)
            else:
                try:
                    if f"unchecked:{peer}:{key[1]}" in self.sending:
                        # Its unchecked copy is still on its way: wait for
                        # that, not a second copy (or a hit) on top of it.
                        await self.send_unchecked(post)
                    else:
                        await self.handle(post)
                except (errors.FloodWaitError, errors.UnauthorizedError):
                    raise
                except Exception as e:
                    self.progress()
                    try:
                        if not self.give_up(key, e):
                            raise
                        log.error("giving up on %s/%s, sending it unchecked: %r", peer, key[1], e)
                        await self.send_unchecked(post)
                    except (errors.FloodWaitError, errors.UnauthorizedError):
                        raise
                    except Exception as held:
                        # Held (or even the unchecked copy not delivered):
                        # the cursor stays, the posts after it are still tried.
                        error = error or held
                        failures += 1
                        if failures >= MAX_FAILS_PER_POLL:
                            break
                        continue
                self.attempts.pop(key, None)
                self.progress()
            if error is None:
                self.store.set_last_id(peer, max(post.msg_ids))
        if error is not None:
            raise error
        self.store.set_last_id(peer, max(m.id for m in msgs))

    def give_up(self, key: tuple[int, int], e: BaseException) -> bool:
        """Count a failed attempt; whether to send the post unchecked now.

        Only while the model and Telegram demonstrably work, i.e. some other
        post was dealt with since this one first failed: during an outage
        posts wait (he is told; he can read his channels himself) rather
        than go out unchecked by the dozen. Then the post goes out unchecked
        after MAX_ATTEMPTS failures that look like its own fault (a bad
        reply, a refusal), or, whatever the error (timeouts, rate limits),
        once it has failed for HOLD_MAX: seen unchecked beats seen days late.
        """
        now = time.time()
        n, first = self.attempts.get(key, (0, now))
        works = self.handled_at > first
        if n == 0 or (works and _per_post_error(e)):
            n += 1
        self.attempts[key] = (n, first)
        log.warning("post %s/%s failed (%d counted): %r", key[0], key[1], n, e)
        if f"hit:{key[0]}:{key[1]}" in self.sending:
            # The hit is still on its way: an unchecked copy could reach him
            # twice. Once that send has failed for good, the rules below apply.
            return False
        return works and (n >= MAX_ATTEMPTS or now - first >= HOLD_MAX)

    async def handle(self, post: Post) -> None:
        """Classify a post and send it if it may fit; raises if not done."""
        keys = _keys(post)
        if any(k in self.inflight or self.store.seen(k) for k in keys):
            log.debug("seen, skipped: %s/%s", post.peer, post.msg_ids[0])
            return
        key = (post.peer, post.msg_ids[0])
        self.inflight.update(keys)
        try:
            v = self.verdicts.get(key)
            if v is None:
                if self.poll_llm_ok == 0 and self.poll_llm_fail >= LLM_BREAKER:
                    raise ModelSkipped(f"the model failed {self.poll_llm_fail} times this poll")
                # Photos only, at most ~1 MB each; videos and files are never downloaded.
                images: list[bytes] = []
                for m in post.photos[:MAX_IMAGES]:
                    size = _photo_size(m.media.photo)
                    if size is None:
                        continue
                    data = await self.user.download_media(m, file=bytes, thumb=size)
                    if data:
                        images.append(data)

                async with self.llm_sem:
                    try:
                        v = await self.llm.classify(self.profile, post.text, images)
                    except Exception as e:
                        # A bad reply is a ValueError, not an OpenAIError:
                        # poll_once weighs them all.
                        self.poll_llm_fail += 1
                        self.poll_llm_error = e
                        self.llm_last_ok = False
                        raise
                self.poll_llm_ok += 1
                self.llm_last_ok = True
                self.store.add_verdict(v.verdict)
                log.info("%s/%s: %s (%s)", getattr(post.entity, "title", post.peer), key[1], v.verdict, v.reason)
                self.verdicts[key] = v

            if v.verdict in ("yes", "maybe"):
                await self.send_hit(post, v.verdict, v.reason)
            self._done(post, keys)
            self.handled_at = time.time()
        finally:
            self.inflight.difference_update(keys)

    def _done(self, post: Post, keys: list[str]) -> None:
        for k in keys:
            self.store.mark_seen(k)
        self.verdicts.pop((post.peer, post.msg_ids[0]), None)

    def _message(self, post: Post, mark: str, reason: str = "", quote: bool = True) -> str:
        parts = [f"<b>{mark}</b> · {html.escape(getattr(post.entity, 'title', '') or '')}"]
        if reason:
            if len(reason) > MAX_REASON:
                reason = reason[:MAX_REASON].rstrip() + "…"
            parts.append(html.escape(reason))
        if quote and post.text:
            excerpt = post.text if len(post.text) <= EXCERPT else post.text[:EXCERPT].rstrip() + "…"
            parts.append(f"<blockquote>{html.escape(excerpt)}</blockquote>")
        if link := _link(post.entity, post.msg_ids[0]):
            parts.append(f'<a href="{link}">Открыть пост</a>')
        return "\n\n".join(parts)

    async def send_hit(self, post: Post, verdict: str, reason: str) -> None:
        # Raises if not delivered (also when he blocked the bot): the post waits.
        text = self._message(post, "✅ Подходит" if verdict == "yes" else "🤔 Возможно подходит", reason)
        await self.notify(f"hit:{post.peer}:{post.msg_ids[0]}", text, parse_mode="html", link_preview=False)

    async def send_unchecked(self, post: Post) -> None:
        """A post that kept failing: better shown unchecked than lost."""
        await self.notify(
            f"unchecked:{post.peer}:{post.msg_ids[0]}",
            self._message(post, "⚠️ Не смог проверить, посмотри сам", quote=False),
            parse_mode="html", link_preview=False,
        )
        self._done(post, _keys(post))


async def login(cfg: Config) -> None:
    """Interactive, on the server: log in the account the bot reads channels with."""
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(cfg.state_dir / "user"), cfg.api_id, cfg.api_hash, **USER_DEVICE)
    try:
        await client.connect()
    except errors.AuthKeyNotFound:
        # Telegram doesn't know the saved session (maybe only for now).
        answer = input("Telegram doesn't know the saved session. Delete it and log in anew? [y/N] ")
        if answer.strip().lower() != "y":
            return
        client.session.close()
        client.session.delete()
        client = TelegramClient(str(cfg.state_dir / "user"), cfg.api_id, cfg.api_hash, **USER_DEVICE)
        await client.connect()
    if await client.is_user_authorized():
        me = await client.get_me()
        answer = input(f"Already logged in as {me.first_name} (id {me.id}). Log out and use another account? [y/N] ")
        if answer.strip().lower() != "y":
            await client.disconnect()
            return
        await client.log_out()
        client = TelegramClient(str(cfg.state_dir / "user"), cfg.api_id, cfg.api_hash, **USER_DEVICE)
    # The code comes as a Telegram message to that account (or SMS). Never
    # forward it through Telegram: Telegram then blocks the login.
    await client.start(
        phone=lambda: input("Phone number of the account to read channels with: "),
        code_callback=lambda: input("Login code: "),
        password=lambda: getpass.getpass("Cloud password (2FA): "),
    )
    me = await client.get_me()
    print(f"Logged in as {me.first_name} (id {me.id}).")
    await client.disconnect()


def run() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(levelname)s %(name)s: %(message)s",
    )
    for noisy in ("telethon", "httpx", "httpx2"):  # openai 3.x logs through httpx2
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = Config.from_env()
    if sys.argv[1:] == ["login"]:
        asyncio.run(login(cfg))
    else:
        asyncio.run(App(cfg).start())


if __name__ == "__main__":
    run()
