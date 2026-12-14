"""SQLite storage for battery samples and charging sessions."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .battery import BatteryReading
from .config import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts REAL PRIMARY KEY,
    percent REAL NOT NULL,
    status TEXT NOT NULL,
    plugged INTEGER NOT NULL,
    current_ma REAL,
    voltage_v REAL,
    power_w REAL,
    temp_c REAL,
    session_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_samples_session ON samples(session_id);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts REAL NOT NULL,
    end_ts REAL,
    start_percent REAL NOT NULL,
    end_percent REAL,
    charged_mah REAL DEFAULT 0,
    wear_mah REAL DEFAULT 0,
    est_capacity_mah REAL,
    max_power_w REAL,
    limited INTEGER DEFAULT 0
);
"""


@dataclass
class Session:
    id: int
    start_ts: float
    end_ts: float | None
    start_percent: float
    end_percent: float | None
    charged_mah: float
    wear_mah: float
    est_capacity_mah: float | None
    max_power_w: float | None
    limited: bool

    @property
    def delta_percent(self) -> float:
        return (self.end_percent or self.start_percent) - self.start_percent

    @property
    def duration_s(self) -> float:
        return (self.end_ts or time.time()) - self.start_ts


def default_db_path() -> Path:
    return data_dir() / "fbats.db"


class Storage:
    def __init__(self, path: Path | str | None = None):
        path = Path(path) if path else default_db_path()
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=5, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # --- Samples ---------------------------------------------------------
    def add_sample(self, r: BatteryReading, session_id: int | None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?,?,?,?)",
            (r.timestamp, r.percent, r.status, int(r.plugged), r.current_ma,
             r.voltage_v, r.power_w, r.temp_c, session_id),
        )
        self.conn.commit()

    def samples_for_session(self, session_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM samples WHERE session_id=? ORDER BY ts", (session_id,)
        ).fetchall()

    def samples_since(self, since_ts: float) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM samples WHERE ts>=? ORDER BY ts", (since_ts,)
        ).fetchall()

    def prune(self, keep_days: int = 90) -> None:
        self.conn.execute("DELETE FROM samples WHERE ts < ?", (time.time() - keep_days * 86400,))
        self.conn.commit()

    # --- Sessions --------------------------------------------------------
    def start_session(self, ts: float, percent: float) -> int:
        cur = self.conn.execute(
            "INSERT INTO sessions(start_ts, start_percent, end_percent) VALUES (?,?,?)",
            (ts, percent, percent),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_session(self, sid: int, **values) -> None:
        if not values:
            return
        cols = ", ".join(f"{k}=?" for k in values)
        self.conn.execute(f"UPDATE sessions SET {cols} WHERE id=?", (*values.values(), sid))
        self.conn.commit()

    def get_session(self, sid: int) -> Session | None:
        row = self.conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return _to_session(row) if row else None

    def open_session(self) -> Session | None:
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE end_ts IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return _to_session(row) if row else None

    def sessions(self, limit: int = 100) -> list[Session]:
        rows = self.conn.execute(
            "SELECT * FROM sessions ORDER BY start_ts DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_to_session(r) for r in rows]

    def totals(self) -> dict:
        row = self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(charged_mah),0) charged, "
            "COALESCE(SUM(wear_mah),0) wear FROM sessions"
        ).fetchone()
        return {"sessions": row["n"], "charged_mah": row["charged"], "wear_mah": row["wear"]}


def _to_session(row: sqlite3.Row) -> Session:
    return Session(
        id=row["id"], start_ts=row["start_ts"], end_ts=row["end_ts"],
        start_percent=row["start_percent"], end_percent=row["end_percent"],
        charged_mah=row["charged_mah"] or 0.0, wear_mah=row["wear_mah"] or 0.0,
        est_capacity_mah=row["est_capacity_mah"], max_power_w=row["max_power_w"],
        limited=bool(row["limited"]),
    )
