"""The application bot: a second Telegram bot in the same process, for the
same people (the owner and those he invited), in a chat of its own.

Someone forwards it a casting, or taps "📝 Заявка" under a casting from the
filter bot, and it writes the reply to send, from their form (form.py, filled
in in the Mini App, or a text sent with /anketa), and attaches the photos and
videos the post asks for, if they were given to it in this chat. Only
what the form says goes in; every item the post asks for is there, and what
the form doesn't answer, or what they must decide themselves, is marked. It
also says where to send it, and says so when it couldn't read the whole post.
"""

import asyncio
import html
import logging
import re
import time
from dataclasses import dataclass

from telethon import Button, TelegramClient, errors, events, functions, types, utils

from . import form as forms
from .app import MAX_IMAGES, RECONNECT, QuietSession, _describe, _link, _photo_size, _username
from .llm import BAD_REQUEST, Classifier, Draft, _outage, anthropic_model, decision_model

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

# With the Mini App (webapp_url).
FORM_HOWTO = """\
Сначала заполни анкету для заявок: ФИО, контакты, опыт, ссылки. Рост, размеры и \
внешность я беру из твоего профиля. Что будет в анкете, то и пойдёт в заявки, \
ничего сверх этого я не добавлю."""

# A link to a post: t.me/<name>/<id> or t.me/c/<id>/<id>.
POST_LINK = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:c/(?P<cid>\d+)|(?:s/)?(?P<name>[a-z]\w{3,31}))"
    r"/(?P<msg>\d+)(?:\?\S*)?",
    re.IGNORECASE,
)
ADD_TTL = 900  # s; how long after "Добавить" photos are saved, not read as a casting
ALBUM_COLLECT = 2  # s; the parts of a forwarded album arrive one by one
ALBUM_SPAN = 10  # messages around a post searched for the rest of its album
READ_TIMEOUT = 60  # s; reading a post through the reader account
DRAFT_TIMEOUT = 180  # s; a model thinking hard over a long post
DAY_LIMIT = 30  # replies per person a day: each costs money
AT_ONCE, AT_ONCE_EACH = 3, 2  # replies being written, in all and per person
CHUNK = 3800  # chars per message: Telegram takes 4096

LIMIT_TEXT = f"Больше {DAY_LIMIT} заявок в день я не пишу. Завтра продолжим."

MARKS = {"check": "⚠️", "unknown": "❓", "self": "❓"}

TEXT_ONLY = ("⚠️ Картинки модель не приняла, пишу только по тексту: что было только "
             "на картинках, могло пропасть.")
NOT_OPENED = ("Не смог открыть пост по ссылке: я читаю только чаты из списка "
              "кастингов. Перешли сюда сам пост.")

# Facts an answer must not have unless the form (or the post) has them:
# numbers, links, @handles, e-mails (see guard).
FACT = re.compile(r"\S+@\S+\.\w+|https?://\S+|@\w{4,}|(?<!\d)\d+(?:[.,]\d+)?(?!\d)")
NUMBER = re.compile(r"(?<!\d)\d+(?:[.,]\d+)?(?!\d)")


def _own_link(msgs) -> str | None:
    """The link the filter's copy of a post ends with: the chat's name linked
    to the post. Links inside the post's own text are not it."""
    for m in reversed(msgs):
        raw = m.raw_text or ""
        end = len(raw.encode("utf-16-le")) // 2
        for e in reversed(m.entities or []):
            if (isinstance(e, types.MessageEntityTextUrl) and e.offset + e.length == end
                    and POST_LINK.search(e.url)):
                return e.url
    return None


def _fits(m, kind: str) -> bool:
    """Whether a message holds a file of this kind that can be sent again."""
    if getattr(m.media, "ttl_seconds", None):
        return False  # opens once
    if isinstance(m.media, types.MessageMediaPhoto):
        return kind != "video"
    mime = getattr(getattr(m.media, "document", None), "mime_type", None) or ""
    return mime.startswith("video/" if kind == "video" else "image/")


@dataclass
class Source:
    text: str = ""
    images: list[bytes] | None = None
    warning: str | None = None  # shown above the reply
    failed: str | None = None  # instead of a reply
    link: str | None = None  # the post, to go back to it from the reply


def with_links(msgs) -> str:
    """The messages' text, with links hidden behind words written out:
    "Анкета" pointing to a form must not lose its address."""
    parts = []
    for m in msgs:
        text = m.raw_text or ""
        links = [f"{label}: {e.url}" for e, label in m.get_entities_text(types.MessageEntityTextUrl)]
        if links:
            text = (text + "\n\nСсылки:\n" + "\n".join(links)).strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def guard(d: Draft, anketa: str, post: str) -> Draft:
    """A check on the model: an answer marked certain that has a number, a
    link, an @handle or an e-mail that neither the form nor the post has
    (the post's own item numbers and dates may be quoted) becomes one to check."""
    numbers = set(NUMBER.findall(anketa)) | set(NUMBER.findall(post))

    def known(fact: str) -> bool:
        fact = fact.rstrip(".,;:!?)»\"'")  # a link ending a sentence or a list
        if NUMBER.fullmatch(fact):
            return fact in numbers  # whole numbers: "25" isn't in "2025"
        return fact in anketa or fact in post

    for it in ([d.subject] if d.subject else []) + d.items:
        if not it.answer:
            continue
        # A choice or a suggestion ("self") can carry facts too.
        alien = [f.rstrip(".,;:!?)»\"'") for f in FACT.findall(it.answer) if not known(f)]
        if alien:
            it.status = "check"
            it.note = (it.note + "; " if it.note else "") + "в анкете нет: " + ", ".join(dict.fromkeys(alien))
    return d


def _size(text: str) -> int:
    """Length as Telegram counts it: UTF-16 units (an emoji is two)."""
    return len(text.encode("utf-16-le")) // 2


def _chunks(lines: list[str], wrap) -> list[str]:
    pieces = []
    for line in lines:
        # A line too long for one message (a form in one paragraph) is cut
        # into pieces, never shortened.
        while _size(line) > CHUNK:
            cut = CHUNK // 2  # surely under the limit in UTF-16 units
            pieces.append(line[:cut])
            line = line[cut:]
        pieces.append(line)
    out, cur = [], []
    for line in pieces:
        if cur and _size("\n".join(cur + [line])) > CHUNK:
            out.append(wrap("\n".join(cur)))
            cur = []
        cur.append(line)
    if cur:
        out.append(wrap("\n".join(cur)))
    return out


def pre_chunks(text: str) -> list[str]:
    """Text in copyable blocks, as many messages as it takes."""
    return _chunks(text.split("\n"), lambda t: "<pre>" + html.escape(t) + "</pre>")


def _line(it, num: str = "") -> str:
    mark = MARKS.get(it.status)
    if not it.answer:
        return f"{num}{it.ask}: {mark}"
    text = f"{it.ask}: {it.answer}" if it.label and it.ask else it.answer
    return num + text + (f" {mark}" if mark else "")


def render(d: Draft, warnings: list[str], link: str | None = None) -> list[str]:
    """The reply as HTML messages: warnings, where to send it, a link to the
    post and what else it asks for, then the application to copy (in a
    block a tap copies): the subject line and the post's items, marked ⚠️
    or ❓ in place. No notes below: they were in the way."""
    head = [html.escape(w) for w in warnings]
    if d.send_to:
        head.append(f"<b>Куда отправлять:</b> {html.escape(d.send_to)}")
    if link:
        head.append(f'<a href="{html.escape(link)}">Открыть пост</a>')
    if d.deadline:
        head.append(f"<b>Срок:</b> {html.escape(d.deadline)}")
    head += [f"❓ Ещё просят: {html.escape(x)}" for x in d.extra]
    if not d.items and not d.subject:
        if not d.extra:
            head.append("В посте не нашёл, что нужно прислать для заявки.")
        return _chunks(head, lambda t: t)
    lines = [_line(d.subject)] if d.subject else []
    lines += [_line(it, f"{i}. ") for i, it in enumerate(d.items, 1)]
    one = "\n\n".join(filter(None, ["\n".join(head), "<pre>" + html.escape("\n".join(lines)) + "</pre>"]))
    if _size(one) <= CHUNK:
        return [one]
    return [*_chunks(head, lambda t: t), *pre_chunks("\n".join(lines))]


class ApplyBot:
    def __init__(self, app, token: str):
        self.app = app
        self.token = token
        cfg = app.cfg
        self.client = TelegramClient(
            QuietSession(str(cfg.state_dir / "apply_bot")), cfg.api_id, cfg.api_hash,
            catch_up=True, **RECONNECT,
        )
        # Once: start() may be tried again after a failure.
        self.client.add_event_handler(
            self.on_message, events.NewMessage(incoming=True, func=lambda e: e.is_private)
        )
        # Few requests and the text matters: its own model if set (else the
        # main one), thinking hard (unless a gateway set to take no effort),
        # with time for it. Its own gateway key, if given: the filter's usage
        # stays apart.
        model = cfg.apply_llm_model or cfg.llm_model
        effort = "high" if cfg.llm_reasoning_effort or anthropic_model(model) else ""
        # The filter's fallbacks without our own model (asking the same model
        # again only doubles the wait in an outage); if none is left, the
        # filter's main one (unless a decision model: it writes no text).
        chain = [m for m in cfg.llm_fallback_model.split() if m != model]
        if not chain and cfg.llm_model != model and not decision_model(cfg.llm_model):
            chain = [cfg.llm_model]
        fallback = " ".join(chain) or None
        self.llm = Classifier(cfg, model=model, api_key=cfg.apply_llm_api_key or None, effort=effort,
                              timeout=DRAFT_TIMEOUT, retries=1, fallback_model=fallback,
                              main_timeout=DRAFT_TIMEOUT)
        self.name: str | None = None  # the bot's @username, once started
        self.albums: dict[int, list] = {}  # grouped_id -> the parts arrived so far
        self.busy: set[tuple] = set()  # (uid, peer, msg_id) being written from a button
        self.slots = asyncio.Semaphore(AT_ONCE)
        self.turns: dict[int, asyncio.Semaphore] = {}  # per person, taken before a slot

    @property
    def shown(self) -> str:
        return f"@{self.name}" if self.name else "второй бот"

    async def start(self) -> None:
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
        await self.client.disconnect()

    def allowed(self, uid: int) -> bool:
        return uid == self.app.owner or self.app.store.is_member(uid)

    def anketa(self, uid: int) -> str | None:
        return self.app.anketa_of(uid)

    def howto(self) -> str:
        return FORM_HOWTO if self.app.web else "Сначала пришли анкету.\n\n" + ANKETA_HOWTO

    def form_button(self, text: str = "Заполнить анкету"):
        """To the filter bot, whose button opens the Mini App: Telegram signs
        it for the bot it was opened from, and the profile is that one's."""
        if self.app.web and self.app.bot_name:
            return Button.url(text, f"https://t.me/{self.app.bot_name}?start=form")
        return None

    async def send(self, uid: int, text: str, **kwargs):
        return await self.client.send_message(uid, text, link_preview=False, **kwargs)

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
        cmd = m.group(1).lower() if m else ""
        try:
            parts = [ev.message]
            if (gid := ev.message.grouped_id) and not cmd:
                # The parts of an album come one by one: answered once, together.
                if gid in self.albums:
                    self.albums[gid].append(ev.message)
                    return
                self.albums[gid] = parts
                await asyncio.sleep(ALBUM_COLLECT)
                parts = sorted(self.albums.pop(gid), key=lambda x: x.id)
            if kind := self.adding(uid, parts):
                await self.add_files(ev, uid, kind, parts)
            elif cmd == "/start" and m.group(2).removeprefix("add_") in forms.FILES:
                await self.cmd_add(ev, uid, m.group(2).removeprefix("add_"))
            elif cmd == "/anketa":
                await self.cmd_anketa(ev, uid)
            elif cmd or not (text or ev.message.media):
                await self.cmd_start(ev, uid)
            else:
                await self.answer(uid, parts)
        except Exception as e:
            # Not the text: it may be the form, with a name and a phone.
            log.exception("application bot: handling %s failed", cmd or "a message")
            await ev.respond(f"Что-то сломалось, команду я не выполнил. Для админа сервера: "
                             f"{_describe(e)}", parse_mode=None)

    async def cmd_start(self, ev, uid: int) -> None:
        text = HELP.format(filter=f"@{self.app.bot_name}" if self.app.bot_name else "бота с кастингами")
        if self.app.web:
            text = text.replace("показать анкету; /anketa и текст — заменить её", "показать и изменить анкету")
        if not self.anketa(uid):
            text = self.howto() + "\n\n" + text
        await ev.respond(text, parse_mode=None, buttons=self.form_button("Открыть анкету"))

    async def cmd_anketa(self, ev, uid: int) -> None:
        full = with_links([ev.message])
        form = re.sub(r"^/\w+(?:@\w+)?\s*", "", full, count=1).strip()
        if form:
            self.app.store.set(f"anketa:{uid}", form)
            await ev.respond("Сохранил в анкету, в раздел «Другое»:" if self.app.web
                             else f"Анкета сохранена ({len(form)} символов):", parse_mode=None)
        elif current := self.anketa(uid):
            form = current
            await ev.respond("Твоя анкета, как я её читаю:" if self.app.web
                             else "Твоя анкета (чтобы заменить: /anketa и весь новый текст):",
                             parse_mode=None, buttons=self.form_button("Изменить анкету"))
        else:
            await ev.respond(self.howto(), parse_mode=None, buttons=self.form_button())
            return
        # In blocks a tap copies, to change it and send it back.
        for chunk in pre_chunks(form):
            await ev.respond(chunk, parse_mode="html")

    # Photos and videos to attach. Only the messages' ids are kept: the files
    # stay in this chat, at Telegram, and are sent again from there.

    def _forwarded_casting(self, m) -> bool:
        """From a channel, or a copy the filter bot sent (its pictures come
        without a caption when the text doesn't fit)."""
        who = m.fwd_from and m.fwd_from.from_id
        return isinstance(who, types.PeerChannel) or (
            isinstance(who, types.PeerUser) and who.user_id == self.app.bot_id)

    def adding(self, uid: int, parts: list) -> str | None:
        """The kind of files being added, if this message (or album) is some
        of them. A text, a file with a caption or a forwarded casting is a
        casting again, and ends the adding."""
        kind, _, at = (self.app.store.get(f"adding:{uid}") or "").partition(" ")
        if not kind:
            return None
        own = all(m.media and not (m.raw_text or "").strip() and not self._forwarded_casting(m) for m in parts)
        if own and time.time() - int(at) < ADD_TTL:
            return kind
        self.app.store.delete(f"adding:{uid}")
        return None

    async def cmd_add(self, ev, uid: int, kind: str) -> None:
        """"Добавить" in the Mini App, which opened this chat."""
        if self.app.files_of(uid).get(kind):
            await ev.respond(f"Сейчас сохранено ({forms.FILES[kind]}):")
            await self.attach(uid, [kind])
        self.app.store.set(f"adding:{uid}", f"{kind} {int(time.time())}")
        what = "видео" if kind == "video" else "фото, одно или несколько"
        await ev.respond(f"Пришли сюда {what}, без подписи. Сохраню как «{forms.FILES[kind]}» и буду "
                         "прикладывать к заявкам, когда кастинг это просит. Не удаляй потом эти "
                         "сообщения: файлы я беру из них.")

    async def add_files(self, ev, uid: int, kind: str, parts: list) -> None:
        self.app.store.set(f"adding:{uid}", f"{kind} {int(time.time())}")
        wrong = "Здесь нужно видео." if kind == "video" else "Здесь нужно фото."
        fit = [m.id for m in parts if _fits(m, kind)]
        if not fit:
            await ev.respond(wrong)
            return
        files = self.app.files_of(uid)
        ids = files.get(kind, []) + fit
        files[kind] = ids[:forms.MAX_FILES]
        self.app.set_files(uid, files)
        if len(ids) > forms.MAX_FILES:
            text = f"Больше {forms.MAX_FILES} не помещается, лишнее не сохранил. Убрать старые можно в анкете."
        else:
            text = f"Сохранил. Всего «{forms.FILES[kind]}»: {len(ids)}. Можно прислать ещё."
        if len(fit) < len(parts):
            text += f" Остальное не подошло. {wrong}"
        await ev.respond(text, buttons=self.form_button("Вернуться в анкету"))

    async def attach(self, uid: int, kinds: list[str]) -> None:
        """Sends the person's files of these kinds, to forward along."""
        files = self.app.files_of(uid)
        for kind in kinds:
            ids = files.get(kind)
            if not ids:
                continue
            got = [m for m in await self.client.get_messages(uid, ids=ids) if m is not None and m.media]
            # An album takes photos and ordinary videos; anything else goes alone.
            album = [m.media for m in got if isinstance(m.media, types.MessageMediaPhoto)
                     or (m.video and not m.video_note and not m.gif)]
            alone = [m.media for m in got if m.media not in album]
            for part in ([album] if len(album) > 1 else album) + alone:
                await self.client.send_file(uid, part)
            if len(got) < len(ids):
                await self.send(uid, f"⚠️ Часть файлов пропала ({forms.FILES[kind]}): сообщения с ними удалены. "
                                     "Убери их в анкете и добавь заново.", parse_mode=None)

    # Writing the reply

    def _over_limit(self, uid: int) -> bool:
        """Counts one more reply for today (Moscow); whether that's too many."""
        today = str(int(time.time() + 3 * 3600) // 86400)
        day, _, n = (self.app.store.get(f"replies:{uid}") or "").partition(" ")
        n = int(n) + 1 if day == today else 1
        if n > DAY_LIMIT:
            log.warning("application bot: %s is over %d replies today", uid, DAY_LIMIT)
            return True
        self.app.store.set(f"replies:{uid}", f"{today} {n}")
        return False

    async def answer(self, uid: int, msgs: list) -> None:
        """A casting someone forwarded or pasted: the reply, in this chat."""
        if not self.anketa(uid):
            await self.send(uid, self.howto(), parse_mode=None, buttons=self.form_button())
            return
        if self._over_limit(uid):
            await self.send(uid, LIMIT_TEXT, parse_mode=None)
            return
        note = await self.send(uid, "✍️ Пишу заявку…")
        try:
            async with self.turns.setdefault(uid, asyncio.Semaphore(AT_ONCE_EACH)), self.slots:
                await self.write(uid, await self.source(msgs), note)
        except Exception as e:
            await self.failed(uid, note, e)

    async def from_button(self, uid: int, peer: int, msg_id: int) -> str | None:
        """A tap on "📝 Заявка" under a casting: the reply, in this bot's chat.
        None if done (or at least started), else why not: "start" (they
        haven't started this bot) or "down"."""
        key = (uid, peer, msg_id)
        if key in self.busy:
            return None  # a second tap while it's being written
        self.busy.add(key)  # before any await: a quick second tap sees it
        try:
            return await self._from_button(uid, peer, msg_id)
        finally:
            self.busy.discard(key)

    async def _from_button(self, uid: int, peer: int, msg_id: int) -> str | None:
        try:
            if not self.anketa(uid):
                await self.send(uid, self.howto() + "\n\nПотом снова нажми «📝 Заявка».",
                                parse_mode=None, buttons=self.form_button())
                return None
            over = self._over_limit(uid)
            note = await asyncio.wait_for(self.send(uid, LIMIT_TEXT if over else "✍️ Пишу заявку…"), READ_TIMEOUT)
            if over:
                return None
        except (errors.FloodWaitError, ConnectionError, OSError, asyncio.TimeoutError) as e:
            log.info("application bot can't write to %s now: %s", uid, type(e).__name__)
            return "down"
        except Exception as e:
            # Never talked to them: Telethon can't find them (ValueError) or
            # Telegram refuses (PeerIdInvalid, UserIdInvalid, blocked).
            log.info("application bot can't write to %s: %s", uid, type(e).__name__)
            return "start"
        try:
            async with self.turns.setdefault(uid, asyncio.Semaphore(AT_ONCE_EACH)), self.slots:
                got = await self.read(peer, None, msg_id)
                src = got or Source(failed="Не смог открыть этот пост. Перешли его мне сам.")
                await self.write(uid, src, note)
        except Exception as e:
            await self.failed(uid, note, e)
        return None

    async def failed(self, uid: int, note, e: BaseException) -> None:
        # The error's type only: a bad model reply carries the form's data.
        log.warning("application bot: writing a reply for %s failed: %s", uid, type(e).__name__)
        try:
            await note.edit(f"Не получилось написать заявку: {_describe(e)}. Попробуй ещё раз.", parse_mode=None)
        except Exception:
            log.warning("application bot: telling %s failed", uid)

    async def write(self, uid: int, src: Source, note) -> None:
        if src.failed:
            await note.edit(src.failed, parse_mode=None)
            return
        if not src.text.strip() and not src.images:
            await note.edit("В сообщении нет ни текста, ни картинок. Перешли пост с кастингом.", parse_mode=None)
            return
        anketa, files = self.anketa(uid), self.app.files_of(uid)
        rules = forms.rules(self.app.form_of(uid), files, bool(self.app.store.get(f"anketa:{uid}")))
        warnings = [src.warning] if src.warning else []
        try:
            draft = await self.llm.draft(anketa, src.text, src.images or [], rules)
        except BAD_REQUEST as e:
            if not src.images or _outage(e) is not None:
                raise
            # The gateway may not take these images: the text alone, said so.
            draft = await self.llm.draft(anketa, src.text, [], rules)
            warnings.append(TEXT_ONLY)
        draft = guard(draft, anketa, src.text)
        log.info("application bot: reply for %s: %d items, %d to check or fill in", uid, len(draft.items),
                 sum(it.status != "ok" for it in draft.items))
        first, *rest = render(draft, warnings, src.link)
        await note.edit(first, parse_mode="html", link_preview=False)
        for chunk in rest:
            await self.send(uid, chunk, parse_mode="html")
        try:
            await self.attach(uid, [k for k in forms.FILES if k in draft.files and files.get(k)])
        except Exception as e:  # the text is there already
            log.warning("application bot: files for %s: %s", uid, type(e).__name__)
            await self.send(uid, "⚠️ Файлы приложить не получилось, приложи их сам.", parse_mode=None)

    async def source(self, msgs: list) -> Source:
        """The casting's text and images.

        - A casting from the filter bot (forwarded, or its text pasted with
          the link kept): the post it links to, read whole through the reader
          account; its own text is a cut excerpt, used only if that fails,
          and then said so.
        - A bare link: that post, or a plain "couldn't open it".
        - A post forwarded from a chat of the list: read whole (an album).
        - Anything else: the messages themselves.
        """
        first = msgs[0]
        fwd = first.fwd_from
        text = (first.raw_text or "").strip()
        own = _own_link(msgs)
        from_filter = ((fwd is not None and isinstance(fwd.from_id, types.PeerUser)
                        and self.app.bot_id is not None and fwd.from_id.user_id == self.app.bot_id)
                       or (fwd is None and own is not None))
        if from_filter:
            # The filter's copy: the post read whole through the reader
            # account (with its photos); else the copy's own text, which is
            # the post's (its photos came in a message of their own).
            if own is not None and (m := POST_LINK.search(own)) and (got := await self.read_link(m)):
                return got
            return Source(with_links(msgs), await self.photos(msgs, self.client), link=own)
        if len(msgs) == 1 and (m := POST_LINK.fullmatch(text)):
            return await self.read_link(m) or Source(failed=NOT_OPENED)
        if fwd is not None and isinstance(fwd.from_id, types.PeerChannel) and fwd.channel_post:
            if got := await self.read(utils.get_peer_id(fwd.from_id), None, fwd.channel_post):
                return got
        return Source(with_links(msgs), await self.photos(msgs, self.client))

    async def read_link(self, m: re.Match) -> Source | None:
        cid, name, mid = m.group("cid"), m.group("name"), int(m.group("msg"))
        peer = utils.get_peer_id(types.PeerChannel(int(cid))) if cid else None
        return await self.read(peer, name, mid)

    async def read(self, peer: int | None, name: str | None, msg_id: int) -> Source | None:
        """A post with its album, read by the reader account; None if it
        can't. Only chats of the list: the reader account is in others too
        (and its private chats), which are no one else's business."""
        if peer is not None:
            entity = self.app.channels.get(peer)
        else:
            entity = next((e for e in self.app.channels.values()
                           if (_username(e) or "").lower() == (name or "").lower()), None)
        if entity is None:
            return None
        user = self.app.user
        try:
            async with asyncio.timeout(READ_TIMEOUT):
                m = await user.get_messages(entity, ids=msg_id)
                if m is None:
                    return None
                msgs = [m]
                if m.grouped_id:
                    around = await user.get_messages(
                        entity, ids=list(range(max(1, msg_id - ALBUM_SPAN), msg_id + ALBUM_SPAN + 1)))
                    msgs = sorted((x for x in around if x is not None and x.grouped_id == m.grouped_id),
                                  key=lambda x: x.id)
                return Source(with_links(msgs), await self.photos(msgs, user), link=_link(entity, msg_id))
        except Exception as e:
            log.info("application bot: reading post %s/%s failed: %s", peer or name, msg_id, type(e).__name__)
            return None

    async def photos(self, msgs, client) -> list[bytes]:
        images = []
        for m in msgs:
            if len(images) >= MAX_IMAGES:
                break
            photo = getattr(m.media, "photo", None) if isinstance(m.media, types.MessageMediaPhoto) else None
            if not isinstance(photo, types.Photo):
                continue
            size = _photo_size(photo)
            if size is not None and (data := await client.download_media(m, file=bytes, thumb=size)):
                images.append(data)
        return images
