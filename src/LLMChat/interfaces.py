"""会话持久化与记忆管理接口。"""

from typing import Protocol

from .model import Branch, Memory, MemoryContent, Session, Turn


class SessionStore(Protocol):
    """目标不存在或操作无效时抛出异常。列表操作无结果时返回空列表。"""

    def create_session(self) -> tuple[str, str]:
        """创建会话及默认空分支，返回 (session_id, branch_id)。"""
        ...

    def list_sessions(self) -> list[Session]:
        """列出已有会话。"""
        ...

    def list_branches(self, session_id: str) -> list[Branch]:
        """列出指定会话中的分支。"""
        ...

    def fork_branch(self, session_id: str, branch_id: str, from_turn_id: str | None = None) -> str:
        """复制分叉点的回合作为新分支末尾，默认选最新一轮，返回新分支 ID。"""
        ...

    def load_branch(self, session_id: str, branch_id: str) -> Branch:
        """读取分支元数据和当前回合 ID。"""
        ...

    def list_turn_ids(self, session_id: str, branch_id: str) -> list[str]:
        """按从旧到新的顺序列出分支的回合 ID。空分支返回空列表。"""
        ...

    def load_turn(self, session_id: str, branch_id: str, turn_id: str) -> Turn:
        """读取指定分支历史中的一个回合。"""
        ...

    def write_turn(
        self, session_id: str, branch_id: str, turn_content: str, *, memory_content: MemoryContent | None = None,
    ) -> str:
        """原子写入回合和分支指针。没有新记忆内容时沿用当前记忆。"""
        ...

    def load_memory(self, session_id: str, branch_id: str) -> Memory | None:
        """读取末尾回合的记忆。空分支或末尾回合没有记忆时返回 None。"""
        ...

    def update_memory(self, session_id: str, branch_id: str, turn_id: str, memory_content: MemoryContent) -> str:
        """为指定分支的末尾回合创建新记忆并返回其 ID。"""
        ...

    def delete_branch(self, session_id: str, branch_id: str) -> None:
        """删除分支并保留会话中的回合，最后一个分支不可单独删除。"""
        ...

    def delete_session(self, session_id: str) -> None:
        """删除会话及其分支和回合。"""
        ...


class MemoryStore(Protocol):
    """管理记忆快照，引用与跨表事务由 Session 管理。"""

    def write_memory(self, semantic_memory: str, episodic_memory: str) -> str:
        """创建快照并返回新 ID。两种内容都允许为空字符串。"""
        ...

    def load_memory(self, memory_id: str) -> Memory:
        """读取指定快照。快照不存在时报错。"""
        ...

    def list_memory_ids(self) -> list[str]:
        """列出快照 ID。空表返回空列表。"""
        ...

    def delete_memory(self, memory_id: str) -> None:
        """删除指定快照。快照不存在或仍被引用时报错。"""
        ...


class MemoryGenerator(Protocol):
    """根据本轮对话和旧记忆生成供下一轮使用的记忆内容。"""

    def update_semantic_memory(self, turn: Turn, memory_content: MemoryContent) -> MemoryContent:
        """更新语义记忆，保留情景记忆。"""
        ...

    def update_episodic_memory(self, turn: Turn, memory_content: MemoryContent) -> MemoryContent:
        """更新情景记忆，保留语义记忆。"""
        ...

    def update_memory(self, turn: Turn, memory_content: MemoryContent) -> MemoryContent:
        """根据同一轮对话和旧记忆，同时更新两类记忆。"""
        ...
