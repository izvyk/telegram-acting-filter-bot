"""SQLite state: the profile, per-channel read cursors, dedup keys and verdict counts."""

import sqlite3
import time
from pathlib import Path

SCHEMA = """
create table if not exists kv (k text primary key, v text not null);
create table if not exists cursor (peer integer primary key, last_id integer not null);
create table if not exists seen (k text primary key, ts integer not null);
create table if not exists verdict (ts integer not null, verdict text not null);
"""

KEEP = 30 * 86400  # s


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        # A commit per post: WAL without an fsync each time. A power cut may
        # lose the last seconds (a casting is then sent twice), never more.
        self.db.execute("pragma journal_mode = wal")
        self.db.execute("pragma synchronous = normal")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def _write(self, sql: str, args=()) -> None:
        self.db.execute(sql, args)
        self.db.commit()

    # Settings: the profile, the folder, the first-run flag, trouble state

    def get(self, key: str) -> str | None:
        row = self.db.execute("select v from kv where k = ?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        if self.get(key) == value:  # the folder title, every 10 minutes
            return
        self._write(
            "insert into kv (k, v) values (?, ?) on conflict (k) do update set v = excluded.v",
            (key, value),
        )

    def delete(self, key: str) -> None:
        if self.get(key) is None:  # called every poll: no write for nothing
            return
        self._write("delete from kv where k = ?", (key,))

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

    def forget_channels(self, keep: set[int]) -> None:
        """Drop the cursors of channels that are no longer in the folder."""
        for (peer,) in self.db.execute("select peer from cursor").fetchall():
            if peer not in keep:
                self.db.execute("delete from cursor where peer = ?", (peer,))
        self.db.commit()

    # Reposts

    def seen(self, key: str) -> bool:
        return self.db.execute("select 1 from seen where k = ?", (key,)).fetchone() is not None

    def mark_seen(self, key: str) -> None:
        self._write("insert or ignore into seen (k, ts) values (?, ?)", (key, int(time.time())))

    # Verdict counts for /status

    def add_verdict(self, verdict: str) -> None:
        self._write("insert into verdict (ts, verdict) values (?, ?)", (int(time.time()), verdict))

    def stats(self, since: int) -> dict[str, int]:
        rows = self.db.execute(
            "select verdict, count(*) from verdict where ts >= ? group by verdict", (since,)
        ).fetchall()
        return dict(rows)

    def prune(self) -> None:
        old = int(time.time()) - KEEP
        self.db.execute("delete from seen where ts < ?", (old,))
        self.db.execute("delete from verdict where ts < ?", (old,))
        self.db.commit()
