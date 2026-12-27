"""Two Telegram clients in one process.

- `user`: the bot's own Telegram account, logged in on the server
  (`casting-filter login`). It reads the chats in the bot's list; it may be
  in other chats too, those are left alone. A new message in a chat of the
  list gets that chat read at once; every chat is also polled now and then.
- `bot`: the actor's bot. Talks to him, the owner: his profile, the list of
  chats (links to add, /list, /remove), and the castings that may fit. He can
  invite others (/invite): each has a profile of their own and gets the
  castings that may fit them, from the same chats; the list stays his.

Leaning towards sending: a missed casting is worse than an extra message.
"""

import asyncio
import contextvars
import copy
import datetime as dt
import getpass
import hashlib
import io
import json
import logging
import os
import re
import secrets
import signal
import sys
import time
from dataclasses import dataclass, field

import anthropic
import openai
from telethon import Button, TelegramClient, errors, events, functions, types, utils
from telethon.sessions import SQLiteSession

from . import form, gate, profile
from .config import Config
from .decision import MSK
from .llm import Classifier, NoCredit, Verdict
from .store import Store

log = logging.getLogger("casting_filter")

# Set inside a quick read: its work doesn't count as progress of the full
# poll, or a busy chat would hide a stuck poll from the watchdog.
_QUICK = contextvars.ContextVar("quick", default=False)

# How the session shows up in the account's Settings → Devices.
USER_DEVICE = {"device_model": "Casting filter", "system_version": "NixOS", "app_version": "0.1"}
# Telethon's default gives up after 5 reconnects a second apart and stays
# disconnected: a 5-minute home internet outage would kill both clients.
# Retry forever instead, every 5 s. raise_last_call_error: after its own
# retries Telethon otherwise raises a bare ValueError instead of the
# ServerError it got, and that would count against the post.
RECONNECT = {"connection_retries": None, "retry_delay": 5, "raise_last_call_error": True}
SESSION_SAVE_INTERVAL = 3600  # s; see QuietSession

# A new message in a chat of the list (an update from Telegram) gets that
# chat read QUICK_DELAY later: an album arrives whole by then. The full poll
# of every chat is the safety net, for updates Telegram didn't deliver
# (after an outage, say).
QUICK_DELAY = 15  # s
QUICK_TIMEOUT = 600  # s; a quick read that takes longer is cancelled (the poll retries)
POLL_INTERVAL = 600  # s
CATCHUP_HOURS = 24  # a chat added to the list is read from this far back
CHANNELS_REFRESH = 600  # s between re-reads of the chats and the join requests
INVITE_WAIT = 7 * 86400  # s; a join request not accepted by then is given up
FETCH_LIMIT = 200  # messages per channel per poll
MAX_AGE = 3 * 86400  # s; older posts are skipped (e.g. after the server was off)
MIN_TEXT = 15  # chars; shorter posts without photos are chatter ("+", "спасибо")
PHOTO_TEXT_DEDUP = 200  # chars; a photo post's text this long identifies the casting
MAX_ATTEMPTS = 3  # counted failures per post, then it's sent unchecked (see give_up)
HOLD_MAX = 6 * 3600  # s; a post failing this long while others work is sent unchecked
MAX_FAILS_PER_POLL = 3  # failed posts per channel per poll; the rest wait for the next poll
MAX_IMAGES = 3  # per post, for the model
MAX_PHOTO_BYTES = 1_000_000  # the largest JPEG size of a photo we download
# A casting goes out as a copy of the post: its photos (an album holds 10)
# and its text with its formatting, then the chat's name linked to the post.
# Telegram's limits, with a margin for its own counting.
COPY_IMAGES = 10
CAPTION_MAX = 1000  # a photo's caption may have 1024
TEXT_MAX = 4000  # a message may have 4096
# Formatting a bot can't send: custom emoji (their plain emoji stay) and
# mentions by user id.
COPY_DROP = (types.MessageEntityCustomEmoji, types.MessageEntityMentionName, types.InputMessageEntityMentionName)
# The button under a sent casting to say the filter got it wrong, and how it
# looks once tapped (a second tap takes the mark back).
MISS = "Не по профилю"
MISSED = "Отмечено · отменить"
# A casting sent within this long, among the last SAME_RECENT sent to a
# person, isn't sent again: the model is asked if a new hit is one of them.
# Copies come in a batch, close together, but other castings can come in
# between: the last few, which keeps the extra model call small.
SAME_WINDOW = 3 * 86400  # s
SAME_RECENT = 3
SAME_TEXT = 700  # chars of a sent post kept to compare with (repeats.INTRO says so)
SAME_MIN_TEXT = 40  # chars; shorter posts (a photo, "актуально") aren't compared
# A bot may delete its messages only this long after sending: an older one
# can't be replaced by a better copy, so both stay.
REPLACE_MAX = 47 * 3600  # s
AUTH_CHECK_TIMEOUT = 15  # s; /start and /status don't wait longer
NOTIFY_TIMEOUT = 60  # s; a message to the owner that takes longer counts as not sent
APPLY_START_TIMEOUT = 60  # s; the application bot not up by then is left out
PROBE_TIMEOUT = 15  # s; the bot not reaching Telegram within this holds a warning back
PROBE_STALE = 600  # s; a check still pending this long is replaced by a new one
TG_CONCURRENCY = 3  # parallel history requests
LLM_CONCURRENCY = 6
SHADOW_CONCURRENCY = 4  # shadow model requests at once, all models together
# Shadow requests waiting at most; past it new ones are skipped, so a shadow
# model that hangs can't pile them up in memory. Each fails after
# SHADOW_TIMEOUT, not retried.
SHADOW_BACKLOG = 200
SHADOW_TIMEOUT = 180  # s; an effort's slow answers count too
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

# Links to chats, in the owner's messages. Each alternative names its kind:
# folder (t.me/addlist/<slug>), invite (t.me/+<hash>), private (a post in a
# closed chat: t.me/c/<id>/<msg>), name (a public chat or a post in it).
# Not part of a longer host ("about.me/x"); any case ("T.me" from a phone).
_TME = r"(?<![\w.-])(?:https?://)?(?:www\.)?(?:t|telegram)\.(?:me|dog)/"
# t.me paths that are not usernames.
_SERVICE = (r"(?:share|addstickers|addemoji|addtheme|boost|proxy|socks|login|setlanguage"
            r"|iv|bg|invoice|confirmphone|giftcode|nft|contact|addlist|joinchat)\b")
LINK = re.compile(
    rf"{_TME}addlist/(?P<folder>[\w-]+)|tg://addlist\?slug=(?P<folder_>[\w-]+)"
    rf"|{_TME}(?:\+|joinchat/)(?P<invite>[\w-]+)|tg://join\?invite=(?P<invite_>[\w-]+)"
    rf"|{_TME}c/(?P<private>\d+)(?:/\d+)*|tg://privatepost\?channel=(?P<private_>\d+)"
    rf"|{_TME}(?:s/)?(?!{_SERVICE})(?P<name>[a-z]\w{{3,31}})\b(?:/\d+)*"
    r"|tg://resolve\?domain=(?P<name_>\w+)"
    r"|(?<![\w.-])(?:https?://)?(?P<name__>[a-z][\w-]{3,31})\.t\.me\b"
    r"|(?<![\w@./])@(?P<name___>[a-z]\w{3,31})",
    re.IGNORECASE,
)

COMMANDS = [
    ("profile", "Показать или изменить профиль"),
    ("list", "Какие чаты я смотрю"),
    ("add", "Добавить чат, где я уже есть, по названию"),
    ("remove", "Перестать смотреть чат и выйти из него"),
    ("status", "Что происходит"),
    ("maybe", "Присылать ли сомнительные кастинги"),
    ("invite", "Пригласить ещё одного человека"),
    ("users", "Кто ещё получает кастинги"),
]
# Invited users: their profile only, the list of chats is the owner's.
MEMBER_COMMANDS = [
    ("profile", "Показать или изменить профиль"),
    ("status", "Что происходит"),
    ("maybe", "Присылать ли сомнительные кастинги"),
]
# Admins (invited by the owner, or set on the server) may change the list too.
LIST_COMMANDS = [
    ("list", "Какие чаты я смотрю"),
    ("add", "Добавить чат, где я уже есть, по названию"),
    ("remove", "Перестать смотреть чат и выйти из него"),
]
# With the Mini App: after "profile" in the menus, and in the helps instead
# of the line about the profile as a text.
DATES_COMMAND = ("dates", "Отметить, когда не можешь работать")
PROFILE_LINE = "/profile — показать профиль; /profile и текст — заменить его"
WEBAPP_LINES = ("/profile — посмотреть и изменить профиль\n"
                "/dates — отметить, когда не можешь работать")

HELP = """\
Я смотрю чаты из своего списка и присылаю кастинги, которые могут тебе подойти \
по твоему профилю. Если сомневаюсь — тоже присылаю.

/profile — показать профиль; /profile и текст — заменить его
/list — какие чаты я смотрю
/remove и номера из /list — перестать смотреть чаты и выйти из них
/add и название — добавить чат, где я уже есть
/status — что происходит
/maybe — присылать ли сомнительные кастинги
/invite — ссылка-приглашение: кастинги по своему профилю из этих же чатов; \
/invite 30 — на 30 дней
/users — кого ты пригласил; /kick и номер — убрать
/extend, номер из /users и число дней — продлить
/admin и номер из /users — разрешить или запретить ему менять список чатов
/news и текст — написать всем, кого ты пригласил
Ссылка на чат, пост или папку — смотреть эти чаты"""

ADMIN_HELP = """\
Список чатов:
/list — какие чаты я смотрю
/remove и номера из /list — перестать смотреть чаты и выйти из них
/add и название — добавить чат, где я уже есть
Ссылка на чат, пост или папку — смотреть эти чаты"""

MEMBER_HELP = """\
Я смотрю чаты с кастингами и присылаю те, что могут тебе подойти по твоему \
профилю. Если сомневаюсь — тоже присылаю.

/profile — показать профиль; /profile и текст — заменить его
/status — что происходит
/maybe — присылать ли сомнительные кастинги"""

MAYBE_STATE = {
    True: "Сомнительные кастинги: присылаю (/maybe — только точные)",
    False: "Сомнительные кастинги: не присылаю (/maybe — присылать)",
}

INVITE_TTL = 7 * 86400  # s; an /invite link not used by then no longer works
MAX_DAYS = 3650  # the longest time /invite and /extend give

WEBAPP_HOWTO = ("Расскажи о себе, чтобы я знал, какие кастинги присылать: открой профиль "
                "и ответь на то, что для тебя важно.")

PROFILE_HOWTO = """\
Пришли /profile и дальше текст целиком, своими словами. Я учитываю только то, что \
в нём написано, и ничего не додумываю. Напиши:
• кто ты: пол, возраст, игровой возраст, рост, внешность, особенности (брекеты, тату);
• в каком городе ищешь работу и готов ли ездить в другие;
• что присылать, а что не надо, и сколько должны платить;
• в какие дни не присылать: каждую дату на своей строке, числом (20.12), а не «завтра»; \
время, если не весь день, и «не присылай» или условие, при котором присылать;
• насколько строго отбирать: присылать сомнительное или только то, что точно подходит.
Например:

/profile Девушка, 24 года, игровой возраст 20-28. Рост 168, шатенка, глаза карие. \
На запястье тату.
Живу в Москве, по Подмосковью езжу, в другие города - только если дорогу оплачивают.
Присылай кастинги, съёмки, массовку, рекламу, а также промо и разовые подработки на \
мероприятиях. Не присылай бесплатную работу, постоянную работу с графиком и курьеров.
Оплата не меньше 5000 за полную смену (12 часов).
22.12 весь день - не присылай.
23.12 с 10:00 до 15:00 - присылай, только если оплата выше 20000.
Присылай только то, в чём уверен."""

# {account}: the reader account. The owner adds it to closed chats, not the bot.
ADD_HOWTO = """\
Чтобы я смотрел чат, пришли ссылку на него или на любой пост из него (на посте: \
«Копировать ссылку»). Можно несколько ссылок в одном сообщении.
Чаты я читаю своим аккаунтом {account}: в закрытые чаты добавляют его, а не этого бота.
• Закрытый чат: пришли приглашение (t.me/+…) или добавь в чат мой аккаунт и пришли \
ссылку на пост оттуда. Если в чат пускают по заявке, я сам скажу, когда меня примут.
• Маленькая группа: у неё нет ссылок на посты. Добавь в неё мой аккаунт и напиши \
/add и название группы.
• Много чатов сразу: сложи их в папку (Настройки → Папки), «Поделиться папкой» → \
«Создать ссылку» и пришли ссылку. Чаты из неё я добавлю, а папку у себя удалю. \
Потом в неё можно сложить следующие чаты: создай на неё новую ссылку (в старой \
новые чаты надо отметить) и пришли."""

NOT_CONNECTED = (
    "Я сейчас не подключён к Telegram, поэтому не вижу чаты. "
    "Напиши админу сервера."
)

# What the owner is told when posts are not being checked. He doesn't see
# the server's log: he hears of every lasting problem, once per kind of
# problem, and the technical detail goes along for whoever fixes it. These
# headlines are also the keys of what he was told (trouble_told).
LLM_DOWN = (
    "Модель, которая проверяет посты, сейчас не работает, поэтому новые посты я "
    "пока не проверяю. Напиши админу сервера."
)
TROUBLE_PART = "Что-то сломалось: часть постов я сейчас не проверяю. Напиши админу сервера."
TROUBLE_ALL = "Что-то сломалось: я сейчас вообще не проверяю посты. Напиши админу сервера."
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
    # The formatting of the text (bold, links), as Telegram's entities: the
    # first message's with text; later parts of an album go plain.
    entities: list = field(default_factory=list)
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
            if not post.text:
                # The text is stripped: leading blanks shift the offsets.
                shift = _u16(m.raw_text) - _u16(m.raw_text.lstrip())
                post.entities = [_moved(e, -shift) for e in m.entities or [] if e.offset >= shift]
            post.text = f"{post.text}\n\n{m.raw_text}".strip()
        # Real photos only: Message.photo also returns link-preview images,
        # whose download may be a whole video.
        if isinstance(m.media, types.MessageMediaPhoto) and m.media.photo:
            post.photos.append(m)
        fwd = m.fwd_from
        if post.fwd_key is None and fwd and fwd.from_id and fwd.channel_post:
            post.fwd_key = f"f:{utils.get_peer_id(fwd.from_id)}:{fwd.channel_post}"
    return [p for p in posts if p.photos or len(p.text) >= MIN_TEXT]


def _u16(s: str) -> int:
    """Length as Telegram counts entity offsets: in UTF-16 code units."""
    return len(s.encode("utf-16-le")) // 2


def _moved(entity, by: int):
    e = copy.copy(entity)
    e.offset += by
    return e


def _cut_to(entity, end: int):
    e = copy.copy(entity)
    e.length = end - e.offset
    return e


def _copy_text(post: Post, mark: str | None, limit: int) -> tuple[str, list, bool]:
    """The text of a casting's copy: the post's text with its formatting,
    then a line with the mark (if any) and the chat's name linked to the
    post. Also whether the post's text had to be cut to fit limit."""
    title = getattr(post.entity, "title", "") or "Пост"
    head = f"{mark} · " if mark else ""
    footer = head + title
    body = post.text
    entities = [e for e in post.entities if not isinstance(e, COPY_DROP)]
    cut = len(body) + len(footer) + 2 > limit
    if cut:
        body = body[:max(limit - len(footer) - 3, 0)].rstrip()
    # Also uncut: the post's text was stripped, an entity may run past it.
    end = _u16(body)
    entities = [e if e.offset + e.length <= end else _cut_to(e, end) for e in entities if e.offset < end]
    if cut:
        body += "…"
    text = f"{body}\n\n{footer}" if body else footer
    if link := _link(post.entity, post.msg_ids[0]):
        entities.append(types.MessageEntityTextUrl(_u16(text) - _u16(title), _u16(title), link))
    return text, entities, cut


def _plain_text(post: Post, mark: str | None) -> tuple[str, list]:
    """The copy's text without the post's own formatting: for a copy
    Telegram refused (a broken entity, say)."""
    bare = copy.copy(post)
    bare.entities = []
    text, entities, _ = _copy_text(bare, mark, TEXT_MAX)
    return text, entities


# Telegram's 400s that mean the person can't be reached, not the copy's fault.
UNREACHABLE = (errors.InputUserDeactivatedError, errors.PeerIdInvalidError, errors.UserIdInvalidError)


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
    if name := _username(entity):
        return f"https://t.me/{name}/{msg_id}"
    if isinstance(entity, types.Channel):
        return f"https://t.me/c/{entity.id}/{msg_id}"  # works for members
    return None


def _username(entity) -> str | None:
    name = getattr(entity, "username", None)
    if not name:
        name = next((u.username for u in getattr(entity, "usernames", None) or [] if u.active), None)
    return name


async def _who(ev) -> str:
    """The sender as people know them: "Name Surname (@user)"."""
    sender = await ev.get_sender()
    name = " ".join(filter(None, [getattr(sender, "first_name", None), getattr(sender, "last_name", None)]))
    if username := getattr(sender, "username", None):
        name = f"{name} (@{username})" if name else f"@{username}"
    return name or str(ev.sender_id)


def _readable(entity) -> bool:
    """A group or channel the account is in (not left, kicked or upgraded)."""
    if isinstance(entity, types.Channel):
        return not entity.left
    if isinstance(entity, types.Chat):
        return not (entity.left or entity.deactivated or entity.migrated_to)
    return False


def _chat_line(num: int, title: str) -> str:
    return f"№ {num} «{title}»"


def _chat_lines(chats: list[tuple[int, str]], limit: int = 20) -> str:
    lines = [_chat_line(n, t) for n, t in chats[:limit]]
    if len(chats) > limit:
        lines.append(f"и ещё {len(chats) - limit}")
    return "\n".join(lines)


def _minutes(seconds: int) -> str:
    return f"{max(1, round(seconds / 60))} мин"


@dataclass
class _Added:
    """What the links in one message came to, for the reply."""

    new: list[tuple[int, str]] = field(default_factory=list)
    # In the list, but the account was out of the chat: rejoined.
    back: list[tuple[int, str]] = field(default_factory=list)
    already: list[tuple[int, str]] = field(default_factory=list)
    requested: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    folder_left: bool = False
    stopped: str = ""
    # The account's chats, read once for all the links of the message.
    dialogs: dict[int, object] | None = None

    def report(self) -> str:
        parts = []
        if self.new:
            parts.append("Добавил, смотрю:\n" + _chat_lines(self.new))
        if self.back:
            parts.append("Снова смотрю:\n" + _chat_lines(self.back))
        if self.already:
            parts.append("Уже смотрю:\n" + _chat_lines(self.already))
        if self.folder_left:
            parts.append("Папку у себя удалил, в чатах остался. В неё можно сложить следующие "
                         "чаты, создать новую ссылку (в старой новые чаты надо отметить) и прислать.")
        if self.requested:
            parts.append("Отправил заявку, жду, когда примут (сам скажу):\n"
                         + "\n".join(f"«{t}»" for t in self.requested))
        if self.problems:
            parts.append("Не получилось:\n" + "\n".join(self.problems))
        if self.stopped:
            parts.append(self.stopped)
        return "\n\n".join(parts) or "В сообщении не нашёл ссылок на чаты."


def _chunks(text: str, size: int = 4000) -> list[str]:
    """A text cut at line ends into messages that fit Telegram's 4096 characters."""
    out: list[str] = []
    for line in text.split("\n"):
        if out and len(out[-1]) + 1 + len(line) <= size:
            out[-1] += "\n" + line
        elif line:  # a new message doesn't start with an empty line
            out.append(line[:size])
    return out


def _describe(e: BaseException | None) -> str:
    """An error, short, for the owner to pass on."""
    if e is None:
        return "unknown error"
    return f"{type(e).__name__}: {e}"[:300]


def _days(arg: str) -> int | None:
    """A number of days as typed ("30", "30 дней"), None if it isn't one."""
    m = re.fullmatch(r"(\d{1,4})\s*(?:д|дн|день|дня|дней)?\.?", arg.strip().lower())
    return int(m.group(1)) if m and 1 <= int(m.group(1)) <= MAX_DAYS else None


def _end_of_day(start: float, days: int) -> int:
    """The end (in Moscow) of the day that many days after start's: "до 22.01"
    then holds for all of the 22nd."""
    day = dt.datetime.fromtimestamp(start, MSK).date() + dt.timedelta(days=days + 1)
    return int(dt.datetime.combine(day, dt.time(), MSK).timestamp())


def _last_day(until: int) -> str:
    return dt.datetime.fromtimestamp(until - 1, MSK).strftime("%d.%m.%Y")


def _ago(seconds: float) -> str:
    minutes = int(seconds) // 60
    if minutes < 120:
        return f"{minutes} мин"
    if minutes < 48 * 60:
        return f"{minutes // 60} ч"
    return f"{minutes // 1440} дн"


# A chat that some poll could not check: its title, its number in the list,
# whether it could not be read at all (else a post in it is held), the error.
Failed = dict[int, tuple[str, int, bool, BaseException]]
MAX_LISTED = 10


def _channel_lines(failed: Failed) -> str:
    lines = [
        f"{_chat_line(num, title)}: " + (
            f"не получается его читать. Если чат больше не нужен: /remove {num}"
            if unread else "в нём есть пост, который не получается проверить."
        )
        for title, num, unread, _ in list(failed.values())[:MAX_LISTED]
    ]
    if len(failed) > MAX_LISTED:
        lines.append(f"И ещё чатов: {len(failed) - MAX_LISTED}.")
    return "\n".join(lines)


def _channel_details(failed: Failed) -> str:
    return "; ".join(f"{peer}: {_describe(e)}" for peer, (*_, e) in list(failed.items())[:MAX_LISTED])


class ModelSkipped(Exception):
    """The model was not asked: it failed on everything else this poll."""


def _per_post_error(e: BaseException) -> bool:
    """Whether the error may be this one post's fault, rather than an outage.

    Outages (network, rate limits, server errors, bad key or balance, Telegram
    flood waits or a revoked session) hold every post back until they pass.
    Anything else counts against the post.
    """
    if isinstance(e, (ModelSkipped, NoCredit)):
        return False
    if isinstance(e, (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError,
                      anthropic.APIConnectionError, anthropic.RateLimitError)):
        return False
    if isinstance(e, (openai.APIStatusError, anthropic.APIStatusError)) and (
            e.status_code in LLM_FATAL_STATUS or e.status_code >= 500):  # Anthropic: 529 overloaded
        return False
    if isinstance(e, (errors.FloodWaitError, errors.UnauthorizedError, errors.ServerError,
                      errors.TimedOutError, errors.AuthKeyError, errors.AuthKeyNotFound,
                      ConnectionError, OSError, asyncio.TimeoutError)):
        return False
    return True


def _tokens(v) -> str:
    """A verdict's tokens for the log: "in/out", to compare models' cost."""
    return f"{v.usage[0]}/{v.usage[1]}" if v.usage else "?"


def _lasting_send_error(e: BaseException) -> bool:
    """Whether a message to someone failed for good (blocked bot, account
    gone, unknown user) rather than for now (network, flood wait, timeout)."""
    if isinstance(e, (errors.FloodWaitError, errors.ServerError, errors.TimedOutError,
                      errors.UnauthorizedError, ConnectionError, OSError, asyncio.TimeoutError)):
        return False
    return isinstance(e, (errors.RPCError, ValueError))


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(cfg.state_dir / "state.db")
        self.llm = Classifier(cfg, fallback_model=cfg.llm_fallback_model or None)
        # Models tried alongside for comparison (LLM_SHADOW_MODELS): their
        # verdicts only go to the log. In the background, a few at a time:
        # they never hold up a post or count as the model's failures.
        self.shadows = [Classifier(cfg, model, key, effort, timeout=SHADOW_TIMEOUT, retries=0)
                        for model, effort, key in cfg.llm_shadow]
        self.shadow_skipped = 0
        self.shadow_sem = asyncio.Semaphore(SHADOW_CONCURRENCY)
        self.shadow_tasks: set[asyncio.Task] = set()
        # catch_up: the owner's messages sent while the service was down
        # (deploy, reboot, login) are handled after the start, not dropped.
        self.bot = TelegramClient(
            QuietSession(str(cfg.state_dir / "bot")), cfg.api_id, cfg.api_hash,
            catch_up=True, **RECONNECT,
        )
        # Reads channel history; its updates (new messages) say which chat
        # to read now (on_chat_message).
        self.user = TelegramClient(
            QuietSession(str(cfg.state_dir / "user")), cfg.api_id, cfg.api_hash,
            **USER_DEVICE, **RECONNECT,
        )
        self.tg_sem = asyncio.Semaphore(TG_CONCURRENCY)
        self.llm_sem = asyncio.Semaphore(LLM_CONCURRENCY)
        self.wake = asyncio.Event()

        # The chats of the list the account can read, as last refreshed, and
        # their numbers in the list.
        self.channels: dict[int, object] = {}
        self.nums: dict[int, int] = {}
        self.channels_at = 0.0
        # Chats of the list the account is no longer in: peer -> (num, title).
        self.gone: dict[int, tuple[int, str]] = {}
        # The owner's commands that change the list and the refresh that
        # rebuilds it from the account's chats: one at a time, or a chat
        # joined during the refresh would count as one the account left.
        self.list_lock = asyncio.Lock()
        # Join requests aren't checked before this (monotonic): a flood wait.
        self.invites_paused_until = 0.0
        # How the owner finds the reader account (see account()).
        self.account_name: str | None = None
        # The bot's username, for /invite links, and its id (a casting it sent,
        # forwarded to the application bot, is read from the original post).
        self.bot_name: str | None = None
        self.bot_id: int | None = None
        # The application bot (APPLY_BOT_TOKEN): replies to castings from
        # each person's form; a "📝 Заявка" button under each casting.
        self.apply = None
        # The Mini App's server side, if it has an address.
        self.web = None
        if cfg.webapp_url and cfg.webapp_socket:
            from .web import Web
            self.web = Web(self, cfg.webapp_socket)
        if cfg.apply_bot_token:
            from .apply import ApplyBot
            self.apply = ApplyBot(self, cfg.apply_bot_token)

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
        # A copy's photos that went out while its text didn't yet, by
        # (uid, peer, msg_id): not sent again when the text is retried
        # (see _send_copy). Dropped with the post (_done).
        self.copy_media: dict[tuple[int, int, int], list[int]] = {}
        # The last check whether the bot reaches Telegram (see bot_reachable).
        self.probe: asyncio.Future | None = None
        self.probe_at = 0.0  # monotonic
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
        # Chats to read soon because a new message came (see on_chat_message):
        # peer -> when (monotonic). One read of a chat at a time (chat_locks):
        # two at once would both take the same posts, and one could move the
        # cursor past a post the other is still failing on.
        self.quick_due: dict[int, float] = {}
        self.quick_wake = asyncio.Event()
        self.quick_task: asyncio.Task | None = None
        self.quick_reads: set[asyncio.Task] = set()
        # Chats a quick read is running (or waiting on the lock) for: one at a
        # time per chat, plus at most one due, however busy the chat is.
        self.quick_running: set[int] = set()
        self.chat_locks: dict[int, asyncio.Lock] = {}
        # Dedup keys of posts being classified right now, in any channel.
        self.inflight: set[str] = set()
        # Per post (peer, msg_id): counted failures and the time of the
        # first one; a restart just allows a few more.
        self.attempts: dict[tuple[int, int], tuple[int, float]] = {}
        # One hit at a time per person: two copies of a casting from two chats
        # at once must not both pass the same-casting check.
        self.hit_locks: dict[int, asyncio.Lock] = {}
        # A better copy on its way (by its send key) and the message it replaces:
        # kept across a notify timeout, so the old one still goes once it's out.
        self.replacing: dict[str, int] = {}
        # Verdicts of posts whose delivery failed, per (peer, msg_id, person):
        # not asked of the model again.
        self.verdicts: dict[tuple[int, int, int], object] = {}

    profile_woke = 0.0  # when a changed profile last started a poll

    @property
    def owner(self) -> int:
        return self.cfg.owner_id

    def _wake_for_profile(self) -> None:
        """A poll right away, but not one after another: each reads all the
        chats, and Telegram would make the reader account wait."""
        if time.time() - self.profile_woke > 120:
            self.profile_woke = time.time()
            self.wake.set()

    @property
    def profile(self) -> str | None:
        return self.profile_of(self.owner)

    def _own_key(self, key: str, uid: int) -> str:
        return key if uid == self.owner else f"{key}:{uid}"

    def has_access(self, uid: int) -> bool:
        return uid == self.owner or self.store.is_member(uid)

    def answers(self, uid: int) -> dict:
        """The profile filled in in the Mini App (profile.py); "started":
        castings go by it, not by the text sent with /profile."""
        return json.loads(self.store.get(self._own_key("answers", uid)) or "{}")

    def profile_of(self, uid: int, day: dt.date | None = None) -> str | None:
        """What the filter reads about someone, for a post of that day (today
        by default)."""
        answers = self.answers(uid)
        if answers.get("started"):
            return profile.render(answers, day or dt.datetime.now(MSK).date())
        return self.store.get(self._own_key("profile", uid))

    def profile_state(self, uid: int) -> dict:
        """What the Mini App shows."""
        answers = self.answers(uid)
        started = bool(answers.pop("started", False))
        return {
            "answers": answers,
            "started": started,
            # Castings go by the text sent earlier until these answers are started.
            "old": not started and self.store.get(self._own_key("profile", uid)) is not None,
            "maybe": self.wants_maybe(uid),
            "text": profile.render(answers, dt.datetime.now(MSK).date()),
        } | ({} if self.apply is None else {
            "form": self.form_of(uid) | {"other": self.store.get(f"anketa:{uid}") or ""},
            "files": self.files_of(uid),
            "form_text": self.anketa_of(uid) or "",
            "bot": self.apply.name,
        })

    # The second part of the profile (form.py), for the application bot only.

    def form_of(self, uid: int) -> dict:
        return json.loads(self.store.get(f"form:{uid}") or "{}")

    def files_of(self, uid: int) -> dict[str, list[int]]:
        """The photos and videos to attach: messages in the application
        bot's chat, by kind (form.FILES)."""
        return json.loads(self.store.get(f"files:{uid}") or "{}")

    def set_files(self, uid: int, files: dict[str, list[int]]) -> None:
        self.store.set(f"files:{uid}", json.dumps(files))

    def anketa_of(self, uid: int) -> str | None:
        """What the application bot writes from; None if it wasn't filled in."""
        filled, other = self.form_of(uid), self.store.get(f"anketa:{uid}") or ""
        if not filled and not other:
            return None
        return form.render(filled, self.answers(uid), other, dt.datetime.now(MSK).date())

    def _change_form(self, uid: int, change, files) -> list[str]:
        bad = []
        if change is not None:
            change = dict(change) if isinstance(change, dict) else change
            if isinstance(change, dict) and "other" in change:
                try:
                    other = form.OTHER(change.pop("other") or "")
                    if other:
                        self.store.set(f"anketa:{uid}", other)
                    else:
                        self.store.delete(f"anketa:{uid}")
                except ValueError:
                    bad.append("form.other")
            new, refused = form.patch(self.form_of(uid), change)
            self.store.set(f"form:{uid}", json.dumps(new, ensure_ascii=False))
            bad += refused
        if files is not None:
            # The Mini App only takes files away, those the person saw there:
            # sent late, it must not take newer ones. They come through the chat.
            if isinstance(files, dict) and all(k in form.FILES and isinstance(v, list) for k, v in files.items()):
                left = {k: [i for i in ids if i not in files.get(k, [])] for k, ids in self.files_of(uid).items()}
                self.set_files(uid, {k: ids for k, ids in left.items() if ids})
            else:
                bad.append("files")
        return bad

    def change_answers(self, uid: int, change: dict) -> list[str]:
        """Saves a change made in the Mini App; the keys refused."""
        change = dict(change)
        form_bad = self._change_form(uid, change.pop("form", None), change.pop("files", None))
        maybe, start = change.pop("maybe", None), change.pop("started", None)
        answers, bad = profile.patch(self.answers(uid), change, dt.datetime.now(MSK).date())
        bad += form_bad
        if start is not None:
            # Without these two the roles of everyone would come.
            if start is True and answers.get("sex") and answers.get("age"):
                if not answers.get("started"):
                    log.info("user %s: castings by the Mini App's profile from now on", uid)
                    self._wake_for_profile()
                answers["started"] = True
            else:
                bad.append("started")
        self.store.set(self._own_key("answers", uid), json.dumps(answers, ensure_ascii=False))
        if maybe is True:
            self.store.delete(self._own_key("no_maybe", uid))
        elif maybe is False:
            self.store.set(self._own_key("no_maybe", uid), "1")
        elif maybe is not None:
            bad.append("maybe")
        if bad:
            # Keys that look like ours only: the rest is the sender's own text,
            # and casting-filter's log is read by scripts.
            ours = [b for b in bad if re.fullmatch(r"[a-z_]{1,12}(\.[a-z0-9_-]{1,12})?", b)]
            log.warning("Mini App: refused from %s: %s, %d unknown", uid, ", ".join(ours[:20]) or "-", len(bad) - len(ours))
        return bad

    def _app_button(self, text: str = "Открыть профиль", screen: str = ""):
        """A button that opens the Mini App."""
        url = self.cfg.webapp_url + "/" + (f"?s={screen}" if screen else "")
        return types.KeyboardInlineButton(text, types.InlineButtonTypeWebView(url))

    def _help(self, text: str) -> str:
        return text.replace(PROFILE_LINE, WEBAPP_LINES) if self.web else text

    def _commands(self, commands: list[tuple[str, str]]) -> list[types.BotCommand]:
        if self.web and commands[0][0] == "profile":
            commands = [commands[0], DATES_COMMAND, *commands[1:]]
        return [types.BotCommand(c, d) for c, d in commands]

    def is_admin(self, uid: int) -> bool:
        """Someone besides the owner who may change the list of chats: set on
        the server, or an invited user the owner made one."""
        return uid in self.cfg.admin_ids or (
            self.store.get(f"admin:{uid}") is not None and self.store.is_member(uid))

    def audience(self, day: dt.date | None = None) -> list[tuple[int, str]]:
        """(uid, profile) of everyone posts are checked for: the owner and the
        users he invited, those with a profile and time left. day: the post's."""
        uids = [self.owner, *(uid for _, uid, _ in self.store.members() if self.store.is_member(uid))]
        return [(uid, p) for uid in uids if (p := self.profile_of(uid, day))]

    def wants_maybe(self, uid: int) -> bool:
        """Whether to send the posts the model is unsure of (/maybe); yes by default."""
        return self.store.get("no_maybe" if uid == self.owner else f"no_maybe:{uid}") is None

    def _sent(self, day: dict[str, int], uid: int) -> int:
        """Of a day's verdicts, how many went out by the current /maybe setting."""
        return day.get("yes", 0) + (day.get("maybe", 0) if self.wants_maybe(uid) else 0)

    def _stat_id(self, uid: int) -> int:
        return 0 if uid == self.owner else uid

    def _post_key(self, kind: str, post: "Post", uid: int) -> str:
        """Key of a message about a post to one person (see notify). The
        owner's keys are as they were before there were other users."""
        base = f"{kind}:{post.peer}:{post.msg_ids[0]}"
        return base if uid == self.owner else f"{base}:{uid}"

    def _seen_prefix(self, uid: int) -> str:
        """Dedup keys are per person: the owner's are as they always were."""
        return "" if uid == self.owner else f"u{uid}:"

    def _sending_any(self, kind: str, peer: int, msg_id: int) -> bool:
        """Whether a message of this kind about this post, to anyone, is on its way."""
        base = f"{kind}:{peer}:{msg_id}"
        return any(k == base or k.startswith(base + ":") for k in self.sending)

    def progress(self) -> None:
        if _QUICK.get():
            return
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

    async def notify(self, key: str, text: str, to: int | None = None, **kwargs):
        """Send a message to the owner (or to `to`); the message sent. Raises
        if it wasn't delivered.

        Gives up waiting after NOTIFY_TIMEOUT (Telethon would wait for an
        unreachable DC forever) but never sends the same message twice: a
        request can't be taken back from Telethon's queue, it goes out once
        the connection is back. So the send stays pending under its key,
        and the next call for that key waits for the same one.
        """
        to = self.owner if to is None else to
        return await self._deliver(key, to, lambda: self.bot.send_message(to, text, **kwargs))

    async def _deliver(self, key: str, to: int, send_it):
        """notify, for any sending: send_it() makes the request(s)."""
        send = self.sending.get(key)
        if send is None:
            send = asyncio.ensure_future(send_it())
            # Its error is read below, or never if nobody asks again.
            send.add_done_callback(lambda t: t.cancelled() or t.exception())
            self.sending[key] = send
        done, _ = await asyncio.wait({send}, timeout=NOTIFY_TIMEOUT)
        if not done:
            raise TimeoutError(f"not delivered within {NOTIFY_TIMEOUT} s, still trying")
        self.sending.pop(key, None)
        if to != self.owner:
            return send.result()
        try:
            sent = send.result()
        except (errors.UserIsBlockedError, errors.InputUserDeactivatedError):
            self.owner_blocked = True
            raise
        self.owner_blocked = False
        return sent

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
        can't be read may just be removed from the list). Each is named
        once; one that starts failing later is told on its own once it has
        failed poll after poll for TROUBLE_WARN.
        """
        async with self.trouble_lock:  # the watchdog may call this too
            old = self.store.get("trouble_since")
            if old is not None and self._went_out(f"recovered:{old}"):
                # "All works again" is on its way, late: that episode is
                # over, this is a new one, told anew.
                self._clear_trouble()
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
                    "Ещё не проверяю посты из чатов:\n" + _channel_lines(fresh)
                    + f"\n\nДля админа сервера: {_channel_details(fresh)}"
                )
            else:
                if not urgent and now - start < TROUBLE_WARN:
                    return
                key = f"trouble:{start}:{headline}"
                text = (
                    headline + (f" {NOT_LOST}" if not_lost else "")
                    + (f"\n\nЧаты:\n{_channel_lines(fresh)}" if fresh else "")
                    + "\n\nДля админа сервера: "
                    + (_channel_details(fresh) if fresh else detail)
                )
            if key not in self.sending and not await self.bot_reachable():
                # No way to him now (no internet, say). Sent anyway, it would
                # wait in Telethon's queue and arrive with the connection,
                # maybe after the trouble is over: an alarm for nothing. The
                # next call tries again; if it's over by then, poll_ok says
                # so in the past tense.
                self.store.set("trouble_missed", "1")
                return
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
            if told:
                if not await self.tell(f"recovered:{start}", RECOVERED):
                    return
            elif self.store.get("trouble_missed"):
                # He was due a warning, but the bot couldn't reach Telegram
                # while the trouble lasted: one message, in the past tense.
                text = (f"Был сбой: примерно {_ago(time.time() - float(start))} не все посты проверялись, "
                        "а написать тебе об этом не получалось: не было связи с Telegram. Сейчас всё "
                        "снова работает, отложенные посты проверяю.")
                if not await self.tell(f"recovered:{start}", text):
                    return
            self._clear_trouble()

    def _clear_trouble(self) -> None:
        self.store.delete("trouble_since")
        self.store.delete("trouble_told")
        self.store.delete("trouble_missed")

    async def bot_reachable(self) -> bool:
        """Whether the bot gets through to Telegram right now, by a cheap
        request. One still on its way (the connection is down) is a no at
        once, so they don't pile up in Telethon's queue."""
        if self.probe is not None and not self.probe.done():
            if time.monotonic() - self.probe_at < PROBE_STALE:
                return False
            # Should a request ever get lost in Telethon, a probe that never
            # ends must not hold every warning back for good.
            log.warning("the bot's check of Telegram has hung for %s: starting a new one",
                        _ago(time.monotonic() - self.probe_at))
        self.probe = asyncio.ensure_future(self.bot(functions.updates.GetStateRequest()))
        self.probe.add_done_callback(lambda t: t.cancelled() or t.exception())
        self.probe_at = time.monotonic()
        try:
            await asyncio.wait_for(asyncio.shield(self.probe), PROBE_TIMEOUT)
        except asyncio.CancelledError:
            if not self.probe.cancelled():
                raise  # the caller is being cancelled
            return False  # Telethon dropped it (a disconnect)
        except Exception as e:
            log.info("the bot can't reach Telegram right now: %r", e)
            return False
        return True

    async def tell_gone(self) -> None:
        """Chats of the list the account is no longer in. The other chats are
        read all the same, so these are told on their own, each chat once."""
        if not self.channels_at:
            return  # not refreshed since the start: self.gone isn't known
        told = set((self.store.get("told_gone") or "").split())
        fresh = {p: c for p, c in self.gone.items() if str(p) not in told}
        if fresh:
            nums = " ".join(str(n) for n, _ in fresh.values())
            text = (
                "Меня больше нет в этих чатах (выгнали, или чат удалён), посты из них я не вижу:\n"
                + _chat_lines(list(fresh.values()), MAX_LISTED)
                + f"\n\nЕсли они больше не нужны: /remove {nums}\n"
                "Если меня вернут в чат, я снова начну его смотреть сам."
            )
            if await self.tell("gone:" + ",".join(sorted(map(str, fresh))), text):
                told.update(map(str, fresh))
        # A chat back in reach, or removed, is told anew if it goes again.
        told &= set(map(str, self.gone))
        self.store.set("told_gone", " ".join(sorted(told)))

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
        self.bot_id = int(self.cfg.bot_token.split(":")[0])
        # Always, so a button from before the application bot was turned off
        # gets an answer rather than spinning.
        self.bot.add_event_handler(self.on_apply_button, events.CallbackQuery(pattern=rb"apply:"))
        self.bot.add_event_handler(self.on_miss_button, events.CallbackQuery(pattern=rb"(un)?miss:"))
        self.user.add_event_handler(self.on_chat_message, events.NewMessage(func=lambda e: not e.is_private))

        # systemctl stop: disconnect cleanly, so the sessions get saved.
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop)
        # Nothing that talks to the reader account's DC before this: if it
        # is unreachable, the poll hangs, and the watchdog notices.
        self.poller = asyncio.create_task(self.poll_loop())
        self.poller.add_done_callback(self._poller_done)
        self.watchdog_task = asyncio.create_task(self.watchdog())
        self.quick_task = asyncio.create_task(self.quick_loop())
        # In the background, with a time limit: an unreachable DC must not
        # hold up the castings.
        if self.web is not None:
            try:
                await self.web.start()
            except Exception:
                log.exception("the Mini App's server didn't start, carrying on without it")
        self.apply_task = asyncio.create_task(self._start_apply()) if self.apply is not None else None
        try:
            try:
                me = await self.bot.get_me()
                self.bot_name = me.username
                log.info("bot @%s up, owner %s, users %d", me.username, self.owner, len(self.store.members()))
                await self.bot(
                    functions.bots.SetBotCommandsRequest(
                        scope=types.BotCommandScopeDefault(),
                        lang_code="",
                        commands=self._commands(MEMBER_COMMANDS),
                    )
                )
                # Their own menus: the owner's, the admins'; with the Mini App
                # everyone's, for the button.
                admins = [u for _, u, _ in self.store.members() if self.web or self.is_admin(u)]
                for uid in dict.fromkeys([self.owner, *admins, *self.cfg.admin_ids]):
                    await self.set_menu(uid)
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
            tasks = [t for t in (self.poller, self.watchdog_task, self.quick_task, *self.quick_reads,
                                 *self.shadow_tasks, getattr(self, "apply_task", None)) if t is not None]
            for t in tasks:
                t.cancel()
            for t in tasks:
                try:
                    await t
                except BaseException:
                    pass
            if self.web is not None:
                try:
                    await asyncio.wait_for(self.web.stop(), NOTIFY_TIMEOUT)
                except Exception:
                    log.exception("stopping the Mini App's server")
            await self.bot.disconnect()
            if self.apply is not None:
                try:
                    await asyncio.wait_for(self.apply.stop(), NOTIFY_TIMEOUT)
                except Exception:
                    log.exception("stopping the application bot")
            await self.user.disconnect()
            self.store.close()
        if self.poller_failed:
            raise SystemExit(1)  # systemd restarts the service

    async def _start_apply(self) -> None:
        """Until it's up: a slow network at boot must not leave it off for
        days. Meanwhile a tap on "📝 Заявка" hears it isn't answering now."""
        delay = APPLY_START_TIMEOUT
        while True:
            try:
                await asyncio.wait_for(self.apply.start(), APPLY_START_TIMEOUT)
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # The castings go on without it.
                log.error("the application bot didn't start (%r), trying again in %s", e, _ago(delay))
                try:
                    await asyncio.wait_for(self.apply.stop(), NOTIFY_TIMEOUT)
                except Exception:
                    pass
            await asyncio.sleep(delay)
            delay = min(delay * 2, 3600)

    def stop(self) -> None:
        log.info("stopping")
        self.stopping = True
        # The poller first: a poll finishing against a disconnected bot
        # would record trouble that isn't there.
        for t in (self.poller, self.watchdog_task, self.quick_task, *self.quick_reads):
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

    # Bot: messages from the owner and the users he invited

    async def on_message(self, ev) -> None:
        uid = ev.sender_id
        text = (ev.raw_text or "").strip()
        mark = f"last_command:{self.cfg.bot_token.split(':')[0]}"
        member = uid == self.owner or self.store.is_member(uid)
        admin = uid != self.owner and self.is_admin(uid)
        if not member:
            # An admin set on the server may join by an invite too: castings then.
            m = re.fullmatch(r"/start\s+(\S+)", text)
            if m and await self.join(ev, m.group(1)):
                # Not again as a member's /start if catch_up replays it.
                self.store.set(mark, str(max(ev.id, int(self.store.get(mark) or 0))))
                return
            if not admin:
                log.info("message from %s, who is neither the owner nor invited", uid)
                return
        # catch_up replays the messages since the bot's session was last
        # saved (hourly): after a crash, a link and a /remove of the same
        # chat would replay as a rejoin. Marked before it is handled: a crash
        # in the middle costs that one command, not a second run of it.
        # Message ids count per bot, across all its chats: another BOT_TOKEN
        # starts anew (hence the bot's id in the mark).
        if ev.id <= int(self.store.get(mark) or 0):
            log.info("message %s handled before, skipped", ev.id)
            return
        self.store.set(mark, str(ev.id))
        m = re.match(r"^(/\w+)(?:@\w+)?\s*(.*)$", text, re.S)
        cmd, arg = (m.group(1).lower(), m.group(2).strip()) if m else ("", "")
        # Links hidden behind words count too (a forwarded list of chats).
        urls = " ".join(e.url for e in ev.message.entities or [] if isinstance(e, types.MessageEntityTextUrl))
        lists = uid == self.owner or admin  # may change the list of chats
        try:
            changed = None  # an admin's change to the list, for the owner
            if cmd == "/profile" and member:
                await self.cmd_profile(ev, arg, uid)
            elif cmd == "/dates" and member and self.web:
                await ev.respond("Когда ты не можешь работать?",
                                 buttons=self._app_button("Открыть календарь", "dates"))
            elif cmd == "/start" and arg == "form" and member and self.web:  # from the application bot
                await ev.respond("Анкета для заявок:", buttons=self._app_button("Открыть анкету", "form"))
            elif cmd == "/maybe" and member:
                await self.cmd_maybe(ev, uid)
            elif cmd == "/list" and lists:
                await self.cmd_list(ev)
            elif cmd == "/remove" and lists:
                changed = await self.cmd_remove(ev, arg)
            elif cmd == "/add" and lists and not LINK.search(f"{arg} {urls}"):
                changed = await self.cmd_add(ev, arg)
            elif cmd in ("", "/add") and lists and LINK.search(f"{text} {urls}"):
                changed = await self.cmd_links(ev, f"{text} {urls}")
            elif cmd == "/news" and (uid == self.owner or uid in self.cfg.admin_ids):
                await self.cmd_news(ev, arg, uid)
            elif uid != self.owner:
                if cmd == "/status" and member:
                    await self.cmd_member_status(ev, uid)
                else:
                    await self.cmd_member_start(ev, uid)
            elif cmd == "/invite":
                await self.cmd_invite(ev, arg)
            elif cmd == "/extend":
                await self.cmd_extend(ev, arg)
            elif cmd == "/users":
                await self.cmd_users(ev)
            elif cmd == "/kick":
                await self.cmd_kick(ev, arg)
            elif cmd == "/admin":
                await self.cmd_admin(ev, arg)
            elif cmd == "/status":
                await self.cmd_status(ev)
            else:  # /start, anything else
                await self.cmd_start(ev)
            if changed and uid != self.owner:
                # His list: he hears of every change someone else makes.
                if len(changed) > 3500:
                    changed = changed[:3500].rsplit("\n", 1)[0] + "\n…"
                await self.tell(f"list_change:{ev.id}", f"{await _who(ev)} изменил(а) список чатов.\n\n{changed}")
        except Exception as e:
            log.exception("handling %r failed", text[:50])
            await ev.respond(
                "Что-то сломалось, команду я не выполнил. Напиши админу сервера.\n\n"
                f"Для него: {_describe(e)}",
                parse_mode=None,
            )

    async def set_menu(self, uid: int) -> None:
        """The command menu someone sees: the owner's, an admin's, or the
        invited users' default. A bot only knows a person once they have
        written to it: until then, no menu of their own."""
        if uid == self.owner:
            commands = COMMANDS
        elif self.is_admin(uid):
            commands = (MEMBER_COMMANDS if self.store.is_member(uid) else []) + LIST_COMMANDS
        else:
            commands = None
        try:
            scope = types.BotCommandScopePeer(await self.bot.get_input_entity(uid))
            if commands is None:
                await self.bot(functions.bots.ResetBotCommandsRequest(scope=scope, lang_code=""))
            else:
                await self.bot(functions.bots.SetBotCommandsRequest(
                    scope=scope, lang_code="", commands=self._commands(commands)))
            # Left of the input field: the Mini App for those it opens for,
            # else the list of commands.
            peer = await self.bot.get_input_entity(uid)
            await self.bot(functions.bots.SetBotMenuButtonRequest(
                user_id=types.InputUser(peer.user_id, peer.access_hash),
                button=types.BotMenuButton("Профиль", self.cfg.webapp_url + "/")
                if self.web and self.has_access(uid) else types.BotMenuButtonDefault()))
        except Exception as e:
            (log.warning if uid == self.owner else log.info)("command menu for %s: %r", uid, e)

    async def account(self) -> str:
        """The reader account, as the owner can find it: he adds it to closed chats, not the bot."""
        if self.account_name is None:
            try:
                me = await asyncio.wait_for(self.user.get_me(), AUTH_CHECK_TIMEOUT)
                name = " ".join(filter(None, [me.first_name, me.last_name]))
                if me.username:
                    self.account_name = f"@{me.username}" + (f" ({name})" if name else "")
                elif name:
                    self.account_name = f"«{name}»"
            except Exception as e:
                log.warning("reading the reader account's name: %r", e)
        return self.account_name or "(какой именно, знает админ сервера)"

    async def add_howto(self) -> str:
        return ADD_HOWTO.format(account=await self.account())

    async def cmd_start(self, ev) -> None:
        steps = []
        if not self.profile:
            steps.append(self._profile_howto())
        if not self.store.chats():
            steps.append(await self.add_howto())
        if await self.authorized_now() is False:
            steps.append(NOT_CONNECTED)
        elif self.store.get("trouble_since") is not None:
            steps.append("Сейчас что-то не так. Подробности: /status")
        await ev.respond("\n\n".join(["Привет!", *steps, self._help(HELP)]), parse_mode=None,
                         buttons=self._app_button() if self.web else None)

    def _profile_howto(self) -> str:
        return WEBAPP_HOWTO if self.web else (
            "Расскажи о себе, чтобы я знал, какие кастинги присылать.\n\n" + PROFILE_HOWTO)

    async def cmd_profile(self, ev, arg: str, uid: int) -> None:
        answers = self.answers(uid)
        if self.web and (not arg or answers.get("started")):
            text = self.profile_of(uid)
            text = ("Профиль теперь меняется в приложении, а этот текст я не сохранил." if arg
                    else f"Твой профиль, как я его читаю:\n\n{text}" if text else WEBAPP_HOWTO)
            parts = [text[i:i + TEXT_MAX] for i in range(0, len(text), TEXT_MAX)]
            for part in parts[:-1]:
                await ev.respond(part, parse_mode=None)
            await ev.respond(parts[-1], parse_mode=None, buttons=self._app_button("Изменить профиль"))
            return
        if not arg:
            # Three messages: the profile alone in its own, so that copying it
            # whole to edit doesn't bring the howto and its example along.
            current = self.profile_of(uid)
            for text in ("Твой профиль:", f"/profile {current}" if current else "(пока пусто)",
                         "Чтобы изменить: " + PROFILE_HOWTO):
                # parse_mode=None: the text as written, ** and _ included.
                await ev.respond(text, parse_mode=None)
            return
        self.store.set(self._own_key("profile", uid), arg)
        if answers.pop("started", None):  # the Mini App is off now: the text counts again
            self.store.set(self._own_key("answers", uid), json.dumps(answers, ensure_ascii=False))
        self._wake_for_profile()
        await ev.respond("Профиль сохранён. Новые посты буду проверять по нему.")

    async def cmd_maybe(self, ev, uid: int) -> None:
        """Switches between sending the castings the model is unsure of and not."""
        key = "no_maybe" if uid == self.owner else f"no_maybe:{uid}"
        if self.wants_maybe(uid):
            self.store.set(key, "1")
            text = ("Теперь присылаю только то, что точно подходит. Сомнительные кастинги "
                    "не присылаю: какие-то подходящие можно пропустить. Вернуть: /maybe")
        else:
            self.store.delete(key)
            text = "Теперь снова присылаю и сомнительные кастинги. Только точные: /maybe"
        await ev.respond(text)

    # Invited users

    async def join(self, ev, token: str) -> bool:
        """Someone came by an /invite link: whether the link was good."""
        sent = self.store.get(f"invite_link:{token}")
        if sent is None:
            return False
        made, _, days = sent.partition(" ")  # "<time> <days>", no days: for good
        if time.time() - float(made) > INVITE_TTL:
            self.store.delete(f"invite_link:{token}")
            await ev.respond("Это приглашение устарело. Попроси новое.")
            return True
        self.store.delete(f"invite_link:{token}")  # one person per link: before any await
        try:
            name = await _who(ev)
        except Exception:
            self.store.set(f"invite_link:{token}", sent)
            raise
        until = _end_of_day(time.time(), int(days)) if days else None
        num = self.store.add_member(ev.sender_id, name, until)
        self.store.delete(f"expired:{ev.sender_id}")
        await self.set_menu(ev.sender_id)  # an admin's menu gets the member's commands
        log.info("user %s joined as %d%s", ev.sender_id, num, f" for {days} days" if days else "")
        term = f"Кастинги будут приходить до {_last_day(until)} включительно.\n\n" if until else ""
        if self.profile_of(ev.sender_id):  # back after their time ran out
            text = "Снова привет! Твой профиль сохранился, проверь его: /profile\n\n" + term + self._help(MEMBER_HELP)
        else:
            text = "Привет! " + "\n\n".join(filter(None, [
                self._profile_howto(), term.strip(), self._help(MEMBER_HELP)]))
        await ev.respond(text, parse_mode=None, buttons=self._app_button() if self.web else None)
        await self.tell(f"joined:{ev.sender_id}", f"По твоему приглашению пришёл(-ла) {name}"
                        + (f", до {_last_day(until)} включительно" if until else "") + ". Все: /users")
        return True

    async def cmd_invite(self, ev, arg: str) -> None:
        days = _days(arg) if arg else None
        if arg and days is None:
            await ev.respond("Напиши /invite, чтобы пригласить без срока, или /invite и число дней, "
                             "например: /invite 30")
            return
        if self.bot_name is None:
            self.bot_name = (await self.bot.get_me()).username
        token = secrets.token_urlsafe(12)
        self.store.set(f"invite_link:{token}", f"{time.time()} {days}" if days else str(time.time()))
        term = (f"Срок: {days} дн. с того дня, как человек придёт. Потом бот для него замолчит, "
                "а я тебе скажу. Продлить: /extend" if days else
                "Срока нет. Пригласить на время: /invite и число дней, например /invite 30")
        await ev.respond(
            f"Ссылка для одного человека, открыть её надо за {INVITE_TTL // 86400} дней:\n"
            f"https://t.me/{self.bot_name}?start={token}\n\n{term}\n\n"
            "Кто по ней придёт, будет получать кастинги из этих же чатов по своему профилю. "
            "Список чатов останется твоим: менять его можешь ты и те, кому ты разрешишь (/admin). "
            "Кто пришёл: /users",
            parse_mode=None, link_preview=False,
        )

    async def cmd_users(self, ev) -> None:
        members = self.store.members()
        server = ("Ещё список чатов может менять админ сервера."
                  if self.cfg.admin_ids - {self.owner, *(uid for _, uid, _ in members)} else "")
        if not members:
            await ev.respond("\n\n".join(filter(None, ["Кроме тебя, никого. Пригласить: /invite", server])))
            return
        lines = ["Кого ты пригласил:"]
        for num, uid, name in members:
            notes = [] if self.profile_of(uid) else ["профиль ещё пустой"]
            if self.is_admin(uid):
                notes.append("может менять список чатов")
            if (until := self.store.member_until(uid)) is not None:
                notes.append(f"до {_last_day(until)}" if self.store.is_member(uid)
                             else f"срок вышел {_last_day(until)}, бот молчит")
            lines.append(f"{num}. {name}" + (" — " + ", ".join(notes) if notes else ""))
        lines += ["", f"Убрать: /kick и номер, например /kick {members[-1][0]}",
                  f"Продлить: /extend, номер и число дней, например /extend {members[-1][0]} 30",
                  f"Разрешить или запретить менять список чатов: /admin и номер, например /admin {members[-1][0]}",
                  "Пригласить ещё: /invite"]
        if server:
            lines += ["", server]
        await ev.respond("\n".join(lines), parse_mode=None)

    async def cmd_admin(self, ev, arg: str) -> None:
        """Lets an invited user change the list of chats, or no longer."""
        if not re.fullmatch(r"\d{1,9}", arg):
            await ev.respond("Напиши /admin и номер из /users, например: /admin 1")
            return
        row = next(((uid, name) for num, uid, name in self.store.members() if num == int(arg)), None)
        if row is None:
            await ev.respond("Такого номера нет. Список: /users")
            return
        uid, name = row
        if not self.store.is_member(uid):
            await ev.respond(f"У {name} вышел срок. Сначала продли: /extend {arg} 30", parse_mode=None)
            return
        if uid in self.cfg.admin_ids:
            await ev.respond(f"{name} может менять список чатов по настройке сервера, "
                             "отменить это может только админ сервера.", parse_mode=None)
            return
        if self.store.get(f"admin:{uid}") is None:
            self.store.set(f"admin:{uid}", "1")
            log.info("user %s may change the list now", uid)
            text = (f"{name} теперь может менять список чатов: добавлять и убирать. "
                    f"Обо всех изменениях я тебе скажу. Запретить: /admin {arg}")
            told = "Теперь ты можешь менять список чатов, которые я смотрю.\n\n" + ADMIN_HELP
        else:
            self.store.delete(f"admin:{uid}")
            log.info("user %s may no longer change the list", uid)
            text = f"{name} больше не может менять список чатов."
            told = "Менять список чатов ты больше не можешь."
        await self.set_menu(uid)
        await ev.respond(text, parse_mode=None)
        try:
            await self.bot.send_message(uid, told, parse_mode=None)
        except Exception as e:
            log.info("telling %s about /admin: %r", uid, e)

    async def cmd_extend(self, ev, arg: str) -> None:
        """More time for an invited user, or no limit. Counted from the last
        day they have, or from today if there's none left (or no limit yet)."""
        m = re.fullmatch(r"(\d{1,9})\s+(.+)", arg)
        forever = m is not None and m.group(2).strip().lower() == "навсегда"
        days = _days(m.group(2)) if m else None
        if days is None and not forever:
            await ev.respond("Напиши /extend, номер из /users и число дней, например: /extend 1 30\n"
                             "Снять срок совсем: /extend 1 навсегда")
            return
        row = next(((uid, name) for num, uid, name in self.store.members() if num == int(m.group(1))), None)
        if row is None:
            await ev.respond("Такого номера нет. Список: /users")
            return
        uid, name = row
        if forever:
            until, term = None, "без срока"
        else:
            now = time.time()
            old = self.store.member_until(uid)
            until = _end_of_day(old - 1 if old is not None and old > now else now, days)
            term = f"до {_last_day(until)} включительно"
        self.store.set_member_until(uid, until)
        self.store.delete(f"expired:{uid}")
        await self.set_menu(uid)
        log.info("user %s extended: %s", uid, f"{days} days" if days else "for good")
        await ev.respond(f"{name} получает кастинги {term}.", parse_mode=None)
        try:
            await self.bot.send_message(uid, f"Кастинги будут приходить {term}.", parse_mode=None)
        except Exception as e:
            log.info("telling %s about /extend: %r", uid, e)

    def _drop_sending(self, uid: int) -> None:
        """Messages to someone who no longer gets castings, still on their
        way: they would hold their posts (give_up)."""
        for k in [k for k in self.sending if k.endswith(f":{uid}") and k.startswith(("hit:", "unchecked:"))]:
            del self.sending[k]

    async def tell_expired(self) -> None:
        """Someone's time ran out: the owner hears of it once, they don't.
        They are cut off by is_member itself, not by this."""
        for num, uid, name in self.store.members():
            if self.store.is_member(uid) or self.store.get(f"expired:{uid}") is not None:
                continue
            until = self.store.member_until(uid)
            if until is None:
                continue  # /kick came while someone else's was being sent
            self._drop_sending(uid)
            if await self.tell(f"expired:{uid}:{until}",
                               f"У {name} вышел срок, бот для него(неё) замолчал. Профиль сохранён.\n"
                               f"Продлить на 30 дней: /extend {num} 30\nУбрать совсем: /kick {num}"):
                # Not if /extend came while it was being sent.
                if self.store.member_until(uid) == until:
                    self.store.set(f"expired:{uid}", "1")
                    await self.set_menu(uid)  # an admin's menu goes
                    log.info("user %s: time ran out", uid)

    async def cmd_news(self, ev, arg: str, uid: int) -> None:
        """A message to everyone who gets castings, from the owner or an
        admin set on the server; not to whoever wrote it."""
        if not arg:
            await ev.respond("Напиши /news и дальше текст: я сразу отправлю его всем, кто получает кастинги.")
            return
        people = [(self.owner, "владельцу")] + [(u, name) for _, u, name in self.store.members() if self.store.is_member(u)]
        sent, failed = 0, []
        for to, name in people:
            if to == uid:
                continue
            try:
                await self.bot.send_message(to, arg, parse_mode=None, link_preview=False)
                sent += 1
            except Exception as e:  # e.g. blocked the bot
                log.info("news for %s: %r", to, e)
                failed.append(name)
        text = f"Отправил, получателей: {sent}."
        if failed:
            text += " Не дошло: " + ", ".join(failed) + "."
        await ev.respond(text, parse_mode=None)

    async def cmd_kick(self, ev, arg: str) -> None:
        if not re.fullmatch(r"\d{1,9}", arg):
            await ev.respond("Напиши /kick и номер из /users, например: /kick 1")
            return
        row = self.store.remove_member(int(arg))
        if row is None:
            await ev.respond("Такого номера нет. Список: /users")
            return
        uid, name = row
        self.store.delete(f"profile:{uid}")
        self.store.delete(f"answers:{uid}")
        self.store.delete(f"no_maybe:{uid}")
        for key in ("anketa", "form", "files", "adding", "replies"):
            self.store.delete(f"{key}:{uid}")
        self.store.forget(uid)
        self.store.delete(f"admin:{uid}")
        self.store.delete(f"expired:{uid}")
        await self.set_menu(uid)
        self._drop_sending(uid)
        log.info("user %s (%s) removed", uid, arg)
        await ev.respond(f"{name} больше не получает кастинги.", parse_mode=None)

    async def cmd_member_start(self, ev, uid: int) -> None:
        if not self.store.is_member(uid):  # an admin set on the server
            await self.set_menu(uid)  # the bot may not have known them at its start
            await ev.respond("Привет! Ты можешь менять список чатов, которые я смотрю. "
                             "Кастинги я тебе не присылаю.\n\n" + ADMIN_HELP, parse_mode=None)
            return
        if not self.profile_of(uid):
            text = self._profile_howto()
        else:
            text = "Привет!"
        text += "\n\n" + self._help(MEMBER_HELP)
        if self.is_admin(uid):
            text += "\n\n" + ADMIN_HELP
        await ev.respond(text, parse_mode=None, buttons=self._app_button() if self.web else None)

    async def cmd_member_status(self, ev, uid: int) -> None:
        lines = ["Профиль: есть" if self.profile_of(uid) else "Профиль: пусто, нужен /profile"]
        lines.append(MAYBE_STATE[self.wants_maybe(uid)])
        if (until := self.store.member_until(uid)) is not None:
            lines.append(f"Кастинги приходят до {_last_day(until)} включительно")
        lines.append(f"Чатов смотрю: {len(self.store.chats())}")
        if self.last_ok_poll and self.channels:
            lines.append(f"Все чаты проверены {_ago(time.time() - self.last_ok_poll)} назад")
        if self.store.get("trouble_since") is not None:
            lines.append("Сейчас что-то не так, не все посты проверяются. Владелец бота об этом знает.")
        day = self.store.stats(int(time.time()) - 86400, self._stat_id(uid))
        lines.append(
            f"За сутки: проверил для тебя {sum(day.values())}, прислал {self._sent(day, uid)}"
        )
        await ev.respond("\n".join(lines), parse_mode=None)

    async def cmd_status(self, ev) -> None:
        """Only what is known to be true right now."""
        day = self.store.stats(int(time.time()) - 86400)
        chats = self.store.chats()
        configured = bool(self.profile) and bool(chats)
        connected = await self.authorized_now()
        lines = [
            {True: "Подключение к Telegram: есть",
             False: NOT_CONNECTED,
             None: "Подключение к Telegram: сейчас не отвечает"}[connected],
        ]
        if connected:
            lines.append(f"Читаю чаты аккаунтом {await self.account()}")
        lines.append("Профиль: есть" if self.profile else "Профиль: пусто, нужен /profile")
        lines.append(MAYBE_STATE[self.wants_maybe(self.owner)])
        if members := [u for _, u, _ in self.store.members() if self.store.is_member(u)]:
            lines.append(f"Ещё получают кастинги: {len(members)} (/users)")
        if not chats:
            lines.append("Чатов в списке нет, пришли ссылку на чат")
        else:
            gone = [n for n, p, _ in chats if p in self.gone]
            lines.append(
                f"Чатов в списке: {len(chats)}"
                + (f", меня больше нет в {len(gone)} из них: /list" if gone else "")
            )
        if invites := self.store.invites():
            lines.append(f"Жду, когда примут в чаты: {len(invites)}")
        # A poll counts only if it read every chat.
        if self.last_ok_poll and self.channels:
            lines.append(f"Все чаты, где я есть, проверены {_ago(time.time() - self.last_ok_poll)} назад")
        elif configured:
            lines.append("После запуска ещё ни разу не удалось проверить все чаты")
        if (since := self.store.get("trouble_since")) is not None:
            lines.append(
                f"Что-то не так уже {_ago(time.time() - float(since))}: не все посты проверяются"
                + (f" ({self.trouble})" if self.trouble else "")
            )
            if self.failed_channels:
                names = [
                    f"{_chat_line(num, title)} ({'не читается' if unread else 'пост не проверяется'})"
                    for title, num, unread, _ in list(self.failed_channels.values())[:MAX_LISTED]
                ]
                more = len(self.failed_channels) - MAX_LISTED
                lines.append("Не проверяю: " + ", ".join(names) + (f" и ещё {more}" if more > 0 else ""))
        lines.append(
            f"За сутки: просмотрено {sum(day.values())}, прислал {self._sent(day, self.owner)}"
        )
        if (why := self.llm.on_fallback()) is not None:
            # Nothing for him to do: posts are checked as usual.
            lines.append(f"Модель: пока запасная ({self.llm.fallback.model}), основная "
                         f"({self.llm.model}) не работает: {why}. Пробую её раз в час.")
        await ev.respond("\n".join(lines), parse_mode=None)

    async def cmd_list(self, ev) -> None:
        chats = self.store.chats()
        invites = self.store.invites()
        if not chats and not invites:
            await ev.respond("Список пуст.\n\n" + await self.add_howto(), parse_mode=None)
            return
        lines = [f"Смотрю чатов: {len(chats)}"] if chats else ["Список пуст."]
        for num, peer, title in chats:
            name = _username(self.channels.get(peer))
            lines.append(
                f"{num}. {title}" + (f" (@{name})" if name else "")
                + (" — меня в нём больше нет" if peer in self.gone else "")
            )
        if invites:
            lines += ["", "Жду, когда примут:"]
            now = time.time()
            lines += [f"• «{title}», заявка {_ago(now - sent)} назад" for _, title, _, sent in invites]
        if chats:
            lines += ["", f"Убрать чат: /remove и номер, например /remove {chats[-1][0]}"]
        for chunk in _chunks("\n".join(lines)):
            await ev.respond(chunk, parse_mode=None, link_preview=False)

    async def cmd_remove(self, ev, arg: str) -> str | None:
        """The reply, if any chat was removed."""
        # Numbers only: in a pasted /list line ("39. Кастинги 18+") every
        # number would be a chat to leave, and leaving a closed one can't be undone.
        found = re.findall(r"\d+", arg)
        if not found or not re.fullmatch(r"[\d\s,;]+", arg):
            await ev.respond("Напиши только номера из /list, например: /remove 39 41")
            return None
        # A number too long for SQLite is in no list.
        nums = list(dict.fromkeys(int(n) for n in found if len(n) <= 9))
        too_long = [n for n in found if len(n) > 9]
        if not await self._connected(ev):
            return None
        async with self.list_lock:
            parts, changed = await self._remove(nums, too_long)
        text = "\n\n".join(parts)
        for chunk in _chunks(text):
            await ev.respond(chunk, parse_mode=None)
        return text if changed else None

    async def _remove(self, nums: list[int], unknown: list[str]) -> tuple[list[str], bool]:
        """The reply's parts, and whether any chat was removed."""
        dialogs: dict[int, object] | None = None
        left, removed, failed = [], [], []
        for num in nums:
            self.progress()
            row = self.store.chat(num)
            if row is None:
                unknown.append(str(num))
                continue
            peer, title = row
            entity = self.channels.get(peer)
            if entity is None and peer not in self.gone:
                # Added after the last refresh.
                if dialogs is None:
                    dialogs = await self.dialogs()
                entity = dialogs.get(peer)
            was_in = entity is not None and _readable(entity)
            if was_in:
                try:
                    await self.user.delete_dialog(entity)
                except (errors.UserNotParticipantError, errors.ChannelPrivateError,
                        errors.PeerIdInvalidError, errors.ChatIdInvalidError):
                    was_in = False  # out already
                except errors.FloodWaitError as e:
                    failed.append(f"{_chat_line(num, title)}: Telegram просит подождать {_minutes(e.seconds)}")
                    continue
                except Exception as e:
                    log.warning("leaving %s: %r", peer, e)
                    failed.append(f"{_chat_line(num, title)}: не вышел ({_describe(e)})")
                    continue
            self.store.remove_chat(num)
            self._forget(peer)
            (left if was_in else removed).append((num, title))
        parts = []
        if left:
            parts.append("Убрал из списка и вышел:\n" + _chat_lines(left, len(left)))
        if removed:
            parts.append("Убрал из списка (меня там уже не было):\n" + _chat_lines(removed, len(removed)))
        if failed:
            parts.append("Не получилось, чат остался в списке:\n" + "\n".join(failed))
        if unknown:
            parts.append("Таких номеров в списке нет: " + ", ".join(unknown) + ". Список: /list")
        return parts, bool(left or removed)

    async def cmd_add(self, ev, arg: str) -> str | None:
        """A chat the account is already in, by its name: small groups have no
        links to their posts. The reply, if the list changed."""
        if not arg:
            await ev.respond(
                "Напиши /add и название чата, в котором я уже есть, например: /add Кастинги СПб\n\n"
                + await self.add_howto(),
                parse_mode=None,
            )
            return None
        if not await self._connected(ev):
            return None
        async with self.list_lock:
            query = arg.casefold()
            found = [
                e for e in (await self.dialogs()).values()
                if _readable(e) and query in (e.title or "").casefold()
            ]
            exact = [e for e in found if e.title.casefold() == query]
            if len(exact) == 1:
                found = exact
            if len(found) == 1:
                r = _Added()
                self._note(found[0], r)
        if not found:
            await ev.respond(
                "Не нашёл чата с таким названием среди тех, где я есть. Добавь туда мой аккаунт "
                f"{await self.account()} или пришли приглашение в чат.", parse_mode=None,
            )
        elif len(found) > 1:
            names = "\n".join(f"«{e.title}»" for e in found[:MAX_LISTED])
            more = f"\nи ещё {len(found) - MAX_LISTED}" if len(found) > MAX_LISTED else ""
            await ev.respond(f"Нашёл несколько:\n{names}{more}\n\nНапиши название точнее.", parse_mode=None)
        else:
            if r.new or r.back:
                self.wake.set()  # its cursor starts now, not at the next poll
            await ev.respond(r.report(), parse_mode=None)
            return r.report() if r.new or r.back else None
        return None

    async def cmd_links(self, ev, text: str) -> str | None:
        """Every chat the links in the message lead to: joined if needed, added
        to the list. The reply, if the list changed or a join is requested."""
        if not await self._connected(ev):
            return None
        links: dict[tuple[str, str], str] = {}  # (kind, value) -> the link as written
        for m in LINK.finditer(text):
            kind, value = next((k, v) for k, v in m.groupdict().items() if v)
            kind = kind.rstrip("_")
            if kind == "name":
                value = value.lower()  # usernames ignore case
            links.setdefault((kind, value), m.group(0))
        r = _Added()
        items = list(links.items())
        async with self.list_lock:
            for i, ((kind, value), shown) in enumerate(items):
                self.progress()
                try:
                    if kind == "folder":
                        await self._add_folder(value, shown, r)
                    elif kind == "invite":
                        await self._add_invite(value, shown, r)
                    elif kind == "private":
                        await self._add_private(value, shown, r)
                    else:
                        await self._add_public(value, shown, r)
                except errors.FloodWaitError as e:
                    r.stopped = (f"Telegram попросил подождать {_minutes(e.seconds)}. Не успел: "
                                 + ", ".join(s for _, s in items[i:]) + ". Пришли их ещё раз потом.")
                    break
                except errors.ChannelsTooMuchError:
                    r.stopped = ("Я уже в 500 чатах: больше аккаунту без Telegram Premium нельзя. Не добавил: "
                                 + ", ".join(s for _, s in items[i:]) + ". Можно убрать ненужные: /list")
                    break
                except Exception as e:
                    # The links before it are done: say so, not "nothing done".
                    log.warning("link %s: %r", shown, e)
                    r.problems.append(f"{shown}: не получилось ({_describe(e)})")
        if r.new or r.back:
            self.wake.set()  # their cursors start now, not at the next poll
        for chunk in _chunks(r.report()):
            await ev.respond(chunk, parse_mode=None, link_preview=False)
        return r.report() if r.new or r.back or r.requested else None

    async def _connected(self, ev) -> bool:
        connected = await self.authorized_now()
        if connected is not True:
            await ev.respond(
                NOT_CONNECTED if connected is False
                else "Сейчас нет связи с Telegram. Попробуй ещё раз чуть позже."
            )
        return connected is True

    def _add(self, entity) -> tuple[int, str]:
        """Add a chat the account is in to the list: its number, and "new",
        "back" (it was there, but the account was out of it) or "already"."""
        peer = utils.get_peer_id(entity)
        num, new = self.store.add_chat(peer, entity.title)
        if new:
            log.info("added %s (%s) as %d", entity.title, peer, num)
        status = "new" if new else "back" if peer in self.gone else "already"
        if status != "already":
            self.last_ok_poll = None  # not all of them read yet
        self.channels[peer] = entity
        self.nums[peer] = num
        self.gone.pop(peer, None)
        return num, status

    def _note(self, entity, r: "_Added") -> None:
        num, status = self._add(entity)
        getattr(r, status).append((num, entity.title))

    def _forget(self, peer: int) -> None:
        """A chat removed from the list."""
        for d in (self.channels, self.nums, self.gone, self.failed_channels, self.fail_since):
            d.pop(peer, None)

    async def _add_folder(self, slug: str, shown: str, r: "_Added") -> None:
        """All the chats of a shared folder; the folder itself is then
        dropped on this side (the chats stay), so the next one can come."""
        try:
            invite = await self.user(functions.chatlists.CheckChatlistInviteRequest(slug=slug))
        except errors.FloodWaitError:
            raise
        except errors.RPCError as e:
            log.warning("folder link %s: %r", slug, e)
            # Telethon has no class for these yet: by the raw code, or by the
            # class name if a later version adds one.
            if (getattr(e, "message", None) in ("INVITE_SLUG_EXPIRED", "INVITE_SLUG_INVALID")
                    or type(e).__name__ in ("InviteSlugExpiredError", "InviteSlugInvalidError")):
                # Revoked, deleted or mistyped: no use retrying it.
                r.problems.append(f"{shown}: эта ссылка на папку не действует (её удалили, пересоздали "
                                  "или в ней опечатка). Создай новую: папка → «Поделиться папкой» → "
                                  "«Создать ссылку», и пришли её.")
            else:
                r.problems.append(f"{shown}: папка не открывается. Создай новую ссылку на неё и пришли "
                                  f"ещё раз. ({_describe(e)})")
            return
        if isinstance(invite, types.chatlists.ChatlistInviteAlready):
            folder_id, missing = invite.filter_id, invite.missing_peers
            peers = [*invite.already_peers, *invite.missing_peers]
        else:
            folder_id, missing, peers = None, invite.peers, invite.peers
        chats = {utils.get_peer_id(c): c for c in invite.chats}
        if missing:
            # From the check's own result: the session cache may not have them.
            inputs = []
            for p in missing:
                c = chats.get(utils.get_peer_id(p))
                inputs.append(utils.get_input_peer(c) if c else await self.user.get_input_entity(p))
            updates = await self.user(functions.chatlists.JoinChatlistInviteRequest(slug=slug, peers=inputs))
            for u in getattr(updates, "updates", []):
                if folder_id is None and isinstance(u, types.UpdateDialogFilter):
                    folder_id = u.id
            chats.update((utils.get_peer_id(c), c) for c in getattr(updates, "chats", []))
            r.dialogs = None  # the account's chats have changed
        unseen = []
        for p in peers:
            peer = utils.get_peer_id(p)
            entity = chats.get(peer)
            if entity is None or not _readable(entity):
                # The reply may not have carried it as joined: the account's own list knows.
                if r.dialogs is None:
                    r.dialogs = await self.dialogs()
                if _readable(e := r.dialogs.get(peer)):
                    entity = e
                else:
                    unseen.append(getattr(entity, "title", None) or str(peer))
                    continue
            self._note(entity, r)
        if unseen:
            r.problems.append(f"{shown}: эти чаты папки я у себя не вижу, их не добавил: "
                              + ", ".join(f"«{t}»" for t in unseen))
        if folder_id is not None and await self._leave_folder(folder_id):
            r.folder_left = True

    async def _leave_folder(self, folder_id: int) -> bool:
        """Drop a joined folder from the account, staying in its chats. Only
        one joined from someone else's link: the account's own stay."""
        try:
            folder = await self._folder(folder_id)
            if not isinstance(folder, types.DialogFilterChatlist) or folder.has_my_invites:
                return False
            await self.user(functions.chatlists.LeaveChatlistRequest(
                chatlist=types.InputChatlistDialogFilter(filter_id=folder_id), peers=[]))
        except errors.FloodWaitError:
            raise
        except Exception as e:
            # Only a folder slot taken (a few per account): not worth failing for.
            log.warning("could not leave folder %s: %r", folder_id, e)
            return False
        return True

    async def _add_invite(self, hash_: str, shown: str, r: "_Added") -> None:
        try:
            invite = await self.user(functions.messages.CheckChatInviteRequest(hash=hash_))
        except (errors.InviteHashExpiredError, errors.InviteHashInvalidError):
            r.problems.append(f"{shown}: приглашение не работает (истекло или его отозвали)")
            return
        if isinstance(invite, types.ChatInviteAlready) and _readable(invite.chat):
            entity = invite.chat
        else:
            title = getattr(invite, "title", None) or getattr(getattr(invite, "chat", None), "title", "?")
            try:
                updates = await self.user(functions.messages.ImportChatInviteRequest(hash=hash_))
            except errors.InviteRequestSentError:
                self.store.add_invite(f"+{hash_}", title, None)
                r.requested.append(title)
                return
            except errors.UserAlreadyParticipantError:
                invite = await self.user(functions.messages.CheckChatInviteRequest(hash=hash_))
                updates = None
            except (errors.InviteHashExpiredError, errors.InviteHashInvalidError):
                r.problems.append(f"{shown}: приглашение не работает (истекло или его отозвали)")
                return
            except errors.ChannelPrivateError:
                r.problems.append(f"{shown}: в этот чат меня не пускают")
                return
            r.dialogs = None  # the account's chats have changed
            chats = getattr(updates, "chats", None) or [getattr(invite, "chat", None)]
            entity = next((c for c in chats if c is not None and _readable(c)), None)
            if entity is None:
                log.warning("joined %s, but no chat in %r", shown, updates)
                r.problems.append(f"{shown}: вступил, но чат не вижу. Пришли ссылку ещё раз чуть позже.")
                return
        self._note(entity, r)

    async def _add_private(self, chat_id: str, shown: str, r: "_Added") -> None:
        """A post in a closed chat: only the account's own chats can be found by its id."""
        peer = utils.get_peer_id(types.PeerChannel(int(chat_id)))
        if r.dialogs is None:
            r.dialogs = await self.dialogs()
        entity = r.dialogs.get(peer)
        if entity is None or not _readable(entity):
            r.problems.append(f"{shown}: меня нет в этом чате. Добавь туда мой аккаунт "
                              f"{await self.account()} или пришли приглашение.")
            return
        self._note(entity, r)

    async def _add_public(self, name: str, shown: str, r: "_Added") -> None:
        try:
            entity = await self.user.get_entity(name)
        except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError, ValueError):
            r.problems.append(f"{shown}: такого чата нет")
            return
        if not isinstance(entity, (types.Channel, types.Chat)):
            r.problems.append(f"{shown}: это не чат, а человек или бот")
            return
        peer = utils.get_peer_id(entity)
        if peer in self.channels:
            self._note(self.channels[peer], r)
            return
        # Not in the list, or in it but the account is out of it: join.
        # Joining a chat the account is in already does no harm, and the
        # cached entity may not know it has joined.
        try:
            updates = await self.user(functions.channels.JoinChannelRequest(entity))
        except errors.InviteRequestSentError:
            self.store.add_invite(f"@{name.lower()}", entity.title, peer)
            r.requested.append(entity.title)
            return
        except errors.UserAlreadyParticipantError:
            updates = None
        except errors.ChannelPrivateError:
            r.problems.append(f"{shown}: в этот чат меня не пускают")
            return
        r.dialogs = None  # the account's chats have changed
        fresh = next((c for c in getattr(updates, "chats", []) if utils.get_peer_id(c) == peer), None)
        self._note(fresh or entity, r)

    # Reading the chats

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
        await self.tell_expired()
        # Nothing to do before the first chat; /start says what's missing.
        if not (self.channels or self.store.chats() or self.store.invites()):
            # Nothing to read: no trouble either (he may have removed the
            # last chat that failed).
            await self.poll_ok()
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
        if not self.channels_at or time.monotonic() - self.channels_at > CHANNELS_REFRESH:
            self.stage = "reading the list of chats"
            try:
                await self.refresh_channels()
            except (errors.FloodWaitError, errors.UnauthorizedError):
                raise
            except Exception as e:
                if not self.channels:
                    raise
                # The chats known from before are still worth reading.
                log.warning("refreshing the chats failed: %r", e)
                problems.append(e)
            self.progress()
        await self.tell_gone()
        if not self.audience():
            # The list is kept up (join requests, chats left) without a
            # profile, but posts can't be checked yet; /start says what's missing.
            return
        if not self.channels:
            # An empty list, or only chats the account is no longer in: he
            # was told (tell_gone), and /status says so. Nothing is failing.
            await self.poll_ok()
            return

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
            if peer not in self.nums:
                continue  # removed during the poll (the account left it)
            if isinstance(result, BaseException):
                problems.append(result)
                title = getattr(entity, "title", None) or str(peer)
                failed[peer] = (title, self.nums.get(peer, 0), peer not in self.poll_read, result)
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
            fatal = status in LLM_FATAL_STATUS or getattr(error, "type", None) == "budget_exceeded"
            self.llm_fatal_polls = self.llm_fatal_polls + 1 if fatal else 0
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

    async def _folder(self, folder_id: int):
        res = await self.user(functions.messages.GetDialogFiltersRequest())
        filters = getattr(res, "filters", res)
        return next((f for f in filters if getattr(f, "id", None) == folder_id), None)

    async def dialogs(self) -> dict[int, object]:
        """The groups and channels the account is in, archived ones too, by peer id."""
        out: dict[int, object] = {}
        async for d in self.user.iter_dialogs():
            self.progress()  # hundreds of chats take a few requests
            if not isinstance(d.entity, types.User):
                out[utils.get_peer_id(d.entity)] = d.entity
        return out

    async def refresh_channels(self) -> None:
        # An owner's command may hold the list for minutes (dozens of links,
        # Telethon sleeping out short flood waits): a wait, not a hang, for
        # the watchdog.
        while self.list_lock.locked():
            self.progress()
            await asyncio.sleep(1)
        async with self.list_lock:
            dialogs = await self._rebuild()
        await self.check_invites(dialogs)

    async def _rebuild(self) -> dict[int, object]:
        """The chats of the list as the account's chats show them now."""
        dialogs = await self.dialogs()
        channels: dict[int, object] = {}
        nums: dict[int, int] = {}
        gone: dict[int, tuple[int, str]] = {}
        for num, peer, title in self.store.chats():
            entity = dialogs.get(peer)
            if isinstance(entity, types.Chat) and entity.migrated_to:
                # A small group that became a supergroup: the same chat, a new peer.
                new = utils.get_peer_id(types.PeerChannel(entity.migrated_to.channel_id))
                if (upgraded := dialogs.get(new)) is not None:
                    log.info("%s (%s) is now the supergroup %s", title, peer, new)
                    self.store.move_chat(peer, new)
                    num = self.store.add_chat(new, upgraded.title)[0]
                    peer, entity = new, upgraded
            nums[peer] = num
            if entity is None or not _readable(entity):
                # Left, kicked, deleted. The cursor stays: if the account is
                # let back in, the chat is read on from where it was.
                gone[peer] = (num, title)
                continue
            self.store.rename_chat(peer, entity.title)
            channels[peer] = entity

        added = set(channels) - set(self.channels)
        if added and self.channels_at:
            log.info("chats: %d, new: %s", len(channels),
                     ", ".join(getattr(channels[p], "title", str(p)) for p in added))
        self.store.forget_cursors()
        self.channels, self.nums, self.gone = channels, nums, gone
        self.channels_at = time.monotonic()
        return dialogs

    async def check_invites(self, dialogs: dict[int, object]) -> None:
        """Join requests: added once accepted, given up after INVITE_WAIT.
        Telegram doesn't tell a declined request from a waiting one. A
        failing check never holds up the poll: it is tried at the next refresh."""
        now = time.time()
        for key, title, peer, sent_at in self.store.invites():
            self.progress()
            entity, broken = None, False
            if peer is not None:  # a public chat
                if _readable(e := dialogs.get(peer)):
                    entity = e
            elif time.monotonic() >= self.invites_paused_until:
                try:
                    invite = await self.user(functions.messages.CheckChatInviteRequest(hash=key[1:]))
                    if isinstance(invite, types.ChatInviteAlready) and _readable(invite.chat):
                        entity = invite.chat
                except (errors.InviteHashExpiredError, errors.InviteHashInvalidError):
                    broken = True
                except errors.FloodWaitError as e:
                    log.warning("checking join requests: flood wait %s s", e.seconds)
                    self.invites_paused_until = time.monotonic() + e.seconds
                except errors.UnauthorizedError:
                    raise
                except Exception as e:
                    log.warning("checking the join request to %s: %r", title, e)
            if broken:
                # The link may have been revoked after he was let in: then
                # the chat is among the account's own, by its title (listed
                # already, if he sent a link to a post from it meanwhile).
                same = [e for e in dialogs.values() if _readable(e) and e.title == title]
                if len(same) == 1:
                    entity = same[0]
            if entity is not None:
                dialogs[utils.get_peer_id(entity)] = entity
                async with self.list_lock:
                    num, _ = self._add(entity)
                self.wake.set()
                text = f"Меня приняли в «{entity.title}», смотрю (№ {num})."
            elif broken:
                text = (
                    f"Приглашение в «{title}» больше не работает, и в самом чате я себя не нашёл. "
                    "Если меня всё же приняли, пришли ссылку на пост оттуда или /add и название."
                )
            elif now - sent_at >= INVITE_WAIT:
                text = (
                    f"В «{title}» меня за {INVITE_WAIT // 86400} дней не приняли, больше не жду. "
                    "Если примут позже, пришли ссылку на пост оттуда или /add и название."
                )
            else:
                continue
            # Kept until he is told: an accepted chat is in the list already
            # and is just told again.
            if await self.tell(f"invite:{key}", text):
                self.store.remove_invite(key)

    # Reading a chat as soon as something is posted

    async def on_chat_message(self, ev) -> None:
        """A new message in some chat of the reader account: if the chat is in
        the list, read it shortly (the first message of a burst sets when)."""
        peer = ev.chat_id
        if peer in self.channels and peer not in self.quick_due:
            self.quick_due[peer] = time.monotonic() + QUICK_DELAY
            self.quick_wake.set()

    async def quick_loop(self) -> None:
        while True:
            try:
                now = time.monotonic()
                due = [p for p, t in self.quick_due.items() if t <= now]
                for peer in due:
                    if peer in self.quick_running:
                        self.quick_due[peer] = now + QUICK_DELAY  # after the running one
                        continue
                    del self.quick_due[peer]
                    self.quick_running.add(peer)
                    task = asyncio.create_task(self.quick_read(peer))
                    self.quick_reads.add(task)
                    task.add_done_callback(self.quick_reads.discard)
                wait = min(self.quick_due.values(), default=now + 3600) - now
                self.quick_wake.clear()
                try:
                    await asyncio.wait_for(self.quick_wake.wait(), max(wait, 0.1))
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("quick reads")
                await asyncio.sleep(5)

    async def quick_read(self, peer: int) -> None:
        """One chat, read on its own. Posts that failed before are left to the
        full poll (retries and giving up keep its pace); a new failure is
        retried there too, and the poll tells him if it lasts."""
        _QUICK.set(True)  # this task's own context
        try:
            entity = self.channels.get(peer)
            if entity is None or not self.audience() or self.owner_blocked:
                return
            await asyncio.wait_for(self.poll_channel(peer, entity, quick=True), QUICK_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("quick read of %s failed, the next poll retries it: %r", peer, e)
        finally:
            self.quick_running.discard(peer)

    async def poll_channel(self, peer: int, entity, quick: bool = False) -> None:
        async with self.chat_locks.setdefault(peer, asyncio.Lock()):
            if quick and peer not in self.channels:
                return  # removed while it waited
            await self._poll_channel(peer, entity, quick)

    async def _poll_channel(self, peer: int, entity, quick: bool) -> None:
        """quick: a read on a new message, outside the full poll, whose
        counters it leaves alone."""
        last = self.store.last_id(peer)
        async with self.tg_sem:
            if last is None:
                # Just added: what was posted in the last hours is still news.
                # A chat added again was seen before: its posts are skipped as seen.
                since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=CATCHUP_HOURS)
                msgs = [m async for m in self.user.iter_messages(
                    entity, offset_date=since, reverse=True, limit=FETCH_LIMIT)]
                if not msgs:
                    latest = await self.user.get_messages(entity, limit=1)
                    self.store.set_last_id(peer, latest[0].id if latest else 0)
                    if not quick:
                        self.poll_read_ok += 1
                        self.poll_read.add(peer)
                    return
            else:
                msgs = [m async for m in self.user.iter_messages(
                    entity, min_id=last, reverse=True, limit=FETCH_LIMIT)]
                msgs = [m for m in msgs if m.id > last]
        self.progress()
        if not quick:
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
        # A quick read leaves a post that failed before to the full poll: it
        # holds the cursor, the posts after it are still tried.
        left = False
        found = 0  # by the full poll, not held from before
        now = time.time()
        for post in _group(peer, entity, msgs):
            key = (peer, post.msg_ids[0])
            held = self.attempts.get(key)
            if quick and held is not None:
                left = True
                continue
            if not quick and held is None and not any(self.store.seen(k) for k in _keys(post)):
                found += 1
            if (post.date is not None and post.date.timestamp() < fresh_after
                    and (held is None or now - held[1] >= MAX_AGE)):
                # Too old when first seen (the service was off for days), or
                # failing for that long: no longer news. He's told how many.
                # Its own mark (not the seen key: a later forward of it is a
                # new post), so it isn't counted again while the cursor is
                # held before it.
                self.attempts.pop(key, None)
                for k in [k for k in self.verdicts if k[:2] == key]:
                    del self.verdicts[k]
                mark = f"old:{peer}:{key[1]}"
                if not self.store.seen(mark) and not any(self.store.seen(k) for k in _keys(post)):
                    self.skipped_old += 1
                    self.store.mark_seen(mark)
            else:
                try:
                    if self._sending_any("unchecked", peer, key[1]):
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
            if error is None and not left:
                self.store.set_last_id(peer, max(post.msg_ids))
        if found:
            # Telegram doesn't push every update: what only the poll finds
            # shows how much the quick reads miss.
            log.info("poll found %d new posts in %s", found, getattr(entity, "title", peer))
        if error is not None:
            raise error
        if not left:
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
        if self._sending_any("hit", key[0], key[1]):
            # The hit is still on its way: an unchecked copy could reach him
            # twice. Once that send has failed for good, the rules below apply.
            return False
        return works and (n >= MAX_ATTEMPTS or now - first >= HOLD_MAX)

    async def handle(self, post: Post) -> None:
        """Classify a post for everyone with a profile and send it to those
        it may fit; raises if it isn't done for someone. Done is per person:
        the next try only asks for those it isn't done for. The model is
        asked for all profiles at once (time to the first message counts);
        the sends go one by one."""
        todo: list[tuple[int, str, list[str]]] = []
        day = post.date.astimezone(MSK).date() if post.date is not None else None
        for uid, text in self.audience(day):
            keys = [self._seen_prefix(uid) + k for k in _keys(post)]
            if any(k in self.inflight or self.store.seen(k) for k in keys):
                log.debug("seen, skipped: %s/%s for %s", post.peer, post.msg_ids[0], uid)
                continue
            todo.append((uid, text, keys))
        if not todo:
            return
        held = [k for *_, keys in todo for k in keys]
        self.inflight.update(held)
        try:
            error = await self._classify_all(post, todo)
            for uid, _, keys in todo:
                v = self.verdicts.get((post.peer, post.msg_ids[0], uid))
                if v is None:
                    continue  # the model failed for them: error is set
                try:
                    if v.verdict == "yes" or (v.verdict == "maybe" and self.wants_maybe(uid)):
                        try:
                            await self.send_hit(post, uid, v.verdict)
                        except Exception as e:
                            if uid == self.owner or not _lasting_send_error(e):
                                raise  # his posts wait (e.g. until he unblocks the bot)
                            # An invited user who can't be reached (blocked the
                            # bot, account gone) doesn't hold the chat up.
                            log.info("user %s can't be reached (%r): post %s/%s dropped for them",
                                     uid, e, post.peer, post.msg_ids[0])
                    self._done(post, uid, keys)
                    if v.model:  # not a skip by the gate, which shows nothing about full checks
                        self.handled_at = time.time()
                except (errors.FloodWaitError, errors.UnauthorizedError):
                    raise
                except Exception as e:
                    error = error or e
                finally:
                    self.progress()
            if error is not None:
                raise error
        finally:
            self.inflight.difference_update(held)

    async def _classify_all(self, post: Post, todo: list[tuple[int, str, list[str]]]) -> BaseException | None:
        """Verdicts for those of todo without one, at once; the first error, if any."""
        need = [(uid, profile) for uid, profile, _ in todo
                if (post.peer, post.msg_ids[0], uid) not in self.verdicts]
        if not need:
            return None
        # The breaker and the failure counts are the full poll's: quick reads
        # take nearly every new post, the poll mostly retries held ones, so
        # a few bad posts there must not stop quick reads till the next
        # poll, and a quick read's failure isn't the poll's evidence.
        quick = _QUICK.get()
        if not quick and self.poll_llm_ok == 0 and self.poll_llm_fail >= LLM_BREAKER:
            return ModelSkipped(f"the model failed {self.poll_llm_fail} times this poll")
        images = await self._images(post)
        name = f"{getattr(post.entity, 'title', post.peer)}/{post.msg_ids[0]}"
        skips: dict[int, list[str]] = {}  # who needs no full check, and why
        if self.cfg.gate == "on":
            async with self.llm_sem:
                g = await self.llm.short_check(post.text, images, post.date)
            self.progress()
            if g is not None:
                skips = {uid: why for uid, _ in need if (why := gate.skip(g, self.answers(uid)))}
                log.info("gate %s: %s, skips %d of %d", name, g, len(skips), len(need))

        async def one(uid: int, profile: str) -> None:
            if uid in skips:
                self.store.add_verdict("no", self._stat_id(uid))
                log.info("%s for %s: no (gate: %s)", name, uid, ", ".join(skips[uid]))
                self.verdicts[(post.peer, post.msg_ids[0], uid)] = Verdict("no", ", ".join(skips[uid]))
                return
            async with self.llm_sem:
                started = time.monotonic()
                v = await self.llm.classify(profile, post.text, images, post.date)
                took = time.monotonic() - started
            self.progress()  # a model call may take minutes: not a hang
            self.store.add_verdict(v.verdict, self._stat_id(uid))
            by = f" by {v.model}" if v.model and v.model != self.llm.model else ""  # the fallback
            log.info("%s/%s for %s: %s (%s) [%s] %.0fs%s", getattr(post.entity, "title", post.peer),
                     post.msg_ids[0], uid, v.verdict, v.reason or v.odds, _tokens(v), took, by)
            self.verdicts[(post.peer, post.msg_ids[0], uid)] = v
            for shadow in self.shadows:
                if len(self.shadow_tasks) >= SHADOW_BACKLOG:
                    self.shadow_skipped += 1
                    if self.shadow_skipped % 100 == 1:
                        log.warning("shadow models fall behind: %d skipped so far", self.shadow_skipped)
                    continue
                task = asyncio.create_task(self._shadow(shadow, post, uid, profile, images, v.verdict, by))
                self.shadow_tasks.add(task)
                task.add_done_callback(self.shadow_tasks.discard)

        results = await asyncio.gather(*(one(uid, p) for uid, p in need), return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException) and not isinstance(r, Exception):
                raise r  # a cancel, not a model failure
        failed = [r for r in results if isinstance(r, Exception)]
        # A skip by the gate doesn't show that full checks work.
        full = len(results) - len(skips) - len(failed)
        self.poll_llm_ok += full
        if self.cfg.gate == "log":
            done = {uid: v for uid, _ in need if (v := self.verdicts.get((post.peer, post.msg_ids[0], uid)))}
            if done and len(self.shadow_tasks) < SHADOW_BACKLOG:
                task = asyncio.create_task(self._gate_log(post, name, images, done))
                self.shadow_tasks.add(task)
                task.add_done_callback(self.shadow_tasks.discard)
        if not failed:
            if full:
                self.llm_last_ok = True
            return None
        if quick:
            return failed[0]
        # A bad reply is a ValueError, not an OpenAIError: poll_once weighs
        # them all. Once per post, not per profile: one bad post must not
        # look like a model outage, nor trip LLM_BREAKER by itself.
        self.poll_llm_fail += 1
        self.poll_llm_error = failed[0]
        self.llm_last_ok = False
        return failed[0]

    async def _gate_log(self, post: Post, name: str, images: list[bytes], done: dict[int, Verdict]) -> None:
        """GATE=log: what the gate would skip, next to the full checks' verdicts,
        to the log only. After them and in the background: it holds nothing up."""
        try:
            async with self.shadow_sem:
                g = await self.llm.short_check(post.text, images, post.date)
            if g is None:
                return
            log.info("gate %s: %s", name, g)
            for uid, v in done.items():
                answers = self.answers(uid)
                if not (why := gate.reasons(g, answers)):
                    continue
                sent = v.verdict == "yes" or (v.verdict == "maybe" and self.wants_maybe(uid))
                log.info("gate would %s %s for %s (%s), full check: %s%s%s",
                         "skip" if gate.skip(g, answers) else "keep (own words)", name, uid, ", ".join(why), v.verdict,
                         f" by {v.model}" if v.model != self.llm.model else "", ", DIFFERS" if sent else "")
        except Exception:
            log.exception("gate log")

    async def _shadow(self, shadow: Classifier, post: Post, uid: int, profile: str,
                      images: list[bytes], main: str, by: str = "") -> None:
        """A comparison model's verdict on the same request, to the log only."""
        started = None
        try:
            async with self.shadow_sem:
                started = time.monotonic()
                v = await shadow.classify(profile, post.text, images, post.date)
                took = time.monotonic() - started
        except asyncio.CancelledError:
            raise
        except Exception as e:
            took = time.monotonic() - started if started is not None else 0
            log.info("shadow %s %s/%s for %s: failed after %.0fs (main %s%s): %r",
                     shadow.model, post.peer, post.msg_ids[0], uid, took, main, by, e)
            return
        log.info("shadow %s %s/%s for %s: %s (main %s%s%s) [%s] %.0fs%s %s", shadow.model, post.peer,
                 post.msg_ids[0], uid, v.verdict, main, by, "" if v.verdict == main else ", DIFFERS",
                 _tokens(v), took, " text-only" if v.text_only else "", v.reason or v.odds)

    async def _images(self, post: Post, limit: int = MAX_IMAGES) -> list[bytes]:
        """Photos only, at most ~1 MB each; videos and files are never downloaded."""
        images: list[bytes] = []
        for m in post.photos[:limit]:
            size = _photo_size(m.media.photo)
            if size is None:
                continue
            data = await self.user.download_media(m, file=bytes, thumb=size)
            if data:
                images.append(data)
        return images

    def _done(self, post: Post, uid: int, keys: list[str]) -> None:
        for k in keys:
            self.store.mark_seen(k)
        self.verdicts.pop((post.peer, post.msg_ids[0], uid), None)
        self.copy_media.pop((uid, post.peer, post.msg_ids[0]), None)

    def _copy_pending(self, key: str, uid: int, post: Post) -> bool:
        """Whether a copy for this key is partly out or on its way: its
        retry must finish it, not ask the model again."""
        return (key in self.sending or f"{key}:media" in self.sending or f"{key}:plain" in self.sending
                or (uid, post.peer, post.msg_ids[0]) in self.copy_media)

    async def _send_copy(self, key: str, uid: int, post: Post, mark: str | None, miss: bool = True):
        """A copy of the post to uid: its photos and text, the chat's name
        linked to the post and the application button under the text. The
        message with the button, and the ids of the photos sent apart (an
        album, or a photo whose caption can't hold the text). Raises if
        not delivered, like notify; photos that went out aren't sent again.
        If Telegram refuses the copy itself (a 400), the text goes plain,
        without the post's formatting and photos."""
        ckey = (uid, post.peer, post.msg_ids[0])
        try:
            media = self.copy_media.get(ckey)
            if media is None:
                files = []
                if not any(k in self.sending for k in (key, f"{key}:media")):  # else they're on their way
                    for i, data in enumerate(await self._images(post, COPY_IMAGES)):
                        f = io.BytesIO(data)
                        f.name = f"photo{i}.jpg"
                        files.append(f)
                text, entities, cut = _copy_text(post, mark, CAPTION_MAX)
                if key in self.sending or (len(files) == 1 and not cut):
                    # parse_mode=None: with no entities Telethon would parse markdown.
                    sent = await self._deliver(key, uid, lambda: self.bot.send_file(
                        uid, files[0], caption=text, formatting_entities=entities, parse_mode=None,
                        buttons=self._buttons(post, miss)))
                    return sent, []
                media = []
                if files or f"{key}:media" in self.sending:
                    album = await self._deliver(f"{key}:media", uid, lambda: self.bot.send_file(
                        uid, files if len(files) > 1 else files[0], parse_mode=None))
                    media = [m.id for m in (album if isinstance(album, list) else [album]) if m is not None]
                self.copy_media[ckey] = media
            text, entities, _ = _copy_text(post, mark, TEXT_MAX)
            sent = await self._deliver(key, uid, lambda: self.bot.send_message(
                uid, text, formatting_entities=entities, link_preview=False, buttons=self._buttons(post, miss)))
        except errors.BadRequestError as e:
            if isinstance(e, UNREACHABLE):
                raise
            log.warning("copy of %s/%s for %s refused (%r): sending it plain", post.peer, post.msg_ids[0], uid, e)
            text, entities = _plain_text(post, mark)
            sent = await self._deliver(f"{key}:plain", uid, lambda: self.bot.send_message(
                uid, text, formatting_entities=entities, link_preview=False, buttons=self._buttons(post, miss)))
        media = self.copy_media.pop(ckey, None) or []
        return sent, media

    def _buttons(self, post: Post, miss: bool = True):
        return self._rows(post.peer, post.msg_ids[0], miss)

    def _rows(self, peer: int, msg_id: int, miss: bool, marked: bool = False):
        """"📝 Заявка" under a casting, if there is an application bot, and
        below it, a row apart, "Не по профилю" (if miss: the filter sent it). The
        button says what a tap does, "miss:" or "unmiss:": a tap repeats
        nothing, whatever the table holds by then."""
        rows = []
        if self.apply is not None:
            rows.append([Button.inline("📝 Заявка", f"apply:{peer}:{msg_id}".encode())])
        if miss:
            rows.append([Button.inline(MISSED, f"unmiss:{peer}:{msg_id}".encode()) if marked
                         else Button.inline(MISS, f"miss:{peer}:{msg_id}".encode())])
        return rows or None

    async def on_miss_button(self, ev) -> None:
        """"Не по профилю" tapped: the post goes to the miss table; the marked
        button takes it back. Only a note for whoever tunes the filter:
        nothing the bot does depends on it, so a slip of the finger costs
        nothing."""
        uid = ev.sender_id
        try:
            if uid != self.owner and not self.store.is_member(uid):
                await ev.answer()
                return
            try:
                action, peer, msg_id = ev.data.decode().split(":")
                peer, msg_id = int(peer), int(msg_id)
            except ValueError:
                await ev.answer()
                return
            marked = action == "miss"
            if marked:
                text = ""
                try:
                    m = await ev.get_message()
                    text = (m.message or "") if m is not None else ""
                except Exception as e:
                    log.warning("the message under a miss button for %s: %r", uid, e)
                self.store.add_miss(uid, peer, msg_id, text, self.profile_of(uid) or "")
            else:
                self.store.remove_miss(uid, peer, msg_id)
            log.info("%s/%s for %s: %s", peer, msg_id, uid, "marked as a miss" if marked else "miss mark taken back")
            try:  # the query may have expired meanwhile: the keyboard still changes
                await ev.answer("Записал, спасибо. Нажми ещё раз, чтобы отменить." if marked else "Отметку снял.")
            except Exception as e:
                log.warning("answering a miss button for %s: %r", uid, e)
            try:
                # The keyboard only: the text and its formatting stay.
                await self.bot(functions.messages.EditMessageRequest(
                    peer=uid, id=ev.message_id,
                    reply_markup=self.bot.build_reply_markup(self._rows(peer, msg_id, True, marked))))
            except errors.MessageNotModifiedError:
                pass
        except Exception:
            log.exception("the miss button")

    async def on_apply_button(self, ev) -> None:
        """"📝 Заявка" tapped: the reply comes in the application bot's chat."""
        uid = ev.sender_id
        try:
            if uid != self.owner and not self.store.is_member(uid):
                await ev.answer()
                return
            if self.apply is None:
                await ev.answer("Заявки сейчас выключены.")
                return
            try:
                _, peer, msg_id = ev.data.decode().split(":")
                peer, msg_id = int(peer), int(msg_id)
            except ValueError:
                await ev.answer()
                return
            apply = self.apply
            await ev.answer(f"Пишу заявку, пришлю в {apply.shown}")
            why = await apply.from_button(uid, peer, msg_id)
            if why == "start":
                text = f"Сначала открой {apply.shown} и нажми «Start», потом снова нажми «📝 Заявка»."
            elif why == "down":
                text = f"{apply.shown} сейчас не отвечает. Попробуй через несколько минут."
            else:
                return
            await self.bot.send_message(uid, text, parse_mode=None)
        except Exception:
            log.exception("the application button")

    async def send_hit(self, post: Post, uid: int, verdict: str) -> None:
        """Raises if not delivered (also when he blocked the bot): the post waits.

        Not sent if it is a casting sent to them lately, unless its terms
        are better: then it replaces that message. If the model can't tell,
        it is sent: a repeat is better than a miss."""
        async with self.hit_locks.setdefault(uid, asyncio.Lock()):
            key = self._post_key("hit", post, uid)
            replaces = self.replacing.get(key)
            if not self._copy_pending(key, uid, post) and len(post.text) >= SAME_MIN_TEXT:
                recent = self.store.recent_hits(uid, int(time.time()) - SAME_WINDOW, SAME_RECENT)
                if recent:
                    try:
                        async with self.llm_sem:
                            same, better = await self.llm.same_as(post.text[:SAME_TEXT], [t for *_, t in recent],
                                                                  post.date, f"{post.peer}/{post.msg_ids[0]} for {uid}")
                    except Exception as e:
                        log.warning("same-casting check for %s/%s failed, sending: %r",
                                    post.peer, post.msg_ids[0], e)
                        same, better = None, False
                    else:
                        if same is None:
                            log.info("%s/%s for %s: not the same as any of the last %d sent",
                                     post.peer, post.msg_ids[0], uid, len(recent))
                    self.progress()  # a model call may take minutes: not a hang
                    if same is not None:
                        if not better:
                            log.info("%s/%s for %s: same as message %s sent before, not sent",
                                     post.peer, post.msg_ids[0], uid, recent[same][0])
                            return
                        old_id, old_ts, _ = recent[same]
                        if time.time() - old_ts < REPLACE_MAX:
                            replaces = self.replacing[key] = old_id
                        log.info("%s/%s for %s: better than message %s sent before, %s",
                                 post.peer, post.msg_ids[0], uid, old_id,
                                 "replacing it" if replaces else "too old to delete, sending both")
            sent, media = await self._send_copy(key, uid, post, None if verdict == "yes" else "🤔 Возможно подходит")
            if sent is not None and len(post.text) >= SAME_MIN_TEXT:
                self.store.add_hit(uid, sent.id, post.text[:SAME_TEXT], media)
            if replaces is not None:
                self.replacing.pop(key, None)
                old = [replaces, *self.store.hit_media(uid, replaces)]
                self.store.remove_hit(uid, replaces)
                try:
                    await asyncio.wait_for(self.bot.delete_messages(uid, old), NOTIFY_TIMEOUT)
                except Exception as e:
                    log.warning("deleting the replaced message %s for %s: %r", replaces, uid, e)

    async def send_unchecked(self, post: Post) -> None:
        """A post that kept failing: better shown unchecked than lost. To
        everyone it isn't done for yet; raises if it didn't reach someone."""
        error: BaseException | None = None
        for uid, _ in self.audience():
            keys = [self._seen_prefix(uid) + k for k in _keys(post)]
            if any(self.store.seen(k) for k in keys):
                continue
            try:
                await self._send_copy(self._post_key("unchecked", post, uid), uid, post,
                                      "⚠️ Не смог проверить, посмотри сам", miss=False)
            except (errors.FloodWaitError, errors.UnauthorizedError):
                raise
            except Exception as e:
                if uid == self.owner or not _lasting_send_error(e):
                    error = error or e
                    continue
                log.info("user %s can't be reached (%r): post %s/%s dropped for them",
                         uid, e, post.peer, post.msg_ids[0])
            self._done(post, uid, keys)
        if error is not None:
            raise error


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
