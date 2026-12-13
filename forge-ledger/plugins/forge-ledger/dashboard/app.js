"use strict";

// 허브 DB를 읽는 작업판. 외부에서 온 문자열(작업 제목·문서 제목·PR 제목 등)은 textContent로만 넣는다.
const REFRESH_MS = 60000;
const SVG_NS = "http://www.w3.org/2000/svg";
const EMPTY_TEXT = "등록된 저장소 없음 — ledger sync로 등록하세요";
const PRI_KO = { urgent: "긴급", high: "높음", medium: "보통", low: "낮음", none: "없음" };
const STATE_KO = { started: "진행 중", unstarted: "미착수", completed: "완료", canceled: "취소", backlog: "백로그" };
const DONE_STATES = ["completed", "canceled"];
// 수집 상태 → [색 클래스, 아이콘]
const SOURCE_TONES = {
  ok: ["ok", "ready"],
  stale: ["warn", "alert"],
  partial: ["warn", "alert"],
  skipped: ["warn", "alert"],
  failed: ["bad", "alert"],
  never: ["dim", "clock"],
  running: ["dim", "clock"],
};
const CI_TEXT = { success: ["ok", "ready", "통과"], failure: ["bad", "alert", "실패"], pending: ["warn", "clock", "진행 중"], other: ["dim", "clock", "끝남"] };
const GRAPH = { boxW: 168, boxH: 50, rowGap: 14, colMin: 48, titleMax: 14 };
const LANES = [
  { key: "started", name: "진행 중", icon: "play", tone: "ok" },
  { key: "ready", name: "바로 시작 가능", icon: "ready", tone: "" },
  { key: "blocked", name: "막힘", icon: "block", tone: "bad" },
];

const state = { repos: [], repo: null, board: null, sel: "", traceSeq: 0 };

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined && text !== null) {
    node.textContent = String(text);
  }
  return node;
}

function svgEl(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    node.setAttribute(name, String(value));
  }
  return node;
}

function icon(name, tone) {
  const svg = svgEl("svg", { class: tone ? `i ${tone}` : "i", "aria-hidden": "true" });
  svg.append(svgEl("use", { href: `#i-${name}` }));
  return svg;
}

// 아이콘과 글을 한 줄에 둔다.
function withIcon(tag, className, name, tone, text) {
  const node = el(tag, className);
  node.append(icon(name, tone), document.createTextNode(text));
  return node;
}

function ago(seconds) {
  if (seconds === null || seconds === undefined) {
    return "";
  }
  if (seconds < 60) {
    return "방금";
  }
  if (seconds < 3600) {
    return `${Math.floor(seconds / 60)}분 전`;
  }
  if (seconds < 86400) {
    return `${Math.floor(seconds / 3600)}시간 전`;
  }
  return `${Math.floor(seconds / 86400)}일 전`;
}

function secondsSince(stamp, now) {
  const then = Date.parse(stamp);
  return Number.isNaN(then) ? null : Math.max(0, Math.round((now - then) / 1000));
}

function repoApi(repo, tail) {
  return `/api/v1/repos/${encodeURIComponent(repo.owner)}/${encodeURIComponent(repo.name)}/${tail}`;
}

function usesMergeRequests(board) {
  return board.sources.some((source) => source.source === "gitlab");
}

function allCards(board) {
  return LANES.flatMap((lane) => board.lanes[lane.key]);
}

function findCard(code) {
  return state.board ? allCards(state.board).find((card) => card.code === code) : undefined;
}

function openBlockers(card) {
  return card.blockers.filter((row) => row.open);
}

function docChanges(card) {
  return card.docs.filter((doc) => doc.changed);
}

// --- 왼쪽 사이드바 ---

function drawSide() {
  const repos = $("repos");
  repos.replaceChildren(
    ...state.repos.map((repo) => {
      const button = el("button", "repo");
      button.type = "button";
      button.dataset.repo = repo.repo;
      button.setAttribute("aria-current", String(state.repo !== null && repo.repo === state.repo.repo));
      button.append(icon("repo"), document.createTextNode(repo.repo), el("span", "n", repo.open_work));
      return button;
    }),
  );
  const board = state.board;
  const now = board ? Date.parse(board.generated_at) : Date.now();
  const synced = board && board.last_sync_at ? ago(secondsSince(board.last_sync_at, now)) : "수집 전";
  $("synced").textContent = board && board.last_sync_at ? `마지막 수집 ${synced}` : synced;
  $("sources").replaceChildren(
    ...(board ? board.sources : []).map((source) => {
      const [tone, name] = SOURCE_TONES[source.state] || SOURCE_TONES.never;
      const row = el("div", "src");
      const since = source.last_ok_at ? ` · ${ago(secondsSince(source.last_ok_at, now))}` : "";
      const status = el("span", `st ${tone}`, `${source.label}${since}`);
      status.title = source.last_ok_at ? `마지막 성공 ${source.last_ok_at}` : "성공한 수집 없음";
      row.append(icon(name, tone), el("span", "nm", source.name), status);
      return row;
    }),
  );
}

// --- 머리·숫자 타일 ---

function drawHead() {
  const board = state.board;
  $("title").textContent = board ? board.repo : "작업판";
  document.title = board ? `${board.repo} · forge-ledger 작업판` : "forge-ledger 작업판";
  const notes = $("notes");
  if (!board) {
    $("headline").textContent = state.repos.length ? "불러오는 중" : EMPTY_TEXT;
    notes.replaceChildren();
    return;
  }
  const failing = board.sources.filter((source) => source.state !== "ok" && source.state !== "running").map((source) => `${source.name} ${source.label}`);
  const parts = [`바로 시작 가능 ${board.lanes.ready.length}건`, `막힘 ${board.lanes.blocked.length}건`, ...failing];
  $("headline").textContent = parts.join(" · ");
  const lines = [...board.warnings];
  if (board.unlisted > 0) {
    lines.push(`그 밖의 미착수 ${board.unlisted}건(보류·하위 작업이 있는 상위 작업·관계 미수집)은 세 칸에 넣지 않았습니다`);
  }
  notes.replaceChildren(...lines.map((line) => el("p", "note", line)));
}

function kpi(value, iconName, tone, label) {
  const node = el("div", "kpi");
  node.append(el("b", "", value), withIcon("span", "", iconName, tone, label));
  return node;
}

function drawKpis() {
  const board = state.board;
  if (!board) {
    $("kpis").replaceChildren();
    return;
  }
  const stats = board.stats;
  const review = stats.review_prs;
  const oldest = review.oldest_days === null ? "" : ` · 최장 ${review.oldest_days}일`;
  $("kpis").replaceChildren(
    kpi(stats.started, "play", "ok", "진행 중"),
    kpi(stats.doc_changes, "doc", stats.doc_changes ? "warn" : "", "고정 문서 변경"),
    kpi(review.count, "pr", "", `${usesMergeRequests(board) ? "리뷰 대기 MR" : "리뷰 대기 PR"}${oldest}`),
    kpi(stats.ci_failures, "alert", stats.ci_failures ? "bad" : "", `CI 실패 · 최근 ${stats.ci_window}회`),
  );
}

// --- 작업판 ---

function chip(tone, iconName, text, hint) {
  const node = withIcon("span", `chip ${tone}`, iconName, "", text);
  if (hint) {
    node.title = hint;
  }
  return node;
}

function cardChips(card) {
  const chips = [];
  for (const doc of docChanges(card)) {
    chips.push(chip("warn", "doc", `문서 @${doc.pinned}→@${doc.latest}`, `${doc.title || doc.url_id} 고정판이 최신판과 다름`));
  }
  if (card.idle) {
    chips.push(chip("warn", "clock", "오래 멈춤", "Plane 항목이 24시간 넘게 갱신되지 않음"));
  }
  const open = openBlockers(card);
  if (open.length) {
    chips.push(chip("bad", "block", open.map((row) => row.code + (row.known ? "" : "?")).join(" · "), "끝나지 않은 선행(?는 허브에 없는 작업)"));
  } else if (card.label_blocked) {
    chips.push(chip("bad", "block", "막힘 라벨", "blocked 라벨이 붙어 있고 선행 작업은 없음"));
  }
  return chips;
}

function cardMeta(card) {
  const meta = el("div", "meta");
  if (card.state === "started" && card.updated_age_s !== null) {
    meta.append(withIcon("span", "", "clock", "", `갱신 ${ago(card.updated_age_s)}`));
  } else if (card.state !== "started") {
    meta.append(withIcon("span", "", "doc", "", `문서 ${card.docs.length}`));
  }
  for (const pull of card.pulls) {
    const [tone, , text] = CI_TEXT[pull.ci] || ["dim", "", ""];
    meta.append(withIcon("span", tone, "pr", "", `#${pull.number}${pull.ci ? ` CI ${text}` : ""}`));
  }
  return meta;
}

function drawCard(card) {
  const button = el("button", card.idle ? "card idle" : "card");
  button.type = "button";
  button.dataset.code = card.code;
  button.setAttribute("aria-pressed", String(card.code === state.sel));
  const row = el("div", "row");
  const pri = el("span", "pri");
  if (card.priority === "urgent" || card.priority === "high") {
    pri.append(icon("arrow-up", "warn"));
  }
  pri.append(document.createTextNode(PRI_KO[card.priority] || ""));
  row.append(el("span", "code", card.code), pri);
  button.append(row, el("span", "t", card.title), cardMeta(card));
  const chips = cardChips(card);
  if (chips.length) {
    const wrap = el("div");
    wrap.append(...chips);
    button.append(wrap);
  }
  return button;
}

function drawBoard() {
  const board = state.board;
  if (!board) {
    $("board").replaceChildren();
    return;
  }
  $("board").replaceChildren(
    ...LANES.map((lane) => {
      const cards = board.lanes[lane.key];
      const section = el("section", "lane");
      section.setAttribute("aria-label", lane.name);
      const heading = el("h2");
      heading.append(icon(lane.icon, lane.tone), document.createTextNode(lane.name), el("span", "c", cards.length));
      section.append(heading, ...(cards.length ? cards.map(drawCard) : [el("p", "empty", "없음")]));
      return section;
    }),
  );
}

// --- 선후 관계 그래프 ---

function graphDepths(nodes, edges) {
  const before = {};
  for (const edge of edges) {
    (before[edge.to] = before[edge.to] || []).push(edge.from);
  }
  const depth = {};
  const visit = (code, path) => {
    if (depth[code] !== undefined) {
      return depth[code];
    }
    if (path.has(code)) {
      return 0; // 순환 관계는 더 깊이 따라가지 않는다
    }
    path.add(code);
    const parents = before[code] || [];
    depth[code] = parents.length ? 1 + Math.max(...parents.map((parent) => visit(parent, path))) : 0;
    path.delete(code);
    return depth[code];
  };
  nodes.forEach((node) => visit(node.code, new Set()));
  return depth;
}

function nodeIcon(node) {
  if (node.lane === "started") {
    return ["play", "run"];
  }
  if (node.lane === "blocked") {
    return ["block", "blocked"];
  }
  if (node.lane === "") {
    return ["clock", "hold"]; // 세 칸에 넣지 않은 미착수 작업(보류·상위 작업·관계 미수집)
  }
  return node.lane === "done" ? ["done", "done"] : ["ready", "ready"];
}

function marker(id, tone) {
  const mk = svgEl("marker", { id, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto" });
  mk.append(svgEl("path", { d: "M0,0L10,5L0,10z", class: tone }));
  return mk;
}

function drawGraph() {
  const svg = $("g");
  const graph = state.board ? state.board.graph : { nodes: [], edges: [] };
  $("legend-hold").hidden = !graph.nodes.some((node) => node.lane === "");
  $("legend-done").hidden = !graph.nodes.some((node) => node.lane === "done");
  if (!graph.nodes.length) {
    svg.replaceChildren();
    svg.setAttribute("height", 0);
    return;
  }
  const { boxW, boxH, rowGap, colMin } = GRAPH;
  const linkedCodes = new Set(graph.edges.flatMap((edge) => [edge.from, edge.to]));
  const linked = graph.nodes.filter((node) => linkedCodes.has(node.code));
  const loose = graph.nodes.filter((node) => !linkedCodes.has(node.code));
  const depth = graphDepths(linked, graph.edges);
  const cols = {};
  linked.forEach((node) => (cols[depth[node.code]] = cols[depth[node.code]] || []).push(node));
  const colCount = Math.max(1, Object.keys(cols).length);
  const width = Math.max(svg.parentElement.clientWidth, colCount * (boxW + colMin));
  const gap = (width - boxW * colCount) / colCount;
  const linkedRows = Math.max(0, ...Object.values(cols).map((list) => list.length));
  const pos = {};
  Object.keys(cols)
    .sort((a, b) => Number(a) - Number(b))
    .forEach((key, col) =>
      cols[key].forEach((node, row) => {
        pos[node.code] = { x: gap / 2 + col * (boxW + gap), y: 6 + row * (boxH + rowGap) };
      }),
    );
  // 선후 관계가 없는 작업은 아래에 여러 줄로 모아 그래프가 길어지지 않게 한다.
  const perRow = Math.max(1, Math.floor((width - 12) / (boxW + colMin / 2)));
  const looseTop = linkedRows ? 6 + linkedRows * (boxH + rowGap) + rowGap : 6;
  loose.forEach((node, index) => {
    pos[node.code] = { x: 6 + (index % perRow) * (boxW + colMin / 2), y: looseTop + Math.floor(index / perRow) * (boxH + rowGap) };
  });
  const height = Math.max(...Object.values(pos).map((at) => at.y)) + boxH + 10;
  svg.setAttribute("width", width);
  svg.setAttribute("height", height);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const defs = svgEl("defs");
  defs.append(marker("mk-bad", "mk-bad"), marker("mk-done", "mk-done"));
  const edges = graph.edges
    .filter((edge) => pos[edge.from] && pos[edge.to])
    .map((edge) => {
      const a = pos[edge.from];
      const b = pos[edge.to];
      const x1 = a.x + boxW;
      const y1 = a.y + boxH / 2;
      const x2 = b.x - 4;
      const y2 = b.y + boxH / 2;
      const mid = (x1 + x2) / 2;
      return svgEl("path", {
        class: edge.done ? "edge done" : "edge",
        d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`,
        "marker-end": `url(#${edge.done ? "mk-done" : "mk-bad"})`,
      });
    });
  const nodes = graph.nodes.map((node) => drawNode(node, pos[node.code]));
  svg.replaceChildren(defs, ...edges, ...nodes);
}

function drawNode(node, at) {
  const { boxW, boxH, titleMax } = GRAPH;
  const [name, tone] = nodeIcon(node);
  const classes = ["node", node.lane === "done" ? "done" : "", node.code === state.sel ? "on" : ""].filter(Boolean);
  const group = svgEl("g", { class: classes.join(" "), tabindex: 0, role: "button", "aria-label": `${node.code} ${node.title}`, "data-code": node.code });
  const title = node.title.length > titleMax ? `${node.title.slice(0, titleMax - 1)}…` : node.title;
  const code = svgEl("text", { class: "nc", x: at.x + 30, y: at.y + 20 });
  code.textContent = node.code;
  const text = svgEl("text", { class: "nt", x: at.x + 10, y: at.y + 40 });
  text.textContent = title;
  const hint = svgEl("title");
  hint.textContent = `${node.code} ${node.title}`;
  group.append(
    hint,
    svgEl("rect", { x: at.x, y: at.y, width: boxW, height: boxH, rx: 8 }),
    svgEl("use", { href: `#i-${name}`, class: `gi ${tone}`, x: at.x + 10, y: at.y + 9, width: 14, height: 14 }),
    code,
    text,
  );
  return group;
}

// --- 추적 패널 ---

function panelList(rows, build, emptyText) {
  if (!rows.length) {
    return el("p", "note", emptyText);
  }
  const list = el("ul");
  list.append(...rows.map(build));
  return list;
}

function panelSection(parent, iconName, title, content) {
  parent.append(withIcon("h3", "", iconName, "", title), content);
}

function li(...parts) {
  const node = el("li");
  node.append(...parts);
  return node;
}

function right(tone, iconName, text) {
  const node = el("span", `r ${tone}`);
  if (iconName) {
    node.append(icon(iconName, tone));
    node.append(document.createTextNode(` ${text}`));
  } else {
    node.textContent = text;
  }
  return node;
}

function docLabel(title, ref) {
  const node = el("span");
  node.append(document.createTextNode(title || "(제목 없음)"), el("br"), el("span", "m", ref));
  return node;
}

function panelDocs(result) {
  return panelList(
    result.docs,
    (row) => {
      if (row.source === "commit") {
        return li(docLabel(row.title, row.ref), right("dim", "", "커밋 참조"));
      }
      if (row.changed) {
        return li(docLabel(row.title, row.ref), right("warn", "alert", `최신 @${row.latest}`));
      }
      return li(docLabel(row.title, row.ref), row.latest === null ? right("dim", "", "허브에 없음") : right("ok", "", "최신"));
    },
    "연결된 문서 없음",
  );
}

function workLine(row) {
  const done = DONE_STATES.includes(row.state);
  const title = row.title || (row.state ? "" : "허브에 없음");
  return li(el("span", "m", row.code), el("span", "", title), done ? right("ok", "", "끝남") : right("bad", "", "안 끝남"));
}

function panelPulls(rows) {
  return panelList(
    rows,
    (pull) => {
      const [tone, name, text] = CI_TEXT[pull.ci] || ["dim", "", "CI 없음"];
      return li(el("span", "m", `#${pull.number}`), el("span", "", pull.title), right(tone, name, text));
    },
    "",
  );
}

function renderTrace(code, result) {
  const card = findCard(code);
  const panel = $("panel");
  const node = state.board ? state.board.graph.nodes.find((item) => item.code === code) : undefined;
  const title = result.title || (card ? card.title : "") || (node ? node.title : "");
  const stateName = result.state || (card ? card.state : "");
  const meta = el("div", "meta");
  meta.append(el("span", "", result.known ? STATE_KO[stateName] || stateName : "허브에 없음"));
  if (card) {
    meta.append(el("span", "", `우선순위 ${PRI_KO[card.priority] || "없음"}`));
  }
  panel.replaceChildren(el("span", "code", code), el("h2", "", title || code), meta);
  panelSection(panel, "doc", "문서", panelDocs(result));
  panelSection(
    panel,
    "commit",
    "커밋 (Work: 트레일러)",
    panelList(
      result.commits,
      (row) => li(el("span", "m", row.sha.slice(0, 7)), el("span", "", row.subject)),
      "연결된 커밋 없음",
    ),
  );
  if (result.pulls.length) {
    panelSection(panel, "pr", "PR (제목에 작업 코드가 든 열린 PR)", panelPulls(result.pulls));
  }
  panelSection(panel, "block", "선행", panelList(result.blocked_by, workLine, "없음"));
  panelSection(panel, "link", "이 작업을 기다리는 작업", panelList(result.blocks, workLine, "없음"));
}

function panelMessage(iconName, title, text) {
  $("panel").replaceChildren(withIcon("h3", "", iconName, "", title), el("p", "note", text));
}

function drawPanel() {
  const code = state.sel;
  if (!code || !state.repo) {
    const hint = el("p", "note");
    hint.append(document.createTextNode("작업을 고르거나 "), el("kbd", "", "/"), document.createTextNode("로 코드·문서 id·커밋 해시를 찾으세요."));
    $("panel").replaceChildren(withIcon("h3", "", "link", "", "추적"), hint);
    return;
  }
  const seq = ++state.traceSeq;
  fetchJson(`${repoApi(state.repo, "trace")}?q=${encodeURIComponent(code)}`).then((data) => {
    if (seq !== state.traceSeq || !data) {
      return;
    }
    const result = data.results.find((row) => row.kind === "work_item" && row.key === code);
    if (result) {
      renderTrace(code, result);
    } else {
      panelMessage("search", "추적", `허브 DB에 ${code}와 연결된 항목이 없습니다.`);
    }
  });
}

// --- 선택·검색 ---

function markSelected() {
  for (const node of document.querySelectorAll("[data-code]")) {
    const on = node.dataset.code === state.sel;
    if (node.classList.contains("card")) {
      node.setAttribute("aria-pressed", String(on));
    } else if (node.classList.contains("node")) {
      node.classList.toggle("on", on);
    }
  }
}

function select(code) {
  state.sel = code;
  markSelected();
  drawPanel();
}

// 검색 결과가 가리키는 작업 코드와 제목(세 칸 밖 작업도 결과 행에 제목이 있다).
function candidateWorks(results) {
  const works = new Map();
  const add = (code, title) => {
    if (code && (!works.has(code) || (!works.get(code) && title))) {
      works.set(code, title || "");
    }
  };
  for (const row of results) {
    if (row.kind === "work_item") {
      add(row.key, row.title);
    }
    (row.pinned_by || []).forEach((work) => add(work.code, work.title));
    (row.works || []).forEach((work) => add(work.code, work.title));
  }
  return works;
}

function showCandidates(query, works, results) {
  const panel = $("panel");
  panel.replaceChildren(withIcon("h3", "", "search", "", "찾기"));
  if (!works.size) {
    const titles = results.map((row) => row.title || row.key).join(", ");
    panel.append(el("p", "note", `"${query}"와 연결된 작업이 없습니다. (${titles})`));
    return;
  }
  panel.append(el("p", "note", `"${query}"에 연결된 작업 ${works.size}건`));
  for (const [code, title] of works) {
    const card = findCard(code);
    const label = title || (card ? card.title : "");
    const button = el("button", "pick");
    button.type = "button";
    button.dataset.pick = code;
    button.append(el("span", "m", code), document.createTextNode(label ? ` ${label}` : ""));
    panel.append(button);
  }
}

async function find(query) {
  const text = query.trim();
  if (!text || !state.repo) {
    return;
  }
  const seq = ++state.traceSeq;
  const data = await fetchJson(`${repoApi(state.repo, "trace")}?q=${encodeURIComponent(text)}`, true);
  if (!data || seq !== state.traceSeq) {
    return; // 그 사이 다른 검색·선택이 있었으면 늦은 응답은 버린다
  }
  if (!data.results.length) {
    state.sel = "";
    markSelected();
    panelMessage("search", "찾기", `허브 DB에 "${text}"와 연결된 항목이 없습니다.`);
    return;
  }
  const works = candidateWorks(data.results);
  if (works.size === 1) {
    const [code] = works.keys();
    select(code);
    document.querySelector(`.card[data-code="${CSS.escape(code)}"]`)?.scrollIntoView({ block: "nearest" });
  } else {
    state.sel = "";
    markSelected();
    showCandidates(text, works, data.results);
  }
}

// --- 가져오기·다시 그리기 ---

function showError(message) {
  const node = $("error");
  node.textContent = message;
  node.hidden = !message;
}

// 실패하면 직전에 그린 화면은 그대로 두고 안내만 띄운다. 조용히 쓰는 호출(패널)은 null을 돌려준다.
async function fetchJson(url, loud) {
  try {
    const response = await fetch(url, { cache: "no-store" });
    if (response.status === 401) {
      showError("접속 토큰이 맞지 않습니다. 터미널에 출력된 주소로 다시 접속하세요");
      return null;
    }
    if (!response.ok) {
      if (loud || response.status !== 404) {
        showError(`불러오지 못했습니다 (HTTP ${response.status})`);
      }
      return null;
    }
    showError("");
    return await response.json();
  } catch (error) {
    showError("대시보드 서버에 연결하지 못했습니다. 서버가 실행 중인지 확인하세요");
    return null;
  }
}

function drawAll() {
  const focused = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.code : "";
  const kind = document.activeElement && document.activeElement.classList.contains("node") ? ".node" : ".card";
  drawSide();
  drawHead();
  drawKpis();
  drawBoard();
  drawGraph();
  if (focused) {
    document.querySelector(`${kind}[data-code="${CSS.escape(focused)}"]`)?.focus();
  }
}

function repoFromHash() {
  try {
    return decodeURIComponent(location.hash.slice(1));
  } catch (error) {
    return ""; // 잘못 인코딩된 해시는 무시하고 첫 저장소를 연다
  }
}

function pickRepo(name) {
  return state.repos.find((repo) => repo.repo === name) || state.repos[0] || null;
}

async function refresh(keepPanel) {
  const overview = await fetchJson("/api/v1/repos");
  if (!overview) {
    return;
  }
  state.repos = overview.repos;
  const wanted = state.repo ? state.repo.repo : repoFromHash();
  const repo = pickRepo(wanted);
  const changed = (repo && repo.repo) !== (state.repo && state.repo.repo);
  const board = repo ? await fetchJson(repoApi(repo, "board")) : null;
  if (repo && !board) {
    return; // 보드만 실패하면 직전에 그린 화면을 그대로 둔다(안내는 fetchJson이 띄운다)
  }
  state.repo = repo;
  state.board = board;
  if (changed) {
    state.sel = "";
  }
  drawAll();
  if (!keepPanel || changed || state.sel) {
    drawPanel();
  }
}

function moveCard(step) {
  const order = state.board ? allCards(state.board).map((card) => card.code) : [];
  if (!order.length) {
    return;
  }
  const at = order.indexOf(state.sel);
  const next = at < 0 ? 0 : Math.min(order.length - 1, Math.max(0, at + step));
  select(order[next]);
  document.querySelector(`.card[data-code="${CSS.escape(order[next])}"]`)?.focus();
}

function pickFrom(event) {
  const target = event.target.closest("[data-code]");
  if (target) {
    select(target.dataset.code);
  }
}

$("board").addEventListener("click", pickFrom);
$("g").addEventListener("click", pickFrom);
$("g").addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    pickFrom(event);
  }
});
$("panel").addEventListener("click", (event) => {
  const button = event.target.closest("[data-pick]");
  if (button) {
    select(button.dataset.pick);
  }
});
$("repos").addEventListener("click", (event) => {
  const button = event.target.closest("[data-repo]");
  if (button) {
    state.repo = pickRepo(button.dataset.repo);
    state.sel = "";
    location.hash = encodeURIComponent(button.dataset.repo);
    refresh(false);
  }
});
$("q").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    find(event.target.value);
  } else if (event.key === "Escape") {
    event.target.blur();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.target.matches("input, textarea") || event.ctrlKey || event.metaKey || event.altKey) {
    return;
  }
  if (event.key === "/") {
    event.preventDefault();
    $("q").focus();
  } else if (event.key === "j" || event.key === "k") {
    moveCard(event.key === "j" ? 1 : -1);
  }
});
new ResizeObserver(() => drawGraph()).observe($("g").parentElement);

refresh(false);
setInterval(() => refresh(true), REFRESH_MS);
