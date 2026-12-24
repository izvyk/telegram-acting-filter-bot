"""The second part of the profile, for applications only: what may be stored,
and the text the application bot writes from.

Kept apart from the answers the filter reads (profile.py): a phone number or
a date of birth never gets to it. The other way round is fine: height, sizes
and looks are asked once, there, and go into applications too."""

import datetime as dt
import re

from . import profile

TAX = {"self": "самозанятость", "ip": "ИП", "both": "ИП и самозанятость", "no": "нет ни самозанятости, ни ИП"}
FIRST = ("mine", "agent")  # whose number goes into an application

# The photos and videos to attach: id -> how the model and the person are told.
FILES = {
    "video": "видеовизитка",
    "profile": "фото в профиль",
    "front": "фото анфас",
    "photo": "другие фото",
}
MAX_FILES = 10  # per kind: one Telegram album


def _birth(v):
    day = dt.date.fromisoformat(v)
    if day.isoformat() != v or not dt.date(1920, 1, 1) <= day <= dt.date.today():
        raise ValueError
    return v


def _match(pattern: str, limit: int):
    def check(v):
        v = profile._line(limit)(v)
        if v and not re.fullmatch(pattern, v):
            raise ValueError
        return v
    return check


_MAIL = _match(r"[^\s@]+@[^\s@]+\.\w+", 100)
_LINK = _match(r"https?://\S+", 500)

FIELDS = {
    "name": profile._line(100),
    "birth": _birth,
    "citizen": profile._line(60),
    "tax": profile._option(TAX),
    "weight": profile._int(20, 250),
    "shoe": _match(r"(?:2[5-9]|3\d|4\d|50)(?:,5)?", 4),
    "edu": profile._text(1000),
    "theatre": profile._text(3000),
    "film": profile._text(3000),
    "skills": profile._text(1500),
    "phone": _match(r"\+?[\d\s()-]{7,25}", 25),
    "agent": profile._line(100),
    "first": profile._option(FIRST),
    "mail": _MAIL,
    "mail2": _MAIL,
    "tg": profile._line(100),
    "inst": profile._line(200),
    "vk": profile._line(200),
    "kinolift": profile._line(200),
    "sites": profile._text(1000),
    "video": _LINK,
    "video2": _LINK,
    "photo": _LINK,
    "photo2": _LINK,
}
OTHER = profile._text(8000)  # the form sent with /anketa, kept as it was


def patch(form: dict, change) -> tuple[dict, list[str]]:
    """The form with a change to it ({key: value}, None clears), and the keys
    refused. Not the values: they are personal and the names go to the log."""
    if not isinstance(change, dict):
        return form, ["form"]
    new, bad = dict(form), []
    for key, value in change.items():
        try:
            value = None if value is None else FIELDS[key](value)
        except (ValueError, TypeError, KeyError):
            bad.append(f"form.{str(key)[:40]}")
            continue
        if value in (None, ""):
            new.pop(key, None)
        else:
            new[key] = value
    return new, bad


def _age(birth: dt.date, day: dt.date) -> int:
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def render(form: dict, a: dict, other: str, day: dt.date) -> str:
    """What the application bot knows about someone: the form, the looks from
    the profile's answers (a), and the text sent with /anketa. Facts only, no
    wishes: what not to be sent is the filter's business."""
    rows = [("ФИО", form.get("name"))]
    if form.get("birth"):
        birth = dt.date.fromisoformat(form["birth"])
        age = _age(birth, day)
        rows.append(("Дата рождения", f"{birth:%d.%m.%Y} ({age} {profile.years(age)})"))
    elif a.get("age"):
        rows.append(("Возраст", f"{a['age']} {profile.years(a['age'])}"))
    sex = a.get("sex")
    rows += [
        ("Пол", {"m": "мужской", "f": "женский"}.get(sex)),
        ("Игровой возраст", a.get("play") and "{}-{}".format(*a["play"])),
        ("Гражданство", form.get("citizen")),
        ("Самозанятость или ИП", TAX.get(form.get("tax"))),
        ("Город", a.get("city")),
        ("Рост", a.get("height") and f"{a['height']} см"),
        ("Вес", form.get("weight") and f"{form['weight']} кг"),
        ("Размер одежды", a.get("size")),
        ("Размер обуви", form.get("shoe")),
        ("Параметры (грудь, талия, бёдра)", a.get("girth") and "{}/{}/{}".format(*a["girth"])),
        ("Волосы", "голова бритая или лысая" if a.get("len") == "bald" else profile.hair_text(a)),
        ("Глаза", profile.EYES.get(a.get("eyes"))),
        ("Телосложение", ", ".join(filter(None, [profile.BODY.get(a.get("body")),
                                                 "muscle" in a.get("feat", []) and "подкачанное"]))),
        ("Типаж", profile.TYPE.get(a.get("type"))),
        ("Борода и усы", profile.BEARD.get(a.get("beard")) if sex == "m" else None),
        ("Особенности", ", ".join(profile.features(a))),
        ("Языки", a.get("langs") and "русский, " + a["langs"]),
        ("Образование", form.get("edu")),
        ("Опыт в театре", form.get("theatre")),
        ("Опыт в кино", form.get("film")),
        ("Навыки", form.get("skills")),
        ("Мой телефон", form.get("phone")),
        ("Агент", form.get("agent")),
        ("Почта", form.get("mail")),
        ("Вторая почта", form.get("mail2")),
        ("Telegram", form.get("tg")),
        ("Instagram", form.get("inst")),
        ("ВКонтакте", form.get("vk")),
        ("Кинолифт", form.get("kinolift")),
        ("Другие профессиональные платформы", form.get("sites")),
        ("Видеовизитка", form.get("video")),
        ("Видеовизитка, вторая ссылка", form.get("video2")),
        ("Фотовизитка", form.get("photo")),
        ("Фотовизитка, вторая ссылка", form.get("photo2")),
    ]
    text = "\n".join(f"{name}:{chr(10) if chr(10) in str(value) else ' '}{value}" for name, value in rows if value)
    if other and form:
        return f"{text}\n\nДругое, своими словами:\n{other}"
    return other or text


def rules(form: dict, files: dict, other: bool) -> str:
    """How to choose between the answers, for the model: apart from the form,
    where nothing is an instruction. Only what this form gives a choice in."""
    out = []
    if form.get("agent") and form.get("phone"):
        out.append(
            "На «контакт» и «телефон» пиши номер агента. Телефон самого актёра - только если пост просит личный номер."
            if form.get("first") == "agent" else
            "На «контакт» и «телефон» пиши телефон самого актёра. Агента - только если пост просит контакт агента.")
    elif form.get("agent"):
        out.append("Контакт агента пиши, только если пост просит его или телефон.")
    if form.get("mail") and form.get("mail2"):
        out.append("Почта: одна, первая. Вторая - только если пост просит почту именно на том сервисе "
                   "(Яндекс, Google), на котором она.")
    for kind, name in (("video", "Видеовизитка"), ("photo", "Фотовизитка")):
        if form.get(kind) and form.get(f"{kind}2"):
            out.append(f"{name}: одна ссылка, первая. Вторая - только если пост просит именно тот сервис "
                       "(Яндекс Диск, Google Диск), на который она ведёт.")
    if form.get("skills"):
        out.append("Навыки: только те, о которых спрашивает пост. Если он просит навыки вообще, "
                   "без уточнения, - все. Навыка, о котором спросили, в анкете нет - \"unknown\".")
    if form.get("kinolift") or form.get("sites"):
        out.append("Кинолифт и другие профессиональные платформы: только если пост просит анкету или "
                   "профиль на таких платформах, портфолио или ссылку на них. В соцсети они не входят.")
    if form and other:
        out.append("Если «Другое, своими словами» в анкете расходится с тем, что выше него, верно то, что выше.")
    if form.get("birth"):
        out.append("На «возраст» - число лет, дату рождения - только если пост просит её.")
    if have := {k: v for k, v in FILES.items() if files.get(k)}:
        out.append(
            "Файлы актёра, которые бот приложит к заявке сам: "
            + "; ".join(f'"{k}" - {v}' for k, v in have.items())
            + ". Добавь в JSON ещё одно поле, \"files\": список тех из них (по названию в кавычках), которые пост "
            "просит прислать; не просит - пустой список. Просит фото без уточнения - все фото из списка. Пункт, "
            "на который отвечает такой файл, - \"ok\", в answer ссылка из анкеты, если она есть, иначе "
            "«прилагаю», label true. Если просят файл, которого в списке нет, - как обычно.")
    return "\n".join(f"- {r}" for r in out)
