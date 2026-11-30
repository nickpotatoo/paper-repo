"""用 SQLite 保存会话、分支和共享回合。"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .memory import SQLiteMemoryStore
from .model import Branch, Memory, MemoryContent, Session, Turn


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS turns (
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    parent_turn_id TEXT,
    turn_content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    memory_id TEXT REFERENCES memories(memory_id),
    PRIMARY KEY (session_id, turn_id),
    FOREIGN KEY (session_id, parent_turn_id) REFERENCES turns(session_id, turn_id)
);

CREATE TABLE IF NOT EXISTS branches (
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    branch_id TEXT NOT NULL,
    name TEXT NOT NULL,
    head_turn_id TEXT,
    PRIMARY KEY (session_id, branch_id),
    FOREIGN KEY (session_id, head_turn_id) REFERENCES turns(session_id, turn_id)
);
"""


class SQLiteSessionStore:
    """基于本地 SQLite 文件的 SessionStore。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            SQLiteMemoryStore(db)
            db.executescript(_SCHEMA)
            with db:
                db.execute("BEGIN IMMEDIATE")
                columns = db.execute("PRAGMA table_info(turns)")
                if all(column["name"] != "memory_id" for column in columns):
                    db.execute("ALTER TABLE turns ADD COLUMN memory_id TEXT REFERENCES memories(memory_id)")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _get_branch(db: sqlite3.Connection, session_id: str, branch_id: str) -> sqlite3.Row:
        row = db.execute(
            """
            SELECT b.name, b.head_turn_id, t.memory_id
            FROM branches AS b
            LEFT JOIN turns AS t ON t.session_id = b.session_id AND t.turn_id = b.head_turn_id
            WHERE b.session_id = ? AND b.branch_id = ?
            """,
            (session_id, branch_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"会话 {session_id} 中没有分支 {branch_id}")
        return row

    @staticmethod
    def _history(db: sqlite3.Connection, session_id: str, head_turn_id: str | None) -> list[str]:
        rows = db.execute(
            """
            WITH RECURSIVE history(turn_id, parent_turn_id, depth) AS (
                SELECT turn_id, parent_turn_id, 0
                FROM turns WHERE session_id = :session_id AND turn_id = :head
                UNION ALL
                SELECT turns.turn_id, turns.parent_turn_id, history.depth + 1
                FROM history JOIN turns ON turns.turn_id = history.parent_turn_id
                WHERE turns.session_id = :session_id
            )
            SELECT turn_id FROM history ORDER BY depth DESC
            """,
            {"session_id": session_id, "head": head_turn_id},
        )
        return [row["turn_id"] for row in rows]

    @staticmethod
    def _touch_session(db: sqlite3.Connection, session_id: str, timestamp: str) -> None:
        db.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (timestamp, session_id))

    def create_session(self) -> tuple[str, str]:
        session_id, branch_id = uuid4().hex, uuid4().hex
        with self._transaction(write=True) as db:
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                "INSERT INTO sessions (session_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (session_id, "新对话", now, now),
            )
            db.execute(
                "INSERT INTO branches (session_id, branch_id, name) VALUES (?, ?, ?)",
                (session_id, branch_id, "主分支"),
            )
        return session_id, branch_id

    def list_sessions(self) -> list[Session]:
        with self._transaction() as db:
            rows = db.execute("SELECT * FROM sessions ORDER BY updated_at DESC, session_id")
            return [
                Session(row["session_id"], row["title"], datetime.fromisoformat(row["created_at"]),
                        datetime.fromisoformat(row["updated_at"]))
                for row in rows
            ]

    def list_branches(self, session_id: str) -> list[Branch]:
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)).fetchone() is None:
                raise KeyError(f"会话不存在：{session_id}")
            rows = db.execute(
                "SELECT branch_id, name, head_turn_id FROM branches WHERE session_id = ? ORDER BY branch_id",
                (session_id,),
            )
            return [
                Branch(session_id, row["branch_id"], row["name"], row["head_turn_id"])
                for row in rows
            ]

    def fork_branch(self, session_id: str, branch_id: str, from_turn_id: str | None = None) -> str:
        new_branch_id = uuid4().hex
        with self._transaction(write=True) as db:
            branch = self._get_branch(db, session_id, branch_id)
            source_head = branch["head_turn_id"]
            if from_turn_id is not None and from_turn_id not in self._history(db, session_id, source_head):
                raise KeyError(f"源分支历史中没有回合 {from_turn_id}")
            fork_turn_id = source_head if from_turn_id is None else from_turn_id
            head = None
            if fork_turn_id is not None:
                head = uuid4().hex
                db.execute(
                    """
                    INSERT INTO turns (session_id, turn_id, parent_turn_id, turn_content, created_at, memory_id)
                    SELECT session_id, ?, parent_turn_id, turn_content, created_at, memory_id
                    FROM turns WHERE session_id = ? AND turn_id = ?
                    """,
                    (head, session_id, fork_turn_id),
                )
            db.execute(
                "INSERT INTO branches (session_id, branch_id, name, head_turn_id) VALUES (?, ?, ?, ?)",
                (session_id, new_branch_id, f"分支 {new_branch_id[:8]}", head),
            )
            self._touch_session(db, session_id, datetime.now(timezone.utc).isoformat())
        return new_branch_id

    def load_branch(self, session_id: str, branch_id: str) -> Branch:
        with self._transaction() as db:
            row = self._get_branch(db, session_id, branch_id)
            return Branch(session_id, branch_id, row["name"], row["head_turn_id"])

    def list_turn_ids(self, session_id: str, branch_id: str) -> list[str]:
        with self._transaction() as db:
            branch = self._get_branch(db, session_id, branch_id)
            return self._history(db, session_id, branch["head_turn_id"])

    def load_turn(self, session_id: str, branch_id: str, turn_id: str) -> Turn:
        with self._transaction() as db:
            branch = self._get_branch(db, session_id, branch_id)
            if turn_id not in self._history(db, session_id, branch["head_turn_id"]):
                raise KeyError(f"分支历史中没有回合 {turn_id}")
            row = db.execute(
                """
                SELECT parent_turn_id, turn_content, created_at, memory_id
                FROM turns WHERE session_id = ? AND turn_id = ?
                """,
                (session_id, turn_id),
            ).fetchone()
            return Turn(session_id, branch_id, turn_id, row["turn_content"],
                        datetime.fromisoformat(row["created_at"]), row["parent_turn_id"], row["memory_id"])

    def write_turn(
        self, session_id: str, branch_id: str, turn_content: str, *, memory_content: MemoryContent | None = None,
    ) -> str:
        if not isinstance(turn_content, str):
            raise TypeError("回合内容必须为字符串")
        turn_id = uuid4().hex
        with self._transaction(write=True) as db:
            branch = self._get_branch(db, session_id, branch_id)
            head = branch["head_turn_id"]
            memory_id = branch["memory_id"]
            if memory_content is not None:
                memory_id = SQLiteMemoryStore(db).write_memory(
                    memory_content.semantic_memory, memory_content.episodic_memory,
                )
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                """
                INSERT INTO turns (session_id, turn_id, parent_turn_id, turn_content, created_at, memory_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, turn_id, head, turn_content, now, memory_id),
            )
            db.execute(
                "UPDATE branches SET head_turn_id = ? WHERE session_id = ? AND branch_id = ?",
                (turn_id, session_id, branch_id),
            )
            self._touch_session(db, session_id, now)
        return turn_id

    def load_memory(self, session_id: str, branch_id: str) -> Memory | None:
        with self._transaction() as db:
            memory_id = self._get_branch(db, session_id, branch_id)["memory_id"]
            return SQLiteMemoryStore(db).load_memory(memory_id) if memory_id is not None else None

    def update_memory(self, session_id: str, branch_id: str, turn_id: str, memory_content: MemoryContent) -> str:
        with self._transaction(write=True) as db:
            head = self._get_branch(db, session_id, branch_id)["head_turn_id"]
            if head is None or head != turn_id:
                raise ValueError("只能修改分支末尾回合的记忆")
            memory_id = SQLiteMemoryStore(db).write_memory(
                memory_content.semantic_memory, memory_content.episodic_memory,
            )
            db.execute(
                "UPDATE turns SET memory_id = ? WHERE session_id = ? AND turn_id = ?",
                (memory_id, session_id, turn_id),
            )
            self._touch_session(db, session_id, datetime.now(timezone.utc).isoformat())
        return memory_id

    def delete_branch(self, session_id: str, branch_id: str) -> None:
        with self._transaction(write=True) as db:
            self._get_branch(db, session_id, branch_id)
            count = db.execute("SELECT COUNT(*) FROM branches WHERE session_id = ?", (session_id,)).fetchone()[0]
            if count == 1:
                raise ValueError("不能单独删除会话的最后一个分支")
            db.execute("DELETE FROM branches WHERE session_id = ? AND branch_id = ?", (session_id, branch_id))
            self._touch_session(db, session_id, datetime.now(timezone.utc).isoformat())

    def delete_session(self, session_id: str) -> None:
        with self._transaction(write=True) as db:
            deleted = db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
            if deleted.rowcount == 0:
                raise KeyError(f"会话不存在：{session_id}")
