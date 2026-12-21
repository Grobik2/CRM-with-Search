(() => {
  const $ = id => document.getElementById(id);
  const form = $("editor"), dialog = $("entry"), field = name => form.elements.namedItem(name);
  const now = new Date(), pad = x => String(x).padStart(2,"0");
  const current = now.getFullYear()+"-"+pad(now.getMonth()+1);
  const api = "/crm/api/service-reports/";
  let report, period, code, editing, kind, locked, busy = false;
  const selectors = ["month","year","template","archive"];
  const money = sum => Number(sum/100n).toLocaleString("uk-UA")+","+pad(sum%100n)+" грн";
  function amount(x) {
    const cents = BigInt(Math.round(Number(x.price)*100));
    const units = BigInt(Math.round(Number(x.qty)*1000));
    return (cents*units+500n)/1000n;
  }
  function status(text, warn=false) {
    $("status").textContent = text;
    $("status").classList.toggle("warn",warn);
  }
  function block(on) {
    busy = on;
    for (const k of selectors) $(k).disabled = on;
    document.querySelectorAll("main button,dialog button").forEach(b=>b.disabled=on);
    $("excel").disabled = on || !$("report").offsetWidth || !report?.lines.length;
  }
  async function request(path, options={}, file=false) {
    const r = await fetch(api+path, {cache:"no-store",...options});
    if (!r.ok) {
      const detail = (await r.json().catch(()=>({}))).detail;
      throw Error(typeof detail==="string" ? detail : "Перевірте поля звіту й дату позиції.");
    }
    return file ? r.blob() : r.json();
  }
  function node(tag,text,cls="") {
    const el = document.createElement(tag);
    el.className=cls;
    el.textContent=text;
    return el;
  }
  function display() {
    let total=0n;
    for(const group of ["work","goods"]) {
      const box=$(group);
      box.replaceChildren();
      let subtotal=0n;
      const rows=report.lines.map((x,i)=>({x,i})).filter(r=>r.x.kind===group)
        .sort((a,b)=>a.x.day.localeCompare(b.x.day));
      for(const {x,i} of rows) {
        const row=node("div","","line"), sum=amount(x);
        subtotal+=sum;
        const place=node("div",x.day.split("-").reverse().join("."));
        place.append(node("span",x.store,"detail"));
        const label=node("div","");
        label.append(node("b",x.name),node("span",x.note,"detail"));
        const count=node("div",Number(x.qty).toLocaleString("uk-UA")+" "+x.unit);
        count.append(node("span","× "+money(amount({...x,qty:1})),"detail"));
        row.append(place,label,count,node("b",money(sum),"amount"));
        if(!locked) {
          const buttons=node("div","","buttons");
          const edit=node("button","Змінити"), remove=node("button","Видалити","danger");
          edit.onclick=()=>open(group,i);
          remove.onclick=()=>{
            if(confirm("Видалити позицію «"+x.name+"»?")) save(report.lines.filter((_,j)=>j!==i));
          };
          buttons.append(edit,remove);
          row.append(buttons);
        }
        box.append(row);
      }
      if(!rows.length) box.append(node("p",group==="work"?"За цей місяць ще немає робіт.":"За цей місяць ще немає товарів.","empty"));
      $(group+"Sum").textContent=money(subtotal);
      total+=subtotal;
    }
    $("total").textContent=money(total);
    $("report").hidden=false;
    document.querySelectorAll("[data-add]").forEach(b=>b.hidden=locked);
    status(locked?"Тільки перегляд":report.version?"Звіт збережено":"Новий звіт · кожна позиція зберігається окремо");
  }
  async function load(nextPeriod,nextCode) {
    block(true);
    $("report").hidden=true;
    status("Завантаження…");
    try {
      const opts=await request(nextPeriod);
      const keys=Object.keys(opts.templates);
      if(!keys.includes(nextCode)) nextCode=keys[0];
      $("template").replaceChildren(...keys.map(k=>new Option(opts.templates[k],k)));
      $("template").value=nextCode;
      $("year").value=nextPeriod.slice(0,4);
      $("month").value=nextPeriod.slice(5);
      $("archive").replaceChildren(new Option("Збережені звіти ("+opts.history.length+")",""),
        ...opts.history.map(x=>new Option(x.title,x.period+"/"+x.code)));
      const data=await request(nextPeriod+"/"+nextCode);
      period=nextPeriod; code=nextCode; report=data; locked=opts.readonly;
      history.replaceState(null,"","#"+period+"/"+code);
      display();
    } catch(e) { status(e.message,true); }
    finally {block(false);}
  }
  function preview() {
    const x=Object.fromEntries(new FormData(form));
    $("preview").textContent=field("price").validity.valid && field("qty").validity.valid ? money(amount(x)) : "";
  }
  function open(group,i=-1) {
    kind=group; editing=i;
    form.reset();
    $("error").textContent="";
    $("context").textContent=$("template").selectedOptions[0].text;
    $("caption").textContent=(i<0?"Додати":"Змінити")+(kind==="work"?" роботу":" товар");
    const day=field("day");
    day.min=period+"-01";
    day.max=period+"-"+new Date(+period.slice(0,4),+period.slice(5),0).getDate();
    day.value=period===current?period+"-"+pad(now.getDate()):day.min;
    field("unit").value=group==="work"?"послуга":"шт.";
    $("stores").replaceChildren(...[...new Set(report.lines.map(x=>x.store).filter(Boolean))].map(s=>new Option(s,s)));
    if(i>=0) for(const [k,v] of Object.entries(report.lines[i])) if(field(k)) field(k).value=v;
    preview();
    dialog.showModal();
  }
  async function save(lines) {
    if(busy) return;
    block(true);
    try {
      const first=!report.version;
      report=await request(period+"/"+code,{method:"PUT",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({version:report.version,lines})});
      if(first) {
        $("archive").add(new Option($("template").selectedOptions[0].text,period+"/"+code),1);
        $("archive").options[0].text="Збережені звіти ("+($("archive").length-1)+")";
      }
      dialog.close();
      display();
    } catch(e) {
      if(dialog.open) $("error").textContent=e.message;
      else status(e.message,true);
    } finally {block(false);}
  }
  form.oninput=preview;
  form.onsubmit=e=>{
    e.preventDefault();
    const lines=report.lines.slice();
    lines[editing<0?lines.length:editing]={kind,...Object.fromEntries(new FormData(form))};
    save(lines);
  };
  dialog.oncancel=e=>{if(busy)e.preventDefault();};
  $("cancel").onclick=()=>dialog.close();
  document.querySelectorAll("[data-add]").forEach(b=>b.onclick=()=>open(b.dataset.add));
  $("excel").onclick=async()=>{
    block(true);
    try {
      const blob=await request(period+"/"+code+"/excel?version="+report.version,{},true);
      const a=document.createElement("a");
      a.download=$("template").selectedOptions[0].text+".xlsx";
      a.href=URL.createObjectURL(blob);
      a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    } catch(e){status(e.message,true);}
    finally{block(false);}
  };
  for(let m=0;m<12;m++) $("month").add(new Option(new Date(2026,m,1).toLocaleString("uk-UA",{month:"long"}),pad(m+1)));
  for(let y=2000;y<=2099;y++) $("year").add(new Option(y,y));
  for(const k of selectors.slice(0,3)) $(k).onchange=()=>load($("year").value+"-"+$("month").value,$("template").value);
  $("archive").onchange=()=>{if($("archive").value) load(...$("archive").value.split("/"));};
  const [start,id]=location.hash.slice(1).split("/");
  load(/^20\d\d-(0[1-9]|1[0-2])$/.test(start)?start:current,id);
})();
