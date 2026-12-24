"""SQLite state: profiles, users, the watched chats, per-chat read cursors, dedup keys and verdict counts."""

import sqlite3
import time
from pathlib import Path

# chat.num is what the owner sees in /list and types in /remove: autoincrement,
# so a number is never given to another chat, even after a removal.
# invite: join requests sent and not yet accepted. k is "+<hash>" for an
# invite link, "@<username>" for a public chat (then peer is known).
SCHEMA = """
create table if not exists kv (k text primary key, v text not null);
create table if not exists cursor (peer integer primary key, last_id integer not null);
create table if not exists seen (k text primary key, ts integer not null);
create table if not exists verdict (ts integer not null, verdict text not null);
create table if not exists chat (
    num integer primary key autoincrement,
    peer integer not null unique,
    title text not null,
    added_at integer not null
);
-- People the owner invited (/invite): each gets castings by a profile of
-- their own. num is what /users shows and /kick takes, never given again.
-- until: when their time runs out (null: never); the row and the profile
-- stay after it, for /extend.
create table if not exists member (
    num integer primary key autoincrement,
    uid integer not null unique,
    name text not null,
    added_at integer not null,
    until integer
);
-- Castings sent lately, per person: a later post of the same one isn't
-- sent again (or replaces it, if better). msg_id: the bot's message.
create table if not exists hit (
    uid integer not null,
    msg_id integer not null,
    ts integer not null,
    text text not null,
    primary key (uid, msg_id)
);
-- Posts a person marked "Не по профилю": the filter's mistakes, to look at by
-- hand (the last MISSES of each person: a few rows a day). Nothing reads them back; text:
-- the message as sent (with the "🤔" mark for a maybe), profile: theirs
-- when they tapped.
create table if not exists miss (
    uid integer not null,
    peer integer not null,
    msg_id integer not null,
    ts integer not null,
    text text not null,
    profile text not null,
    primary key (uid, peer, msg_id)
);
create table if not exists invite (
    k text primary key,
    title text not null,
    peer integer,
    sent_at integer not null
);
"""

KEEP = 30 * 86400  # s
MISSES = 500  # per person


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        # A commit per post: WAL without an fsync each time. A power cut may
        # lose the last seconds (a casting is then sent twice), never more.
        self.db.execute("pragma journal_mode = wal")
        self.db.execute("pragma synchronous = normal")
        self.db.executescript(SCHEMA)
        # Verdicts per person (0: the owner); older rows were all his.
        if "uid" not in {r[1] for r in self.db.execute("pragma table_info(verdict)")}:
            self.db.execute("alter table verdict add column uid integer not null default 0")
        if "until" not in {r[1] for r in self.db.execute("pragma table_info(member)")}:
            self.db.execute("alter table member add column until integer")
        # The photos sent apart from a hit's message (space-separated ids).
        if "media" not in {r[1] for r in self.db.execute("pragma table_info(hit)")}:
            self.db.execute("alter table hit add column media text not null default ''")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def _write(self, sql: str, args=()) -> None:
        self.db.execute(sql, args)
        self.db.commit()

    # Settings: the profile, the first-run flag, trouble state

    def get(self, key: str) -> str | None:
        row = self.db.execute("select v from kv where k = ?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        if self.get(key) == value:  # called every poll: no write for nothing
            return
        self._write(
            "insert into kv (k, v) values (?, ?) on conflict (k) do update set v = excluded.v",
            (key, value),
        )

    def delete(self, key: str) -> None:
        if self.get(key) is None:  # called every poll: no write for nothing
            return
        self._write("delete from kv where k = ?", (key,))

    # The watched chats

    def chats(self) -> list[tuple[int, int, str]]:
        """(num, peer, title) of every watched chat, in the order they were added."""
        return self.db.execute("select num, peer, title from chat order by num").fetchall()

    def chat(self, num: int) -> tuple[int, str] | None:
        """(peer, title) of the chat with this number."""
        return self.db.execute("select peer, title from chat where num = ?", (num,)).fetchone()

    def add_chat(self, peer: int, title: str) -> tuple[int, bool]:
        """The chat's number, and whether it was added just now (else it was there)."""
        row = self.db.execute("select num from chat where peer = ?", (peer,)).fetchone()
        if row:
            return row[0], False
        cur = self.db.execute(
            "insert into chat (peer, title, added_at) values (?, ?, ?)", (peer, title, int(time.time()))
        )
        self.db.commit()
        return cur.lastrowid, True

    def rename_chat(self, peer: int, title: str) -> None:
        # Every refresh: a write only when the title really changed.
        row = self.db.execute("select title from chat where peer = ?", (peer,)).fetchone()
        if row and row[0] != title:
            self._write("update chat set title = ? where peer = ?", (title, peer))

    def move_chat(self, old: int, new: int) -> None:
        """A small group became a supergroup: same number, the new peer.

        Message ids start anew in a supergroup, whose history begins at the
        upgrade: it is read from its start, so what was posted before the
        upgrade was noticed isn't lost. If the supergroup is in the list
        already, the old entry just goes."""
        with self.db:
            if self.db.execute("select 1 from chat where peer = ?", (new,)).fetchone():
                self.db.execute("delete from chat where peer = ?", (old,))
            else:
                self.db.execute("update chat set peer = ? where peer = ?", (new, old))
            self.db.execute("delete from cursor where peer = ?", (old,))
            self.db.execute("insert or ignore into cursor (peer, last_id) values (?, 0)", (new,))

    def remove_chat(self, num: int) -> None:
        with self.db:
            row = self.db.execute("select peer from chat where num = ?", (num,)).fetchone()
            if row:
                self.db.execute("delete from chat where num = ?", (num,))
                # Added again later, it starts from new posts.
                self.db.execute("delete from cursor where peer = ?", row)

    # Invited users

    def members(self) -> list[tuple[int, int, str]]:
        """(num, uid, name) of every invited user, in the order they came;
        also those whose time ran out."""
        return self.db.execute("select num, uid, name from member order by num").fetchall()

    def is_member(self, uid: int) -> bool:
        """Invited, and their time hasn't run out."""
        return self.db.execute("select 1 from member where uid = ? and (until is null or until > ?)",
                               (uid, time.time())).fetchone() is not None

    def member_until(self, uid: int) -> int | None:
        """When an invited user's time runs out (or ran out); None: never."""
        row = self.db.execute("select until from member where uid = ?", (uid,)).fetchone()
        return row[0] if row else None

    def set_member_until(self, uid: int, until: int | None) -> None:
        self._write("update member set until = ? where uid = ?", (until, uid))

    def add_member(self, uid: int, name: str, until: int | None = None) -> int:
        # Already there: their time ran out, and they came by a new link.
        self._write(
            "insert into member (uid, name, added_at, until) values (?, ?, ?, ?) "
            "on conflict (uid) do update set name = excluded.name, until = excluded.until",
            (uid, name, int(time.time()), until),
        )
        return self.db.execute("select num from member where uid = ?", (uid,)).fetchone()[0]

    def remove_member(self, num: int) -> tuple[int, str] | None:
        """(uid, name) of the user removed, None if there's no such number."""
        row = self.db.execute("select uid, name from member where num = ?", (num,)).fetchone()
        if row:
            self._write("delete from member where num = ?", (num,))
        return row

    # Join requests waiting for an admin

    def invites(self) -> list[tuple[str, str, int | None, int]]:
        """(key, title, peer, sent_at), oldest first."""
        return self.db.execute("select k, title, peer, sent_at from invite order by sent_at").fetchall()

    def add_invite(self, key: str, title: str, peer: int | None) -> None:
        # Sent again: the week of waiting starts anew.
        self._write(
            "insert into invite (k, title, peer, sent_at) values (?, ?, ?, ?) "
            "on conflict (k) do update set title = excluded.title, peer = excluded.peer, "
            "sent_at = excluded.sent_at",
            (key, title, peer, int(time.time())),
        )

    def remove_invite(self, key: str) -> None:
        self._write("delete from invite where k = ?", (key,))

    # Read cursors

    def last_id(self, peer: int) -> int | None:
        row = self.db.execute("select last_id from cursor where peer = ?", (peer,)).fetchone()
        return row[0] if row else None

    def set_last_id(self, peer: int, last_id: int) -> None:
        self._write(
            "insert into cursor (peer, last_id) values (?, ?) "
            "on conflict (peer) do update set last_id = max(last_id, excluded.last_id)",
            (peer, last_id),
        )

    def forget_cursors(self) -> None:
        """Drop the cursors of chats no longer in the list (a poll that was
        running during /remove may have written one back)."""
        self.db.execute("delete from cursor where peer not in (select peer from chat)")
        self.db.commit()  # even if nothing went: else the transaction stays open

    # Reposts

    def seen(self, key: str) -> bool:
        return self.db.execute("select 1 from seen where k = ?", (key,)).fetchone() is not None

    def mark_seen(self, key: str) -> None:
        self._write("insert or ignore into seen (k, ts) values (?, ?)", (key, int(time.time())))

    # Castings sent lately

    def recent_hits(self, uid: int, since: int, limit: int) -> list[tuple[int, int, str]]:
        """(msg_id, ts, text) of what was sent to uid since then, newest first."""
        return self.db.execute(
            "select msg_id, ts, text from hit where uid = ? and ts >= ? order by ts desc, msg_id desc limit ?",
            (uid, since, limit),
        ).fetchall()

    def add_hit(self, uid: int, msg_id: int, text: str, media: list[int] = ()) -> None:
        """media: the ids of its photos sent as messages of their own."""
        self._write("insert or replace into hit (uid, msg_id, ts, text, media) values (?, ?, ?, ?, ?)",
                    (uid, msg_id, int(time.time()), text, " ".join(map(str, media))))

    def hit_media(self, uid: int, msg_id: int) -> list[int]:
        row = self.db.execute("select media from hit where uid = ? and msg_id = ?", (uid, msg_id)).fetchone()
        return [int(x) for x in row[0].split()] if row else []

    def remove_hit(self, uid: int, msg_id: int) -> None:
        self._write("delete from hit where uid = ? and msg_id = ?", (uid, msg_id))

    def forget(self, uid: int) -> None:
        """What was sent to someone removed, and what they marked."""
        self._write("delete from hit where uid = ?", (uid,))
        self._write("delete from miss where uid = ?", (uid,))

    # Posts marked as misses

    def is_miss(self, uid: int, peer: int, msg_id: int) -> bool:
        return self.db.execute("select 1 from miss where uid = ? and peer = ? and msg_id = ?",
                               (uid, peer, msg_id)).fetchone() is not None

    def add_miss(self, uid: int, peer: int, msg_id: int, text: str, profile: str) -> None:
        self._write("insert or replace into miss (uid, peer, msg_id, ts, text, profile) values (?, ?, ?, ?, ?, ?)",
                    (uid, peer, msg_id, int(time.time()), text, profile))
        self._write("delete from miss where uid = ? and rowid not in "
                    "(select rowid from miss where uid = ? order by ts desc, rowid desc limit ?)", (uid, uid, MISSES))

    def remove_miss(self, uid: int, peer: int, msg_id: int) -> None:
        self._write("delete from miss where uid = ? and peer = ? and msg_id = ?", (uid, peer, msg_id))

    # Verdict counts for /status

    def add_verdict(self, verdict: str, uid: int = 0) -> None:
        """uid: 0 for the owner."""
        self._write("insert into verdict (ts, verdict, uid) values (?, ?, ?)", (int(time.time()), verdict, uid))

    def stats(self, since: int, uid: int = 0) -> dict[str, int]:
        rows = self.db.execute(
            "select verdict, count(*) from verdict where ts >= ? and uid = ? group by verdict", (since, uid)
        ).fetchall()
        return dict(rows)

    def prune(self) -> None:
        old = int(time.time()) - KEEP
        self.db.execute("delete from seen where ts < ?", (old,))
        self.db.execute("delete from verdict where ts < ?", (old,))
        self.db.execute("delete from hit where ts < ?", (old,))
        self.db.commit()
