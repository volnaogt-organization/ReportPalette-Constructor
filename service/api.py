"""
HTTP-сервис модуля «Конструктор отчётов» для ReportPalette.

Запуск палитрой (или вручную для отладки):
    uvicorn service.api:app --host 127.0.0.1 --port 8200

Контракт модуля ReportPalette:
    GET  /health    -> {"status": "ok", "module": ..., "version": ...}
    GET  /manifest  -> содержимое module.json из корня репозитория

Рабочие эндпоинты:
    GET  /                     -> страница конструктора (отдельное окно)
    POST /open_ui              -> открыть окно конструктора (команда палитры)
    GET  /blocks               -> каталог блоков для UI
    GET/POST/DELETE /pipelines -> хранение схем (SQLite)
    POST /run_pipeline         -> выполнить схему (по имени или сырым graph)
    POST /browse_file          -> системный диалог выбора файла (PowerShell)
    POST /excel/sheets, /excel/columns, /sqlite/tables -> помощники для UI
"""

import json
import os
import shutil
import subprocess
import threading
import traceback
import webbrowser
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from constructor import storage
from constructor.blocks import catalog
from constructor.engine import run_graph

MODULE_NAME = "constructor"
MODULE_VERSION = os.environ.get("MODULE_VERSION", "dev")
BUILD = "2026-12-02.8"  # метка сборки — видна в /health и в шапке конструктора

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(REPO_ROOT, "web")
MODULE_JSON = os.path.join(REPO_ROOT, "module.json")

app = FastAPI(
    title="ReportPalette Constructor module",
    description="Визуальный конструктор обработки Excel/SQLite для ReportPalette",
    version=MODULE_VERSION,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Выполнение схем — по одной за раз
_lock = threading.Lock()


@app.exception_handler(Exception)
async def unhandled_error(request, exc):
    """Любая необработанная ошибка — JSON с текстом, чтобы UI показал её,
    а не голое «HTTP 500»."""
    traceback.print_exc()
    return JSONResponse(status_code=500,
                        content={"detail": f"{type(exc).__name__}: {exc}"})


class NoCacheStaticFiles(StaticFiles):
    """Статика конструктора без кэша: окно Edge иначе держит старый app.js."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store"
        return resp


# ------------------------------------------------------------- контракт

@app.get("/health")
def health():
    return {"status": "ok", "module": MODULE_NAME,
            "version": MODULE_VERSION, "build": BUILD}


@app.get("/manifest")
def manifest():
    if not os.path.isfile(MODULE_JSON):
        raise HTTPException(404, "module.json не найден")
    with open(MODULE_JSON, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------- окно и файлы

def _ui_url() -> str:
    port = int(os.environ.get("MODULE_PORT", "8200"))
    # ?v=<build> в адресе: у каждой сборки свой URL, и кэш Edge
    # не может подставить страницу от предыдущей версии
    return f"http://127.0.0.1:{port}/?v={BUILD}"


@app.post("/open_ui")
def open_ui():
    """Открывает конструктор отдельным окном (Edge --app), без браузерных панелей."""
    _open_window(_ui_url())
    return {"status": "ok", "opened": _ui_url()}


def _open_window(url: str) -> None:
    edge = shutil.which("msedge")
    for candidate in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if not edge and os.path.isfile(candidate):
            edge = candidate
    try:
        if edge:
            subprocess.Popen([edge, f"--app={url}"])
        else:
            webbrowser.open(url)  # запасной вариант — обычная вкладка браузера
    except Exception:
        webbrowser.open(url)


class BrowseRequest(BaseModel):
    mode: str = Field("open", description="open — выбрать файл, save — куда сохранить")
    filter: str = Field("Excel (*.xlsx;*.xls)|*.xlsx;*.xls|SQLite (*.db;*.sqlite)|*.db;*.sqlite|Все файлы (*.*)|*.*")


@app.post("/browse_file")
def browse_file(req: BrowseRequest):
    """
    Системный диалог выбора файла через PowerShell + WinForms —
    работает и на embeddable Python без дополнительных зависимостей.
    """
    dialog = "OpenFileDialog" if req.mode == "open" else "SaveFileDialog"
    # Диалог открываем с владельцем-формой TopMost, иначе он прячется
    # за окном конструктора и выглядит как «ничего не произошло»
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$f = New-Object System.Windows.Forms.Form; "
        "$f.TopMost = $true; $f.ShowInTaskbar = $false; "
        "$f.StartPosition = 'CenterScreen'; $f.Size = New-Object System.Drawing.Size(1,1); "
        "$f.Opacity = 0; $f.Show(); "
        f"$d = New-Object System.Windows.Forms.{dialog}; "
        f"$d.Filter = '{req.filter}'; $d.RestoreDirectory = $true; "
        "if ($d.ShowDialog($f) -eq 'OK') { Write-Output $d.FileName }; "
        "$f.Close(); $f.Dispose()"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", ps],
            capture_output=True, text=True, timeout=180,
        )
        path = (out.stdout or "").strip().splitlines()
        return {"path": path[-1] if path else ""}
    except subprocess.TimeoutExpired:
        raise HTTPException(408, "Диалог выбора файла закрыт по таймауту")
    except Exception as e:
        raise HTTPException(500, f"Не удалось открыть диалог: {e}")


# ------------------------------------------------------------ каталог блоков

@app.get("/blocks")
def blocks():
    return {"blocks": catalog()}


# ----------------------------------------------------------------- схемы

class PipelineSave(BaseModel):
    name: str
    graph: Dict[str, Any]


class PipelineRun(BaseModel):
    name: Optional[str] = None
    graph: Optional[Dict[str, Any]] = None


@app.get("/pipelines")
def pipelines_list():
    return {"pipelines": storage.list_pipelines()}


@app.get("/pipelines/{name}")
def pipelines_get(name: str):
    graph = storage.get_pipeline(name)
    if graph is None:
        raise HTTPException(404, f"Схема «{name}» не найдена")
    return {"name": name, "graph": graph}


@app.post("/pipelines")
def pipelines_save(req: PipelineSave):
    try:
        storage.save_pipeline(req.name, req.graph)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _sync_module_commands()
    return {"status": "ok", "name": req.name}


@app.delete("/pipelines/{name}")
def pipelines_delete(name: str):
    if not storage.delete_pipeline(name):
        raise HTTPException(404, f"Схема «{name}» не найдена")
    _sync_module_commands()
    return {"status": "ok"}


@app.post("/run_pipeline")
def run_pipeline(req: PipelineRun):
    """Выполнение схемы — из конструктора (graph) или из палитры (name)."""
    graph = req.graph
    name = req.name or "(без имени)"
    if graph is None:
        if not req.name:
            raise HTTPException(400, "Укажите name или graph")
        graph = storage.get_pipeline(req.name)
        if graph is None:
            raise HTTPException(404, f"Схема «{req.name}» не найдена")

    if not _lock.acquire(blocking=False):
        raise HTTPException(409, "Уже выполняется другая схема, попробуйте позже")
    try:
        report = run_graph(graph)
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(500, f"Ошибка выполнения: {type(e).__name__}: {e}")
    finally:
        _lock.release()

    try:
        storage.log_run(name, report["ok"], json.dumps(report, ensure_ascii=False)[:4000])
    except Exception:
        traceback.print_exc()  # история запусков не должна ронять выполнение

    # Для палитры: плоский ответ с понятным статусом
    errors = {nid: n["error"] for nid, n in report["nodes"].items() if n.get("status") == "error"}
    written = [n.get("file") for n in report["nodes"].values() if n.get("file")]
    return {
        **report,
        "status": "done" if report["ok"] else "error",
        "pipeline": name,
        "processed": sum(n.get("rows", 0) for n in report["nodes"].values()),
        "written_files": written,
        "errors": errors,
    }


def _sync_module_commands() -> None:
    """
    Дописывает сохранённые схемы в ui.commands module.json,
    чтобы палитра показала их как команды (после перезапуска палитры).
    """
    try:
        with open(MODULE_JSON, encoding="utf-8") as f:
            manifest = json.load(f)
        commands = [c for c in manifest.get("ui", {}).get("commands", [])
                    if c.get("id") == "open_constructor"]
        for p in storage.list_pipelines():
            commands.append({
                "id": "run_" + p["name"],
                "title": f"Схема: {p['name']}",
                "hint": "конструктор отчётов",
                "input": "none",
                "endpoint": "/run_pipeline",
                "payload": {"name": p["name"]},
            })
        manifest.setdefault("ui", {})["commands"] = commands
        with open(MODULE_JSON, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
    except Exception:
        traceback.print_exc()  # не мешаем сохранению схемы


# ------------------------------------------------- помощники для настройки

class ColumnsForRequest(BaseModel):
    type: str
    params: Dict[str, Any] = Field(default_factory=dict)


@app.post("/columns_for")
def columns_for(req: ColumnsForRequest):
    """
    Столбцы источника данных по его параметрам — для выпадающих
    списков в блоках «Фильтр» и «Сравнение».
    """
    import sqlite3

    import pandas as pd

    p = req.params or {}
    if req.type == "excel_read":
        path = _check_file(p.get("path") or "")
        try:
            with pd.ExcelFile(path) as xl:
                sheet = str(p.get("sheet") or "").strip()
                target = 0 if (not sheet or sheet == "*") else (
                    int(sheet) if sheet.isdigit() and sheet not in xl.sheet_names else sheet)
                if isinstance(target, str) and target not in xl.sheet_names:
                    raise HTTPException(400, f"Лист «{target}» не найден. "
                                             f"Есть: {', '.join(xl.sheet_names)}")
                header = 0 if p.get("has_header", True) else None
                df = pd.read_excel(xl, sheet_name=target, header=header, nrows=0)
            if header is None:
                return {"columns": [f"Столбец {i + 1}" for i in range(df.shape[1])]}
            return {"columns": [str(c) for c in df.columns]}
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(500, f"Не удалось прочитать столбцы: {e}")

    if req.type == "sqlite_read":
        path = _check_file(p.get("db_path") or "")
        sql = (p.get("sql") or "").strip()
        table = (p.get("table") or "").strip()
        if not sql and not table:
            raise HTTPException(400, "Укажите таблицу или SQL-запрос")
        query = sql if sql else f'SELECT * FROM "{table}"'
        try:
            with sqlite3.connect(path) as con:
                df = pd.read_sql_query(f"SELECT * FROM ({query}) LIMIT 0", con)
            return {"columns": [str(c) for c in df.columns]}
        except Exception as e:
            raise HTTPException(500, f"Не удалось прочитать столбцы: {e}")

    raise HTTPException(400, "Столбцы можно запросить только у блоков-источников")



class ExcelSheetsRequest(BaseModel):
    path: str


class ExcelColumnsRequest(BaseModel):
    path: str
    sheet: Optional[str] = None


class SqliteTablesRequest(BaseModel):
    path: str


def _check_file(path: str) -> str:
    path = (path or "").strip().strip('"').strip("'").strip()
    if not path or not os.path.isfile(path):
        raise HTTPException(400, f"Файл не найден: {path}")
    return path


@app.post("/excel/sheets")
def excel_sheets(req: ExcelSheetsRequest):
    import pandas as pd
    path = _check_file(req.path)
    try:
        return {"sheets": pd.ExcelFile(path).sheet_names}
    except Exception as e:
        raise HTTPException(500, f"Не удалось прочитать файл: {e}")


@app.post("/excel/columns")
def excel_columns(req: ExcelColumnsRequest):
    import pandas as pd
    path = _check_file(req.path)
    try:
        sheet: Any = req.sheet or 0
        df = pd.read_excel(path, sheet_name=sheet, nrows=0)
        return {"columns": [str(c) for c in df.columns]}
    except Exception as e:
        raise HTTPException(500, f"Не удалось прочитать столбцы: {e}")


@app.post("/sqlite/tables")
def sqlite_tables(req: SqliteTablesRequest):
    import sqlite3
    path = _check_file(req.path)
    try:
        with sqlite3.connect(path) as con:
            rows = con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        return {"tables": [r[0] for r in rows]}
    except Exception as e:
        raise HTTPException(500, f"Не удалось прочитать базу: {e}")


# ------------------------------------------------------------------ статика

@app.get("/")
def index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"),
                        headers={"Cache-Control": "no-store"})


app.mount("/static", NoCacheStaticFiles(directory=WEB_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MODULE_PORT", "8200")))
