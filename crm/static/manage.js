(() => {
  const $ = (s) => document.querySelector(s),
    panel = $("#panel"),
    tabs = $("#tabs");
  let data,
    timer,
    active = 0,
    version = 0;
  const titles = [
    "Компанія",
    "Ролі",
    "Працівники",
    "Сеанси",
    "Журнал",
    "Копії",
    "Ліцензія",
    "Моніторинг",
  ];
  const escape = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
  function notify(msg) {
    $("#status").textContent = msg;
    clearTimeout(timer);
    timer = setTimeout(() => ($("#status").textContent = ""), 4000);
  }
  function api(path = "", method = "GET", value) {
    return request("/crm/api/manage" + path, method, value);
  }
  async function request(url, method, value) {
    const opt = { method, cache: "no-store" };
    if (value instanceof FormData) opt.body = value;
    else if (value) {
      opt.body = JSON.stringify(value);
      opt.headers = { "Content-Type": "application/json" };
    }
    const res = await fetch(url, opt);
    if (res.status === 401) {
      location.replace("/crm/");
      throw Error("Увійдіть повторно");
    }
    const body = await res.json();
    if (!res.ok)
      throw Error(
        typeof body.detail === "string"
          ? body.detail
          : "Перевірте заповнені поля",
      );
    return body;
  }
  function handle(fn) {
    return async (e) => {
      e.preventDefault();
      const b = e.submitter || e.currentTarget;
      b.disabled = true;
      try {
        await fn(e);
      } catch (err) {
        notify(err.message);
      } finally {
        b.disabled = false;
      }
    };
  }
  function options(entries) {
    return entries
      .map(
        ([id, text]) =>
          '<option value="' + escape(id) + '">' + escape(text) + "</option>",
      )
      .join("");
  }
  function company() {
    const labels = {
      name: "Назва в CRM",
      legal: "Юридична назва",
      code: "ЄДРПОУ або ІПН",
      address: "Адреса",
      phone: "Телефон",
      email: "Електронна пошта",
    };
    panel.innerHTML =
      '<h2>Профіль компанії</h2><form id="logoForm"><div class="line">' +
      (data.logo ? '<img id="mark" alt="Логотип">' : "") +
      '<div><label>Логотип<input type="file" name="file" accept="image/png,image/jpeg,image/webp" required></label><small>PNG, JPEG або WebP до 2 МБ</small></div><button>Завантажити</button>' +
      (data.logo ? '<button id="remove" type="button">Прибрати</button>' : "") +
      '</div></form><form id="profile"><div class="grid">' +
      Object.entries(labels)
        .map(
          ([k, label]) =>
            "<label>" +
            label +
            '<input name="' +
            k +
            '" value="' +
            escape(data.profile[k]) +
            '" ' +
            (k === "name"
              ? 'required maxlength="64"'
              : k === "email"
                ? 'type="email"'
                : "") +
            "></label>",
        )
        .join("") +
      '</div><p>До входу видно лише назву та логотип.</p><button class="save">Зберегти</button></form>';
    if (data.logo) {
      $("#mark").src = data.logo;
      $("#remove").onclick = handle(async () => {
        await api("/logo", "DELETE");
        location.reload();
      });
    }
    $("#logoForm").onsubmit = handle(async (e) => {
      await api("/logo", "POST", new FormData(e.target));
      location.reload();
    });
    $("#profile").onsubmit = handle(async (e) => {
      await api("/profile", "PUT", Object.fromEntries(new FormData(e.target)));
      location.reload();
    });
  }
  const installerNotice = "Режим монтажника приховує ціни обладнання й робіт, суми КП та прибуток. Вкладення доступні команді в оригіналі. Додавайте документи без цін.";
  const groups = [
    ["Спілкування та дані", {
      chat: "Командні чати",
      customers: "Історія клієнтів і продажі",
      costs: "Ціни закупівлі й продажу, вартість робіт та прибуток",
    }],
    ["Задачі", {
      task_create: "Створювати задачі в CRM та календарі",
      task_assign: "Призначати й передавати задачі іншим",
      task_delete: "Видаляти створені для себе задачі",
    }],
    ["Проєкти й кошториси", {
      project_create: "Створювати й копіювати проєкти",
      project_edit: "Редагувати проєкти, етапи й КП",
      project_archive: "Переміщати в кошик і відновлювати",
      project_files: "Додавати файли та фото",
    }],
    ["Закупівлі та склад", {
      order_create: "Створювати замовлення й чернетки",
      order_edit: "Змінювати замовлення та ТТН",
      receive: "Приймати товар і прив’язувати штрихкоди",
      stock_edit: "Переміщати товар, коригувати залишки й місця зберігання",
    }],
  ];
  const rights = Object.assign({}, ...groups.map(([, items]) => items));
  function checks(v, cap = {}) {
    if (cap.menu === "installer") cap.costs = false;
    if (cap.costs === false || v.costs === false) {
      for (const k of ["customers", "project_create", "project_edit", "project_archive",
                       "order_create", "order_edit", "receive", "stock_edit"]) cap[k] = false;
    }
    return `<div class="permissions">${groups.map(([title, items]) =>
      `<fieldset><legend>${title}</legend>${Object.entries(items).map(([k, label]) =>
        `<label class="tick"><input type="checkbox" name="${k}" ${
          cap[k] === false ? "disabled" : v[k] === false ? "" : "checked"
        }>${label}</label>`).join("")}</fieldset>`).join("")}</div>`;
  }
  function permissions(form, prior = {}) {
    return Object.fromEntries(
      Object.keys(rights).map((k) => [
        k,
        form.elements[k].disabled
          ? prior[k] !== false
          : form.elements[k].checked,
      ]),
    );
  }
  function roles(key = "") {
    panel.innerHTML =
      '<h2>Профілі доступу</h2><p>Готові посади можна призначити одразу на вкладці «Працівники». Тут створюйте власні профілі. Зміна профілю діє на всіх, кому його призначено.</p><select id="role" aria-label="Профіль"><option value="">+ Нова роль</option>' +
      options(Object.entries(data.roles).map(([k, r]) => [k, r.name])) +
      '</select><form id="edit" style="margin-top:16px"></form>';
    const select = $("#role"),
      form = $("#edit");
    let roleDraft;
    select.value = key;
    select.onchange = () => {
      const r = data.roles[select.value] || {};
      roleDraft = {...r};
      form.innerHTML =
        '<label>Назва ролі<input name="title" required maxlength="48" placeholder="Наприклад, координатор" value="' +
        escape(r.name) +
        '"></label>' +
        '<label>Меню за посадою<select name="menu">' +
        options([["auto","За базовою роллю"], ...Object.values(data.positions).map(p=>[p.menu,p.name])]) +
        '</select></label><p class="muted">Визначає перші розділи й нижню панель на телефоні. Права доступу задаються нижче. Меню «Монтажник» завжди вмикає обмеження монтажника. Фінанси доступні лише адміністраторам.</p>' +
        '<div id="roleChecks">' + checks(r, {menu: r.menu}) + '</div><p>' + installerNotice + '</p>' +
        '<button class="save">Зберегти роль</button>';
      form.onchange = event => {
        if (!["costs", "menu"].includes(event.target.name)) return;
        roleDraft = permissions(form, roleDraft);
        $("#roleChecks").innerHTML = checks(roleDraft, {menu: menu.value});
        if (event.target.name === "costs") form.elements.costs.focus();
      };
      const {menu, title} = form.elements;
      menu.value = r.menu || "auto";
      let suggested = "";
      menu.onchange = () => {
        if (select.value || (title.value.trim() && title.value !== suggested)) return;
        suggested = menu.value === "auto" ? "" : menu.selectedOptions[0].text;
        title.value = suggested;
      };
    };
    select.onchange();
    form.onsubmit = handle(async () => {
      const r = await api("/roles?key=" + select.value, "PUT", {
        name: form.elements.title.value,
        menu: form.elements.menu.value,
        ...permissions(form, roleDraft),
      });
      await show(1, r.key);
      notify("Роль збережено");
    });
  }
  function accountTools(u, onUpdate) {
    const tools = $("#accountTools");
    const dialog = $("#accountDialog");
    const toggle = u.active ? "Деактивувати" : "Активувати";
    tools.innerHTML = `
      <strong>${u.active ? "Активний" : "Вимкнений"} · ${escape(u.login)}</strong>
      <div class="staff-actions">
        <button type="button" id="editStaff">Редагувати дані</button>
        <button type="button" id="passwordStaff">Змінити пароль</button>
        <button type="button" id="toggleStaff" class="${u.active ? "danger" : ""}">${toggle}</button>
      </div>`;

    function open(title, fields, action, changes, notice, danger = false) {
      dialog.innerHTML = `<form>
        <h2 id="accountTitle">${title}</h2>
        <p>${escape(u.name)} · ${escape(u.login)}</p>
        ${fields}
        <p role="alert"></p>
        <div class="staff-actions">
          <button class="save ${danger ? "danger" : ""}">${action}</button>
          <button type="button" data-cancel ${danger ? "autofocus" : ""}>Скасувати</button>
        </div>
      </form>`;
      const editor = dialog.querySelector("form");
      const error = editor.querySelector("[role=alert]");
      editor.querySelector("[data-cancel]").onclick = () => dialog.close();
      dialog.oncancel = event => { if (editor.inert) event.preventDefault(); };
      dialog.onclose = () => editor.reset();
      editor.onsubmit = async event => {
        event.preventDefault();
        if (editor.inert) return;
        editor.inert = true;
        error.textContent = "";
        try {
          const patch = changes(new FormData(editor));
          const updated = await request("/crm/api/users/" + u.id, "PATCH", patch);
          Object.assign(u, updated);
          dialog.close();
          if (tools.isConnected) onUpdate();
          notify(notice + " · " + u.name);
        } catch (err) {
          error.textContent = err.message;
        } finally {
          editor.inert = false;
        }
      };
      dialog.showModal();
    }
    $("#editStaff").onclick = () => open("Редагувати дані", `
      <label>Ім’я та прізвище<input required name="name" autocomplete="off" value="${escape(u.name)}"></label>
      <label>Логін для входу<input required name="login" minlength="2" autocomplete="off" autocapitalize="none" value="${escape(u.login)}"></label>
      <label>Telegram (необов’язково)<input name="tg_username" autocomplete="off" placeholder="@ivan" value="${escape(u.tg_username)}"></label>
      ${u.tg_user_id ? `<p>Зміна імені Telegram не змінює прив’язку до акаунта.</p>
        <label class="tick"><input type="checkbox" name="unlink">Відв’язати Telegram ID ${escape(u.tg_user_id)}</label>` : ""}
      <p>Після зміни логіна працівнику потрібно буде увійти знову.</p>`,
      "Зберегти дані", fields => {
        const patch = {name: fields.get("name").trim(), login: fields.get("login").trim(),
          tg_username: fields.get("tg_username").trim() || null};
        if (fields.has("unlink")) patch.tg_user_id = null;
        return patch;
      }, "Дані збережено");
    $("#passwordStaff").onclick = () => open("Змінити пароль", `
      <label>Новий пароль (від 6 символів)<input required name="password" type="password" minlength="6" autocomplete="new-password"></label>
      <label>Повторіть пароль<input required name="repeat" type="password" minlength="6" autocomplete="new-password"></label>
      <p>Усі сеанси працівника в CRM завершаться. Для входу знадобиться новий пароль.</p>`,
      "Змінити пароль", fields => {
        if (fields.get("password") !== fields.get("repeat")) throw Error("Паролі не збігаються");
        return {password: fields.get("password")};
      }, "Пароль змінено");
    $("#toggleStaff").onclick = () => open(toggle + " акаунт?",
      u.active
        ? "<p>Усі сеанси працівника завершаться. Вхід до CRM буде закрито. Задачі, проєкти й налаштування доступу збережуться.</p>"
        : "<p>Працівник знову зможе увійти в CRM з раніше збереженими правами.</p>",
      toggle, () => ({active: !u.active}), u.active ? "Акаунт деактивовано" : "Акаунт активовано", !!u.active);
  }

  function staff(selected, creating = false) {
    const profiles = {...data.positions, ...data.roles};
    const position = u => u.role === "admin" ? "Адміністратор" :
      profiles[u.assignment.role]?.name || (u.role === "installer" ? "Монтажник" : "Менеджер");
    const label = u => [
      u.name,
      position(u),
      ...(!u.active ? ["вимкнено"] : []),
    ].join(" · ");
    const users = data.users.filter((u) => u.role !== "admin");
    const start = () => {
      staff(selected, true);
      $("#edit [name=name]").focus();
    };
    const directory = `<div class="staff-head">
      <h2>Працівники · ${data.users.length}</h2>
      <button id="addStaff" class="save">＋ Новий працівник</button>
    </div>
    <div id="directory" tabindex="-1" role="group" aria-label="Список працівників"></div>`;
    function renderList() {
      const list = $("#directory");
      const activeCount = data.users.filter(u => u.active).length;
      list.innerHTML = `<p>Активні · ${activeCount}　Деактивовані · ${data.users.length - activeCount}</p>
        <div class="staff-row staff-labels"><span>Працівник</span><span>Посада</span><span>Статус акаунта</span></div>` +
        [...data.users].sort((a,b) => a.name.localeCompare(b.name, "uk")).map(u => {
          const content = `<span><strong>${escape(u.name)}</strong><small>${escape(u.login)}</small></span>
            <span>${escape(position(u))}</span>
            <span class="staff-state ${u.active ? "enabled" : ""}">${u.active ? "Активний" : "Деактивований"}</span>`;
          if (u.role === "admin") return `<div class="staff-row">${content}</div>`;
          return `<button type="button" class="staff-row" data-staff="${u.id}"
            aria-pressed="${String(u.id) === selected}">${content}<span aria-hidden="true">›</span></button>`;
        }).join("") +
        (users.length ? "" : "<p>Додайте першого працівника й одразу оберіть його посаду та права.</p>");
      list.onclick = event => {
        const row = event.target.closest("[data-staff]");
        if (!row || $("#edit")?.inert) return;
        if (row.dataset.staff !== selected) staff(row.dataset.staff);
        $("#person").focus({preventScroll:true});
        $("#edit").scrollIntoView({block:"start"});
      };
    }
    if (!creating && !users.some(u => String(u.id) === selected)) {
      history.replaceState(null, "", "#staff-list");
      panel.innerHTML = directory;
      $("#addStaff").onclick = start;
      renderList();
      return;
    }
    const fields = creating ? `
      <div class="grid">
        <label>Ім’я та прізвище<input name="name" required autocomplete="off" placeholder="Іван Петренко"></label>
        <label>Логін для входу<input name="login" required minlength="2" autocomplete="off" autocapitalize="none" placeholder="ivan"></label>
        <label>Пароль (від 6 символів)<input name="password" required type="password" minlength="6" autocomplete="new-password"></label>
        <label>Telegram (необов’язково)<input name="tg_username" placeholder="@ivan" autocomplete="off"></label>
      </div>` : "";
    panel.innerHTML = `
      ${creating ? "<h2>Новий працівник</h2>" : directory}
      <form id="edit">
        ${creating ? "" : '<div class="staff-head"><h2>Посада та доступ</h2><button type="button" id="backToList">↑ До списку</button></div>'}
        ${fields}
        <div class="${creating ? "" : "grid"}">
          ${creating ? "" : `<label>Працівник<select id="person">${options(users.map(u => [u.id, label(u)]))}</select></label>`}
          <label>Посада або профіль<select id="role" ${creating ? "required" : ""}>
            <option value="">${creating ? "Оберіть посаду" : "Базові права"}</option>
            <optgroup label="Готові посади">${options(Object.entries(data.positions).map(([k,r])=>[k,r.name]))}</optgroup>
            ${Object.keys(data.roles).length ? '<optgroup label="Профілі компанії">' + options(Object.entries(data.roles).map(([k,r])=>[k,r.name])) + '</optgroup>' : ""}
          </select></label>
        </div>
        ${creating ? "" : '<div id="accountTools" class="account-tools"></div>'}
        <div id="staffChecks"></div>
        <p id="effective" role="status"></p>
        <div class="staff-actions">
          <button class="save">${creating ? "Створити працівника" : "Зберегти доступ"}</button>
          ${creating ? '<button type="button" id="cancelStaff">Скасувати</button>' : ""}
        </div>
      </form>
      <dialog id="accountDialog" aria-labelledby="accountTitle"></dialog>`;
    const person = $("#person"), role = $("#role"), form = $("#edit"),
      user = () => creating ? null : users[person.selectedIndex];
    let draft = {};
    function draw() {
      const cap = {...profiles[role.value]};
      const installer = user()?.role === "installer";
      if (installer || cap.menu === "installer") cap.costs = false;
      const limited = cap.costs === false || draft.costs === false;
      $("#staffChecks").innerHTML = checks(draft, cap);
      const reason = installer ? "Базові права монтажника" :
        cap.costs === false ? "Обмеження профілю" : "Вимкнено доступ до цін";
      $("#effective").textContent = limited
        ? reason + ". " + installerNotice
        : "Сірі опції обмежені профілем. Фінанси доступні лише адміністраторам.";
    }
    form.onchange = event => {
      if (event.target.type !== "checkbox") return;
      draft = permissions(form, draft);
      if (event.target.name === "costs") {
        draw();
        form.elements.costs.focus();
      }
    };
    role.onchange = draw;
    if (creating) {
      $("#cancelStaff").onclick = () => staff(selected);
      draw();
    } else {
      $("#addStaff").onclick = start;
      $("#backToList").onclick = () => {
        $("#directory").focus({preventScroll:true});
        $("#panel").scrollIntoView({block:"start"});
      };
      function refreshAccount() {
        selected = person.value;
        renderList();
        person.selectedOptions[0].text = label(user());
        accountTools(user(), refreshAccount);
      }
      person.onchange = () => {
        refreshAccount();
        history.replaceState(null, "", "#staff-" + user().id);
        role.value = user().assignment.role;
        draft = {...user().assignment.restrict};
        draw();
      };
      if (users.some(u => String(u.id) === selected)) person.value = selected;
      person.onchange();
      form.scrollIntoView({block:"start"});
    }
    form.onsubmit = handle(async () => {
      if (form.inert) return;
      const payload = {role: role.value, restrict: permissions(form, draft)};
      form.inert = true;
      try {
        if (creating) {
          const {name, login, password, tg_username} = form.elements;
          const created = await request("/crm/api/users", "POST", {
            name: name.value.trim(), login: login.value.trim(), password: password.value,
            tg_username: tg_username.value.trim() || null, assignment: payload,
          });
          password.value = "";
          if (form.isConnected) await show(2, String(created.id));
          notify("Створено · " + created.name);
          return;
        }
        const u = user();
        await api("/users/" + u.id, "PUT", payload);
        u.assignment = payload;
        if (form.isConnected) renderList();
        person.selectedOptions[0].text = label(u);
        notify("Збережено · " + label(u));
      } finally {
        form.inert = false;
      }
    });
  }
  function license(info) {
    const end = info.until ? info.until.split("-").reverse().join(".") : "Безстроково";
    const state = info.readonly ? "Лише перегляд" : "Активна";
    const modules = Object.entries(info.options).map(([key, name]) =>
      `<div class="line"><strong>${escape(name)}</strong>
       <span>${info.modules.includes(key) ? "Включено" : "Не включено"}</span></div>`).join("");
    panel.innerHTML = `<h2>Ліцензія · ${escape(info.plan)}</h2>
      <p>Компанія <strong>${escape(info.company)}</strong> · ${state}</p>
      <div class="grid">
        <div class="muted">Термін дії<br><strong>${end}</strong>
          ${info.days == null ? "" : "<small> · Залишилось днів — "+info.days+"</small>"}</div>
        <div class="muted">Активні працівники<br><strong>${info.active} / ${info.seats ?? "без ліміту"}</strong></div>
      </div>
      <p>Адміністратори також займають місця. Вимкнені облікові записи не враховуються.</p>
      ${info.notice ? '<p role="status">'+escape(info.notice)+'</p>' : ""}
      <h3>Модулі тарифу</h3>${modules}
      ${info.configured ? `<form id="activateLicense">
        <label>Код ліцензії<input name="code" required maxlength="4096" autocomplete="off" spellcheck="false"></label>
        <button class="save" type="submit">Активувати ліцензію</button>
      </form>` : info.kind === "internal" ? "" :
        "<p>Для активації налаштуйте на сервері відкритий ключ видавця CRM_LICENSE_PUBLIC_KEY.</p>"}`;
    const form = $("#activateLicense");
    if (form) form.onsubmit = handle(async () => {
      await api("/license", "PUT", { code: form.elements.code.value.trim() });
      await show(6);
      window.cvitShell?.refresh();
      notify("Ліцензію активовано. Оновіть інші відкриті вкладки.");
    });
  }
  let refreshMonitor;
  async function diagnostics(seq) {
    if (seq !== version) return;
    let wait = 30000;
    try {
      const s = await api("/monitor");
      if (seq !== version) return;
      if (!s.at) {
        panel.textContent = s.issues?.join(" · ") || "Збираємо показники сервера…";
        wait = s.issues ? 15000 : 1500;
        return;
      }
      const labels = {
        ok:"Доступна", error:"Помилка", unused:"Не створено", disabled:"Вимкнено",
        locked:"Вхід призупинено", unconfigured:"Без доступу", login_failed:"Помилка входу",
        unknown:"Без перевірки", missing:"Копії ще немає", late:"Копія застаріла",
        off:"Вимкнено", invalid:"Перевірте налаштування", ready:"Налаштовано",
        sent:"Останнє повідомлення надіслано", failed:"Збій надсилання"
      };
      const badge = (state, title) =>
        `<span class="health-pill hs-${escape(state)}">${escape(title || labels[state] || "Немає даних")}</span>`;
      const row = (name, value, sub = "") =>
        `<div class="health-row"><div>${escape(name)}${sub ? `<small>${escape(sub)}</small>` : ""}</div>${value}</div>`;
      const metric = (label, percent, detail) =>
        `<div class="health-stat"><small>${label}</small><strong>${percent == null ? "—" : percent + "%"}</strong>
          <div><i style="width:${percent ?? 0}%"></i></div><small>${detail}</small></div>`;
      const r = s.resources, b = s.backup, sync = s.sync;
      const uptime = s.uptime < 60 ? "менше хвилини" :
        (s.uptime >= 3600 ? Math.floor(s.uptime / 3600) + " год " : "") + Math.floor(s.uptime / 60) % 60 + " хв";
      const alerts = [...s.issues];
      if (s.maintenance_error) alerts.push("Помилка фонової операції");
      if (r.cpu == null || r.ram == null) alerts.push("Для CPU та пам’яті встановіть psutil на сервері");
      if (r.free == null) alerts.push("Дані диска недоступні");
      if (Date.now() - Date.parse(s.at) > 180000) alerts.push("Показники застаріли");
      if (["invalid", "failed"].includes(s.telegram)) alerts.push("Перевірте Telegram");
      const failed = s.portals?.filter(p => ["error","login_failed","locked"].includes(p.state)).length;
      const open = panel.querySelector("details[open]") ? "open" : "";
      const total = s.prices.reduce((n,p) => n + p.count, 0).toLocaleString("uk-UA");
      const syncName = sync.busy ? "Триває оновлення" : sync.ok == null ? "Після запуску прайси ще не оновлювалися" :
        sync.ok ? "Оновлено" : "Помилка оновлення";
      const time = new Date(s.at).toLocaleTimeString("uk-UA");
      panel.innerHTML = `<div class="health">
        <div class="health-title"><h2>Стан сервера</h2>
        ${alerts.length ? badge("error","Потрібна увага") : badge("ok","Сервер працює")}</div>
        <p>CVIT CRM ${escape(s.version || "—")} · Перевірено о ${time} · CRM працює ${uptime}</p>
        ${alerts.length ? '<ul class="health-notes">'+alerts.map(a=>"<li>"+escape(a)+"</li>").join("")+'</ul>' : ""}
        <div class="health-stats">
          ${metric("Процесор",r.cpu,"Завантаження")}
          ${metric("Пам’ять",r.ram,r.memory == null ? "Немає даних" : "Усього "+r.memory+" ГіБ")}
          ${metric("Диск CRM",r.disk,r.free == null ? "Немає даних" : "Вільно "+r.free+" ГіБ")}
        </div>
        <p>${s.scope === "docker" ? "Показники середовища Docker" : "Показники сервера"} · Збір щохвилини</p>
        <h3>Бази й обслуговування</h3>
        ${s.databases.map(d=>row(d.name,badge(d.state))).join("")}
        ${row("Щоденна копія",badge(b.state,b.state==="ok"?"Готова":""),b.day)}
        ${b.external ? row("Зовнішня копія", badge(b.external, {
          ok:"Перевірена", off:"Ще немає звіту", error:"Збій або понад 30 год"
        }[b.external]), "Останній звіт планувальника Windows") : ""}
        ${row("Telegram",badge(s.telegram),"Сповіщення про збої")}
        <h3>Позицій у прайсах · ${total}</h3>
        <p>${syncName}${sync.at ? " · "+escape(sync.at) : ""}</p>
        ${sync.failed.length ? '<p>Не оновлено · '+escape(sync.failed.join(", "))+"</p>" : ""}
        ${s.prices.map(p=>row(p.name,"<b>"+p.count.toLocaleString("uk-UA")+"</b>")).join("")}
        <details ${open}><summary>Кабінети постачальників · ${failed == null ? "немає даних" : "помилок "+failed}</summary>
          <p>Останній збережений результат. Моніторинг не входить у кабінети.</p>
          ${(s.portals || []).map(p=>row(p.name,badge(p.state,p.state==="ok"?"Успішно":""),p.at)).join("")}
        </details></div>`;
    } catch {
      if (seq === version) panel.textContent = "Сервер не надав показники. Повторюємо спробу за 30 секунд.";
    } finally {
      if (seq === version) refreshMonitor = setTimeout(() => diagnostics(seq), wait);
    }
  }
  async function show(index, key) {
    clearTimeout(refreshMonitor);
    const seq = ++version;
    active = index;
    tabs
      .querySelectorAll("button")
      .forEach((b, i) => b.classList.toggle("on", i === index));
    panel.textContent = "Завантаження…";
    try {
      if (index === 7) return diagnostics(seq);
      if (index === 6) {
        const info = await api("/license");
        if (seq === version) license(info);
        return;
      }
      if (index === 5) {
        const copies = await api("/backups");
        if (seq !== version) return;
        panel.innerHTML =
          '<h2>Резервні копії</h2><p>Автоматична копія створюється щодня. Зберігаємо останні 14 днів. Відновлення створює окрему папку на сервері й залишає робочу CRM без змін.</p><div id="report" role="status"></div>' +
          (copies.length
            ? copies
                .map(
                  (c) =>
                    '<div class="line"><div><strong>' +
                    escape(c.day) +
                    "</strong><small>" +
                    (c.size / 1048576).toFixed(1) +
                    " МБ</small></div>" +
                    (c.restorable
                      ? '<button data-day="' +
                        escape(c.day) +
                        '">Відновити окремо</button>'
                      : "<small>Попередня версія</small>") +
                    "</div>",
                )
                .join("")
            : "<p>Завершених копій поки немає.</p>");
        panel.querySelectorAll("[data-day]").forEach(
          (b) =>
            (b.onclick = handle(async () => {
              if (
                !confirm(
                  "Відновити бази за " + b.dataset.day + " в окрему папку?",
                )
              )
                return;
              const report = $("#report");
              report.textContent = "Перевіряємо бази…";
              try {
                const r = await api(
                  "/backups/" + b.dataset.day + "/restore",
                  "POST",
                );
                report.className = "muted";
                report.textContent =
                  "Готово. У каталозі копій створено " +
                  r.folder +
                  ". Проєктів — " +
                  r.counts.jobs +
                  ", версій — " +
                  r.counts.revisions +
                  ", повідомлень — " +
                  r.counts.messages +
                  ". Для запуску копії на іншому порту скористайтеся deploy.py --restore.";
              } catch (e) {
                report.textContent = e.message;
              }
            })),
        );
        return;
      }
      const result = await api(
        index === 3 ? "/sessions" : index === 4 ? "/history" : "",
      );
      if (seq !== version) return;
      if (index < 3) {
        data = result;
        [company, roles, staff][index](key);
        return;
      }
      panel.innerHTML =
        "<h2>" +
        (index === 3 ? "Активні сеанси" : "Останні 150 подій") +
        "</h2>" +
        result
          .map(
            (r) =>
              '<div class="line"><div><strong>' +
              escape(r.name || "Система") +
              "</strong><small>" +
              escape(index === 3 ? r.login + " · до " + r.expires : r.stamp) +
              "</small></div>" +
              (index === 4
                ? "<div>" + escape(r.action) + "</div>"
                : r.current
                  ? "<small>Цей сеанс</small>"
                  : '<button data-key="' +
                    escape(r.key) +
                    '">Завершити</button>') +
              "</div>",
          )
          .join("");
      panel.querySelectorAll("[data-key]").forEach(
        (b) =>
          (b.onclick = handle(async () => {
            if (!confirm("Завершити цей сеанс?")) return;
            await api("/sessions/" + b.dataset.key, "DELETE");
            await show(3);
            notify("Сеанс завершено");
          })),
      );
    } catch (err) {
      if (seq === version) panel.textContent = err.message;
    }
  }
  titles.forEach((title, i) => {
    const b = document.createElement("button");
    b.textContent = title;
    b.onclick = () => {
      if (location.hash.startsWith("#staff-")) history.replaceState(null, "", location.pathname + location.search);
      show(i);
    };
    tabs.append(b);
  });
  function openTab() {
    const match = location.hash.match(/^#staff-(\d+)$/);
    if (match) return show(2, match[1]);
    if (location.hash === "#staff-list") return show(2);
    return show(location.hash === "#monitor" ? 7 : location.hash === "#license" ? 6 : 0);
  }
  window.addEventListener("hashchange", openTab);
  openTab();
})();
