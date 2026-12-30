"""SQLite 数据访问：用户、成员、对话消息、打卡记录。"""
import hashlib
import json
import secrets as _secrets
import sqlite3
import threading
import time
from pathlib import Path

from .config import DATA_DIR

DB_PATH = DATA_DIR / "suwen.db"
_local = threading.local()


def get_db() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        _local.conn = conn
    return conn


# ---------- 密码哈希（pbkdf2-sha256，标准库实现） ----------
def hash_password(pw: str) -> str:
    salt = _secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 120_000).hex()
    return f"pbkdf2$120000${salt}${h}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, iters, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(iters)).hex()
        import hmac
        return hmac.compare_digest(calc, h)
    except Exception:
        return False


def init_db(admin_password: str = ""):
    conn = get_db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            init_password TEXT NOT NULL DEFAULT '',   -- 管理员创建的默认密码（管理员可见，便于转告）
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL DEFAULT 0,
            name TEXT NOT NULL,
            relation TEXT NOT NULL DEFAULT '本人',
            birth TEXT NOT NULL DEFAULT '',
            is_child INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            role TEXT NOT NULL,           -- user / assistant / system
            content TEXT NOT NULL,
            red_flag INTEGER NOT NULL DEFAULT 0,
            ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS logs (   -- 打卡记录 M2 使用，先建表
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            kind TEXT NOT NULL,            -- weight / bp / med ...
            data TEXT NOT NULL,            -- JSON
            ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS archives (   -- 归档批次：一次解析/一轮口述 = 一个批次，整批可撤销
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            batch TEXT NOT NULL,           -- uuid 批次号，各库条目 data.batch 指向它
            source TEXT NOT NULL DEFAULT '',   -- 来源描述（文件名 / 对话）
            summary TEXT NOT NULL DEFAULT '',  -- 给用户看的归档摘要（卡片正文）
            items TEXT NOT NULL DEFAULT '[]',  -- JSON：写入位置清单，撤销时级联清理
            revoked INTEGER NOT NULL DEFAULT 0,
            ts REAL NOT NULL
        );
        """
    )
    # 迁移：老库 members 表补 user_id 列
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(members)").fetchall()]
    if "user_id" not in cols:
        conn.execute("ALTER TABLE members ADD COLUMN user_id INTEGER NOT NULL DEFAULT 0")
    # 默认管理员 admin：首次启动用 .env 里的 SUWEN_PASSWORD 作为其密码
    row = conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()
    if not row:
        conn.execute(
            "INSERT INTO users (username, name, password_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
            ("admin", "管理员", hash_password(admin_password), 1, time.time()),
        )
    admin_id = conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()["id"]
    # 老数据（没有归属的成员）全部归到 admin 名下
    conn.execute("UPDATE members SET user_id=? WHERE user_id=0", (admin_id,))
    conn.commit()


# ---------- 用户 ----------
def list_users() -> list[dict]:
    rows = get_db().execute("SELECT * FROM users ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def get_user_by_id(user_id: int) -> dict | None:
    row = get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def delete_user(user_id: int) -> None:
    conn = get_db()
    conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    conn.commit()


def get_user_by_username(username: str) -> dict | None:
    row = get_db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


def add_user(username: str, name: str, password: str) -> dict:
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO users (username, name, password_hash, init_password, created_at) VALUES (?,?,?,?,?)",
        (username, name, hash_password(password), password, time.time()),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone())


def set_user_password(user_id: int, password: str) -> None:
    conn = get_db()
    conn.execute("UPDATE users SET password_hash=?, init_password=? WHERE id=?",
                 (hash_password(password), password, user_id))
    conn.commit()


# ---------- 成员（按用户隔离） ----------
def list_members(user_id: int) -> list[dict]:
    rows = get_db().execute("SELECT * FROM members WHERE user_id=? ORDER BY id", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def add_member(user_id: int, name: str, relation: str, birth: str, is_child: bool) -> dict:
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO members (user_id, name, relation, birth, is_child, created_at) VALUES (?,?,?,?,?,?)",
        (user_id, name, relation, birth, int(is_child), time.time()),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM members WHERE id=?", (cur.lastrowid,)).fetchone())


def get_member(member_id: int, user_id: int | None = None) -> dict | None:
    if user_id is None:
        row = get_db().execute("SELECT * FROM members WHERE id=?", (member_id,)).fetchone()
    else:
        row = get_db().execute("SELECT * FROM members WHERE id=? AND user_id=?",
                               (member_id, user_id)).fetchone()
    return dict(row) if row else None


def update_member_name(member_id: int, name: str) -> bool:
    conn = get_db()
    cur = conn.execute("UPDATE members SET name=? WHERE id=?", (name, member_id))
    conn.commit()
    return cur.rowcount > 0


def delete_member(member_id: int) -> None:
    """连同该成员的全部数据一起删除：成员行 + 对话 + 记录 + 归档批次"""
    conn = get_db()
    conn.execute("DELETE FROM messages WHERE member_id=?", (member_id,))
    conn.execute("DELETE FROM logs WHERE member_id=?", (member_id,))
    conn.execute("DELETE FROM archives WHERE member_id=?", (member_id,))
    conn.execute("DELETE FROM members WHERE id=?", (member_id,))
    conn.commit()


# ---------- 归档批次（一次解析/一轮口述 = 一个批次，撤销级联清理） ----------
def add_archive(member_id: int, batch: str, source: str, summary: str, items: list) -> None:
    conn = get_db()
    conn.execute(
        "INSERT INTO archives (member_id, batch, source, summary, items, ts) VALUES (?,?,?,?,?,?)",
        (member_id, batch, source, summary,
         json.dumps(items, ensure_ascii=False), time.time()))
    conn.commit()


def get_archive(member_id: int, batch: str) -> dict | None:
    row = get_db().execute(
        "SELECT * FROM archives WHERE member_id=? AND batch=?", (member_id, batch)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["items"] = json.loads(d.get("items") or "[]")
    return d


def set_archive_revoked(member_id: int, batch: str) -> bool:
    conn = get_db()
    cur = conn.execute(
        "UPDATE archives SET revoked=1 WHERE member_id=? AND batch=? AND revoked=0",
        (member_id, batch))
    conn.commit()
    return cur.rowcount > 0


def list_archives(member_id: int, limit: int = 50) -> list[dict]:
    rows = get_db().execute(
        "SELECT id, batch, source, summary, items, revoked, ts FROM archives "
        "WHERE member_id=? ORDER BY id DESC LIMIT ?", (member_id, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["items"] = json.loads(d["items"])
        out.append(d)
    return out


def add_message(member_id: int, role: str, content: str, red_flag: bool = False) -> int:
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO messages (member_id, role, content, red_flag, ts) VALUES (?,?,?,?,?)",
        (member_id, role, content, int(red_flag), time.time()),
    )
    conn.commit()
    return cur.lastrowid


def get_messages(member_id: int, limit: int = 200) -> list[dict]:
    rows = (
        get_db()
        .execute(
            "SELECT id, role, content, red_flag, ts FROM messages WHERE member_id=? "
            "ORDER BY id DESC LIMIT ?",
            (member_id, limit),
        )
        .fetchall()
    )
    return [dict(r) for r in reversed(rows)]


def delete_messages(member_id: int, ids: list[int]) -> int:
    """按 id 删除该成员的消息（限定 member_id，防止跨成员误删），返回删除条数。"""
    if not ids:
        return 0
    conn = get_db()
    cur = conn.executemany(
        "DELETE FROM messages WHERE member_id=? AND id=?",
        [(member_id, i) for i in ids],
    )
    conn.commit()
    return cur.rowcount


def add_log(member_id: int, kind: str, data: dict) -> dict:
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO logs (member_id, kind, data, ts) VALUES (?,?,?,?)",
        (member_id, kind, json.dumps(data, ensure_ascii=False), time.time()),
    )
    conn.commit()
    return {"id": cur.lastrowid, "kind": kind, "data": data, "ts": time.time()}


def list_logs(member_id: int, kind: str | None = None, days: int = 90) -> list[dict]:
    q = "SELECT id, kind, data, ts FROM logs WHERE member_id=? AND ts>=?"
    args: list = [member_id, time.time() - days * 86400]
    if kind:
        q += " AND kind=?"
        args.append(kind)
    q += " ORDER BY ts"
    rows = get_db().execute(q, args).fetchall()
    return [{"id": r["id"], "kind": r["kind"], "data": json.loads(r["data"]), "ts": r["ts"]} for r in rows]


def delete_log(member_id: int, log_id: int) -> bool:
    conn = get_db()
    cur = conn.execute("DELETE FROM logs WHERE member_id=? AND id=?", (member_id, log_id))
    conn.commit()
    return cur.rowcount > 0


def update_log_data(log_id: int, data: dict) -> None:
    """更新一条日志的 data JSON（提醒到点后推进 next_at 用）"""
    conn = get_db()
    conn.execute(
        "UPDATE logs SET data=? WHERE id=?",
        (json.dumps(data, ensure_ascii=False), log_id),
    )
    conn.commit()


def delete_logs_by_batch(member_id: int, batch: str) -> int:
    """撤销归档批次：删除该批次写入的全部 logs 条目（data.batch 指向批次号）"""
    conn = get_db()
    rows = get_db().execute("SELECT id, data FROM logs WHERE member_id=?", (member_id,)).fetchall()
    ids = []
    for r in rows:
        try:
            if json.loads(r["data"]).get("batch") == batch:
                ids.append(r["id"])
        except (ValueError, AttributeError):
            continue
    if ids:
        conn.executemany("DELETE FROM logs WHERE member_id=? AND id=?",
                         [(member_id, i) for i in ids])
        conn.commit()
    return len(ids)
