"""The profile as answers (filled in in the Mini App, worker/public): what may
be stored, and the text the filter reads, made from it.

A key that isn't there is a question left open: it restricts nothing and the
text doesn't mention it. The options' ids are the page's too (app.js), its
labels are its own."""

import datetime as dt
import re

# id -> how the text names it.
KINDS = {
    "film": "роли в кино и сериалах",
    "extras": "массовка, групповка, дублёры",
    "ads": "съёмки в рекламе и клипах",
    "reels": "рилс, обзоры, съёмки у блогеров",
    "photo": "фотосъёмки, каталоги, показы",
    "beauty": "модели для причёсок, макияжа и маникюра",
    "tv": "участие в ТВ-шоу и реалити",
    "audience": "зрители и болельщики",
    "theatre": "театр и мюзиклы",
    "voice": "озвучка и работа диктором",
    "dance": "танцы и хореография",
    "vocal": "вокал",
    "instr": "игра на музыкальных инструментах",
    "host": "работа ведущим",
    "anim": "работа аниматором или ростовой куклой",
    "circus": "цирковые номера и фокусы",
    "promo": "промо и листовки",
    "hostess": "хостес и встреча гостей",
    "tables": "модельные столы",
    "waiter": "официанты, бармены, гардероб",
    "admin": "администратор в салоне, клубе или ресторане",
    "office": "офисная работа и продажи",
    "courier": "курьеры и водители",
    "helper": "помощники, упаковка, склад, охрана",
    "master": "работа фотографом, видеографом, диджеем, визажистом, аквагримёром, мастером мастер-классов",
    "lingerie": "съёмки в белье и купальнике",
    "nude": "обнажение в кадре",
    "strip": "стриптиз и эротика",
    "escort": "эскорт и свидания",
    "perm": "постоянная работа с графиком",
    "night": "ночные смены",
    "other": "любая другая работа",
}
SCHEDULE = {"perm", "night"}  # how one works, not what as
LEN = {"short": "короткие", "mid": "средней длины (длиннее коротких, но не до плеч)", "shoulder": "до плеч",
       "long": "длинные", "bald": None}
HAIR = {  # colour, a man's noun, a woman's
    "blond": ("светлые", "блондин", "блондинка"),
    "ltbrown": ("светло-русые", None, None),
    "brown": ("русые", None, None),
    "dkbrown": ("тёмно-русые", None, None),
    "chestnut": ("каштановые", "шатен", "шатенка"),
    "black": ("чёрные", "брюнет", "брюнетка"),
    "red": ("рыжие", None, None),
    "grey": ("седые", None, None),
    "bright": ("яркого цвета (окрашены)", None, None),
}
EYES = {"blue": "голубые", "grey": "серые", "green": "зелёные", "brown": "карие"}
BODY = {"thin": "худощавое", "slim": "стройное", "mid": "среднее", "stocky": "плотное", "full": "полное"}
TYPE = {
    "slav": "славянский, европейский",
    "south": "южный: балканский, средиземноморский",
    "cauc": "кавказский",
    "asian": "азиатский",
    "afr": "африканский",
}
FEAT = {  # what a post may rule out; whose, if only one sex is asked
    "tattoo": ("тату на видном месте", None),
    "pierce": ("пирсинг на лице", None),
    "braces": ("брекеты", None),
    "muscle": (None, None),  # goes to the body
    "lashes": ("наращённые ресницы", "f"),
    "nails": ("длинные ногти или гель-лак", "f"),
    "filler": ("заметная пластика или увеличенные губы", None),
}
BEARD = {
    "no": "Бороды и усов нет.",
    "can": "Есть борода или усы, могу сбрить.",
    "keep": "Есть борода или усы, сбривать не буду.",
}
TRAVEL = {
    "city": "Работаю только в этом городе: в область и в другие города не езжу.",
    "region": "Работаю в городе и в области, в другие города не езжу.",
    "paid": "Работаю в городе и в области. В другие города езжу, только если дорогу оплачивает заказчик.",
    "any": "Работаю в городе и в области, в другие города тоже езжу.",
}
NEEDS = {
    "cut": "стрижка",
    "dye": "окрашивание волос",
    "kiss": "поцелуи в кадре",
    "lang": None,  # by the languages given
    "owncar": "своя машина",
    "med": "медкнижка",
    "tax": "самозанятость или ИП",
    "ru": "гражданство РФ",
    "edu": "актёрское образование",
    "exp": "опыт съёмок",
}
ONLINE = "онлайн-работу (удалённо, из дома, по видеосвязи)"
FREE = "(без оплаты, за опыт, TFP, бартер)"

KEEP_DAYS = 3  # a mark this old goes: the bot sends no post older than that
MAX_AHEAD = 200  # days; the page shows 20 weeks


# What a key may hold: the value to store, or ValueError.

def _int(lo: int, hi: int):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError
        return v
    return check


def _option(options):
    def check(v):
        if not isinstance(v, str) or v not in options:
            raise ValueError
        return v
    return check


def _options(options):
    def check(v):
        if not isinstance(v, list) or not all(isinstance(x, str) and x in options for x in v):
            raise ValueError
        return [x for x in options if x in v]
    return check


def _line(limit: int):
    def check(v):
        if not isinstance(v, str) or len(v) > limit:
            raise ValueError
        v.encode()  # half an emoji: a ValueError here, not later in the database
        return " ".join(v.split())
    return check


def _text(limit: int):
    def check(v):
        if not isinstance(v, str) or len(v) > limit:
            raise ValueError
        v.encode()
        return v.strip()
    return check


def _bool(v):
    if not isinstance(v, bool):
        raise ValueError
    return v


def _play(v):
    if not isinstance(v, list) or len(v) != 2:
        raise ValueError
    lo, hi = map(_int(5, 90), v)
    if lo > hi:
        raise ValueError
    return [lo, hi]


def _girth(v):
    if not isinstance(v, list) or len(v) != 3:
        raise ValueError
    return [_int(40, 180)(x) for x in v]


def _size(v):
    m = re.fullmatch(r"([0-9]{2})(?:-([0-9]{2}))?", v) if isinstance(v, str) else None
    sizes = [int(x) for x in m.groups() if x] if m else []
    if not sizes or any(s % 2 or not 38 <= s <= 70 for s in sizes) or (len(sizes) == 2 and sizes[1] != sizes[0] + 2):
        raise ValueError
    return v


def _time(v):
    if v == "" or (isinstance(v, str) and re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", v)):
        return v
    raise ValueError


def _mark(v):
    """A day's mark: ["busy"], ["short"], ["hours", from, to] (one may be ""), ["pay", sum]."""
    match v:
        case ["busy"] | ["short"]:
            return v
        case ["hours", a, b]:
            if not (_time(a) or _time(b)) or (a and _time(b) and a >= b):
                raise ValueError
            return v
        case ["pay", n]:
            _int(500, 1_000_000)(n)
            return v
    raise ValueError


FIELDS = {
    "sex": _option(("m", "f")),
    "age": _int(1, 99),
    "play": _play,
    "older": _int(5, 90),
    "height": _int(140, 220),
    "size": _size,
    "girth": _girth,
    "len": _option(LEN),
    "hair": _option(HAIR),
    "eyes": _option(EYES),
    "body": _option(BODY),
    "type": _option(TYPE),
    "feat": _options(FEAT),
    "beard": _option(BEARD),
    "city": _line(40),
    "travel": _option(TRAVEL),
    "needs": _options(NEEDS),
    "langs": _line(100),
    "shift": _int(500, 1_000_000),
    "hour": _int(50, 100_000),
    "free_off": _bool,
    "free_cond": _line(150),
    "online": _bool,
    "own": _text(1000),
}


def patch(answers: dict, change: dict, today: dt.date) -> tuple[dict, list[str]]:
    """The answers with a change to them ({key: value}, None clears), and the
    keys refused: those keep what they had. "off" (kinds not to send), "cond"
    (conditions by kind), "days" and "onl" (the days whose mark doesn't hold for
    online work; "online": none does) change by entry, so that two phones, or
    a change sent twice, don't undo each other."""
    new = dict(answers)
    bad = []

    def entries(key, value, check):
        if not isinstance(value, dict):
            bad.append(key)
            return
        have = dict(new.get(key) or {})
        for k, v in value.items():
            try:
                v = check(k, v)
            except (ValueError, TypeError):
                bad.append(f"{key}.{str(k)[:40]}")
                continue
            if v:
                have[k] = v
            else:
                have.pop(k, None)
        new[key] = have

    def kind(k, value):
        if k not in KINDS:
            raise ValueError
        return value

    def day(k, v):
        d = dt.date.fromisoformat(k)
        if v is None:
            return None
        if k != d.isoformat() or (d - today).days > MAX_AHEAD:
            raise ValueError
        return _mark(v)

    def online(k, v):
        return bool(day(k, ["busy"] if v is not None and _bool(v) else None))

    for key, value in change.items():
        if key == "off":
            entries(key, value, lambda k, v: kind(k, bool(v)))
        elif key == "cond":
            entries(key, value, lambda k, v: kind(k, _line(150)(v or "")))
        elif key == "days":
            entries(key, value, day)
        elif key == "onl":
            entries(key, value, online)
        elif key in FIELDS:
            try:
                value = None if value is None else FIELDS[key](value)
            except (ValueError, TypeError):
                bad.append(key)
                continue
            if value in (None, "", [], False):
                # Whom the castings are for: changed, never cleared (the age
                # once castings go by these answers).
                if key == "sex" or (key == "age" and answers.get("started")):
                    bad.append(key)
                else:
                    new.pop(key, None)
            else:
                new[key] = value
        else:
            bad.append(str(key)[:40])
    if days := new.get("days"):
        old = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
        new["days"] = {d: m for d, m in sorted(days.items()) if d >= old}
    if "onl" in new:  # nothing without a mark that says "can't"
        new["onl"] = {d: True for d in sorted(new["onl"]) if new.get("days", {}).get(d, ["pay"])[0] != "pay"}
    return new, bad


def years(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "год"
    return "года" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "лет"


def _cap(s: str) -> str:
    return s[0].upper() + s[1:]


def _dot(s: str) -> str:
    return s if s[-1] in ".!?" else s + "."


def hair_text(a: dict) -> str:
    out = [LEN[a["len"]]] if a.get("len") else []
    if a.get("hair"):
        colour, man, woman = HAIR[a["hair"]]
        noun = {"f": woman, "m": man}.get(a.get("sex"))
        out.append(colour + (f" ({noun})" if noun else ""))
    return ", ".join(out)


def features(a: dict) -> list[str]:
    """An answer hidden by another (nails, after the sex was changed) stays
    stored and unsaid."""
    return [name for f, (name, whose) in FEAT.items()
            if name and f in a.get("feat", []) and whose in (None, a.get("sex"))]


def _looks(a: dict) -> list[str]:
    sex, feat = a.get("sex"), a.get("feat", [])
    female = sex == "f"
    who = []
    if sex:
        young = a.get("age", 0) < 35
        who.append(("Девушка" if young else "Женщина") if female else ("Парень" if young else "Мужчина"))
    if age := a.get("age"):
        who.append(f"{age} {years(age)}")
    if play := a.get("play"):
        who.append(f"игровой возраст {play[0]}-{play[1]}")
    s = [_cap(", ".join(who)) + "."] if who else []
    if a.get("height"):
        s.append(f"Рост {a['height']}.")
    if a.get("size"):
        s.append(f"Размер одежды {a['size']}.")
    if a.get("girth"):
        s.append("Параметры {}/{}/{} (грудь, талия, бёдра).".format(*a["girth"]))
    if a.get("len") == "bald":
        s.append("Голова бритая или лысая.")
    elif hair := hair_text(a):
        s.append(f"Волосы {hair}.")
    if a.get("eyes"):
        s.append(f"Глаза {EYES[a['eyes']]}.")
    if a.get("body"):
        s.append(f"Телосложение {BODY[a['body']]}" + (", подкачанное." if "muscle" in feat else "."))
    elif "muscle" in feat:
        s.append("Тело подкачанное.")
    if a.get("type"):
        s.append(f"Типаж {TYPE[a['type']]}.")
    if sex == "m" and a.get("beard"):
        s.append(BEARD[a["beard"]])
    out = [" ".join(s)] if s else []
    if have := features(a):
        out.append(f"У меня есть: {', '.join(have)}. Если в посте написано, что с этим нельзя, мне не подходит.")
    return out


def _work(a: dict) -> list[str]:
    off = a.get("off", {})
    no = [name for k, name in KINDS.items() if k in off and k != "other"]
    out = []
    if "other" in off:
        yes = [name for k, name in KINDS.items() if k not in off and k not in SCHEDULE]
        out.append(f"Присылай только такую работу: {'; '.join(yes)}. Другую не присылай." if yes
                   else "Не присылай никакую работу.")
        if no:
            out.append(f"Не присылай: {'; '.join(no)}.")
    elif no:
        out.append(f"Присылай любую работу, кроме такой: {'; '.join(no)}.")
    cond = [f"{_cap(name)}: {_dot(a['cond'][k])}" for k, name in KINDS.items()
            if k not in off and a.get("cond", {}).get(k)]
    if cond:
        out.append("Присылай, но с условием:\n" + "\n".join(cond))
    return out


def _pay(a: dict) -> str:
    shift, hour = a.get("shift"), a.get("hour")
    s = []
    if shift:
        s.append(f"Оплата не меньше {shift} ₽ за полную смену (12 часов).")
    # An hourly minimum below the shift's would make a post both fit and not.
    if hour and not (shift and hour * 12 < shift):
        s.append(f"Если оплата почасовая - не меньше {hour} ₽ в час.")
    if a.get("free_off"):
        s.append(f"Не присылай бесплатную работу {FREE}.")
    elif a.get("free_cond"):
        s.append(f"Бесплатную работу {FREE} присылай с условием: {_dot(a['free_cond'])}")
    elif s:
        s.append(f"Бесплатную работу {FREE} тоже присылай, минимум оплаты к ней не относится.")
    return " ".join(s)


def _days(a: dict, day: dt.date) -> str:
    groups: dict[tuple, list[dt.date]] = {}
    for key, mark in sorted(a.get("days", {}).items()):
        if (d := dt.date.fromisoformat(key)) >= day:
            online = not a.get("online") and key in a.get("onl", {})
            groups.setdefault((tuple(mark), online), []).append(d)
    lines = []
    for (mark, online), ds in groups.items():
        dates = ", ".join(d.strftime("%d.%m") for d in ds)
        one = len(ds) == 1
        match mark:
            case ("busy",):
                lines.append(f"{dates} весь день - не присылай.")
            case ("short",):
                lines.append(f"{dates} - не присылай полные смены (12 часов). "
                             f"Короткие смены в {'этот день' if one else 'эти дни'} можно.")
            case ("hours", start, end):
                hours = " ".join(filter(None, [start and f"с {start}", end and f"до {end}"]))
                lines.append(f"{dates} {hours} - не присылай. "
                             f"В другие часы {'этого дня' if one else 'этих дней'} можно.")
            case ("pay", least):
                lines.append(f"{dates} - присылай, только если оплата не меньше {least} ₽.")
        if online:
            lines[-1] += f" Но {ONLINE} присылай и на {f'часы {hours}' if mark[0] == 'hours' else 'эту дату' if one else 'эти даты'}."
    return "Ограничения по датам:\n" + "\n".join(lines) if lines else ""


def render(a: dict, day: dt.date) -> str:
    """The text the filter reads for a post of that day (in Moscow): days
    before it are left out."""
    out = _looks(a)
    if a.get("langs"):
        out.append("Говорю по-русски, другие языки: " + _dot(a["langs"]))
    # The city alone could be read as "nowhere else": both answers or none.
    if a.get("city") and a.get("travel"):
        out.append(f"Живу в городе {a['city']}. {TRAVEL[a['travel']]}")
    out += _work(a)
    needs = [name or ("знание языка, кроме русского и перечисленных" if a.get("langs")
                      else "знание другого языка, кроме русского")
             for k, name in NEEDS.items() if k in a.get("needs", [])]
    if needs:
        out.append(f"Не присылай, если в посте обязательно нужны: {'; '.join(needs)}.")
    n, play = a.get("older"), a.get("play")
    if n and play and play[0] < n <= play[1]:
        out.append(f"Не присылай роли, где возраст начинается с {n} лет и старше ({n}-{n + 10}, от {n + 5}). "
                   f"Роли, которые начинаются раньше {n}, присылай.")
    out += [_pay(a), _days(a, day), a.get("own", "")]
    if a.get("online"):  # without marks too: "own" may name hours of every week
        out.append(f"{_cap(ONLINE)} присылай в любые даты и часы, даже когда я не могу: запреты по датам и времени "
                   "к ней не относятся. Если нужно куда-то приехать, это не онлайн-работа."
                   + (" Наименьшая оплата, названная для отдельных дат, действует и для неё."
                      if any(m[0] == "pay" and d >= day.isoformat() for d, m in a.get("days", {}).items()) else ""))
    return "\n".join(filter(None, out))
