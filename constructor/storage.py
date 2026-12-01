"""
Хранилище схем конструктора — SQLite.

База лежит вне каталога кода модуля, чтобы переживать обновления:
%LOCALAPPDATA%\\ReportPalette\\constructor\\constructor.db,
а если LOCALAPPDATA недоступен — рядом с модулем в data/.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional


def _db_path() -> str:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        root = os.path.join(base, "ReportPalette", "constructor")
    else:
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, "constructor.db")


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(_db_path())
    con.execute("""
        CREATE TABLE IF NOT EXISTS pipelines (
            name       TEXT PRIMARY KEY,
            graph      TEXT NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            name    TEXT NOT NULL,
            ts      REAL NOT NULL,
            ok      INTEGER NOT NULL,
            detail  TEXT
        )
    """)
    return con


def save_pipeline(name: str, graph: Dict[str, Any]) -> None:
    name = (name or "").strip()
    if not name:
        raise ValueError("Укажите имя схемы")
    with _connect() as con:
        con.execute(
            "INSERT INTO pipelines (name, graph, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET graph = excluded.graph, "
            "updated_at = excluded.updated_at",
            (name, json.dumps(graph, ensure_ascii=False), time.time()),
        )


def get_pipeline(name: str) -> Optional[Dict[str, Any]]:
    with _connect() as con:
        row = con.execute("SELECT graph FROM pipelines WHERE name = ?", (name,)).fetchone()
    return json.loads(row[0]) if row else None


def list_pipelines() -> List[Dict[str, Any]]:
    with _connect() as con:
        rows = con.execute(
            "SELECT name, graph, updated_at FROM pipelines ORDER BY updated_at DESC"
        ).fetchall()
    out = []
    for name, graph, ts in rows:
        try:
            g = json.loads(graph)
            nodes = len(g.get("nodes") or [])
        except Exception:
            nodes = 0
        out.append({"name": name, "nodes": nodes, "updated_at": ts})
    return out


def delete_pipeline(name: str) -> bool:
    with _connect() as con:
        cur = con.execute("DELETE FROM pipelines WHERE name = ?", (name,))
        return cur.rowcount > 0


def log_run(name: str, ok: bool, detail: str = "") -> None:
    with _connect() as con:
        con.execute("INSERT INTO runs (name, ts, ok, detail) VALUES (?, ?, ?, ?)",
                    (name, time.time(), 1 if ok else 0, detail))
