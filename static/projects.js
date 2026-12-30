"use strict";
const $ = (s) => document.querySelector(s),
  screenEl = $("#screen");
const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const currency = new Intl.NumberFormat("uk-UA", { maximumFractionDigits: 2 });
const money = (x) =>
  x == null
    ? "Неповні дані"
    : currency.format(Number(x)) + " ₴";
const permitted = key => state?.rights?.[key] !== false;
const btn = (label, fn, cls = "") =>
  `<button class="${cls}" data-fn="${fn}">${esc(label)}</button>`;
const panel = (html) => `<section class="panel">${html}</section>`;
const tiles = (a) =>
  '<div class="tiles">' +
  a
    .map(
      ([k, v]) =>
        `<div class="tile"><small>${esc(k)}</small><strong>${esc(v)}</strong></div>`,
    )
    .join("") +
  "</div>";
const options = (a, id) =>
  a
    .map(
      (x) =>
        `<option value="${x.id}" ${id === x.id ? "selected" : ""}>${esc(x.name)}</option>`,
    )
    .join("");
let state,
  tech,
  admin,
  current,
  tab = "list",
  ruleItems = [],
  suggestions = [],
  matches = [];
const byId = (id) => state.people.find((x) => x.id === id)?.name || "—";
const report = (e) => ($("#error").textContent = e.message || "Помилка");
async function api(path = "", body, method) {
  const file = body instanceof FormData;
  const r = await fetch("/api/projects" + path, {
    method: method || (body ? "POST" : "GET"),
    headers: file ? {} : { "Content-Type": "application/json" },
    body: file ? body : JSON.stringify(body),
  });
  if (r.status === 401) {
    location.href = "/crm/?next=/projects";
    throw Error("Увійдіть у CRM");
  }
  const d = await r.json();
  if ([403, 404].includes(r.status))
    throw Object.assign(Error(d.detail || "Доступ закрито"), { denied: true });
  if (!r.ok)
    throw Error(
      typeof d.detail === "string" ? d.detail : "Перевірте введені дані",
    );
  return d;
}
const included = key => !state?.license || state.license.modules.includes(key);
let overviewVersion = 0;
// Request all cards only for the board, bin and project chat directory.
async function reload(focus = null) {
  const version = ++overviewVersion;
  const next = await api(focus === null ? "" : "?focus=" + focus);
  if (version !== overviewVersion) return false;
  state = next;
  tech = state.role === "installer";
  admin = state.role === "admin";
  $("#create").hidden = tech || !permitted("project_create") || !!state.license?.readonly;
  const tabs = [
    ["list", "Проєкти"],
    ["flow", "Реєстр і віхи"],
    ...(included("chat") ? [["chat", "Чати"]] : []),
    ["stock", "Каталог"],
    ["alerts", "Сповіщення · " + state.alerts.filter((a) => !a.seen).length],
  ];
  if (!tech) tabs.push(["assistant", "ШІ-помічник"], ["bin", "Кошик"]);
  if (included("supply")) tabs.push(["warehouse", "Склад"]);
  if (!tech && included("supply")) tabs.push(["orders", "Закупівлі"]);
  if (admin && included("finance")) tabs.push(["finance", "Фінанси"]);
  if (admin && included("finance") && included("dashboard")) tabs.push(["director", "Панель директора"]);
  if (admin && included("dashboard")) tabs.push(["dashboard", "Аналітика"]);
  if (admin) tabs.push(["manage", "Налаштування"]);

  $("#tabs").innerHTML = tabs
    .map(([k, v]) => btn(v, "tab:" + k, tab === k ? "active" : ""))
    .join("");
  // The shared notification request also supplies unread chat totals.
  if (tab !== "chat" && !sharedChatTotal())
    setTimeout(() => {
      if (version === overviewVersion && !$("#rooms")) refreshCounts().catch(() => {});
    }, 1500);
  return true;
}
function list() {
  if (tab === "list" && window.mountProjects) {
    window.mountProjects(
      screenEl,
      state,
      async (job, stage) => {
        const saved = await api(
          "/" + job.id + "/stage",
          { stage, rev: job.rev },
          "PATCH",
        );
        return saved.rev;
      },
      money,
      async (job, changes) => {
        const saved = await api("/" + job.id + "/card", { ...changes, rev: job.rev }, "PATCH");
        return saved.rev;
      },
    );
    return;
  }
  const jobs = state.jobs.filter((j) => !!j.archived === (tab === "bin"));
  const active = jobs.filter((j) => j.stage !== 5);
  screenEl.innerHTML =
    tiles([
      ["Проєктів", jobs.length],
      ["В роботі", active.length],
      ["Монтаж", jobs.filter((j) => j.stage === 4).length],
      ...(!tech
        ? [["Сума активних КП", money(active.reduce((s, j) => s + j.total, 0))]]
        : []),
    ]) +
    '<div class="actions"><input id="find" placeholder="Назва проєкту або менеджер"><select id="phase"><option value="">Усі статуси</option>' +
    options(state.stages.map((name, id) => ({ name, id }))) +
    "</select></div>" +
    panel('<div id="jobs"></div>');
  function draw() {
    const q = $("#find").value.toLowerCase(),
      stage = $("#phase").value;
    $("#jobs").innerHTML =
      jobs
        .filter(
          (j) =>
            (j.name + " " + byId(j.lead)).toLowerCase().includes(q) &&
            (!stage || j.stage === +stage),
        )
        .map(
          (j) =>
            `<div class="line"><strong>${esc(j.name)}<small>№${j.id} · ${esc(byId(j.lead))} · v${j.rev}</small></strong>
      <span class="badge">${state.stages[j.stage]}</span>${tech ? "" : money(j.total)}
      ${j.archived ? (permitted("project_archive") ? btn("Відновити", "restore:" + j.id) : "") : btn("Відкрити", "open:" + j.id)}</div>`,
        )
        .join("") || '<p class="muted">Список порожній</p>';
  }
  $("#find").oninput = $("#phase").onchange = draw;
  draw();
}
async function detail(id, data) {
  const version = overviewVersion;
  const p = data ?? await api("/" + id);
  if (version !== overviewVersion) return;
  const card = state.jobs.find((x) => x.id === id);
  const j = { ...card, ...p };
  state.jobs = card ? [card] : [];
  current = { ...p, id };
  const owner = admin || j.owner === state.uid;
  let html = `<div class="row">${btn("← До списку", "tab:list")}<span class="badge">${state.stages[j.stage]}</span></div><h1 style="margin-top:20px">${esc(j.name)}</h1>`;
  html += `<div class="actions"><a class="action" href="/projects?section=flow&flowjob=${id}">Віхи, графік і фото</a>
    ${btn("Обговорення проєкту", "discuss:" + id)}</div>`;
  if (tech)
    html += panel(
      p.lines
        .map(
          (l) =>
            `<div class="line"><strong>${esc(l.name)}<small>${esc(l.section)}</small></strong>${esc(l.qty)} ${esc(l.unit)}</div>`,
        )
        .join("") || "Позицій ще немає",
    );
  else {
    const f = p.finance;
    html +=
      `<div class="actions">${permitted("project_edit") ? `<a class="action primary" href="/proposal?project=${id}">Редагувати КП · v${p.rev}</a>` : ""}${btn("Закупівлі", "buy:" + id)}${permitted("project_create") ? btn("Копіювати", "copy") : ""}${owner && permitted("project_archive") ? btn("У кошик", "trash") : ""}</div>` +
      tiles([
        ["Товари", money(f.goods)],
        ["Роботи", money(f.work)],
        ["Сума КП", money(f.total)],
        ["Плановий прибуток", money(f.profit)],
      ]) +
      panel(`<h2>Параметри проєкту</h2><div class="grid">
    <label>Назва<input id="name" value="${esc(p.name)}" maxlength="160"></label>
    <label>Статус<select id="stage">${options(
      state.stages.map((name, id) => ({ id, name })),
      p.stage,
    )}</select></label>
    <label>Відповідальний<select id="lead" ${owner ? "" : "disabled"}>${options(
      state.people.filter((x) => x.role !== "installer"),
      p.lead,
    )}</select></label>
    <label>КП дійсна до<input id="expires" type="date" value="${p.expires || ""}"></label>
    <label>Транспорт, грн<input type="number" min="0" id="travel" value="${p.travel}"></label>
    <label>Інші витрати, грн<input type="number" min="0" id="expenses" value="${p.expenses}"></label></div>
    <p>Закупівля · ${money(f.purchases)} &nbsp; Собівартість робіт · ${money(f.wages)}</p>
    <p class="muted">${f.missing ? "Бракує собівартості для позицій: " + f.missing : "Прибуток до податків після введених витрат."}</p>
    ${
      owner
        ? "<details><summary>Доступ команди</summary><p>Менеджери можуть редагувати КП. Монтажникам видно склад і всі файли цього проєкту.</p>" +
          state.people
            .filter((x) => x.id !== j.owner)
            .map(
              (x) =>
                `<label><input type="checkbox" class="team" value="${x.id}" ${p.team.includes(x.id) ? "checked" : ""}> ${esc(x.name)} · ${x.role === "installer" ? "монтажник" : "редактор"}</label>`,
            )
            .join("") +
          "</details>"
        : ""
    }
    <br>${btn("Зберегти зміни", "save", "primary")}`) +
      (p.changes.length
        ? panel(
            "<h2>Відмінності від останніх цін і залишків</h2>" +
              p.changes
                .map(
                  (x) =>
                    `<div class="line"><strong>${esc(x.name)}<small>${esc(x.site)} · ${x.day} · ${esc(x.stock)}</small></strong>${money(x.before)} → ${money(x.price)} <a href="/projects?${esc(new URLSearchParams({ site: x.site, sku: x.sku }))}">Історія</a></div>`,
                )
                .join(""),
          )
        : "") +
      panel(
        "<details><summary>Версії КП · " +
          p.versions.length +
          "</summary>" +
          p.versions
            .map(
              (v) =>
                `<div class="line"><strong>v${v.rev} · ${esc(byId(v.author))}<small>${esc(v.stamp)}</small></strong>${v.rev === p.rev ? "Поточна" : !permitted("project_edit") ? "" : btn("Відновити", "version:" + v.rev)}</div>`,
            )
            .join("") +
          "</details>",
      );
  }
  screenEl.innerHTML =
    html +
    panel(`<h2>Файли та фото</h2><p class="muted">До 20 МБ. Доступні всій команді проєкту.</p>
    <input id="file" type="file"><label>Фото з об’єкта<input type="file" id="camera" accept="image/*" capture="environment"></label>
    <div id="docs"></div>`);
  const drawFiles = (files) =>
    ($("#docs").innerHTML = files
      .map(
        (f) =>
          `<div class="line"><a href="/api/projects/${id}/files/${f.id}">${esc(f.name)}</a><small>${esc(f.stamp)}</small></div>`,
      )
      .join(""));
  drawFiles(p.files);
  if (!permitted("project_edit")) {
    screenEl.querySelectorAll("#name,#stage,#lead,#expires,#travel,#expenses,.team,[data-fn=save]")
      .forEach(el => el.disabled = true);
  }
  if (!permitted("project_files")) {
    $("#camera").closest("label").hidden = $("#file").hidden = true;
    return;
  }
  $("#camera").onchange = $("#file").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      await api("/" + id + "/files", fd);
      drawFiles((await api("/" + id)).files);
      e.target.value = "";
    } catch (err) {
      report(err);
    }
  };
}
async function newJob(data) {
  const d = await api(tab === "flow" ? "/flow/new" : "", data);
  location.href = (tab === "flow" ? "/projects?section=flow&flowjob=" : "/proposal?project=") + d.id;
}
const createDialog = $("#newEstimate");
const createForm = createDialog.querySelector("form");
const submitJob = createForm.querySelector("[type=submit]");
const createError = createForm.querySelector("[role=alert]");
$("#create").onclick = () => {
  createForm.reset();
  createError.textContent = "";
  createDialog.showModal();
};
createForm.querySelector("[type=button]").onclick = () => createDialog.close();
createForm.onsubmit = async (event) => {
  event.preventDefault();
  if (submitJob.disabled) return;
  const fields = new FormData(createForm);
  const name = fields.get("name").trim();
  if (!name) {
    createError.textContent = "Вкажіть назву проєкту";
    return;
  }
  submitJob.disabled = true;
  try {
    await newJob({
      name,
      ...(tab === "flow" ? {
        lead: Number(fields.get("lead")), backup: Number(fields.get("backup")) || null,
        customer: fields.get("customer") || "", source: fields.get("source") || "",
      } : {}),
      travel: Number(fields.get("travel")),
      expenses: Number(fields.get("expenses")),
    });
  } catch (err) {
    createError.textContent = err.message;
    submitJob.disabled = false;
  }
};
function stock() {
  screenEl.innerHTML =
    panel(`<h2>Каталог постачальників</h2><div class="actions"><input id="stockQ" placeholder="Назва, модель або штрихкод">${btn("Знайти", "lookup", "primary")}${btn("Сканувати", "scan")}</div>
    <div id="stockRows"></div><div id="history"></div>`);
  $("#stockQ").onkeydown = (e) => {
    if (e.key === "Enter") action("lookup").catch(report);
  };
}
async function historyChart(i, days) {
  const x = matches[i],
    rows = await api(
      "/history?" + new URLSearchParams({ site: x.site, sku: x.sku, days }),
    );
  const a = rows.map((r) => r.price),
    lo = Math.min(...a),
    hi = Math.max(...a);
  const point = (r, n) => [
    20 + (n * 540) / Math.max(1, rows.length - 1),
    130 - ((r.price - lo) * 105) / (hi - lo || 1),
  ];
  $("#history").innerHTML =
    `<h3>${esc(x.site + " · " + x.sku)}</h3><div class="actions">${[7, 30, 90].map((d) => btn(d + " дн.", "history:" + i + ":" + d, d === days ? "active" : "")).join("")}</div>` +
    (rows.length
      ? `<svg viewBox="0 0 580 155" id="chart" aria-label="Ціни за днями спостережень"><polyline fill="none" stroke="#4388ef" stroke-width="3" points="${rows.map(point).join(" ")}"/>${rows.map((r, n) => `<circle cx="${point(r, n)[0]}" cy="${point(r, n)[1]}" r="4" fill="#4388ef"><title>${r.day} · ${money(r.price)}</title></circle>`).join("")}</svg>
    <p>Мінімум ${money(lo)} · Максимум ${money(hi)}</p>` +
        rows
          .reverse()
          .map(
            (r) =>
              `<div class="line">${r.day} · ${money(r.price)} · ${esc(r.stock)}</div>`,
          )
          .join("")
      : "Ще немає спостережень. Дані записуються під час синхронізації.");
  $("#history").scrollIntoView();
}
async function scan(field) {
  if (!window.BarcodeDetector || !navigator.mediaDevices)
    throw Error("Камера або розпізнавання недоступні. Введіть код вручну.");
  const dlg = $("#scan"),
    v = $("video"),
    detector = new BarcodeDetector();
  const stream = await navigator.mediaDevices.getUserMedia({
    video: { facingMode: "environment" },
  });
  dlg.onclose = () => stream.getTracks().forEach((t) => t.stop());
  dlg.showModal();
  v.srcObject = stream;
  try {
    await v.play();
    while (dlg.open) {
      const [found] = await detector.detect(v);
      if (found) {
        (field || $("#stockQ")).value = found.rawValue;
        dlg.close();
        if (!field) await action("lookup");
        break;
      }
      await new Promise((r) => setTimeout(r, 250));
    }
  } finally {
    dlg.close();
  }
}
// A module is shared across revisits. Retry only assets that failed to load.
const sectionAssets = new Map();
function loadSection(name) {
  return Promise.all(["css","js"].map(ext => {
    const url = "/crm/static/" + name + "." + ext;
    if (!sectionAssets.has(url)) {
      const pending = new Promise((resolve,reject) => {
        const el = document.createElement(ext === "js" ? "script" : "link");
        if (ext === "js") el.src = url;
        else { el.rel = "stylesheet"; el.href = url; }
        el.onload = () => resolve();
        el.onerror = () => {
          el.remove();
          sectionAssets.delete(url);
          reject(Error("Не вдалося завантажити розділ. Оновіть сторінку."));
        };
        document.head.append(el);
      });
      sectionAssets.set(url,pending);
    }
    return sectionAssets.get(url);
  }));
}
async function show(which, ready = false, orderId = 0) {
  if (which === "chat") return location.assign("/projects?chat");
  tab = which;
  const focus = which === "list" || which === "bin" ? null : 0;
  const [loaded] = await Promise.all([ready ? true : reload(focus), which === "list" ? loadSection("kanban") : null]);
  if (!loaded || tab !== which) return;
  current = null;
  if (tab === "list" || tab === "bin") list();
  if (tab === "stock") stock();
  const sections = {
    flow: "Реєстр проєктів",
    warehouse: "Склад",
    orders: "Закупівлі",
    finance: "Фінанси",
    director: "Панель директора",
    dashboard: "Аналітика",
    manage: "Налаштування",
  };
  const section = sections[tab];
  $("main > .row h1").textContent = section || "Проєкти";
  if (section) {
    $("#create").hidden = true;
    $("#tabs").innerHTML =
      btn("← Проєкти", "tab:list") +
      (tab === "warehouse" && !tech ? btn("Закупівлі", "tab:orders") : "") +
      (tab === "orders" ? btn("Склад", "tab:warehouse") : "") +
      (admin && included("dashboard") && included("finance") && ["finance","dashboard","flow"].includes(tab) ? btn("Панель директора","tab:director") : "") +
      (tab === "director" ? btn("Реєстр і віхи","tab:flow") + btn("Фінанси","tab:finance") + btn("Аналітика","tab:dashboard") : "") +
      (tab === "dashboard" && included("finance") ? btn("Фінанси", "tab:finance") : "") +
      (tab === "finance" && included("dashboard") ? btn("Аналітика", "tab:dashboard") : "");
  }
  if (tab === "director") {
    await loadSection("director");
    if (tab === "director") return window.showDirector();
    return;
  }
  if (tab === "flow") return window.projectFlow();
  if (tab === "finance") {
    await loadSection("finance");
    if (tab === "finance") return financeView();
    return;
  }
  if (tab === "dashboard") return dashboard();
  if (tab === "warehouse") return warehouse();
  if (tab === "orders") return purchases(0, { q: "", status: "", selected: orderId });
  if (tab === "alerts")
    screenEl.innerHTML = panel(
      `<h2>Сповіщення</h2><div class="actions">${btn("Позначити прочитаними", "seen")}${btn(state.telegram ? "Вимкнути Telegram" : "Увімкнути Telegram", "tg")}</div><p class="muted">Для зведень потрібен налаштований бот і прив’язаний чат. У Telegram надходить лише кількість нових подій.</p>` +
        state.alerts
          .map(
            (x) =>
              `<div class="line">${x.seen ? "" : "● "}${esc(x.msg)} <small>${esc(x.stamp)}</small></div>`,
          )
          .join(""),
    );
  if (tab === "assistant") {
    screenEl.innerHTML = panel(`<h2>Помічник проєктів</h2>
      <div class="actions" id="askTopics">${["Що потребує уваги?", "Прострочені проєкти", "Терміни на тиждень", "Строк дії КП", "Високий пріоритет", "Без дати"].map(x => `<button type="button">${x}</button>`).join("")}</div>
      <form id="askForm">
        <label>Запитання про проєкти<input required minlength="2" maxlength="320" name="question" placeholder="Які КП потрібно оновити?"></label>
        <div class="actions"><button class="primary">Запитати</button>
        <label><input type="checkbox" name="cloud" style="width:auto"> Дозволити Groq визначити тему запитання</label></div>
        <small>За замовчуванням пошук локальний. Якщо дозволити ШІ, до Groq надійде текст запитання. Не вводьте дані клієнта.</small>
      </form><div id="askResult" role="status"></div>`) + panel(`<h2>Чернетка специфікації</h2>
  <p class="muted">Якщо налаштовано Groq, опис буде надіслано ШІ. Не вказуйте дані клієнта. Обладнання підбирається з локальних прайсів.</p>
  <textarea id="brief" placeholder="Наприклад, відеоспостереження на складі, нічна зйомка"></textarea>
  <div class="grid"><label>Камер<input id="cams" type="number" min="0" value="0"></label><label>Днів архіву<input type="number" id="days" value="30"></label><label>Мбіт/с на камеру<input type="number" id="rate" value="4"></label></div>
  ${btn("Підібрати", "plan", "primary")}<div id="plan"></div>`);
    const form = $("#askForm"), result = $("#askResult");
    const input = form.elements.question, submit = form.querySelector("button");
    $("#askTopics").onclick = e => {
      if (e.target.tagName !== "BUTTON" || submit.disabled) return;
      input.value = e.target.textContent;
      form.requestSubmit();
    };
    form.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled || input.value.trim().length < 2) return;
      const cloud = form.elements.cloud.checked;
      submit.disabled = input.disabled = true;
      result.textContent = "Перевіряю проєкти…";
      try {
        const d = await api("/assistant", {text:input.value.trim(), use_ai:cloud});
        result.innerHTML = `<h3>${esc(d.title)} · ${d.count}</h3>
          <small>${d.ai ? "Тему визначив Groq" : cloud ? "Використано локальний пошук" : "Локальний пошук"} · ${esc(d.hint)}</small>` +
          d.items.map(item => `<div class="line"><a href="/projects?job=${item.id}">${esc(item.name)} · №${item.id}</a><span>${esc(item.reason)}</span></div>`).join("") +
          (d.count > d.items.length ? "<p>Показано перші 12. Уточніть тему для вужчого списку.</p>" : "");
      } catch (err) { result.textContent = err.message; }
      finally { submit.disabled = input.disabled = false; }
    };
  }
  if (tab === "manage") {
    const d = await api("/admin");
    const feed = await (await fetch("/api/sync-status")).json();
    screenEl.innerHTML =
      tiles([
        ["Сервер", Math.floor(d.uptime / 60) + " хв"],
        ["Вільно", d.free + " ГБ"],
        ["Копія баз", d.backup || "Очікується"],
        ["Обслуговування", d.error || "OK"],
      ]) +
      panel(
        `<h2>Синхронізація прайсів</h2><p>${esc(feed.at || "Після запуску ще не було оновлень")} · ${esc(feed.message)}</p>`,
      ) +
      panel(
        `<h2>Правила комплектації</h2><p>За кожну одиницю товару з указаним словом пропонувати роботу або матеріал із 1С.</p>
      <div class="grid"><label>Фрагмент назви<input id="word" placeholder="камера"></label><label>Коефіцієнт<input type="number" id="factor" value="1" step=".01"></label>
      <label>Тип<select id="kind"><option value="work">Робота</option><option value="part">Матеріал</option></select></label></div>
      <div class="actions"><input id="onec" placeholder="Назва або код 1С">${btn("Знайти в 1С", "findRule")}</div><div id="choice"></div>` +
          state.rules
            .map(
              (r) =>
                `<div class="line"><strong>${esc(r.keyword)} → ${esc(r.title)} × ${r.factor}</strong>${btn("Видалити", "delRule:" + r.id)}</div>`,
            )
            .join(""),
      ) +
      panel(
        "<h2>Журнал проєктів</h2>" +
          d.events
            .map(
              (e) =>
                `<div class="line">${esc(e.stamp)} · ${esc(byId(e.actor))} · ${esc(e.action)} ${e.job ? "№" + e.job : ""}</div>`,
            )
            .join(""),
      );
  }
}
async function action(code) {
  if (code.startsWith("discuss:"))
    return openChat("project/" + code.split(":")[1]);
  const [op, a, b] = code.split(":"),
    id = Number(a);
  if (op === "tab") {
    if (["flow", "orders", "warehouse", "finance", "dashboard", "director", "manage"].includes(a))
      return location.assign("/projects?section=" + a);
    if (new URLSearchParams(location.search).has("section") && a === "list")
      return location.assign("/projects");
    return show(a);
  }
  if (op === "open") return detail(id);
  if (op === "buy") return purchases(id);
  if (op === "copy") {
    const files =
      permitted("project_files") && !!current.files.length &&
      confirm(
        "Додати до копії також усі вкладення? Натисніть «Скасувати», щоб скопіювати лише кошторис.",
      );
    const d = await api(
      "/" + current.id + "/copy?rev=" + current.rev + "&files=" + files,
      {},
    );
    location.href = "/proposal?project=" + d.id;
    return;
  }
  if (op === "save") {
    const p = {
      ...current,
      name: $("#name").value,
      lead: +$("#lead").value,
      stage: +$("#stage").value,
      expires: $("#expires").value || null,
      travel: +$("#travel").value,
      expenses: +$("#expenses").value,
      team: Array.from(
        document.querySelectorAll(".team:checked"),
        (x) => +x.value,
      ),
    };
    await api("/" + p.id, p, "PUT");
    if (current?.id === p.id && await reload(p.id)) return detail(p.id);
    return;
  }
  if (op === "restore" || op === "trash") {
    if (op === "trash" && !confirm("Перемістити у кошик?")) return;
    const job = op === "trash" ? current : state.jobs.find((x) => x.id === id);
    await api(
      "/" + job.id + "/archive?value=" + (op === "trash") + "&rev=" + job.rev,
      {},
    );
    return show("list");
  }
  if (
    op === "version" &&
    confirm("Відновити як нову версію? Поточна залишиться в історії.")
  ) {
    const job = current;
    await api(
      "/" + job.id + "/version/" + id + "?current=" + job.rev,
      {},
    );
    if (current === job && await reload(job.id)) return detail(job.id);
    return;
  }
  if (op === "tg" || op === "seen") {
    await api(
      "/alerts?telegram=" +
        (op === "tg" ? !state.telegram : state.telegram) +
        "&seen=" +
        (op === "seen"),
      {},
    );
    window.dispatchEvent(new Event("cvit:alerts-refresh"));
    return show("alerts");
  }
  if (op === "lookup") {
    matches = await api("/stock?q=" + encodeURIComponent($("#stockQ").value));
    $("#history").innerHTML = "";
    $("#stockRows").innerHTML =
      matches
        .map(
          (x, i) =>
            `<div class="line"><strong>${esc(x.name)}<small>${esc(x.site)} · ${esc(x.sku)}</small></strong>${esc(x.stock)} ${tech ? "" : money(x.price)} ${!tech && x.sku ? btn("Історія", "history:" + i + ":30") : ""}</div>`,
        )
        .join("") || "Збігів не знайдено";
  }
  if (op === "scan") return scan();
  if (op === "history") return historyChart(id, +b);
  if (op === "plan") {
    $("#plan").textContent = "Пошук…";
    const d = await api("/engineer", {
      text: $("#brief").value,
      cameras: +$("#cams").value,
      days: +$("#days").value,
      mbps: +$("#rate").value,
    });
    suggestions = [];
    $("#plan").innerHTML =
      `<p>${d.ai ? "Поради ШІ" : "Локальний підбір"} · Архів ${d.tb} ТБ за безперервного запису без резерву</p>` +
      [...d.questions, ...d.checks]
        .map((q) => "<p>" + esc(q) + "</p>")
        .join("") +
      d.queries
        .map(
          (q, i) =>
            "<h3>" +
            esc(q) +
            "</h3>" +
            (d.options[i]
              .map((x) => {
                const n = suggestions.push(x) - 1;
                return `<label><input type="checkbox" value="${n}" class="use"> ${esc(x.name)} · ${esc(x.site)} · ${money(x.price)} · ${esc(x.stock)}</label><input aria-label="Кількість" id="qty${n}" type="number" min="1" value="${/камера/i.test(q) ? +$("#cams").value || 1 : 1}">`;
              })
              .join("") || "<p>Збігів немає</p>"),
        )
        .join("") +
      '<div id="compat" class="panel"></div>' +
      (permitted("project_create") ? btn("Створити з вибраних", "assemble") : "");
    const verify = () => {
      let channels = 0,
        ports = 0,
        tb = 0,
        band = 0;
      for (const box of document.querySelectorAll(".use:checked")) {
        const title = suggestions[+box.value].name.toLowerCase(),
          qty = Math.max(1, +$("#qty" + box.value).value);
        if (/реєстратор|регистратор|nvr/.test(title)) {
          channels +=
            Number(title.match(/(\d+)\s*[- ]?(?:кан|ch)/)?.[1] || 0) * qty;
          band += Number(title.match(/(\d+)\s*(?:мбіт|mbps)/)?.[1] || 0) * qty;
        }
        if (/poe/.test(title))
          ports +=
            Number(title.match(/(\d+)\s*(?:x|×|портів?)?\s*poe/)?.[1] || 0) *
            qty;
        if (/hdd|диск|накопичувач/.test(title))
          tb +=
            Number(
              title
                .match(/(\d+(?:[.,]\d+)?)\s*(?:тб|tb)/)?.[1]
                ?.replace(",", ".") || 0,
            ) * qty;
      }
      const checks = [
        ["Канали", channels, d.cameras],
        ["PoE-порти", ports, d.cameras],
        ["Мбіт/с", band, d.throughput],
        ["Архів, ТБ", tb, d.tb],
      ].filter((t) => t[2] > 0);
      $("#compat").dataset.issue = checks.some((t) => t[1] < t[2])
        ? "yes"
        : "no";
      $("#compat").innerHTML =
        "<b>Попередня перевірка за назвами</b><p>Для безперервного запису IP-камер із PoE. Звірте моделі, потужність і сумісність із паспортами.</p>" +
        checks
          .map(
            ([k, v, n]) =>
              `<p>${k} · ${v ? v + " / " + n + (v < n ? " — бракує" : " — достатньо за кількістю") : "потрібно " + n + ", даних немає"}</p>`,
          )
          .join("");
    };
    $("#plan").oninput = verify;
    verify();
  }
  if (op === "assemble") {
    const items = {};
    for (const box of document.querySelectorAll(".use:checked")) {
      const p = suggestions[+box.value];
      items[[p.sku, p.site, p.name].join("||")] = {
        ...p,
        qty: Math.max(1, +$("#qty" + box.value).value),
        unit: "шт",
      };
    }
    if (!Object.keys(items).length) throw Error("Виберіть обладнання");
    if (
      $("#compat")?.dataset.issue === "yes" &&
      !confirm(
        "Є неперевірені параметри або невідповідності. Зберегти як чернетку?",
      )
    )
      return;
    return newJob({ name: $("#brief").value.slice(0, 120), items });
  }
  if (op === "findRule") {
    ruleItems =
      (
        await (
          await fetch("/api/1c/items?q=" + encodeURIComponent($("#onec").value))
        ).json()
      ).results || [];
    $("#choice").innerHTML =
      ruleItems.map((x, i) => btn("+ " + x.name, "useRule:" + i)).join("") ||
      "Немає збігів";
  }
  if (op === "useRule") {
    await api("/rules", {
      keyword: $("#word").value,
      ref: ruleItems[id].ref_key,
      factor: +$("#factor").value,
      work: $("#kind").value === "work",
    });
    return show(tab);
  }
  if (op === "delRule" && confirm("Видалити правило?")) {
    await api("/rules/" + id, null, "DELETE");
    return show(tab);
  }
}
document.addEventListener("click", async (e) => {
  const el = e.target.closest("[data-fn]");
  if (!el) return;
  $("#error").textContent = "";
  el.disabled = true;
  const finish = window.cvitUI.busy();
  try {
    await action(el.dataset.fn);
  } catch (err) {
    report(err);
  } finally {
    finish();
    el.disabled = false;
  }
});
async function start() {
  const query = new URLSearchParams(location.search);
  const section = query.get("section");
  if (section) {
    await reload(0);
    if (
      section === "flow" || section === "warehouse" ||
      (section === "orders" && !tech) ||
      (admin && section === "director" && included("dashboard") && included("finance")) ||
      (admin && ["finance", "dashboard", "manage"].includes(section))
    )
      return show(section, true, Number(query.get("order")) || 0);
    return location.replace("/projects");
  }
  if (query.has("job")) {
    const id = Number(query.get("job"));
    if (!Number.isSafeInteger(id) || id < 1) return show("list");
    const [context, project] = await Promise.allSettled([reload(id), api("/" + id)]);
    if (context.status === "rejected") throw context.reason;
    if (!context.value || tab !== "list") return;
    if (project.status === "rejected") {
      if (project.reason.denied) await show("list");
      throw project.reason;
    }
    return detail(id, project.value);
  }
  if (query.has("catalog")) {
    await show("stock");
    $("#stockQ").value = query.get("catalog");
    await action("lookup");
    if (query.has("site")) {
      const index = matches.findIndex(x => x.site === query.get("site") &&
        (x.sku || "") === query.get("sku") && x.name === query.get("product"));
      const row = $("#stockRows").children[index];
      if (row) {
        row.style.background = "var(--selection)";
        row.scrollIntoView({block:"center"});
      } else $("#history").textContent = "Вибрана пропозиція вже недоступна.";
    }
    return;
  }
  if (query.has("chat"))
    return openChat(query.get("chat") || "team/0", !query.get("chat"));
  if (query.get("site") && query.get("sku")) {
    await show("stock");
    $("#stockQ").value = query.get("sku");
    if (!tech) {
      matches = [{ sku: query.get("sku"), site: query.get("site") }];
      await historyChart(0, 30);
    }
  } else await show("list");
}
window.addEventListener("cvit:alerts-seen", async () => {
  if (!state) return;
  try {
    const fresh = await api("?focus=0");
    if (fresh.uid !== state.uid) return;
    state.alerts = fresh.alerts;
    const button = $('[data-fn="tab:alerts"]');
    if (button) button.textContent = "Сповіщення · " + fresh.alerts.filter(a=>!a.seen).length;
    if (tab === "alerts") await show("alerts",true);
  } catch (err) { report(err); }
});
start().catch(report).finally(window.cvitUI.busy());

let counts = {},
  drafts = new Map();
function renderChatTotal(total) {
  const badge = $('[data-fn="tab:chat"]');
  if (badge) badge.textContent = "Чати" + (total ? " · " + total : "");
}
function sharedChatTotal() {
  if (!state || $("#rooms")) return false;
  const n = window.cvitShell?.chatTotal?.(state.uid);
  if (n == null) return false;
  renderChatTotal(n);
  return true;
}
let updatingCounts = false, countsPending = false;
async function refreshCounts() {
  if (document.hidden || !state || !included("chat") || sharedChatTotal()) return;
  if (updatingCounts) {
    countsPending = true;
    return;
  }
  updatingCounts = true;
  const rooms = $("#rooms"), account = state.uid;
  try {
    const result = await api(rooms ? "/chat?preview=true" : "/chat");
    if (state.uid !== account || rooms !== $("#rooms")) return;
    if (rooms) {
      previews = result;
      counts = Object.fromEntries(Object.entries(result).map(([key, item]) => [key, item.unread]));
      redraw();
    } else {
      if (sharedChatTotal()) return;
      counts = result;
    }
    const total = Object.values(counts).reduce((a, b) => a + b, 0);
    window.cvitShell?.showUnread?.(total);
    renderChatTotal(total);
    for (const opt of document.querySelectorAll("#rooms option")) {
      const n = counts[opt.value];
      opt.textContent = opt.dataset.label + (n ? " (" + n + ")" : "");
    }
  } finally {
    updatingCounts = false;
    if (countsPending) {
      countsPending = false;
      refreshCounts().catch(() => {});
    }
  }
}
window.addEventListener("cvit:chat-total", sharedChatTotal);
window.addEventListener("cvit:inbox", () => refreshCounts().catch(() => {}));
setInterval(() => refreshCounts().catch(() => {}), 10000);
let filter = "all",
  term = "",
  previews = {},
  redraw = () => {};
async function openChat(room = "team/0", initial = false) {
  if (!location.search.includes("chat"))
    return location.assign("/projects?chat=" + room);
  document.body.classList.add("messenger");
  document.title = "Чати · CVIT";
  document.body.classList.toggle("directory", initial);

  tab = "chat";
  await reload();
  const groups = await api("/groups"),
    g = groups.find((x) => !x.join && room === "group/" + x.id);
  const group = (title, rows) =>
    `<optgroup label="${title}">${rows.map(([key, label]) => `<option value="${key}" data-label="${esc(label)}">${esc(label)}</option>`).join("")}</optgroup>`;
  screenEl.innerHTML =
    panel(`<div id="directory"><div class="row"><h2>Чати</h2><button id="newGroup">＋ Група</button></div><input id="roomQuery" type="search" placeholder="Пошук розмов…" aria-label="Пошук розмов"><div id="filters"></div><div id="roomList"></div></div><div id="conversation"><div id="chatHead"><button id="backChat" aria-label="До списку">←</button><div id="roomName"></div><button id="infoToggle" aria-label="Відомості про чат">•••</button></div><select hidden id="rooms" aria-label="Розмова">
 ${group(
   "Мої групи",
   groups
     .filter((x) => !x.join)
     .map((x) => ["group/" + x.id, x.icon + " " + x.name]),
 )}
 ${group("Команда", [["team/0", "Загальний чат"]])}
 ${group(
   "Особисті",
   state.people
     .filter((x) => x.id !== state.uid)
     .map((x) => ["dm/" + x.id, x.name + " · №" + x.id]),
 )}
 ${group(
   "Проєкти",
   state.jobs
     .filter((x) => !x.archived)
     .map((x) => ["project/" + x.id, x.name + " · №" + x.id]),
 )}
 </select><div id="chatInfo" hidden><div class="actions" id="controls"></div><small id="online"></small><p id="audience" class="muted"></p></div><button id="older" hidden>Показати попередні</button>
 <div id="pin" style="max-height:100px;overflow:auto"></div><div id="thread" role="log" aria-label="Повідомлення"></div>
 <div id="chatReply" hidden><span></span><button aria-label="Скасувати відповідь">×</button></div>
 <div id="mentionMenu" hidden></div>
 <div class="actions"><button id="mentionBtn" title="Згадати учасника">@</button><label class="action">Файл<input hidden type="file" id="documentFile" accept=".pdf,.xlsx,.docx,.dwg,.dxf"></label><label class="action">Фото<input hidden type="file" id="photo" accept="image/jpeg,image/png,image/webp"></label><button id="mic">🎙 Запис</button><button hidden id="share"></button></div><form id="compose"><textarea rows="2" placeholder="Повідомлення…" required maxlength="4000"></textarea><button class="primary">Надіслати</button></form><small id="chatStatus"></small></div>`);
  const select = $("#rooms"),
    log = $("#thread"),
    form = $("#compose"),
    field = form.querySelector("textarea"),
    older = $("#older"),
    status = $("#chatStatus");
  select.value = room;
  if (!select.value) {
    screenEl.textContent = "Чат недоступний";
    return;
  }
  const options = [...select.options],
    pinKey = "cvit.favourites." + state.uid;
  let fav = JSON.parse(localStorage.getItem(pinKey) || "[]");
  const label = (o) => o.dataset.label;
  const avatar = (o) =>
    `<span class="face ${o.value.split("/")[0]}">${esc(
      o.value.startsWith("group")
        ? label(o).split(" ")[0]
        : o.value.startsWith("project")
          ? "#"
          : label(o)
              .split(" ")
              .slice(0, 2)
              .map((w) => w[0])
              .join("")
              .toUpperCase(),
    )}</span>`;
  const chosen = select.selectedOptions[0];
  if (!initial) history.replaceState(null, "", "/projects?chat=" + room);
  $("#roomName").innerHTML =
    avatar(chosen) +
    `<div><b>${esc(label(chosen))}</b><small>${esc(chosen.parentNode.label)}</small></div>`;
  $("#infoToggle").onclick = () =>
    ($("#chatInfo").hidden = !$("#chatInfo").hidden);
  $("#backChat").onclick = () => {
    document.body.classList.add("directory");
    history.replaceState(null, "", "/projects?chat");
  };
  const filters = [
    ["all", "Усі"],
    ["new", "Нові"],
    ["mentions", "@ Мене"],
    ["dm", "Люди"],
    ["group", "Групи"],
    ["project", "Проєкти"],
  ];
  const query = $("#roomQuery");
  query.value = term;
  query.oninput = () => {
    term = query.value;
    redraw();
  };
  $("#filters").onclick = (e) => {
    if (e.target.dataset.filter) {
      filter = e.target.dataset.filter;
      redraw();
    }
  };
  $("#roomList").onclick = (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    if (btn.dataset.fav) {
      const key = btn.dataset.fav;
      fav = fav.includes(key) ? fav.filter((x) => x !== key) : [...fav, key];
      localStorage.setItem(pinKey, JSON.stringify(fav));
      redraw();
    } else openChat(btn.dataset.room).catch(report);
  };
  redraw = () => {
    if (!select.isConnected) return;
    $("#filters").innerHTML = filters
      .map(
        ([k, t]) =>
          `<button class="${k === filter ? "active" : ""}" data-filter="${k}">${t}</button>`,
      )
      .join("");
    const list = options
      .filter(
        (o) =>
          (filter === "all" ||
            (filter === "mentions"
              ? previews[o.value]?.mentioned
              : filter === "new"
                ? counts[o.value]
                : o.value.startsWith(filter + "/"))) &&
          label(o).toLowerCase().includes(term.trim().toLowerCase()),
      )
      .sort(
        (a, b) =>
          Number(fav.includes(b.value)) - Number(fav.includes(a.value)) ||
          (previews[b.value]?.id || 0) - (previews[a.value]?.id || 0),
      );
    $("#roomList").innerHTML =
      list
        .map((o) => {
          const key = o.value,
            m = previews[key],
            pinned = fav.includes(key);
          return `<div class="entry ${key === room ? "selected" : ""}"><button data-room="${key}">${avatar(o)}<span class="summary"><b>${esc(label(o))}</b><small>${esc(m?.snippet || o.parentNode.label)}</small></span><span class="meta"><small>${esc(m?.stamp?.slice(11, 16) || "")}</small>${counts[key] ? `<i>${m?.mentioned ? "@ " : ""}${counts[key]}</i>` : ""}</span></button><button title="${pinned ? "Відкріпити" : "Закріпити"}" data-fav="${key}">${pinned ? "★" : "☆"}</button></div>`;
        })
        .join("") || '<p class="muted">Немає розмов за цим фільтром</p>';
  };
  redraw();

  select.onchange = () => openChat(select.value).catch(report);
  $("#audience").textContent = room.startsWith("dm")
    ? "Лише ви та співрозмовник"
    : room.startsWith("project")
      ? "Команда проєкту й адміністратори, включно з майбутніми учасниками"
      : g
        ? "Учасники групи, включно з майбутніми учасниками"
        : "Усі працівники, включно з монтажниками";
  field.value = drafts.get(room) || "";
  const replyBox = $("#chatReply"),
    menu = $("#mentionMenu");
  let members = [],
    reply = null;
  function setReply(article) {
    reply = article ? Number(article.dataset.mid) : null;
    replyBox.hidden = !reply;
    replyBox.querySelector("span").textContent = article
      ? article.querySelector(".sender").textContent +
        " · " +
        article.querySelector(".body").textContent.slice(0, 160)
      : "";
    field.focus();
  }
  replyBox.querySelector("button").onclick = () => setReply(null);
  function suggestions() {
    const match = /(?:^|\s)@([^@\n]*)$/.exec(
      field.value.slice(0, field.selectionStart),
    );
    const people = match
      ? members.filter((x) =>
          x.name.toLowerCase().includes(match[1].toLowerCase()),
        )
      : [];
    menu.hidden = !people.length;
    menu.replaceChildren(
      ...people.map((person) => {
        const btn = document.createElement("button");
        btn.textContent = person.name + " · №" + person.id;
        const end = field.selectionStart;
        btn.onclick = () => {
          field.setRangeText(
            "@" + person.name + "#" + person.id + " ",
            end - match[1].length - 1,
            end,
            "end",
          );
          drafts.set(room, field.value);
          menu.hidden = true;
          field.focus();
        };
        return btn;
      }),
    );
  }
  $("#mentionBtn").onclick = () => {
    if (!members.length) {
      status.textContent = "У чаті немає інших учасників";
      return;
    }
    if (!menu.hidden) {
      menu.hidden = true;
      return;
    }
    const before = field.value.slice(0, field.selectionStart);
    field.setRangeText(
      before && !/\s$/.test(before) ? " @" : "@",
      field.selectionStart,
      field.selectionEnd,
      "end",
    );
    field.focus();
    field.oninput();
  };
  field.oninput = () => {
    drafts.set(room, field.value);
    suggestions();
  };
  field.onkeydown = (e) => {
    if (e.key === "Escape") {
      menu.hidden = true;
      return;
    }
    if (!menu.hidden && e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      menu.firstElementChild.click();
      return;
    }
    if (
      e.key === "Enter" &&
      !e.shiftKey &&
      !e.isComposing &&
      matchMedia("(pointer:fine)").matches
    ) {
      e.preventDefault();
      form.requestSubmit();
    }
  };
  const path = "/chat/" + room;
  let first = 0,
    last = 0,
    seen = 0,
    busy = false,
    jump = true;
  const bottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < 45;
  const isAdmin = g?.admins.includes(state.uid);
  $("#newGroup").onclick = () => groupForm();
  $("#controls").innerHTML =
    groups
      .filter((x) => x.join)
      .map(
        (x) =>
          `<button data-join="${x.id}">Вступити · ${esc(x.icon + " " + x.name)}</button>`,
      )
      .join("") +
    (g
      ? `<details><summary>Учасники · ${g.members.length}</summary>${g.members.map((i) => esc(byId(i)) + (g.admins.includes(i) ? " ★" : "")).join(", ")}</details>${isAdmin ? '<button id="manageGroup">Керувати</button>' : ""}<button id="leave">Вийти з групи</button>`
      : "");
  if (isAdmin) $("#manageGroup").onclick = () => groupForm(g);
  $("#controls").onclick = async (e) => {
    const id = e.target.dataset.join;
    if (
      !id &&
      !(
        e.target.id === "leave" &&
        confirm("Вийти з групи? Ви втратите доступ до історії.")
      )
    )
      return;
    try {
      await api("/groups/" + (id || g.id) + "?join=" + !!id, {});
      await openChat(id ? "group/" + id : "team/0");
    } catch (err) {
      report(err);
    }
  };
  if (g)
    $("#audience").textContent = g.public
      ? "Відкрита група · усі працівники можуть вступити"
      : "Закрита група · лише учасники";
  const pin = $("#pin"),
    online = $("#online");
  const pending = sessionStorage.getItem("cvit-service-draft");
  if (pending) {
    sessionStorage.removeItem("cvit-service-draft");
    try {
      const draft = JSON.parse(pending);
      if (draft.uid === state.uid && draft.room === room && room.startsWith("dm/") &&
          draft.expires > Date.now() && typeof draft.body === "string" && !field.value) {
        field.value = draft.body.slice(0, field.maxLength);
        field.oninput();
        field.focus();
      }
    } catch { /* An obsolete draft must not block the chat. */ }
  }
  const shared = sessionStorage.getItem("chatProduct");
  if (shared) {
    const b = $("#share");
    b.hidden = false;
    b.textContent = "Вставити товар · " + shared.slice(0, 40);
    b.onclick = () => {
      field.value += shared;
      field.oninput();
      field.focus();
      sessionStorage.removeItem("chatProduct");
      b.hidden = true;
    };
  }
  const media = async (file) => {
    const fd = new FormData();
    if (file.size > 10485760) {
      status.textContent = "Ліміт файлу 10 МБ";
      return;
    }
    fd.append("file", file, file.name || "media");
    try {
      const parent = reply;
      await api(path + "/media" + (parent ? "?reply=" + parent : ""), fd);
      if (reply === parent) {
        reply = null;
        replyBox.hidden = true;
      }
      jump = true;
      await poll();
    } catch (e) {
      report(e);
    }
  };
  $("#documentFile").onchange = $("#photo").onchange = (e) => {
    const file = e.target.files[0];
    if (file) media(file);
    e.target.value = "";
  };
  const mic = $("#mic");
  let recorder;
  mic.onclick = async () => {
    if (recorder?.state === "recording") {
      recorder.stop();
      return;
    }
    if (!navigator.mediaDevices || !window.MediaRecorder)
      return report(Error("Для запису потрібен HTTPS і підтримка мікрофона."));
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!mic.isConnected) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      const rec = (recorder = new MediaRecorder(stream)),
        chunks = [];
      rec.ondataavailable = (e) => chunks.push(e.data);
      const stop = setInterval(() => {
        if (!mic.isConnected || Date.now() - started >= 120000) {
          clearInterval(stop);
          if (rec.state === "recording") rec.stop();
        }
      }, 500);
      const started = Date.now();
      rec.onstop = () => {
        clearInterval(stop);
        stream.getTracks().forEach((t) => t.stop());
        mic.textContent = "🎙 Запис";
        if (mic.isConnected && confirm("Надіслати запис у цей чат?"))
          media(new Blob(chunks, { type: rec.mimeType || chunks[0]?.type }));
      };
      rec.start();
      mic.textContent = "⏹ Зупинити";
    } catch (e) {
      stream?.getTracks().forEach((t) => t.stop());
      report(e);
    }
  };
  log.onclick = async (e) => {
    const b = e.target.closest("button[data-op]");
    if (!b) return;
    const article = b.closest("article"),
      op = b.dataset.op;
    try {
      if (op === "reply") {
        setReply(article);
        return;
      }
      if (op === "task") {
        chatTask(b, article.querySelector(".body").textContent, members);
        return;
      }
      await api(
        path +
          "/action?mid=" +
          article.dataset.mid +
          "&op=" +
          encodeURIComponent(op),
        {},
      );
      await info();
    } catch (err) {
      report(err);
    }
  };
  async function info() {
    const d = await api(path + "/info?first=" + first + "&last=" + last);
    if (!log.isConnected) return;
    members = d.members;
    for (const el of log.querySelectorAll(".receipt")) {
      const id = Number(el.closest("article").dataset.mid);
      const readers = d.readers.filter((x) => x.upto >= id);
      el.textContent = readers.length
        ? "✓✓ Прочитано" +
          (room.startsWith("dm/") ? "" : " · " + readers.length)
        : "✓ Надіслано";
      el.title = readers.map((x) => byId(x.uid)).join(", ");
    }
    pin.textContent = d.pin ? "📌 " + d.pin : "";
    online.textContent = "У чатах онлайн · " + d.online.map(byId).join(", ");
    for (const b of log.querySelectorAll("[data-emoji]")) {
      const n = d.reactions.find(
        (r) =>
          r.mid === +b.closest("article").dataset.mid &&
          r.emoji === b.dataset.op,
      )?.n;
      b.textContent = b.dataset.op + (n ? " " + n : "");
    }
  }
  function renderMessage(m) {
    const mine = m.author === state.uid,
      url = "/api/projects" + path + "/media/" + m.id;
    const media = !m.mime
      ? ""
      : m.mime.startsWith("image")
        ? `<img style="display:block;max-width:100%;max-height:300px" src="${url}" alt="Фото">`
        : m.mime.startsWith("audio")
          ? `<audio controls style="max-width:100%" src="${url}"></audio>`
          : `<a class="chat-file" href="${url}" download>↓ Завантажити файл</a>`;
    const quote = m.reply
      ? `<div class="chat-quote"><strong>${esc(m.quoted_by)}</strong> · ${esc(m.quote)}</div>`
      : "";
    const tools = ["👍", "❤️", "✅"]
      .map((x) => `<button data-emoji data-op="${x}">${x}</button>`)
      .join("");
    return `<article data-mid="${m.id}" class="${mine ? "mine" : ""}"><small><b class="sender">${esc(m.name || "Працівник")}</b> · ${esc(m.stamp)}${m.mentions.includes(state.uid) ? ' <b class="chat-mention">@ Вас згадали</b>' : ""}</small>${quote}<span class="body">${esc(m.body)}</span>${media}<div class="msg-tools">${tools}${isAdmin ? '<button data-op="pin" title="Закріпити або зняти">📌</button>' : ""}<button data-op="reply">Відповісти</button><button data-op="task">+ Задача</button></div>${mine ? '<small class="receipt"></small>' : ""}</article>`;
  }
  let pendingRefresh = false;
  async function poll(back = false) {
    if (!log.isConnected || document.hidden) return;
    if (busy) {
      pendingRefresh = true;
      return;
    }
    busy = true;
    try {
      const rows = await api(
        path + (back ? "?before=" + first : "?after=" + last),
      );
      if (!log.isConnected) return;
      const height = log.scrollHeight,
        follow = jump || bottom();
      if (back || !last) older.hidden = rows.length < 50;
      if (rows.length) {
        const html = rows.map(renderMessage).join("");
        log.insertAdjacentHTML(back ? "afterbegin" : "beforeend", html);
        if (!first || back) first = rows[0].id;
        if (back) log.scrollTop += log.scrollHeight - height;
        else {
          // One live refresh may cover more than a page of new messages.
          if (last && rows.length === 50) pendingRefresh = true;
          last = rows.at(-1).id;
          if (follow) log.scrollTop = log.scrollHeight;
          jump = false;
        }
      }
      await info();
      if (!back && rows.length && follow) log.scrollTop = log.scrollHeight;
      status.textContent = !last
        ? "Тут ще немає повідомлень"
        : bottom()
          ? ""
          : "Прокрутіть донизу для останніх повідомлень";
      if (log.clientHeight && last > seen && bottom() && !document.hidden) {
        if (!state.license?.readonly) await api(path + "/seen?upto=" + last, {});
        seen = last;
        await refreshCounts();
      }
    } catch (e) {
      status.textContent = e.message;
      if (e.denied) {
        socket?.close();
        pin.textContent = "";
        log.closest("#conversation").replaceChildren(status);
        clearInterval(timer);
      }
    } finally {
      busy = false;
      if (pendingRefresh) {
        pendingRefresh = false;
        queueMicrotask(() => poll());
      }
    }
  }
  log.onscroll = () => {
    if (!busy && last > seen && bottom()) poll();
  };
  older.onclick = () => poll(true);
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (!field.value.trim() || field.disabled) return;
    field.disabled = true;
    try {
      await api(path, { body: field.value, reply });
      replyBox.hidden = true;
      reply = null;
      menu.hidden = true;
      drafts.delete(room);
      field.value = "";
      jump = true;
      await poll();
    } catch (err) {
      status.textContent = err.message;
    } finally {
      field.disabled = false;
      if (field.isConnected) field.focus();
    }
  };
  let socket,
    lastCheck = 0;
  function connect() {
    socket = new WebSocket(
      (location.protocol === "https:" ? "wss:" : "ws:") +
        "//" +
        location.host +
        "/api/projects" +
        path +
        "/live",
    );
    socket.onmessage = () => poll();
    socket.onopen = () => poll();
    socket.onclose = () => {
      if (log.isConnected)
        setTimeout(() => {
          if (log.isConnected) connect();
        }, 12000);
    };
  }
  const timer = setInterval(() => {
    if (!log.isConnected) {
      socket?.close();
      clearInterval(timer);
      return;
    }
    if (!document.hidden && (socket?.readyState !== 1 || Date.now() - lastCheck > 15000)) {
      lastCheck = Date.now();
      poll();
    }
  }, 3000);
  connect();
  await refreshCounts();
  await poll();
}
function chatTask(button, body, members) {
  const dialog = document.createElement("dialog");
  const uid = state.uid;
  dialog.innerHTML = `<form><h2>Задача з повідомлення</h2>
  <label>Назва<textarea name="title" maxlength="300" required></textarea></label>
  <label>Виконавець<select name="assignee"><option value="${uid}">Я</option>${members.map((x) => `<option value="${x.id}">${esc(x.name)} · №${x.id}</option>`).join("")}</select></label>
  <div class="grid"><label>Термін<input type="date" name="due"></label><label>Пріоритет<select name="priority"><option value="normal">Звичайний</option><option value="high">Високий</option><option value="low">Низький</option></select></label></div>
  <p class="muted">Назву бачитимуть виконавець і адміністратори CRM. Перевірте, чи можна передати цей текст. Вкладення залишаться в чаті.</p>
  <p role="alert"></p><div class="actions"><button type="button">Скасувати</button><button class="primary">Створити</button></div></form>`;
  const form = dialog.querySelector("form");
  form.elements.title.value = body.slice(0, 300);
  form.querySelector("button").onclick = () => dialog.close();
  dialog.onclose = () => dialog.remove();
  form.onsubmit = async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    if (!data.title.trim()) return;
    const submit = form.querySelector(".primary");
    submit.disabled = true;
    try {
      const r = await fetch("/crm/api/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: data.title,
          assignee_id: Number(data.assignee),
          due_date: data.due || null,
          priority: data.priority,
        }),
      });
      if (!r.ok) throw Error("Не вдалося створити задачу");
      button.textContent = "Задача №" + (await r.json()).id;
      button.disabled = true;
      dialog.close();
    } catch (err) {
      form.querySelector("[role=alert]").textContent = err.message;
      submit.disabled = false;
    }
  };
  document.body.append(dialog);
  dialog.showModal();
}
function groupForm(g = {}) {
  const dialog = document.createElement("dialog");
  const self = state.uid;
  dialog.innerHTML = `<form><h2>${g.id ? "Налаштування" : "Нова група"}</h2>
 <div class="grid"><label>Назва<input required maxlength="70" name="title" value="${esc(g.name)}"></label><label>Аватар · емодзі<input name="icon" maxlength="12" value="${esc(g.icon || "💬")}"></label></div>
 <label><input type="checkbox" name="public" ${g.public ? "checked" : ""}> Відкрита для вступу всіх працівників</label>
 <p>Нові учасники бачитимуть усю історію. Ви адміністратор.</p>
 ${state.people
   .filter((x) => x.id !== self)
   .map(
     (x) =>
       `<div class="row"><label><input type="checkbox" name="members" value="${x.id}" ${g.members?.includes(x.id) ? "checked" : ""}> ${esc(x.name)} №${x.id}</label><label><input type="checkbox" name="admins" value="${x.id}" ${g.admins?.includes(x.id) ? "checked" : ""}> Адмін</label></div>`,
   )
   .join("")}
 <p role="alert"></p><button class="primary">Зберегти</button> <button type="button">Скасувати</button></form>`;
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.querySelector("[type=button]").onclick = () => dialog.close();
  dialog.onchange = (e) => {
    let t = e.target;
    if (t.name === "admins" && t.checked)
      dialog.querySelector('[name=members][value="' + t.value + '"]').checked =
        true;
    if (t.name === "members" && !t.checked)
      dialog.querySelector('[name=admins][value="' + t.value + '"]').checked =
        false;
  };
  dialog.onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      const r = await api("/groups?gid=" + (g.id || 0), {
        name: f.get("title"),
        icon: f.get("icon") || "💬",
        public: f.has("public"),
        members: f.getAll("members").map(Number),
        admins: f.getAll("admins").map(Number),
        rev: g.rev || 0,
      });
      dialog.close();
      await openChat("group/" + r.id);
    } catch (err) {
      dialog.querySelector("p[role]").textContent = err.message;
    }
  };
  dialog.showModal();
}

async function dashboard() {
  const [data] = await Promise.all([api("/dashboard"), loadSection("analytics")]);
  if (tab !== "dashboard") return;
  const host = document.createElement("cvit-analytics");
  screenEl.replaceChildren(host);
  window.mountAnalytics(host, { ...data, stages: state.stages });
}

async function purchases(job, filters = { q: "", status: "", selected: 0 }) {
  const [d] = await Promise.all([api("/orders?job=" + job),loadSection("orders")]),
    j = state.jobs.find((x) => x.id === job);
  if (filters.selected && !d.orders.some(x => x.id === filters.selected)) {
    screenEl.innerHTML = panel("Замовлення недоступне. " + btn("Усі закупівлі", "tab:orders"));
    return;
  }
  const groups = new Map();
  for (const x of d.available) {
    const vendor = x.site || "";
    if (!groups.has(vendor)) groups.set(vendor, []);
    groups.get(vendor).push(x);
  }
  const groupsList = [...groups];
  const line = (x) =>
    `<b>${esc(x.name)}</b> · ${esc(x.sku)} · ${x.qty} ${esc(x.unit)} × ${money(x.price)} = ${money(x.qty * x.price)}`;
  const pending = d.available.filter(
    (x) => x.price > 0 && x.site?.trim() && x.site.trim().length <= 120,
  );
  screenEl.innerHTML =
    `<div class="row"><h2>${j ? esc(j.name) : "Замовлення постачальникам"}</h2>
      <div>${j ? btn("До проєкту", "open:" + job) : btn("Обрати проєкт", "tab:list")} <button id="poCheck">Прийняти за ТТН</button></div></div>
      <p class="muted">${permitted("order_create") ? "Після погодження проєкту CRM формує внутрішні чернетки. Надсилайте замовлення постачальникам окремо." : "Створення замовлень і чернеток вимкнено у правах доступу."}</p>` +
    (permitted("order_create") && d.available.length
      ? `<details class="panel po-add" ${!d.orders.length ? "open" : ""}>
      <summary>До закупівлі · ${d.available.length} поз. ${pending.length < d.available.length ? "· Перевірте ціни та постачальників" : ""}</summary>
      ${d.approved && pending.length ? '<button class="primary" id="poPrepare">Створити чернетки за постачальниками</button>' : ""}
      ${groupsList
        .map(([vendor, items], i) =>
          panel(`<form data-buy="${i}"><label>Постачальник<input name="vendor" maxlength="120" required value="${esc(vendor)}"></label>
        ${items.map((x, n) => `<label class="line"><input type="checkbox" name="item" value="${n}" ${x.price > 0 ? "checked" : "disabled"}><span>${line(x)} ${x.price > 0 ? "" : "· задайте ціну в КП"}</span></label>`).join("")}
        <button>Створити чернетку з вибраного</button></form>`),
        )
        .join("")}</details>`
      : "") +
    `<div class="po-layout"><cvit-orders></cvit-orders><div id="shipments"></div></div>`;
  $("#poCheck").hidden = !permitted("receive");
  $("#poCheck").onclick = () => {
    if (
      !$("#shipments [data-busy]") &&
      (!$("#shipments [data-dirty]") ||
        confirm("Відкинути незбережені зміни доставки?"))
    )
      receiving();
  };
  if ($("#poPrepare"))
    $("#poPrepare").onclick = async (e) => {
      e.target.disabled = true;
      try {
        await api("/orders/" + job + "/prepare?rev=" + d.rev, {});
        await purchases(job);
      } catch (err) {
        report(err);
        e.target.disabled = false;
      }
    };
  const fieldNames = {
    price: "Ціна",
    qty: "Кількість",
    name: "Назва",
    sku: "Артикул",
    unit: "Одиниця",
    site: "Постачальник",
  };
  function compare(x, i) {
    const diff = x.changes.find((v) => v.index === i);
    if (!diff) return "";
    return (
      '<small class="po-danger">' +
      (diff.removed
        ? "Позицію вилучено з кошторису"
        : Object.entries(diff.fields)
            .map(
              ([k, v]) =>
                esc(fieldNames[k] || k) +
                ": " +
                (k === "price"
                  ? money(x.lines[i].price) + " → " + money(v)
                  : esc(x.lines[i][k]) + " → " + esc(v)),
            )
            .join(" · ")) +
      "</small>"
    );
  }
  function draw(id) {
    const box = $("#shipments");
    if (box.querySelector("[data-busy]")) return false;
    if (
      box.querySelector("[data-dirty]") &&
      !confirm("Відкинути незбережені зміни доставки?")
    )
      return false;
    const x = d.orders.find((o) => o.id === id);
    if (!x) {
      box.innerHTML = panel("Оберіть замовлення або змініть фільтр.");
      return true;
    }
    const counted = x.lines.filter((_, i) => x.remaining[i] === 0).length;
    const canCount = permitted("receive") &&
      x.status !== 4 &&
      !x.posted &&
      /^[0-9]{14}$/.test((x.tracking || "").replace(/\s/g, ""));
    box.innerHTML =
      panel(`<div class="row"><h2>№${x.id} · ${esc(x.vendor)}</h2><strong>${money(x.total)}</strong></div>
      <p>${esc(x.project)} · КП v${x.source_rev} · ${d.states[x.status]} ${x.archived ? "· Проєкт у кошику" : ""}</p>
      ${x.late ? '<p class="po-danger">Доставка прострочена · ' + esc(x.eta) + "</p>" : ""}
      ${x.changed ? '<p class="po-warning">Кошторис змінився. Суми закупівлі збережено за початковими цінами.</p>' : ""}
      ${x.status === 4 ? "" : '<button type="button" data-check-price>Звірити ціни з каталогом</button>'}
      <details class="po-lines" ${x.changed || x.partial || x.lines.length <= 4 ? "open" : ""}>
      <summary>Товари · ${x.lines.length} ${x.status === 4 ? "" : "· Отримано повністю " + counted + " з " + x.lines.length}</summary>
      ${x.lines
        .map(
          (
            y,
            i,
          ) => `<div class="po-line"><div><b>${esc(y.name)}</b><small>${esc(y.sku)} · ${y.qty} ${esc(y.unit)} × ${money(y.price)}</small>
      ${compare(x, i)}<small data-price></small>${x.status === 4 ? "" : `<small>Прийнято ${+(y.qty - x.remaining[i]).toFixed(10)} · Залишок ${x.remaining[i]} ${esc(y.unit)}</small>`}</div>
      <b>${money(y.price * y.qty)}</b></div>`,
        )
        .join("")}</details>
      <div class="po-receive">${
        x.posted
          ? "✓ Оприбутковано"
          : x.status === 4
            ? ""
            : `<b>Залишок · ${money(x.open_total)}</b>
      <button data-resume="${x.id}" ${canCount ? "" : "hidden"}>${x.draft ? "Відновити підрахунок" : x.partial ? "Прийняти залишок" : "Звірити за ТТН"}</button>`
      }</div>
      ${x.watch ? `<p data-np>Нова пошта · ${esc(x.watch.status || "Очікується перевірка")} · ${esc(x.watch.checked)}</p>` : ""}
 <form data-order="${x.id}"><fieldset style="border:0;padding:0;min-width:0" ${x.status === 4 || !permitted("order_edit") ? "disabled" : ""}><div class="grid"><label>Статус<select name="status">${options(
   d.states.map((name, id) => ({ name, id })),
   x.status,
 )}</select></label>
 <label>Очікуємо до<input type="date" name="eta" value="${esc(x.eta)}"></label>
 <div><label>ТТН · Enter для запису з USB-сканера<input name="tracking" maxlength="120" value="${esc(x.tracking)}"></label>
 <button type="button" data-ttn>Сканувати ТТН</button>
 <label class="action">З фото<input hidden type="file" name="picture" accept="image/*"></label>
 <small>Сканування та Enter одразу зберігають ТТН і вмикають Нову пошту.</small><output style="display:block" aria-live="polite"></output></div>
 <div><label><input type="checkbox" name="nova" ${x.watch ? "checked" : ""}> Нова пошта · відстежувати ТТН</label><small>${d.nova_ready ? "Перевірка кожні 5 хв для замовлених та відправлених" : "Потрібен NOVA_POSHTA_API_KEY у .env"}</small>
 <label>Примітка<input name="note" maxlength="500" value="${esc(x.note)}"></label></div></div>
 <small>${esc(byId(x.actor))} · ${esc(x.updated)}</small> ${x.status === 4 || !permitted("order_edit") ? "" : '<button class="primary">Зберегти</button>'}</fieldset></form>`);
    if (!permitted("receive") && x.status !== 3)
      box.querySelector('select[name=status] option[value="3"]').disabled = true;
    const prices = box.querySelector("[data-check-price]");
    if (prices)
      prices.onclick = async () => {
        prices.disabled = true;
        try {
          const latest = await api("/orders/" + x.id + "/prices");
          if (!prices.isConnected) return;
          if (latest.version !== x.version)
            throw Error("Оновіть закупівлю перед звіркою");
          box.querySelector(".po-lines").open = true;
          box.querySelectorAll("[data-price]").forEach((el, i) => {
            const now = latest.prices[i],
              diff = now === null ? null : +(now - x.lines[i].price).toFixed(2);
            el.classList.toggle("po-danger", diff > 0);
            el.textContent =
              now === null
                ? "Немає однозначної ціни в каталозі"
                : "Каталог · " +
                  money(now) +
                  (diff
                    ? " (" +
                      (diff > 0 ? "+" : "") +
                      money(diff) +
                      " за одиницю)"
                    : " · ціна збігається");
          });
        } catch (err) {
          report(err);
        } finally {
          prices.disabled = false;
        }
      };
    box.querySelector("form").oninput = (e) => {
      const form = e.currentTarget;
      if (form.dataset.dirty !== "1")
        form.dataset.dirty = e.target.name === "tracking" ? "tracking" : "1";
    };
    return true;
  }
  const refreshTracking = window.mountOrders(
    $("cvit-orders"),
    d,
    filters,
    draw,
    money,
  );
  if (filters.selected && new URLSearchParams(location.search).get("order") === String(filters.selected))
    $("#shipments").scrollIntoView({block:"start"});
  screenEl
    .querySelectorAll("form[data-buy]")
    .forEach((f) => (f.onsubmit = submit));
  const box = $("#shipments");
  box.addEventListener("click", (e) => {
    if (e.target.dataset.resume)
      if (
        !box.querySelector("[data-busy]") &&
        (!box.querySelector("[data-dirty]") ||
          confirm("Відкинути незбережені зміни доставки?"))
      )
        receiving(d.orders.find((x) => x.id === +e.target.dataset.resume));
  });
  async function capture(f, read) {
    if (f.dataset.busy) return;
    const x = d.orders.find((x) => x.id === +f.dataset.order),
      out = f.querySelector("output");
    const input = f.elements.tracking;
    f.dataset.busy = "1";
    out.textContent = "Зчитую…";
    const fieldset = f.querySelector("fieldset");
    fieldset.disabled = true;
    try {
      const raw = await read();
      if (!raw) {
        out.textContent = "Сканування скасовано";
        return;
      }
      const number = raw.replace(/\s/g, "");
      if (!/^[0-9]{14}$/.test(number))
        throw Error("Не розпізнано ТТН із 14 цифр. Спробуйте ще раз.");
      const old = (x.tracking || "").replace(/\s/g, "");
      const replace = Boolean(old && old !== number);
      if (
        replace &&
        !confirm(
          "Замінити ТТН " +
            old +
            " на " +
            number +
            " у закупівлі №" +
            x.id +
            "?",
        )
      ) {
        input.value = x.tracking;
        out.textContent = "Номер залишено без змін";
        return;
      }
      if (!f.isConnected) return;
      const saved = await api("/orders/" + x.id + "/scan", {
        version: x.version,
        number,
        replace,
      });
      input.value = x.tracking = saved.number;
      x.version = saved.version;
      f.closest(".panel")
        .querySelector("[data-resume]")
        ?.removeAttribute("hidden");
      refreshTracking();
      if (f.dataset.dirty === "tracking") delete f.dataset.dirty;
      f.elements.nova.checked = true;
      if (old !== number) {
        x.watch = { number };
        f.closest(".panel").querySelector("[data-np]")?.remove();
      }
      out.textContent =
        "✓ ТТН " +
        number +
        " збережено · " +
        (!d.nova_ready
          ? "для відстеження додайте API-ключ"
          : x.status === 1 || x.status === 2
            ? "відстеження ввімкнено"
            : "відстеження діє у статусах «Замовлено» та «В дорозі»");
    } catch (e) {
      out.textContent = e.message || "Помилка сканування";
    } finally {
      fieldset.disabled = false;
      delete f.dataset.busy;
    }
  }
  box.addEventListener("click", (e) => {
    if (!e.target.matches("[data-ttn]")) return;
    const f = e.target.form;
    if (!window.BarcodeDetector || !navigator.mediaDevices) {
      f.elements.picture.click();
      return;
    }
    capture(f, async () => {
      const temp = document.createElement("input");
      await scan(temp);
      return temp.value;
    });
  });
  box.addEventListener("change", (e) => {
    if (e.target.name !== "picture") return;
    const file = e.target.files[0];
    e.target.value = "";
    if (file) capture(e.target.form, () => decodeTTN(file));
  });
  box.addEventListener("keydown", (e) => {
    if (e.target.name === "tracking" && e.key === "Enter") {
      e.preventDefault();
      capture(e.target.form, () => e.target.value);
    }
  });
  $("#shipments").onsubmit = submit;
  async function submit(e) {
    e.preventDefault();
    const f = e.target,
      form = new FormData(f),
      b = f.querySelector("button.primary");
    const oid = +f.dataset.order;
    if (f.dataset.busy) return;
    b.disabled = true;
    try {
      f.dataset.busy = "1";
      if (oid) {
        form.delete("picture");
        const x = d.orders.find((x) => x.id === oid);
        if (
          form.get("status") === "4" &&
          !confirm(
            "Скасувати замовлення й повернути позиції до списку доступних?",
          )
        )
          return;
        const post_all = permitted("receive") && form.get("status") === "3" && !x.posted;
        if (
          post_all &&
          !confirm(
            "Усі товари фактично отримано? На склад буде зараховано весь залишок закупівлі №" +
              oid +
              ". Для часткової поставки натисніть «Скасувати» та «Звірити за ТТН».",
          )
        )
          return;
        await api(
          "/orders/" + oid,
          {
            ...Object.fromEntries(form),
            post_all,
            nova: form.has("nova"),
            eta: form.get("eta") || null,
            version: x.version,
          },
          "PUT",
        );
      } else {
        const keys = form
          .getAll("item")
          .map((i) => groupsList[f.dataset.buy][1][i].key);
        if (!keys.length) throw Error("Виберіть товари");
        await api("/orders/" + job, {
          vendor: form.get("vendor"),
          keys,
          rev: d.rev,
        });
      }
      $("#error").textContent = "";
      await purchases(job, oid ? filters : undefined);
    } catch (err) {
      report(err);
    } finally {
      delete f.dataset.busy;
      b.disabled = false;
    }
  }
}

async function warehouse() {
  const [data] = await Promise.all([api("/warehouse/overview"),loadSection("warehouse")]);
  if (tab !== "warehouse") return;
  screenEl.innerHTML = "<cvit-warehouse></cvit-warehouse>";
  window.mountWarehouse(screenEl.firstElementChild, data, {
    api,
    tech,
    canEdit: permitted("stock_edit"),
    canReceive: permitted("receive"),
    people: state.people,
    byId,
    receive: receiving,
    print: printLot,
    scan: async () => {
      const field = document.createElement("input");
      await scan(field);
      return field.value;
    },
    photo: (file) => decodeTTN(file, true),
  });
}

// Quagga2 1.14.1, MIT. Decode locally so shipping labels never leave the device.
async function decodeTTN(file, product = false) {
  if (!window.Quagga)
    await new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = "/static/quagga.min.js";
      s.onload = ok;
      s.onerror = () => fail(Error("Не завантажено сканер"));
      document.head.append(s);
    });
  const img = new Image(),
    url = URL.createObjectURL(file);
  try {
    img.src = url;
    await img.decode();
    const canvas = document.createElement("canvas");
    const ratio = Math.min(1, 1800 / Math.max(img.width, img.height));
    const pad = Math.ceil(img.width * ratio * 0.14);
    canvas.width = img.width * ratio + pad * 2;
    canvas.height = img.height * ratio;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    canvas
      .getContext("2d")
      .drawImage(img, pad, 0, canvas.width - pad * 2, canvas.height);
    const src = canvas.toDataURL("image/jpeg", 0.97);
    for (const locate of [false, true]) {
      const code = await new Promise((resolve, reject) => {
        const t = setTimeout(
          () => reject(Error("Спробуйте чіткіше фото штрихкоду")),
          9000,
        );
        Quagga.decodeSingle(
          {
            src,
            locate,
            numOfWorkers: 0,
            locator: { halfSample: false },
            inputStream: { size: Math.max(canvas.width, canvas.height) },
            decoder: {
              readers: product
                ? [
                    "ean_reader",
                    "ean_8_reader",
                    "code_128_reader",
                    "code_39_reader",
                    "upc_reader",
                    "i2of5_reader",
                  ]
                : ["code_128_reader", "i2of5_reader"],
            },
          },
          (r) => {
            clearTimeout(t);
            resolve(r?.codeResult?.code);
          },
        );
      });
      if (code && (product || /^[0-9]{14}$/.test(code))) return code;
    }
    throw Error(
      "Зробіть фото зблизька, розмістіть штрихкод горизонтально в центрі.",
    );
  } finally {
    URL.revokeObjectURL(url);
  }
}

function receiving(resume) {
  screenEl.innerHTML =
    panel(`<div class="row"><h2>Приймання за ТТН</h2><button id="closeCheck">До складу</button></div>
 <div id="packing"></div>
 <form id="checkCode" class="actions"><input autocomplete="off" required id="scanInput" placeholder="ТТН · 14 цифр" aria-label="Штрихкод">
 <button class="primary">Знайти</button><button type="button" id="cameraCheck">Сканувати</button>
 <label class="action">З фото<input type="file" hidden accept="image/*" id="photoCheck"></label></form>
 <p id="feedback" role="status" aria-live="polite"></p><div id="linesCheck"></div>`);
  const input = $("#scanInput"),
    feedback = $("#feedback"),
    lines = $("#linesCheck"),
    packing = $("#packing"),
    form = $("#checkCode");
  const aliases = new Map();
  let order,
    counts = [],
    busy = false;
  const clean = (v) =>
    String(v || "")
      .trim()
      .toUpperCase();
  const say = (msg, bad = false) => {
    feedback.textContent = msg;
    feedback.style.color = bad ? "var(--danger)" : "var(--positive)";
  };
  const focus = () => {
    input.value = "";
    input.focus({ preventScroll: true });
  };
  let chain = Promise.resolve(),
    saving = 0,
    failed = false;
  const guard = (e) => {
    if (saving || failed) {
      e.preventDefault();
      e.returnValue = "";
    }
  };
  window.addEventListener("beforeunload", guard);
  const storeCounts = () => {
    if (!form.isConnected || failed) return;
    const snapshot = [...counts];
    saving++;
    draw();
    chain = chain
      .then(async () => {
        if (failed) return;
        const result = await api(
          "/receive/" + order.id + "/draft?version=" + order.version,
          { number: order.tracking.replace(/\s/g, ""), counts: snapshot },
          "PUT",
        );
        order.version = result.version;
      })
      .catch((err) => {
        failed = true;
        say("Не збережено. " + err.message, true);
      })
      .finally(() => {
        saving--;
        if (form.isConnected) draw();
      });
  };
  $("#closeCheck").onclick = async () => {
    await chain;
    if (failed && !confirm("Незбережені зміни буде втрачено. Вийти?")) return;
    failed = false;
    window.removeEventListener("beforeunload", guard);
    warehouse().catch(report);
  };
  function draw() {
    const complete = counts.every((n, i) => n === order.remaining[i]);
    const enabled = !saving && !failed && counts.some((n) => n > 0);
    lines.innerHTML =
      `<div class="row"><small>${failed ? "Помилка збереження" : saving ? "Зберігаю…" : "Збережено на сервері"}</small>
      <button class="primary" id="confirmStock" ${enabled ? "" : "disabled"}>${complete ? "Оприбуткувати" : "Прийняти частково"}</button></div>` +
      (complete
        ? ""
        : `<div class="po-warning">Ще не зараховано · ${order.lines.filter((x, i) => counts[i] < order.remaining[i]).length} поз. · ${money(order.lines.reduce((total, x, i) => total + (order.remaining[i] - counts[i]) * x.price, 0))}</div>`) +
      order.lines
        .map((x, i) => {
          const codes = [...aliases]
            .filter(([, ids]) => ids.includes(i))
            .map(
              ([code]) =>
                esc(code) +
                (admin
                  ? ` <button data-remove="${esc(code)}" data-idx="${i}">Відв’язати</button>`
                  : ""),
            )
            .join(" · ");
          return `<div class="line"><strong>${esc(x.name)}<small>${esc(x.sku || "Без артикулу")} · замовлено ${x.qty} · прийнято ${+(x.qty - order.remaining[i]).toFixed(10)}</small><small>${codes}</small></strong>
        <b>Зараз ${counts[i]} / ${order.remaining[i]} ${esc(x.unit)} ${counts[i] === order.remaining[i] ? "✓" : "· бракує " + +(order.remaining[i] - counts[i]).toFixed(10)}</b>
        ${order.remaining[i] ? `<button data-bind="${i}">Прив’язати код</button><button data-index="${i}">Ввести кількість</button>` : ""}</div>`;
        })
        .join("");
    $("#confirmStock").onclick = async (e) => {
      if (
        !enabled ||
        busy ||
        !confirm(
          (complete ? "Повне" : "Часткове") +
            " приймання №" +
            order.id +
            ". Зарахувати тільки пораховані товари?",
        )
      )
        return;
      busy = true;
      e.target.disabled = true;
      try {
        const res = await api(
          "/receive/" + order.id + "?version=" + order.version,
          {
            number: order.tracking.replace(/\s/g, ""),
            counts,
            partial: !complete,
          },
        );
        window.removeEventListener("beforeunload", guard);
        if (!form.isConnected) return;
        screenEl.innerHTML = panel(
          `<h2>✓ Закупівлю №${order.id} оприбутковано ${res.complete ? "повністю" : "частково"}</h2><div class="actions"><button id="again">Наступна ТТН</button><button id="doneStock">До складу</button></div>`,
        );
        $("#again").onclick = () => receiving();
        $("#doneStock").onclick = () => warehouse().catch(report);
      } catch (err) {
        say(err.message, true);
        e.target.disabled = false;
      } finally {
        busy = false;
      }
    };
  }
  function setCodes(rows) {
    aliases.clear();
    for (const row of rows) aliases.set(row.code, row.indices);
  }
  lines.onclick = async (e) => {
    if (busy || failed) return;
    const t = e.target.dataset;
    if (t.bind !== undefined || t.remove !== undefined) {
      const index = +(t.bind ?? t.idx);
      const code =
        t.remove ||
        clean(
          prompt(
            "Зберегти код для " +
              order.lines[index].name +
              " у довіднику постачальника " +
              order.vendor,
            input.dataset.unknown || "",
          ),
        );
      if (
        !code ||
        (t.remove &&
          !confirm(
            "Відв’язати " + code + " від товару для всіх наступних приймань?",
          ))
      )
        return;
      busy = true;
      try {
        setCodes(
          await api("/barcodes/" + order.id, {
            code,
            line: index,
            remove: !!t.remove,
          }),
        );
        delete input.dataset.unknown;
        draw();
        say(
          t.remove
            ? "Прив’язку видалено"
            : "Код збережено. Повторіть скан для зарахування.",
        );
        focus();
      } catch (err) {
        say(err.message, true);
      } finally {
        busy = false;
      }
      return;
    }
    if (t.index === undefined) return;
    const i = +t.index,
      value = prompt(
        "Кількість у поточній поставці · " + order.lines[i].name,
        counts[i],
      );
    if (!value?.trim()) return;
    const n = Number(value.trim().replace(",", "."));
    if (
      !Number.isFinite(n) ||
      n < 0 ||
      n > order.remaining[i] ||
      +n.toFixed(10) !== n
    ) {
      say("Перевірте кількість і залишок.", true);
      return;
    }
    counts[i] = n;
    storeCounts();
    say("Оновлено вручну · " + order.lines[i].name);
    focus();
  };
  async function selectOrder(x) {
    setCodes(await api("/barcodes/" + x.id, null, "POST"));
    order = x;
    counts = x.draft || x.lines.map(() => 0);
    packing.innerHTML = `<h3>№${x.id} · ${esc(x.vendor)}</h3><p>${esc(x.project)} · ТТН ${esc(x.tracking)}</p><small>Вводьте лише нову поставку. Один скан — одна одиниця. Чернетка спільна для команди проєкту.</small>`;
    input.placeholder = "Штрихкод або артикул";
    form.querySelector("button").textContent = "Зарахувати";
    say(x.draft ? "Відновлено чернетку" : "Скануйте товари");
    draw();
  }
  async function process(read) {
    if (busy || failed) return;
    busy = true;
    try {
      const raw = await read();
      if (!raw || !form.isConnected) return;
      if (!order) {
        const n = raw.replace(/\s/g, "");
        if (!/^[0-9]{14}$/.test(n)) throw Error("Потрібні 14 цифр ТТН");
        lines.innerHTML = "";
        say("Шукаю закупівлю…");
        const matches = (await api("/orders")).orders.filter(
          (x) => x.tracking?.replace(/\s/g, "") === n && x.status !== 4,
        );
        if (!matches.length)
          throw Error(
            "ТТН не знайдено серед доступних закупівель. Перевірте номер у закупівлях.",
          );
        const available = matches.filter((x) => !x.posted);
        if (!available.length)
          throw Error("Товар за цією ТТН уже оприбутковано");
        if (available.length === 1) await selectOrder(available[0]);
        else {
          say("За ТТН є кілька закупівель. Оберіть потрібну.");
          available.forEach((x) => {
            const b = document.createElement("button");
            b.textContent = "№" + x.id + " · " + x.vendor + " · " + x.project;
            b.onclick = () => {
              selectOrder(x).catch(report);
              focus();
            };
            lines.append(b);
          });
        }
      } else {
        const code = clean(raw);
        const ids = [
          ...new Set([
            ...(aliases.get(code) || []),
            ...order.lines.flatMap((x, i) =>
              code && clean(x.sku) === code ? [i] : [],
            ),
          ]),
        ];
        if (!ids.length) {
          input.dataset.unknown = code;
          throw Error(
            "Невідомий код · " +
              code +
              ". Перевірте товар та натисніть «Прив’язати код» біля відповідної позиції. Кількість не змінено.",
          );
        }
        if (ids.length > 1)
          throw Error(
            "Артикул повторюється. Введіть кількість для потрібної позиції вручну.",
          );
        const i = ids[0],
          x = order.lines[i];
        if (counts[i] + 1 > order.remaining[i])
          throw Error("Зайва одиниця · " + x.name + ". Не зараховано.");
        counts[i] = +(counts[i] + 1).toFixed(10);
        storeCounts();
        say("✓ " + x.name + " · " + counts[i] + " / " + x.qty);
        draw();
      }
    } catch (err) {
      say(err.message, true);
    } finally {
      busy = false;
      focus();
    }
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    process(() => input.value);
  };
  $("#cameraCheck").onclick = () => {
    if (!window.BarcodeDetector || !navigator.mediaDevices) {
      $("#photoCheck").click();
      return;
    }
    process(async () => {
      const temp = document.createElement("input");
      await scan(temp);
      return temp.value;
    });
  };
  $("#photoCheck").onchange = (e) => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) process(() => decodeTTN(file, !!order));
  };
  focus();
  if (resume?.lines) selectOrder(resume).catch(report);
}

async function printLot(x) {
  if (!window.JsBarcode)
    await new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/static/JsBarcode.code128.min.js";
      script.onload = resolve;
      script.onerror = () => reject(Error("Не завантажено модуль друку"));
      document.head.append(script);
    });
  const dlg = document.createElement("dialog"),
    code = "CVIT-" + x.id + "-L";
  dlg.innerHTML = `<h2>Етикетка партії №${x.id}</h2><label>Формат<select><option>58x40</option><option>70x50</option><option>A4</option></select></label><label>Копій<input type="number" value="1" min="1" max="100"></label>
 <div class="sticker"><b>${esc(x.name)}</b><div>${esc(x.sku)} · №${x.id}</div><svg></svg><div>${code}</div><div>${x.serial ? "S/N " + esc(x.serial) : ""} ${esc(x.warranty)}</div></div>
 <p>Перевірте формат паперу, масштаб 100% та нульові поля.</p><button class="primary">Друк</button> <button>Закрити</button>`;
  document.body.append(dlg);
  dlg.onclose = () => dlg.remove();
  JsBarcode(dlg.querySelector("svg"), code, {
    format: "CODE128",
    displayValue: false,
    height: 66,
    margin: 12,
    width: 2,
  });
  const sticker = dlg.querySelector(".sticker");
  sticker.style.cssText =
    "background:white;color:black;text-align:center;padding:10px;max-width:100%;overflow-wrap:anywhere";
  const svg = sticker.querySelector("svg");
  svg.style.maxWidth = "100%";
  if (!svg.hasAttribute("viewBox"))
    svg.setAttribute(
      "viewBox",
      "0 0 " +
        parseFloat(svg.getAttribute("width")) +
        " " +
        parseFloat(svg.getAttribute("height")),
    );
  dlg.querySelector("button:last-child").onclick = () => dlg.close();
  dlg.querySelector(".primary").onclick = () => {
    const count = +dlg.querySelector("input").value;
    if (!Number.isInteger(count) || count < 1 || count > 100) return;
    const size = dlg.querySelector("select").value,
      a4 = size === "A4",
      w = size === "70x50" ? 70 : 58,
      h = w === 70 ? 50 : 40;
    const frame = document.createElement("iframe");
    frame.style.cssText =
      "position:fixed;width:1px;height:1px;bottom:0;border:0";
    document.body.append(frame);
    const doc = frame.contentDocument;
    doc.head.innerHTML = `<style>@page{size:${a4 ? "A4" : w + "mm " + h + "mm"};margin:${a4 ? "10mm" : "0"}}body{margin:0;font:9pt Arial;line-height:0}.sticker{line-height:1.22;display:inline-block;vertical-align:top;width:${w}mm;height:${h}mm;box-sizing:border-box;padding:2mm!important;break-inside:avoid;overflow:hidden}.sticker b,.sticker div{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}svg{display:block;width:100%;height:14mm}</style>`;
    for (let i = 0; i < count; i++) doc.body.append(sticker.cloneNode(true));
    frame.contentWindow.onafterprint = () =>
      setTimeout(() => frame.remove(), 500);
    frame.contentWindow.focus();
    frame.contentWindow.print();
  };
  dlg.showModal();
}
