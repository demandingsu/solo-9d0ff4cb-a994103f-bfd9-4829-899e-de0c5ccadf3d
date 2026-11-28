"""SQLite 连接与数据版本管理。

数据版本（meta 表中的 version）是并发控制的核心：
齿轮、锁位或装配每次变更都会使其 +1；换装方案携带着计算时的版本号，
确认时若版本不一致则拒绝执行，强制重新计算。
"""
import sqlite3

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
        g.db = sqlite3.connect(current_app.config["DB_PATH"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(db):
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
