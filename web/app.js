const $ = (s) => document.querySelector(s);
const rub = (v) => v == null ? "—" : Math.round(v / 1000).toLocaleString("ru-RU") + " тыс. ₽";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(url, opts) {
  const r = await fetch(url, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || r.statusText);
  return body;
}

// --- тема
const savedTheme = localStorage.getItem("theme");
if (savedTheme === "dark") document.documentElement.setAttribute("data-theme", "dark");
$("#theme-btn").onclick = () => {
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  document.documentElement.setAttribute("data-theme", dark ? "light" : "dark");
  localStorage.setItem("theme", dark ? "light" : "dark");
  if (cy) loadGraph($("#skill-input").value.trim() || "Python");
};

// --- вкладки
function switchTab(tabId) {
  document.querySelectorAll("nav.tabs button, section.panel").forEach((e) => e.classList.remove("active"));
  document.querySelector(`nav.tabs button[data-tab="${tabId}"]`).classList.add("active");
  $("#" + tabId).classList.add("active");
  if (tabId === "tab-graph") {
    if (!cy) loadGraph($("#skill-input").value.trim() || "Python");
    else cy.resize();
  }
  if (tabId === "tab-salary" && !$("#heat").dataset.loaded) loadHeat();
}
document.querySelectorAll("nav.tabs button").forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));

// --- шапка и обзор рынка
const GRADE_LABELS = { intern: "Стажёр", junior: "Junior", middle: "Middle", senior: "Senior", lead: "Lead", unspecified: "Не указан" };
const FMT_LABELS = { remote: "Удалённо", hybrid: "Гибрид", office: "Офис" };

function renderBars(el, rows, labelMap, clickable = false) {
  const max = Math.max(...rows.map((r) => r.count), 1);
  el.innerHTML = rows.map((r) => {
    const name = labelMap ? (labelMap[r.key] || r.key) : r.name || r.key;
    const pct = Math.max(2, Math.round((r.count / max) * 100));
    return `<div class="bar-row"${clickable ? ` data-skill="${esc(name)}" style="cursor:pointer"` : ""}>
      <div class="bar-label" title="${esc(name)}">${esc(name)}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
      <div class="bar-val"><b>${r.count.toLocaleString("ru-RU")}</b> · ${rub(r.median_salary)}</div>
    </div>`;
  }).join("");
  if (clickable) {
    el.querySelectorAll("[data-skill]").forEach((row) => {
      row.onclick = () => {
        switchTab("tab-graph");
        loadGraph(row.dataset.skill);
      };
    });
  }
}

api("/api/stats").then((s) => {
  const f1 = s.ner && s.ner.f1 != null ? s.ner.f1 : "—";
  $("#stats").innerHTML = [
    `<b>${s.vacancies.toLocaleString("ru-RU")}</b> IT-вакансий`,
    `<b>${s.with_salary.toLocaleString("ru-RU")}</b> с зарплатой`,
    `<b>${s.skills}</b> навыков`,
    `<b>${s.rules}</b> правил`,
    `NER F1 <b>${f1}</b>`,
  ].map((t) => `<span class="kpi-pill">${t}</span>`).join("");
});

api("/api/overview").then((ov) => {
  renderBars($("#ov-grades"), ov.grades, GRADE_LABELS);
  renderBars($("#ov-formats"), ov.work_formats, FMT_LABELS);
  renderBars($("#ov-cities"), ov.top_cities, null);
  renderBars($("#ov-skills"), ov.top_skills, null, true);

  $("#quick-skills").innerHTML = `<span class="hint">Популярные:</span>` +
    ov.top_skills.slice(0, 8).map((s) => `<button class="pill-btn" data-q="${esc(s.name)}">${esc(s.name)}</button>`).join("");
  $("#quick-skills").querySelectorAll("[data-q]").forEach((b) => (b.onclick = () => loadGraph(b.dataset.q)));

  const citySelect = $("#match-city");
  ov.top_cities.forEach((c) => {
    const opt = document.createElement("option");
    opt.value = c.key;
    opt.textContent = `${c.key} (${c.count.toLocaleString("ru-RU")})`;
    citySelect.appendChild(opt);
  });
});

api("/api/skills?limit=200").then((list) => {
  $("#skill-list").innerHTML = list.map((s) => `<option value="${esc(s.name)}">`).join("");
});

// --- граф навыков
let cy = null;
async function loadGraph(name) {
  $("#skill-input").value = name;
  const limit = Number($("#graph-limit").value);
  const minLift = Number($("#graph-lift").value);
  let data;
  try {
    data = await api(`/api/skills/${encodeURIComponent(name)}/graph?limit=${limit}&min_lift=${minLift}`);
  } catch (e) {
    $("#node-info").innerHTML = `<span class="error">${esc(e.message)}</span>`;
    $("#node-neighbors").innerHTML = "";
    return;
  }
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  const maxCount = Math.max(...data.nodes.map((n) => n.count), 1);
  const centerId = data.nodes[0].id;
  const elements = [
    ...data.nodes.map((n) => ({
      data: {
        id: String(n.id), label: n.name, count: n.count, salary: n.median_salary,
        p25: n.p25, p75: n.p75, center: n.center, size: 28 + 44 * Math.sqrt(n.count / maxCount),
      },
    })),
    ...data.edges.map((e, i) => ({
      data: {
        id: "e" + i, source: String(e.source), target: String(e.target),
        w: 1 + 8 * e.confidence, lift: e.lift, conf: e.confidence, n: e.n, primary: e.source === centerId,
      },
    })),
  ];
  if (cy) cy.destroy();
  const layoutName = $("#graph-layout").value;
  cy = cytoscape({
    container: $("#graph"),
    elements,
    style: [
      {
        selector: "node",
        style: {
          "background-color": dark ? "#475569" : "#93c5fd",
          label: "data(label)", width: "data(size)", height: "data(size)",
          "font-size": 12, color: dark ? "#f1f5f9" : "#0f172a",
          "text-valign": "bottom", "text-margin-y": 5, "border-width": 2,
          "border-color": dark ? "#1e293b" : "#ffffff",
        },
      },
      {
        selector: "node[?center]",
        style: {
          "background-color": "#2563eb", "border-color": "#93c5fd", "border-width": 4,
          "font-weight": 700, "font-size": 14,
        },
      },
      { selector: "edge", style: { width: "data(w)", "line-color": dark ? "#334155" : "#cbd5e1", "curve-style": "bezier", opacity: 0.88 } },
      { selector: "edge[?primary]", style: { "line-color": dark ? "#3b82f6" : "#60a5fa" } },
      { selector: "edge[!primary]", style: { width: 1, opacity: 0.45 } },
    ],
    layout: layoutName === "cose"
      ? { name: "cose", animate: false, padding: 36, nodeRepulsion: 14000, idealEdgeLength: 120 }
      : { name: "concentric", concentric: (n) => n.data("center") ? 2 : 1, levelWidth: () => 1, minNodeSpacing: 22, animate: false },
  });

  const centerNode = data.nodes[0];
  const showInfo = (n) => {
    const edge = cy.edges(`[source = "${centerNode.id}"][target = "${n.id()}"]`)[0];
    const pRange = n.data("p25") && n.data("p75") ? `<div class="hint">P25–P75: ${rub(n.data("p25"))} – ${rub(n.data("p75"))}</div>` : "";
    $("#node-info").innerHTML = `<h3>${esc(n.data("label"))}</h3>
      <div>Вакансий: <b>${n.data("count").toLocaleString("ru-RU")}</b></div>
      <div>Медиана: <b>${rub(n.data("salary"))}</b></div>${pRange}` +
      (edge ? `<div style="margin-top:8px">Вместе с ${esc(centerNode.name)}: в <b>${Math.round(edge.data("conf") * 100)}%</b> (${edge.data("n")} шт.), lift <b>${edge.data("lift")}</b></div>` : "") +
      `<button class="btn sm primary" id="jump-match" style="margin-top:10px">Подобрать вакансии с ${esc(n.data("label"))}</button>`;
    $("#jump-match").onclick = () => {
      setChips([n.data("label")]);
      switchTab("tab-match");
      runChipMatch();
    };
  };

  const primaryEdges = data.edges.filter((e) => e.source === centerId);
  const byId = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
  $("#node-neighbors").innerHTML = primaryEdges.map((e) => {
    const nb = byId[e.target];
    return `<div class="inspector-item" data-nb="${esc(nb.name)}">
      <span><b>${esc(nb.name)}</b></span>
      <span class="hint">${Math.round(e.confidence * 100)}% · lift ${e.lift}</span>
    </div>`;
  }).join("") || `<div class="hint">Нет связей при выбранном пороге lift.</div>`;
  $("#node-neighbors").querySelectorAll("[data-nb]").forEach((el) => (el.onclick = () => loadGraph(el.dataset.nb)));

  cy.on("mouseover", "node", (e) => showInfo(e.target));
  cy.on("tap", "node", (e) => { if (!e.target.data("center")) loadGraph(e.target.data("label")); });
  showInfo(cy.getElementById(String(centerNode.id)));
}

$("#graph-btn").onclick = () => loadGraph($("#skill-input").value.trim());
$("#skill-input").addEventListener("keydown", (e) => { if (e.key === "Enter") loadGraph(e.target.value.trim()); });
$("#graph-layout").onchange = () => loadGraph($("#skill-input").value.trim());
$("#graph-limit").oninput = (e) => { $("#lbl-limit").textContent = e.target.value; };
$("#graph-limit").onchange = () => loadGraph($("#skill-input").value.trim());
$("#graph-lift").oninput = (e) => { $("#lbl-lift").textContent = Number(e.target.value).toFixed(1); };
$("#graph-lift").onchange = () => loadGraph($("#skill-input").value.trim());
$("#zoom-in").onclick = () => cy && cy.zoom(cy.zoom() * 1.2);
$("#zoom-out").onclick = () => cy && cy.zoom(cy.zoom() / 1.2);
$("#zoom-fit").onclick = () => cy && cy.fit(undefined, 24);

// --- карта зарплат
async function loadHeat() {
  const q = $("#sal-search").value.trim();
  const sort = $("#sal-sort").value;
  const minN = $("#sal-min-n").value;
  const data = await api(`/api/salaries?top=35&min_n=${minN}&sort=${sort}&q=${encodeURIComponent(q)}`);
  const values = data.rows.flatMap((r) => r.cells.filter(Boolean).map((c) => c.median));
  if (!values.length) {
    $("#heat").innerHTML = `<p class="hint">Ничего не найдено по фильтру.</p>`;
    $("#heat").dataset.loaded = "1";
    return;
  }
  const lo = Math.min(...values), hi = Math.max(...values);
  const color = (v) => `rgba(37, 99, 235, ${0.1 + 0.72 * Math.sqrt((v - lo) / (hi - lo || 1))})`;
  const titles = { intern: "Стажёр", junior: "Junior", middle: "Middle", senior: "Senior", lead: "Lead", all: "Все" };
  $("#heat").innerHTML = `<table class="heat"><thead><tr><th>Навык</th>${data.grades.map((g) => `<th>${titles[g]}</th>`).join("")}</tr></thead><tbody>` +
    data.rows.map((r, ri) => `<tr><td>${esc(r.skill)}</td>` + r.cells.map((c, ci) => c
      ? `<td class="cell-val" data-r="${ri}" data-c="${ci}" style="background:${color(c.median)};color:${(c.median - lo) / (hi - lo || 1) > 0.45 ? "#fff" : "inherit"}"
           title="n=${c.n}, P25–P75: ${rub(c.p25)} – ${rub(c.p75)}">${Math.round(c.median / 1000)}</td>`
      : `<td class="empty">·</td>`).join("") + "</tr>").join("") + "</tbody></table>";
  $("#heat").querySelectorAll(".cell-val").forEach((td) => {
    td.onclick = () => {
      const r = data.rows[td.dataset.r];
      const g = data.grades[td.dataset.c];
      const c = r.cells[td.dataset.c];
      $("#salary-detail").innerHTML = `<b>${esc(r.skill)}</b> · грейд <b>${titles[g]}</b>: медиана <b>${rub(c.median)}</b> (P25: ${rub(c.p25)} — P75: ${rub(c.p75)}, выборка: <b>${c.n}</b> вакансий)`;
    };
  });
  $("#heat").dataset.loaded = "1";
}
$("#sal-search").oninput = () => loadHeat();
$("#sal-sort").onchange = () => loadHeat();
$("#sal-min-n").onchange = () => loadHeat();

// --- подбор вакансий
let selectedSkills = ["Python", "Django", "PostgreSQL", "Docker", "Git"];
let textMode = false;

function renderChips() {
  const box = $("#chip-box");
  const input = $("#chip-input");
  box.querySelectorAll(".chip").forEach((el) => el.remove());
  selectedSkills.forEach((skill, idx) => {
    const span = document.createElement("span");
    span.className = "chip plain";
    span.innerHTML = `${esc(skill)} <button type="button" aria-label="Удалить">×</button>`;
    span.querySelector("button").onclick = () => {
      selectedSkills.splice(idx, 1);
      renderChips();
    };
    box.insertBefore(span, input);
  });
}
function setChips(list) {
  selectedSkills = [...new Set(list.map((s) => s.trim()).filter(Boolean))];
  if (textMode) $("#toggle-mode").click();
  renderChips();
}
function commitChipInput() {
  const raw = $("#chip-input").value;
  if (!raw.trim()) return;
  raw.split(/[,;]/).map((s) => s.trim()).filter(Boolean).forEach((s) => {
    if (!selectedSkills.some((x) => x.toLowerCase() === s.toLowerCase())) selectedSkills.push(s);
  });
  $("#chip-input").value = "";
  renderChips();
}
$("#chip-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === ",") {
    e.preventDefault();
    commitChipInput();
  } else if (e.key === "Backspace" && !e.target.value && selectedSkills.length) {
    selectedSkills.pop();
    renderChips();
  }
});
$("#chip-input").addEventListener("blur", commitChipInput);
renderChips();

$("#toggle-mode").onclick = () => {
  textMode = !textMode;
  $("#chips-mode").style.display = textMode ? "none" : "block";
  $("#text-mode").style.display = textMode ? "block" : "none";
  $("#toggle-mode").textContent = textMode ? "Режим чипов" : "Режим текста резюме";
};

$("#stack-presets").querySelectorAll("[data-preset]").forEach((btn) => {
  btn.onclick = () => {
    setChips(btn.dataset.preset.split(","));
    runChipMatch();
  };
});

function renderMatch(res) {
  $("#match-skills").innerHTML = `<h3>Распознанные навыки (${res.recognized.length})</h3>` +
    res.recognized.map((s) => `<span class="chip plain">${esc(s)}</span>`).join("") +
    (res.unknown.length ? `<p class="hint">Не распознано: ${res.unknown.map(esc).join(", ")}</p>` : "");

  $("#match-suggest").innerHTML = res.suggestions.length ? `<h3 style="margin-top:16px">Что изучить дальше</h3>` +
    res.suggestions.map((s) => `<div class="suggest-card">
      <div class="row" style="justify-content:space-between">
        <b>${esc(s.skill)}</b>
        <button class="btn sm" data-add="${esc(s.skill)}">+ в стек</button>
      </div>
      <div class="hint">в ${Math.round(s.confidence * 100)}% вакансий с ${s.because.map(esc).join(" + ")} · lift ${s.lift}${s.median_salary ? ` · медиана ${rub(s.median_salary)}` : ""}</div>
    </div>`).join("") : "";
  $("#match-suggest").querySelectorAll("[data-add]").forEach((b) => {
    b.onclick = () => {
      if (!selectedSkills.includes(b.dataset.add)) selectedSkills.push(b.dataset.add);
      if (textMode) $("#toggle-mode").click();
      renderChips();
      runChipMatch();
    };
  });

  $("#match-estimate").innerHTML = res.salary_estimate
    ? `<div class="estimate-banner">
        <div><b>Оценка вилки под стек:</b> медиана <b>${rub(res.salary_estimate.median)}</b> <span class="hint">(P25–P75: ${rub(res.salary_estimate.p25)} – ${rub(res.salary_estimate.p75)})</span></div>
        <span class="hint">по ${res.salary_estimate.n} релевантным вакансиям</span>
      </div>`
    : "";

  $("#match-results").innerHTML = res.results.map((v) => {
    const pct = Math.min(100, Math.round(v.score * 100));
    return `<div class="vac">
      <div class="vac-head">
        <div class="vac-title">${v.url ? `<a href="${esc(v.url)}" target="_blank" rel="noopener">${esc(v.title)}</a>` : esc(v.title)}</div>
        <div>
          <div class="match-badge">совпадение ${v.score.toFixed(2)}</div>
          <div class="match-bar"><span style="width:${pct}%"></span></div>
        </div>
      </div>
      <div class="meta">
        <span>${esc(v.company || "Компания не указана")}</span>·
        <span>${esc(v.city || "Город не указан")}</span>·
        <span>${esc(v.grade || "грейд не указан")}</span>·
        <span>${esc(FMT_LABELS[v.work_format] || v.work_format)}</span>·
        <b>${rub(v.salary_rub_mid)}</b>
      </div>
      <div>
        ${v.matched.map((s) => `<span class="chip ok">✓ ${esc(s)}</span>`).join("")}
        ${v.missing.map((s) => `<span class="chip miss">+ ${esc(s)}</span>`).join("")}
      </div>
      <div style="margin-top:8px"><button class="btn sm" data-vid="${v.id}">Подробнее</button></div>
    </div>`;
  }).join("") || `<p class="hint" style="margin-top:12px">По заданным фильтрам вакансии не найдены.</p>`;

  $("#match-results").querySelectorAll("[data-vid]").forEach((b) => (b.onclick = () => openVacancy(b.dataset.vid)));
}

async function runMatch(fn) {
  $("#match-btn").disabled = true;
  $("#match-btn").textContent = "Подбираем…";
  try { renderMatch(await fn()); }
  catch (e) {
    $("#match-estimate").innerHTML = "";
    $("#match-results").innerHTML = `<p class="error">${esc(e.message)}</p>`;
  } finally {
    $("#match-btn").disabled = false;
    $("#match-btn").textContent = "Подобрать";
  }
}

function getMatchFilters() {
  const sal = Number($("#match-salary").value);
  return {
    grade: $("#match-grade").value || null,
    work_format: $("#match-format").value || null,
    city: $("#match-city").value || null,
    min_salary: sal > 0 ? sal * 1000 : null,
  };
}

function runChipMatch() {
  commitChipInput();
  const f = getMatchFilters();
  runMatch(() => api("/api/recommend", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(textMode ? { skills: [], text: $("#match-text").value, ...f } : { skills: selectedSkills, text: "", ...f }),
  }));
}
$("#match-btn").onclick = runChipMatch;

function uploadCv(file) {
  if (!file) return;
  const f = getMatchFilters();
  const form = new FormData();
  form.append("file", file);
  form.append("grade", f.grade || "");
  form.append("work_format", f.work_format || "");
  form.append("city", f.city || "");
  if (f.min_salary != null) form.append("min_salary", String(f.min_salary));
  runMatch(() => api("/api/recommend/cv", { method: "POST", body: form }));
}
$("#cv-file").onchange = (e) => uploadCv(e.target.files[0]);
$("#dropzone").ondragover = (e) => { e.preventDefault(); $("#dropzone").classList.add("drag"); };
$("#dropzone").ondragleave = () => $("#dropzone").classList.remove("drag");
$("#dropzone").ondrop = (e) => {
  e.preventDefault();
  $("#dropzone").classList.remove("drag");
  uploadCv(e.dataTransfer.files[0]);
};

// --- модалка вакансии
async function openVacancy(id) {
  const v = await api(`/api/vacancies/${id}`);
  $("#modal-title").innerHTML = v.url ? `<a href="${esc(v.url)}" target="_blank" rel="noopener">${esc(v.title)}</a>` : esc(v.title);
  $("#modal-meta").textContent = `${v.company || ""} · ${v.city || ""} · ${v.grade || "грейд не указан"} · ${FMT_LABELS[v.work_format] || v.work_format} · ${rub(v.salary_rub_mid)}`;
  $("#modal-skills").innerHTML = v.skills.map((s) => `<span class="chip plain">${esc(s)}</span>`).join("");
  $("#modal-body").textContent = v.description || "Описание отсутствует.";
  $("#vac-modal").classList.add("open");
}
$("#modal-close").onclick = () => $("#vac-modal").classList.remove("open");
$("#vac-modal").onclick = (e) => { if (e.target === $("#vac-modal")) $("#vac-modal").classList.remove("open"); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#vac-modal").classList.remove("open"); });
