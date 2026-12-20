/* Спільне бічне меню CVIT. Підключається на кожній сторінці:
   <link rel="stylesheet" href="/crm/static/shell.css"><script src="/crm/static/shell.js" defer></script> */
(function () {
  const ios = document.createElement("link");
  ios.rel="apple-touch-icon";ios.href="/static/cvit-192.png";document.head.append(ios);
  const link = document.createElement("link");
  link.rel="manifest"; link.href="/static/cvit.webmanifest"; document.head.append(link);
  if (window.isSecureContext && "serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(()=>{});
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
    return `<svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="${paths[[...MAIN,...MORE].indexOf(x)]}"/></svg>`;
  }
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

  function pickCount() {
    try { return Object.keys(JSON.parse(localStorage.getItem(PICK_KEY) || "{}")).length; } catch (e) { return 0; }
  }
  function initials(n) {
    const p = String(n || "?").replace(/[^\p{L}\s]/gu, " ").trim().split(/\s+/);
    return ((p[0] || "?")[0] + (p[1] ? p[1][0] : "")).toUpperCase();
  }

  function workspace(mode,me){
    document.querySelector(".cv-work")?.remove();
    const dialog=document.createElement("dialog");
    dialog.className="cv-work";
    dialog.innerHTML=`<div class="cv-head"><strong></strong><button aria-label="Закрити">×</button></div><div class="cv-content"></div><p role="alert"></p>`;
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
    const task=t=>item("/crm/#task-"+t.id,t.title,[t.assignee,t.due_date,t.status==="done"?"Виконано":""].filter(Boolean).join(" · "));
    const job=j=>item("/projects?job="+j.id,j.name,j.stage?j.stage+" · "+money(j.total):j.customer||"Проєкт");
    dialog.addEventListener("click",e=>{if(e.target.closest("a"))dialog.close()});
    async function client(ref,back,panel=0){
      const d=await request("/api/projects/client?ref="+encodeURIComponent(ref)),p=d.partner;
      title(p.name);
      body.innerHTML=`<button id="cvBack">← До пошуку</button>
      <p>${esc([p.code&&"Код "+p.code,p.edrpou&&"ЄДРПОУ "+p.edrpou,p.ipn&&"ІПН "+p.ipn].filter(Boolean).join(" · "))}</p>
      <details><summary>Відомості з 1С</summary>${Object.entries(p.details||{}).map(([k,v])=>`<p>${esc(k)} · ${esc(v)}</p>`).join("")||"Немає додаткових даних"}</details>
      <div class="cv-metrics">
        <div><small>Оборот · покупки</small><b>${money(d.stats.turnover/100)}</b></div>
        <div><small>Валовий прибуток</small><b>${d.stats.profit===null?"—":money(d.stats.profit/100)}</b></div>
      </div>
      <small>Собівартість вказано для ${d.stats.covered} з ${d.sales.length} покупок. Прибуток враховує лише ці документи.</small>
      ${d.duplicates.length?`<details class="cv-review"><summary>Можливі дублікати · ${d.duplicates.length}</summary>
        <small>Збіг назви, ЄДРПОУ або ІПН. Перевірте дані в 1С.</small>
        ${d.duplicates.map((x,i)=>`<button class="cv-item" data-match="${i}">${esc(x.name)}<small>${esc([x.code,x.edrpou,x.ipn].filter(Boolean).join(" · "))}</small></button>`).join("")}</details>`:""}
      <nav class="cv-tabs">${["Нотатки","Проєкти","КП","Покупки"].map((label,i)=>`<button data-panel="${i}">${label} · ${[d.notes,d.jobs,d.quotes,d.sales][i].length}</button>`).join("")}</nav>
      <small>${me.role==="admin"?"Усі менеджери":"Ваші записи та доступні проєкти"}</small>
      <section data-view>
        <form id="cvNote">
          <textarea name="body" required maxlength="2000" placeholder="Про що домовились із клієнтом?" aria-label="Нотатка"></textarea>
          <label>Нагадати в CRM (за бажанням)<input type="date" name="due"></label>
          <button class="primary">Зберегти нотатку</button>
        </form>
        ${d.notes.map(n=>`<article><small>${esc(n.stamp)} · ${esc(n.by_name||"#"+n.author)}</small><p>${esc(n.body)}</p>
          ${n.due?`<small>${n.done?"Виконано":"Нагадати"} · ${esc(n.due)}</small> ${n.done?"":`<button data-finish="${n.id}">Виконано</button>`}`:""}</article>`).join("")}
      </section>
      <section data-view>${d.jobs.map(job).join("")||"<p>Ще немає доступних проєктів із цією прив’язкою 1С.</p>"}</section>
      <section data-view><p>Сформовані документи · без підтвердження надсилання</p>
        ${d.quotes.map(q=>`<article><small>${esc(q.stamp)} · ${esc(q.kind)} · ${esc(q.by_name||"#"+q.author)}</small><p>${esc(q.title)} № ${esc(q.number)}</p><b>${money(q.cents/100)}</b></article>`).join("")||"Експортів поки немає"}</section>
      <section data-view>
        <details><summary>＋ Додати покупку вручну</summary><form id="cvSale">
          <input required name="day" aria-label="Дата покупки" type="date" value="${dateKey(new Date())}">
          <input required name="document" maxlength="120" placeholder="Номер документа">
          <input required name="description" maxlength="500" placeholder="Що придбали">
          <input required name="amount" type="number" min=".01" step=".01" placeholder="Сума продажу, грн">
          <input name="cost" type="number" min="0" step=".01" placeholder="Собівартість, грн (за наявності)">
          <button class="primary">Зберегти покупку</button>
        </form></details>
        ${d.sales.map(s=>`<article><small>${esc(s.day)} · №${esc(s.document)}</small><p>${esc(s.description)} · <b>${money(s.cents/100)}</b></p>
          <small>Собівартість · ${s.cost_cents===null?"не вказано":money(s.cost_cents/100)}</small></article>`).join("")}
      </section>`;
      dialog.scrollTop=0;
      find("#cvBack").onclick=back;
      function select(index){
        body.querySelectorAll("[data-view]").forEach((el,i)=>el.hidden=i!==index);
        body.querySelectorAll("[data-panel]").forEach((el,i)=>{
          el.setAttribute("aria-pressed",i===index);
          el.onclick=()=>select(i);
        });
      }
      select(panel);
      body.querySelectorAll("[data-match]").forEach(el=>el.onclick=()=>client(d.duplicates[el.dataset.match].ref_key,back).catch(error));
      async function submit(btn,url,data,index){
        btn.disabled=true;
        try{
          await request("/api/projects/client"+url,data);
        }catch(err){btn.disabled=false;error(err);return}
        await client(ref,back,index).catch(error);
      }
      body.querySelectorAll("[data-finish]").forEach(el=>el.onclick=()=>submit(el,"/notes/"+el.dataset.finish+"/done",{},0));
      find("#cvNote").onsubmit=e=>{
        e.preventDefault();
        const f=Object.fromEntries(new FormData(e.target));
        submit(find("#cvNote button"),"/notes",{ref,body:f.body,due:f.due||null},0);
      };
      find("#cvSale").onsubmit=e=>{
        e.preventDefault();
        const f=Object.fromEntries(new FormData(e.target));
        submit(find("#cvSale button"),"",{...f,ref,cents:Math.round(Number(f.amount)*100),
          cost_cents:f.cost===""?null:Math.round(Number(f.cost)*100)},3);
      };
    }
    function search(value=""){
      const only=mode==="clients";
      title(only?"Клієнти з 1С":"Пошук у CRM");
      body.innerHTML=`<input type="search" placeholder="${only?"Назва, код або ЄДРПОУ":"Товар, задача, проєкт або клієнт"}"><div id="cvResults"></div>`;
      const input=find("input"),out=find("#cvResults");input.value=value;input.focus();
      let timer,seq=0;
      input.oninput=()=>{
        clearTimeout(timer);const n=++seq,q=input.value.trim(),key=encodeURIComponent(q);
        if(!q){
          out.textContent="Введіть запит для пошуку";
          if(only)request("/api/projects/client/reminders").then(rows=>{
            if(n!==seq||!rows.length)return;
            const today=dateKey(new Date());
            out.innerHTML="<h3>Мої нагадування</h3>"+rows.map((r,i)=>
              `<button class="cv-item" data-reminder="${i}"><b>${esc(r.customer)}</b>
              <small>${r.due<today?"Прострочено · ":r.due===today?"Сьогодні · ":""}${esc(r.due)}</small>
              <span>${esc(r.body)}</span></button>`).join("");
            out.onclick=e=>{
              const el=e.target.closest("[data-reminder]");
              if(el)client(rows[el.dataset.reminder].ref,()=>search()).catch(error);
            };
          }).catch(error);
          return
        }
        out.textContent="Шукаю…";
        timer=setTimeout(async()=>{
          const [a,b,c]=await Promise.allSettled([only?null:request("/api/projects/workspace?q="+key),me.role==="installer"?null:request("/api/1c/partners?q="+key),only||q.length<2?null:request("/api/projects/stock?q="+key)]);
          if(seq!==n)return;
          const people=b.value?.results||[];
          const section=(name,rows)=>rows.length?"<h3>"+name+"</h3>"+rows.join(""):"";
          out.innerHTML=section("Задачі",(a.value?.tasks||[]).map(task))+section("Проєкти",(a.value?.jobs||[]).map(job))+section("Клієнти",people.map((p,i)=>`<button class="cv-item" data-person="${i}">${esc(p.name)}<small>${esc(p.edrpou||p.code)}</small></button>`))+section("Товари",(c.value||[]).map(x=>item("/projects?catalog="+encodeURIComponent(x.sku||q),x.name,[x.site,x.sku,x.price?money(x.price):""].filter(Boolean).join(" · "))))||"Збігів немає";
          if([a,b,c].some(x=>x.status==="rejected"))out.append(" Деякі джерела недоступні.");
          out.onclick=e=>{const el=e.target.closest("[data-person]");if(el)client(people[el.dataset.person].ref_key,()=>search(q)).catch(error)}
        },250)
      };input.oninput();
      input.onkeydown=e=>{if(e.key==="Enter")out.querySelector(".cv-item")?.click()}
    }
    async function calendar(selected=new Date()){
      title("Календар");
      const data=await request("/api/projects/workspace");
      const events=[...data.tasks.map(t=>({day:t.due_date,html:task(t)})),...data.jobs.map(j=>({day:j.expires,html:job({...j,name:"Строк КП · "+j.name})}))];
      function draw(d){
        const y=d.getFullYear(),m=d.getMonth(),first=new Date(y,m,1),start=(first.getDay()+6)%7,key=dateKey(d);
        const cells=Array.from({length:42},(_,i)=>{
          const day=new Date(y,m,i-start+1),k=dateKey(day),count=events.filter(x=>x.day===k).length;
          return `<button data-day="${k}" aria-pressed="${k===key}" class="${day.getMonth()===m?"":"other"}">${day.getDate()}${count?"<i>"+count+"</i>":""}</button>`
        });
        body.innerHTML=`<div class="cv-head"><button data-month="-1">‹</button><b>${d.toLocaleDateString("uk-UA",{month:"long",year:"numeric"})}</b><button data-month="1">›</button><button data-today>Сьогодні</button></div>
        <div class="cv-days">${"Пн Вт Ср Чт Пт Сб Нд".split(" ").map(x=>"<small>"+x+"</small>").join("")+cells.join("")}</div>
        <h3>${d.toLocaleDateString("uk-UA",{weekday:"long",day:"numeric",month:"long"})}</h3>
        ${events.filter(x=>x.day===key).map(x=>x.html).join("")||"Подій немає"}
        <form><select name="type"><option>Зустріч</option><option>Монтаж</option><option>Задача</option></select><input type="time" name="time"><input required maxlength="250" name="title" placeholder="Що запланувати для себе?"><button class="primary">Додати в календар</button></form>`;
        body.onclick=e=>{const t=e.target.dataset;if(t.day)draw(new Date(t.day+"T12:00"));if(t.month)draw(new Date(y,m+Number(t.month),1));if(t.today!==undefined)draw(new Date())};
        find("form").onsubmit=async e=>{e.preventDefault();const f=Object.fromEntries(new FormData(e.target));if(!f.title.trim())return;const btn=e.target.querySelector("button");btn.disabled=true;try{await request("/crm/api/tasks",{title:[f.time,f.type,"·",f.title.trim()].filter(Boolean).join(" "),due_date:key,assignee_id:me.id});await calendar(d)}catch(err){btn.disabled=false;error(err)}}
      }
      draw(selected)
    }
    if(mode==="calendar")calendar().catch(error);else search()
  }

  document.addEventListener('keydown',e=>{
    if((e.ctrlKey||e.metaKey)&&e.code==="KeyK"&&!e.altKey&&!e.shiftKey){
      const button=document.querySelector('[data-cvwork="search"]');
      if(button&&!document.querySelector("dialog[open],#modalRoot .overlay")){e.preventDefault();button.click()}
    }
  });
  function render(me) {
    if (document.querySelector(".cvit-sb")) document.querySelector(".cvit-sb").remove();
    if (document.querySelector(".cvit-tabbar")) document.querySelector(".cvit-tabbar").remove();
    if (document.querySelector(".cvit-sb-backdrop")) document.querySelector(".cvit-sb-backdrop").remove();
    const tech = me.role === "installer";
    document.body.classList.toggle("crew",tech);
    const nav = MAIN.filter(x=>me.rights?.chat!==false || x!==MAIN[2]).filter(x=>!tech || x.home || x.href.includes("board") || x.href.startsWith("/projects"));
    const n = tech ? 0 : pickCount();
    const item = (x, cls = "") => `<a class="sb-item ${cls} ${current(x) ? "active" : ""}" href="${x.href}">
        <span class="ic">${icon(x)}</span><span>${x.label}</span>${x.badge && n ? `<span class="sb-badge" data-pick-badge>${n}</span>` : ""}</a>`;
    const section=(key,label,d)=>`<a class="sb-item ${path==="/projects"&&new URLSearchParams(location.search).get("section")===key?"active":""}" href="/projects?section=${key}"><span class="ic"><svg viewBox="0 0 24 24"><path d="${d}"/></svg></span><span>${label}</span></a>`;
    const av = me.avatar_url
      ? `<img class="sb-av" src="/crm/${esc(me.avatar_url)}" alt="">`
      : `<span class="sb-av">${esc(initials(me.name))}</span>`;
    const sb = document.createElement("aside");
    sb.className = "cvit-sb";
    sb.innerHTML = `
      <a class="sb-brand" href="/crm/"><div class="sb-logo">C</div><div><div class="sb-name">CVIT <span>CRM</span></div><div class="sb-sub">Робочий простір</div></div></a>
      <nav class="sb-nav">
        <button class="sb-item cv-tool" data-cvwork="search">Пошук у CRM <kbd>Ctrl K</kbd></button>
        ${item(MAIN[0])}${item(MAIN[1])}
        <button class="sb-item cv-tool" data-cvwork="calendar"><span class="ic"><svg viewBox="0 0 24 24"><path d="M4 5h16v16H4z M8 3v4 M16 3v4 M4 10h16"/></svg></span>Календар</button>
        ${me.rights?.chat===false?"":item(MAIN[2])}
        <div class="sb-sec">Робота</div>
        ${tech||me.rights?.customers===false?"":'<button class="sb-item cv-tool" data-cvwork="clients"><span class="ic"><svg viewBox="0 0 24 24"><path d="M3 20v-3q0-4 7-4t7 4v3z M10 3a4 4 0 1 0 .01 0 M17 5q6 3 0 6 M19 14q3 1 3 5"/></svg></span>Клієнти</button>'}
        ${item(MAIN[6])}
        ${tech?"":item(MAIN[3])+item(MAIN[5])+section("orders","Закупівлі","M3 4h3l3 12h10l2-8H7 M10 20h1 M18 20h1")}
        ${section("warehouse","Склад","M3 21V8l9-5 9 5v13H3z M7 21V11h10v10 M7 15h10")}
        ${me.role==="admin"?'<div class="sb-sec">Керівнику</div>'+section("finance","Фінанси","M3 5h18v14H3z M12 9a3 3 0 1 0 .01 0")+section("dashboard","Аналітика","M4 20V10 M12 20V4 M20 20v-7")+section("manage","Налаштування","M3 6h18 M3 12h18 M3 18h18 M8 4v4 M16 10v4 M10 16v4"):""}
        ${tech?"":'<div class="sb-sec">Інструменти</div>'+item(MAIN[4],"small")}
        ${MORE.filter(x => !tech && (!x.admin || me.role === "admin")).map(x => item(x, "small")).join("")}
      </nav>
      <button type="button" class="sb-theme" title="Перемкнути світлу / темну тему"></button>
      <div class="sb-user" title="Мій профіль і фото">${av}
        <div style="min-width:0"><div class="sb-u-nm">${esc(me.name)}</div><div class="sb-u-rl">${me.profile_name ? esc(me.profile_name) : me.role === "admin" ? "Адміністратор" : tech ? "Монтажник" : "Менеджер"}</div></div>
        <button class="sb-out" title="Вийти">⏻</button>
      </div>`;
    sb.querySelectorAll("[data-cvwork]").forEach(b=>b.onclick=()=>{sb.classList.remove("open");workspace(b.dataset.cvwork,me)});
    document.body.prepend(sb);
    const bd = document.createElement("div");
    bd.className = "cvit-sb-backdrop";
    sb.after(bd);
    bd.onclick = () => sb.classList.remove("open");

    const tb = document.createElement("div");
    tb.className = "cvit-tabbar";
    tb.innerHTML = nav.filter(x => !["/excel","/proposal","/projects"].includes(x.href)).map(x => `<a href="${x.href}" class="${current(x) ? "on" : ""}"><span class="ic">${icon(x)}</span>${x.short}
        ${x.badge && n ? `<span class="sb-badge" data-pick-badge>${n}</span>` : ""}</a>`).join("") +
      `<button type="button" data-more><span class="ic">☰</span>Ще</button>`;
    document.body.appendChild(tb);
    tb.querySelector("[data-more]").onclick = () => sb.classList.add("open");

    const themeBtn = sb.querySelector(".sb-theme");
    const themeLabel = () => {
      const light = window.cvitTheme && window.cvitTheme.get() === "light";
      themeBtn.innerHTML = light ? '<span class="ic">🌙</span><span>Темна тема</span>' : '<span class="ic">☀️</span><span>Світла тема</span>';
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
  async function refreshUnread() {
    if (document.hidden || !document.querySelector('.cvit-sb a[href="/projects?chat"]') || location.pathname==="/projects") return;
    try {
      const r=await fetch("/api/projects/chat");
      if(r.ok) showUnread(Object.values(await r.json()).reduce((a,b)=>a+b,0));
    } catch {}
  }
  let inboxSocket;
  function listenInbox() {
    if (inboxSocket?.readyState < 2 || !document.querySelector('.cvit-sb a[href="/projects?chat"]')) return;
    const url = new URL("/api/projects/chat/inbox/0/live", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = inboxSocket = new WebSocket(url);
    ws.onopen = ws.onmessage = () => {
      refreshUnread();
      window.dispatchEvent(new Event("cvit:inbox"));
    };
    ws.onclose = e => {
      if (e.code !== 1008 && ws === inboxSocket) setTimeout(listenInbox,12000);
    };
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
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
  async function load() {
    try {
      const r = await fetch("/crm/api/me", { credentials: "same-origin" });
      if (!r.ok) { hide(); return; }
      render(await r.json());
      company.then(brand);
    } catch (e) { hide(); }
  }
  function hide() {
    inboxSocket?.close();
    document.body.classList.remove("cvit-shell");
    document.querySelectorAll(".cvit-sb,.cvit-tabbar,.cvit-sb-backdrop").forEach(x => x.remove());
  }
  function updateBadge() {
    if (document.body.classList.contains("crew")) return;
    const n = pickCount();
    document.querySelectorAll("[data-pick-badge]").forEach(b => { b.textContent = n; b.style.display = n ? "" : "none"; });
    if (n && !document.querySelector("[data-pick-badge]")) load();
  }

  window.cvitShell = { refresh: load, hide, updateBadge, showUnread };
  window.addEventListener("storage", e => { if (e.key === PICK_KEY) updateBadge(); });
  // кошик змінюється на цій же сторінці — перевіряємо зрідка
  setInterval(updateBadge, 1500);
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
    visible(b) && (b.matches('#saveNow, [data-fn="save"], #taskForm button.primary[type="submit"]') ||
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
