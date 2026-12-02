"""
Движок выполнения схем конструктора.

Схема (graph) — JSON:
{
  "nodes": [{"id": "n1", "type": "excel_read", "params": {...}, "x": 0, "y": 0}],
  "edges": [{"from": "n1", "to": "n2", "to_port": 0}]
}

Узлы исполняются в топологическом порядке. Данные между узлами —
pandas.DataFrame. Блоки-приёмники (sink) возвращают словарь с информацией
о записанном результате, остальные — DataFrame.

run_graph возвращает отчёт по каждому узлу: статус, число строк/столбцов,
превью (первые строки) или текст ошибки. Ошибка в узле останавливает
выполнение его потомков, остальные ветки дорабатывают.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd

from .blocks import BLOCKS

PREVIEW_ROWS = 20


class GraphError(ValueError):
    """Ошибка структуры схемы (до выполнения)."""


def _json_safe(obj: Any) -> Any:
    """
    Делает объект безопасным для JSON: NaN/inf -> None,
    numpy-скаляры -> обычные числа. Без этого json.dumps падает с
    «Out of range float values are not JSON compliant: nan».
    """
    import math

    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    try:
        import numpy as np
        if isinstance(obj, np.generic):
            return _json_safe(obj.item())
    except ImportError:
        pass
    return obj


def _validate(graph: Dict[str, Any]) -> None:
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    if not nodes:
        raise GraphError("Схема пуста: добавьте хотя бы один блок")
    ids = set()
    for n in nodes:
        nid, ntype = n.get("id"), n.get("type")
        if not nid or ntype not in BLOCKS:
            raise GraphError(f"Неизвестный блок: {ntype!r}")
        if nid in ids:
            raise GraphError(f"Дублируется id узла: {nid}")
        ids.add(nid)
    inputs_count: Dict[str, int] = {nid: 0 for nid in ids}
    for e in edges:
        frm, to = e.get("from"), e.get("to")
        if frm not in ids or to not in ids:
            raise GraphError("Связь ссылается на несуществующий блок")
        if frm == to:
            raise GraphError("Блок не может быть связан сам с собой")
        inputs_count[to] += 1
    for n in nodes:
        block = BLOCKS[n["type"]]
        got = inputs_count[n["id"]]
        if got > block.inputs:
            raise GraphError(f"У блока «{block.title}» входов: {block.inputs}, подключено: {got}")
        if block.inputs > 0 and got < block.inputs:
            raise GraphError(f"Блоку «{block.title}» нужно входов: {block.inputs}, подключено: {got}")
    # циклы
    if _has_cycle(nodes, edges):
        raise GraphError("В схеме есть цикл — поток данных должен идти в одну сторону")


def _has_cycle(nodes: List[Dict], edges: List[Dict]) -> bool:
    adj: Dict[str, List[str]] = {n["id"]: [] for n in nodes}
    for e in edges:
        adj[e["from"]].append(e["to"])
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {k: WHITE for k in adj}

    def visit(u: str) -> bool:
        color[u] = GRAY
        for v in adj[u]:
            if color[v] == GRAY or (color[v] == WHITE and visit(v)):
                return True
        color[u] = BLACK
        return False

    return any(color[u] == WHITE and visit(u) for u in adj)


def _topo_order(nodes: List[Dict], edges: List[Dict]) -> List[Dict]:
    indeg = {n["id"]: 0 for n in nodes}
    adj: Dict[str, List[str]] = {n["id"]: [] for n in nodes}
    for e in edges:
        adj[e["from"]].append(e["to"])
        indeg[e["to"]] += 1
    queue = [n for n in nodes if indeg[n["id"]] == 0]
    order, by_id = [], {n["id"]: n for n in nodes}
    while queue:
        n = queue.pop(0)
        order.append(n)
        for v in adj[n["id"]]:
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(by_id[v])
    return order


def _preview(df: pd.DataFrame) -> Dict[str, Any]:
    head = df.head(PREVIEW_ROWS)
    return {
        "rows": int(len(df)),
        "cols": int(df.shape[1]),
        "columns": [str(c) for c in df.columns],
        "preview": head.astype(object).where(pd.notna(head), None).astype(str).values.tolist(),
    }


def run_graph(graph: Dict[str, Any]) -> Dict[str, Any]:
    """
    Выполняет схему. Не бросает исключений наружу —
    все ошибки возвращаются в отчёте по узлам.
    """
    report: Dict[str, Any] = {"ok": True, "nodes": {}, "error": None}
    try:
        _validate(graph)
    except GraphError as e:
        report.update(ok=False, error=str(e))
        return report

    edges = graph.get("edges") or []
    incoming: Dict[str, List[Dict]] = {}
    for e in edges:
        incoming.setdefault(e["to"], []).append(e)

    outputs: Dict[str, Any] = {}          # id узла -> DataFrame | dict (sink)
    failed: set[str] = set()              # узлы с ошибкой или сломанным входом

    for node in _topo_order(graph.get("nodes") or [], edges):
        nid, ntype = node["id"], node["type"]
        block = BLOCKS[ntype]
        params = node.get("params") or {}

        deps = incoming.get(nid, [])
        if any(d["from"] in failed for d in deps):
            failed.add(nid)
            report["nodes"][nid] = {"status": "skipped",
                                    "error": "Один из входов завершился с ошибкой"}
            continue
        try:
            args = [outputs[d["from"]] for d in sorted(deps, key=lambda d: d.get("to_port", 0))]
            result = block.run(params, *args)
            outputs[nid] = result
            if isinstance(result, pd.DataFrame):
                info: Dict[str, Any] = {"status": "ok", **_preview(result)}
            else:
                info = {"status": "ok", **{k: v for k, v in (result or {}).items()}}
            report["nodes"][nid] = info
        except Exception as e:  # noqa: BLE001 — ошибку показываем пользователю как есть
            failed.add(nid)
            report["ok"] = False
            report["nodes"][nid] = {"status": "error",
                                    "error": f"{type(e).__name__}: {e}"}

    if failed and report["ok"]:
        report["ok"] = False
    return _json_safe(report)


def graph_summary(graph: Dict[str, Any]) -> str:
    """Короткое описание схемы для статус-строки палитры."""
    n = len(graph.get("nodes") or [])
    return f"блоков: {n}"
