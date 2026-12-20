(() => {
  const get = (id) => document.getElementById(id);
  const dialog = get("documentEditor"),
    fields = get("docFields"),
    frame = get("docPage");
  const pdf = get("docPDF"),
    print = get("docPrint"),
    status = get("docStatus");
  let snapshot,
    persist,
    timer,
    generation = 0,
    controller, dispose, confirmPrices;
  function selectTab(items) {
    get("itemsTab").setAttribute("aria-pressed", String(items));
    get("designTab").setAttribute("aria-pressed", String(!items));
    fields.hidden = items;
    get("docItems").hidden = !items;
  }
  get("itemsTab").onclick = () => selectTab(true);
  get("designTab").onclick = () => selectTab(false);
  // Match the 186 mm print area plus screen padding. Print ignores screen zoom.
  function fitPreview() {
    const root = frame.contentDocument?.documentElement;
    if (!root?.clientWidth) return;
    root.style.setProperty("--preview-scale", Math.min(1, root.clientWidth / 740));
  }
  new ResizeObserver(fitPreview).observe(frame);
  function lock(b) {
    pdf.disabled = print.disabled = b;
  }
  function cancel() {
    clearTimeout(timer);
    controller?.abort();
    generation++;
  }
  function update(delay = 0) {
    cancel();
    const version = generation;
    lock(true);
    status.textContent = "Оновлюємо перегляд…";
    timer = setTimeout(async () => {
      try {
        const r = await request("html");
        const html = await r.text();
        if (version !== generation) return;
        frame.onload = () => {
          if (version !== generation) return;
          fitPreview();
          lock(false);
          status.textContent = "Для клієнта · Без закупівельних цін і прибутку";
        };
        frame.srcdoc = html;
      } catch (e) {
        if (version === generation) {
          frame.removeAttribute("srcdoc");
          status.textContent = e.message;
        }
      }
    }, delay);
  }
  async function request(fmt) {
    controller = new AbortController();
    const r = await fetch("/api/export-kp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...snapshot, fmt }),
      signal: controller.signal,
    });
    if (!r.ok)
      throw Error(
        (await r.json().catch(() => ({}))).message ||
          "Не вдалося сформувати документ",
      );
    return r;
  }
  window.previewQuote = (payload, save, mountItems, zeroOk) => {
    confirmPrices = zeroOk;
    selectTab(true);
    snapshot = payload;
    persist = save;
    if (!snapshot.number.trim()) {
      const now = new Date(),
        pad = (n) => String(n).padStart(2, "0");
      snapshot.number =
        pad(now.getDate()) +
        pad(now.getMonth() + 1) +
        "-" +
        pad(now.getHours()) +
        pad(now.getMinutes());
    }
    fields.reset();
    for (const el of fields.elements)
      if (typeof payload.design?.[el.name] === "string")
        el.value = payload.design[el.name];
    snapshot.design = Object.fromEntries(new FormData(fields));
    dispose = mountItems((items) => {
      snapshot.items = items;
      update(320);
    });
    dialog.showModal();
    update();
  };
  fields.onsubmit = (e) => e.preventDefault();
  fields.oninput = () => {
    snapshot.design = Object.fromEntries(new FormData(fields));
    persist(snapshot.design);
    update(320);
  };
  get("docClose").onclick = () => dialog.close();
  dialog.onclose = () => {
    cancel();
    dispose?.();
    dispose = null;
    frame.onload = null;
    frame.removeAttribute("srcdoc");
  };
  print.onclick = () => { if (confirmPrices()) frame.contentWindow.print(); };
  pdf.onclick = async () => {
    if (!confirmPrices()) return;
    const version = generation;
    pdf.disabled = true;
    status.textContent = "Створюємо PDF…";
    try {
      const blob = await (await request("pdf")).blob();
      if (version !== generation) return;
      if (blob.type !== "application/pdf")
        throw Error("PDF недоступний. Скористайтеся друком.");
      const url = URL.createObjectURL(blob),
        a = document.createElement("a");
      a.href = url;
      a.download =
        "KP-" + snapshot.number.replace(/[^А-Яа-яІіЇїЄє\w.-]/g, "-") + ".pdf";
      dialog.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      status.textContent = "PDF сформовано";
    } catch (e) {
      if (version === generation) status.textContent = e.message;
    } finally {
      if (version === generation) pdf.disabled = false;
    }
  };
})();
