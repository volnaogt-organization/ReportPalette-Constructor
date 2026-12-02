"""
Реестр блоков конструктора.

Каждый блок — это:
    type      строковый идентификатор (используется в JSON схемы)
    title     название для интерфейса
    category  источник / логика / приёмник
    inputs    число входов (0 — источник, 1 — преобразование, 2 — сравнение)
    params    описание параметров для автогенерации формы в UI
    run       функция выполнения

Данные между блоками передаются как pandas.DataFrame
(«таблица»: строки и именованные столбцы).

Чтобы добавить новый блок — опишите его в BLOCKS ниже,
UI и движок подхватят его без изменений.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import pandas as pd


@dataclass
class Param:
    name: str
    label: str
    type: str = "text"          # text | number | bool | select | file | column
    default: Any = ""
    options: List[str] = field(default_factory=list)   # для select
    hint: str = ""


@dataclass
class Block:
    type: str
    title: str
    category: str               # source | logic | sink
    inputs: int
    params: List[Param]
    run: Callable[..., Any]
    description: str = ""


# ---------------------------------------------------------------- источники

def _resolve_sheet(xl: pd.ExcelFile, sheet: Any):
    """Лист из параметра: пусто — первый, «*» — все, цифра — индекс, иначе имя."""
    sheet = str(sheet or "").strip()
    if not sheet:
        return 0
    if sheet == "*":
        return None
    if sheet.isdigit() and sheet not in xl.sheet_names:
        return int(sheet)
    if sheet not in xl.sheet_names:
        raise ValueError(f"Лист «{sheet}» не найден. Есть: {', '.join(xl.sheet_names)}")
    return sheet


def _run_excel_read(p: Dict[str, Any]) -> pd.DataFrame:
    path = _clean_path(p.get("path"))
    if not path or not os.path.isfile(path):
        raise ValueError(f"Файл не найден: {path}")
    header = 0 if p.get("has_header", True) else None

    def read_one(xl, sheet) -> pd.DataFrame:
        df = pd.read_excel(xl, sheet_name=sheet, header=header)
        if header is None:
            df.columns = [f"Столбец {i + 1}" for i in range(df.shape[1])]
        return df

    with pd.ExcelFile(path) as xl:
        sheet = _resolve_sheet(xl, p.get("sheet"))
        if sheet is None:  # все листы склеиваются, источник — в столбце «Лист»
            frames = []
            for name in xl.sheet_names:
                df = read_one(xl, name)
                df.insert(0, "Лист", name)
                frames.append(df)
            if not frames:
                raise ValueError("В файле нет листов")
            return pd.concat(frames, ignore_index=True)
        return read_one(xl, sheet)


def _run_sqlite_read(p: Dict[str, Any]) -> pd.DataFrame:
    db = _clean_path(p.get("db_path"))
    if not db or not os.path.isfile(db):
        raise ValueError(f"База не найдена: {db}")
    sql = (p.get("sql") or "").strip()
    table = (p.get("table") or "").strip()
    if not sql and not table:
        raise ValueError("Укажите таблицу или SQL-запрос")
    query = sql if sql else f'SELECT * FROM "{table}"'
    with sqlite3.connect(db) as con:
        return pd.read_sql_query(query, con)


# ------------------------------------------------------------------ логика

_FILTER_OPS: Dict[str, Callable[[pd.Series, Any], pd.Series]] = {}


def _coerce(series: pd.Series, value: str):
    """Пытается привести значение условия к типу столбца (число/строка)."""
    if pd.api.types.is_numeric_dtype(series):
        try:
            return float(str(value).replace(",", ".").replace(" ", ""))
        except ValueError:
            return value
    return value


def _run_filter(p: Dict[str, Any], df: pd.DataFrame) -> pd.DataFrame:
    column = (p.get("column") or "").strip()
    op = p.get("op") or "="
    value = str(p.get("value", ""))
    if column not in df.columns:
        raise ValueError(f"Столбец «{column}» не найден. Есть: {', '.join(map(str, df.columns))}")
    s = df[column]
    empty = s.isna() | (s.astype(str).str.strip() == "")
    # «пусто»/«не пусто» — старые названия из сохранённых схем
    if op in ("Null", "пусто"):
        return df[empty]
    if op in ("не Null", "не пусто"):
        return df[~empty]
    # значение NULL в операциях = / != — та же проверка на пустоту
    if value.strip().lower() == "null" and op == "=":
        return df[empty]
    if value.strip().lower() == "null" and op == "!=":
        return df[~empty]
    v = _coerce(s, str(value))
    if op in ("содержит", "не содержит"):
        mask = s.astype(str).str.contains(str(value), case=False, na=False)
        return df[mask] if op == "содержит" else df[~mask]
    ops = {
        "=": s == v, "!=": s != v,
        ">": s > v, ">=": s >= v,
        "<": s < v, "<=": s <= v,
    }
    if op not in ops:
        raise ValueError(f"Неизвестная операция: {op}")
    try:
        return df[ops[op]]
    except TypeError:
        # сравнение несравнимого (число со строкой) — сравниваем как строки
        ss, vs = s.astype(str), str(v)
        str_ops = {"=": ss == vs, "!=": ss != vs, ">": ss > vs,
                   ">=": ss >= vs, "<": ss < vs, "<=": ss <= vs}
        return df[str_ops[op]]


def _run_compare(p: Dict[str, Any], left: pd.DataFrame, right: pd.DataFrame) -> pd.DataFrame:
    key = (p.get("key") or "").strip()
    mode = p.get("mode") or "both"
    for name, df in (("левой", left), ("правой", right)):
        if key not in df.columns:
            raise ValueError(f"Ключевой столбец «{key}» не найден в {name} таблице. "
                             f"Есть: {', '.join(map(str, df.columns))}")
    lk = left[key].astype(str).str.strip()
    rk = right[key].astype(str).str.strip()
    in_right = lk.isin(set(rk))
    in_left = rk.isin(set(lk))
    if mode == "both":            # пересечение: строки левой, ключ есть в правой
        return left[in_right]
    if mode == "only_left":       # только в левой
        return left[~in_right]
    if mode == "only_right":      # только в правой
        return right[~in_left]
    if mode == "diff":            # различия: ключ есть только в одной из таблиц
        out = pd.concat([
            left[~in_right].assign(__источник__="только в левой"),
            right[~in_left].assign(__источник__="только в правой"),
        ])
        return out
    raise ValueError(f"Неизвестный режим сравнения: {mode}")


def _run_lookup(p: Dict[str, Any], left: pd.DataFrame, right: pd.DataFrame) -> pd.DataFrame:
    """Поиск значений столбца левой таблицы в столбце правой (аналог ВПР)."""
    column = (p.get("column") or "").strip()
    in_column = (p.get("in_column") or "").strip()
    mode = p.get("mode") or "есть в правой"
    if column not in left.columns:
        raise ValueError(f"Столбец «{column}» не найден в левой таблице. "
                         f"Есть: {', '.join(map(str, left.columns))}")
    if in_column not in right.columns:
        raise ValueError(f"Столбец «{in_column}» не найден в правой таблице. "
                         f"Есть: {', '.join(map(str, right.columns))}")
    haystack = set(right[in_column].astype(str).str.strip())
    found = left[column].astype(str).str.strip().isin(haystack)
    return left[found] if mode == "есть в правой" else left[~found]


# ---------------------------------------------------------------- приёмники

def _run_excel_write(p: Dict[str, Any], df: pd.DataFrame) -> Dict[str, Any]:
    path = _clean_path(p.get("path"))
    if not path:
        raise ValueError("Укажите путь к файлу результата")
    sheet = (p.get("sheet") or "Лист1").strip() or "Лист1"
    mode = p.get("mode") or "overwrite"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if mode == "append_sheet" and os.path.isfile(path):
        # engine задаём явно: xlsxwriter (если установлен) не умеет append
        with pd.ExcelWriter(path, mode="a", engine="openpyxl",
                            if_sheet_exists="replace") as w:
            df.to_excel(w, sheet_name=sheet, index=False)
    else:
        df.to_excel(path, sheet_name=sheet, index=False)
    return {"file": path, "rows": len(df)}


def _run_sqlite_write(p: Dict[str, Any], df: pd.DataFrame) -> Dict[str, Any]:
    db = _clean_path(p.get("db_path"))
    table = (p.get("table") or "").strip()
    if not db or not table:
        raise ValueError("Укажите путь к базе и имя таблицы")
    if_exists = p.get("if_exists") or "replace"
    if if_exists not in ("replace", "append", "fail"):
        raise ValueError("if_exists: replace | append | fail")
    os.makedirs(os.path.dirname(os.path.abspath(db)), exist_ok=True)
    with sqlite3.connect(db) as con:
        df.to_sql(table, con, if_exists=if_exists, index=False)
    return {"file": db, "rows": len(df), "table": table}


# ------------------------------------------------------------------ helpers

def _clean_path(path: Any) -> str:
    return (str(path or "")).strip().strip('"').strip("'").strip()


# ------------------------------------------------------------------- реестр

BLOCKS: Dict[str, Block] = {
    "excel_read": Block(
        type="excel_read",
        title="Чтение Excel",
        category="source",
        inputs=0,
        description="Читает лист Excel-файла в таблицу.",
        params=[
            Param("path", "Файл", "file", hint="Путь к .xlsx/.xls"),
            Param("sheet", "Лист", "text", default="",
                  hint="Имя или номер; пусто — первый; * — все листы (склеиваются, добавляется столбец «Лист»)"),
            Param("has_header", "Первая строка — заголовки", "bool", default=True),
        ],
        run=_run_excel_read,
    ),
    "sqlite_read": Block(
        type="sqlite_read",
        title="Чтение SQLite",
        category="source",
        inputs=0,
        description="Читает таблицу или SQL-запрос из базы SQLite.",
        params=[
            Param("db_path", "Файл базы", "file", hint="Путь к .db/.sqlite"),
            Param("table", "Таблица", "text", default=""),
            Param("sql", "SQL-запрос", "text", default="", hint="Если задан — вместо таблицы"),
        ],
        run=_run_sqlite_read,
    ),
    "filter": Block(
        type="filter",
        title="Фильтр",
        category="logic",
        inputs=1,
        description="Оставляет строки, подходящие под условие.",
        params=[
            Param("column", "Столбец", "column"),
            Param("op", "Условие", "select", default="=",
                  options=["=", "!=", ">", ">=", "<", "<=",
                           "содержит", "не содержит", "Null", "не Null"]),
            Param("value", "Значение", "text", default="",
                  hint="«NULL» в условиях = и != — проверка на пустоту"),
        ],
        run=_run_filter,
    ),
    "compare": Block(
        type="compare",
        title="Сравнение",
        category="logic",
        inputs=2,
        description="Сравнивает две таблицы по ключевому столбцу.",
        params=[
            Param("key", "Ключевой столбец", "column"),
            Param("mode", "Режим", "select", default="both",
                  options=["both", "only_left", "only_right", "diff"]),
        ],
        run=_run_compare,
    ),
    "lookup": Block(
        type="lookup",
        title="Поиск в",
        category="logic",
        inputs=2,
        description="Оставляет строки левой таблицы, значения столбца которых "
                    "найдены (или не найдены) в столбце правой таблицы — аналог ВПР.",
        params=[
            Param("column", "Столбец (левая таблица)", "column"),
            Param("in_column", "Искать в столбце (правая таблица)", "column"),
            Param("mode", "Оставить строки, которых", "select", default="есть в правой",
                  options=["есть в правой", "нет в правой"]),
        ],
        run=_run_lookup,
    ),
    "excel_write": Block(
        type="excel_write",
        title="Запись Excel",
        category="sink",
        inputs=1,
        description="Записывает таблицу в Excel-файл.",
        params=[
            Param("path", "Файл результата", "file", hint="Куда сохранить .xlsx"),
            Param("sheet", "Лист", "text", default="Лист1"),
            Param("mode", "Если файл существует", "select", default="overwrite",
                  options=["overwrite", "append_sheet"]),
        ],
        run=_run_excel_write,
    ),
    "sqlite_write": Block(
        type="sqlite_write",
        title="Запись SQLite",
        category="sink",
        inputs=1,
        description="Записывает таблицу в базу SQLite.",
        params=[
            Param("db_path", "Файл базы", "file", hint="Путь к .db/.sqlite"),
            Param("table", "Таблица", "text"),
            Param("if_exists", "Если таблица есть", "select", default="replace",
                  options=["replace", "append", "fail"]),
        ],
        run=_run_sqlite_write,
    ),
}


def catalog() -> List[Dict[str, Any]]:
    """Описание блоков для UI (без функций run)."""
    out = []
    for b in BLOCKS.values():
        out.append({
            "type": b.type,
            "title": b.title,
            "category": b.category,
            "inputs": b.inputs,
            "description": b.description,
            "params": [
                {"name": p.name, "label": p.label, "type": p.type,
                 "default": p.default, "options": p.options, "hint": p.hint}
                for p in b.params
            ],
        })
    return out
