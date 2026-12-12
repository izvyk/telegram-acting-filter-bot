"""The application bot: a second Telegram bot in the same process, for the
same people (the owner and those he invited), in a chat of its own.

Someone forwards it a casting, or taps "📝 Заявка" under a casting from the
filter bot, and it writes the reply to send, from their form (/anketa). Only
what the form says goes in; every item the post asks for is there, and what
the form doesn't answer, or what they must decide themselves, is marked. It
also says where to send it.
"""

import asyncio
import html
import logging
import re
import time

from telethon import TelegramClient, errors, events, functions, types, utils

from .app import MAX_IMAGES, RECONNECT, QuietSession, _describe, _photo_size
from .llm import Classifier, Draft

log = logging.getLogger("casting_filter")

COMMANDS = [
    ("anketa", "Показать или заменить анкету"),
    ("start", "Что я умею"),
]

HELP = """\
Я пишу отклик на кастинг по твоей анкете.

Перешли мне пост с кастингом (или нажми «📝 Заявка» под кастингом от {filter}), \
и я пришлю текст заявки и куда его отправить.

Беру только то, что есть в анкете, и ничего не придумываю. Чего в анкете нет, \
помечаю ❓, в чём не уверен — ⚠️. Что решаешь ты сам (когда приехать, какую роль \
выбрать), тоже помечаю ❓.

/anketa — показать анкету; /anketa и текст — заменить её"""

ANKETA_HOWTO = """\
Пришли /anketa и дальше всё о себе одним сообщением: ФИО, возраст или дата \
рождения, город, рост, вес, размеры, внешность, типаж, образование, опыт (кино, \
театр, реклама), навыки, языки, контакты, ссылки на фото, видеовизитку, портфолио. \
Что будет в анкете, то и пойдёт в заявки, ничего сверх этого я не добавлю."""

# A link to a post: t.me/<name>/<id> or t.me/c/<id>/<id>.
POST_LINK = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:c/(?P<cid>\d+)|(?:s/)?(?P<name>[a-z]\w{3,31}))"
    r"/(?P<msg>\d+)",
    re.IGNORECASE,
)
ALBUM_WAIT = 60  # s; the other messages of a forwarded album are skipped this long
ALBUM_SPAN = 10  # messages around a post searched for the rest of its album

MARKS = {"check": "⚠️", "unknown": "❓", "self": "❓"}
NOTES = {"check": "проверь", "unknown": "нет в анкете", "self": "реши сам"}


def render(d: Draft) -> str:
    """The reply as HTML: where to send it, the text to copy (in a block a tap
    copies), then what to check or fill in."""
    head = []
    if d.send_to:
        head.append(f"<b>Куда отправлять:</b> {html.escape(d.send_to)}")
    if d.deadline:
        head.append(f"<b>Срок:</b> {html.escape(d.deadline)}")
    if not d.items:
        return "\n".join([*head, "", "В посте не нашёл, что нужно прислать для заявки."]).strip()
    lines, notes = [], []
    for i, it in enumerate(d.items, 1):
        mark = MARKS.get(it.status)
        if it.status in ("ok", "check"):
            line = f"{i}. {it.ask}: {it.answer}" + (f" {mark}" if mark else "")
        else:
            line = f"{i}. {it.ask}: {mark}"
        lines.append(line)
        if mark:
            notes.append(f"{mark} {i} — {NOTES[it.status]}" + (f": {it.note}" if it.note else ""))
    parts = []
    if head:
        parts.append("\n".join(head))
    parts.append("<pre>" + html.escape("\n".join(lines)) + "</pre>")
    if notes:
        parts.append(html.escape("\n".join(notes)))
    return "\n\n".join(parts)


class ApplyBot:
    def __init__(self, app, token: str):
        self.app = app
        self.token = token
        cfg = app.cfg
        self.client = TelegramClient(
            QuietSession(str(cfg.state_dir / "apply_bot")), cfg.api_id, cfg.api_hash,
            catch_up=True, **RECONNECT,
        )
        # Few requests and the text matters: the main model, thinking harder.
        # Its own key, if given: the filter's usage stays apart.
        self.llm = Classifier(cfg, api_key=cfg.apply_llm_api_key or None, effort="high", retries=1)
        self.name: str | None = None  # the bot's @username
        self.albums: dict[int, float] = {}  # grouped_id -> when (monotonic)
        self.tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        self.client.add_event_handler(
            self.on_message, events.NewMessage(incoming=True, func=lambda e: e.is_private)
        )
        await self.client.start(bot_token=self.token)
        me = await self.client.get_me()
        self.name = me.username
        log.info("application bot @%s up", self.name)
        try:
            await self.client(functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(), lang_code="",
                commands=[types.BotCommand(c, d) for c, d in COMMANDS],
            ))
        except Exception:
            log.exception("application bot: setting the command menu failed, carrying on")

    async def stop(self) -> None:
        for t in list(self.tasks):
            t.cancel()
        await self.client.disconnect()

    def allowed(self, uid: int) -> bool:
        return uid == self.app.owner or self.app.store.is_member(uid)

    def anketa(self, uid: int) -> str | None:
        return self.app.store.get(f"anketa:{uid}")

    # Messages to the application bot

    async def on_message(self, ev) -> None:
        uid = ev.sender_id
        if not self.allowed(uid):
            log.info("application bot: message from %s, who is neither the owner nor invited", uid)
            return
        # Replayed by catch_up after a crash: not twice (as in the filter bot).
        mark = f"apply_last:{self.token.split(':')[0]}"
        if ev.id <= int(self.app.store.get(mark) or 0):
            return
        self.app.store.set(mark, str(ev.id))
        text = (ev.raw_text or "").strip()
        m = re.match(r"^(/\w+)(?:@\w+)?\s*(.*)$", text, re.S)
        cmd, arg = (m.group(1).lower(), m.group(2).strip()) if m else ("", "")
        try:
            if cmd == "/anketa":
                await self.cmd_anketa(ev, uid, arg)
            elif cmd or not (text or ev.message.media):
                await self.cmd_start(ev, uid)
            else:
                gid = ev.message.grouped_id
                if gid:
                    now = time.monotonic()
                    self.albums = {g: t for g, t in self.albums.items() if now - t < ALBUM_WAIT}
                    if gid in self.albums:
                        return  # another message of an album being answered
                    self.albums[gid] = now
                await self.answer(uid, ev.message)
        except Exception as e:
            log.exception("application bot: handling %r failed", text[:50])
            await ev.respond(f"Что-то сломалось, заявку я не написал. Для того, кто держит сервер: "
                             f"{_describe(e)}", parse_mode=None)

    async def cmd_start(self, ev, uid: int) -> None:
        text = HELP.format(filter=f"@{self.app.bot_name}" if self.app.bot_name else "бота с кастингами")
        if not self.anketa(uid):
            text = "Сначала пришли анкету.\n\n" + ANKETA_HOWTO + "\n\n" + text
        await ev.respond(text, parse_mode=None)

    async def cmd_anketa(self, ev, uid: int, arg: str) -> None:
        if arg:
            self.app.store.set(f"anketa:{uid}", arg)
            await ev.respond("Анкета сохранена:\n\n<pre>" + html.escape(arg) + "</pre>", parse_mode="html")
        elif current := self.anketa(uid):
            # In a block a tap copies, to change it and send it back.
            await ev.respond("Твоя анкета:\n\n<pre>" + html.escape(current) + "</pre>\n\n"
                             "Чтобы заменить: /anketa и весь новый текст.", parse_mode="html")
        else:
            await ev.respond(ANKETA_HOWTO, parse_mode=None)

    # Writing the reply

    async def answer(self, uid: int, msg) -> None:
        """A casting someone forwarded or pasted: the reply, in this chat."""
        if not self.anketa(uid):
            await self.client.send_message(uid, "Сначала пришли анкету.\n\n" + ANKETA_HOWTO, parse_mode=None)
            return
        note = await self.client.send_message(uid, "✍️ Пишу заявку…")
        try:
            text, images = await self.source(msg)
            await self.write(uid, text, images, note)
        except Exception as e:
            log.warning("application bot: writing a reply for %s failed: %r", uid, e)
            await note.edit(f"Не получилось написать заявку: {_describe(e)}. Попробуй ещё раз.")

    async def from_button(self, uid: int, peer: int, msg_id: int) -> bool:
        """A tap on "📝 Заявка" under a casting: the reply, in this bot's chat.
        False if this bot can't write to them yet (they haven't started it)."""
        try:
            if not self.anketa(uid):
                await self.client.send_message(uid, "Сначала пришли анкету, потом снова нажми «📝 Заявка».\n\n"
                                               + ANKETA_HOWTO, parse_mode=None)
                return True
            note = await self.client.send_message(uid, "✍️ Пишу заявку…")
        except (ValueError, errors.PeerIdInvalidError, errors.UserIsBlockedError,
                errors.InputUserDeactivatedError) as e:
            log.info("application bot can't write to %s yet: %r", uid, e)
            return False
        try:
            got = await self.fetch(peer, None, msg_id)
            if got is None:
                await note.edit("Не смог открыть этот пост. Перешли его мне сам.")
                return True
            await self.write(uid, *got, note)
        except Exception as e:
            log.warning("application bot: writing a reply for %s failed: %r", uid, e)
            await note.edit(f"Не получилось написать заявку: {_describe(e)}. Попробуй ещё раз.")
        return True

    async def write(self, uid: int, text: str, images: list[bytes], note) -> None:
        if not text.strip() and not images:
            await note.edit("В сообщении нет ни текста, ни картинок. Перешли пост с кастингом.")
            return
        draft = await self.llm.draft(self.anketa(uid), text, images)
        log.info("application bot: reply for %s: %d items, %s to fill in", uid, len(draft.items),
                 sum(it.status != "ok" for it in draft.items))
        await note.edit(render(draft), parse_mode="html", link_preview=False)

    async def source(self, msg) -> tuple[str, list[bytes]]:
        """The casting's text and images. Read through the reader account
        where it can (the full post and its whole album): a casting from the
        filter bot (its excerpt is cut short), a post forwarded from a chat,
        a bare link. Otherwise the message itself."""
        fwd = msg.fwd_from
        from_filter = (fwd is not None and isinstance(fwd.from_id, types.PeerUser)
                       and self.app.bot_id is not None and fwd.from_id.user_id == self.app.bot_id)
        urls = [e.url for e in msg.entities or [] if isinstance(e, types.MessageEntityTextUrl)]
        text = msg.raw_text or ""
        bare = POST_LINK.fullmatch(text.strip()) is not None
        if from_filter or bare:
            for link in [*urls, text]:
                if m := POST_LINK.search(link):
                    cid, name, mid = m.group("cid"), m.group("name"), int(m.group("msg"))
                    peer = utils.get_peer_id(types.PeerChannel(int(cid))) if cid else None
                    if got := await self.fetch(peer, name, mid):
                        return got
        if fwd is not None and isinstance(fwd.from_id, types.PeerChannel) and fwd.channel_post:
            if got := await self.fetch(utils.get_peer_id(fwd.from_id), None, fwd.channel_post):
                return got
        images = await self.download([msg] if isinstance(msg.media, types.MessageMediaPhoto) else [],
                                     self.client)
        return text, images

    async def fetch(self, peer: int | None, name: str | None, msg_id: int) -> tuple[str, list[bytes]] | None:
        """A post with its album, read by the reader account; None if it can't."""
        user = self.app.user
        try:
            entity = self.app.channels.get(peer) if peer is not None else None
            if entity is None:
                entity = await user.get_entity(peer if peer is not None else name)
            m = await user.get_messages(entity, ids=msg_id)
            if m is None:
                return None
            msgs = [m]
            if m.grouped_id:
                around = await user.get_messages(entity, ids=list(range(msg_id - ALBUM_SPAN, msg_id + ALBUM_SPAN + 1)))
                msgs = sorted((x for x in around if x is not None and x.grouped_id == m.grouped_id),
                              key=lambda x: x.id)
        except Exception as e:
            log.info("application bot: reading post %s/%s failed: %r", peer or name, msg_id, e)
            return None
        text = "\n\n".join(x.raw_text for x in msgs if x.raw_text)
        photos = [x for x in msgs if isinstance(x.media, types.MessageMediaPhoto) and x.media.photo]
        return text, await self.download(photos, user)

    async def download(self, msgs, client) -> list[bytes]:
        images = []
        for m in msgs[:MAX_IMAGES]:
            size = _photo_size(m.media.photo) if m.media and getattr(m.media, "photo", None) else None
            if size is None:
                continue
            if data := await client.download_media(m, file=bytes, thumb=size):
                images.append(data)
        return images

