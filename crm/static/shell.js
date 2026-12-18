/* Спільне бічне меню CVIT. Підключається на кожній сторінці:
   <link rel="stylesheet" href="/crm/static/shell.css"><script src="/crm/static/shell.js" defer></script> */
(function () {
  const PICK_KEY = "cvit_picked_v2";
  const MAIN = [
    { href: "/crm/", match: /^\/crm\/?$/, ic: "📋", label: "Задачі", short: "Задачі" },
    { href: "/search", match: /^\/search\/?$/, ic: "🔍", label: "Пошук товарів", short: "Пошук" },
    { href: "/excel", match: /^\/excel\/?$/, ic: "📊", label: "Проєкт з Excel", short: "Excel" },
    { href: "/proposal", match: /^\/proposal\/?$/, ic: "🧾", label: "Створити пропозицію", short: "КП", badge: true },
  ];
  const MORE = [
    { href: "/bulk", match: /^\/bulk\/?$/, ic: "⚡", label: "Масовий пошук" },
    { href: "/nomenclature", match: /^\/nomenclature\/?$/, ic: "📚", label: "Номенклатура" },
    { href: "/portals", match: /^\/portals\/?$/, ic: "🏢", label: "Кабінети постачальників", admin: true },
    { href: "/templates", match: /^\/templates\/?$/, ic: "🗂️", label: "Шаблони КП", admin: true },
    { href: "/admin", match: /^\/admin\/?$/, ic: "⚙️", label: "Прайси (адмін)", admin: true },
  ];
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const path = location.pathname;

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
    const n = pickCount();
    const item = (x, cls = "") => `<a class="sb-item ${cls} ${x.match.test(path) ? "active" : ""}" href="${x.href}">
        <span class="ic">${x.ic}</span><span>${x.label}</span>${x.badge && n ? `<span class="sb-badge" data-pick-badge>${n}</span>` : ""}</a>`;
    const av = me.avatar_url
      ? `<img class="sb-av" src="/crm/${esc(me.avatar_url)}" alt="">`
      : `<span class="sb-av">${esc(initials(me.name))}</span>`;
    const sb = document.createElement("aside");
    sb.className = "cvit-sb";
    sb.innerHTML = `
      <a class="sb-brand" href="/crm/"><div class="sb-logo">C</div><div><div class="sb-name">CVIT <span>CRM</span></div><div class="sb-sub">ЦВіТ · робочий простір</div></div></a>
      <nav class="sb-nav">
        ${MAIN.map(x => item(x)).join("")}
        <div class="sb-sec">Ще</div>
        ${MORE.filter(x => !x.admin || me.role === "admin").map(x => item(x, "small")).join("")}
      </nav>
      <button type="button" class="sb-theme" title="Перемкнути світлу / темну тему"></button>
      <div class="sb-user" title="Мій профіль і фото">${av}
        <div style="min-width:0"><div class="sb-u-nm">${esc(me.name)}</div><div class="sb-u-rl">${me.role === "admin" ? "Адміністратор" : "Співробітник"}</div></div>
        <button class="sb-out" title="Вийти">⏻</button>
      </div>`;
    document.body.prepend(sb);
    const bd = document.createElement("div");
    bd.className = "cvit-sb-backdrop";
    sb.after(bd);
    bd.onclick = () => sb.classList.remove("open");

    const tb = document.createElement("div");
    tb.className = "cvit-tabbar";
    tb.innerHTML = MAIN.map(x => `<a href="${x.href}" class="${x.match.test(path) ? "on" : ""}"><span class="ic">${x.ic}</span>${x.short}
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
  }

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
    const n = pickCount();
    document.querySelectorAll("[data-pick-badge]").forEach(b => { b.textContent = n; b.style.display = n ? "" : "none"; });
    if (n && !document.querySelector("[data-pick-badge]")) load();
  }

  window.cvitShell = { refresh: load, hide, updateBadge };
  window.addEventListener("storage", e => { if (e.key === PICK_KEY) updateBadge(); });
  // кошик змінюється на цій же сторінці — перевіряємо зрідка
  setInterval(updateBadge, 1500);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load); else load();
})();
