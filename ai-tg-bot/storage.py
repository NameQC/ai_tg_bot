"""SQLite 持久化：多用户隔离的对话列表、消息历史、当前对话与模型偏好。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._db() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id    INTEGER NOT NULL,
                    title      TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_conversations_user
                    ON conversations(user_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS messages (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER NOT NULL,
                    role            TEXT NOT NULL,
                    content         TEXT NOT NULL,
                    created_at      TEXT NOT NULL,
                    FOREIGN KEY (conversation_id)
                        REFERENCES conversations(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conv
                    ON messages(conversation_id, id);

                CREATE TABLE IF NOT EXISTS user_state (
                    user_id     INTEGER PRIMARY KEY,
                    active_id   INTEGER,
                    model       TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS authorized_users (
                    user_id  INTEGER PRIMARY KEY,
                    note     TEXT NOT NULL DEFAULT '',
                    added_by INTEGER NOT NULL,
                    added_at TEXT NOT NULL
                );

                -- 机器人界面消息 ID（面板 / 常驻键盘），重启后仍能删掉旧界面
                CREATE TABLE IF NOT EXISTS ui_messages (
                    key        TEXT PRIMARY KEY,
                    message_id INTEGER NOT NULL
                );
                """
            )

    # ---------- 对话 ----------

    def create_conversation(self, user_id: int, title: str = "新对话") -> int:
        now = _now()
        with self._db() as conn:
            cur = conn.execute(
                "INSERT INTO conversations (user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (user_id, title[:60], now, now),
            )
            conv_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO user_state (user_id, active_id) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET active_id = excluded.active_id",
                (user_id, conv_id),
            )
        return conv_id

    def list_conversations(self, user_id: int) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT c.id, c.title, c.created_at, c.updated_at, "
                "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS msg_count, "
                "(SELECT content FROM messages m WHERE m.conversation_id = c.id "
                " ORDER BY m.id DESC LIMIT 1) AS last_message "
                "FROM conversations c WHERE c.user_id = ? ORDER BY c.updated_at DESC, c.id DESC",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_conversation(self, user_id: int, conv_id: int) -> dict | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ? AND user_id = ?",
                (conv_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    def rename_conversation(self, user_id: int, conv_id: int, title: str) -> bool:
        title = " ".join(title.split())[:60] or "未命名对话"
        with self._db() as conn:
            cur = conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (title, _now(), conv_id, user_id),
            )
        return cur.rowcount > 0

    def delete_conversation(self, user_id: int, conv_id: int) -> bool:
        with self._db() as conn:
            conn.execute(
                "UPDATE user_state SET active_id = NULL WHERE user_id = ? AND active_id = ?",
                (user_id, conv_id),
            )
            cur = conn.execute(
                "DELETE FROM conversations WHERE id = ? AND user_id = ?",
                (conv_id, user_id),
            )
        return cur.rowcount > 0

    def clear_messages(self, user_id: int, conv_id: int) -> bool:
        if not self.get_conversation(user_id, conv_id):
            return False
        with self._db() as conn:
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), conv_id)
            )
        return True

    def start_new_conversation(self, user_id: int) -> int:
        """开启新对话；若当前对话没有任何消息，直接复用它，避免堆出空壳。"""
        active = self.get_active_id(user_id)
        if active is not None:
            with self._db() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?",
                    (active,),
                ).fetchone()
            if row["n"] == 0:
                return active
        return self.create_conversation(user_id)

    def delete_empty_conversations(self, user_id: int) -> int:
        """删除该用户所有 0 条消息的对话，返回删除数量。"""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT c.id FROM conversations c WHERE c.user_id = ? "
                "AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)",
                (user_id,),
            ).fetchall()
            ids = [r["id"] for r in rows]
            for cid in ids:
                conn.execute("DELETE FROM conversations WHERE id = ? AND user_id = ?", (cid, user_id))
            # 若当前对话被删，指向剩下的最近一个；没有剩余则留空
            state = conn.execute(
                "SELECT active_id FROM user_state WHERE user_id = ?", (user_id,)
            ).fetchone()
            broken = (
                state is not None
                and (state["active_id"] is None or state["active_id"] in ids)
            )
            if broken:
                row = conn.execute(
                    "SELECT id FROM conversations WHERE user_id = ? "
                    "ORDER BY updated_at DESC, id DESC LIMIT 1",
                    (user_id,),
                ).fetchone()
                conn.execute(
                    "INSERT INTO user_state (user_id, active_id) VALUES (?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET active_id = excluded.active_id",
                    (user_id, row["id"] if row else None),
                )
        return len(ids)

    # ---------- 当前对话 / 模型 ----------

    def get_active_id(self, user_id: int) -> int | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT s.active_id FROM user_state s WHERE s.user_id = ?", (user_id,)
            ).fetchone()
            if not row or row["active_id"] is None:
                return None
            valid = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ? AND user_id = ?",
                (row["active_id"], user_id),
            ).fetchone()
        return int(row["active_id"]) if valid else None

    def set_active(self, user_id: int, conv_id: int | None) -> bool:
        if conv_id is not None and not self.get_conversation(user_id, conv_id):
            return False
        with self._db() as conn:
            conn.execute(
                "INSERT INTO user_state (user_id, active_id) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET active_id = excluded.active_id",
                (user_id, conv_id),
            )
        return True

    def ensure_active(self, user_id: int) -> int:
        active = self.get_active_id(user_id)
        if active is not None:
            return active
        return self.create_conversation(user_id)

    def get_model(self, user_id: int, default: str) -> str:
        with self._db() as conn:
            row = conn.execute(
                "SELECT model FROM user_state WHERE user_id = ?", (user_id,)
            ).fetchone()
        return (row["model"] if row and row["model"] else default)

    def set_model(self, user_id: int, model: str) -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO user_state (user_id, model) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET model = excluded.model",
                (user_id, model),
            )

    # ---------- 消息 ----------

    def add_message(self, conv_id: int, role: str, content: str) -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (conv_id, role, content, _now()),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), conv_id)
            )

    def get_messages(self, conv_id: int, limit: int) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT role, content FROM ("
                "  SELECT role, content, id FROM messages WHERE conversation_id = ?"
                "  ORDER BY id DESC LIMIT ?"
                ") ORDER BY id ASC",
                (conv_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_all_messages(self, conv_id: int) -> list[dict]:
        """取某个对话的全部消息（按时间正序），用于展示完整历史记录。"""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT role, content, created_at FROM messages "
                "WHERE conversation_id = ? ORDER BY id ASC",
                (conv_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------- 用户授权 ----------

    def is_authorized(self, user_id: int) -> bool:
        with self._db() as conn:
            row = conn.execute(
                "SELECT 1 FROM authorized_users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return row is not None

    def authorize(self, user_id: int, added_by: int, note: str = "") -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO authorized_users (user_id, note, added_by, added_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET note = excluded.note, "
                "added_by = excluded.added_by, added_at = excluded.added_at",
                (user_id, " ".join(note.split())[:60], added_by, _now()),
            )

    def revoke(self, user_id: int) -> bool:
        with self._db() as conn:
            cur = conn.execute("DELETE FROM authorized_users WHERE user_id = ?", (user_id,))
        return cur.rowcount > 0

    def list_authorized(self) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT user_id, note, added_by, added_at FROM authorized_users "
                "ORDER BY added_at DESC, user_id"
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------- 界面消息 ID（持久化，重启不丢） ----------

    def get_ui_id(self, key: str) -> int | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT message_id FROM ui_messages WHERE key = ?", (key,)
            ).fetchone()
        return int(row["message_id"]) if row else None

    def set_ui_id(self, key: str, message_id: int) -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO ui_messages (key, message_id) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET message_id = excluded.message_id",
                (key, message_id),
            )

    def clear_ui_ids(self, prefix: str) -> None:
        with self._db() as conn:
            conn.execute("DELETE FROM ui_messages WHERE key LIKE ?", (prefix + "%",))
