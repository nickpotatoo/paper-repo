# LLMChat

给论文库加一个对话入口。翻到一篇论文时可以追问细节，也可以让 LLM 梳理全库或某类论文的做法。

# Sessions

用 SQLite 管理对话。一个 Session 是一棵对话树，Branch 是一个可以继续聊的线程，Turn 是一轮完整的问答。初期用三张表。

| 表 | 内容 |
| --- | --- |
| `sessions` | 会话 ID、标题、创建时间和更新时间。 |
| `branches` | 分支 ID、所属会话、名称、当前回合 ID。空分支的当前回合为空。 |
| `turns` | 回合 ID、所属会话、上一轮 ID、`turn_content`（字符串）、创建时间和可空的 `memory_id`。首轮没有上一轮。 |

分支从当前回合沿着上一轮 ID 往前读，就能得到自己的历史。分叉时复制选中的回合并分配新 ID，副本指向原回合的上一轮。分叉点之前的历史由两个分支共享。

## 数据结构

- `Session` 包含 `session_id`、标题、创建时间和更新时间。
- `Branch` 包含 `session_id`、`branch_id`、`name` 和 `head_turn_id`。回合 ID 由 `list_turn_ids()` 单独读取。
- `Turn` 包含 `session_id`、`branch_id`、`turn_id`、`turn_content: str` 和其他元数据。`branch_id` 是本次读取所用的分支 ID。同一回合可以同时出现在多个分支里。

## 对外操作

| 操作 | 返回值 | 行为 |
| --- | --- | --- |
| `create_session()` | `(session_id, branch_id)` | 一起创建会话和默认空分支。 |
| `list_sessions()` | `list[Session]` | 列出已有会话。 |
| `list_branches(session_id)` | `list[Branch]` | 列出会话中的分支。 |
| `fork_branch(session_id, branch_id, from_turn_id=None)` | 新的 `branch_id` | 复制指定回合作为新分支的末尾，默认选最新一轮。源分支为空时创建空分支。 |
| `load_branch(session_id, branch_id)` | `Branch` | 读取分支元数据和当前回合 ID。 |
| `list_turn_ids(session_id, branch_id)` | `list[str]` | 按从旧到新的顺序列出分支的回合 ID。空分支返回空列表。 |
| `load_turn(session_id, branch_id, turn_id)` | `Turn` | 读取该分支历史中的指定回合。 |
| `write_turn(session_id, branch_id, turn_content, *, memory_content=None)` | 新的 `turn_id` | 追加一轮问答。有新记忆时创建快照，否则沿用分支当前的记忆。回合、记忆引用和分支指针在同一事务中写入。 |
| `load_memory(session_id, branch_id)` | `Memory \| None` | 通过分支末尾回合读取下一轮要用的记忆。空分支或末尾回合没有记忆时返回 `None`。 |
| `update_memory(session_id, branch_id, turn_id, memory_content)` | 新的 `memory_id` | 仅当 `turn_id` 仍是该分支的末尾回合时，创建新快照并更新该回合的引用。 |
| `delete_branch(session_id, branch_id)` | `None` | 删除分支。初期保留会话中的回合，避免误删其他分支共享的历史。 |
| `delete_session(session_id)` | `None` | 一并删除会话、分支和回合。 |

返回值表示操作成功时的结果。不存在的会话、分支或回合，以及不符合约定的操作，统一报错。列表操作没有结果时返回空列表。

`memory_content` 使用 `MemoryContent`。

- 创建会话时一定有默认分支。初期建议保留至少一个分支，用户想清空整个会话时直接删除会话。

## Memory

先把记忆留在线程里，用户画像之类的跨对话记忆先放一边。单个线程的上下文大概有五部分：

- C：最近 k 轮对话。
- S：语义记忆，例如对话中确认了哪些概念。
- E：情景记忆，例如这个对话已经做了什么。
- P：固定引用的论文。
- R：检索结果。

S 和 E 由 LLM 随对话更新，用户也可以查看和修改。C、S、E 的长度比较好控制，P 和 R 得按需取，尤其是固定了好几篇论文的时候。

### S+E储存

用一张 SQLite 表 `memories` 存记忆。每行是一份快照，同时保存语义记忆和情景记忆。Memory 模块负责建表、读写和删除。Session 模块负责创建快照的时机、回合引用和清理。

#### 数据结构

| `Memory` 字段 | 含义 |
| --- | --- |
| `memory_id` | 快照的唯一 ID。 |
| `memory_content` | `MemoryContent`，包含语义记忆和情景记忆。 |
| `created_at` | 快照创建时间。 |

| `MemoryContent` 字段 | 含义 |
| --- | --- |
| `semantic_memory` | 语义记忆，字符串。 |
| `episodic_memory` | 情景记忆，字符串。 |

SQLite 中两类记忆仍分别存为两列，允许其中一项或两项为空字符串。模型中通过 `memory.memory_content` 访问这两项。要改其中一项，就用修改后的内容和另一项原有内容写入新快照，由 Session 移动对应引用。

#### 对外操作

| 操作 | 返回值 | 行为 |
| --- | --- | --- |
| `write_memory(semantic_memory, episodic_memory)` | 新的 `memory_id` | 保存两类记忆，创建一份快照。 |
| `load_memory(memory_id)` | `Memory` | 读取指定快照，不存在时报错。 |
| `list_memory_ids()` | `list[str]` | 列出已有快照的 ID，空表返回空列表。 |
| `delete_memory(memory_id)` | `None` | 删除指定快照。快照不存在或仍被引用时报错。 |

#### 与 Session 的边界

- 由 Turn 持有 `memory_id`，表示本轮之后可供下一轮使用的记忆。Branch 通过 `head_turn_id` 找到当前回合及其记忆。空分支没有当前回合，也没有记忆。
- 手动编辑时创建新快照并更新当前末尾回合的引用。分叉时，新分支复制分叉点的回合及其记忆引用。
- SQLite 外键负责拦截仍被引用的记忆删除。删除分支或会话时保留记忆快照。无引用快照由后续的清理功能统一处理。
- 两个模块使用同一个 SQLite 数据库。创建快照、更新引用和清理旧版本需要一起完成时，事务由 Session 统一管理。

### S+E生成

`MemoryGenerator` 在一轮问答完成后，依据本轮 `Turn` 和回答前使用的 `MemoryContent`，调用 LLM 生成供下一轮使用的记忆。首轮没有旧记忆时，传入两项均为空字符串的 `MemoryContent`。

| 操作 | 返回值 | 行为 |
| --- | --- | --- |
| `update_semantic_memory(turn: Turn, memory_content: MemoryContent)` | `MemoryContent` | 更新语义记忆，原样保留情景记忆。 |
| `update_episodic_memory(turn: Turn, memory_content: MemoryContent)` | `MemoryContent` | 更新情景记忆，原样保留语义记忆。 |
| `update_memory(turn: Turn, memory_content: MemoryContent)` | `MemoryContent` | 根据同一轮问答和同一份旧记忆，更新语义记忆与情景记忆。 |

语义记忆整理本轮确认的概念、关系和结论，区分已确认和待核实的内容，其为增量更新，同时也要消除矛盾与失效事实。情景记忆记录对话主题、讨论了什么、做到了哪一步，还有哪些问题没解决。旧记忆中仍有用的信息应保留，重复内容合并。当前回合没有值得补充的内容时，沿用对应的旧记忆。

三个操作都返回完整的新 `MemoryContent`，输入的记忆对象保持原值。模型输出缺字段、字段类型错误或响应被截断时，整次生成报错。调用方决定是否重试，或省略 `memory_content` 保存本轮，让 Session 沿用旧记忆。生成器只产出内容，Session 通过 `write_turn()` 按事务保存快照并关联本轮回合。

## 检索

已有的 PDF 提取、论文总结和语义检索可以接着用。聊某篇论文时就限定在那篇论文里查。想找一类论文的共同做法时，再扩大到选定分类或全库。

检索可以直接用用户的问题，也可以让 LLM 改写一下。至于取片段还是取更多原文，暂时倾向让模型按问题决定。

有以下几种可能
引用：使用引用/不使用引用
检索：无需检索/复用检索/复用检索+额外检索/额外检索

## 回答

固定论文和检索结果先给元数据和大致内容，有细节要核对时再让 LLM 按需读取。跨论文的梳理可以考虑先分篇看，再做一次汇总。

上下文压缩先不做。对话太长了就开个新线程。

## 前端

- 论文卡片上放一个入口，点开就用这篇论文开始对话。对话框上方显示固定引用的论文，可以增减。
- 论文库界面放一个通用对话入口，用来问全库或某个分类。
- 阅读时可以框选一段文字，带着这段引用发起对话。
- 对话中可以查看和修改当前线程的记忆。上下文容量可以顺手显示一下。
