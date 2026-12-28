// The document is parsed locally by CRM. Only reviewed search strings enter the queue.
window.createFilePortals = function (panel, savedSites, showOffers) {
  const get = id => document.getElementById("batch-" + id);
  const sites = get("sites"), list = get("rows"), info = get("info");
  const start = get("start"), stop = get("stop");
  let entries = [], loading, active;

  function checkbox(checked) {
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = checked;
    return input;
  }

  async function request(path, signal, options = {}) {
    const response = await fetch(path, {...options, signal});
    const data = await response.json();
    if (!response.ok || !data.ok) throw Error(data.message || data.detail || "Помилка сервера");
    return data;
  }

  function selection() {
    const keys = Array.from(sites.querySelectorAll("input:checked"), input => input.value);
    const groups = new Map();
    for (const entry of entries) {
      if (!entry.check.checked) continue;
      const q = entry.query.value.trim().replace(/\s+/g, " ");
      if (!groups.has(q)) groups.set(q, []);
      groups.get(q).push(entry);
    }
    return {keys, groups};
  }

  function update(message) {
    const busy = !!active;
    panel.querySelectorAll("input, .batch-bar button:not(#batch-stop)").forEach(node => node.disabled = busy);
    stop.hidden = !busy;
    start.hidden = busy;
    if (busy) return;
    const toggle = sites.querySelector("button");
    if (toggle) toggle.textContent = sites.querySelector("input:not(:checked)") ? "Усі кабінети" : "Зняти вибір кабінетів";
    const {keys, groups} = selection();
    const invalid = [...groups.keys()].some(q => q.length < 2);
    start.disabled = invalid || !keys.length || !groups.size;
    info.textContent = message || (invalid ? "Запит має містити щонайменше 2 символи." :
      "Запитів: " + groups.size + " · Кабінетів: " + keys.length);
  }

  panel.ontoggle = async () => {
    if (!panel.open || loading || sites.querySelector("input")) return;
    const controller = loading = new AbortController();
    sites.textContent = "Завантажую кабінети…";
    try {
      const data = await request("/api/portals", controller.signal);
      if (controller.signal.aborted) return;
      if (data.playwright === false) throw Error(data.hint || "На сервері потрібен Playwright.");
      const saved = savedSites();
      sites.replaceChildren();
      for (const site of data.portals.filter(p => p.available && !p.locked_min)) {
        const check = checkbox(!Array.isArray(saved) || saved.includes(site.key));
        check.value = site.key;
        const label = document.createElement("label");
        label.append(check, site.name);
        sites.append(label);
      }
      if (!sites.children.length) throw Error("Немає доступних кабінетів. Перевірте налаштування постачальників.");
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.textContent = "Усі кабінети";
      toggle.onclick = () => {
        const all = !!sites.querySelector("input:not(:checked)");
        sites.querySelectorAll("input").forEach(check => check.checked = all);
        update();
      };
      sites.prepend(toggle);
      update();
    } catch (error) {
      if (!controller.signal.aborted) sites.textContent = error.message;
    } finally {
      if (loading === controller) loading = null;
    }
  };

  function makeRow(row) {
    const box = document.createElement("div"), label = document.createElement("label");
    const check = checkbox(true), query = document.createElement("input");
    query.type = "text";
    query.value = row.sku || row.name;
    query.setAttribute("aria-label", "Запит для " + row.name);
    label.append(check, row.name);
    const view = document.createElement("button");
    view.type = "button";
    const entry = {row, check, query, view};
    entry.reset = () => {
      view.disabled = true;
      view.textContent = "—";
      view.onclick = null;
    };
    query.oninput = entry.reset;
    entry.reset();
    box.append(label, query, view);
    list.append(box);
    return entry;
  }

  panel.oninput = () => update();
  for (const mode of ["all", "none", "missing"]) {
    get(mode).onclick = () => {
      for (const {row, check} of entries) {
        check.checked = mode === "all" || (mode === "missing" && (!row.offer || !!row.sku && !row.offer.exact));
      }
      update();
    };
  }

  async function search(q, portals, signal) {
    const {job} = await request("/api/portal-search", signal, {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({q, portals})
    });
    while (!signal.aborted) {
      const data = await request("/api/portal-search/" + encodeURIComponent(job), signal);
      if (data.done) return data;
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
  }

  start.onclick = async () => {
    const {keys, groups} = selection();
    if (active || start.disabled || !keys.length || !groups.size) return;
    const controller = active = new AbortController();
    update();
    for (const rows of groups.values()) {
      for (const entry of rows) entry.reset();
    }
    let count = 0, message;
    try {
      for (const [q, rows] of groups) {
        info.textContent = "Виконано " + count + " із " + groups.size + " · Шукаю " + q;
        const data = await search(q, keys, controller.signal);
        if (controller.signal.aborted) return;
        const total = data.results.reduce((sum, r) => sum + (r.items || []).length, 0);
        const failed = data.results.filter(r => r.status !== "ok").length;
        for (const {view} of rows) {
          view.disabled = false;
          view.textContent = "Пропозиції: " + total + (failed ? " · Помилок: " + failed : "") + (data.error ? " · Помилка" : "");
          view.onclick = () => showOffers(data);
        }
        count++;
      }
      message = "Готово. Запитів виконано: " + count;
    } catch (error) {
      message = "Чергу зупинено після " + count + " запитів. " + error.message;
    } finally {
      if (active === controller) {
        active = null;
        update(message);
      }
    }
  };

  stop.onclick = () => {
    active?.abort();
    active = null;
    update("Чергу зупинено.");
  };

  function clear() {
    loading?.abort();
    loading = null;
    stop.onclick();
    panel.hidden = true;
    panel.open = false;
    sites.replaceChildren();
    list.replaceChildren();
    entries = [];
    update();
  }

  function setRows(rows) {
    // Reapplying catalog filters must preserve edits and completed portal results.
    if (entries.length && entries.length === rows.length &&
        entries.every(({row}, i) => row.sku === rows[i].sku && row.name === rows[i].name)) {
      entries.forEach((entry, i) => entry.row = rows[i]);
      return;
    }
    clear();
    entries = rows.map(makeRow);
    panel.hidden = !entries.length;
    update();
  }

  return {clear, setRows};
};
