from dataclasses import dataclass
from datetime import datetime


@dataclass
class Session:
    session_id: str
    title: str
    created_at: datetime
    updated_at: datetime


@dataclass
class Branch:
    session_id: str
    branch_id: str
    name: str
    head_turn_id: str | None = None


@dataclass
class Turn:
    """branch_id 是本次读取使用的分支，同一回合可在多个分支中读取。"""

    session_id: str
    branch_id: str
    turn_id: str
    turn_content: str
    created_at: datetime
    parent_turn_id: str | None = None
    memory_id: str | None = None


@dataclass
class MemoryContent:
    """记忆快照的内容。"""
    semantic_memory: str
    episodic_memory: str


@dataclass(frozen=True)
class Memory:
    """同一版本的语义记忆和情景记忆。"""

    memory_id: str
    memory_content: MemoryContent
    created_at: datetime
