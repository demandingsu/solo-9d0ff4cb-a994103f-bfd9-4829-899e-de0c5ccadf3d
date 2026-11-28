"""SQLite 连接与数据版本管理。

数据版本（meta 表中的 version）是并发控制的核心：
齿轮、锁位或装配每次变更都会使其 +1。装配页与换装方案都携带着
读取时的版本号，提交时在同一事务内比对；版本不一致即拒绝提交，
不修改槽位、锁位、闲置件归属或版本号。

连接使用 WAL 模式：读取快照不会阻塞另一个窗口的保存，
因此试配计算进行中，其他窗口仍可完成装配保存。
"""
import sqlite3
from contextlib import contextmanager

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS gears (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    part_no TEXT NOT NULL UNIQUE,
    teeth   INTEGER NOT NULL CHECK (teeth > 0)
);

CREATE TABLE IF NOT EXISTS stages (
    stage         INTEGER PRIMARY KEY CHECK (stage BETWEEN 1 AND 4),
    required_sum  INTEGER CHECK (required_sum IS NULL OR required_sum >= 2)
);

CREATE TABLE IF NOT EXISTS slots (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    stage    INTEGER NOT NULL,
    position TEXT NOT NULL CHECK (position IN ('driver', 'driven')),
    gear_id  INTEGER UNIQUE REFERENCES gears (id),
    locked   INTEGER NOT NULL DEFAULT 0,
    UNIQUE (stage, position)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

MAX_STAGES = 4


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(
            current_app.config["DB_PATH"],
            timeout=15,
            isolation_level=None,  # 事务边界由代码显式控制
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA busy_timeout = 15000")
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        if db.in_transaction:
            db.rollback()
        db.close()


@contextmanager
def read_snapshot(db):
    """开启一个读事务，保证多次 SELECT 看到同一份已提交状态。

    WAL 模式下读事务不阻塞写事务：试配计算期间另一个窗口仍可保存。
    """
    db.execute("BEGIN")
    try:
        yield
    finally:
        if db.in_transaction:
            db.rollback()  # 只读事务，回滚即释放快照


@contextmanager
def write_transaction(db):
    """开启写事务（BEGIN IMMEDIATE），异常时整体回滚，正常结束提交。"""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    else:
        if db.in_transaction:
            db.commit()


def init_db(db):
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    for stage in range(1, MAX_STAGES + 1):
        db.execute(
            "INSERT OR IGNORE INTO stages (stage, required_sum) VALUES (?, NULL)",
            (stage,),
        )
        for position in ("driver", "driven"):
            db.execute(
                "INSERT OR IGNORE INTO slots (stage, position) VALUES (?, ?)",
                (stage, position),
            )
    db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('version', '1')")


def get_version(db):
    row = db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
    return int(row["value"])


def bump_version(db):
    db.execute(
        "UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'version'"
    )
