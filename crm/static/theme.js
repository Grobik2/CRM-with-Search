/* Тема CVIT: світла (за замовчуванням) або темна. Підключається в <head> БЕЗ defer, щоб не було спалаху. */
(function () {
  var KEY = "cvit_theme";
  function get() {
    try { return localStorage.getItem(KEY) || "light"; } catch (e) { return "light"; }
  }
  function apply(t) {
    document.documentElement.setAttribute("data-theme", t === "light" ? "light" : "dark");
    var m = document.querySelector('meta[name="theme-color"]');
    if (m) m.setAttribute("content", t === "light" ? "#f5f6fc" : "#101425");
  }
  apply(get());
  window.cvitTheme = {
    get: get,
    set: function (t) { try { localStorage.setItem(KEY, t); } catch (e) {} apply(t); },
    toggle: function () { var t = get() === "light" ? "dark" : "light"; this.set(t); return t; },
  };
  // інші вкладки підхоплюють зміну одразу
  window.addEventListener("storage", function (e) { if (e.key === KEY) apply(get()); });
})();

// Shared feedback for user actions. Background polling stays silent.
(() => {
  let progress, pending = 0, timer;
  function busy() {
    if (++pending === 1) {
      timer = setTimeout(() => {
        progress = document.createElement("div");
        progress.className = "cv-progress";
        progress.setAttribute("role", "progressbar");
        progress.setAttribute("aria-label", "Завантаження");
        document.body.append(progress);
      }, 220);
    }
    let ended = false;
    return () => {
      if (ended) return;
      ended = true;
      if (--pending === 0) {
        clearTimeout(timer);
        progress?.remove();
        progress = null;
      }
    };
  }
  function notify(message, kind = "info") {
    const parent = document.querySelector("dialog[open]") || document.body;
    let stack = parent.querySelector(":scope > .cv-notices");
    if (!stack) {
      stack = document.createElement("div");
      stack.className = "cv-notices";
      parent.append(stack);
    }
    const notice = document.createElement("div");
    notice.className = "cv-notice";
    notice.dataset.kind = kind;
    notice.setAttribute("role", kind === "error" ? "alert" : "status");
    const label = document.createElement("span");
    label.textContent = message;
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "×";
    close.setAttribute("aria-label", "Закрити повідомлення");
    notice.append(label, close);
    let timeout;
    const dismiss = () => {
      clearTimeout(timeout);
      notice.remove();
      if (!stack.childElementCount) stack.remove();
    };
    const resume = () => {
      clearTimeout(timeout);
      timeout = setTimeout(dismiss, kind === "error" ? 9000 : 4500);
    };
    close.onclick = dismiss;
    notice.onmouseenter = close.onfocus = () => clearTimeout(timeout);
    notice.onmouseleave = close.onblur = () => {
      if (!notice.matches(":hover,:focus-within")) resume();
    };
    stack.append(notice);
    while (stack.childElementCount > 3) stack.firstElementChild.remove();
    resume();
  }
  window.cvitUI = { busy, notify };
})();
