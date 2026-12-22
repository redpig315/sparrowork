"""SQLite 会话存储：单用户本地，会话/消息/计划/文档索引。"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..config import DB_PATH


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    # WAL：写不阻塞读，显著缓解长会话高频 run_events 写入与并发流的锁冲突
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
    except sqlite3.DatabaseError:
        pass
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT DEFAULT '',
            goal TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            profile_id TEXT DEFAULT 'local',
            workspace TEXT DEFAULT '',
            meta TEXT DEFAULT '{}',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            task_id TEXT DEFAULT '',
            title TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime')),
            mode TEXT DEFAULT 'small',
            reasoning TEXT DEFAULT 'off',
            meta TEXT DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            tool_calls TEXT,
            reasoning TEXT,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            type TEXT NOT NULL,
            ir_path TEXT NOT NULL,
            total_tokens INTEGER DEFAULT 0,
            name TEXT DEFAULT '',
            task_id TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS plans (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            task_id TEXT DEFAULT '',
            goal TEXT DEFAULT '',
            content TEXT NOT NULL,
            plan_json TEXT DEFAULT '{}',
            status TEXT DEFAULT 'awaiting_approval',
            decision TEXT DEFAULT '',
            feedback TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS plan_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id TEXT NOT NULL,
            version_no INTEGER NOT NULL,
            goal TEXT DEFAULT '',
            content TEXT DEFAULT '',
            plan_json TEXT DEFAULT '{}',
            decision TEXT DEFAULT '',
            feedback TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(plan_id) REFERENCES plans(id)
        );
        CREATE TABLE IF NOT EXISTS plan_step_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id TEXT NOT NULL,
            step_index INTEGER NOT NULL,
            step_title TEXT DEFAULT '',
            event TEXT NOT NULL,
            summary TEXT DEFAULT '',
            ok INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(plan_id) REFERENCES plans(id)
        );
        CREATE TABLE IF NOT EXISTS usage_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            task_id TEXT DEFAULT '',
            role TEXT DEFAULT 'chat',
            model_id TEXT DEFAULT '',
            prompt_tokens INTEGER DEFAULT 0,
            completion_tokens INTEGER DEFAULT 0,
            total_tokens INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS run_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            session_id TEXT DEFAULT '',
            task_id TEXT DEFAULT '',
            event TEXT NOT NULL,
            payload TEXT DEFAULT '{}',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS spills (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            tool_name TEXT DEFAULT '',
            call_id TEXT DEFAULT '',
            path TEXT NOT NULL,
            chars INTEGER DEFAULT 0,
            preview TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS task_memories (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            content TEXT NOT NULL,
            source TEXT DEFAULT 'auto',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id);
        CREATE INDEX IF NOT EXISTS idx_ledger_session ON usage_ledger(session_id);
        CREATE INDEX IF NOT EXISTS idx_mem_task ON task_memories(task_id);
        CREATE INDEX IF NOT EXISTS idx_events_run ON run_events(run_id, id);
        CREATE INDEX IF NOT EXISTS idx_plan_versions_plan ON plan_versions(plan_id, version_no);
        CREATE INDEX IF NOT EXISTS idx_plan_step_events_plan ON plan_step_events(plan_id, step_index);
        CREATE INDEX IF NOT EXISTS idx_spills_run ON spills(run_id, id);
        CREATE TABLE IF NOT EXISTS step_states (
            doc_id TEXT NOT NULL,
            question TEXT NOT NULL,
            state TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY(doc_id, question)
        );
        """)
        # 轻量迁移：旧库补 usage_ledger.role 列
        lcols = {r["name"] for r in conn.execute("PRAGMA table_info(usage_ledger)").fetchall()}
        if "role" not in lcols:
            conn.execute("ALTER TABLE usage_ledger ADD COLUMN role TEXT DEFAULT 'chat'")
        # 轻量迁移：旧库 plans 表补齐列（避免用户已有库升级后报错）
        pcols = {r["name"] for r in conn.execute("PRAGMA table_info(plans)").fetchall()}
        for col, decl in (
            ("task_id", "TEXT DEFAULT ''"), ("goal", "TEXT DEFAULT ''"),
            ("plan_json", "TEXT DEFAULT '{}'"), ("decision", "TEXT DEFAULT ''"),
            ("feedback", "TEXT DEFAULT ''"),
            ("updated_at", "TEXT DEFAULT (datetime('now','localtime'))"),
        ):
            if col not in pcols:
                conn.execute(f"ALTER TABLE plans ADD COLUMN {col} {decl}")
        # 轻量迁移：旧库补 documents.name / documents.task_id 列
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "name" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN name TEXT DEFAULT ''")
            for row in conn.execute("SELECT id, source FROM documents").fetchall():
                conn.execute("UPDATE documents SET name=? WHERE id=?", (Path(row["source"]).name, row["id"]))
        if "task_id" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN task_id TEXT DEFAULT ''")
        # 轻量迁移：旧库补 sessions.task_id 列，并把无归属会话收拢到默认任务
        sess_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "task_id" not in sess_cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN task_id TEXT DEFAULT ''")
            if not conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
                conn.execute(
                    "INSERT INTO tasks(id,title,goal,status) VALUES(?,?,?,?)",
                    ("task_default", "默认任务", "从旧版本迁移的会话", "active"),
                )
            conn.execute("UPDATE sessions SET task_id=? WHERE task_id='' OR task_id IS NULL", ("task_default",))
        # 无任何任务时（全新库）建一个默认任务，保证界面始终有可切换的任务
        if not conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
            conn.execute(
                "INSERT INTO tasks(id,title,goal,status) VALUES(?,?,?,?)",
                ("task_default", "默认任务", "我的第一个任务，可直接改名或新建任务", "active"),
            )


# ---------- 任务 ----------
def create_task(task_id: str, title: str = "", goal: str = "", profile_id: str = "local",
                workspace: str = "", meta: dict | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO tasks(id,title,goal,profile_id,workspace,meta) VALUES(?,?,?,?,?,?)",
            (task_id, title, goal, profile_id, workspace or "",
             json.dumps(meta or {}, ensure_ascii=False)),
        )


def _parse_task(row: dict) -> dict:
    """meta JSON 解析为对象，便于前端直接读取 requirement / plan。"""
    try:
        row["meta"] = json.loads(row.get("meta") or "{}")
    except (json.JSONDecodeError, TypeError):
        row["meta"] = {}
    return row


def list_tasks() -> list[dict]:
    """列出任务并附带每个任务的会话数 / 最近更新时间。"""
    with connect() as conn:
        rows = conn.execute("""
            SELECT t.*,
                   COUNT(s.id) AS session_count,
                   MAX(s.updated_at) AS last_session_at
            FROM tasks t LEFT JOIN sessions s ON s.task_id = t.id
            GROUP BY t.id
            ORDER BY t.updated_at DESC
        """).fetchall()
    return [_parse_task(dict(r)) for r in rows]


def get_task(task_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    return _parse_task(dict(row)) if row else None


def update_task(task_id: str, **fields) -> None:
    allowed = {"title", "goal", "status", "profile_id", "workspace", "meta"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    # meta 列存 JSON 文本，dict 必须先序列化再绑定（否则 sqlite3 报 ProgrammingError）
    if isinstance(fields.get("meta"), (dict, list)):
        fields["meta"] = json.dumps(fields["meta"], ensure_ascii=False)
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET {sets}, updated_at=datetime('now','localtime') WHERE id=?",
                     (*fields.values(), task_id))


def delete_task(task_id: str) -> list[str]:
    """删除任务及其下所有会话与消息（级联），并清理计划、记忆、运行事件、文档与归档。

    返回被删除的文档 ID，供调用方清理内存中的 IR 缓存。
    """
    with connect() as conn:
        sids = [r["id"] for r in conn.execute("SELECT id FROM sessions WHERE task_id=?", (task_id,)).fetchall()]
        for sid in sids:
            conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
            conn.execute("DELETE FROM plans WHERE session_id=?", (sid,))
        run_ids = _collect_run_ids(conn, sids)
        _purge_run_rows(conn, run_ids)
        conn.execute("DELETE FROM sessions WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        conn.execute("DELETE FROM task_memories WHERE task_id=?", (task_id,))
        # 文档以任务为维度存放：任务删除后这些文档不再可达，行与磁盘文件一并清理
        docs = conn.execute("SELECT id, source, ir_path FROM documents WHERE task_id=?", (task_id,)).fetchall()
        conn.execute("DELETE FROM documents WHERE task_id=?", (task_id,))
    _purge_run_dirs(run_ids)
    _purge_doc_files([(r["source"], r["ir_path"]) for r in docs])
    return [r["id"] for r in docs]


# ---------- 运行事件 / 大输出归档 ----------
def add_run_event(run_id: str, session_id: str, task_id: str,
                 event: str, payload: dict) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO run_events(run_id,session_id,task_id,event,payload) VALUES(?,?,?,?,?)",
            (run_id, session_id, task_id, event, json.dumps(payload, ensure_ascii=False, default=str)),
        )
        return int(cur.lastrowid)


def list_run_events(run_id: str, after_id: int = 0, limit: int = 200) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM run_events WHERE run_id=? AND id>? ORDER BY id LIMIT ?",
            (run_id, max(0, int(after_id)), max(1, min(1000, int(limit)))),
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.get("payload") or "{}")
        except (json.JSONDecodeError, TypeError):
            item["payload"] = {}
        out.append(item)
    return out


def list_runs(session_id: str, call_id: str = "") -> list[dict]:
    """按会话列出全部 run（轨迹视图用），返回起止时间与事件数。

    带 call_id 时额外标记 has_call：用于工具卡「反查轨迹」快速定位 run。
    """
    sql = (
        "SELECT run_id, session_id, task_id,"
        " MIN(created_at) AS started_at, MAX(created_at) AS ended_at,"
        " COUNT(*) AS events"
    )
    args: list[Any] = []
    if call_id:
        # payload 为 JSON 文本，call_id 在 tool_call/tool_result 等事件中出现
        sql += ", MAX(CASE WHEN payload LIKE ? THEN 1 ELSE 0 END) AS has_call"
        args.append(f'%"{call_id}"%')
    sql += " FROM run_events WHERE session_id=? GROUP BY run_id ORDER BY MIN(id)"
    args.append(session_id)
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["has_call"] = bool(item.get("has_call"))
        out.append(item)
    return out


def compact_messages(session_id: str, summary: str, keep_ids: list[int]) -> int:
    """压缩会话历史：删除 keep_ids 之外的旧消息，插入摘要消息，返回剩余条数。

    摘要以 assistant 消息形态落库（前缀 [历史摘要]），后续轮次自动注入上下文。
    """
    with connect() as conn:
        if keep_ids:
            marks = ",".join("?" for _ in keep_ids)
            conn.execute(
                f"DELETE FROM messages WHERE session_id=? AND id NOT IN ({marks})",
                (session_id, *keep_ids),
            )
        else:
            conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        if summary.strip():
            conn.execute(
                "INSERT INTO messages(session_id,role,content) VALUES(?,?,?)",
                (session_id, "assistant", f"[历史摘要]\n{summary.strip()}"),
            )
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (session_id,)
        ).fetchone()
    return int(row["n"]) if row else 0


def add_spill(spill_id: str, run_id: str, tool_name: str, call_id: str,
              path: str, chars: int, preview: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO spills(id,run_id,tool_name,call_id,path,chars,preview) VALUES(?,?,?,?,?,?,?)",
            (spill_id, run_id, tool_name, call_id, path, chars, preview),
        )


def get_spill(spill_id: str, run_id: str = "") -> dict | None:
    with connect() as conn:
        if run_id:
            row = conn.execute("SELECT * FROM spills WHERE id=? AND run_id=?", (spill_id, run_id)).fetchone()
        else:
            row = conn.execute("SELECT * FROM spills WHERE id=?", (spill_id,)).fetchone()
    return dict(row) if row else None


# ---------- 任务记忆（R2：跨会话沉淀，随对话自动提炼，chat 时注入） ----------
def add_task_memory(task_id: str, content: str, source: str = "auto") -> dict:
    mid = "mem_" + uuid.uuid4().hex[:10]
    with connect() as conn:
        conn.execute(
            "INSERT INTO task_memories(id,task_id,content,source) VALUES(?,?,?,?)",
            (mid, task_id, content.strip(), source),
        )
    return {"id": mid, "task_id": task_id, "content": content.strip(), "source": source}


def list_task_memories(task_id: str, limit: int = 50) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM task_memories WHERE task_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (task_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_task_memory(memory_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM task_memories WHERE id=?", (memory_id,))


def create_session(session_id: str, title: str = "", mode: str = "small", reasoning: str = "off",
                   task_id: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id,task_id,title,mode,reasoning) VALUES(?,?,?,?,?)",
            (session_id, task_id or "task_default", title, mode, reasoning),
        )
        # 同步任务的更新时间，便于任务列表按活跃度排序
        if task_id:
            conn.execute("UPDATE tasks SET updated_at=datetime('now','localtime') WHERE id=?", (task_id,))


def list_sessions(task_id: str | None = None) -> list[dict]:
    with connect() as conn:
        if task_id is None:
            rows = conn.execute("SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE task_id=? ORDER BY updated_at DESC", (task_id,)
            ).fetchall()
    return [dict(r) for r in rows]


def get_session(session_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    return dict(row) if row else None


def update_session(session_id: str, **fields) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE sessions SET {sets}, updated_at=datetime('now','localtime') WHERE id=?",
                     (*fields.values(), session_id))


def delete_session(session_id: str) -> None:
    """删除会话及消息，并清理关联的运行事件与磁盘归档目录。"""
    with connect() as conn:
        run_ids = _collect_run_ids(conn, [session_id])
        _purge_run_rows(conn, run_ids)
        conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
    _purge_run_dirs(run_ids)


# ---------- 运行产物级联清理 ----------
def _collect_run_ids(conn, session_ids: list[str]) -> list[str]:
    """收集这些会话关联的所有 run_id（用于清理 run_events / spills）。"""
    ids: list[str] = []
    for sid in session_ids:
        for r in conn.execute(
            "SELECT DISTINCT run_id FROM run_events WHERE session_id=?", (sid,)
        ).fetchall():
            rid = r["run_id"]
            if rid and rid not in ids:
                ids.append(rid)
    return ids


def _purge_run_rows(conn, run_ids: list[str]) -> None:
    for rid in run_ids:
        conn.execute("DELETE FROM run_events WHERE run_id=?", (rid,))
        conn.execute("DELETE FROM spills WHERE run_id=?", (rid,))


def _purge_run_dirs(run_ids: list[str]) -> None:
    """删除磁盘上对应的 spill 归档目录（run_id 即目录名）。"""
    if not run_ids:
        return
    import shutil
    from ..config import SPILLS_DIR
    for rid in run_ids:
        shutil.rmtree(SPILLS_DIR / rid, ignore_errors=True)


def _purge_doc_files(doc_files: list[tuple[str, str]]) -> None:
    """删除文档原文与解析后的 IR 文件（任务删除时避免留下孤儿文件）。"""
    for source, ir_path in doc_files:
        for p in (source, ir_path):
            if not p:
                continue
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass


def add_message(session_id: str, role: str, content: str,
                tool_calls: list | None = None, reasoning: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO messages(session_id,role,content,tool_calls,reasoning) VALUES(?,?,?,?,?)",
            (session_id, role, content,
             json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None,
             reasoning),
        )
        conn.execute("UPDATE sessions SET updated_at=datetime('now','localtime') WHERE id=?", (session_id,))


def get_messages(session_id: str, limit: int = 200) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def recent_messages(limit: int = 2000, role: str | None = None) -> list[dict]:
    """跨会话读取消息（个人画像统计用），按时间正序返回。"""
    sql = "SELECT session_id, role, content, tool_calls, created_at FROM messages"
    args: list[Any] = []
    if role:
        sql += " WHERE role=?"
        args.append(role)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(r) for r in reversed(rows)]


def register_document(doc_id: str, source: str, dtype: str, ir_path: str, total_tokens: int,
                      name: str = "", task_id: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO documents(id,source,type,ir_path,total_tokens,name,task_id) "
            "VALUES(?,?,?,?,?,?,?)",
            (doc_id, source, dtype, ir_path, total_tokens, name or source, task_id or ""),
        )


def list_documents(task_id: str = "") -> list[dict]:
    """列出文档；task_id 非空时只返回归属该任务的文档（文档以任务为维度存放）。"""
    with connect() as conn:
        if task_id:
            rows = conn.execute(
                "SELECT * FROM documents WHERE task_id=? ORDER BY created_at DESC",
                (task_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM documents ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def delete_document(doc_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))


def get_document(doc_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    return dict(row) if row else None


def save_plan(plan_id: str, session_id: str, content: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO plans(id,session_id,content) VALUES(?,?,?)",
            (plan_id, session_id, content),
        )


def update_plan_status(plan_id: str, status: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE plans SET status=?, updated_at=datetime('now','localtime') WHERE id=?",
                     (status, plan_id))


# ---------- Plan 模式（R9 / §3.6） ----------
def create_plan(plan_id: str, session_id: str, task_id: str, goal: str,
                content: str, plan_json: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO plans(id,session_id,task_id,goal,content,plan_json,status,updated_at) "
            "VALUES(?,?,?,?,?,?,'awaiting_approval',datetime('now','localtime'))",
            (plan_id, session_id, task_id, goal, content,
             json.dumps(plan_json, ensure_ascii=False)),
        )


def get_plan(plan_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["plan"] = json.loads(d.get("plan_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        d["plan"] = {}
    return d


def list_plans(task_id: str | None = None, limit: int = 50) -> list[dict]:
    with connect() as conn:
        if task_id:
            rows = conn.execute("SELECT * FROM plans WHERE task_id=? ORDER BY updated_at DESC LIMIT ?",
                                (task_id, limit)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM plans ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def update_plan(plan_id: str, **fields) -> None:
    allowed = {"status", "decision", "feedback", "content", "plan_json", "goal"}
    fields = {k: (json.dumps(v, ensure_ascii=False) if k == "plan_json" and not isinstance(v, str) else v)
              for k, v in fields.items() if k in allowed}
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE plans SET {sets}, updated_at=datetime('now','localtime') WHERE id=?",
                     (*fields.values(), plan_id))


def delete_plan(plan_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM plans WHERE id=?", (plan_id,))


def try_transition_plan_status(plan_id: str, expected: tuple[str, ...], next_status: str) -> bool:
    """原子状态转移（并发执行锁核心）。

    只有当当前 status 在 expected 元组里时才更新为 next_status，返回 True；
    否则返回 False。SQLite 单条 UPDATE ... WHERE status IN (...) 是原子的，
    可以用来防止同一 plan 被两个请求同时 execute。
    """
    if not expected:
        return False
    placeholders = ",".join("?" * len(expected))
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE plans SET status=?, updated_at=datetime('now','localtime') "
            f"WHERE id=? AND status IN ({placeholders})",
            (next_status, plan_id, *expected),
        )
        return cur.rowcount > 0


def update_plan_keep_identity(plan_id: str, goal: str, content: str, plan_json: dict) -> None:
    """regenerate 专用更新：保留原 created_at / decision / feedback，只替换计划内容。

    原 create_plan 用 INSERT OR REPLACE 会把整行重建，丢创建时间和审批历史；
    这个函数只更新 goal/content/plan_json/updated_at，不触碰其他字段。
    """
    with connect() as conn:
        conn.execute(
            "UPDATE plans SET goal=?, content=?, plan_json=?, updated_at=datetime('now','localtime') "
            "WHERE id=?",
            (goal, content, json.dumps(plan_json, ensure_ascii=False), plan_id),
        )


# ---------- 计划版本快照（P2） ----------
def snapshot_plan_version(plan_id: str) -> int:
    """把 plans 行当前内容快照到 plan_versions，返回版本号。

    在 regenerate 覆写前调用一次，保留上一版计划。version_no 从 1 开始递增。
    """
    plan = get_plan(plan_id)
    if not plan:
        return 0
    with connect() as conn:
        cur = conn.execute(
            "SELECT COALESCE(MAX(version_no),0) FROM plan_versions WHERE plan_id=?",
            (plan_id,),
        )
        next_no = int(cur.fetchone()[0] or 0) + 1
        conn.execute(
            "INSERT INTO plan_versions (plan_id, version_no, goal, content, plan_json, decision, feedback) "
            "VALUES (?,?,?,?,?,?,?)",
            (plan_id, next_no, plan.get("goal", ""), plan.get("content", ""),
             json.dumps(plan.get("plan") or {}, ensure_ascii=False),
             plan.get("decision", ""), plan.get("feedback", "")),
        )
        return next_no


def list_plan_versions(plan_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT version_no, goal, content, plan_json, decision, feedback, created_at "
            "FROM plan_versions WHERE plan_id=? ORDER BY version_no DESC",
            (plan_id,),
        ).fetchall()
    return [
        {"version_no": r[0], "goal": r[1], "content": r[2],
         "plan": json.loads(r[3] or "{}"), "decision": r[4],
         "feedback": r[5], "created_at": r[6]}
        for r in rows
    ]


# ---------- 步骤执行结构化日志（P2） ----------
def record_plan_step_event(plan_id: str, step_index: int, step_title: str,
                           event: str, summary: str = "", ok: bool = True) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO plan_step_events (plan_id, step_index, step_title, event, summary, ok) "
            "VALUES (?,?,?,?,?,?)",
            (plan_id, step_index, step_title, event, summary[:2000], 1 if ok else 0),
        )


def list_plan_step_events(plan_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT step_index, step_title, event, summary, ok, created_at "
            "FROM plan_step_events WHERE plan_id=? ORDER BY id ASC",
            (plan_id,),
        ).fetchall()
    return [
        {"step_index": r[0], "step_title": r[1], "event": r[2],
         "summary": r[3], "ok": bool(r[4]), "created_at": r[5]}
        for r in rows
    ]


# ---------- 预算计量账本（P3） ----------
def ledger_add(session_id: str, task_id: str, model_id: str,
               prompt_tokens: int = 0, completion_tokens: int = 0, role: str = "chat") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO usage_ledger(session_id,task_id,role,model_id,prompt_tokens,completion_tokens,total_tokens) "
            "VALUES(?,?,?,?,?,?,?)",
            (session_id, task_id, role, model_id, prompt_tokens, completion_tokens,
             prompt_tokens + completion_tokens),
        )


def ledger_summary() -> dict:
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS prompt, "
            "COALESCE(SUM(completion_tokens),0) AS completion, COALESCE(SUM(total_tokens),0) AS total "
            "FROM usage_ledger"
        ).fetchone()
        by_model = conn.execute(
            "SELECT model_id, COUNT(*) AS calls, SUM(total_tokens) AS tokens FROM usage_ledger "
            "GROUP BY model_id ORDER BY tokens DESC"
        ).fetchall()
        by_session = conn.execute(
            "SELECT session_id, SUM(total_tokens) AS tokens, COUNT(*) AS calls FROM usage_ledger "
            "GROUP BY session_id ORDER BY tokens DESC LIMIT 20"
        ).fetchall()
        recent = conn.execute(
            "SELECT * FROM usage_ledger ORDER BY id DESC LIMIT 20"
        ).fetchall()
    return {
        "calls": total["calls"], "prompt_tokens": total["prompt"],
        "completion_tokens": total["completion"], "total_tokens": total["total"],
        "by_model": [dict(r) for r in by_model],
        "by_session": [dict(r) for r in by_session],
        "recent": [dict(r) for r in recent],
    }


# ---------- 分步编排断点续处理（P3 / §8） ----------
def save_step_state(doc_id: str, question: str, state: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO step_states(doc_id,question,state,updated_at) "
            "VALUES(?,?,?,datetime('now','localtime'))",
            (doc_id, question, json.dumps(state, ensure_ascii=False)),
        )


def get_step_state(doc_id: str, question: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT state FROM step_states WHERE doc_id=? AND question=?",
                           (doc_id, question)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["state"])
    except (json.JSONDecodeError, TypeError):
        return None


def clear_step_state(doc_id: str, question: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM step_states WHERE doc_id=? AND question=?", (doc_id, question))


# ---------- 会话 fork / 导出（P3） ----------
def fork_session(source_id: str, new_id: str, title: str = "") -> bool:
    src = get_session(source_id)
    if not src:
        return False
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id,task_id,title,mode,reasoning) VALUES(?,?,?,?,?)",
            (new_id, src.get("task_id") or "task_default",
             title or (src.get("title") or "分支会话") + " · 副本",
             src.get("mode") or "small", src.get("reasoning") or "off"),
        )
        conn.execute(
            "INSERT INTO messages(session_id,role,content,tool_calls,reasoning) "
            "SELECT ?,role,content,tool_calls,reasoning FROM messages WHERE session_id=? ORDER BY id",
            (new_id, source_id),
        )
    return True
