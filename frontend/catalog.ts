import { createApp, h, ref, shallowRef } from "vue";
type Offer = {
  name: string;
  sku: string;
  site: string;
  stock: string;
  stock_state: "out" | "available" | "low" | "unknown";
  price: number;
  price_cents: number;
  delta_cents: number | null;
  model: string;
  best: boolean;
  available: boolean;
  url: string;
};
type Tools = {
  search: (q: string) => void;
  cards: (rows: Offer[]) => void;
  chosen: () => Set<string>;
  pick: (row: Offer, picked: boolean) => void;
  key: (row: Offer) => string;
  action: (action: string, p: Offer, b: HTMLButtonElement) => void;
};
const fmt = new Intl.NumberFormat("uk-UA", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const price = (cents: number) => fmt.format(cents / 100) + " ₴";
const labels = {
  out: "Немає",
  available: "У наявності",
  low: "Мало",
  unknown: "Уточнити",
};
function mount(t: Tools) {
  const rows = shallowRef<Offer[]>([]),
    cards = ref(false),
    recent = ref<string[]>([]),
    picked = shallowRef(new Set<string>());
  let storageKey = "";
  const ready = fetch("/crm/api/me")
    .then(async (response) => {
      if (!response.ok) return;
      const me = await response.json();
      if (!Number.isInteger(me.id)) return;
      storageKey = "cvit.search.recent." + me.id;
      const saved = JSON.parse(localStorage.getItem(storageKey) || "[]");
      if (Array.isArray(saved))
        recent.value = saved
          .filter((s) => typeof s === "string" && s.length <= 160)
          .slice(0, 8);
    })
    .catch(() => {});
  function store(values: string[]) {
    recent.value = values;
    try {
      if (storageKey) {
        if (values.length)
          localStorage.setItem(storageKey, JSON.stringify(values));
        else localStorage.removeItem(storageKey);
      }
    } catch {}
  }
  function remember(q: string) {
    if (!q || q.length > 160) return;
    ready.then(() =>
      store(
        [
          q,
          ...recent.value.filter((s) => s.toLowerCase() !== q.toLowerCase()),
        ].slice(0, 8),
      ),
    );
  }
  const button = (text: string, fn: (e: MouseEvent) => void, attrs = {}) =>
    h("button", { type: "button", onClick: fn, ...attrs }, text);
  createApp({
    render: () =>
      recent.value.length
        ? h("div", { class: "cat-recent" }, [
            h("small", "Останні запити"),
            ...recent.value.map((q) =>
              button(q, () => t.search(q), { key: q, title: q }),
            ),
            button("Очистити", () => store([]), {
              "aria-label": "Очистити історію пошуку",
              class: "cat-clear",
            }),
          ])
        : null,
  }).mount("#catalog-recent");
  function switchMode(value: boolean) {
    cards.value = value;
    picked.value = t.chosen();
    t.cards(value ? rows.value : []);
  }
  function item(p: Offer) {
    const action = (name: string, label: string) =>
      button(label, (e) =>
        t.action(name, p, e.currentTarget as HTMLButtonElement),
      );
    const stock = p.stock_state || "unknown";
    return h("div", { class: ["cat-offer", p.best ? "cat-best" : ""] }, [
      h("label", { class: "cat-pick" }, [
        h("input", {
          type: "checkbox",
          checked: picked.value.has(t.key(p)),
          "aria-label": "До КП · " + p.site + " · " + p.name,
          onChange: (e: Event) => {
            t.pick(p, (e.target as HTMLInputElement).checked);
            picked.value = t.chosen();
          },
        }),
        h("span", [
          h("strong", p.site || "Постачальник"),
          h("small", p.sku || "Без артикулу"),
        ]),
      ]),
      h("div", { class: "cat-product" }, [
        button(p.name || "Картка", (e) =>
          t.action("card", p, e.currentTarget as HTMLButtonElement),
        ),
        /^https?:\/\//i.test(p.url)
          ? h("a", { href: p.url, target: "_blank", rel: "noopener" }, "Сайт ↗")
          : null,
      ]),
      h("div", { class: "cat-stock" }, [
        h("span", { class: stock }, labels[stock]),
        p.stock && p.stock.toLowerCase() !== labels[stock].toLowerCase()
          ? h("small", p.stock)
          : null,
      ]),
      h("div", { class: "cat-price" }, [
        h("strong", p.price_cents > 0 ? price(p.price_cents) : "Без ціни"),
        p.best
          ? h("small", "Найнижча в наявності")
          : p.delta_cents != null
            ? h("small", "+ " + price(p.delta_cents))
            : null,
      ]),
      h("div", { class: "cat-actions" }, [
        p.price > 0 ? action("estimate", "＋ До проєкту") : null,
        p.sku && p.site ? action("history", "Історія цін") : null,
        action("copy", "Копіювати для клієнта"),
        action("chat", "У чат"),
      ]),
    ]);
  }
  function group(list: Offer[]) {
    const sites = new Set(list.map((x) => x.site)).size;
    const count = list.filter((x) => x.available).length;
    return h("section", { class: "cat-group" }, [
      list.length > 1
        ? h("div", { class: "offer-heading" }, [
            h("strong", list[0].model),
            h("span", "Постачальників · " + sites),
            h("span", "У наявності · " + count + " з " + list.length),
          ])
        : null,
      ...list.map(item),
    ]);
  }
  createApp({
    render() {
      if (!rows.value.length) return null;
      const groups: Offer[][] = [];
      for (const row of rows.value) {
        const last = groups[groups.length - 1];
        if (last && row.model && row.model === last[0].model) last.push(row);
        else groups.push([row]);
      }
      return h("div", { class: "cat-view" }, [
        h("div", { class: "cat-tools" }, [
          h("div", [
            button("Порівняння", () => switchMode(false), {
              "aria-pressed": !cards.value,
            }),
            button("Картки", () => switchMode(true), {
              "aria-pressed": cards.value,
            }),
          ]),
          h(
            "small",
            "Ціни з прайсів за одиницю. Різниця від найнижчої доступної ціни в межах моделі.",
          ),
        ]),
        !cards.value
          ? [
              h(
                "div",
                { class: "cat-cols" },
                ["До КП · Постачальник", "Товар", "Наявність", "Ціна"].map(
                  (s) => h("span", s),
                ),
              ),
              ...groups.map(group),
            ]
          : null,
      ]);
    },
  }).mount("#catalog-comparison");
  return {
    show(list: Offer[], q: string) {
      rows.value = list;
      remember(q);
      switchMode(cards.value);
    },
    hide() {
      rows.value = [];
    },
    sync() {
      picked.value = t.chosen();
    },
  };
}
Object.assign(window, { mountCatalog: mount });
