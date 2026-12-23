"""Chats, notes and the activity list, in one SQLite file on this PC."""

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import BaseModel

MAX_TURNS = 30
MAX_STEPS = 500
MAX_NOTE = 4096
_SCHEMA = """
CREATE TABLE IF NOT EXISTS facts(
    id INTEGER PRIMARY KEY, body TEXT UNIQUE NOT NULL, created TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(
    body, content='facts', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS fact_add AFTER INSERT ON facts BEGIN
    INSERT INTO terms(rowid, body) VALUES (new.id, new.body); END;
CREATE TRIGGER IF NOT EXISTS fact_del AFTER DELETE ON facts BEGIN
    INSERT INTO terms(terms, rowid, body) VALUES ('delete', old.id, old.body); END;
CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS conversation(
    id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS conversation_chat ON conversation(chat_id, id);
CREATE TABLE IF NOT EXISTS place(name TEXT PRIMARY KEY, value TEXT NOT NULL);
-- Otherwise the search index keeps the words of a removed note.
INSERT INTO terms(terms, rank) VALUES ('secure-delete', 1);
INSERT OR IGNORE INTO chats(id) SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM chats);
"""


class ChatTurn(BaseModel):
    """One request and its answer, as the pages show it."""

    id: str
    at: str
    goal: str
    text: str
    via: str
    error: bool = False
    # Answered while the AI on this PC was chosen, so an online one must not get it.
    local: bool = True


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _grams(text: str) -> set[str]:
    padded = f" {text.lower()} "
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


class Store:
    """May be used from any thread."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = Lock()
        for pragma in ("journal_mode=WAL", "busy_timeout=5000", "secure_delete=ON"):
            self._db.execute(f"PRAGMA {pragma}")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _wipe(self) -> None:
        """Drop what was just removed from the log that SQLite keeps beside the file."""
        with self._lock:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    def _rows(self, query: str, *values: object) -> list[tuple[Any, ...]]:
        with self._lock:
            return self._db.execute(query, values).fetchall()

    # Notes

    def save_note(self, text: str) -> int:
        body = text.strip()
        if not body or len(body.encode()) > MAX_NOTE:
            raise ValueError("Keep a memory under 4 KB")
        with self._change() as db:
            db.execute(
                "INSERT OR IGNORE INTO facts(body, created) VALUES (?, ?)", (body, timestamp())
            )
            return int(db.execute("SELECT id FROM facts WHERE body = ?", (body,)).fetchone()[0])

    def remove_note(self, note: int) -> bool:
        with self._change() as db:
            removed = db.execute("DELETE FROM facts WHERE id = ?", (note,)).rowcount == 1
        self._wipe()
        return removed

    def find_notes(self, query: str = "", limit: int = 12) -> list[dict[str, Any]]:
        """Return the best matches first, or the newest notes for an empty query."""
        if not query.strip():
            rows = self._rows("SELECT id, body, created FROM facts ORDER BY id DESC LIMIT 100")
            return [{"id": i, "body": body, "at": at, "score": 0.0} for i, body, at in rows]
        # Split as the index does, which stores "e-mail" as two words.
        words = re.findall(r"[^\W_]+", query)[:20]
        expression = " OR ".join(f'"{word}"*' for word in words)
        matching: set[int] = set()
        if expression:
            rows = self._rows("SELECT rowid FROM terms WHERE terms MATCH ?", expression)
            matching = {row[0] for row in rows}
        wanted = _grams(query)
        found = []
        for i, body, at in self._rows("SELECT id, body, created FROM facts ORDER BY id DESC"):
            overlap = len(wanted & _grams(body)) / len(wanted)
            score = 0.47 * overlap + 0.35 * (i in matching)
            if score > 0.18:
                found.append({"id": i, "body": body, "at": at, "score": score})
        return sorted(found, key=lambda note: -note["score"])[:limit]

    # Chats

    @staticmethod
    def _active(db: sqlite3.Connection) -> int:
        """Call this in the transaction that uses the answer, as another thread may switch."""
        chosen = "SELECT id FROM chats, place WHERE name = 'chat' AND id = CAST(value AS INTEGER)"
        row = db.execute(chosen).fetchone() or db.execute("SELECT max(id) FROM chats").fetchone()
        return int(row[0])

    def chat_index(self) -> dict[str, Any]:
        with self._change() as db:
            active = self._active(db)
            rows = db.execute(
                "SELECT id, (SELECT substr(json_extract(payload, '$.goal'), 1, 90)"
                " FROM conversation WHERE chat_id = chats.id ORDER BY conversation.id LIMIT 1)"
                " FROM chats ORDER BY id DESC"
            ).fetchall()
        return {
            "active": active,
            "chats": [
                {"id": i, "filled": title is not None, "title": title or "Current chat"}
                for i, title in rows
                if i == active or title is not None
            ],
        }

    def new_chat(self) -> None:
        with self._change() as db:
            target = db.execute("INSERT INTO chats DEFAULT VALUES").lastrowid
            self._choose(db, target or 0)

    def switch_chat(self, chat: int) -> None:
        with self._change() as db:
            if not db.execute("SELECT 1 FROM chats WHERE id = ?", (chat,)).fetchone():
                raise ValueError("That chat no longer exists.")
            self._choose(db, chat)

    @staticmethod
    def _choose(db: sqlite3.Connection, chat: int) -> None:
        db.execute("INSERT OR REPLACE INTO place(name, value) VALUES ('chat', ?)", (str(chat),))
        db.execute(
            "DELETE FROM chats WHERE id <> ? AND id NOT IN (SELECT chat_id FROM conversation)",
            (chat,),
        )

    def clear_chat(self) -> None:
        with self._change() as db:
            db.execute("DELETE FROM conversation WHERE chat_id = ?", (self._active(db),))
        self._wipe()

    def save_turn(self, turn: ChatTurn) -> None:
        with self._change() as db:
            active = self._active(db)
            db.execute(
                "INSERT INTO conversation(chat_id, payload) VALUES (?, ?)",
                (active, turn.model_dump_json()),
            )
            db.execute(
                "DELETE FROM conversation WHERE chat_id = ? AND id NOT IN (SELECT id FROM"
                " conversation WHERE chat_id = ? ORDER BY id DESC LIMIT ?)",
                (active, active, MAX_TURNS),
            )

    def conversation(self) -> list[ChatTurn]:
        with self._change() as db:
            rows = db.execute(
                "SELECT payload FROM conversation WHERE chat_id = ? ORDER BY id",
                (self._active(db),),
            ).fetchall()
        return [ChatTurn.model_validate_json(row[0]) for row in rows]

    # Activity

    def log_step(self, step: dict[str, Any]) -> None:
        with self._change() as db:
            db.execute("INSERT INTO journal(payload) VALUES (?)", (json.dumps(step),))
            db.execute(
                "DELETE FROM journal WHERE id <= (SELECT max(id) - ? FROM journal)", (MAX_STEPS,)
            )

    def steps(self, limit: int = 120) -> list[dict[str, Any]]:
        """Return the newest first."""
        rows = self._rows("SELECT payload FROM journal ORDER BY id DESC LIMIT ?", limit)
        return [json.loads(row[0]) for row in rows]

    def clear_steps(self) -> None:
        with self._change() as db:
            db.execute("DELETE FROM journal")
        self._wipe()

    # Where the command bar was left

    def place(self) -> dict[str, Any]:
        rows = self._rows("SELECT value FROM place WHERE name = 'widget'")
        return dict(json.loads(rows[0][0])) if rows else {}

    def save_place(self, place: dict[str, Any]) -> None:
        with self._change() as db:
            db.execute(
                "INSERT OR REPLACE INTO place(name, value) VALUES ('widget', ?)",
                (json.dumps(place),),
            )
