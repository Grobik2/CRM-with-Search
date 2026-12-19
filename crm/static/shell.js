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
    { href: "/crm/", label: "Огляд", short: "Огляд", home: true },
    { href: "/crm/?view=board", match: /^\/crm\/?$/, ic: "📋", label: "Задачі", short: "Задачі" },
    { href: "/search", match: /^\/search\/?$/, ic: "🔍", label: "Пошук товарів", short: "Пошук" },
    { href: "/excel", match: /^\/excel\/?$/, ic: "📊", label: "Проєкт з Excel", short: "Excel" },
    { href: "/proposal", match: /^\/proposal\/?$/, ic: "🧾", label: "Пропозиція", short: "КП", badge: true },
  ];
  MAIN.push({href:"/projects",match:/^\/projects\/?$/, label:"Проєкти",short:"Проєкти"});
  paths.splice(5,0,"M3 6h7l2 3h9v11H3z M7 13h10 M7 16h6");
  MAIN.splice(2,0,{href:"/projects?chat",label:"Чати",short:"Чати"});
  paths.splice(2,0,"M5 18l-2 3V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H5z M7 9h10 M7 13h6");
  const MORE = [
    { href: "/bulk", match: /^\/bulk\/?$/, ic: "⚡", label: "Масовий пошук" },
    { href: "/nomenclature", match: /^\/nomenclature\/?$/, ic: "📚", label: "Номенклатура" },
    { href: "/portals", match: /^\/portals\/?$/, ic: "🏢", label: "Кабінети постачальників", admin: true },
    { href: "/templates", match: /^\/templates\/?$/, ic: "🗂️", label: "Шаблони КП", admin: true },
    { href: "/admin", match: /^\/admin\/?$/, ic: "⚙️", label: "Прайси (адмін)", admin: true },
  ];
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const path = location.pathname;
  const board = new URLSearchParams(location.search).get("view") === "board";
  function current(item) {
    if(item.href.startsWith("/projects"))return /^\/projects\/?$/.test(path)&&new URLSearchParams(location.search).has("chat")===item.href.includes("?");
    if (item.home) return /^\/crm\/?$/.test(path) && !board;
    return item.match.test(path) && (item !== MAIN[1] || board);
  }

  function pickCount() {
    try { return Object.keys(JSON.parse(localStorage.getItem(PICK_KEY) || "{}")).length; } catch (e) { return 0; }
  }
  function initials(n) {
    const p = String(n || "?").replace(/[^\p{L}\s]/gu, " ").trim().split(/\s+/);
    return ((p[0] || "?")[0] + (p[1] ? p[1][0] : "")).toUpperCase();
  }

  function render(me) {
    if (document.querySelector(".cvit-sb")) document.querySelector(".cvit-sb").remove();
    if (document.querySelector(".cvit-tabbar")) document.querySelector(".cvit-tabbar").remove();
    if (document.querySelector(".cvit-sb-backdrop")) document.querySelector(".cvit-sb-backdrop").remove();
    const tech = me.role === "installer";
    document.body.classList.toggle("crew",tech);
    const nav = MAIN.filter(x=>!tech || x.home || x.href.includes("board") || x.href.startsWith("/projects"));
    const n = tech ? 0 : pickCount();
    const item = (x, cls = "") => `<a class="sb-item ${cls} ${current(x) ? "active" : ""}" href="${x.href}">
        <span class="ic">${icon(x)}</span><span>${x.label}</span>${x.badge && n ? `<span class="sb-badge" data-pick-badge>${n}</span>` : ""}</a>`;
    const av = me.avatar_url
      ? `<img class="sb-av" src="/crm/${esc(me.avatar_url)}" alt="">`
      : `<span class="sb-av">${esc(initials(me.name))}</span>`;
    const sb = document.createElement("aside");
    sb.className = "cvit-sb";
    sb.innerHTML = `
      <a class="sb-brand" href="/crm/"><div class="sb-logo">C</div><div><div class="sb-name">CVIT <span>CRM</span></div><div class="sb-sub">Робочий простір</div></div></a>
      <nav class="sb-nav">
        ${nav.map(x => item(x)).join("")}
        ${tech ? "" : '<div class="sb-sec">Інструменти</div>'}
        ${MORE.filter(x => !tech && (!x.admin || me.role === "admin")).map(x => item(x, "small")).join("")}
      </nav>
      <button type="button" class="sb-theme" title="Перемкнути світлу / темну тему"></button>
      <div class="sb-user" title="Мій профіль і фото">${av}
        <div style="min-width:0"><div class="sb-u-nm">${esc(me.name)}</div><div class="sb-u-rl">${me.role === "admin" ? "Адміністратор" : tech ? "Монтажник" : "Менеджер"}</div></div>
        <button class="sb-out" title="Вийти">⏻</button>
      </div>`;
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
    if (document.hidden || !document.querySelector(".cvit-sb") || location.pathname==="/projects") return;
    try {
      const r=await fetch("/api/projects/chat");
      if(r.ok) showUnread(Object.values(await r.json()).reduce((a,b)=>a+b,0));
    } catch {}
  }
  setInterval(refreshUnread,20000);
  async function load() {
    try {
      const r = await fetch("/crm/api/me", { credentials: "same-origin" });
      if (!r.ok) { hide(); return; }
      render(await r.json());
    } catch (e) { hide(); }
  }
  function hide() {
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
  const scope = modal || document;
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
