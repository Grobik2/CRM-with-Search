/* Тема CVIT: світла (за замовчуванням) або темна. Підключається в <head> БЕЗ defer, щоб не було спалаху. */
(function () {
  var KEY = "cvit_theme";
  function get() {
    try { return localStorage.getItem(KEY) || "light"; } catch (e) { return "light"; }
  }
  function apply(t) {
    document.documentElement.setAttribute("data-theme", t === "light" ? "light" : "dark");
    var m = document.querySelector('meta[name="theme-color"]');
    if (m) m.setAttribute("content", t === "light" ? "#f3f6fb" : "#070d18");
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
