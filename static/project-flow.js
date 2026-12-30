"use strict";

// Loaded on the projects page. Reuse its session, rights, team directory and request helper.
window.projectFlow = async function () {
  let data, index, grouped, preview = [], busy = false, dirty = false, displayedJob;
  let query = new URLSearchParams(location.search);
  let view = query.get("view") || "jobs", jobId = Number(query.get("flowjob"));
  let phase = -1, lead = 0, filter = "", term = "";
  const writable = !state.license?.readonly;
  const edit = writable && !tech && permitted("project_edit");
  const importable = admin && edit;
  const day = s => s ? s.slice(0,10).split("-").reverse().join(".") : "—";
  const person = id => esc(byId(id));
  const due = j => j.flow.settings.due || j.deadline;
  const late = j => j.flow.phase < 4 && due(j) && due(j) < state.today;
  const price = v => v == null ? "Невідомо" : money(v);
  const cents = v => Math.round(Number(v) * 100);
  const sum = (rows, key) => rows.reduce((n, x) => n + cents(x.order[key]), 0) / 100;
  const button = (name, act, cls = "") => `<button type="button" class="${cls}" data-pf="${act}">${esc(name)}</button>`;
  const option = (id, label, selected) => `<option value="${esc(id)}" ${id === selected ? "selected" : ""}>${esc(label)}</option>`;
  const field = (key,label,value="",type="text",attrs="") =>
    `<label>${esc(label)}<input name="${key}" type="${type}" value="${esc(value)}" ${attrs}></label>`;
  const box = (k,i,label,on) => `<label class="pf-check"><input type="checkbox" name="${k}" value="${i}" ${on ? "checked" : ""}>${esc(label)}</label>`;
  const wrap = (cols, rows, empty="За цими умовами записів немає") => rows ?
    `<div class="pf-scroll"><table><thead><tr>${cols.map(t=>`<th>${esc(t)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>` :
    `<div class="pf-empty">${esc(empty)}</div>`;
  const title = j => `${button(j.name,"open:"+j.id,"pf-link")}<small>№${j.id} · ${esc(j.customer || state.stages[j.stage])}</small>`;
  const badge = j => `<span class="pf-tag pf-c${j.flow.phase}">${esc(data.phases[j.flow.phase])}</span>`;
  const deadline = j => `<span class="${late(j) ? "pf-warn" : ""}">${day(due(j))}${late(j) ? " · прострочено" : ""}</span>`;
  const ordersOf = id => grouped.get(id) || [];
  function prepare(next) {
    data = next;
    index = new Map(data.jobs.map(j=>[j.id,j]));
    grouped = new Map();
    data.orders.sort((a,b)=>b.order.day.localeCompare(a.order.day));
    for (const [i,x] of data.orders.entries()) {
      x.index = i;
      if (!grouped.has(x.job)) grouped.set(x.job,[]);
      grouped.get(x.job).push(x);
    }
    if (!data.orders_allowed && view === "orders") view = "jobs";
  }
  function message(s, error=false) {
    const el = $("#pf-message");
    el.textContent = s;
    el.classList.toggle("pf-warn",error);
    if (error) el.scrollIntoView({block:"center"});
  }
  function navigate(next, id=0) {
    if (dirty && !confirm("Вийти без збереження змін?")) return;
    if (view !== next) { term = filter = ""; lead = 0; phase = -1; }
    view = next; jobId = id;
    history.replaceState(null,"","/projects?section=flow&view="+view+(jobId?"&flowjob="+jobId:""));
    render();
  }
  const withFinance = admin && included("finance");
  function showReview(j) {
    const node = $("#pf-review");
    if (!node || !j) return;
    loadSection("director")
      .then(()=>node.isConnected && window.mountClosing(node,j))
      .catch(e=>{node.textContent=e.message;});
  }
  function render(note="") {
    dirty = false;
    $("#create").hidden = !!jobId || view !== "jobs" || !writable || tech || !permitted("project_create");
    if (!$("#create").hidden) {
      const leads = state.people.filter(p=>data.managers.includes(p.id));
      const intake = $("#pf-intake");
      intake.hidden = false;
      intake.innerHTML = `${permitted("customers")?field("customer","Покупець","","text","maxlength=240"):""}
        ${field("source","Джерело звернення","","text","maxlength=100")}
        <div class="est-fields">
        <label>Менеджер<select required name="lead">${options(leads,state.uid)}</select></label>
        <label>Резервний менеджер<select name="backup">${option("","Без резерву","")+options(leads,null)}</select></label>
        </div>`;
    }
    const tabs = [["jobs","Проєкти"],["schedule","Графік бригад"]];
    if (data.orders_allowed) tabs.splice(1,0,["orders","Замовлення BAS"]);
    screenEl.innerHTML = `<div class="pf">
      <div class="actions">${tabs.map(([key,label])=>button(label,"view:"+key,view===key?"active":"")).join("")}</div>
      <div id="pf-message" role="status">${esc(note)}</div>
      <div id="pf-body"></div></div>`;
    if (jobId) {
      const j = index.get(jobId);
      displayedJob = j;
      $("#pf-body").innerHTML = button("← До реєстру","back") + (j ? project(j) : panel("Проєкт недоступний або в кошику."));
      showReview(j);
      return;
    }
    const managers = state.people.filter(p=>data.jobs.some(j=>j.lead===p.id));
    const choices = view === "orders" ? [["unlinked","Без проєкту"],["ship","Дата відвантаження минула"]] :
      [["late","Прострочені"],["active","В роботі"],["closed","Закриті"],["missing","Без графіка"]];
    $("#pf-body").innerHTML = `<div id="pf-stages"></div>
      ${view==="orders" && importable ? importTools() : ""}
      <div class="pf-tools">
        <input id="pf-q" type="search" value="${esc(term)}" aria-label="Пошук" placeholder="${tech?"Назва або номер проєкту":"Проєкт, покупець або номер"}">
        <select id="pf-lead" aria-label="Менеджер">${option(0,"Усі менеджери",lead)+options(managers,lead)}</select>
        <select id="pf-filter" aria-label="Стан">${option("","Усі записи",filter)+choices.map(([k,n])=>option(k,n,filter)).join("")}</select>
        ${button("Скинути","reset")}
      </div><div id="pf-results"></div>`;
    $("#pf-q").oninput = e => { term = e.target.value; results(); };
    $("#pf-lead").onchange = e => { lead = Number(e.target.value); results(); };
    $("#pf-filter").onchange = e => { filter = e.target.value; results(); };
    results();
  }
  function results() {
    const q = term.trim().toLocaleLowerCase("uk");
    const matches = (...a) => a.join(" ").toLocaleLowerCase("uk").includes(q);
    const list = $("#pf-results");
    if (view==="orders") {
      const rows = data.orders.filter(x=>{
        const o=x.order, j=index.get(x.job);
        return (!lead || j?.lead===lead) && (!filter || (filter==="unlinked" ? !x.job : o.ship_date && o.ship_date<state.today)) &&
          matches(o.number,o.customer,o.status,o.project,o.comment,j?.name);
      });
      list.innerHTML = orderTable(rows);
      return;
    }
    let jobs = data.jobs.filter(j=>
      (!lead || j.lead===lead) && (!filter || ({late:late(j),active:j.flow.phase<4,closed:j.flow.phase===4,
        missing:!j.flow.settings.schedule.start && j.flow.phase!==4})[filter]) &&
      (matches(j.name,j.id,j.customer) || ordersOf(j.id).some(x=>matches(x.order.number,x.order.customer))));
    const names = data.phases.slice(0,4);
    $("#pf-stages").innerHTML = `<div class="pf-stages">${names.map((n,i)=>
      `<button class="pf-step pf-c${i}" data-pf="phase:${i}" aria-pressed="${phase===i}">
      <span>${i+1}. ${esc(n)}</span><strong>${jobs.filter(j=>j.flow.phase===i).length}</strong></button>`).join("")}</div>`;
    if (phase>=0) jobs = jobs.filter(j=>j.flow.phase===phase);
    const scheduling = view==="schedule";
    const sortKey = j => (scheduling ? j.flow.settings.schedule.start : due(j)) || "9999-12-31";
    jobs.sort((a,b)=>sortKey(a).localeCompare(sortKey(b)) || b.id-a.id);
    const cols = scheduling ? ["Проєкт","Виконавці",...Object.values(data.dates),"Фото"] :
      ["Проєкт","Менеджер","Віха","Строк",...(data.orders_allowed?["BAS · к-сть","Сума замовлень"]:[]),"Фото"];
    const lines = jobs.map(j=>{
      const f=j.flow, s=f.settings, orders=ordersOf(j.id);
      const crew = [...s.crew.map(person),esc(s.contractor)].filter(Boolean).join(", ");
      const body = scheduling ?
        `<td>${crew||"—"}</td>${Object.keys(data.dates).map(k=>`<td>${day(s.schedule[k])}</td>`).join("")}` :
        `<td>${person(j.lead)}${s.backup?`<small>Резерв · ${person(s.backup)}</small>`:""}</td>
         <td>${badge(j)}${tech || f.phase===4 ? "" : `<small>${f.checks.length} з ${data.tasks[f.phase].length} пунктів</small>`}</td>
         <td>${deadline(j)}</td>${data.orders_allowed?`<td>${orders.length}</td><td class="pf-num">${orders.length?price(sum(orders,"amount")):"—"}</td>`:""}`;
      return `<tr><td>${title(j)}</td>${body}<td>${j.photos.length}</td></tr>`;
    }).join("");
    list.innerHTML = panel(`<h2>${scheduling?"Графік бригад":"Проєкти"} · ${jobs.length}</h2>`+wrap(cols,lines));
  }
  function orderTable(rows,j=null) {
    const known = rows.every(x=>x.order.paid != null);
    const amount = sum(rows,"amount");
    const cols = ["Дата","Номер","Стан","Покупець","Сума",...(admin?["Оплачено"]:[]),"Відвантаження","Проєкт",...(admin?["Коментар",""]:[])];
    const html = rows.map(x=>{
      const o=x.order, linked=index.get(x.job);
      return `<tr><td>${day(o.day)}</td><td>${esc(o.number)}</td><td>${esc(o.status||"—")}</td>
        <td>${esc(o.customer)}</td><td class="pf-num">${price(o.amount)}</td>${admin?`<td>${price(o.paid)}</td>`:""}
        <td>${day(o.ship_date)}<small>${esc(o.shipping)}</small></td>
        <td>${linked ? (j ? esc(linked.name) : button(linked.name,"open:"+linked.id,"pf-link")) : `<span class="pf-warn">Без проєкту</span>`}
        ${o.project && o.project!==linked?.name ? `<small>BAS · ${esc(o.project)}</small>` : ""}</td>
        ${admin?`<td>${esc(o.comment)}</td><td>${importable && linked?.flow.phase!==4 ? button("Редагувати","edit:"+x.index):""}</td>`:""}</tr>`;
    }).join("");
    return panel(`<div class="row"><h2>Замовлення BAS · ${rows.length}</h2>${importable && j && j.flow.phase!==4?button("＋ Замовлення","add"):""}</div>
      ${rows.length?`<p>Разом <b>${price(amount)}</b>${admin?" · Залишок "+(known?price(Math.round((amount-sum(rows,"paid"))*100)/100):"невідомий, є незвірені оплати"):""}</p>`:""}
      ${wrap(cols,html,j?"До цього проєкту ще не прив’язано замовлень":"Немає замовлень для показу")}`);
  }
  function importTools() {
    return panel(`<div class="actions">${button("＋ Замовлення","add","primary")}
      <label class="action pf-file">Імпорт XLSX / CSV<input id="pf-file" type="file" accept=".xlsx,.csv"></label>
      <a class="action" href="/api/projects/flow/bas/template">Шаблон Excel</a>
      ${data.odata ? button("Завантажити з BAS","odata"):"<small>OData не налаштовано · доступний імпорт файлу</small>"}</div>
      <small>Обов’язкові колонки — Дата, Номер, Покупець, Сума. До 1000 рядків у гривнях. Зміни зберігаються після перегляду.</small>`);
  }
  function jobPicker(id,n="job") {
    const name = index.get(id)?.name;
    return `<input type="text" aria-label="Проєкт CRM" placeholder="Без проєкту" name="${n}" list="pf-projects"
      value="${name?esc(id+" · "+name):""}">`;
  }
  function projectOptions() {
    return `<datalist id="pf-projects">${data.jobs.filter(j=>j.flow.phase!==4).map(j=>
      `<option value="${esc(j.id+" · "+j.name)}"></option>`).join("")}</datalist>`;
  }
  function resolve(input) {
    const value = input.trim();
    if (!value) return null;
    const id=Number(value.split(" · ")[0]), j=index.get(id);
    if (!j || (value!==String(id) && value!==id+" · "+j.name))
      throw Error("Виберіть проєкт зі списку або введіть його номер у CRM");
    return id;
  }
  function showModal(title,content) {
    const el = document.createElement("dialog");
    el.className = "pf pf-modal";
    el.innerHTML = `<form id="pf-dialog"><div class="row"><h2>${title}</h2>${button("Закрити","cancel")}</div>
      ${content}${projectOptions()}<p id="pf-issue" role="alert" class="pf-warn"></p>
      <div class="row"><button class="primary" type="submit">Зберегти замовлення</button></div></form>`;
    el.onclose = () => el.remove();
    screenEl.appendChild(el);
    el.showModal();
  }
  function single(x) {
    const o=x?.order || {day:state.today,customer:index.get(jobId)?.customer,status:"В роботі"};
    preview = x ? [x] : [];
    showModal(x?"Редагувати замовлення BAS":"Нове замовлення BAS",`<div class="pf-grid">
      ${field("number","Номер",o.number,"text","required maxlength=80 "+(x?"readonly":""))}
      ${field("day","Дата",o.day,"date","required "+(x?"readonly":""))}
      ${field("customer","Покупець",o.customer,"text","required maxlength=240 "+(x&&!o.ref?"readonly":""))}
      ${field("status","Стан",o.status,"text","maxlength=100")}
      ${field("amount","Сума, ₴",o.amount,"number","required min=0 step=0.01")}
      ${field("paid","Оплачено, ₴",o.paid,"number","min=0 step=0.01 placeholder=Невідомо")}
      ${field("ship_date","Дата відвантаження",o.ship_date,"date")}
      ${field("shipping","Стан відвантаження",o.shipping,"text","maxlength=100")}
      <label>Проєкт CRM${jobPicker(x ? x.job : jobId)}</label>
      ${field("comment","Коментар",o.comment,"text","maxlength=800")}
      </div><small>Щоб прибрати прив’язку до проєкту, очистьте поле «Проєкт CRM».</small>`);
  }
  function confirmImport(lines) {
    preview = lines;
    const rows = lines.map((x,i)=>{
      const o=x.order;
      return `<tr><td><input type="checkbox" name="use" value="${i}" aria-label="Імпортувати рядок ${i+1}" checked></td>
        <td>${esc(o.number)}<small>${day(o.day)} · ${x.version?"Оновлення":"Нове"}</small></td>
        <td>${esc(o.customer)}<small>${esc(o.status)} · ${day(o.ship_date)} ${esc(o.shipping)}</small></td>
        <td>${price(o.amount)}<small>Оплата · ${price(o.paid)}</small></td>
        <td>${esc(o.project||"—")}<small>${esc(o.comment)}</small></td>
        <td>${jobPicker(x.job,"project"+i)}</td></tr>`;
    }).join("");
    showModal("Перевірка імпорту · "+lines.length,`<p>Порожнє поле залишить документ без проєкту. Зніміть позначку, щоб пропустити рядок.</p>
      ${wrap(["","Замовлення","Покупець","Сума","З BAS","Проєкт CRM"],rows)}`);
  }
  function gallery(j) {
    return j.photos.map(p=>{
      const url="/api/projects/flow/"+j.id+"/report/"+encodeURIComponent(p.token);
      return `<figure><a href="${url}" rel="noopener" target="_blank"><img loading="lazy" src="${url}" alt="Фото об’єкта"></a>
        <figcaption>${esc(p.note)}<small>${person(p.author)} · ${day(p.stamp)}</small></figcaption></figure>`;
    }).join("") || '<small>Фотографій ще немає</small>';
  }
  function project(j) {
    const f=j.flow, ph=f.phase, s=f.settings, closed=ph===4;
    const team = state.people.filter(p=>j.team.includes(p.id));
    const assigned = !tech || !s.crew.length || s.crew.includes(state.uid);
    const upload = !closed && assigned && writable && permitted("project_files");
    const modify = !closed && (tech ? upload && ph===2 : edit);
    const canMove = modify && !tech && (ph!==3 || admin);
    const steps = data.phases.slice(0,4).map((name,i)=>
      `<div class="pf-step pf-c${i} ${i>ph?"pf-future":""}" aria-current="${i===ph?"step":"false"}">
        ${i<ph?"✓ ":i+1+". "}${esc(name)}</div>`).join("");
    const checks = data.tasks[ph].map((name,i)=>name ? box("checks",i,name,f.checks.includes(i)) : "").join("");
    const help = tech ? (modify ? "Відмітьте виконані роботи й додайте фото з об’єкта." : "Перегляньте графік і завдання для вашої бригади.") : [
      "Вкажіть, звідки надійшло звернення. Основного менеджера та команду можна змінити в картці проєкту.",
      "Для типового проєкту адаптуйте шаблон. Для складного підготуйте специфікацію з технічним спеціалістом.",
      "Для переходу потрібні замовлення BAS, дати монтажу, виконавці й фото.",
      "Проєкт закриває адміністратор після звірки оплат за кожним замовленням."
    ][ph];
    const plan = tech ? `<div class="pf-grid">${Object.entries(data.dates).map(([k,v])=>
      `<div><small>${esc(v)}</small>${day(s.schedule[k])}</div>`).join("")}</div><p>${esc(s.technical)}</p>` :
      `<div class="pf-grid">${Object.entries(data.dates).map(([k,v])=>field(k,v,s.schedule[k],"date")).join("")}</div>
      <h3>Виконавці</h3><div class="pf-grid">${team.map(p=>box("crew",p.id,p.name,s.crew.includes(p.id))).join("") ||
      '<small>Спочатку додайте працівників до команди в картці проєкту.</small>'}</div>
      ${field("contractor","Підрядник",s.contractor,"text","maxlength=160")}
      <label>Завдання для монтажників · без цін<textarea maxlength="1200" name="technical">${esc(s.technical)}</textarea></label>`;
    const details = tech ? "" : panel(`<h2>Параметри віхи</h2><div class="pf-grid">
      ${field("source","Джерело звернення",s.source,"text","maxlength=100")}
      <label>Тип проєкту<select name="kind">${option("standard","Типовий · шаблон",s.kind)+option("custom","Складний · технічне рішення",s.kind)}</select></label>
      <label>Резервний менеджер<select name="backup">${option("","Без резерву","")+options(state.people.filter(p=>p.id!==j.lead && (j.team.includes(p.id)||p.id===j.owner) && data.managers.includes(p.id)),s.backup)}</select></label>
      ${field("due","Строк поточної віхи",s.due,"date")}
      </div><label>Потреби, рішення та висновки · для менеджерів<textarea name="note" maxlength="1600">${esc(s.note)}</textarea></label>`);
    const history = (f.history||[]).slice().reverse().map(h=>`<p>${day(h.stamp)} · ${person(h.actor)} · ${esc(data.phases[h.phase])} · ${h.reopened?"Відкрито для виправлення":h.advanced?"Віху завершено":h.checks.length+" з "+data.tasks[h.phase].length}</p>`).join("");
    return `<div class="row pf-heading"><div><h2>${esc(j.name)}</h2><span class="muted">№${j.id} · ${person(j.lead)} · ${deadline(j)}</span></div>
      <a href="/projects?job=${j.id}" class="action">${tech?"Картка проєкту":"Кошторис і команда"}</a></div>
      <div class="pf-stages">${steps}</div>
      ${withFinance ? '<div id="pf-review" class="cvd">Завантажую фінансову звірку…</div>' : ""}
      <form id="pf-save"><fieldset ${modify?"":"disabled"}>
        ${panel(`<h2>${esc(data.phases[ph])}</h2>${closed?"":`<p class="muted">${help}</p>${checks}`}`)}
        ${details}${panel("<h2>Графік робіт</h2>"+plan)}
        ${modify ? `<div class="actions"><button class="primary" type="submit">Зберегти зміни</button>
        ${canMove ? (ph<3?field("next_due","Строк наступної віхи","","date"):"")+`<button type="submit" value="advance">${ph===3?"Закрити проєкт":"Завершити віху"}</button>`:""}</div>`:""}
      </fieldset></form>
      ${panel(`<h2>Фотозвіти</h2>${upload?`<form class="actions" id="pf-photo"><input required name="file" type="file" aria-label="Фото" accept="image/jpeg,image/png,image/webp">
        <input name="note" maxlength="500" aria-label="Опис фото" placeholder="Що виконано · без цін">
        <button type="submit">Додати фото</button></form><small>До 12 МБ · фото та опис бачить команда проєкту.</small>`:""}
        <div id="pf-gallery">${gallery(j)}</div>`)}
      <div id="pf-job-orders">${data.orders_allowed?orderTable(ordersOf(j.id),j):""}</div>
      ${history?panel(`<details><summary>Історія віх</summary>${history}</details>`):""}`;
  }
  async function submit(form,advance) {
    const fd = new FormData(form), get = key=>fd.get(key);
    if (form.id==="pf-photo") {
      if(get("file").size>12*1024*1024) throw Error("Максимальний розмір фото — 12 МБ");
      await api("/flow/"+jobId+"/report",fd);
      const updated = (await api("/flow")).jobs.find(x=>x.id===jobId);
      if (!updated) throw Error("Оновіть дані проєкту");
      index.get(jobId).photos = updated.photos;
      $("#pf-gallery").innerHTML = gallery(updated);
      form.reset();
      message("Фотозвіт збережено");
      return;
    }
    if (form.id==="pf-save") {
      // Editing a linked order can refresh the register while the schedule form is open.
      // Submit the version originally rendered to avoid overwriting a colleague.
      const j=displayedJob;
      const settings = tech ? null : {
        source:get("source"), kind:get("kind"), backup:Number(get("backup"))||null,
        crew:fd.getAll("crew").map(Number), contractor:get("contractor"), technical:get("technical"),
        due:get("due")||null, note:get("note"),
        schedule:Object.fromEntries(Object.keys(data.dates).map(k=>[k,get(k)||null]))
      };
      const checks=fd.getAll("checks").map(Number);
      if (advance && checks.length!==data.tasks[j.flow.phase].length) throw Error("Спочатку відмітьте всі контрольні пункти");
      let review = null;
      if (advance && j.flow.phase===3 && withFinance) {
        const node=$("#pf-review");
        if (!node?.review) throw Error("Зачекайте на завантаження фінансової звірки або оновіть сторінку.");
        review = await node.review();
        if (!review) return;
      } else if (advance && !confirm(j.flow.phase===3?"Підтвердити остаточне закриття проєкту?":"Завершити віху й змінити статус проєкту?")) return;
      await api("/flow/"+jobId,{version:j.flow.version,rev:j.rev,settings,checks,advance,review,
        next_due:get("next_due")||null},"PUT");
      prepare(await api("/flow"));
      render(advance?"Віху завершено":"Зміни збережено");
      $("#pf-message").scrollIntoView({block:"center"});
      return;
    }
    let lines;
    if (fd.has("number")) {
      const {job, ...fields} = Object.fromEntries(fd);
      lines=[{order:{...preview[0]?.order,...fields,paid:fields.paid||null,ship_date:fields.ship_date||null},
        version:preview[0]?.version||0, job:resolve(job)}];
    } else {
      lines=fd.getAll("use").map(i=>({...preview[i],job:resolve(get("project"+i))}));
      if(!lines.length) throw Error("Оберіть хоча б один рядок");
    }
    const result=await api("/flow/bas/apply",{lines});
    form.closest("dialog").close();
    prepare(await api("/flow"));
    const text="Оновлено · "+result.changed+"   Без змін · "+result.unchanged;
    if (jobId && index.has(jobId)) {
      showReview(index.get(jobId));
      $("#pf-job-orders").innerHTML=orderTable(ordersOf(jobId),index.get(jobId));
      message(text);
    } else {
      render(text);
    }
  }
  async function run(action) {
    if (busy) return;
    busy=true;
    const finish=window.cvitUI.busy();
    try { message(""); await action(); }
    catch(e) {
      const issue = $("#pf-issue");
      if(issue && issue.closest("dialog").open) {
        issue.textContent=e.message;
        issue.scrollIntoView({block:"center"});
      } else message(e.message,true);
    } finally { finish(); busy=false; }
  }
  prepare(await api("/flow"));
  if (tab!=="flow") return;
  render();
  screenEl.addEventListener("submit", e=>{
    if (!e.target.closest(".pf")) return;
    e.preventDefault();
    run(()=>submit(e.target,e.submitter?.value==="advance"));
  });
  screenEl.addEventListener("input",e=>{ if(e.target.closest("#pf-save")) dirty=true; });
  window.addEventListener("beforeunload",e=>{ if(dirty){ e.preventDefault(); e.returnValue=""; } });
  screenEl.addEventListener("change",e=>{
    if(e.target.id!=="pf-file") return;
    const file=e.target.files[0];
    e.target.value="";
    if (!file) return;
    run(async()=>{
      if(file.size>8*1024*1024) throw Error("Максимальний розмір файлу — 8 МБ");
      const fd=new FormData(); fd.append("file",file);
      confirmImport((await api("/flow/bas/preview",fd)).lines);
    });
  });
  screenEl.addEventListener("click",e=>{
    const target=e.target.closest("[data-pf]");
    if(!target) return;
    const [act,value] = target.dataset.pf.split(":");
    run(async()=>{
      switch(act) {
        case "open": return navigate(view,Number(value));
        case "view": return navigate(value);
        case "back": return navigate(view);
        case "reset": term=filter=""; lead=0; phase=-1; return render();
        case "phase": phase=Number(value)===phase?-1:Number(value); return results();
        case "add": return single(null);
        case "edit": return single(data.orders[Number(value)]);
        case "cancel": return target.closest("dialog").close();
        case "odata": return confirmImport((await api("/flow/bas/odata",{})).lines);
      }
    });
  });
};
