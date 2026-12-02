/* Конструктор отчётов — логика интерфейса.
   Модель: graph = { nodes: [{id, type, params, x, y}], edges: [{from, to, to_port}] } */
"use strict";

/* Метка сборки интерфейса — index.html сверяет её, чтобы вычистить старый кэш */
window.RPC_BUILD = "2026-12-02.7";

const api = (path, opts) => fetch(path, opts).then(async r => {
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
});
const post = (path, body) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

const CAT_NAMES = { source: "Источник", logic: "Логика", sink: "Приёмник" };
const PORT_LABELS = {
  compare: ["Л — левая таблица", "П — правая таблица"],
  lookup: ["Л — левая таблица", "П — правая таблица"],
};

let BLOCKS = {};            // type -> описание блока
let graph = { nodes: [], edges: [] };
let selectedId = null;
let selectedEdge = null;    // {from, to, to_port}
let runReport = null;       // последний отчёт о выполнении
let nodeSeq = 1;

const $ = s => document.querySelector(s);
const canvas = $("#canvas");
const edgesSvg = $("#edges");

/* ------------------------------------------------------------ инициализация */

async function init() {
  const data = await api("/blocks");
  data.blocks.forEach(b => BLOCKS[b.type] = b);
  renderPalette();
  bindToolbar();
  try { bindHelp(); } catch (e) { console.error("help init:", e); }
  document.addEventListener("keydown", onDeleteKey);
  canvas.addEventListener("mousedown", e => {
    if (e.target === canvas) selectNode(null);
  });
  refreshPipelineList();
  // метка сборки — чтобы было видно, что загружена свежая версия
  api("/health").then(h => {
    const el = $("#build");
    if (el) el.textContent = "build " + (h.build || "?");
  }).catch(() => {});
}

function renderPalette() {
  const host = $("#block-list");
  host.innerHTML = "";
  Object.values(BLOCKS).forEach(b => {
    const el = document.createElement("div");
    el.className = `block-item ${b.category}`;
    el.innerHTML = `<span class="cat">${CAT_NAMES[b.category] || b.category}</span>${b.title}`;
    el.title = b.description || "";
    el.onclick = () => addNode(b.type);
    host.appendChild(el);
  });
}

/* ------------------------------------------------------------ узлы и связи */

function addNode(type, x, y) {
  const id = "n" + nodeSeq++;
  const params = {};
  (BLOCKS[type].params || []).forEach(p => params[p.name] = p.default);
  graph.nodes.push({
    id, type, params,
    x: x ?? (80 + (graph.nodes.length % 5) * 40),
    y: y ?? (80 + (graph.nodes.length % 5) * 40),
  });
  renderNode(graph.nodes[graph.nodes.length - 1]);
  selectNode(id);
}

function nodeEl(id) { return canvas.querySelector(`.node[data-id="${id}"]`); }

function renderNode(node) {
  const b = BLOCKS[node.type];
  const el = document.createElement("div");
  el.className = `node ${b.category}`;
  el.dataset.id = node.id;
  el.style.left = node.x + "px";
  el.style.top = node.y + "px";

  const head = document.createElement("div");
  head.className = "head";
  head.innerHTML = `<span>${b.title}</span><span class="close" title="Удалить блок">✕</span>`;
  head.querySelector(".close").onclick = ev => { ev.stopPropagation(); removeNode(node.id); };
  el.appendChild(head);

  const body = document.createElement("div");
  body.className = "body";
  body.textContent = shortParams(node);
  el.appendChild(body);

  // порты
  for (let i = 0; i < b.inputs; i++) {
    const p = document.createElement("div");
    p.className = "port in";
    p.style.top = (34 + i * 18) + "px";
    const labels = PORT_LABELS[node.type];
    if (labels) p.innerHTML = `<span class="plabel">${labels[i] || ""}</span>`;
    p.dataset.port = i;
    p.title = "Клик вне протяжки связи — удалить связь с этого входа";
    // mousedown гасим, чтобы клик по точке не начинал перетаскивание блока;
    // если связь не протягивается — клик по входу удаляет существующую связь
    p.addEventListener("mousedown", ev => {
      ev.stopPropagation();
      if (connecting) return;
      const idx = graph.edges.findIndex(e => e.to === node.id && (e.to_port || 0) === i);
      if (idx >= 0) {
        graph.edges.splice(idx, 1);
        selectedEdge = null;
        redrawEdges();
        setStatus("Связь удалена");
      }
    });
    // mouseup без stopPropagation: документный обработчик завершит протяжку
    p.addEventListener("mouseup", () => { if (connecting) finishConnect(node.id, i); });
    el.appendChild(p);
  }
  if (b.category !== "sink") {
    const p = document.createElement("div");
    p.className = "port out";
    p.style.top = "34px";
    p.addEventListener("mousedown", ev => { ev.stopPropagation(); startConnect(node.id, ev); });
    el.appendChild(p);
  }

  el.addEventListener("mousedown", ev => startDrag(node.id, ev));
  el.addEventListener("click", () => selectNode(node.id));
  canvas.appendChild(el);
}

function shortParams(node) {
  const p = node.params || {};
  switch (node.type) {
    case "excel_read": return p.path ? `📄 ${basename(p.path)}${p.sheet ? " · " + p.sheet : ""}` : "файл не задан";
    case "sqlite_read": return p.db_path ? `🗄 ${basename(p.db_path)}${p.table ? " · " + p.table : ""}` : "база не задана";
    case "filter": return p.column ? `${p.column} ${p.op} ${p.value ?? ""}` : "условие не задано";
    case "compare": return p.key ? `по «${p.key}», ${p.mode}` : "ключ не задан";
    case "lookup": return p.column ? `«${p.column}» в «${p.in_column || "?"}» · ${p.mode}` : "столбцы не заданы";
    case "excel_write": return p.path ? `💾 ${basename(p.path)}` : "куда писать?";
    case "sqlite_write": return p.db_path ? `💾 ${basename(p.db_path)}${p.table ? " · " + p.table : ""}` : "куда писать?";
    default: return "";
  }
}

function basename(path) {
  return String(path).split(/[\\/]/).pop();
}

function refreshNodeBody(node) {
  const body = nodeEl(node.id)?.querySelector(".body");
  if (body) body.textContent = shortParams(node);
}

function removeNode(id) {
  graph.edges = graph.edges.filter(e => e.from !== id && e.to !== id);
  graph.nodes = graph.nodes.filter(n => n.id !== id);
  nodeEl(id)?.remove();
  if (selectedId === id) selectNode(null);
  redrawEdges();
}

/* ---------- перетаскивание узлов ---------- */

function startDrag(id, ev) {
  // защита: перетаскивание никогда не начинается с портов (точек связи)
  if (ev.target.closest && ev.target.closest(".port")) return;
  const node = graph.nodes.find(n => n.id === id);
  if (!node) return;
  const sx = ev.clientX - node.x, sy = ev.clientY - node.y;
  const move = e2 => {
    node.x = Math.max(0, e2.clientX - sx);
    node.y = Math.max(0, e2.clientY - sy);
    const el = nodeEl(id);
    el.style.left = node.x + "px";
    el.style.top = node.y + "px";
    redrawEdges();
  };
  const up = () => {
    document.removeEventListener("mousemove", move);
    document.removeEventListener("mouseup", up);
  };
  document.addEventListener("mousemove", move);
  document.addEventListener("mouseup", up);
}

/* ---------- соединение портов ---------- */

let connecting = null; // {from, line}

function startConnect(fromId, ev) {
  const from = portPos(fromId, "out");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
  line.setAttribute("stroke", "#4f8cff");
  line.setAttribute("stroke-width", "2");
  line.setAttribute("fill", "none");
  edgesSvg.appendChild(line);
  connecting = { from: fromId, line };

  const move = e2 => {
    const pt = svgPoint(e2);
    line.setAttribute("d", edgePath(from.x, from.y, pt.x, pt.y));
  };
  const up = () => {
    document.removeEventListener("mousemove", move);
    document.removeEventListener("mouseup", up);
    if (connecting) { connecting.line.remove(); connecting = null; }
  };
  document.addEventListener("mousemove", move);
  document.addEventListener("mouseup", up);
}

function finishConnect(toId, toPort) {
  if (!connecting) return;
  const fromId = connecting.from;
  if (fromId === toId) return;
  const b = BLOCKS[graph.nodes.find(n => n.id === toId).type];
  if (toPort >= b.inputs) return;
  // один вход — одна связь: старую в этот порт заменяем
  graph.edges = graph.edges.filter(e => !(e.to === toId && e.to_port === toPort));
  graph.edges.push({ from: fromId, to: toId, to_port: toPort });
  redrawEdges();
}

function svgPoint(ev) {
  const r = edgesSvg.getBoundingClientRect();
  return { x: ev.clientX - r.left, y: ev.clientY - r.top };
}

function portPos(nodeId, kind, portIndex = 0) {
  const node = graph.nodes.find(n => n.id === nodeId);
  if (!node) return { x: 0, y: 0 };
  return kind === "out"
    ? { x: node.x + 180, y: node.y + 34 + 6 }
    : { x: node.x, y: node.y + 34 + portIndex * 18 + 6 };
}

function edgePath(x1, y1, x2, y2) {
  const dx = Math.max(40, Math.abs(x2 - x1) / 2);
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}

function redrawEdges() {
  edgesSvg.querySelectorAll("path").forEach(p => p.remove());
  graph.edges.forEach(e => {
    const a = portPos(e.from, "out");
    const b = portPos(e.to, "in", e.to_port || 0);
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", edgePath(a.x, a.y, b.x, b.y));
    const sel = selectedEdge && selectedEdge.from === e.from &&
      selectedEdge.to === e.to && (selectedEdge.to_port || 0) === (e.to_port || 0);
    p.setAttribute("stroke", sel ? "#ff9f43" : "#6c6f7d");
    p.setAttribute("stroke-width", sel ? "3" : "2");
    p.setAttribute("fill", "none");
    p.addEventListener("click", ev => {
      ev.stopPropagation();
      selectedEdge = { ...e };
      selectNode(null, true);
      redrawEdges();
      setStatus("Связь выбрана — Delete удалит её");
    });
    edgesSvg.appendChild(p);
  });
}

function onDeleteKey(ev) {
  if (ev.key !== "Delete") return;
  if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement?.tagName)) return;
  if (selectedEdge) {
    const se = selectedEdge;
    graph.edges = graph.edges.filter(e =>
      !(e.from === se.from && e.to === se.to && (e.to_port || 0) === (se.to_port || 0)));
    selectedEdge = null;
    redrawEdges();
  } else if (selectedId) {
    removeNode(selectedId);
  }
}

/* ------------------------------------------------------------ выбор узла */

function selectNode(id, keepEdge) {
  selectedId = id;
  if (!keepEdge) selectedEdge = null;
  canvas.querySelectorAll(".node").forEach(el =>
    el.classList.toggle("selected", el.dataset.id === id));
  renderInspector();
}

function renderInspector() {
  const host = $("#params");
  const resHost = $("#node-result");
  resHost.innerHTML = "";
  const node = graph.nodes.find(n => n.id === selectedId);
  if (!node) {
    host.innerHTML = '<p class="hint">Выберите блок на поле.</p>';
    return;
  }
  const b = BLOCKS[node.type];
  host.innerHTML = "";
  (b.params || []).forEach(p => {
    const wrap = document.createElement("div");
    wrap.className = "param";
    const label = document.createElement("label");
    label.textContent = p.label;
    wrap.appendChild(label);

    let input;
    if (p.type === "bool") {
      input = document.createElement("input");
      input.type = "checkbox";
      input.checked = !!node.params[p.name];
      input.onchange = () => setParam(node, p.name, input.checked);
    } else if (p.type === "select") {
      input = document.createElement("select");
      p.options.forEach(o => {
        const opt = document.createElement("option");
        opt.value = o; opt.textContent = o;
        input.appendChild(opt);
      });
      input.value = node.params[p.name] ?? p.default;
      input.onchange = () => setParam(node, p.name, input.value);
    } else if (p.type === "file") {
      const row = document.createElement("div");
      row.className = "file-row";
      input = document.createElement("input");
      input.type = "text";
      input.value = node.params[p.name] ?? "";
      input.onchange = () => setParam(node, p.name, input.value);
      const btn = document.createElement("button");
      btn.textContent = "📂";
      btn.title = "Выбрать файл";
      btn.onclick = async () => {
        try {
          const mode = b.category === "sink" ? "save" : "open";
          const r = await post("/browse_file", { mode });
          if (r.path) {
            input.value = r.path;
            setParam(node, p.name, r.path);
            renderInspector(); // обновить списки листов/столбцов
          }
        } catch (e) { setStatus(e.message, true); }
      };
      input.addEventListener("change", () => renderInspector()); // обновить списки листов/столбцов
      row.append(input, btn);
      wrap.appendChild(row);
    } else {
      input = document.createElement("input");
      input.type = p.type === "number" ? "number" : "text";
      input.value = node.params[p.name] ?? "";
      input.onchange = () => setParam(node, p.name, input.value);
    }
    if (p.type !== "file" && input) wrap.appendChild(input);

    // выпадающий список листов для «Чтение Excel»
    if (input && node.type === "excel_read" && p.name === "sheet") {
      const dl = document.createElement("datalist");
      dl.id = "sheets-" + node.id;
      input.setAttribute("list", dl.id);
      wrap.appendChild(dl);
      loadSheetOptions(node, dl);
      input.addEventListener("focus", () => loadSheetOptions(node, dl));
    }

    // выпадающий список таблиц для «Чтение SQLite»
    if (input && node.type === "sqlite_read" && p.name === "table") {
      const dl = document.createElement("datalist");
      dl.id = "tables-" + node.id;
      input.setAttribute("list", dl.id);
      wrap.appendChild(dl);
      loadTableOptions(node, dl);
      input.addEventListener("focus", () => loadTableOptions(node, dl));
    }

    // выпадающий список столбцов из источника выше по схеме
    if (input && p.type === "column") {
      const dl = document.createElement("datalist");
      dl.id = "cols-" + node.id + "-" + p.name;
      input.setAttribute("list", dl.id);
      wrap.appendChild(dl);
      loadColumnOptions(node, dl);
      input.addEventListener("focus", () => loadColumnOptions(node, dl));
    }
    if (p.hint) {
      const hint = document.createElement("div");
      hint.className = "p-hint";
      hint.textContent = p.hint;
      wrap.appendChild(hint);
    }
    host.appendChild(wrap);
  });

  // результат последнего выполнения по этому узлу
  const res = runReport?.nodes?.[node.id];
  if (res) renderNodeResult(resHost, res);
}

function setParam(node, name, value) {
  node.params[name] = value;
  refreshNodeBody(node);
}

/* ---------- подсказки: листы и столбцы из источников ---------- */

function fillDatalist(dl, values) {
  dl.innerHTML = "";
  values.forEach(v => {
    const o = document.createElement("option");
    o.value = v;
    dl.appendChild(o);
  });
}

/** Источники выше по схеме (обход связей назад от узла). */
function upstreamSources(nodeId) {
  const byTo = {};
  graph.edges.forEach(e => { (byTo[e.to] = byTo[e.to] || []).push(e); });
  const seen = new Set(), out = [];
  const stack = [...(byTo[nodeId] || [])];
  while (stack.length) {
    const e = stack.shift();
    if (seen.has(e.from)) continue;
    seen.add(e.from);
    const n = graph.nodes.find(x => x.id === e.from);
    if (!n) continue;
    if (BLOCKS[n.type].category === "source") out.push(n);
    else stack.push(...(byTo[n.id] || []));
  }
  return out;
}

async function loadSheetOptions(node, dl) {
  if (!node.params.path) return;
  try {
    const r = await post("/excel/sheets", { path: node.params.path });
    fillDatalist(dl, r.sheets);
    const star = document.createElement("option");
    star.value = "*";
    star.textContent = "все листы";
    dl.prepend(star);
  } catch { /* файл ещё не выбран или не читается */ }
}

async function loadTableOptions(node, dl) {
  if (!node.params.db_path) return;
  try {
    const r = await post("/sqlite/tables", { path: node.params.db_path });
    fillDatalist(dl, r.tables);
  } catch { /* база ещё не выбрана или не читается */ }
}

async function loadColumnOptions(node, dl) {
  const sources = upstreamSources(node.id);
  if (!sources.length) return;
  const cols = [];
  for (const s of sources) {
    try {
      const r = await post("/columns_for", { type: s.type, params: s.params });
      r.columns.forEach(c => { if (!cols.includes(c)) cols.push(c); });
    } catch { /* источник не настроен — пропускаем */ }
  }
  fillDatalist(dl, cols);
}

function renderNodeResult(host, res) {
  host.innerHTML = "";
  const head = document.createElement("div");
  head.className = "res-head";
  if (res.status === "error" || res.status === "skipped") {
    head.style.color = "var(--error)";
    head.textContent = "Ошибка";
    host.appendChild(head);
    const pre = document.createElement("p");
    pre.className = "hint";
    pre.textContent = res.error || "";
    host.appendChild(pre);
    return;
  }
  head.textContent = res.rows !== undefined
    ? `Результат: ${res.rows} строк × ${res.cols} стлб.`
    : `Записано: ${res.rows ?? ""} строк${res.file ? " → " + basename(res.file) : ""}`;
  host.appendChild(head);

  if (res.columns && res.preview) {
    const table = document.createElement("table");
    const tr = document.createElement("tr");
    res.columns.forEach(c => {
      const th = document.createElement("th");
      th.textContent = c; th.title = c;
      tr.appendChild(th);
    });
    table.appendChild(tr);
    res.preview.forEach(row => {
      const tr = document.createElement("tr");
      row.forEach(v => {
        const td = document.createElement("td");
        td.textContent = v ?? ""; td.title = v ?? "";
        tr.appendChild(td);
      });
      table.appendChild(tr);
    });
    host.appendChild(table);
    if (res.rows > res.preview.length) {
      const more = document.createElement("p");
      more.className = "hint";
      more.textContent = `показаны первые ${res.preview.length} из ${res.rows}`;
      host.appendChild(more);
    }
  }
}

/* ------------------------------------------------------------ помощь */

const EXAMPLES = [
  {
    title: "Выгрузка с фильтром",
    desc: "Читаем Excel, оставляем нужные строки, пишем в новый файл. Самая простая схема — с неё стоит начать.",
    graph: {
      nodes: [
        { id: "n1", type: "excel_read", x: 60, y: 90,
          params: { path: "", sheet: "", has_header: true } },
        { id: "n2", type: "filter", x: 330, y: 90,
          params: { column: "", op: "=", value: "" } },
        { id: "n3", type: "excel_write", x: 600, y: 90,
          params: { path: "", sheet: "Итог", mode: "overwrite" } },
      ],
      edges: [
        { from: "n1", to: "n2", to_port: 0 },
        { from: "n2", to: "n3", to_port: 0 },
      ],
    },
  },
  {
    title: "Сверка Excel со справочником в SQLite",
    desc: "«Поиск в»: оставляем строки Excel, коды которых есть в таблице базы. Столбцы могут называться по-разному.",
    graph: {
      nodes: [
        { id: "n1", type: "excel_read", x: 60, y: 60,
          params: { path: "", sheet: "", has_header: true } },
        { id: "n2", type: "sqlite_read", x: 60, y: 240,
          params: { db_path: "", table: "", sql: "" } },
        { id: "n3", type: "lookup", x: 350, y: 140,
          params: { column: "", in_column: "", mode: "есть в правой" } },
        { id: "n4", type: "excel_write", x: 640, y: 140,
          params: { path: "", sheet: "Итог", mode: "overwrite" } },
      ],
      edges: [
        { from: "n1", to: "n3", to_port: 0 },
        { from: "n2", to: "n3", to_port: 1 },
        { from: "n3", to: "n4", to_port: 0 },
      ],
    },
  },
  {
    title: "Различия двух файлов",
    desc: "«Сравнение» по ключевому столбцу: что есть только в одном из файлов, пересечение или все различия.",
    graph: {
      nodes: [
        { id: "n1", type: "excel_read", x: 60, y: 60,
          params: { path: "", sheet: "", has_header: true } },
        { id: "n2", type: "excel_read", x: 60, y: 240,
          params: { path: "", sheet: "", has_header: true } },
        { id: "n3", type: "compare", x: 350, y: 140,
          params: { key: "", mode: "diff" } },
        { id: "n4", type: "excel_write", x: 640, y: 140,
          params: { path: "", sheet: "Различия", mode: "overwrite" } },
      ],
      edges: [
        { from: "n1", to: "n3", to_port: 0 },
        { from: "n2", to: "n3", to_port: 1 },
        { from: "n3", to: "n4", to_port: 0 },
      ],
    },
  },
];

const HELP_HTML = `
<h4>Как собрать схему</h4>
<ol>
  <li>Кликните блок в левой панели — он появится на поле.</li>
  <li>Потяните от <b>точки справа</b> одного блока к <b>точке слева</b> другого — это связь: по ней течёт таблица.</li>
  <li>Кликните блок и заполните параметры в правой панели. У полей с файлами есть кнопка 📂.</li>
  <li>Нажмите <b>▶ Выполнить</b>. Клик по блоку после выполнения покажет результат: строки и первые 20 записей.</li>
  <li>Введите имя и нажмите <b>Сохранить</b> — схема появится в палитре ReportPalette командой (после перезапуска палитры).</li>
</ol>

<h4>Управление</h4>
<ul>
  <li>Перемещение блока — перетаскивание за сам блок.</li>
  <li>Удалить блок или выбранную связь — клавиша <code>Delete</code>.</li>
  <li>Клик по точке входа (вне протяжки связи) — удалить связь с этого входа.</li>
  <li>У блоков с двумя входами точки подписаны: <code>Л</code> — левая таблица, <code>П</code> — правая.</li>
</ul>

<h4>Блоки</h4>
<table>
  <tr><th>Блок</th><th>Что делает</th><th>Приёмы</th></tr>
  <tr><td>Чтение Excel</td><td>Читает лист файла в таблицу</td>
      <td>Поле «Лист» пустое — первый лист; <code>*</code> — все листы склеиваются, имя листа попадает в столбец «Лист»</td></tr>
  <tr><td>Чтение SQLite</td><td>Читает таблицу или SQL-запрос</td>
      <td>Если заполнен «SQL-запрос», он выполняется вместо чтения таблицы</td></tr>
  <tr><td>Фильтр</td><td>Оставляет строки по условию</td>
      <td>Условия <code>Null</code>/<code>не Null</code> — проверка на пустоту; значение <code>NULL</code> в <code>=</code> и <code>!=</code> — то же самое</td></tr>
  <tr><td>Сравнение</td><td>Две таблицы по <b>одинаковому</b> ключевому столбцу</td>
      <td>Режимы: пересечение, только в левой/правой, все различия</td></tr>
  <tr><td>Поиск в</td><td>Строки левой таблицы, значения столбца которых есть/нет в столбце правой — аналог ВПР</td>
      <td>Имена столбцов могут различаться — в этом отличие от «Сравнения»</td></tr>
  <tr><td>Запись Excel</td><td>Пишет таблицу в файл</td>
      <td><code>overwrite</code> перезаписывает файл целиком (исходные данные пропадут!); <code>append_sheet</code> — добавляет/заменяет лист в существующем файле</td></tr>
  <tr><td>Запись SQLite</td><td>Пишет таблицу в базу</td>
      <td><code>replace</code> — пересоздать таблицу, <code>append</code> — дописать, <code>fail</code> — ошибка, если таблица есть</td></tr>
</table>

<h4>Готовые примеры</h4>
<p>Нажмите «Вставить на поле» — схема появится на холсте, останется указать свои файлы и столбцы.</p>
<div id="help-examples"></div>
`;

function bindHelp() {
  const overlay = $("#help-overlay");
  $("#help-body").innerHTML = HELP_HTML;

  const host = $("#help-examples");
  EXAMPLES.forEach((ex, i) => {
    const card = document.createElement("div");
    card.className = "example-card";
    card.innerHTML = `<div><div class="ex-title">${ex.title}</div><div class="ex-desc">${ex.desc}</div></div>`;
    const btn = document.createElement("button");
    btn.textContent = "Вставить на поле";
    btn.onclick = () => {
      if (graph.nodes.length && !confirm("Пример заменит текущую схему на поле. Продолжить?")) return;
      overlay.classList.remove("open");
      loadExample(ex);
    };
    card.appendChild(btn);
    host.appendChild(card);
  });

  $("#btn-help").onclick = () => overlay.classList.add("open");
  $("#help-close").onclick = () => overlay.classList.remove("open");
  overlay.addEventListener("mousedown", e => {
    if (e.target === overlay) overlay.classList.remove("open");
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") overlay.classList.remove("open");
  });
}

function loadExample(ex) {
  graph = JSON.parse(JSON.stringify(ex.graph));
  nodeSeq = graph.nodes.length + 1;
  runReport = null;
  canvas.innerHTML = "";
  graph.nodes.forEach(renderNode);
  redrawEdges();
  selectNode(null);
  $("#pipeline-name").value = "";
  setStatus(`Пример «${ex.title}» — укажите свои файлы и столбцы в параметрах блоков`);
}

/* ------------------------------------------------------------ тулбар */

function bindToolbar() {
  $("#btn-new").onclick = () => {
    if (!confirm("Очистить поле? Несохранённая схема будет потеряна.")) return;
    graph = { nodes: [], edges: [] };
    runReport = null;
    $("#pipeline-name").value = "";
    canvas.innerHTML = "";
    redrawEdges();
    selectNode(null);
    setStatus("Новая схема");
  };

  $("#btn-save").onclick = savePipeline;
  $("#btn-delete").onclick = deletePipeline;
  $("#btn-run").onclick = runPipeline;

  $("#pipeline-list").onchange = async ev => {
    const name = ev.target.value;
    ev.target.value = "";
    if (!name) return;
    try {
      const data = await api("/pipelines/" + encodeURIComponent(name));
      loadGraph(name, data.graph);
    } catch (e) { setStatus(e.message, true); }
  };
}

async function refreshPipelineList() {
  try {
    const data = await api("/pipelines");
    const sel = $("#pipeline-list");
    sel.innerHTML = '<option value="">— открыть —</option>';
    data.pipelines.forEach(p => {
      const opt = document.createElement("option");
      opt.value = p.name;
      opt.textContent = `${p.name} (${p.nodes})`;
      sel.appendChild(opt);
    });
  } catch { /* сервис только запустился */ }
}

function loadGraph(name, g) {
  graph = { nodes: g.nodes || [], edges: g.edges || [] };
  nodeSeq = graph.nodes.reduce((m, n) => {
    const k = parseInt(String(n.id).replace(/\D/g, ""), 10);
    return isNaN(k) ? m : Math.max(m, k + 1);
  }, 1);
  runReport = null;
  canvas.innerHTML = "";
  graph.nodes.forEach(renderNode);
  redrawEdges();
  selectNode(null);
  $("#pipeline-name").value = name;
  setStatus(`Открыта схема «${name}»`);
}

async function savePipeline() {
  const name = $("#pipeline-name").value.trim();
  if (!name) { setStatus("Введите имя схемы", true); $("#pipeline-name").focus(); return; }
  try {
    await post("/pipelines", { name, graph });
    setStatus(`Схема «${name}» сохранена. В палитре появится после её перезапуска.`, false, true);
    refreshPipelineList();
  } catch (e) { setStatus(e.message, true); }
}

async function deletePipeline() {
  const name = $("#pipeline-name").value.trim();
  if (!name) { setStatus("Введите имя схемы для удаления", true); return; }
  if (!confirm(`Удалить сохранённую схему «${name}»?`)) return;
  try {
    await fetch("/pipelines/" + encodeURIComponent(name), { method: "DELETE" })
      .then(async r => { if (!r.ok) throw new Error((await r.json()).detail || "Ошибка"); });
    setStatus(`Схема «${name}» удалена`);
    refreshPipelineList();
  } catch (e) { setStatus(e.message, true); }
}

async function runPipeline() {
  const btn = $("#btn-run");
  btn.disabled = true;
  setStatus("Выполняется…");
  try {
    const report = await post("/run_pipeline", { name: $("#pipeline-name").value.trim() || null, graph });
    runReport = report;
    // подсветка узлов
    graph.nodes.forEach(n => {
      const el = nodeEl(n.id);
      const st = report.nodes[n.id]?.status;
      el.classList.toggle("error", st === "error" || st === "skipped");
      el.classList.toggle("done", st === "ok");
      if (st === "ok") {
        const r = report.nodes[n.id];
        const body = el.querySelector(".body");
        if (r.rows !== undefined) {
          body.innerHTML = "";
          body.append(shortParams(n), document.createElement("br"));
          const span = document.createElement("span");
          span.className = "stat";
          span.textContent = `→ ${r.rows} строк`;
          body.appendChild(span);
        }
      }
    });
    const errors = Object.values(report.errors || {});
    if (report.ok) {
      const files = (report.written_files || []).map(basename).join(", ");
      setStatus(files ? `Готово. Записано: ${files}` : "Готово.", false, true);
    } else {
      setStatus("Ошибка: " + (report.error || errors[0] || "см. блоки"), true);
    }
    renderInspector();
  } catch (e) {
    setStatus(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

function setStatus(text, isErr, isOk) {
  const el = $("#status");
  el.textContent = text;
  el.className = isErr ? "err" : isOk ? "ok" : "";
}

init().catch(e => setStatus("Сервис модуля не отвечает: " + e.message, true));
