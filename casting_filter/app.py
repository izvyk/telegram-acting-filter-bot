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
import sys
import time
from dataclasses import dataclass, field

import openai
from telethon import TelegramClient, errors, events, functions, types, utils

from .config import Config
from .llm import Classifier
from .store import Store

log = logging.getLogger("casting_filter")

# How the session shows up in the account's Settings → Devices.
USER_DEVICE = {"device_model": "Casting filter", "system_version": "NixOS", "app_version": "0.1"}
# Telethon's default gives up after 5 reconnects a second apart and stays
# disconnected: a 5-minute home internet outage would kill both clients.
# Retry forever instead, every 5 s.
RECONNECT = {"connection_retries": None, "retry_delay": 5}

POLL_INTERVAL = 300  # s
CATCHUP_HOURS = 24  # on the very first run only
CHANNELS_REFRESH = 600  # s between re-reads of the folder
FETCH_LIMIT = 200  # messages per channel per poll
MAX_AGE = 3 * 86400  # s; older posts are skipped (e.g. after the server was off)
MIN_TEXT = 15  # chars; shorter posts without photos are chatter ("+", "спасибо")
PHOTO_TEXT_DEDUP = 200  # chars; a photo post's text this long identifies the casting
MAX_ATTEMPTS = 3  # per post, then it's sent unchecked
MAX_IMAGES = 3  # per post, for the model
MAX_PHOTO_BYTES = 1_000_000  # the largest JPEG size of a photo we download
EXCERPT = 900  # chars of the post quoted in the bot's message
TG_CONCURRENCY = 3  # parallel history requests
LLM_CONCURRENCY = 4
LLM_DOWN_WARN = 3600  # s without a single successful classification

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

# LLM errors that concern every post and won't go away on retry: key, balance, model name.
LLM_FATAL_STATUS = (401, 402, 403, 404)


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


def _per_post_error(e: BaseException) -> bool:
    """Whether the error may be this one post's fault, rather than an outage.

    Outages (network, rate limits, server errors, bad key or balance, Telegram
    flood waits or a revoked session) hold every post back until they pass.
    Anything else counts against the post.
    """
    if isinstance(e, (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)):
        return False
    if isinstance(e, openai.APIStatusError) and e.status_code in LLM_FATAL_STATUS:
        return False
    if isinstance(e, (errors.FloodWaitError, errors.UnauthorizedError, errors.ServerError,
                      ConnectionError, OSError, asyncio.TimeoutError)):
        return False
    return True


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(cfg.state_dir / "state.db")
        self.llm = Classifier(cfg)
        self.bot = TelegramClient(str(cfg.state_dir / "bot"), cfg.api_id, cfg.api_hash, **RECONNECT)
        self.user = TelegramClient(
            str(cfg.state_dir / "user"), cfg.api_id, cfg.api_hash, **USER_DEVICE, **RECONNECT
        )
        self.tg_sem = asyncio.Semaphore(TG_CONCURRENCY)
        self.llm_sem = asyncio.Semaphore(LLM_CONCURRENCY)
        self.wake = asyncio.Event()
        self.channels: dict[int, object] = {}
        self.channels_at = 0.0
        self.last_poll: float | None = None
        self.started = time.time()
        self.llm_ok_at = 0.0
        # Dedup keys of posts being classified right now, in any channel.
        self.inflight: set[str] = set()
        # Failed attempts per post (peer, msg_id); a restart just allows a few more.
        self.attempts: dict[tuple[int, int], int] = {}
        self.warned: set[str] = set()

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

    async def authorized(self) -> bool:
        if not self.user.is_connected():
            await self.user.connect()
        return await self.user.is_user_authorized()

    # Messages to the owner

    async def notify(self, text: str, **kwargs) -> None:
        await self.bot.send_message(self.owner, text, **kwargs)

    async def warn_once(self, key: str, text: str) -> None:
        """For problems that persist across polls: say it once, not every 5 minutes."""
        if key in self.warned:
            return
        self.warned.add(key)
        try:
            await self.notify(text)
        except Exception:
            log.exception("could not notify the owner")

    # Startup

    async def start(self) -> None:
        await self.bot.start(bot_token=self.cfg.bot_token)
        self.bot.add_event_handler(
            self.on_message, events.NewMessage(incoming=True, func=lambda e: e.is_private)
        )
        await self.bot(
            functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(),
                lang_code="",
                commands=[types.BotCommand(c, d) for c, d in COMMANDS],
            )
        )
        me = await self.bot.get_me()
        log.info("bot @%s up, owner %s", me.username, self.owner)
        if not await self.authorized():
            log.warning("no Telegram account logged in: run casting-filter-login")

        poller = asyncio.create_task(self.poll_loop())
        try:
            await self.bot.run_until_disconnected()
        finally:
            poller.cancel()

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
        except Exception:
            log.exception("handling %r failed", text[:50])
            await ev.respond("Что-то сломалось, подробности в логе на сервере.")

    async def cmd_start(self, ev) -> None:
        steps = []
        if not self.profile:
            steps.append("Расскажи о себе, чтобы я знал, какие кастинги присылать.\n\n" + PROFILE_HOWTO)
        if self.folder_id is None:
            steps.append(FOLDER_HOWTO)
        if not await self.authorized():
            steps.append(NOT_CONNECTED)
        await ev.respond("\n\n".join(["Привет!", *steps, HELP]))

    async def cmd_profile(self, ev, arg: str) -> None:
        if not arg:
            current = self.profile or "(пока пусто)"
            await ev.respond(f"Твой профиль:\n\n{current}\n\nЧтобы изменить: " + PROFILE_HOWTO)
            return
        self.store.set("profile", arg)
        self.wake.set()
        await ev.respond("Профиль сохранён. Новые посты буду проверять по нему.")

    async def cmd_status(self, ev) -> None:
        day = self.store.stats(int(time.time()) - 86400)
        folder = self.store.get("folder_title")
        lines = [
            "Подключение к Telegram: есть" if await self.authorized() else NOT_CONNECTED,
            "Профиль: есть" if self.profile else "Профиль: пусто, нужен /profile",
            f"Папка «{folder}»: каналов {len(self.channels)}" if self.folder_id is not None
            else "Папка: не задана, пришли ссылку на неё",
        ]
        if self.last_poll:
            lines.append(f"Последняя проверка: {int(time.time() - self.last_poll) // 60} мин назад")
        lines.append(
            f"За сутки: просмотрено {sum(day.values())}, прислал {day.get('yes', 0) + day.get('maybe', 0)}"
        )
        await ev.respond("\n".join(lines))

    async def cmd_folder(self, ev, slug: str) -> None:
        """Join the shared folder behind the link (or find it, if it's this account's own)."""
        if not await self.authorized():
            await ev.respond(NOT_CONNECTED)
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
        await ev.respond(
            f"Готово, смотрю папку «{self.store.get('folder_title')}», каналов: {len(self.channels)}. "
            "Если добавишь в неё новые каналы, я их подхвачу сам."
            + ("" if self.profile else "\n\nОсталось рассказать о себе: /profile")
        )
        self.wake.set()

    # Reading the folder

    async def poll_loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except errors.FloodWaitError as e:
                log.warning("flood wait: %s s", e.seconds)
                await asyncio.sleep(e.seconds + 5)
            except errors.UnauthorizedError:
                # Revoked under Devices, or the account is gone.
                log.error("the Telegram session is no longer valid: run casting-filter-login")
                await self.warn_once("auth", NOT_CONNECTED)
            except Exception as e:
                if _per_post_error(e):
                    log.exception("poll failed")
                else:  # network outage and the like: just try again next time
                    log.warning("poll postponed: %r", e)
            try:
                await asyncio.wait_for(self.wake.wait(), POLL_INTERVAL)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    async def poll_once(self) -> None:
        # Nothing to do before /profile and the folder link; /start says what's missing.
        if not self.profile or self.folder_id is None:
            return
        if not await self.authorized():
            await self.warn_once("auth", NOT_CONNECTED)
            return
        self.warned.discard("auth")
        if not self.channels or time.monotonic() - self.channels_at > CHANNELS_REFRESH:
            await self.refresh_channels()

        items = list(self.channels.items())
        results = await asyncio.gather(
            *(self.poll_channel(peer, entity) for peer, entity in items), return_exceptions=True
        )
        llm_error = None
        failed = False
        postponed: list[BaseException] = []
        for (peer, entity), result in zip(items, results):
            if isinstance(result, (errors.FloodWaitError, errors.UnauthorizedError)):
                raise result
            if isinstance(result, BaseException):
                failed = True
                if _per_post_error(result):
                    log.error("channel %s (%s): %r", peer, getattr(entity, "title", "?"), result)
                else:
                    postponed.append(result)
                if isinstance(result, openai.OpenAIError):
                    llm_error = result
        if postponed:
            # One line for an outage, not one per channel.
            log.warning("%d channels postponed to the next poll: %r", len(postponed), postponed[0])
        if llm_error is not None:
            await self.check_llm(llm_error)
        if items and not failed and not self.store.get("caught_up"):
            # The first catch-up is done; channels added later start from now.
            self.store.set("caught_up", "1")
        self.last_poll = time.time()
        self.store.prune()

    async def check_llm(self, error: Exception) -> None:
        """Tell the owner once when the model is unusable; posts wait meanwhile."""
        status = getattr(error, "status_code", None)
        down_for = time.time() - max(self.llm_ok_at, self.started)
        if status in LLM_FATAL_STATUS or down_for > LLM_DOWN_WARN:
            await self.warn_once(
                "llm",
                "Модель сейчас недоступна, поэтому новые посты я пока не проверяю. "
                "Напиши тому, кто держит сервер. Посты не потеряются: проверю их, когда всё заработает.",
            )

    async def _folder(self):
        res = await self.user(functions.messages.GetDialogFiltersRequest())
        filters = getattr(res, "filters", res)
        return next((f for f in filters if getattr(f, "id", None) == self.folder_id), None)

    async def refresh_channels(self) -> None:
        folder = await self._folder()
        if folder is None:
            self.channels = {}
            await self.warn_once("folder", "Я больше не вижу твою папку. Пришли ссылку на неё ещё раз.")
            return
        self.warned.discard("folder")
        self.store.set("folder_title", _title(folder.title))

        # Someone else's shared folder: join the channels added to it since.
        if isinstance(folder, types.DialogFilterChatlist) and not folder.has_my_invites:
            chatlist = types.InputChatlistDialogFilter(filter_id=folder.id)
            updates = await self.user(functions.chatlists.GetChatlistUpdatesRequest(chatlist=chatlist))
            if updates.missing_peers:
                peers = [await self.user.get_input_entity(p) for p in updates.missing_peers]
                await self.user(functions.chatlists.JoinChatlistUpdatesRequest(chatlist=chatlist, peers=peers))
                log.info("joined %d channels added to the folder", len(peers))
                folder = await self._folder() or folder

        channels: dict[int, object] = {}
        for peer in [*getattr(folder, "pinned_peers", []), *getattr(folder, "include_peers", [])]:
            if isinstance(peer, types.InputPeerUser):  # people and bots
                continue
            try:
                entity = await self.user.get_entity(peer)
            except (errors.ChannelPrivateError, errors.ChannelInvalidError) as e:
                # Gone for good (banned, deleted, left). Anything else, like a
                # dropped connection, aborts the refresh: dropping a channel
                # by mistake would reset its cursor.
                log.warning("can't read %s: %r", peer, e)
                continue
            channels[utils.get_peer_id(entity)] = entity

        if not channels:
            await self.warn_once("empty", "В твоей папке нет ни одного канала, который я могу читать.")
        else:
            self.warned.discard("empty")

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
                return
            if last is None:
                # Very first run: show what was posted in the last hours.
                since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=CATCHUP_HOURS)
                msgs = [m async for m in self.user.iter_messages(
                    entity, offset_date=since, reverse=True, limit=FETCH_LIMIT)]
                if not msgs:
                    latest = await self.user.get_messages(entity, limit=1)
                    self.store.set_last_id(peer, latest[0].id if latest else 0)
                    return
            else:
                msgs = [m async for m in self.user.iter_messages(
                    entity, min_id=last, reverse=True, limit=FETCH_LIMIT)]
                msgs = [m for m in msgs if m.id > last]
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

        # In order: on an error the cursor stays before the failed post and
        # the channel continues from there next poll.
        for post in _group(peer, entity, msgs):
            first = post.msg_ids[0]
            if post.date is None or post.date.timestamp() >= fresh_after:
                try:
                    await self.handle(post)
                except Exception as e:
                    # Give up on a post only if it's the post's fault, never
                    # while the model is down for everything.
                    llm_works = time.time() - self.llm_ok_at < LLM_DOWN_WARN
                    if not (_per_post_error(e) and llm_works):
                        raise
                    n = self.attempts[(peer, first)] = self.attempts.get((peer, first), 0) + 1
                    if n < MAX_ATTEMPTS:
                        raise
                    log.error("giving up on %s/%s after %d attempts: %r", peer, first, n, e)
                    await self.send_unchecked(post)
                self.attempts.pop((peer, first), None)
            self.store.set_last_id(peer, max(post.msg_ids))
        self.store.set_last_id(peer, max(m.id for m in msgs))

    async def handle(self, post: Post) -> None:
        first = post.msg_ids[0]
        keys = [f"f:{post.peer}:{first}"]
        if post.fwd_key:
            keys.append(post.fwd_key)
        # Image castings often share a short boilerplate caption that says
        # nothing about which casting it is; a long text does.
        if not post.photos or len(post.text) >= PHOTO_TEXT_DEDUP:
            if text_key := _text_hash(post.text):
                keys.append(text_key)
        if any(k in self.inflight or self.store.seen(k) for k in keys):
            log.info("repost, skipped: %s/%s", post.peer, first)
            return

        self.inflight.update(keys)
        try:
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
                v = await self.llm.classify(self.profile, post.text, images)
            self.llm_ok_at = time.time()
            self.warned.discard("llm")
            self.store.add_verdict(v.verdict)
            log.info("%s/%s: %s (%s)", getattr(post.entity, "title", post.peer), first, v.verdict, v.reason)

            if v.verdict in ("yes", "maybe"):
                await self.send_hit(post, v.verdict, v.reason)
            for k in keys:
                self.store.mark_seen(k)
        finally:
            self.inflight.difference_update(keys)

    def _message(self, post: Post, mark: str, reason: str = "", quote: bool = True) -> str:
        parts = [f"<b>{mark}</b> · {html.escape(getattr(post.entity, 'title', '') or '')}"]
        if reason:
            parts.append(html.escape(reason))
        if quote and post.text:
            excerpt = post.text if len(post.text) <= EXCERPT else post.text[:EXCERPT].rstrip() + "…"
            parts.append(f"<blockquote>{html.escape(excerpt)}</blockquote>")
        if link := _link(post.entity, post.msg_ids[0]):
            parts.append(f'<a href="{link}">Открыть пост</a>')
        return "\n\n".join(parts)

    async def send_hit(self, post: Post, verdict: str, reason: str) -> None:
        text = self._message(post, "✅ Подходит" if verdict == "yes" else "🤔 Возможно подходит", reason)
        try:
            await self.bot.send_message(self.owner, text, parse_mode="html", link_preview=False)
        except (errors.UserIsBlockedError, errors.InputUserDeactivatedError):
            log.warning("owner blocked the bot, hit not delivered")

    async def send_unchecked(self, post: Post) -> None:
        """A post that kept failing: better shown unchecked than lost.

        Raises if even this can't be delivered, so the cursor stays put.
        """
        await self.bot.send_message(
            self.owner, self._message(post, "⚠️ Не смог проверить, посмотри сам", quote=False),
            parse_mode="html", link_preview=False,
        )


async def login(cfg: Config) -> None:
    """Interactive, on the server: log in the account the bot reads channels with."""
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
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
