"""SQLite 记忆快照存储。"""

import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from .model import Memory, MemoryContent


_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY NOT NULL,
    semantic_memory TEXT NOT NULL,
    episodic_memory TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""


class SQLiteMemoryStore:
    """使用调用方提供的连接，由调用方负责事务和连接生命周期。"""

    def __init__(self, db: sqlite3.Connection):
        self._db = db
        db.execute("PRAGMA foreign_keys = ON")
        if not db.execute("PRAGMA foreign_keys").fetchone()[0]:
            raise ValueError("请在开启事务前启用 SQLite 外键检查")
        db.execute(_SCHEMA)

    def write_memory(self, semantic_memory: str, episodic_memory: str) -> str:
        if not isinstance(semantic_memory, str) or not isinstance(episodic_memory, str):
            raise TypeError("语义记忆和情景记忆必须是字符串")
        memory_id = uuid4().hex
        self._db.execute(
            "INSERT INTO memories (memory_id, semantic_memory, episodic_memory, created_at) VALUES (?, ?, ?, ?)",
            (memory_id, semantic_memory, episodic_memory, datetime.now(timezone.utc).isoformat()),
        )
        return memory_id

    def load_memory(self, memory_id: str) -> Memory:
        row = self._db.execute(
            "SELECT semantic_memory, episodic_memory, created_at FROM memories WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"记忆快照不存在：{memory_id}")
        semantic_memory, episodic_memory, created_at = row
        return Memory(
            memory_id=memory_id,
            memory_content=MemoryContent(semantic_memory=semantic_memory, episodic_memory=episodic_memory),
            created_at=datetime.fromisoformat(created_at),
        )

    def list_memory_ids(self) -> list[str]:
        rows = self._db.execute("SELECT memory_id FROM memories ORDER BY created_at, memory_id")
        return [memory_id for (memory_id,) in rows]

    def delete_memory(self, memory_id: str) -> None:
        deleted = self._db.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
        if deleted.rowcount == 0:
            raise KeyError(f"记忆快照不存在：{memory_id}")
