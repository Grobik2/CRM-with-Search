"use strict";
(() => {
  const cash = v => v == null ? "—" : money(v/100);
  const pct = v => v == null ? "—" : currency.format(v)+" %";
  const fmt = v => v ? esc(v.slice(0,10).split("-").reverse().join(".")) : "—";
  const tone = v => `<b class="${v<0?"dc-red":v>0?"dc-green":""}">${v>0?"+":""}${cash(v)}</b>`;
  const link = id => "/projects?section=flow&flowjob="+id;
  const table = (headers, rows) => `<div class="dc-scroll"><table><thead><tr>${headers.map(h=>`<th>${h}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(row=>`<tr>${row.map(v=>`<td>${v}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  const summary = cells => `<div class="dc-metrics">${cells.map(([label,value,note,cls])=>
    `<div class="dc-metric ${cls||""}"><small>${label}</small><strong>${value}</strong>${note?`<small>${note}</small>`:""}</div>`).join("")}</div>`;

  // Keep confirmations separate from the editable project form and its unsaved changes.
  function modal(title, fields, action, submit) {
    return new Promise(resolve=>{
      const dialog=document.createElement("dialog");
      dialog.className="cvd dc-modal";
      dialog.innerHTML=`<form><h2>${esc(title)}</h2>${fields}<p role="alert" class="dc-red"></p>
        <div class="actions"><button type="button">Скасувати</button><button class="primary">${esc(action)}</button></div></form>`;
      const form=dialog.firstElementChild, save=form.querySelector(".primary");
      let result=null;
      form.querySelector("button").onclick=()=>dialog.close();
      dialog.oncancel=e=>{if(save.disabled)e.preventDefault();};
      dialog.onclose=()=>{dialog.remove();resolve(result);};
      form.onsubmit=async e=>{
        e.preventDefault();
        if(save.disabled)return;
        for(const b of form.querySelectorAll("button")) b.disabled=true;
        try {
          result=await submit(Object.fromEntries(new FormData(form)));
          dialog.close();
        } catch(err) {
          form.querySelector("[role=alert]").textContent=err.message;
          for(const b of form.querySelectorAll("button")) b.disabled=false;
        }
      };
      document.body.append(dialog);
      dialog.showModal();
    });
  }

  const categories=[
    ["goods","Продаж товарів"],["work","Продаж робіт"],["purchases","Закупівлі"],
    ["wages","Собівартість робіт"],["travel","Транспорт"],["expenses","Інші витрати"]
  ];
  async function newEntry(j) {
    const token=crypto.randomUUID();
    return modal("Операція за проєктом",`<p>${esc(j.name)} · №${j.id}</p>
      <label>Тип операції<select name="kind" required><option value="">Виберіть операцію</option>
      ${[...categories,["paid","Оплата клієнта"]].map(([k,n])=>`<option value="${k}">${n}</option>`).join("")}</select></label>
      <div class="dc-pair"><label>Дата<input name="day" type="date" required max="${state.today}" value="${state.today}"></label>
      <label>Сума, ₴<input required type="number" name="amount" min="0.01" step="0.01" max="99999999999.99"></label></div>
      <label>Документ або примітка<input name="note" maxlength="240"></label>
      <p class="muted">Продаж та оплату вносьте окремо. Зміни одразу потраплять до журналу фінансів.</p>`,
      "Записати",fields=>api("/finance",{...fields,token,job:j.id}));
  }

  function reviewForm(j,d) {
    if(d.comparison.errors.length) throw Error(d.comparison.errors.join(" "));
    return modal("Фінансове закриття",`<p>№${j.id} · ${esc(j.name)}</p>
      ${summary([["Продажі",cash(d.actual.sales)],["Витрати",cash(d.actual.cost)],["Результат",cash(d.actual.result)]])}
      <p>Звірено замовлень BAS · ${d.comparison.count}. Оплачено ${cash(d.actual.paid)}.</p>
      <label>Висновок і причини відхилень<textarea name="outcome" required maxlength="1500" rows="3"></textarea></label>
      <label>Що змінити у наступних проєктах<textarea name="improvement" maxlength="900" rows="2"></textarea></label>
      <div class="dc-pair"><label>Наступна дія з клієнтом<input name="service" maxlength="500"></label>
      <label>Дата контакту<input type="date" name="contact"></label></div>
      ${d.actual.cost?"":'<label class="dc-check"><input type="checkbox" name="no_cost" required>Підтверджую, що витрат не було</label>'}
      <label class="dc-check"><input type="checkbox" name="verified" required>Звірено акти, документи, витрати та оплати. Підтверджую закриття.</label>
      <small>Кошторис, замовлення BAS та фінансовий журнал проєкту буде заблоковано до відкриття для виправлення.</small>`,
      "Підтвердити закриття", fields=>{
        if(!fields.outcome.trim())throw Error("Вкажіть висновок за проєктом");
        return {...fields, contact:fields.contact||null, stamp:d.stamp, verified:!!fields.verified, no_cost:!!fields.no_cost};
      });
  }

  window.mountClosing = async function mount(root,j,expanded=false) {
    const endpoint="/finance/closing/"+j.id;
    const request=Symbol();
    root.request=request;
    root.review=null;
    const d=await api(endpoint);
    if(!root.isConnected||root.request!==request)return;
    const a=d.actual,p=d.plan,b=d.comparison;
    const {first,approved}=d.baselines || {};
    const comparison=[["sales","Продажі"],...categories,["cost","Усі витрати"],["result","Результат"]]
      .map(([key,name])=>[name,cash(first?.plan[key]),cash(approved?.plan[key]),cash(p[key]),cash(a[key]),
        p[key]==null?"—":tone(a[key]-p[key])]);
    const readonly=state.license?.readonly;
    const legacy=j.flow.phase===4 && !d.locked;
    const history=d.history.map(h=>`<section class="dc-history">
      <b>${fmt(h.closed)} · ${esc(h.author)} · ${cash(h.result)}</b>
      <p>${esc(h.review.outcome)}</p>
      ${h.review.improvement?`<p>Покращення · ${esc(h.review.improvement)}</p>`:""}
      ${h.review.service||h.review.contact?`<p>Наступний контакт · ${fmt(h.review.contact)} · ${esc(h.review.service)}</p>`:""}
      ${h.reopened?`<small>Відкрив для виправлення · ${esc(h.editor)} · ${fmt(h.reopened)} · ${esc(h.reason)}</small>`:""}
      </section>`).join("");
    const head=d.locked?"Фінанси закрито":legacy?"Фінанси · без збереженої звірки":"Фінансова звірка";
    root.innerHTML=`<details class="panel" ${expanded||j.flow.phase>=3?"open":""}>
      <summary>${head} · операцій ${d.entries}</summary>
      ${summary([["Продажі",cash(a.sales)],["Витрати",cash(a.cost)],["Результат",cash(a.result),"Маржа "+pct(a.margin)],
        [b.balance<0?"Аванс":"Борг",cash(Math.abs(b.balance)),b.balance?"Потрібна звірка":"За журналом"]])}
      <div class="actions">
      ${!d.locked && !readonly?'<button type="button" data-dc="add" class="primary">＋ Операція</button>':""}
      <a class="action" href="/projects?section=finance&focusjob=${j.id}">Журнал фінансів</a>
      ${!d.locked?'<button type="button" data-dc="refresh">Оновити звірку</button>':""}
      ${d.locked && !readonly?'<button type="button" data-dc="reopen">Відкрити для виправлення</button>':""}
      </div>
      <p class="dc-alert" role="status"></p>
      ${table(["Суми","Журнал CRM","Замовлення BAS · "+b.count,"CRM − BAS"],[
        ["Продажі",cash(a.sales),b.count?cash(b.total):"—",b.count?tone(a.sales-b.total):"—"],
        ["Оплати",cash(a.paid),b.unknown?"Невідомо · "+b.unknown:cash(b.paid),b.paid==null?"—":tone(a.paid-b.paid)]
      ])}
      ${legacy?"":b.errors.length?`<ul class="dc-warning">${b.errors.map(v=>`<li>${esc(v)}</li>`).join("")}</ul>`:
        '<p class="dc-green">Продажі й оплати збігаються. Замовлення оплачені.</p>'}
      ${!a.cost&&!d.locked?'<p class="muted">Витрат у журналі немає. До звірки результат попередній.</p>':""}
      <details class="dc-analysis"><summary>План і факт · відхилення результату ${tone(b.delta)}</summary>
        <p class="muted">Кошторис v${d.rev} та чинні операції за весь час. Замовлення BAS у продажі повторно не додаються.</p>
        ${d.missing?'<p class="dc-red">У кошторисі бракує собівартості. Загальний план прибутку невідомий.</p>':""}
        ${table(["Показник",first?"Перший v"+first.rev:"Перший",approved?"Погоджено v"+approved.rev:"Погоджено","План v"+d.rev,"Факт","Факт − план"],comparison)}
        <small>Показано перший заповнений кошторис і першу його версію у статусі «Погоджено». Якщо версії немає, показано прочерк.</small></details>
      ${history}
    </details>`;
    root.review=()=>reviewForm(j,d);
    root.onclick=async e=>{
      const button=e.target.closest("[data-dc]");
      if(!button || button.disabled)return;
      button.disabled=true;
      try {
        const act=button.dataset.dc;
        if(act==="reopen"){
          const ok=await modal("Відкрити для виправлення",`<p>${esc(j.name)} повернеться до четвертої віхи. Попередні суми та висновок залишаться в історії. Перевірки закриття потрібно пройти ще раз.</p>
            <label>Причина<textarea rows="3" maxlength="600" required name="reason"></textarea></label>`,
            "Відкрити проєкт",fields=>api(endpoint+"/reopen",{...fields,version:j.flow.version}));
          if(ok)location.reload();
          return;
        }
        if(act==="add" && !await newEntry(j))return;
        await mount(root,j,true);
        if(act==="add")root.querySelector(".dc-alert").textContent="Операцію збережено в журналі фінансів.";
      } catch(err){root.querySelector(".dc-alert").textContent=err.message;}
      finally{button.disabled=false;}
    };
  };


  window.showDirector = async function () {
    const root=document.createElement("div");
    root.className="cvd";
    screenEl.replaceChildren(root);
    const find=s=>root.querySelector(s);
    const months=state.today.slice(0,7)+"-01", year=state.today.slice(0,4)+"-01-01";
    const periods=[["","Від початку обліку"],[months,"Цей місяць"],[year,"Цей рік"]];
    let data, managers, start="", lead="", filter="", search="", seq=0;
    const menu=(items,current)=>items.map(([id,name])=>`<option value="${esc(id)}" ${String(id)===current?"selected":""}>${esc(name)}</option>`).join("");
    function list() {
      const q=search.trim().toLocaleLowerCase("uk");
      const rows=data.rows.filter(r=>{
        const ok=!filter || (filter==="attention" && r.risks.length) ||
          (filter==="active" && r.phase<4 && !r.archived) || filter==="archived" && r.archived ||
          (filter==="verified" && r.closed && !r.archived && (!start||r.closed.slice(0,10)>=start)) ||
          (!r.archived && filter==="phase"+r.phase) || r.risks.includes(filter);
        return ok && [r.name,r.manager,r.id].join(" ").toLocaleLowerCase("uk").includes(q);
      });
      find("#dc-count").textContent=rows.length;
      find("#dc-filter").value=filter;
      find("#dc-list").innerHTML=rows.length?table(["Проєкт","Віха і строк","Контроль","BAS","Борг","Результат за період","Факт − план за весь час"],
        rows.map(r=>{
          const label=r.archived?"Архів":r.closed?"Закрито фінансово":data.phases[r.phase];
          const risk=r.risks.map(k=>`<span class="dc-flag">${esc(data.risks[k])}</span>`).join(" ");
          const extra=r.closed?`<details><summary>Висновок</summary><p>${esc(r.outcome)}</p>
            <p>${esc(r.improvement)}</p>${r.contact||r.service?`<p>${fmt(r.contact)} ${esc(r.service)}</p>`:""}</details>`:"";
          return [
            (r.archived?esc(r.name):`<a href="${link(r.id)}">${esc(r.name)}</a>`)+`<small>№${r.id} · ${esc(r.manager)}</small>`,
            esc(label)+`<small>${fmt(r.closed||r.due)}</small>`,
            (risk||"—")+extra,
            r.orders?cash(r.bas)+`<small>Замовлень · ${r.orders}</small>`:"—",
            r.advance?"Аванс "+cash(r.advance):cash(r.debt),tone(r.result),
            tone(r.delta)+`<small>План · ${cash(r.plan)}<br>Факт · ${cash(r.actual)}</small>`
          ];
        })):'<p class="muted">За цими умовами проєктів немає.</p>';
    }
    function draw() {
      const d=data, c=d.counts, t=d.total;
      const filters=[["","Усі проєкти"],["active","Активні"],["attention","Потребують уваги"],
        ["verified","Фінансово закрито за період"],...d.phases.map((s,i)=>["phase"+i,s]),
        ...Object.entries(d.risks),["archived","Архів"]];
      const metric=(key,label,value,cls="")=>`<button type="button" class="dc-meter ${cls}" data-risk="${key}">
        <span>${esc(label)}</span><strong>${value||0}</strong></button>`;
      const strip=d.phases.slice(0,4).map((name,i)=>{
        const count=d.rows.filter(r=>!r.archived && r.phase===i).length;
        return `<button data-risk="phase${i}" class="dc-phase dc-p${i}"><span>${i+1}. ${esc(name)}</span>
          <strong>${count}</strong><progress value="${count}" max="${c.active||1}"></progress></button>`;
      }).join("");
      const max=Math.max(1,...d.months.map(m=>Math.abs(m.result)));
      const chart=d.months.slice(-6).map(m=>`<div class="dc-month">
        <span>${esc(m.month.split("-").reverse().join("."))}</span><div><i class="${m.result<0?"loss":""}"
          style="width:${Math.abs(m.result)*100/max}%"></i></div>${tone(m.result)}</div>`).join("");
      root.innerHTML=`<div class="dc-tools">
        <select id="dc-period" aria-label="Період">${menu(periods,start)}</select>
        <select id="dc-lead" aria-label="Менеджер">${menu([["","Усі менеджери"],...managers.map(m=>[m.id,m.name+" · №"+m.id])],lead)}</select>
        <button type="button" data-refresh>Оновити</button>
        <a class="action" href="/api/projects/finance/director?excel=true${start?"&amp;start="+start:""}${lead?"&amp;lead="+lead:""}">↓ Excel</a>
      </div><div id="dc-status" role="status"></div>
      <div class="row"><h2>Фінанси</h2><small>${start?fmt(start):"Від початку обліку"} — ${fmt(d.today)}</small></div>
      ${summary([["Продажі",cash(t.sales)],["Витрати",cash(t.cost)],["Результат",cash(t.result),"Маржа "+pct(t.margin),t.result<0?"dc-negative":"dc-highlight"],
        ["Оплати",cash(t.paid)],["Борг на сьогодні",cash(t.debt),"Аванси "+cash(t.advance)]])}
      <p class="muted">За журналом фінансів, включно з архівом. Результат до звірки витрат попередній. Борг враховує всі попередні періоди.</p>
      <section class="panel"><div class="row"><h2>Контроль проєктів</h2><small>Стан на ${fmt(d.today)} · без архіву</small></div>
        <div class="dc-meters">${metric("active","Активні",c.active)}
        ${metric("attention","Потребують уваги",c.attention,"amber")}
        ${metric("late","Прострочені",c.late,"red")}
        ${metric("verified","Фінансово закрито за період",c.closed,"green")}</div>
        <div class="dc-meters">${strip}</div>
        <div class="dc-foot"><span>Замовлення BAS · ${c.orders||0} на ${cash(c.amount||0)}</span>
          <span>Невідомі оплати · ${c.unknown||0}</span>
          ${d.unlinked==null?"":`<a href="/projects?section=flow&view=orders">Без проєкту · ${d.unlinked}</a>`}
          ${included("supply")?`<button data-risk="supply">Затримки поставок · ${c.delays||0}</button>`:""}</div>
      </section>
      <div class="dc-pair">
        <section class="panel"><h2>Результат за місяцями</h2>
          ${chart||'<p class="muted">Немає операцій за період.</p>'}
          ${d.months.length>6?"<small>Останні 6 місяців із записами</small>":""}</section>
        <section class="panel"><h2>Вік боргу на сьогодні</h2>
          ${d.aging.labels.map((s,i)=>`<div class="dc-month"><span>${esc(s)}</span><div><i class="debt" style="width:${100*d.aging.totals[i]/(t.debt||1)}%"></i></div><b>${cash(d.aging.totals[i])}</b></div>`).join("")}
          <small>Від дати продажу. З них в архіві · ${cash(d.archived.debt||0)}</small></section>
      </div>
      <section class="panel"><h2>Менеджери</h2>
        ${d.managers.length?table(["Менеджер","Активні","До уваги","Продажі","Витрати","Результат","Маржа","Борг"],
        d.managers.map(m=>[`<button class="dc-link" data-lead="${m.id}">${esc(m.name)}</button>`,m.active,m.attention,cash(m.sales),cash(m.cost),tone(m.result),pct(m.margin),cash(m.debt)])):'<p class="muted">Проєктів немає.</p>'}</section>
      <section class="panel" id="dc-projects"><h2>Проєкти · <span id="dc-count"></span></h2>
        <div class="dc-tools"><input type="search" id="dc-q" aria-label="Пошук проєкту" placeholder="Назва, номер або менеджер" value="${esc(search)}">
          <select id="dc-filter" aria-label="Фільтр проєктів">${menu(filters,filter)}</select>
          <button data-risk="">Усі проєкти</button></div><div id="dc-list"></div>
        <small>Пошук і фільтр стану діють на цей список. Excel враховує період і менеджера.</small>
      </section>`;
      list();
      find("#dc-q").oninput=e=>{search=e.target.value;list();};
      find("#dc-filter").onchange=e=>{filter=e.target.value;list();};
      find("#dc-period").onchange=e=>{start=e.target.value;refresh();};
      find("#dc-lead").onchange=e=>{lead=e.target.value;refresh();};
    }
    async function refresh() {
      const current=++seq, params=new URLSearchParams();
      if(start)params.set("start",start);
      if(lead)params.set("lead",lead);
      root.setAttribute("aria-busy","true");
      root.innerHTML='<p role="status">Завантажую фінансові показники…</p>';
      try {
        const result=await api("/finance/director?"+params);
        if(!root.isConnected || current!==seq)return;
        data=result;
        if(!managers)managers=data.managers;
        draw();
      } catch(e) {
        root.innerHTML=`<p role="alert">${esc(e.message)}</p><button data-refresh>Повторити</button>`;
      } finally{root.removeAttribute("aria-busy");}
    }
    root.onclick=e=>{
      const el=e.target.closest("button");
      if(!el)return;
      if(el.hasAttribute("data-refresh")){if(!lead)managers=null;return refresh();}
      if(el.dataset.lead){lead=el.dataset.lead;filter=search="";return refresh();}
      if(el.hasAttribute("data-risk")){
        filter=el.dataset.risk;
        search=find("#dc-q").value="";
        list();
        find("#dc-projects").scrollIntoView({block:"start"});
      }
    };
    await refresh();
  };
})();

