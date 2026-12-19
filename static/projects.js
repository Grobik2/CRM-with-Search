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
const money = (x) =>
  x == null
    ? "Неповні дані"
    : Number(x).toLocaleString("uk-UA", { maximumFractionDigits: 2 }) + " ₴";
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
async function reload() {
  state = await api();
  tech = state.role === "installer";
  admin = state.role === "admin";
  $("#create").hidden = tech;
  const tabs = [
    ["list", "Проєкти"],
    ["chat", "Чати"],
    ["stock", "Каталог"],
    ["alerts", "Сповіщення · " + state.alerts.filter((a) => !a.seen).length],
  ];
  if (!tech) tabs.push(["assistant", "ШІ-інженер"], ["bin", "Кошик"]);
  if (admin) tabs.push(["manage", "Керування"]);
  setTimeout(() => refreshCounts().catch(() => {}), 0);
  $("#tabs").innerHTML = tabs
    .map(([k, v]) => btn(v, "tab:" + k, tab === k ? "active" : ""))
    .join("");
}
function list() {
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
      ${j.archived ? btn("Відновити", "restore:" + j.id) : btn("Відкрити", "open:" + j.id)}</div>`,
        )
        .join("") || '<p class="muted">Список порожній</p>';
  }
  $("#find").oninput = $("#phase").onchange = draw;
  draw();
}
async function detail(id) {
  const p = await api("/" + id),
    j = { ...state.jobs.find((x) => x.id === id), ...p };
  current = { ...p, id };
  const owner = admin || j.owner === state.uid;
  let html = `<div class="row">${btn("← До списку", "tab:list")}<span class="badge">${state.stages[j.stage]}</span></div><h1 style="margin-top:20px">${esc(j.name)}</h1>`;
  html += btn("Обговорення проєкту", "discuss:" + id);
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
      `<div class="actions"><a class="action primary" href="/proposal?project=${id}">Редагувати КП · v${p.rev}</a>${btn("Копіювати", "copy")}${owner ? btn("У кошик", "trash") : ""}</div>` +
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
                `<div class="line"><strong>v${v.rev} · ${esc(byId(v.author))}<small>${esc(v.stamp)}</small></strong>${v.rev === p.rev ? "Поточна" : btn("Відновити", "version:" + v.rev)}</div>`,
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
  const d = await api("", data);
  location.href = "/proposal?project=" + d.id;
}
$("#create").onclick = () => {
  const name = prompt("Назва проєкту");
  if (name?.trim()) newJob({ name }).catch(report);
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
async function scan() {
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
        $("#stockQ").value = found.rawValue;
        dlg.close();
        await action("lookup");
        break;
      }
      await new Promise((r) => setTimeout(r, 250));
    }
  } finally {
    dlg.close();
  }
}
async function show(which) {
  if (which === "chat") return openChat();
  tab = which;
  await reload();
  if (tab === "list" || tab === "bin") list();
  if (tab === "stock") stock();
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
  if (tab === "assistant")
    screenEl.innerHTML = panel(`<h2>Чернетка специфікації</h2>
  <p class="muted">Якщо налаштовано Groq, опис буде надіслано ШІ. Не вказуйте дані клієнта. Обладнання підбирається з локальних прайсів.</p>
  <textarea id="brief" placeholder="Наприклад, відеоспостереження на складі, нічна зйомка"></textarea>
  <div class="grid"><label>Камер<input id="cams" type="number" min="0" value="0"></label><label>Днів архіву<input type="number" id="days" value="30"></label><label>Мбіт/с на камеру<input type="number" id="rate" value="4"></label></div>
  ${btn("Підібрати", "plan", "primary")}<div id="plan"></div>`);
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
  if (op === "tab") return show(a);
  if (op === "open") return detail(id);
  if (op === "copy") {
    const files =
      !!current.files.length &&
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
    await api("/" + current.id, p, "PUT");
    await reload();
    return detail(current.id);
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
    await api(
      "/" + current.id + "/version/" + id + "?current=" + current.rev,
      {},
    );
    await reload();
    return detail(current.id);
  }
  if (op === "tg" || op === "seen") {
    await api(
      "/alerts?telegram=" +
        (op === "tg" ? !state.telegram : state.telegram) +
        "&seen=" +
        (op === "seen"),
      {},
    );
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
      btn("Створити з вибраних", "assemble");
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
  try {
    await action(el.dataset.fn);
  } catch (err) {
    report(err);
  } finally {
    el.disabled = false;
  }
});
async function start() {
  const query = new URLSearchParams(location.search);
  if (query.has("chat")) return openChat();
  if (query.get("site") && query.get("sku")) {
    await show("stock");
    $("#stockQ").value = query.get("sku");
    if (!tech) {
      matches = [{ sku: query.get("sku"), site: query.get("site") }];
      await historyChart(0, 30);
    }
  } else await show("list");
}
start().catch(report);

let counts = {},
  drafts = new Map();
async function refreshCounts() {
  if (document.hidden || !state) return;
  counts = await api("/chat");
  const badge = $('[data-fn="tab:chat"]');
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  if (badge) badge.textContent = "Чати" + (total ? " · " + total : "");
  for (const opt of document.querySelectorAll("#rooms option")) {
    const n = counts[opt.value];
    opt.textContent = opt.dataset.label + (n ? " (" + n + ")" : "");
  }
}
setInterval(() => refreshCounts().catch(() => {}), 10000);
async function openChat(room = "team/0") {
  tab = "chat";
  await reload();
  const group = (title, rows) =>
    `<optgroup label="${title}">${rows.map(([key, label]) => `<option value="${key}" data-label="${esc(label)}">${esc(label)}</option>`).join("")}</optgroup>`;
  screenEl.innerHTML =
    panel(`<h2>Командний чат</h2><select id="rooms" aria-label="Розмова">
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
 </select><p id="audience" class="muted"></p><button id="older" hidden>Показати попередні</button>
 <div id="thread" role="log" aria-label="Повідомлення"></div>
 <form id="compose"><textarea rows="2" placeholder="Повідомлення…" required maxlength="4000"></textarea><button class="primary">Надіслати</button></form><small id="chatStatus"></small>`);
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
  select.onchange = () => openChat(select.value).catch(report);
  $("#audience").textContent = room.startsWith("dm")
    ? "Лише ви та співрозмовник"
    : room.startsWith("project")
      ? "Команда проєкту й адміністратори, включно з майбутніми учасниками"
      : "Усі працівники, включно з монтажниками";
  field.value = drafts.get(room) || "";
  field.oninput = () => drafts.set(room, field.value);
  field.onkeydown = (e) => {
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
  async function poll(back = false) {
    if (busy || !log.isConnected || document.hidden) return;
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
        const html = rows
          .map(
            (m) =>
              `<article class="${m.author === state.uid ? "mine" : ""}"><small>${esc(m.name || "Працівник")} · ${esc(m.stamp)}</small>${esc(m.body)}</article>`,
          )
          .join("");
        log.insertAdjacentHTML(back ? "afterbegin" : "beforeend", html);
        if (!first || back) first = rows[0].id;
        if (back) log.scrollTop += log.scrollHeight - height;
        else {
          last = rows.at(-1).id;
          if (follow) log.scrollTop = log.scrollHeight;
          jump = false;
        }
      }
      status.textContent = !last
        ? "Тут ще немає повідомлень"
        : bottom()
          ? ""
          : "Прокрутіть донизу для останніх повідомлень";
      if (last > seen && bottom() && !document.hidden) {
        await api(path + "/seen?upto=" + last, {});
        seen = last;
        await refreshCounts();
      }
    } catch (e) {
      status.textContent = e.message;
      if (e.denied) {
        log.replaceChildren();
        form.remove();
        clearInterval(timer);
      }
    } finally {
      busy = false;
    }
  }
  older.onclick = () => poll(true);
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (!field.value.trim() || field.disabled) return;
    field.disabled = true;
    try {
      await api(path, { body: field.value });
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
  const timer = setInterval(
    () => (log.isConnected ? poll() : clearInterval(timer)),
    3000,
  );
  await poll();
}
