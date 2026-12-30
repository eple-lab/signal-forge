/*
  Signal Forge 데모 화면의 동작.

  하는 일
  1. 저장된 실행을 불러 보여 주고, 새 실행을 걸고 2초마다 상태를 묻는다.
  2. 보드, 팀이 일한 과정, 시간 막대, 사용량·경고를 그린다.
  3. 바깥에서 온 글은 모두 textContent로 넣고, 링크는 http와 https만 연다.
  4. API 키(OpenAI, Tavily, YouTube)는 입력칸에만 두었다가 헤더로 한 번 보내고 비운다. 저장소, 쿠키, 주소에 넣지 않는다.

  근거: docs/03-data-and-api.md, docs/05-security-and-cost.md 웹과 수집

  이력
  2026-12-30  eple  처음 작성 — 화면 동작
*/
"use strict";

const VERDICT = { cover: "다룬다", watch: "지켜본다", drop: "버린다" };
const CHECK = {
  worker_failed: "워커가 결과를 돌려주지 못했습니다",
  no_evidence: "근거 문장이 없습니다",
  quote_not_found: "원문에서 찾을 수 없는 근거 문장이 있습니다",
  few_sources: "서로 다른 출처가 2곳보다 적습니다",
};
const STAGES = [["collect", "수집"], ["plan", "나누기"], ["work", "워커"], ["review", "점검"], ["synthesize", "종합"]];
const FIELD = { ai_dev: "AI·개발", korea: "국내" };
const TABS = ["board", "team", "time", "usage"];
const POLL_MS = 2000;

const $ = (id) => document.getElementById(id);
const list = (v) => (Array.isArray(v) ? v : []);

/* view는 화면을 바꿀 때마다 늘린다. 늦게 온 응답은 view가 다르면 버린다. */
let view = 0;
let timer = null;
let activeId = null;
let status = null;
let submitting = false;
let openWorkers = new Map();

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false || child === "") continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function link(url, text) {
  try {
    const parsed = new URL(String(url));
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return el("a", { href: parsed.href, target: "_blank", rel: "noopener noreferrer" }, text || parsed.hostname);
    }
  } catch (e) { /* 주소가 아니면 글자로만 보여 준다 */ }
  return el("span", {}, text || "링크 없음");
}

function kst(iso) {
  const date = new Date(iso || "");
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(date) + " (한국 시간)";
}

const num = (n) => (Number(n) || 0).toLocaleString("ko-KR");
const signalName = (id) => String(id || "").replace(/^s(\d+)$/, "$1번").replace(/^w(.+)$/, "웹 $1번");
const when = (iso) => kst(iso) || "날짜 없음";
const KEY_RULE = /^[\x21-\x7e]{20,300}$/;
function seconds(start, end) {
  const s = (Date.parse(end) - Date.parse(start)) / 1000;
  return Number.isFinite(s) && s >= 0 ? s : null;
}

async function api(path, options) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(path, { ...options, signal: controller.signal });
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      const err = new Error((data && data.error) || "서버가 요청을 처리하지 못했습니다.");
      err.status = response.status;
      throw err;
    }
    return data;
  } catch (e) {
    if (e.status) throw e;
    throw new Error("서버에 연결하지 못했습니다. 무료 서버는 깨어나는 데 1분쯤 걸릴 수 있습니다.");
  } finally {
    clearTimeout(timeout);
  }
}

function notice(text) {
  $("notice").textContent = text || "";
  $("notice").hidden = !text;
}

/* ---------- 실행 가능 여부 ---------- */
function updateRunButton() {
  const serverKey = Boolean(status && status.server_key);
  const ownKey = Boolean($("key").value.trim());
  const hasQuery = Boolean($("query").value.trim());
  $("key-need").textContent = !status ? "" : serverKey ? "(선택 · 비우면 서버 키 사용)" : "(필수)";
  $("key").required = Boolean(status) && !serverKey;

  let block = "";
  if (!status) block = "실행할 수 있는지 확인하지 못했습니다.";
  else if (status.busy || activeId) block = "실행이 진행 중입니다. 끝나면 다시 실행할 수 있습니다.";
  else if (!ownKey && !serverKey) block = "본인 OpenAI API 키를 입력하면 실행할 수 있습니다. 저장된 실행은 키 없이 볼 수 있습니다.";
  else if (!ownKey && status.remaining_today <= 0) block = "오늘 서버 키의 실행 횟수를 모두 썼습니다. 본인 API 키를 넣으면 실행할 수 있습니다.";
  else if (!hasQuery) block = "요청문을 적으면 실행할 수 있습니다.";
  $("run").disabled = Boolean(block) || submitting;
  $("why").textContent = block || (ownKey ? "입력한 키로 실행합니다." : `서버 키로 실행합니다. 오늘 남은 실행 ${status.remaining_today}회.`);
}

async function refreshStatus() {
  try { status = await api("/api/status"); } catch (e) { status = null; }
  updateRunButton();
}

/* ---------- 불러오기 ---------- */
function newView() {
  view += 1;
  clearTimeout(timer);
  openWorkers = new Map();
  notice("");
  return view;
}

function reveal() {
  if ($("result").hidden) return;
  $("result").scrollIntoView({ behavior: "smooth", block: "start" });
  $("result-title").focus({ preventScroll: true });
}

async function openSaved(id, scroll) {
  const mine = newView();
  try {
    const run = await api("/api/examples/" + encodeURIComponent(id));
    if (mine !== view) return;
    selectTab("board");
    render(run, true);
    if (scroll) reveal();
  } catch (e) {
    if (mine === view) notice(e.message);
  }
}

async function loadExamples() {
  const select = $("saved");
  try {
    const items = list(await api("/api/examples"));
    select.replaceChildren(el("option", { value: "" }, items.length ? "저장된 실행 고르기" : "저장된 실행 없음"),
      ...items.map((r) => el("option", { value: r.id },
        `${r.query} · 이슈 ${r.issues}개${r.mode === "single" ? " · 단일" : ""} · ${kst(r.created_at)}`)));
    select.disabled = !items.length;
    const first = items.find((r) => r.mode === "team" && r.status === "done") || items[0];
    if (first && view === 0) {
      select.value = first.id;
      await openSaved(first.id, false);
    }
  } catch (e) {
    select.replaceChildren(el("option", { value: "" }, "목록을 불러오지 못함"));
    notice(e.message);
  }
}

function follow(id) {
  const mine = newView();
  let failures = 0;
  $("saved").value = "";
  selectTab("board");
  const tick = async () => {
    try {
      const run = await api("/api/runs/" + encodeURIComponent(id));
      if (mine !== view) return;
      failures = 0;
      notice("");
      const finished = run.status === "done" || run.status === "failed";
      if (finished) activeId = null;
      render(run, false);
      if (finished) { refreshStatus(); return; }
    } catch (e) {
      if (mine !== view) return;
      if (e.status === 404) {
        activeId = null;
        notice("실행이 사라졌습니다. 서버가 다시 시작된 것 같습니다. 다시 실행해 주세요.");
        $("progress").textContent = "중단됨";
        refreshStatus();
        return;
      }
      failures += 1;
      notice(`${e.message} 다시 확인하는 중입니다(${failures}번째).`);
    }
    timer = setTimeout(tick, failures ? Math.min(POLL_MS * failures, 15000) : POLL_MS);
  };
  tick();
}

async function submit(event) {
  event.preventDefault();
  if (submitting || $("run").disabled) return;
  const key = $("key").value.trim();
  const tavily = $("tavily").value.trim();
  const youtube = $("youtube").value.trim();
  if ((key && !KEY_RULE.test(key)) || (tavily && !KEY_RULE.test(tavily)) || (youtube && !KEY_RULE.test(youtube))) {
    notice("API 키 형식이 올바르지 않습니다. 공백 없이 20~300자인지 확인해 주세요.");
    return;
  }
  const body = {
    query: $("query").value.trim(), field: $("field").value,
    hours: Number($("hours").value), audience: $("audience").value.trim(),
  };
  const headers = { "Content-Type": "application/json" };
  if (key) headers["X-OpenAI-Key"] = key;
  if (tavily) headers["X-Tavily-Key"] = tavily;
  if (youtube) headers["X-YouTube-Key"] = youtube;
  submitting = true;
  $("key").value = "";
  $("tavily").value = "";
  $("youtube").value = "";
  updateRunButton();
  notice("");
  try {
    const data = await api("/api/runs", { method: "POST", headers, body: JSON.stringify(body) });
    activeId = data.id;
    follow(data.id);
    render({ id: data.id, status: "running", stage: "queued", request: body }, false);
    reveal();
  } catch (e) {
    notice(e.message);
  } finally {
    submitting = false;
    await refreshStatus();
  }
}

/* ---------- 그리기 ---------- */
function render(run, saved) {
  const request = run.request || {};
  $("result").hidden = false;
  $("empty").hidden = true;
  $("source").textContent = saved ? "저장된 실행" : "지금 실행";
  $("source").className = "tag " + (saved ? "warn" : "live");
  $("result-title").textContent = request.query || "(요청문 없음)";
  $("meta").textContent = [
    run.mode === "single" ? "단일 에이전트" : "에이전트 팀", FIELD[request.field] || request.field,
    request.hours ? `최근 ${request.hours}시간` : "", request.audience ? `독자: ${request.audience}` : "",
    run.model, kst(run.created_at),
  ].filter(Boolean).join(" · ");
  $("back").hidden = !(saved && activeId);
  renderStages(run);
  renderAlerts(run);
  renderBoard(run);
  renderTeam(run);
  renderTime(run);
  renderUsage(run);
  updateRunButton();
}

function renderStages(run) {
  const done = run.status === "done";
  const at = STAGES.findIndex(([key]) => key === run.stage);
  $("stages").replaceChildren(...STAGES.map(([, label], i) => {
    let cls = "";
    let word = "대기";
    if (done || run.stage === "done" || i < at) { cls = "done"; word = "✓ 끝"; }
    if (!done && i === Math.max(at, 0) && run.status === "failed") { cls = "fail"; word = "✕ 멈춤"; }
    else if (!done && i === at && run.status === "running") { cls = "now"; word = "● 진행"; }
    return el("li", { class: cls, "aria-current": cls === "now" ? "step" : null }, label, el("span", {}, word));
  }));
  const label = { queued: "시작을 기다리는 중입니다.", running: "실행 중입니다. 2초마다 상태를 확인합니다.", done: "완료", failed: "실패" };
  const text = label[run.status] || "";
  if ($("progress").textContent !== text) $("progress").textContent = text;
}

function renderAlerts(run) {
  const alerts = [];
  if (run.status === "failed") alerts.push(el("div", { class: "alert bad" }, run.error || "실행에 실패했습니다."));
  const errors = list(run.source_errors).length;
  const held = list(run.quarantined).length;
  if (errors || held) {
    alerts.push(el("div", { class: "alert" },
      `⚠ 수집 실패 ${errors}건 · 격리한 글 ${held}건`,
      el("button", { type: "button", onclick: () => selectTab("usage") }, "자세히 보기")));
  }
  $("alerts").replaceChildren(...alerts);
}

function waiting(run, text) {
  return el("p", { class: "panel dim" }, run.status === "failed" ? "만들어진 내용이 없습니다." : text);
}

const verdictTag = (v) => el("span", { class: "tag " + (VERDICT[v] ? v : "") }, VERDICT[v] || "판정 없음");

/* 보드의 근거는 verified가 있고, 워커가 돌려준 근거는 신호 번호만 있다. */
function quotes(items) {
  if (!list(items).length) return el("p", { class: "dim" }, "근거 문장이 없습니다.");
  return el("ul", { class: "quotes" }, items.map((e) => el("li", { class: e.verified === false ? "missing" : "" },
    el("div", {}, `“${e.quote || ""}”`),
    el("div", { class: "row dim" },
      e.verified === undefined ? `신호 ${signalName(e.signal_id)}` : [
        el("span", { class: "tag " + (e.verified ? "ok" : "bad") }, e.verified ? "✓ 확인됨" : "✕ 원문에서 못 찾음"),
        link(e.url, e.title), el("span", {}, e.source), el("span", {}, when(e.published_at)),
      ]))));
}

function bullets(title, items, cls) {
  if (!list(items).length) return null;
  return [el("h4", {}, title), el("ul", { class: cls }, items.map((t) => el("li", {}, t)))];
}

function renderBoard(run) {
  const board = run.board;
  const panel = $("p-board");
  if (!board || !list(board.cards).length) {
    panel.replaceChildren(waiting(run, run.status === "done" ? "보드에 올릴 이슈가 없습니다." : "종합이 끝나면 우선순위 보드가 여기에 나옵니다."));
    return;
  }
  panel.replaceChildren(...[
    board.order_reason ? el("p", { class: "dim" }, "순서를 정한 이유: " + board.order_reason) : null,
    ...list(board.warnings).map((w) => el("p", { class: "warnings" }, "⚠ " + w)),
    el("div", { class: "cards" }, board.cards.map((c, i) => el("article", { class: "panel card" },
      el("div", { class: "row" }, el("span", { class: "rank" }, `${i + 1}위`), verdictTag(c.verdict),
        c.original_verdict && c.original_verdict !== c.verdict
          ? el("span", { class: "tag warn" }, `점검에서 낮춤 (원래: ${VERDICT[c.original_verdict] || c.original_verdict})`) : null),
      el("h3", {}, c.title || "(제목 없음)"),
      el("p", {}, c.reason || "이유가 없습니다."),
      bullets("점검 경고", c.warnings, "warnings"),
      el("h4", {}, "근거"), quotes(c.evidence),
      bullets("찾지 못한 점", c.not_found),
      list(run.tasks).some((t) => t.id === c.task_id)
        ? el("button", { type: "button", onclick: () => showWorker(c.task_id) }, "이 워커가 일한 과정 보기 →") : null,
    ))),
  ].filter(Boolean));
}

/* 과제 순서대로 워커 번호를 붙인다. 과제가 없는 결과(단일 에이전트 등)도 빠뜨리지 않는다. */
function workers(run) {
  const items = list(run.tasks).map((task) => ({ id: task.id, task }));
  for (const r of list(run.results)) {
    if (!items.some((w) => w.id === r.task_id)) items.push({ id: r.task_id, task: null });
  }
  return items.map((w, i) => ({
    ...w, name: `${single(run) ? "이슈" : "워커"} ${i + 1}`,
    title: (w.task && w.task.title) || "(과제 정보 없음)",
    results: list(run.results).filter((r) => r.task_id === w.id).sort((a, b) => a.attempt - b.attempt),
  }));
}

const single = (run) => run.mode === "single";

const reviewOf = (run, r) => list(run.reviews).find((v) => v.task_id === r.task_id && v.attempt === r.attempt);

function reviewTag(review, result) {
  if (result.status === "failed") return el("span", { class: "tag bad" }, "✕ 워커 실패");
  if (!review) return el("span", { class: "tag" }, "점검 전");
  return el("span", { class: "tag " + (review.passed ? "ok" : "bad") }, review.passed ? "✓ 점검 통과" : "✕ 점검 걸림");
}

function callList(calls) {
  if (!calls.length) return el("p", { class: "dim" }, "호출 없음");
  return el("ul", { class: "mono" }, calls.map((c) =>
    el("li", {}, Object.entries(c || {}).map(([k, v]) => `${k}: ${v}`).join(" · "))));
}

function traceLine(trace) {
  const took = seconds(trace.started_at, trace.ended_at);
  return el("p", { class: "dim num" }, `도구 ${list(trace.tool_calls).length}회 · 토큰 입력 ${num(trace.input_tokens)}` +
    ` / 출력 ${num(trace.output_tokens)}` + (took === null ? "" : ` · ${took.toFixed(1)}초`));
}

/* 단일 에이전트는 도구 기록이 첫 이슈에 통째로 있어, 이슈별이 아니라 한 덩어리로 보여 준다. */
function singleLog(run) {
  const traces = list(run.results).map((r) => r.trace || {});
  const sum = (key) => traces.reduce((a, t) => a + (Number(t[key]) || 0), 0);
  const first = traces.find((t) => t.started_at) || {};
  const calls = traces.flatMap((t) => list(t.tool_calls));
  return el("div", { class: "panel" }, el("h3", {}, "단일 에이전트 전체 기록"),
    traceLine({ ...first, tool_calls: calls, input_tokens: sum("input_tokens"), output_tokens: sum("output_tokens") }),
    traces.filter((t) => t.error).map((t) => el("p", { class: "warnings" }, "오류: " + t.error)),
    callList(calls));
}

function attemptBox(run, r) {
  const review = reviewOf(run, r);
  const trace = r.trace || {};
  const calls = list(trace.tool_calls);
  const bad = r.status === "failed" || (review && !review.passed);
  return el("div", { class: "attempt" + (bad ? " bad" : "") },
    el("div", { class: "row" }, el("b", {}, r.attempt > 1 ? `${r.attempt}번째 시도 (다시 맡김)` : "1번째 시도"),
      reviewTag(review, r), r.status === "failed" ? null : verdictTag(r.verdict)),
    single(run) ? null : traceLine(trace),
    !single(run) && trace.error ? el("p", { class: "warnings" }, "오류: " + trace.error) : null,
    bullets("점검에 걸린 이유", list(review && review.failed_checks).map((c) => CHECK[c] || c), "warnings"),
    el("h4", {}, "돌려준 결과"), el("p", {}, r.reason || "이유가 없습니다."),
    quotes(r.evidence),
    bullets("찾지 못한 점", r.not_found),
    list(r.found).length ? [el("h4", {}, `웹 검색으로 찾은 신호 ${r.found.length}건`),
      el("ul", {}, r.found.map((s) => el("li", {}, `${signalName(s.id)} · `, link(s.url, s.title),
        el("span", { class: "dim" }, ` · ${s.domain || ""} · ${when(s.published_at)}`))))] : null,
    single(run) ? null : [el("h4", {}, "도구 호출"), callList(calls)],
    trace.instruction ? el("details", {}, el("summary", {}, "워커에게 보낸 지시 전문"), el("p", { class: "dim" }, trace.instruction)) : null);
}

function renderTeam(run) {
  const items = workers(run);
  if (!items.length) {
    $("p-team").replaceChildren(waiting(run, "이슈를 나누면 워커별 과제가 여기에 나옵니다."));
    return;
  }
  $("p-team").replaceChildren(
    single(run) ? singleLog(run) : "",
    el("p", { class: "dim" }, single(run) ? "이슈를 누르면 돌려준 결과가 펼쳐집니다." : "워커를 누르면 받은 과제와 돌려준 결과가 펼쳐집니다. 점검에 걸린 워커는 처음부터 펼쳐 둡니다."),
    el("div", { class: "workers" }, items.map((w) => {
      const problem = w.results.some((r) => r.status === "failed" || (reviewOf(run, r) || {}).passed === false);
      const last = w.results[w.results.length - 1];
      const open = openWorkers.has(w.id) ? openWorkers.get(w.id) : problem;
      const box = el("details", { class: "panel worker", open: open ? "" : null },
        el("summary", {}, el("b", {}, w.name), el("span", {}, w.title),
          last ? reviewTag(reviewOf(run, last), last) : el("span", { class: "tag" }, "결과 대기"),
          w.results.length > 1 ? el("span", { class: "tag warn" }, "다시 맡김") : null),
        w.task ? [
          el("h4", {}, "받은 과제"), el("p", {}, w.task.instruction || "지시가 없습니다."),
          el("p", { class: "dim" }, "맡은 신호: " + (list(w.task.signal_ids).map(signalName).join(", ") || "없음")),
        ] : null,
        el("div", { class: "attempts" }, w.results.map((r) => attemptBox(run, r))));
      box.dataset.task = w.id;
      /* 누른 것만 기억한다. toggle 이벤트는 코드가 펼칠 때도 난다. */
      box.querySelector("summary").addEventListener("click", () => openWorkers.set(w.id, !box.open));
      return box;
    })));
}

function showWorker(taskId) {
  selectTab("team");
  const box = [...$("p-team").querySelectorAll("details.worker")].find((d) => d.dataset.task === taskId);
  if (!box) return;
  box.open = true;
  openWorkers.set(taskId, true);
  box.scrollIntoView({ behavior: "smooth", block: "start" });
  box.querySelector("summary").focus({ preventScroll: true });
}

function renderTime(run) {
  const lanes = [];
  for (const w of workers(run)) {
    for (const r of w.results) {
      const t = r.trace || {};
      const start = Date.parse(t.started_at);
      const end = Date.parse(t.ended_at);
      if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) continue;
      /* 단일 에이전트는 같은 시간이 이슈마다 되풀이될 수 있어 한 줄만 둔다 */
      if (!single(run) || !lanes.length) lanes.push({ w, r, start, end });
    }
  }
  if (!lanes.length) {
    $("p-time").replaceChildren(waiting(run, "워커가 끝나면 시간 막대가 여기에 나옵니다."));
    return;
  }
  const min = Math.min(...lanes.map((l) => l.start));
  const span = Math.max(Math.max(...lanes.map((l) => l.end)) - min, 1);
  const overlap = Math.max(...lanes.map((l) => lanes.filter((o) => o.start <= l.start && o.end > l.start).length || 1));
  $("p-time").replaceChildren(el("div", { class: "panel timeline" },
    el("p", {}, single(run) ? "에이전트 하나가 처음부터 끝까지 일했습니다."
      : `동시에 최대 ${overlap}개가 돌았습니다. 빗금은 다시 맡긴 시도입니다.`),
    lanes.map(({ w, r, start, end }) => {
      const bar = el("div", { class: "bar" + (r.attempt > 1 ? " retry" : "") + (r.status === "failed" ? " bad" : "") });
      /* CSP가 style 속성을 막으므로 코드에서 값을 넣는다 */
      bar.style.left = `${Math.min((start - min) / span * 100, 99)}%`;
      bar.style.width = `${(end - start) / span * 100}%`;
      const from = ((start - min) / 1000).toFixed(1);
      const to = ((end - min) / 1000).toFixed(1);
      return el("div", { class: "lane" },
        el("div", { class: "label" }, single(run) ? "단일 에이전트 전체 기록"
          : `${w.name} · ${r.attempt}번째${r.status === "failed" ? " · 실패" : ""} · ${w.title}`),
        el("div", { class: "track", role: "img", "aria-label": `${from}초에 시작해 ${to}초에 끝남` }, bar),
        el("div", { class: "num" }, `${((end - start) / 1000).toFixed(1)}초`));
    }),
    el("div", { class: "lane" }, el("div", { class: "label" }),
      el("div", { class: "axis dim num" }, el("span", {}, "0초"), el("span", {}, `${(span / 2000).toFixed(1)}초`),
        el("span", {}, `${(span / 1000).toFixed(1)}초`)),
      el("div", {}))));
}

function renderUsage(run) {
  const usage = run.usage || {};
  const results = list(run.results);
  /* 실행 중에는 전체 합계가 아직 없으므로 워커 기록을 더해 보여 준다 */
  const sum = (f) => results.reduce((a, r) => a + (f(r.trace || {}) || 0), 0);
  const input = usage.input_tokens || sum((t) => t.input_tokens);
  const output = usage.output_tokens || sum((t) => t.output_tokens);
  const calls = usage.tool_calls || sum((t) => list(t.tool_calls).length);
  const searches = usage.web_searches ||
    sum((t) => list(t.tool_calls).filter((c) => String((c || {}).tool).includes("web")).length);
  const stat = (label, value) => el("div", { class: "panel" }, el("span", { class: "dim" }, label), el("b", { class: "num" }, value));
  const held = list(run.quarantined);
  $("p-usage").replaceChildren(
    el("div", { class: "stats" },
      stat("전체 토큰", num(input + output)), stat("입력 / 출력 토큰", `${num(input)} / ${num(output)}`),
      stat("도구 호출", `${num(calls)}회`), stat("웹 검색", `${num(searches)}회`), stat("걸린 시간", usage.elapsed_s ? `${Number(usage.elapsed_s).toFixed(1)}초` : "–"),
      stat("모은 신호", `${num(run.signal_count)}건`)),
    el("div", { class: "panel" },
      el("h3", {}, "수집 실패"),
      list(run.source_errors).length ? el("ul", { class: "warnings" }, run.source_errors.map((e) => el("li", {}, e)))
        : el("p", { class: "dim" }, "없습니다."),
      el("h3", {}, "격리한 글"),
      held.length ? el("ul", { class: "warnings" }, held.map((q) =>
        el("li", {}, Object.entries(q || {}).map(([k, v]) => `${k}: ${v}`).join(" · "))))
        : el("p", { class: "dim" }, "없습니다.")));
}

function selectTab(name) {
  for (const t of TABS) {
    const on = t === name;
    $("tab-" + t).setAttribute("aria-selected", String(on));
    $("tab-" + t).tabIndex = on ? 0 : -1;
    $("p-" + t).hidden = !on;
  }
}

/* ---------- 시작 ---------- */
TABS.forEach((name, i) => {
  $("tab-" + name).addEventListener("click", () => selectTab(name));
  $("tab-" + name).addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!step) return;
    const next = TABS[(i + step + TABS.length) % TABS.length];
    selectTab(next);
    $("tab-" + next).focus();
  });
});
$("form").addEventListener("submit", submit);
$("query").addEventListener("input", () => {
  $("count").textContent = `${$("query").value.length}/300`;
  updateRunButton();
});
$("key").addEventListener("input", updateRunButton);
window.addEventListener("pagehide", () => { $("key").value = ""; $("tavily").value = ""; $("youtube").value = ""; });
$("saved").addEventListener("change", (e) => { if (e.target.value) openSaved(e.target.value, true); });
$("back").addEventListener("click", () => { if (activeId) { follow(activeId); reveal(); } });
setInterval(() => { if (!activeId && !document.hidden) refreshStatus(); }, 15000);
selectTab("board");
refreshStatus();
loadExamples();
