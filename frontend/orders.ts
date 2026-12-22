import { createApp, h, ref, computed, type App } from "vue";

type Order = {
  id: number;
  vendor: string;
  project: string;
  status: number;
  total: number;
  open_total: number;
  tracking?: string;
  eta?: string;
  late: boolean;
  posted: boolean;
  partial: boolean;
  draft?: number[];
  changed: boolean;
  lines: { name: string; sku: string }[];
};
type Data = { states: string[]; orders: Order[] };
type Filter = { q: string; status: string; selected: number };

class PurchaseList extends HTMLElement {
  app?: App;
  disconnectedCallback() {
    this.app?.unmount();
  }
}
customElements.define("cvit-orders", PurchaseList);

function mountOrders(
  host: PurchaseList,
  data: Data,
  initial: Filter,
  choose: (id: number) => boolean,
  money: (n: number) => string,
) {
  const q = ref(initial.q),
    status = ref(initial.status),
    selected = ref(initial.selected);
  const revision = ref(0);
  const active = data.orders.filter((o) => o.status !== 4 && !o.posted);
  const attention = (o: Order) =>
    o.status !== 4 &&
    !o.posted &&
    (o.changed || o.late || o.partial || !!o.draft || o.status === 3);
  const pending = (o: Order) =>
    o.status !== 4 && !o.posted && (!!o.draft || o.partial || o.status === 3);
  const metrics: [string, string, number][] = [
    ["", "Усі", data.orders.length],
    ["0", "Чернетки", active.filter((o) => o.status === 0).length],
    [
      "transit",
      "Очікуємо",
      active.filter((o) => [1, 2].includes(o.status)).length,
    ],
    ["pending", "Приймання", active.filter(pending).length],
    ["action", "Потребують уваги", active.filter(attention).length],
  ];
  const filtered = computed(() => {
    void revision.value;
    const term = q.value.trim().toLowerCase().replace(/\s+/g, "");
    const key = status.value;
    return data.orders.filter((o) => {
      const match =
        key === "" ||
        (key === "late"
          ? o.late
          : key === "pending"
            ? pending(o)
            : key === "action"
              ? attention(o)
              : key === "transit"
                ? [1, 2].includes(o.status)
                : o.status === Number(key));
      return (
        match &&
        (!term ||
          [
            String(o.id),
            o.vendor,
            o.project,
            o.tracking,
            ...o.lines.flatMap((x) => [x.name, x.sku]),
          ].some((v) => v?.toLowerCase().replace(/\s+/g, "").includes(term)))
      );
    });
  });
  const limit = ref(40);
  function select(id: number) {
    if (id !== selected.value && !choose(id)) return false;
    initial.selected = selected.value = id;
    return true;
  }
  function filter(text: string, key: string) {
    q.value = text;
    status.value = key;
    if (
      !filtered.value.some((o) => o.id === selected.value) &&
      !select(filtered.value[0]?.id || 0)
    ) {
      q.value = initial.q;
      status.value = initial.status;
      return;
    }
    initial.q = text;
    initial.status = key;
    limit.value = 40;
  }
  const first =
    filtered.value.find((o) => o.id === initial.selected) || filtered.value[0];
  initial.selected = selected.value = first?.id || 0;
  choose(selected.value);
  host.app = createApp({
    render() {
      return h("div", { class: "po-browser" }, [
        h(
          "div",
          { class: "po-kpis" },
          metrics.map(([key, label, count]) =>
            h(
              "button",
              {
                type: "button",
                "aria-pressed": status.value === key,
                onClick: () => filter(q.value, key),
              },
              [h("span", label), h("b", count)],
            ),
          ),
        ),
        h("div", { class: "po-tools" }, [
          h("input", {
            id: "supplierQ",
            type: "search",
            placeholder: "Постачальник, проєкт, ТТН або товар",
            "aria-label": "Пошук закупівель",
            value: q.value,
            onInput: (e: Event) =>
              filter((e.target as HTMLInputElement).value, status.value),
          }),
          h(
            "select",
            {
              id: "shipment",
              "aria-label": "Статус закупівлі",
              value: status.value,
              onChange: (e: Event) =>
                filter(q.value, (e.target as HTMLSelectElement).value),
            },
            [
              ["", "Усі статуси"],
              ["action", "Потребують уваги"],
              ["late", "Прострочені"],
              ["pending", "Приймання"],
              ["transit", "Очікуємо"],
              ...data.states.map((s, i) => [String(i), s]),
            ].map(([value, label]) => h("option", { value }, label)),
          ),
          h("div", { class: "po-open" }, [
            h("small", "Залишилось отримати"),
            h(
              "strong",
              money(
                filtered.value.reduce(
                  (sum, o) => sum + (o.status === 4 ? 0 : o.open_total),
                  0,
                ),
              ),
            ),
          ]),
        ]),
        h("div", { class: "po-list" }, [
          ...filtered.value.slice(0, limit.value).map((o) =>
            h(
              "button",
              {
                key: o.id,
                type: "button",
                class: "po-item",
                "aria-pressed": selected.value === o.id,
                onClick: () => {
                  if (select(o.id) && matchMedia("(max-width:800px)").matches)
                    document
                      .getElementById("shipments")
                      ?.scrollIntoView({ block: "start" });
                },
              },
              [
                h("span", { class: "po-pair" }, [
                  h("strong", o.vendor),
                  h("b", money(o.total)),
                ]),
                h("small", "#" + o.id + " · " + o.project),
                h("span", { class: "po-pair" }, [
                  h(
                    "span",
                    { class: "po-tag st" + o.status },
                    o.draft
                      ? "Підрахунок"
                      : o.partial
                        ? "Частково"
                        : o.posted
                          ? "На складі"
                          : data.states[o.status],
                  ),
                  h(
                    "small",
                    { class: o.late ? "po-danger" : "" },
                    o.late
                      ? "Прострочено"
                      : o.changed && o.status !== 4
                        ? "Зміни в КП"
                        : o.eta || "",
                  ),
                ]),
                o.tracking ? h("small", "ТТН " + o.tracking) : null,
              ],
            ),
          ),
          filtered.value.length > limit.value
            ? h("button", { onClick: () => (limit.value += 40) }, "Показати ще")
            : null,
          !filtered.value.length
            ? h("p", { class: "muted" }, "Закупівель за цим запитом немає")
            : null,
        ]),
      ]);
    },
  });
  host.app.mount(host);
  return () => revision.value++;
}
Object.assign(window, { mountOrders });
