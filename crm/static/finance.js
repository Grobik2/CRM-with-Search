// Loaded before projects.js. All amounts are in kopiykas until formatted.
async function financeView() {
  const root = document.createElement("div");
  root.className = "fin";
  screenEl.replaceChildren(root);
  const cash = (v) => (v == null ? "—" : money(v / 100));
  const pct = (v) =>
    v == null
      ? "—"
      : v.toLocaleString("uk-UA", { maximumFractionDigits: 2 }) + " %";
  const opt = (key, name) =>
    `<option value="${esc(key)}">${esc(name)}</option>`;
  const table = (cols, rows) =>
    `<div class="fin-scroll"><table><thead><tr>${cols.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  const tone = (n) => `<b class="${n < 0 ? "fin-loss" : ""}">${cash(n)}</b>`;
  const breakdown = (f) => {
    const pair = (name, k, c) => [
      name,
      cash(f[k]),
      cash(f[c]),
      tone(f[k] - f[c]),
      pct(f[k] ? (100 * (f[k] - f[c])) / f[k] : null),
    ];
    return table(
      ["Напрям", "Продажі", "Прямі витрати", "Результат", "Маржа"],
      [pair("Товари", "goods", "purchases"), pair("Роботи", "work", "wages")],
    );
  };
  const data = await api("/finance");
  if (!root.isConnected) return;
  root.innerHTML = `<form class="fin-controls panel">
 <label>Від<input name="start" type="date" max="${data.today}"></label>
 <label>До<input name="end" type="date" max="${data.today}"></label>
 <label>Менеджер<select name="lead">${opt("", "Усі")}${data.managers.map((m) => opt(m.id, m.name + " · №" + m.id)).join("")}</select></label>
 <label>Етап<select name="stage">${opt("", "Усі етапи")}${state.stages.map((s, i) => opt(i, s)).join("")}</select></label>
 <button class="primary">Показати</button><button type="reset">Скинути</button>
 </form><div class="row"><button class="primary" id="finNew">＋ Операція</button><a class="action" id="finExport">↓ Excel</a></div>
 <details class="panel"><summary>Автоматичне нагадування про борг</summary>
 <p class="muted">Раз на день у сповіщення CRM, якщо є неоплачені продажі обраного віку. Для всіх проєктів поза архівом, незалежно від фільтрів. Лише для вас.</p>
 <form id="agingRule" class="actions"><label>Вік залишку<select name="days">${[0,8,31,61].map(n => opt(n, n ? "Від " + n + " дн." : "Вимкнено")).join("")}</select></label>
 <button>Зберегти правило</button><span role="status"></span></form></details>
 <div role="status" id="finStatus"></div><div id="finReport"></div>`;
  const filter = root.querySelector("form"),
    reportEl = root.querySelector("#finReport"),
    status = root.querySelector("#finStatus");
  const rule = root.querySelector("#agingRule");
  rule.elements.days.value = data.reminder;
  rule.onsubmit = async e => {
    e.preventDefault();
    const button = rule.querySelector("button"), message = rule.querySelector("span");
    if (button.disabled) return;
    button.disabled = rule.elements.days.disabled = true;
    message.textContent = "Зберігаю…";
    try {
      const saved = await api("/finance/reminder", {days:Number(rule.elements.days.value)});
      data.reminder = saved.days;
      message.textContent = saved.days ? `Увімкнено від ${saved.days} дн.` : "Вимкнено";
    } catch (err) { rule.elements.days.value = data.reminder; message.textContent = err.message; }
    finally { button.disabled = rule.elements.days.disabled = false; }
  };
  let current = data,
    params = "",
    request = 0;
  const plot = (months, key = "sales") => {
    const max = Math.max(1, ...months.map((m) => Math.abs(m[key])));
    return months
      .map(
        (m) =>
          `<button class="fin-month" data-month="${m.month}" title="Переглянути місяць"><span>${m.month}</span><i><em class="${m[key] < 0 ? "negative" : ""}" style="width:${(Math.abs(m[key]) * 100) / max}%"></em></i>${tone(m[key])}</button>`,
      )
      .join("");
  };
  function draw(d) {
    current = d;
    const t = d.total,
      projects = new Map(d.projects.map((p) => [p.id, p]));
    root.querySelector("#finExport").href =
      "/api/projects/finance?excel=true&" + params;
    root.querySelector("#finNew").disabled = !d.projects.some(
      (p) => !p.archived && !p.locked,
    );
    reportEl.innerHTML =
      `<p class="muted">Період · ${d.start || "від початку обліку"} — ${d.end}. Лише внесені операції. Результат дорівнює продажам за вирахуванням витрат. Оплати враховуються окремо.</p>` +
      tiles([
        ["Продажі", cash(t.sales)],
        ["Оплати", cash(t.paid)],
        ["Витрати", cash(t.cost)],
        ["Результат", cash(t.result)],
        ["Маржа", pct(t.margin)],
      ]) +
      `<div class="fin-balance"><span>Борг клієнтів <b>${cash(t.debt)}</b></span><span>Аванси <b>${cash(t.advance)}</b></span><small>На ${d.end} · з урахуванням попередніх періодів</small></div>` +
      panel(`<h2>Вік неоплачених продажів</h2>
        <p class="muted">На ${d.end} від дати продажу, включно з архівом. Оплати покривають найдавніші продажі проєкту. Договірні строки тут не враховані.</p>` +
        tiles(d.aging.labels.map((label,i) => [label,cash(d.aging.totals[i])])) +
        (t.debt ? `<details><summary>Борги за проєктами</summary>` +
          table(["Проєкт",...d.aging.labels,"Борг"], d.projects.filter(p=>p.debt)
            .sort((a,b)=>b.debt-a.debt).map(p=>[
              esc(p.name) + " №" + p.id + (p.archived ? " · Архів" : ""), ...p.aging.map(cash), cash(p.debt)])) +
          "</details>" : "<p>Боргів немає</p>")) +
      panel(
        `<h2>План і факт від початку обліку</h2><small>До ${d.end} · проєктів із повною собівартістю поза архівом · ${d.comparison.count}</small>` +
          (d.comparison.count
            ? table(
                ["Показник", "Продажі", "Витрати", "Результат", "Маржа"],
                [
                  ["Чинний план", d.comparison.plan],
                  ["Факт", d.comparison.cumulative],
                ].map(([label, row]) => [
                  label,
                  cash(row.sales),
                  cash(row.cost),
                  tone(row.result),
                  pct(row.margin),
                ]),
              )
            : ""),
      ) +
      panel(`<div class="row"><h2>Динаміка за місяцями</h2><select id="finMetric" aria-label="Показник графіка">${[
        ["sales", "Продажі"],
        ["paid", "Оплати"],
        ["cost", "Витрати"],
        ["result", "Результат"],
      ]
        .map((x) => opt(...x))
        .join("")}</select></div>
   <div id="finPlot">${plot(d.months) || '<p class="muted">За період немає операцій. Додайте продаж, оплату чи витрати.</p>'}</div>
   ${d.months.length ? "<small>Натисніть на місяць, щоб відкрити його операції.</small>" : ""}`) +
      panel(
        "<h2>Товари та роботи</h2>" +
          breakdown(t) +
          `<small>Транспорт · ${cash(t.travel)}　Інші витрати · ${cash(t.expenses)}. Спільні витрати враховані в загальному результаті.</small>`,
      ) +
      panel(
        "<h2>Менеджери</h2>" +
          table(
            [
              "Відповідальний",
              "Проєкти",
              "Продажі",
              "Оплати",
              "Витрати",
              "Результат",
              "Маржа",
              "Борг",
              "Аванси",
            ],
            d.managers.map((m) => [
              esc(m.name),
              m.projects,
              cash(m.sales),
              cash(m.paid),
              cash(m.cost),
              tone(m.result),
              pct(m.margin),
              cash(m.debt),
              cash(m.advance),
            ]),
          ),
      ) +
      panel(
        `<div class="row"><h2>Проєкти · ${d.projects.length}</h2><input id="finSearch" type="search" placeholder="Знайти проєкт"></div>
   <p class="muted">Розгорніть проєкт для порівняння чинного кошторису з операціями від початку обліку до ${d.end}.</p>` +
          d.projects
            .map((p) => {
              const f = p.flow,
                a = p.cumulative,
                b = p.plan;
              const compare = (name, k) => [
                name,
                cash(b[k]),
                cash(a[k]),
                b[k] == null ? "—" : cash(a[k] - b[k]),
              ];
              return `<details class="fin-job" data-id="${p.id}"><summary><span>${esc(p.name)} · №${p.id}<small>${esc(p.manager)} · ${p.archived ? "Архів" : esc(state.stages[p.stage])}</small></span><span>Результат за період · ${tone(f.result)}</span><span>${p.advance ? "Аванс · " + cash(p.advance) : "Борг · " + cash(p.debt)}</span></summary>
     ${p.missing ? "<p>Кошторис має позиції без собівартості. Загальні планові витрати й прибуток невідомі.</p>" : ""}
     ${table(["Від початку", "План", "Факт", "Факт − план"], [compare("Продажі", "sales"), compare("Витрати", "cost"), compare("Закупівля", "purchases"), compare("Роботи", "wages"), compare("Транспорт", "travel"), compare("Інші витрати", "expenses"), compare("Результат", "result")])}
     <h3>За вибраний період · оплачено ${cash(f.paid)}</h3>${breakdown(f)}
     ${p.archived ? "" : `<div class="actions">${p.locked ? "<b>Фінанси закрито</b>" : `<button data-new="${p.id}">＋ Операція</button>`}<a class="action" href="/projects?section=flow&flowjob=${p.id}">Звірка й закриття</a>${btn("Відкрити проєкт", "open:" + p.id)}</div>`}</details>`;
            })
            .join(""),
      ) +
      panel(
        "<h2>Журнал операцій</h2>" +
          (d.journal.length
            ? table(
                [
                  "Дата",
                  "Проєкт",
                  "Операція",
                  "Сума",
                  "Примітка",
                  "Автор",
                  "Стан",
                ],
                d.journal.map((e) => [
                  e.day,
                  esc(projects.get(e.job)?.name) + " №" + e.job,
                  esc(d.kinds[e.kind]),
                  cash(e.cents),
                  esc(e.note),
                  esc(e.author),
                  e.void_at
                    ? "Скасовано · " + esc(e.cancelled) + " · " + esc(e.void_at)
                    : projects.get(e.job)?.locked ? "Закрито" : `<button data-void="${esc(e.token)}">Скасувати</button>`,
                ]),
              )
            : "Записів немає"),
      );
    const metric = root.querySelector("#finMetric");
    metric.onchange = () => {
      if (d.months.length)
        root.querySelector("#finPlot").innerHTML = plot(d.months, metric.value);
    };
    root.querySelector("#finSearch").oninput = (e) => {
      const q = e.target.value.toLowerCase().trim();
      for (const el of root.querySelectorAll(".fin-job"))
        el.hidden = !el
          .querySelector("summary span")
          .textContent.toLowerCase()
          .includes(q);
    };
  }
  async function refresh(query = params) {
    const seq = ++request;
    try {
      const d = await api("/finance?" + query);
      if (seq !== request || !root.isConnected) return;
      params = query;
      draw(d);
    } catch (e) {
      if (seq === request) status.textContent += " " + e.message;
    }
  }
  filter.onsubmit = (e) => {
    e.preventDefault();
    status.textContent = "";
    const q = new URLSearchParams();
    for (const [k, v] of new FormData(filter)) if (v) q.set(k, v);
    refresh(q.toString());
  };
  filter.onreset = () => {
    status.textContent = "";
    refresh("");
  };
  function entry(id) {
    const dialog = document.createElement("dialog");
    const token = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
    dialog.innerHTML = `<form><h2>Нова операція</h2>
   <label>Проєкт<select required name="job">${opt("", "Оберіть проєкт")}${current.projects
     .filter((p) => !p.archived && !p.locked)
     .map((p) => opt(p.id, p.name + " · №" + p.id))
     .join("")}</select></label>
   <label>Тип операції<select required name="kind">${opt("", "Оберіть тип")}${Object.entries(
     current.kinds,
   )
     .map((x) => opt(...x))
     .join("")}</select></label>
   <div class="grid"><label>Дата<input required type="date" name="day" value="${current.end}" max="${data.today}"></label>
   <label>Сума, грн<input required name="amount" type="number" step="0.01" min="0.01" max="99999999999.99"></label></div>
   <label>Документ або примітка<input name="note" maxlength="240"></label>
   <p class="muted">Продаж збільшує борг, оплата його зменшує. Занесіть їх окремо.</p>
   <p role="alert"></p><div class="actions"><button type="button">Назад</button><button class="primary">Записати</button></div></form>`;
    root.append(dialog);
    const form = dialog.querySelector("form");
    if (id) form.elements.job.value = id;
    form.querySelector("button").onclick = () => dialog.close();
    dialog.onclose = () => dialog.remove();
    form.onsubmit = async (e) => {
      e.preventDefault();
      const submit = form.querySelector(".primary");
      if (submit.disabled) return;
      submit.disabled = true;
      const fields = Object.fromEntries(new FormData(form));
      try {
        await api("/finance", { ...fields, token });
        dialog.close();
        status.textContent = "Операцію збережено · " + fields.day;
        await refresh();
      } catch (err) {
        form.querySelector("[role=alert]").textContent = err.message;
        submit.disabled = false;
      }
    };
    dialog.showModal();
  }
  root.querySelector("#finNew").onclick = () => entry();
  reportEl.onclick = async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.new) entry(b.dataset.new);
    if (b.dataset.month) {
      const [y, m] = b.dataset.month.split("-").map(Number);
      filter.elements.start.value = b.dataset.month + "-01";
      const last = new Date(Date.UTC(y, m, 0)).toISOString().slice(0, 10);
      filter.elements.end.value = last > data.today ? data.today : last;
      filter.requestSubmit();
    }
    if (
      b.dataset.void &&
      confirm(
        "Скасувати цю операцію за початковою датою? Сума буде виключена зі звітів за всі періоди. Запис залишиться в журналі.",
      )
    ) {
      b.disabled = true;
      try {
        await api("/finance/" + b.dataset.void + "/void", {});
        status.textContent = "Операцію скасовано";
        await refresh();
      } catch (err) {
        status.textContent = err.message;
        b.disabled = false;
      }
    }
  };
  draw(data);
  const focusId = Number(new URLSearchParams(location.search).get("focusjob"));
  const selected = focusId && root.querySelector(`.fin-job[data-id="${focusId}"]`);
  if (selected) {
    selected.open=true;
    selected.scrollIntoView({block:"start"});
  }
}
