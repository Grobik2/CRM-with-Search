/* Спільне бічне меню CVIT. Підключається на кожній сторінці:
   <link rel="stylesheet" href="/crm/static/shell.css"><script src="/crm/static/shell.js" defer></script> */
(function () {
  const ios = document.createElement("link");
  ios.rel="apple-touch-icon";ios.href="/static/cvit-192.png";document.head.append(ios);
  const link = document.createElement("link");
  link.rel="manifest"; link.href="/static/cvit.webmanifest"; document.head.append(link);
  if (window.isSecureContext && "serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js",{updateViaCache:"none"}).catch(()=>{});
  // Register before the profile request finishes so the install event is not lost.
  const standalone=matchMedia("(display-mode: standalone)");
  const runningAsApp=()=>standalone.matches || navigator.standalone===true;
  let installEvent=null,installed=false;
  const iosDevice=/iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform==="MacIntel" && navigator.maxTouchPoints>1);
  function updateInstall(){
    const entry=document.querySelector(".sb-install");
    if(entry)entry.hidden=installed||runningAsApp();
    const prompt=document.querySelector(".cv-install [data-prompt]");
    if(prompt)prompt.hidden=!installEvent||!window.isSecureContext;
  }
  window.addEventListener("beforeinstallprompt",event=>{
    event.preventDefault();
    installEvent=event;
    updateInstall();
  });
  window.addEventListener("appinstalled",()=>{
    installed=true;
    installEvent=null;
    updateInstall();
    document.querySelector(".cv-install")?.close();
    window.cvitUI?.notify("CRM встановлено","success");
  });
  standalone.addEventListener?.("change",updateInstall);
  function installHelp(){
    if(runningAsApp()||installed)return;
    const dlg=document.createElement("dialog");
    dlg.className="cv-work cv-install";
    dlg.setAttribute("aria-labelledby","cv-install-title");
    const apple=`<h3>iPhone та iPad</h3>
      <p>Відкрийте CRM у Safari. Натисніть «Поширити» → «На Початковий екран». Якщо є перемикач «Відкрити як вебпрограму», увімкніть його. Натисніть «Додати».</p>`;
    const android=`<h3>Android</h3>
      <p>У Chrome відкрийте меню ⋮ та виберіть «Установити й створити ярлик» → «Установити». Назва пункту залежить від версії браузера.</p>`;
    dlg.innerHTML=`<div class="cv-head"><strong id="cv-install-title">Застосунок CVIT CRM</strong>
        <button type="button" aria-label="Закрити">×</button></div>
      ${!window.isSecureContext?'<p class="cv-insecure">Ви підключені через HTTP. Для повної версії застосунку на телефоні відкрийте HTTPS-адресу CRM з довіреним сертифікатом. За цією адресою офлайн-сторінка недоступна.</p>':""}
      <button type="button" class="primary" data-prompt hidden>Встановити CRM</button>
      ${iosDevice?apple+android:android+apple}
      <h3>Комп’ютер</h3><p>У Chrome або Edge скористайтеся значком встановлення в адресному рядку, якщо він доступний.</p>
      <small>Для перегляду й збереження даних потрібен зв’язок із сервером компанії.</small>
      <p role="status"></p>`;
    dlg.querySelector("[aria-label]").onclick=()=>dlg.close();
    const button=dlg.querySelector("[data-prompt]");
    button.onclick=async()=>{
      const event=installEvent;
      if(!event)return;
      installEvent=null;
      button.hidden=true;
      try{
        await event.prompt();
        const choice=await event.userChoice;
        if(choice.outcome==="accepted")dlg.close();
      }catch{
        dlg.querySelector("[role=status]").textContent="Скористайтеся меню браузера для встановлення.";
      }
    };
    dlg.onclose=()=>dlg.remove();
    document.body.append(dlg);
    updateInstall();
    dlg.showModal();
  }

  // The server may still be reachable over the office LAN when the OS reports offline.
  let probe, retryTimer;
  function reachable(){
    clearTimeout(retryTimer);
    probe?.abort();
    probe=null;
    const banner=document.querySelector(".cv-connection");
    if(!banner)return;
    banner.remove();
    window.cvitUI?.notify("Зв’язок із CRM відновлено. Перевірте останні зміни.","success");
    if(!document.querySelector(".cvit-sb"))load();
    else {
      refreshUnread();
      listenInbox();
      window.dispatchEvent(new Event("cvit:inbox"));
    }
  }
  async function checkConnection(){
    clearTimeout(retryTimer);
    probe?.abort();
    const controller=probe=new AbortController();
    const timer=setTimeout(()=>controller.abort(),5000);
    const retry=document.querySelector(".cv-connection button");
    if(retry)retry.disabled=true;
    try{
      const r=await fetch("/sw.js",{cache:"no-store",signal:controller.signal,redirect:"error"});
      if(probe!==controller)return;
      if(r.ok && /javascript/i.test(r.headers.get("content-type")||""))return reachable();
    }catch{
      if(probe!==controller)return;
    }finally{clearTimeout(timer);}
    probe=null;
    if(!retry){
      const banner=document.createElement("div");
      banner.className="cv-connection";
      banner.setAttribute("role","status");
      banner.innerHTML='<span>Немає зв’язку з CRM. Зміни можуть не зберегтися.</span><button type="button">Перевірити</button>';
      banner.querySelector("button").onclick=checkConnection;
      document.body.append(banner);
    }else retry.disabled=false;
    if(!document.hidden)retryTimer=setTimeout(checkConnection,15000);
  }
  window.addEventListener("offline",checkConnection);
  window.addEventListener("online",checkConnection);
  document.addEventListener("visibilitychange",()=>{
    if(!document.hidden && document.querySelector(".cv-connection"))checkConnection();
  });
  const paths = [
    "M3 3h7v8H3z M14 3h7v5h-7z M3 15h7v6H3z M14 12h7v9h-7z",
    "M4 4h16v16H4z M8 9l2 2 5-5 M8 16h8",
    "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
    "M3 4h18v16H3z M3 10h18 M3 15h18 M10 10v10",
    "M6 3h8l5 5v13H6z M14 3v6h5 M10 13h5 M10 17h4",
    "M3 6h13 M3 12h6 M3 18h7 M20 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M19 16l3 3",
    "M3 7l9-4 9 4-9 4z M3 12l9 4 9-4 M3 17l9 4 9-4",
    "M4 21V4h11v17 M15 10h5v11 M8 8h3 M8 12h3 M8 16h3 M2 21h20",
    "M6 2h14v16H6z M3 6v16h13 M9 7h8 M9 11h8",
    "M3 7h5m4 0h9M3 17h10m4 0h4 M12 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M17 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0"
  ];
  function icon(x) {
    return `<svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="${x===reports?"M5 3h14v18H5z M9 8h6 M9 12h6 M9 16h3":x===clients?"M3 20v-3q0-4 7-4t7 4v3z M10 3a4 4 0 1 0 .01 0 M17 5q6 3 0 6 M19 14q3 1 3 5":paths[[...MAIN,...MORE].indexOf(x)]}"/></svg>`;
  }
  function canSeeReports(me) {
    return (me.role==="admin" || (me.role==="member" && me.menu==="service"))
      && me.rights?.customers!==false && me.rights?.costs!==false;
  }
  const reports = {href:"/crm/service-reports",label:"Сервісні звіти"};
  const clients = {href:"/clients",label:"Клієнти"};
  const PICK_KEY = "cvit_picked_v2";
  const MAIN = [
    { href: "/crm/", label: "Головна", short: "Огляд", home: true },
    { href: "/crm/?view=board", match: /^\/crm\/?$/, ic: "📋", label: "Задачі", short: "Задачі" },
    { href: "/search", match: /^\/search\/?$/, ic: "🔍", label: "Пошук товарів", short: "Пошук" },
    { href: "/excel", match: /^\/excel\/?$/, ic: "📊", label: "Проєкт з Excel", short: "Excel" },
    { href: "/proposal", match: /^\/proposal\/?$/, ic: "🧾", label: "Комерційні пропозиції", short: "КП", badge: true },
  ];
  MAIN.push({href:"/projects",match:/^\/projects\/?$/, label:"Проєкти",short:"Проєкти"});
  paths.splice(5,0,"M3 6h7l2 3h9v11H3z M7 13h10 M7 16h6");
  MAIN.splice(2,0,{href:"/projects?chat",label:"Чати",short:"Чати"});
  paths.splice(2,0,"M5 18l-2 3V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H5z M7 9h10 M7 13h6");
  paths.push("M4 21V5l9-3v19 M13 9h7v12 M7 8h2 M7 12h2 M7 16h2 M2 21h20");
  const MORE = [
    { href: "/bulk", match: /^\/bulk\/?$/, ic: "⚡", label: "Масовий пошук" },
    { href: "/nomenclature", match: /^\/nomenclature\/?$/, ic: "📚", label: "Номенклатура" },
    { href: "/portals", match: /^\/portals\/?$/, ic: "🏢", label: "Кабінети постачальників", admin: true },
    { href: "/templates", match: /^\/templates\/?$/, ic: "🗂️", label: "Шаблони КП", admin: true },
    { href: "/admin", match: /^\/admin\/?$/, ic: "⚙️", label: "Прайси (адмін)", admin: true },
    { href: "/crm/manage", label: "Компанія та доступ", admin: true },
  ];
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const path = location.pathname;
  const board = new URLSearchParams(location.search).get("view") === "board";
  function current(item) {
    if(item.href.startsWith("/projects"))return /^\/projects\/?$/.test(path)&&!new URLSearchParams(location.search).has("section")&&new URLSearchParams(location.search).has("chat")===item.href.includes("?");
    if (item.home) return /^\/crm\/?$/.test(path) && !board;
    return (item.match ? item.match.test(path) : item.href === path) && (item !== MAIN[1] || board);
  }

  let pickedRaw, pickedCount=0;
  function pickCount() {
    try {
      const raw=localStorage.getItem(PICK_KEY)||"{}";
      if(raw!==pickedRaw){
        pickedCount=Object.keys(JSON.parse(raw)).length;
        pickedRaw=raw;
      }
      return pickedCount;
    }catch{return 0;}
  }
  function initials(n) {
    const p = String(n || "?").replace(/[^\p{L}\s]/gu, " ").trim().split(/\s+/);
    return ((p[0] || "?")[0] + (p[1] ? p[1][0] : "")).toUpperCase();
  }

  const trashIcon = '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M6 6l1 14h10l1-14M10 10v6m4-6v6"/></svg>';
  function trash(t) {
    return t.can_delete ? `<button class="cv-trash" type="button" data-trash="${t.id}" title="Видалити задачу" aria-label="Видалити задачу №${t.id}">${trashIcon}</button>` : "";
  }
  function changedTasks() {
    window.dispatchEvent(new Event("cvit-tasks-changed"));
    refreshBell?.();
  }
  function removeTask(t) {
    return new Promise(resolve=>{
      const dlg=document.createElement("dialog");
      dlg.className="cv-confirm-task";
      dlg.setAttribute("aria-labelledby","cv-remove-title");
      dlg.innerHTML=`<h2 id="cv-remove-title">Видалити задачу №${t.id}?</h2>
        <strong>${esc(t.title)}</strong><p>Задачу, її коментарі та історію буде видалено назавжди.</p>
        <div role="alert"></div><footer><button type="button" autofocus>Скасувати</button>
        <button type="button" data-confirm>Видалити</button></footer>`;
      const [cancel,confirm]=dlg.querySelectorAll("button");
      cancel.onclick=()=>dlg.close();
      dlg.onkeydown=e=>e.stopPropagation();
      dlg.oncancel=e=>{if(confirm.disabled)e.preventDefault()};
      dlg.onclose=()=>{dlg.remove();resolve(dlg.returnValue==="deleted")};
      confirm.onclick=async()=>{
        confirm.disabled=cancel.disabled=true;
        try {
          const r=await fetch("/crm/api/tasks/"+t.id,{method:"DELETE"});
          const data=await r.json();
          if(!r.ok || !data.ok)throw Error(data.detail || "Не вдалося видалити задачу");
          dlg.close("deleted");
          changedTasks();
          window.cvitUI?.notify("Задачу видалено","success");
        } catch(err) {
          dlg.querySelector('[role="alert"]').textContent=err.message;
          confirm.disabled=cancel.disabled=false;
        }
      };
      document.body.append(dlg);
      dlg.showModal();
    });
  }
  window.cvitTasks={trash,remove:removeTask};

  function workspace(mode,me){
    document.querySelector(".cv-work")?.remove();
    const dialog=document.createElement("dialog");
    dialog.className="cv-work";
    dialog.setAttribute("aria-labelledby","cv-work-title");
    dialog.innerHTML=`<div class="cv-head"><strong id="cv-work-title"></strong><button aria-label="Закрити">×</button></div><div class="cv-content"></div><p role="alert"></p>`;
    document.body.append(dialog);
    const find=s=>dialog.querySelector(s),body=find(".cv-content");
    const error=e=>find("[role=alert]").textContent=e.message;
    const title=t=>{find("strong").textContent=t;find("[role=alert]").textContent=""};
    find("button").onclick=()=>dialog.close();
    dialog.onclose=()=>dialog.remove();
    dialog.showModal();
    const request=async(url,data)=>{
      const r=await fetch(url,data?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)}:{});
      const result=await r.json();
      if(!r.ok)throw Error(typeof result.detail==="string"?result.detail:"Перевірте поля форми");
      return result
    };
    const money=n=>Number(n).toLocaleString("uk-UA",{maximumFractionDigits:2})+" ₴";
    const dateKey=d=>[d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");
    const item=(url,text,meta)=>`<a class="cv-item" href="${esc(url)}"><b>${esc(text)}</b><small>${esc(meta)}</small></a>`;
    const task=t=>item("/crm/?view=board#task-"+t.id,"№"+t.id+" · "+t.title,[t.assignee,t.due_date,t.status==="done"?"Виконано":""].filter(Boolean).join(" · "));
    const job=j=>item("/projects?job="+j.id,"№"+j.id+" · "+j.name,j.stage?j.stage+" · "+money(j.total):j.customer||"Проєкт");
    dialog.addEventListener("click",e=>{if(e.target.closest('a:not([target="_blank"])'))dialog.close()});
    function serviceDesk(){
      title("ШІ-помічник сервісу");
      dialog.classList.add("cv-service");
      body.innerHTML=`<form>
        ${canSeeReports(me) ? `<a href="${reports.href}" target="_blank" rel="noopener" style="color:var(--link);font-weight:600" aria-label="Сервісні звіти (нова вкладка)">Сервісні звіти ↗</a>` : ""}
        <label>Магазин або об’єкт<input name="store" maxlength="120" placeholder="Наприклад, магазин №17"></label>
        <label>Обладнання · модель або артикул<input required minlength="2" maxlength="120" name="model" placeholder="Наприклад, DS-2CD2143G2-I"></label>
        <label>Що сталося або що потрібно уточнити?<textarea rows="3" name="symptom" maxlength="600" placeholder="Зникло зображення з однієї камери. Що уточнити перед виїздом?"></textarea></label>
        <label class="service-option"><input type="checkbox" name="web">Пошук інструкцій в інтернеті за моделлю</label>
        <label class="service-option"><input type="checkbox" name="ai">Залучити ШІ для довідки й повідомлення</label>
        <small>ШІ отримає модель, опис і знайдені уривки. Не вводьте в опис паролі, адреси або контакти. Назва магазину додається лише до чернетки.</small>
        <button class="primary" type="submit">Знайти й підготувати повідомлення</button>
        <div role="status"></div>
      </form><section hidden></section>`;
      const form=find("form"), fields=form.elements, result=find("section"), status=find("[role=status]");
      form.oninput=()=>{result.hidden=true;status.textContent="";error({message:""})};
      form.onsubmit=async e=>{
        e.preventDefault();
        if(form.inert)return;
        form.inert=true;
        result.hidden=true;
        status.textContent="Шукаю інформацію…";
        try {
          const d=await request("/api/projects/service-assistant",{
            model:fields.model.value.trim(),symptom:fields.symptom.value.trim(),
            web:fields.web.checked,ai:fields.ai.checked
          });
          if(!dialog.isConnected)return;
          const store=fields.store.value.trim();
          status.textContent=d.ai?"Відповідь ШІ · звірте з документацією":"Локальний шаблон";
          result.innerHTML=`<h3>Обладнання в каталозі</h3>
            ${d.products.map(x=>item("/search?equipment="+encodeURIComponent(x.sku||x.name),x.name,x.sku)).join("")||"<small>Збігів немає. Перевірте маркування.</small>"}
            ${fields.web.checked?"<h3>Знайдені джерела</h3>"+(d.sources.map((x,i)=>`<a target="_blank" rel="noopener noreferrer" href="${esc(x.url)}">[${i+1}] ${esc(x.title)}</a>`).join("")||"Нічого не знайдено"):""}
            <p>${esc(d.note)}</p>
            <label>Чернетка для монтажника<textarea rows="5" maxlength="4000"></textarea></label>
            <button type="button" data-copy>Копіювати</button>
            ${me.rights?.chat===false?"":'<label>Отримувач<select disabled><option>Завантаження…</option></select></label><button type="button" data-open-chat disabled>Відкрити чат із чернеткою</button><small>Перевірте текст і надішліть його в чаті самостійно.</small>'}
            ${sbLink("orders")}`;
          function sbLink(key){
            const href="/projects?section="+key;
            return document.querySelector(`.cvit-sb a[href="${href}"]`)?item(href,"Перейти до закупівель","Оформити замовлення"):"";
          }
          const draft=result.querySelector("textarea");
          draft.value=(store?"Магазин: "+store+"\n":"")+d.draft;
          result.hidden=false;
          result.scrollIntoView({block:"start"});
          result.querySelector("[data-copy]").onclick=async e=>{
            try{await navigator.clipboard.writeText(draft.value);e.target.textContent="Скопійовано"}
            catch{draft.select();error(Error("Текст виділено. Скопіюйте його вручну."))}
          };
          const select=result.querySelector("select");
          if(!select)return;
          const open=result.querySelector("[data-open-chat]");
          request("/crm/api/users").then(users=>{
            const others=users.filter(u=>u.active&&u.id!==me.id);
            select.replaceChildren(new Option(others.length?"Оберіть монтажника":"Немає інших працівників",""));
            for(const u of others)select.add(new Option(u.name+" · №"+u.id,String(u.id)));
            select.disabled=!others.length;
            select.onchange=()=>open.disabled=!select.value;
          }).catch(()=>select.replaceChildren(new Option("Список працівників недоступний","")));
          open.onclick=()=>{
            if(!select.value||!draft.value.trim())return;
            try {
              const room="dm/"+select.value;
              sessionStorage.setItem("cvit-service-draft",JSON.stringify({
                uid:me.id,room,body:draft.value,expires:Date.now()+120000
              }));
              location.assign("/projects?chat="+room);
            } catch {error(Error("Скопіюйте чернетку й відкрийте чат вручну."))}
          };
        } catch(err){status.textContent="";error(err)}
        finally{form.inert=false}
      };
      if(matchMedia("(pointer:fine)").matches)fields.model.focus();
    }
    function search(){
      title("Пошук у CRM");
      dialog.classList.add("cv-search");
      body.innerHTML=`<input type="search" aria-label="Пошук у CRM" maxlength="160" autocomplete="off"
        placeholder="Назва, артикул, номер або ТТН" aria-controls="cvResults">
        <div class="cv-scopes"></div><small role="status"></small><div id="cvResults"></div>`;
      const input=find("input"),out=find("#cvResults"),scopes=find(".cv-scopes"),status=find("[role=status]");
      const manage=me.role!=="installer", customers=manage && me.rights?.customers!==false;
      const labels={all:"Усі",tasks:"Задачі",jobs:"Проєкти",...(customers?{clients:"Клієнти"}:{}),
        ...(manage?{orders:"Закупівлі й ТТН",items:"1С"}:{}),stock:"Товари"};
      let scope="all",timer,controller,active=-1;
      const enc=encodeURIComponent;
      function select(index){
        const links=out.querySelectorAll("a");
        if(!links.length)return;
        links[active]?.classList.remove("chosen");
        active=(index+links.length)%links.length;
        links[active].classList.add("chosen");
        links[active].scrollIntoView({block:"nearest"});
      }
      function run(){
        clearTimeout(timer);
        controller?.abort();
        active=-1;
        out.replaceChildren();
        const q=input.value.trim();
        for(const b of scopes.children)b.setAttribute("aria-pressed",String(b.dataset.scope===scope));
        if(!q){status.textContent="Введіть запит · ↑ ↓ вибір · Enter відкрити";return;}
        if(q.length<2 && ["items","stock"].includes(scope)){
          status.textContent="Введіть щонайменше два символи";return;
        }
        status.textContent="Шукаю…";
        controller=new AbortController();
        const {signal}=controller;
        timer=setTimeout(async()=>{
          const sources=[],groups={},failures=[];
          function source(keys,url,convert){
            if(scope!=="all"&&!keys.includes(scope))return;
            sources.push((async()=>{
              const pending=new AbortController();
              const cancel=()=>pending.abort();
              signal.addEventListener("abort",cancel,{once:true});
              const timeout=setTimeout(cancel,8000);
              try{
                const r=await fetch(url+enc(q),{signal:pending.signal,cache:"no-store"});
                if(!r.ok)throw Error();
                Object.assign(groups,convert(await r.json()));
              }catch{
                failures.push(keys.filter(k=>labels[k]&&(scope==="all"||scope===k)).map(k=>labels[k]).join(", "));
              }finally{
                clearTimeout(timeout);
                signal.removeEventListener("abort",cancel);
              }
            })());
          }
          source(["tasks","jobs","orders"],"/api/projects/workspace?q=",d=>({
            tasks:d.tasks.map(task),jobs:d.jobs.map(job),
            orders:(d.orders||[]).map(x=>item("/projects?section=orders&order="+x.id,
              "№"+x.id+" · "+x.vendor,[x.tracking&&"ТТН "+x.tracking,x.state,"Проєкт №"+x.job].filter(Boolean).join(" · ")))
          }));
          if(customers)source(["clients"],"/api/projects/client/directory?q=",d=>({
            clients:d.rows.map(x=>item("/clients?ref="+enc(x.ref_key),x.name,x.edrpou||x.code))
          }));
          if(q.length>=2){
            if(manage)source(["items"],"/api/1c/items?q=",d=>({
              items:d.results.map(x=>item("/nomenclature?item="+enc(x.ref_key),x.name,[x.code,x.sku,x.unit].filter(Boolean).join(" · ")))
            }));
            source(["stock"],"/api/projects/stock?q=",rows=>({
              stock:rows.map(x=>item("/projects?"+new URLSearchParams({catalog:q,site:x.site||"",sku:x.sku||"",product:x.name}),
                x.name,[x.site,x.sku,manage&&x.price?money(x.price):""].filter(Boolean).join(" · ")))
            }));
          }
          await Promise.all(sources);
          if(signal.aborted||!dialog.open)return;
          const order=/^[\d -]{10,}$/.test(q)?["orders","clients","tasks","jobs","items","stock"]:Object.keys(labels);
          let count=0;
          for(const k of order){
            const rows=groups[k];
            if(!labels[k]||!rows?.length||(scope!=="all"&&scope!==k))continue;
            const shown=scope==="all"?rows.slice(0,4):rows;
            count+=shown.length;
            const h=document.createElement("h3");
            h.textContent=labels[k];
            out.append(h);
            out.insertAdjacentHTML("beforeend",shown.join(""));
            if(rows.length>shown.length){
              const more=document.createElement("button");
              more.textContent="Більше · "+labels[k];
              more.onclick=()=>change(k);
              out.append(more);
            }
          }
          status.textContent=(count?"Показано · "+count:failures.length?"":"Збігів немає")+
            (failures.length?" Не вдалося перевірити — "+failures.join(", "):"");
          out.scrollTop=0;
          if(count){active=0;out.querySelector("a").classList.add("chosen");}
        },220);
      }
      function change(k){scope=k;input.focus();run();}
      for(const [key,label] of Object.entries(labels)){
        const b=document.createElement("button");
        b.textContent=label;
        b.dataset.scope=key;
        b.onclick=()=>change(key);
        scopes.append(b);
      }
      dialog.addEventListener("close",()=>{clearTimeout(timer);controller?.abort()});
      input.oninput=run;
      input.onkeydown=e=>{
        if(e.isComposing)return;
        if(e.key==="Escape"){e.preventDefault();dialog.close();return;}
        if(e.key==="ArrowDown"||e.key==="ArrowUp"){
          e.preventDefault();select(active+(e.key==="ArrowDown"?1:-1));
        }else if(e.key==="Enter"){e.preventDefault();out.querySelector(".chosen")?.click();}
      };
      input.focus();
      run();
    }
    function activity(){
      title("Центр активності");
      dialog.classList.add("cv-activity");
      body.innerHTML=`<form class="activity-filters">
        <label>Працівник<select name="actor"><option value="">Усі працівники</option></select></label>
        <label>Проєкт<select name="job"><option value="">Усі проєкти</option></select></label>
        <label>Від<input type="date" name="start"></label>
        <label>До<input type="date" name="end"></label>
        <button type="submit" class="primary">Показати</button>
        <button type="reset">Скинути</button></form>
        <small role="status"></small><div class="activity-list"></div>
        <button type="button" data-older hidden>Показати давніші</button>`;
      const form=find("form"),list=find(".activity-list"),more=find("[data-older]"),status=find("[role=status]");
      let version=0,cursor=null;
      function options(name,rows){
        const select=form.elements[name],value=select.value;
        select.length=1;
        for(const x of rows)select.add(new Option((x.name||"Без назви")+" · №"+x.id,x.id));
        select.value=value;
        if(select.selectedIndex<0)select.selectedIndex=0;
      }
      function render(row){
        const node=document.createElement("article");
        const stamp=row.stamp.slice(0,16).replace(/^(\d+)-(\d+)-(\d+)/,"$3.$2.$1");
        const project=row.job?"№"+row.job+" · "+(row.project||"Проєкт"):"";
        node.innerHTML=`<header><strong>${esc(row.person||"№"+row.actor)}</strong><time>${esc(stamp)}</time></header>
          <p>${esc(row.action)}</p><div class="activity-links">
          ${row.job&&!row.archived?'<a href="/projects?job='+row.job+'">'+esc(project)+'</a>':esc(project)}
          ${row.order&&!row.archived?'<a href="/projects?section=orders&order='+row.order+'">Закупівля №'+row.order+'</a>':""}
          </div>`;
        if(row.rev){
          const details=document.createElement("details");
          details.innerHTML="<summary>"+(row.rev===1?"Початкові значення":"Що змінилося")+"</summary><div></div>";
          const output=details.lastElementChild;
          let pending=false,loaded=false;
          details.ontoggle=async()=>{
            if(!details.open||loaded||pending)return;
            pending=true;
            output.textContent="Завантажую…";
            try{
              const rows=await request("/api/projects/activity/"+row.id);
              if(!details.isConnected)return;
              const fragment=document.createDocumentFragment();
              let previous;
              for(const change of rows){
                if(change.group!==previous){
                  const heading=document.createElement("h4");
                  heading.textContent=previous=change.group;
                  fragment.append(heading);
                }
                const line=document.createElement("div");
                line.className="activity-change";
                line.innerHTML=`<span>${esc(change.label)}</span><span>${esc(change.old||"—")}</span>
                  <span>→</span><b>${esc(change.new||"—")}</b>`;
                fragment.append(line);
              }
              output.replaceChildren(rows.length?fragment:"Немає змін у відстежуваних полях.");
              loaded=true;
            }catch{output.textContent="Не вдалося завантажити. Закрийте й відкрийте деталі ще раз.";}
            finally{pending=false;}
          };
          node.append(details);
        }
        list.append(node);
      }
      async function loadPage(append=false){
        const seq=++version,params=new URLSearchParams();
        for(const [k,v] of new FormData(form))if(v)params.set(k,v);
        if(append)params.set("before",cursor);
        else{list.replaceChildren();list.scrollTop=0;cursor=null;}
        more.hidden=true;
        status.textContent="Завантажую…";
        try{
          const page=await request("/api/projects/activity?"+params);
          if(seq!==version||!dialog.open)return;
          if(!append){options("actor",page.people);options("job",page.jobs);}
          page.events.forEach(render);
          cursor=page.before;
          status.textContent=list.childElementCount?"Показано подій · "+list.childElementCount:"За цими умовами подій немає.";
          more.hidden=!cursor;
        }catch(err){
          if(seq!==version)return;
          status.textContent=err.message;
          more.hidden=!cursor;
        }
      }
      form.onsubmit=e=>{e.preventDefault();loadPage()};
      form.onreset=()=>setTimeout(()=>loadPage(),0);
      form.oninput=()=>{version++;more.hidden=true;status.textContent="Натисніть «Показати», щоб застосувати фільтри."};
      more.onclick=()=>loadPage(true);
      loadPage();
    }
    async function calendar(){
      dialog.classList.add("cv-calendar");
      title("Календар");
      body.textContent="Завантаження подій…";
      const {tasks,jobs}=await request("/api/projects/workspace");
      if(!dialog.open)return;
      let selected=new Date();
      const today=dateKey(selected), events=new Map();
      const categories={task:"Задачі",meeting:"Зустрічі",install:"Монтаж",quote:"Строк КП",done:"Виконано"};
      function add(day,event){
        if(!events.has(day))events.set(day,[]);
        events.get(day).push(event);
      }
      function addTask(t){
        const parts=/^(?:(\d\d:\d\d) )?(Зустріч|Монтаж|Задача) · (.+)$/u.exec(t.title);
        const kind=t.status==="done"?"done":({"Зустріч":"meeting","Монтаж":"install"})[parts?.[2]] || "task";
        add(t.due_date,{kind,t,time:parts?.[1],name:parts?.[3]||t.title,
          href:"/crm/?view=board#task-"+t.id,meta:[t.assignee,t.status==="in_progress"?"У роботі":"",t.priority==="high"?"Терміново":""].filter(Boolean).join(" · ")});
      }
      tasks.forEach(addTask);
      jobs.forEach(j=>add(j.expires,{kind:"quote",name:j.name,meta:j.customer,href:"/projects?job="+j.id}));
      body.innerHTML=`<section class="cal-month">
          <div class="cal-nav"><button data-month="-1" aria-label="Попередній місяць">‹</button><strong></strong>
          <button data-month="1" aria-label="Наступний місяць">›</button><button data-today>Сьогодні</button></div>
          <div id="cv-month-days" class="cv-days"></div>
          <div class="cal-key">${Object.entries(categories).map(([k,label])=>`<span><i class="cal-dot ${k}"></i>${label}</span>`).join("")}</div>
        </section>
        <section class="cal-agenda"><div class="cal-summary" aria-live="polite"></div>
          <div class="cal-events"></div>
          ${me.license?.readonly||me.rights?.task_create===false?"":`<form class="cal-add">
            <label>Тип<select name="type"><option>Зустріч</option><option>Монтаж</option><option>Задача</option></select></label>
            <label>Час<input type="time" name="time"></label>
            <input aria-label="Назва події" required maxlength="250" name="title" placeholder="Що запланувати для себе?">
            <button class="primary">＋ Додати в календар</button></form>`}
        </section>`;
      const grid=find(".cv-days"),list=find(".cal-events"),form=find(".cal-add");
      const dateLabel=d=>d.toLocaleDateString("uk-UA",{day:"numeric",month:"long",year:"numeric"});
      function draw(d){
        selected=d;
        const y=d.getFullYear(),m=d.getMonth(),key=dateKey(d);
        const start=(new Date(y,m,1).getDay()+6)%7;
        find(".cal-nav strong").textContent=d.toLocaleDateString("uk-UA",{month:"long",year:"numeric"}).replace(/\s*р\.$/,"");
        const cells=Array.from({length:42},(_,i)=>{
          const day=new Date(y,m,i-start+1),k=dateKey(day),items=events.get(k)||[];
          const dots=[...new Set(items.map(e=>e.kind))].slice(0,3);
          return `<button type="button" data-day="${k}" aria-label="${dateLabel(day)}, подій — ${items.length}"
            aria-pressed="${k===key}" ${k===today?'aria-current="date"':""} class="${day.getMonth()===m?"":"other"}">
            ${day.getDate()}<span>${dots.map(kind=>`<i class="cal-dot ${kind}"></i>`).join("")}</span></button>`;
        });
        grid.innerHTML="Пн Вт Ср Чт Пт Сб Нд".split(" ").map(x=>`<small>${x}</small>`).join("")+cells.join("");
        const items=events.get(key)||[];
        items.sort((a,b)=>(a.time||"99").localeCompare(b.time||"99"));
        find(".cal-summary").innerHTML=`<small>${d.toLocaleDateString("uk-UA",{weekday:"long"})} · Подій ${items.length}</small>
          <h3>${d.toLocaleDateString("uk-UA",{day:"numeric",month:"long"})}</h3>`;
        list.innerHTML=items.map(e=>`<div class="cal-event">
          <a href="${e.href}"><small><i class="cal-dot ${e.kind}"></i>${e.time||""} ${e.kind==="quote"?"Строк КП":e.kind==="done"?"Виконано":({meeting:"Зустріч",install:"Монтаж",task:"Задача"})[e.kind]}</small>
          <strong>${esc(e.name)}</strong>${e.meta?`<small>${esc(e.meta)}</small>`:""}</a>
          ${e.t?trash(e.t):""}</div>`).join("") || '<p class="cal-empty">На цей день нічого не заплановано</p>';
        list.scrollTop=0;
      }
      body.onclick=async e=>{
        const button=e.target.closest("button");
        if(!button)return;
        const t=button.dataset;
        if(t.day){
          draw(new Date(t.day+"T12:00"));
          grid.querySelector('[aria-pressed="true"]').focus({preventScroll:true});
        }
        if(t.month)draw(new Date(selected.getFullYear(),selected.getMonth()+Number(t.month),1));
        if(t.today!==undefined)draw(new Date());
        if(t.trash){
          const day=events.get(dateKey(selected));
          const index=day.findIndex(x=>x.t?.id===Number(t.trash));
          if(index>=0 && await removeTask(day[index].t)){
            day.splice(index,1);
            draw(selected);
          }
        }
      };
      if(form)form.onsubmit=async e=>{
        e.preventDefault();
        const btn=form.querySelector("button"),f=Object.fromEntries(new FormData(form));
        if(btn.disabled||!f.title.trim())return;
        btn.disabled=true;
        body.inert=true;
        find('[role="alert"]').textContent="";
        try {
          const t=await request("/crm/api/tasks",{title:[f.time,f.type,"·",f.title.trim()].filter(Boolean).join(" "),due_date:dateKey(selected),assignee_id:me.id});
          changedTasks();
          addTask({...t,assignee:me.name});
          form.reset();
          draw(selected);
          list.querySelector(`a[href$="#task-${t.id}"]`)?.scrollIntoView({block:"nearest"});
        }catch(err){error(err)}
        finally{btn.disabled=false;body.inert=false}
      };
      draw(selected);
    }
    async function help(){
      title("Центр допомоги");
      dialog.classList.add("cv-help");
      dialog.addEventListener("keydown", e => {
        // Escape must close help without also closing the underlying editor.
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          dialog.close();
        }
      });
      body.textContent = "Завантаження інструкцій…";
      const {topics, readonly} = await request("/crm/api/help");
      if (!dialog.open) return;
      const query = new URLSearchParams(location.search);
      const currentPage = path === "/projects" ?
        query.has("chat") ? "/projects?chat" :
        query.has("section") ? "/projects?section=" + query.get("section") : path :
        path === "/crm/manage" ? path + location.hash :
        board ? "/crm/?view=board" : path;
      const groupNames = ["Усі", ...new Set(topics.map(t=>t.group))];
      const normalize = text => text.toLocaleLowerCase("uk-UA")
        .replaceAll("1c","1с").replaceAll("проект","проєкт").replaceAll("ttn","ттн")
        .replace(/['’‘ʼ`]/g,"").replace(/[^\p{L}\p{N}]+/gu," ").trim();
      const rows = topics.map(t=>({...t, here:t.href===currentPage,
        text:normalize([t.title,t.group,t.keywords,...t.steps].join(" "))}));
      rows.sort((a,b)=>Number(b.here)-Number(a.here));
      body.innerHTML = `
        <input type="search" placeholder="Знайти інструкцію…" aria-label="Пошук у довідці" maxlength="100" autocomplete="off">
        <div class="help-filters" role="group" aria-label="Категорії">
          ${groupNames.map((g,i)=>`<button type="button" aria-pressed="${!i}">${esc(g)}</button>`).join("")}
        </div>
        <small role="status"></small>
        <div class="help-topics"></div>`;
      const input = find("input"), list = find(".help-topics"), status = find("[role=status]");
      const buttons = [...find(".help-filters").children];
      let filter = 0;
      function renderTopics(){
        const words = normalize(input.value).split(" ").filter(Boolean);
        const found = rows.filter(t=>(!filter || t.group===groupNames[filter]) &&
          words.every(w=>t.text.includes(w)));
        status.textContent = (readonly ? "Режим перегляду · " : "") + "Знайдено інструкцій · " + found.length;
        list.innerHTML = found.map((t,i)=>`
          <details ${!i && (words.length || filter || t.here || readonly) ? "open" : ""}>
            <summary><small>${esc(t.group)}${t.here ? " · На цій сторінці" : ""}</small>${esc(t.title)}</summary>
            <ol>${t.steps.map(s=>"<li>"+esc(s)+"</li>").join("")}</ol>
            ${t.here ? '<button type="button" data-return>Повернутися до роботи</button>' :
              `<a href="${esc(t.href)}" target="_blank" rel="noopener">Відкрити розділ у новій вкладці ↗</a>`}
          </details>`).join("") ||
          '<p>Немає збігів. Скоротіть запит або перевірте іншу категорію.</p><button type="button" data-reset>Скинути пошук</button>';
        list.scrollTop=0;
      }
      function select(i){
        filter=i;
        buttons.forEach((b,j)=>b.setAttribute("aria-pressed", String(i===j)));
        renderTopics();
      }
      buttons.forEach((b,i)=>b.onclick=()=>select(i));
      list.onclick=e=>{
        if(e.target.closest("[data-return]"))dialog.close();
        if(e.target.closest("[data-reset]")){input.value="";select(0);input.focus()}
      };
      input.oninput=renderTopics;
      renderTopics();
      if (matchMedia("(pointer:fine)").matches) input.focus();
    }

    if(mode==="service")serviceDesk();
    else if(mode==="help")help().catch(()=>{body.textContent="Не вдалося відкрити довідку. Перевірте з’єднання та повторіть спробу."});
    else if(mode==="activity")activity();
    else if(mode==="calendar")calendar().catch(error);
    else search();
  }

  let loadingMenu=false, helpRequested=false;
  document.addEventListener('keydown',e=>{
    if(e.key==="Escape")helpRequested=false;
    if(e.key==="F1" && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey && !e.defaultPrevented){
      const help=document.querySelector('[data-cvwork="help"]');
      if((help || loadingMenu) && !document.querySelector(".cv-work[open]")){
        e.preventDefault();
        if(loadingMenu)helpRequested=true;
        else help.click();
      }
    }
    if((e.ctrlKey||e.metaKey)&&e.code==="KeyK"&&!e.altKey&&!e.shiftKey){
      const button=document.querySelector('[data-cvwork="search"]');
      if(button&&!document.querySelector("dialog[open],#modalRoot .overlay")){e.preventDefault();button.click()}
    }
  });
  const defaults = {
    admin_menu:"admin", accent:"indigo", compact:false, order:[], favorites:[],
    greeting:true, metrics:true, tasks:true, actions:true,
    widgets:["greeting","metrics","tasks","actions"],widths:{},task_rows:6,
  };
  function appearance(p,account) {
    window.dispatchEvent(new CustomEvent("cvit:layout",{detail:account?{account,prefs:{...p}}:null}));
    const body = document.body;
    body.dataset.accent = p.accent;
    body.classList.toggle("cv-dense", p.compact);
    for (const key of ["greeting","tasks","actions"])
      body.classList.toggle("cv-hide-"+key, !p[key]);
  }

  // Layouts only rank entries built by render() after access and licence checks.
  const home="/crm/", boardLink="/crm/?view=board", chat="/projects?chat",
        jobs="/projects", catalog="/search", orders="/projects?section=orders",
        stock="/projects?section=warehouse", finance="/projects?section=finance",
        insights="/projects?section=dashboard", director="/projects?section=director";
  const menus = {
    admin: ["Керівник", [home,boardLink,jobs,director,reports.href,insights,finance,"/crm/manage",chat],
      [home,boardLink,jobs,catalog,insights]],
    projects: ["Проджект-менеджер", [home,jobs,orders,boardLink,"/proposal",catalog,"/clients",chat,"activity"],
      [home,jobs,orders,boardLink,catalog]],
    service: ["Сервіс-менеджер", [home,reports.href,"service",boardLink,"/clients",chat,catalog,orders,"calendar"],
      [home,"service",reports.href,boardLink,chat]],
    purchasing: ["Закупівельник", [home,orders,catalog,stock,"/bulk",boardLink,jobs,chat],
      [home,orders,catalog,stock,boardLink]],
    estimator: ["Кошторисник", [home,jobs,"/proposal","/excel",catalog,"/bulk",boardLink,chat],
      [home,jobs,"/proposal",catalog,"/excel"]],
    accounting: ["Бухгалтер", [home,finance,"/clients",reports.href,orders,jobs,"/proposal",boardLink,chat],
      [home,finance,"/clients",orders,jobs,boardLink]],
    installer: ["Монтажник", [home,boardLink,jobs,"calendar",stock,chat],
      [home,boardLink,jobs,stock,chat]],
  };
  function menuFor(me) {
    if(me.role==="admin")return me.workspace?.admin_menu==="accounting" ? menus.accounting : menus.admin;
    if(me.role==="installer")return menus.installer;
    return Object.hasOwn(menus,me.menu) && me.menu!=="admin" ? menus[me.menu] : menus.projects;
  }

  function personalize(sb, me) {
    const nav = sb.querySelector(".sb-nav");
    const search = nav.querySelector('[data-cvwork="search"]');
    const nodes = new Map([...nav.children].filter(el=>el!==search && el.matches(".sb-item"))
      .map(el=>[el.getAttribute("href") || el.dataset.cvwork, el]));
    const [position,primary] = menuFor(me);
    const label = key => nodes.get(key).getAttribute("aria-label");
    const sorted = p => [...new Set([...p.order,...primary,...nodes.keys()])].filter(k=>nodes.has(k));
    function arrange(p) {
      appearance(p,me.id);
      const out = [search];
      const keys = sorted(p);
      function group(name,items,fold=false) {
        if(!items.length)return;
        const links=items.map(key=>nodes.get(key));
        if(!fold) {
          const title=document.createElement("div");
          title.className="sb-sec";
          title.textContent=name;
          out.push(title,...links);
          return;
        }
        const details=document.createElement("details");
        details.className="sb-extra";
        details.open=links.some(el=>el.classList.contains("active"));
        const summary=document.createElement("summary");
        summary.title=name;
        summary.setAttribute("aria-label",name);
        summary.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z"/></svg><span></span>';
        summary.querySelector("span").textContent=name;
        details.append(summary,...links);
        out.push(details);
      }
      group("Обране",keys.filter(k=>p.favorites.includes(k)));
      const rest=keys.filter(k=>!p.favorites.includes(k));
      if(p.order.length) {
        group("Мої розділи",rest);
      } else {
        group(position,rest.filter(k=>primary.includes(k)));
        const other=rest.filter(k=>!primary.includes(k));
        const tools=["calendar","activity","help"];
        group("Інші розділи",other.filter(k=>!tools.includes(k)),true);
        group("Інструменти",other.filter(k=>tools.includes(k)));
      }
      nav.replaceChildren(...out);
    }
    let saved = {...defaults,...me.workspace};
    arrange(saved);
    sb.querySelector(".sb-preferences").onclick = () => {
      if (document.querySelector(".cv-settings")) return;
      sb.classList.remove("open");
      const dlg = document.createElement("dialog");
      dlg.className = "cv-settings";
      dlg.setAttribute("aria-labelledby","cv-personal-title");
      dlg.innerHTML = `
        <form>
          <div class="cv-settings-head">
            <h2 id="cv-personal-title">Мій простір</h2>
            <button type="button" data-close aria-label="Закрити">×</button>
          </div>
          <div class="cv-options">
            <fieldset><legend>Колір акценту</legend><div class="cv-colors"></div></fieldset>
            <label class="cv-check"><input type="checkbox" name="compact">Компактний режим</label>
            <fieldset class="cv-layout"><legend>Віджети головної сторінки</legend>
              <p>Перетягуйте за ⠿ або натискайте стрілки. Схема показує вигляд на комп’ютері. На телефоні віджети йдуть в одну колонку.</p>
              <div class="cv-layout-preview" aria-hidden="true"></div>
              <div class="cv-widgets"></div>
              <label class="cv-task-count">Задач за один раз
                <select name="task_rows"><option>3</option><option>6</option><option>10</option><option>15</option></select>
              </label>
              <p>Показники фільтрують «Мої задачі» й доступні разом із ними.</p>
              <button type="button" data-reset-layout>Відновити віджети</button>
            </fieldset>
            <fieldset><legend>Бічне меню</legend>
              ${me.role==="admin"?'<label>Моє меню<select name="admin_menu"><option value="admin">Керівник</option><option value="accounting">Бухгалтер</option></select></label>':""}
              <p>Меню «${position}». Зірочка закріплює розділ угорі. Зміна порядку стрілками розгортає весь список. «Стандартні» повертає налаштування за посадою.</p>
              <div class="cv-sort"></div>
            </fieldset>
          </div>
          <p role="alert"></p>
          <div class="cv-settings-foot">
            <button type="button" data-defaults>Стандартні</button>
            <button type="button" data-close>Скасувати</button>
            <button class="primary" type="submit">Зберегти</button>
          </div>
        </form>`;
      document.body.append(dlg);
      const form = dlg.querySelector("form");
      const error = dlg.querySelector('[role="alert"]');
      const list = dlg.querySelector(".cv-sort");
      let draft = {...saved}, busy = false;
      function drawMenu() {
        list.replaceChildren();
        const keys = sorted(draft);
        for (const pinned of [true,false]) {
          const group = keys.filter(k=>draft.favorites.includes(k)===pinned);
          if (!group.length) continue;
          const heading = document.createElement("small");
          heading.textContent = pinned ? "Обране" : "Розділи";
          list.append(heading);
          group.forEach((key,i)=>{
            const row = document.createElement("div");
            const name = document.createElement("span");
            name.textContent = label(key);
            row.append(name);
            const add = (symbol,description,disabled,change) => {
              const b = document.createElement("button");
              b.type = "button";
              b.title = description+" · "+label(key);
              b.setAttribute("aria-label",b.title);
              b.textContent = symbol;
              b.disabled = disabled;
              if(symbol==="★") b.setAttribute("aria-pressed",String(pinned));
              b.onclick = () => {
                if (busy) return;
                change();
                const index = [...row.children].indexOf(b);
                drawMenu();
                const next = list.querySelectorAll("div");
                const target = [...next].find(r=>r.firstChild.textContent===name.textContent);
                const control = target.children[index];
                (control.disabled ? target.children[1] : control).focus();
              };
              row.append(b);
            };
            add("★",pinned?"Вилучити з обраного":"Додати до обраного",false,()=>{
              draft.favorites = pinned ? draft.favorites.filter(k=>k!==key) : [...draft.favorites,key];
            });
            for (const step of [-1,1]) {
              const other = group[i+step];
              add(step===1?"↓":"↑",step===1?"Нижче":"Вище",!other,()=>{
                const a = keys.indexOf(key), b = keys.indexOf(other);
                [keys[a],keys[b]] = [keys[b],keys[a]];
                draft.order = keys;
              });
            }
            list.append(row);
          });
        }
      }
      for (const [id,text] of Object.entries({indigo:"Індиго",blue:"Синій",teal:"М’ята",berry:"Ягідний"})) {
        const option = document.createElement("label");
        option.dataset.accent = id;
        option.innerHTML = '<input type="radio" name="accent"><i></i>';
        option.querySelector("input").value = id;
        option.append(text);
        form.querySelector(".cv-colors").append(option);
      }
      const container=form.querySelector(".cv-widgets");
      const preview=form.querySelector(".cv-layout-preview");
      const labels={greeting:"Привітання",metrics:"Показники",tasks:"Мої задачі",actions:"Швидкі дії"};
      let moving="";
      function showLayout(){
        const enabled=k=>draft[k] && (k!=="metrics" || draft.tasks);
        const visible=draft.widgets.filter(enabled);
        const paired=Math.abs(visible.indexOf("tasks")-visible.indexOf("actions"))===1 && draft.tasks && draft.actions;
        preview.replaceChildren();
        for(const key of draft.widgets){
          const row=container.querySelector('[data-block="'+key+'"]');
          const disabled=key==="metrics" && !draft.tasks;
          row.classList.toggle("inactive",!enabled(key));
          row.querySelector("input").disabled=disabled;
          row.querySelector("select").disabled=!enabled(key);
          if(!enabled(key))continue;
          const block=document.createElement("span");
          let auto=6;
          if(paired && (key==="tasks"||key==="actions")){
            const other=draft.widths[key==="tasks"?"actions":"tasks"];
            auto=other ? (other===6?6:6-other) : (key==="tasks"?4:2);
          }
          block.style.gridColumn="span "+(draft.widths[key]||auto);
          block.textContent=labels[key];
          preview.append(block);
        }
        form.elements.task_rows.disabled=!draft.tasks;
      }
      function moveWidget(key,to){
        if(busy||!key)return;
        const next=[...draft.widgets];
        next.splice(next.indexOf(key),1);
        next.splice(to,0,key);
        draft.widgets=next;
        drawWidgets();
        container.querySelector('[data-block="'+key+'"] input').focus();
        appearance(draft,me.id);
      }
      function drawWidgets(){
        container.replaceChildren();
        draft.widgets.forEach((key,i)=>{
          const row=document.createElement("div");
          row.dataset.block=key;
          row.innerHTML=`<span draggable="true" title="Перетягніть віджет" aria-hidden="true">⠿</span>
            <label class="cv-check"><input type="checkbox" name="${key}">${labels[key]}</label>
            <select aria-label="Ширина · ${labels[key]}">
              <option value="">Авто</option><option value="2">Третина</option>
              <option value="3">Половина</option><option value="4">Дві третини</option>
              <option value="6">Повна</option>
            </select>`;
          row.querySelector("input").checked=draft[key];
          const size=row.querySelector("select");
          size.value=draft.widths[key]||"";
          size.onchange=()=>{
            const widths={...draft.widths};
            if(size.value)widths[key]=Number(size.value);
            else delete widths[key];
            draft.widths=widths;
          };
          for(const step of [-1,1]){
            const b=document.createElement("button");
            b.type="button";
            b.disabled=!draft.widgets[i+step];
            b.textContent=step<0?"↑":"↓";
            b.setAttribute("aria-label",(step<0?"Вище":"Нижче")+" · віджет "+labels[key]);
            b.onclick=()=>moveWidget(key,i+step);
            row.append(b);
          }
          row.ondragstart=e=>{
            moving=key;
            e.dataTransfer.effectAllowed="move";
            e.dataTransfer.setData("text/plain",key);
          };
          row.ondragover=e=>{
            if(!moving||key===moving)return;
            e.preventDefault();
            row.classList.add("drop");
          };
          row.ondragleave=e=>{if(!row.contains(e.relatedTarget))row.classList.remove("drop")};
          row.ondragend=()=>{
            moving="";
            container.querySelectorAll(".drop").forEach(el=>el.classList.remove("drop"));
          };
          row.ondrop=e=>{
            e.preventDefault();
            moveWidget(moving,i);
            moving="";
          };
          container.append(row);
        });
        showLayout();
      }
      const checks = ["compact","greeting","metrics","tasks","actions"];
      function reset() {
        if(form.elements.admin_menu)form.elements.admin_menu.value=draft.admin_menu;
        form.elements.accent.value = draft.accent;
        form.elements.task_rows.value = draft.task_rows;
        drawWidgets();
        for (const k of checks) form.elements.namedItem(k).checked = draft[k];
        error.textContent = "";
        appearance(draft,me.id);
        drawMenu();
      }
      reset();
      form.onchange = () => {
        if(form.elements.admin_menu)draft.admin_menu=form.elements.admin_menu.value;
        draft.accent = form.elements.accent.value;
        draft.task_rows = Number(form.elements.task_rows.value);
        for (const k of checks) draft[k] = form.elements.namedItem(k).checked;
        showLayout();
        if (!draft.tasks && !draft.actions) {
          error.textContent = "Залиште задачі або швидкі дії.";
          return;
        }
        error.textContent = "";
        appearance(draft,me.id);
      };
      form.querySelector("[data-reset-layout]").onclick = () => {
        for(const key of [...defaults.widgets,"widgets","widths","task_rows"])draft[key]=defaults[key];
        reset();
      };
      form.querySelector("[data-defaults]").onclick = () => {draft={...defaults};reset()};
      form.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>dlg.close());
      dlg.oncancel = e=>{if(busy)e.preventDefault()};
      dlg.onclose = () => {
        if (sb.isConnected) appearance(saved,me.id);
        dlg.remove();
      };
      form.onsubmit = async e=>{
        e.preventDefault();
        if (busy || (!draft.tasks && !draft.actions)) return;
        busy = true;
        form.inert = true;
        error.textContent = "Зберігаємо…";
        try {
          const r = await fetch("/crm/api/me/workspace?account="+me.id,{
            method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(draft),
          });
          if (!r.ok) throw Error(r.status===409 || r.status===401
            ? "Оновіть сторінку й перевірте обліковий запис." : "Не вдалося зберегти. Повторіть спробу.");
          const result = await r.json();
          if (!sb.isConnected) return;
          if(me.role==="admin" && result.admin_menu!==saved.admin_menu){
            dlg.close();
            render({...me,workspace:result});
            company.then(brand);
            return;
          }
          saved = result;
          arrange(saved);
          nav.scrollTop = 0;
          dlg.close();
          window.cvitUI?.notify("Робочий простір збережено","success");
        } catch (err) {
          error.textContent = err.message;
        } finally {
          form.inert = false;
          busy = false;
        }
      };
      dlg.showModal();
    };
  }

  let refreshBell, audio, soundOn=false, lastChat;
  function chatTotal(account) {
    if (lastChat && lastChat.account===account && performance.now()-lastChat.time<30000)
      return lastChat.count;
  }
  function unlockBell() {
    if (soundOn && audio?.state !== "running") enableAudio();
  }
  document.addEventListener("pointerdown",unlockBell);
  document.addEventListener("keydown",unlockBell);
  function enableAudio() {
    try {
      audio ||= new AudioContext();
      audio.resume().catch(()=>{});
    } catch {}
  }
  function chime() {
    if (audio?.state !== "running" || document.hidden) return;
    const at = audio.currentTime, oscillator = audio.createOscillator(), gain = audio.createGain();
    oscillator.frequency.value = 740;
    gain.gain.setValueAtTime(.001,at);
    gain.gain.exponentialRampToValueAtTime(.08,at+.025);
    gain.gain.exponentialRampToValueAtTime(.001,at+.32);
    oscillator.connect(gain).connect(audio.destination);
    oscillator.start(at);
    oscillator.stop(at+.33);
  }
  function connectBell(sb, tb, me) {
    const button = sb.querySelector(".cv-bell");
    const more = tb.querySelector("[data-more]");
    const url = "/api/projects/notifications";
    const labels = {tasks:"Задачі",chats:"Чати",projects:"Проєкти",prices:"Ціни й наявність",other:"Інші події"};
    let data, dialog, list, settings, feedback, version=0, saving=false, onlyNew=false;
    function renderFeed() {
      if (!dialog?.open || !data || !settings.hidden) return;
      const all = dialog.querySelector("[data-read]");
      all.disabled = !data.unread || saving;
      dialog.querySelector("[data-count]").textContent = data.unread ? "Нових · "+data.unread : "Усе прочитано";
      const fragment = document.createDocumentFragment();
      for (const item of data.items) {
        if (onlyNew && item.seen) continue;
        const row = document.createElement(item.href?"a":"div");
        if (item.href) row.href = item.href;
        row.className = "bell-event" + (item.seen?"":" is-new");
        const kind = document.createElement("strong"), stamp = document.createElement("time"), msg = document.createElement("span");
        kind.textContent = labels[item.category];
        stamp.textContent = item.stamp.slice(0,16).replace(/^(\d+)-(\d+)-(\d+)/,"$3.$2.$1");
        msg.textContent = item.msg;
        row.append(kind, stamp, msg);
        fragment.append(row);
      }
      if (!fragment.childElementCount) fragment.append(onlyNew?"Нових подій немає":"Тут з’являться ваші сповіщення");
      if (data.items.length === 60) fragment.append("Показано до 60 подій. Нові події йдуть першими.");
      list.replaceChildren(fragment);
    }
    function drawBadge(n) {
      for (const el of [button,more]) {
        let tag=el.querySelector("[data-bell-count]");
        if (!n) { tag?.remove(); continue; }
        if (!tag) {
          tag=document.createElement("span");
          tag.className="sb-badge";
          tag.dataset.bellCount="";
          el.append(tag);
        }
        tag.textContent=n>99?"99+":n;
      }
      button.setAttribute("aria-label","Сповіщення"+(n?" · нових "+n:""));
    }
    async function refresh() {
      if (!sb.isConnected || document.hidden || saving) return;
      const seq=++version;
      try {
        const response=await fetch(url,{cache:"no-store"});
        if (version!==seq || !sb.isConnected) return;
        if ([401,403].includes(response.status)) {dialog?.close();hide();return;}
        if (!response.ok) throw Error();
        const next=await response.json();
        if (version!==seq || !sb.isConnected) return;
        if(document.querySelector(".cv-connection"))reachable();
        if (next.account!==me.id) {dialog?.close();hide();return;}
        const changed = !data || JSON.stringify(data)!==JSON.stringify(next);
        if (data && next.options.sound && next.unread &&
            (next.upto>data.upto || next.chat>data.chat)) chime();
        data=next;
        soundOn=data.options.sound;
        drawBadge(data.unread);
        lastChat={account:me.id,count:data.messages,time:performance.now()};
        showUnread(data.messages);
        window.dispatchEvent(new Event("cvit:chat-total"));
        if (dialog?.open) {
          if (feedback.dataset.offline) {feedback.textContent=""; delete feedback.dataset.offline;}
          if (changed || !list.childNodes.length) renderFeed();
        }
      } catch (e) {
        if (seq!==version || !sb.isConnected) return;
        if(e instanceof TypeError && !probe&&!document.querySelector(".cv-connection"))checkConnection();
        if (dialog?.open) {
          feedback.dataset.offline="true";
          feedback.textContent="Не вдалося оновити сповіщення. Спробуйте ще раз.";
        }
      }
    }
    let running=false,queued=false;
    refreshBell=async()=>{
      if(running){queued=true;return;}
      running=true;
      try{
        do {
          queued=false;
          await refresh();
        } while(queued && sb.isConnected);
      }finally{running=false;}
    };
    async function write(verb,body) {
      if (saving || !sb.isConnected) return;
      saving=true;
      version++;
      dialog.querySelector("form").inert=true;
      feedback.textContent="";
      try {
        const r=await fetch(url+(verb==="POST"?"/seen":"")+"?account="+me.id,{
          method:verb,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
        });
        if (!r.ok) throw Error();
        if (verb==="PUT") {
          data.options=body;
          data=null;
          list.replaceChildren();
          dialog.querySelector("[data-read]").disabled=true;
          toggle(false);
        }
        if (verb==="POST") window.dispatchEvent(new Event("cvit:alerts-seen"));
      } catch {
        feedback.textContent="Не вдалося зберегти. Перевірте з’єднання та повторіть спробу.";
        return;
      } finally {
        saving=false;
        dialog.querySelector("form").inert=false;
      }
      await refresh();
    }
    function toggle(edit) {
      if (edit && !data) return;
      const b=dialog.querySelector("[data-options]");
      settings.hidden=!edit;
      list.hidden=edit;
      dialog.querySelector(".bell-tools").hidden=edit;
      b.textContent=edit?"До подій":"Налаштувати";
      if (!edit) {renderFeed();return;}
      settings.replaceChildren();
      for (const [key,text] of Object.entries({...labels,sound:"Звук нових подій"})) {
        if (key==="chats" && me.rights?.chat===false) continue;
        if (["prices","other"].includes(key) && me.role==="installer") continue;
        const label=document.createElement("label"), input=document.createElement("input");
        input.type="checkbox";
        input.name=key;
        input.checked=data.options[key];
        if (key==="sound") input.onchange=()=>{
          if(input.checked){enableAudio();setTimeout(chime,120);}
        };
        label.append(input,text);
        settings.append(label);
      }
      const hint=document.createElement("p"), save=document.createElement("button");
      hint.textContent="Налаштування діють у дзвіночку. Звук потребує взаємодії з відкритою вкладкою.";
      save.type="submit";
      save.className="primary";
      save.textContent="Зберегти";
      settings.append(hint,save);
    }
    button.onclick=()=>{
      if (dialog?.open) return;
      if (data?.options.sound) enableAudio();
      sb.classList.remove("open");
      dialog=document.createElement("dialog");
      dialog.className="cv-inbox";
      dialog.setAttribute("aria-labelledby","bell-title");
      dialog.innerHTML=`<form>
        <div class="bell-header"><h2 id="bell-title">Сповіщення</h2>
          <button type="button" data-options>Налаштувати</button>
          <button type="button" data-close aria-label="Закрити">×</button></div>
        <div class="bell-tools">
          <button type="button" data-count aria-pressed="false" title="Лише непрочитані">Лише нові</button>
          <button type="button" data-read disabled>Прочитати все</button>
          <button type="button" data-reload aria-label="Оновити">↻</button>
        </div>
        <p role="alert"></p>
        <div class="bell-feed"></div>
        <div class="bell-settings" hidden></div>
      </form>`;
      const get=s=>dialog.querySelector(s);
      list=get(".bell-feed");
      settings=get(".bell-settings");
      feedback=get("[role=alert]");
      get("[data-close]").onclick=()=>dialog.close();
      get("[data-options]").onclick=()=>toggle(settings.hidden);
      get("[data-reload]").onclick=refresh;
      get("[data-count]").setAttribute("aria-pressed",String(onlyNew));
      get("[data-count]").onclick=e=>{
        onlyNew=!onlyNew;
        e.currentTarget.setAttribute("aria-pressed",String(onlyNew));
        renderFeed();
      };
      get("[data-read]").onclick=()=>data && write("POST",{upto:data.upto,chat:data.chat});
      get("form").onsubmit=e=>{
        e.preventDefault();
        if (!data || settings.hidden) return;
        const options={...data.options};
        for (const el of settings.querySelectorAll("input")) options[el.name]=el.checked;
        write("PUT",options);
      };
      dialog.oncancel=e=>{if(saving)e.preventDefault()};
      dialog.onclose=e=>e.target.remove();
      document.body.append(dialog);
      dialog.showModal();
      renderFeed();
      refresh();
    };
  }
  function render(me) {
    document.querySelector(".cv-inbox")?.remove();
    document.querySelector(".cv-work[open]")?.close();
    document.querySelector(".cv-settings")?.remove();
    if (document.querySelector(".cvit-sb")) document.querySelector(".cvit-sb").remove();
    if (document.querySelector(".cvit-tabbar")) document.querySelector(".cvit-tabbar").remove();
    if (document.querySelector(".cvit-sb-backdrop")) document.querySelector(".cvit-sb-backdrop").remove();
    const tech = me.role === "installer";
    document.body.classList.toggle("crew",tech);
    const n = tech ? 0 : pickCount();
    const item = (x, cls = "") => `<a class="sb-item ${cls} ${current(x) ? "active" : ""}" href="${x.href}">
        <span class="ic">${icon(x)}</span><span>${x.label}</span>${x.badge && n ? `<span class="sb-badge" data-pick-badge>${n}</span>` : ""}</a>`;
    const section=(key,label,d)=>me.license && key!=="manage" &&
      (key==="director" ? !["finance","dashboard"].every(k=>me.license.modules.includes(k)) :
        !me.license.modules.includes(["orders","warehouse"].includes(key)?"supply":key)) ? "" : `<a class="sb-item ${path==="/projects"&&new URLSearchParams(location.search).get("section")===key?"active":""}" href="/projects?section=${key}"><span class="ic"><svg viewBox="0 0 24 24"><path d="${d}"/></svg></span><span>${label}</span></a>`;
    const av = me.avatar_url
      ? `<img class="sb-av" src="/crm/${esc(me.avatar_url)}" alt="">`
      : `<span class="sb-av">${esc(initials(me.name))}</span>`;
    const sb = document.createElement("aside");
    sb.className = "cvit-sb";
    sb.innerHTML = `
      <a class="sb-brand" href="/crm/"><div class="sb-logo">C</div><div><div class="sb-name">CVIT <span>CRM</span></div><div class="sb-sub">Робочий простір</div></div></a>
      <button type="button" class="sb-close" aria-label="Закрити меню">×</button>
      <button class="sb-fold" type="button"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 4h18v16H3z M9 4v16 M16 9l-3 3 3 3"/></svg></button>
      <button type="button" class="cv-bell sb-theme" title="Сповіщення" aria-label="Сповіщення">
        <span class="ic"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M18 9a6 6 0 0 0-12 0c0 6-3 6-3 8h18c0-2-3-2-3-8M10 20a2.5 2.5 0 0 0 4 0M12 2v1"/></svg></span>
        <span class="bell-label">Сповіщення</span>
      </button>
      <nav class="sb-nav" aria-label="Основна навігація">
        <button class="sb-item cv-tool" data-cvwork="search"><span class="ic">${icon(MAIN[3])}</span><span>Пошук у CRM</span><kbd>Ctrl K</kbd></button>
        ${item(MAIN[0])}${item(MAIN[1])}
        ${canSeeReports(me) ? item(reports) : ""}
        ${!tech && (me.menu==="service"||me.role==="admin")?'<button type="button" class="sb-item cv-tool" data-cvwork="service"><span class="ic"><svg viewBox="0 0 24 24"><path d="M3 13v-2a9 9 0 0 1 18 0v5a4 4 0 0 1-4 4h-5M3 11h4v7H5a2 2 0 0 1-2-2z M21 11h-4v6h4"/></svg></span><span>ШІ-помічник сервісу</span></button>':""}
        <button class="sb-item cv-tool" data-cvwork="calendar"><span class="ic"><svg viewBox="0 0 24 24"><path d="M4 5h16v16H4z M8 3v4 M16 3v4 M4 10h16"/></svg></span><span>Календар</span></button>
        ${tech?"":'<button type="button" class="sb-item cv-tool" data-cvwork="activity"><span class="ic"><svg viewBox="0 0 24 24"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg></span><span>Активність</span></button>'}
        ${me.rights?.chat===false?"":item(MAIN[2])}
        ${tech||me.rights?.customers===false?"":item(clients)}
        ${item(MAIN[6])}
        ${tech?"":item(MAIN[3])+item(MAIN[5])+section("orders","Закупівлі","M3 4h3l3 12h10l2-8H7 M10 20h1 M18 20h1")}
        ${section("warehouse","Склад","M3 21V8l9-5 9 5v13H3z M7 21V11h10v10 M7 15h10")}
        ${me.role==="admin"?section("director","Панель директора","M3 3h7v7H3z M14 3h7v11h-7z M3 14h7v7H3z M14 18h7v3h-7z")+section("finance","Фінанси","M3 5h18v14H3z M12 9a3 3 0 1 0 .01 0")+section("dashboard","Аналітика","M4 20V10 M12 20V4 M20 20v-7")+section("manage","Налаштування","M3 6h18 M3 12h18 M3 18h18 M8 4v4 M16 10v4 M10 16v4"):""}
        ${tech?"":item(MAIN[4],"small")}
        ${MORE.filter(x => !tech && (!x.admin || me.role === "admin")).map(x => item(x, "small")).join("")}
        <button class="sb-item cv-tool" type="button" data-cvwork="help"><span class="ic"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 5 2.2c-1 .8-2 1-2 2.8M12 17v.2"/></svg></span><span>Допомога</span><kbd>F1</kbd></button>
      </nav>
      <div class="sb-utilities" role="group" aria-label="Налаштування робочого простору">
      <button type="button" class="sb-theme sb-install" title="Встановити CRM" aria-label="Встановити CRM" hidden>
        <span class="ic"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/></svg></span><span>Встановити</span>
      </button>
      <button type="button" class="sb-theme sb-preferences" title="Мій простір" aria-label="Мій простір"><span class="ic"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h4m4 0h8M4 17h9m4 0h3"/><circle cx="10" cy="7" r="2.3"/><circle cx="15" cy="17" r="2.3"/></svg></span><span>Мій простір</span></button>
      <button type="button" class="sb-theme sb-palette" title="Перемкнути світлу / темну тему"></button>
      </div>
      <div class="sb-user" title="Мій профіль і фото">${av}
        <div style="min-width:0"><div class="sb-u-nm">${esc(me.name)}</div><div class="sb-u-rl">${me.profile_name ? esc(me.profile_name) : me.role === "admin" ? "Адміністратор" : tech ? "Монтажник" : "Менеджер"}</div></div>
        <button class="sb-out" title="Вийти">⏻</button>
      </div>`;
    if (me.license?.notice) {
      const notice = document.createElement(me.role==="admin" ? "a" : "div");
      if (me.role==="admin") notice.href="/crm/manage#license";
      notice.className="cv-license";
      notice.textContent=me.license.notice;
      notice.style.cssText="padding:8px 12px;margin:4px 10px;border-radius:10px;font-size:13px;white-space:normal;overflow-wrap:anywhere;background:var(--cv-soft);color:var(--cv-accent)";
      sb.querySelector(".sb-nav").before(notice);
      if (me.license.readonly) window.cvitUI?.notify?.(me.license.notice);
    }
    sb.querySelectorAll("[data-cvwork]").forEach(b=>b.onclick=()=>{sb.classList.remove("open");workspace(b.dataset.cvwork,me)});
    sb.querySelectorAll(".sb-item").forEach(el=>{
      const label=el.querySelector("span:not(.ic)")?.textContent;
      if(label){el.title=label;el.setAttribute("aria-label",label)}
      if(el.classList.contains("active"))el.setAttribute("aria-current","page");
    });
    personalize(sb,me);
    const fold=sb.querySelector(".sb-fold");
    const pref="cvit.compact."+me.id;
    function compact(flag){
      document.body.classList.toggle("cvit-compact",flag);
      fold.title=flag?"Розгорнути меню":"Згорнути меню";
      fold.setAttribute("aria-label",fold.title);
      fold.setAttribute("aria-expanded",String(!flag));
    }
    try{compact(localStorage.getItem(pref)==="1")}catch{compact(false)}
    fold.onclick=()=>{
      const flag=!document.body.classList.contains("cvit-compact");
      compact(flag);
      try{localStorage.setItem(pref,flag?"1":"0")}catch{}
    };
    sb.id="cv-sidebar";
    sb.querySelector(".sb-install").onclick=()=>{
      sb.classList.remove("open");
      installHelp();
    };
    document.body.prepend(sb);
    updateInstall();
    const selected=sb.querySelector(".sb-item.active");
    if(selected)selected.scrollIntoView({block:"nearest",inline:"nearest"});
    const bd = document.createElement("div");
    bd.className = "cvit-sb-backdrop";
    sb.after(bd);
    bd.onclick = () => {sb.classList.remove("open");tb.querySelector("[data-more]").focus()};

    const tb = document.createElement("div");
    tb.className = "cvit-tabbar";
    tb.setAttribute("role","navigation");
    tb.setAttribute("aria-label","Швидкі переходи");
    const quick = menuFor(me)[2];
    const shortcuts = new Map([...sb.querySelectorAll(".sb-nav a[href]")].map(a=>[a.getAttribute("href"),a]));
    const serviceButton=sb.querySelector('[data-cvwork="service"]');
    if(serviceButton)shortcuts.set("service",serviceButton);
    const shortNames = new Map(MAIN.map(x=>[x.href,x.short]));
    shortNames.set(reports.href,"Звіти");
    shortNames.set(orders,"Закупівлі");
    const links = [...new Set([...quick,jobs,boardLink,chat,catalog])]
      .filter(key=>shortcuts.has(key)).slice(0,5);
    tb.innerHTML = links.map(key=>{
      const a=shortcuts.get(key), active=a.classList.contains("active");
      if(key==="service")return `<button type="button" data-service><span class="ic">${a.querySelector(".ic").innerHTML}</span>Сервіс</button>`;
      const badge=a.querySelector("[data-pick-badge]")?.outerHTML||"";
      return `<a href="${key}" ${active?'aria-current="page" class="on"':""}><span class="ic">${a.querySelector(".ic").innerHTML}</span>${esc(shortNames.get(key)||a.title)}${badge}</a>`;
    }).join("") +
      `<button type="button" data-more aria-controls="cv-sidebar" aria-expanded="false"><span class="ic" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg></span>Ще</button>`;
    if(tb.querySelector("[data-service]"))tb.querySelector("[data-service]").onclick=()=>serviceButton.click();
    document.body.appendChild(tb);
    sb.querySelector(".sb-close").onclick=()=>bd.click();
    const moreButton=tb.querySelector("[data-more]");
    new MutationObserver(()=>{
      moreButton.setAttribute("aria-expanded",String(sb.classList.contains("open")));
    }).observe(sb,{attributes:true,attributeFilter:["class"]});
    let swipe;
    sb.addEventListener("touchstart",e=>{
      swipe=e.touches.length===1?e.touches[0]:null;
    },{passive:true});
    sb.addEventListener("touchend",e=>{
      if(!swipe||!sb.classList.contains("open"))return;
      const end=e.changedTouches[0], dx=swipe.clientX-end.clientX;
      if(dx>65 && dx>2*Math.abs(swipe.clientY-end.clientY))bd.click();
      swipe=null;
    },{passive:true});
    moreButton.onclick = () => {
      sb.classList.add("open");
      const active=selected||sb.querySelector(".sb-item");
      active.focus({preventScroll:true});
      active.scrollIntoView({block:"nearest"});
    };
    sb.onkeydown=e=>{
      if(!sb.classList.contains("open") || !matchMedia("(max-width:900px)").matches)return;
      if(e.key==="Escape")bd.click();
      if(e.key==="Tab"){
        const entries=[...sb.querySelectorAll("button:not(:disabled),a[href],summary")].filter(el=>el.getClientRects().length);
        const first=entries[0],last=entries[entries.length-1];
        if(e.shiftKey && e.target===first){e.preventDefault();last.focus();}
        else if(!e.shiftKey && e.target===last){e.preventDefault();first.focus();}
      }
    };

    const themeBtn = sb.querySelector(".sb-palette");
    const themeLabel = () => {
      const light = window.cvitTheme && window.cvitTheme.get() === "light";
      themeBtn.title=light?"Темна тема":"Світла тема";
      themeBtn.setAttribute("aria-label",themeBtn.title);
      const shape = light ? '<path d="M20 14A9 9 0 0 1 10 4a9 9 0 1 0 10 10Z"/>' :
        '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1"/>';
      themeBtn.innerHTML = `<span class="ic"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">${shape}</svg></span><span>${light?"Темна":"Світла"}</span>`;
    };
    themeLabel();
    themeBtn.onclick = () => { window.cvitTheme && window.cvitTheme.toggle(); themeLabel(); };
    window.addEventListener("storage", e => { if (e.key === "cvit_theme") themeLabel(); });
    sb.querySelector(".sb-out").onclick = async e => {
      e.stopPropagation();
      await fetch("/crm/api/logout", { method: "POST", credentials: "same-origin" });
      location.href = "/crm/";
    };
    sb.querySelector(".sb-user").onclick = () => {
      if (typeof window.cvitOpenProfile === "function") window.cvitOpenProfile();
      else location.href = "/crm/#profile";
    };
    document.body.classList.add("cvit-shell");
    connectBell(sb,tb,me);
    refreshUnread();
    if(me.rights?.chat!==false) listenInbox();
    else inboxSocket?.close();
  }

  function showUnread(n) {
    document.querySelectorAll('.cvit-sb a[href="/projects?chat"],.cvit-tabbar a[href="/projects?chat"]').forEach(a=>{
      let tag=a.querySelector("[data-unread]");
      if (!n) { tag?.remove(); return; }
      if (!tag) {
        tag=document.createElement("span");
        tag.className="sb-badge";
        tag.dataset.unread="";
        a.append(tag);
      }
      tag.textContent=n>99?"99+":n;
    });
  }
  function refreshUnread() {
    return refreshBell?.();
  }
  window.addEventListener("cvit:alerts-refresh", refreshUnread);
  let inboxSocket;
  function listenInbox() {
    if (inboxSocket?.readyState < 2 || !document.querySelector('.cvit-sb a[href="/projects?chat"]')) return;
    const url = new URL("/api/projects/chat/inbox/0/live", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = inboxSocket = new WebSocket(url);
    ws.onopen = () => {
      if (lastChat && performance.now()-lastChat.time<1000) return;
      if (ws===inboxSocket) refreshUnread();
    };
    ws.onmessage = () => {
      if(ws!==inboxSocket)return;
      refreshUnread();
      window.dispatchEvent(new Event("cvit:inbox"));
    };
    ws.onclose = e => {
      if (e.code !== 1008 && ws === inboxSocket) setTimeout(listenInbox,12000);
    };
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      updateBadge();
      refreshUnread();
      window.dispatchEvent(new Event("cvit:inbox"));
    }
  });
  setInterval(refreshUnread,20000);
  let logoUrl;
  const company = fetch("/crm/api/company")
    .then(r => r.ok ? r.json() : null).then(data => {
      logoUrl = data?.logo;
      const name = data?.name || "CVIT";
      if (document.title === "CVIT CRM") document.title = name + " CRM";
      return name;
    }).catch(() => "CVIT");
  function brand(name) {
    document.querySelectorAll(".cvit-sb .sb-name,.brand .brand-text").forEach(el => {
      const label = document.createElement("span");
      label.textContent = "CRM";
      el.replaceChildren(name + " ", label);
      el.title = name;
    });
    document.querySelectorAll(".cvit-sb .sb-logo,.brand .logo-mark").forEach(el => {
      el.textContent = Array.from(name)[0];
      if(logoUrl){
        const img=document.createElement("img");
        img.src=logoUrl; img.alt=name; img.style.cssText="width:100%;height:100%;object-fit:contain;border-radius:inherit";
        el.replaceChildren(img);
      }
    });
  }
  company.then(brand);
  let requestVersion = 0;
  async function load() {
    const version = ++requestVersion;
    loadingMenu=true;
    const calendarLink=document.getElementById("boardCalendar");
    if(calendarLink)calendarLink.disabled=true;
    try {
      const r = await fetch("/crm/api/me", { credentials: "same-origin" });
      if (version !== requestVersion) return;
      if (!r.ok) { hide(); return; }
      const me = await r.json();
      if (version !== requestVersion) return;
      render(me);
      if(calendarLink)calendarLink.disabled=false;
      company.then(brand);
      if(helpRequested)document.querySelector('[data-cvwork="help"]')?.click();
    } catch (e) {
      if (version === requestVersion && !probe && !document.querySelector(".cv-connection"))checkConnection();
    } finally {
      if(version===requestVersion)loadingMenu=helpRequested=false;
    }
  }
  function hide() {
    requestVersion++;
    loadingMenu=helpRequested=false;
    document.querySelector(".cv-install")?.close();
    clearTimeout(retryTimer);
    probe?.abort();
    probe=null;
    document.querySelector(".cv-connection")?.remove();
    lastChat=null;
    refreshBell=null;
    soundOn=false;
    document.querySelector(".cv-inbox")?.remove();
    document.querySelector(".cv-work[open]")?.close();
    document.querySelector(".cv-settings")?.remove();
    appearance(defaults);
    delete document.body.dataset.accent;
    inboxSocket?.close();
    document.body.classList.remove("cvit-shell","cvit-compact");
    document.querySelectorAll(".cvit-sb,.cvit-tabbar,.cvit-sb-backdrop").forEach(x => x.remove());
  }
  function updateBadge() {
    if (document.body.classList.contains("crew")) return;
    const n = pickCount();
    document.querySelectorAll("[data-pick-badge]").forEach(b => { b.textContent = n; b.style.display = n ? "" : "none"; });
    if (n && !document.querySelector("[data-pick-badge]")) load();
  }

  window.cvitShell = { refresh: load, hide, updateBadge, showUnread, chatTotal };
  window.addEventListener("storage", e => { if (e.key === PICK_KEY) updateBadge(); });
  // кошик змінюється на цій же сторінці — перевіряємо зрідка
  setInterval(()=>{if(!document.hidden)updateBadge()},1500);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load); else load();
})();

// Submit only the active editor. Never pass Ctrl+Enter to chat or search handlers.
document.addEventListener("keydown", event => {
  if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) ||
      event.altKey || event.shiftKey || event.isComposing || event.defaultPrevented) return;
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
  const modal = [...document.querySelectorAll("dialog[open], #modalRoot .overlay, .modal, .overlay")].filter(visible).pop();
  const scope = modal || event.target.closest("form[data-order]") || document;
  const candidates = [...scope.querySelectorAll("button")].filter(b =>
    visible(b) && (b.matches('[data-cv-save], #saveNow, [data-fn="save"], #taskForm button.primary[type="submit"]') ||
      (b.form?.id === "taskForm" && b.type === "submit") ||
      /^Зберегти( зміни)?$/i.test(b.textContent.trim())));
  event.preventDefault();
  event.stopImmediatePropagation();
  if (event.repeat || candidates.length !== 1 || event.target.closest("#cmText, #compose")) return;
  const button = candidates[0];
  if (button.disabled) return;
  // Commit any pending change event in the proposal table before saving.
  if (button.id === "saveNow" && event.target.matches("input, textarea, select")) event.target.blur();
  button.click();
}, true);
