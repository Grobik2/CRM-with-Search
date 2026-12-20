import { createApp, h, ref, shallowRef } from "vue";
type Partner = {
  ref_key: string;
  name: string;
  code: string;
  edrpou: string;
  ipn: string;
  details?: Record<string, string>;
};
type Reminder = {
  id: number;
  ref: string;
  customer: string;
  due: string;
  body: string;
};
type Note = Reminder & {
  done: boolean;
  stamp: string;
  by_name: string;
  author: number;
};
type Customer = {
  partner: Partner;
  duplicates: Partner[];
  notes: Note[];
  jobs: { id: number; name: string; stage: string; total: number }[];
  quotes: {
    stamp: string;
    kind: string;
    by_name: string;
    author: number;
    title: string;
    number: string;
    cents: number;
  }[];
  sales: {
    day: string;
    document: string;
    description: string;
    cents: number;
    cost_cents: number | null;
  }[];
  stats: { turnover: number; profit: number | null; covered: number };
};
const url = new URL(location.href),
  params = url.searchParams;
const key = params.get("ref") || "",
  query = ref((params.get("q") || "").slice(0, 200));
const page = ref(
  Math.max(1, Math.min(1e7, Math.trunc(Number(params.get("page"))) || 1)),
);
const limit = ref(
  [25, 50, 100].includes(Number(params.get("limit")))
    ? Number(params.get("limit"))
    : 25,
);
const sort = ref(
  /^-?(code|name|edrpou|ipn)$/.test(params.get("sort") || "")
    ? params.get("sort")!
    : "name",
);
const reminders = shallowRef<Reminder[]>([]),
  only = ref(params.get("view") === "reminders");
const rows = shallowRef<Partner[]>([]),
  total = ref(0),
  busy = ref(false),
  error = ref(""),
  message = ref("");
const card = shallowRef<Customer>(),
  tab = ref(0);
const today = new Date(),
  day = new Date(today.getTime() - today.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 10);
const money = (cents: number | null) =>
  cents === null
    ? "—"
    : (cents / 100).toLocaleString("uk-UA", { maximumFractionDigits: 2 }) +
      " ₴";
const value = (e: Event) => (e.target as HTMLInputElement).value;
const btn = (label: string, fn: () => void, attrs = {}) =>
  h("button", { type: "button", onClick: fn, ...attrs }, label);
const empty = (text: string) => h("p", { class: "cl-empty" }, text);
const initials = (s: string) =>
  h(
    "i",
    { class: "cl-avatar", "aria-hidden": true },
    (s || "?")
      .replace(/[^\p{L}\d]/gu, "")
      .slice(0, 2)
      .toUpperCase(),
  );
function link(id = "") {
  const p = new URLSearchParams({
    q: query.value,
    page: String(page.value),
    limit: String(limit.value),
    sort: sort.value,
  });
  if (only.value) p.set("view", "reminders");
  if (id) p.set("ref", id);
  return "/clients?" + p;
}
async function api<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(
    "/api/projects/client" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  if (response.status === 401) {
    location.assign(
      "/crm/?next=" + encodeURIComponent(location.pathname + location.search),
    );
    throw Error("Потрібно увійти");
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail;
    throw Error(
      typeof detail === "string"
        ? detail
        : "Не вдалося виконати запит. Перевірте дані.",
    );
  }
  return response.json();
}
let serial = 0,
  timer = 0;
async function load() {
  const id = ++serial;
  busy.value = true;
  error.value = "";
  try {
    if (key) {
      const d = await api<Customer>("?ref=" + encodeURIComponent(key));
      if (id !== serial) return;
      card.value = d;
      document.title = d.partner.name + " · Клієнти";
    } else {
      history.replaceState(null, "", link());
      const data = await api<{ rows: Partner[]; total: number }>(
        "/directory?" +
          new URLSearchParams({
            q: query.value,
            page: String(page.value),
            limit: String(limit.value),
            sort: sort.value,
          }),
      );
      if (id !== serial) return;
      if (page.value > 1 && !data.rows.length) {
        page.value = 1;
        void load();
        return;
      }
      rows.value = data.rows;
      total.value = data.total;
    }
  } catch (e) {
    if (id === serial) {
      error.value = (e as Error).message;
      rows.value = [];
      total.value = 0;
    }
  } finally {
    if (id === serial) busy.value = false;
  }
}
function change(delay = 0) {
  clearTimeout(timer);
  serial++;
  busy.value = true;
  rows.value = [];
  timer = window.setTimeout(load, delay);
}
async function save(path: string, data: unknown, form?: HTMLFormElement) {
  if (busy.value) return;
  busy.value = true;
  message.value = error.value = "";
  try {
    await api(path, data);
    form?.reset();
    message.value = "Збережено";
    await load();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
const fields = [
  ["name", "Назва клієнта"],
  ["code", "Код 1С"],
  ["edrpou", "ЄДРПОУ"],
  ["ipn", "ІПН"],
];
function directory() {
  const n = Math.max(1, Math.ceil(total.value / limit.value));
  const noteList = reminders.value.filter((r) =>
    [r.customer, r.body]
      .join(" ")
      .toLowerCase()
      .includes(query.value.trim().toLowerCase()),
  );
  function mode(remind: boolean) {
    only.value = remind;
    query.value = "";
    page.value = 1;
    change();
  }
  return [
    h("div", { class: "cl-head" }, [
      h("div", [h("small", "Довідник 1С / BAS"), h("h1", "Клієнти")]),
      h("div", { class: "cl-switch" }, [
        btn("Усі клієнти", () => mode(false), { "aria-pressed": !only.value }),
        btn("Мої нагадування · " + reminders.value.length, () => mode(true), {
          "aria-pressed": only.value,
        }),
      ]),
    ]),
    h("section", { class: "cl-panel" }, [
      h("div", { class: "cl-tools" }, [
        h("input", {
          type: "search",
          "aria-label": "Пошук клієнтів",
          placeholder: only.value
            ? "Клієнт або текст нагадування"
            : "Назва, код 1С, ЄДРПОУ або ІПН",
          maxlength: 200,
          value: query.value,
          onInput: (e: Event) => {
            query.value = value(e);
            page.value = 1;
            change(230);
          },
        }),
        h(
          "small",
          { role: "status" },
          busy.value
            ? "Завантаження…"
            : "Знайдено · " +
                (only.value ? noteList.length : total.value).toLocaleString(
                  "uk-UA",
                ),
        ),
        !only.value
          ? h(
              "select",
              {
                "aria-label": "Кількість на сторінці",
                value: limit.value,
                onChange: (e: Event) => {
                  limit.value = Number(value(e));
                  page.value = 1;
                  change();
                },
              },
              [25, 50, 100].map((v) => h("option", { value: v }, "По " + v)),
            )
          : null,
      ]),
      only.value
        ? noteList.length
          ? noteList.map((r) =>
              h("a", { class: "cl-record", href: link(r.ref), key: r.id }, [
                h("b", r.customer),
                h(
                  "small",
                  { class: r.due < day ? "late" : "" },
                  (r.due < day
                    ? "Прострочено · "
                    : r.due === day
                      ? "Сьогодні · "
                      : "") + r.due,
                ),
                h("p", r.body),
              ]),
            )
          : empty("Немає нагадувань за цим запитом")
        : [
            h(
              "div",
              { class: "cl-columns" },
              fields.map(([k, title]) =>
                btn(
                  title +
                    (sort.value === k
                      ? " ↑"
                      : sort.value === "-" + k
                        ? " ↓"
                        : ""),
                  () => {
                    sort.value = sort.value === k ? "-" + k : k;
                    page.value = 1;
                    change();
                  },
                ),
              ),
            ),
            ...rows.value.map((p) =>
              h(
                "a",
                { href: link(p.ref_key), class: "cl-row", key: p.ref_key },
                [
                  h("strong", [initials(p.name), p.name || "Без назви"]),
                  ...[p.code, p.edrpou, p.ipn].map((v, i) =>
                    h("span", { "data-label": fields[i + 1][1] }, v || "—"),
                  ),
                  h("b", { "aria-hidden": true }, "›"),
                ],
              ),
            ),
            !busy.value && !rows.value.length && !error.value
              ? empty(
                  query.value
                    ? "Збігів немає. Спробуйте іншу назву або код."
                    : "Довідник порожній. Перевірте завантаження контрагентів із 1С.",
                )
              : null,
            h("footer", [
              btn(
                "← Назад",
                () => {
                  page.value--;
                  change();
                },
                { disabled: busy.value || page.value <= 1 },
              ),
              h("span", page.value + " / " + n),
              btn(
                "Далі →",
                () => {
                  page.value++;
                  change();
                },
                { disabled: busy.value || page.value >= n },
              ),
            ]),
          ],
    ]),
  ];
}
function detail(d: Customer) {
  const p = d.partner;
  const record = (caption: string, text: string, extra?: string) =>
    h("article", { class: "cl-record" }, [
      h("small", caption),
      h("p", text),
      extra ? h("b", extra) : null,
    ]);
  const submit = (text: string) =>
    h("button", { class: "cl-primary", disabled: busy.value }, text);
  const input = (name: string, title: string, attrs = {}) =>
    h("label", [title, h("input", { required: true, name, ...attrs })]);
  const tabs = ["Нотатки", "Проєкти", "КП", "Покупки"];
  const lists = [d.notes, d.jobs, d.quotes, d.sales];
  return [
    h("div", { class: "cl-head" }, [
      h("h1", p.name),
      h("small", "Код 1С · " + (p.code || "—")),
    ]),
    h("div", { class: "cl-profile" }, [
      h("aside", { class: "cl-panel" }, [
        h("h2", "Реквізити"),
        ...[
          ["ЄДРПОУ", p.edrpou],
          ["ІПН", p.ipn],
        ].map(([k, v]) => h("p", [h("small", k + "　"), v || "—"])),
        h("details", [
          h("summary", "Відомості з 1С"),
          ...Object.entries(p.details || {}).map(([k, v]) =>
            h("p", [h("small", k + " · "), String(v)]),
          ),
          !Object.keys(p.details || {}).length
            ? "Немає додаткових даних"
            : null,
        ]),
        d.duplicates.length
          ? h("details", [
              h("summary", "Можливі дублікати · " + d.duplicates.length),
              ...d.duplicates.map((x) =>
                h("a", { class: "cl-record", href: link(x.ref_key) }, [
                  x.name,
                  h("small", " · " + (x.code || x.edrpou || x.ipn || "")),
                ]),
              ),
            ])
          : null,
        h("div", { class: "cl-totals" }, [
          h("small", "Оборот за покупками"),
          h("strong", money(d.stats.turnover)),
          h("small", "Валовий прибуток"),
          h("strong", money(d.stats.profit)),
          h(
            "small",
            `Прибуток за покупками з відомою собівартістю · ${d.stats.covered} із ${d.sales.length}`,
          ),
        ]),
      ]),
      h("section", { class: "cl-panel" }, [
        h(
          "nav",
          { class: "cl-switch" },
          tabs.map((name, i) =>
            btn(
              name + " · " + lists[i].length,
              () => {
                tab.value = i;
                message.value = "";
              },
              { "aria-pressed": i === tab.value },
            ),
          ),
        ),
        h("div", { hidden: tab.value !== 0 }, [
          h(
            "form",
            {
              onSubmit: (e: Event) => {
                e.preventDefault();
                const f = e.target as HTMLFormElement,
                  a = new FormData(f);
                save(
                  "/notes",
                  { ref: key, body: a.get("body"), due: a.get("due") || null },
                  f,
                );
              },
            },
            [
              h("textarea", {
                required: true,
                name: "body",
                maxlength: 2000,
                placeholder: "Про що домовились із клієнтом?",
                "aria-label": "Нотатка",
              }),
              h("div", { class: "cl-tools" }, [
                input("due", "Нагадати в CRM", {
                  required: false,
                  type: "date",
                }),
                submit("Зберегти нотатку"),
              ]),
            ],
          ),
          ...d.notes.map((n) =>
            h("article", { class: "cl-record", key: n.id }, [
              h("small", n.stamp + " · " + (n.by_name || "№" + n.author)),
              h("p", n.body),
              n.due
                ? h("small", (n.done ? "Виконано · " : "Нагадати · ") + n.due)
                : null,
              n.due && !n.done
                ? btn("Виконано", () => save("/notes/" + n.id + "/done", {}), {
                    disabled: busy.value,
                  })
                : null,
            ]),
          ),
        ]),
        h(
          "div",
          { hidden: tab.value !== 1 },
          d.jobs.length
            ? d.jobs.map((j) =>
                h("a", { href: "/projects?job=" + j.id, class: "cl-record" }, [
                  h("b", j.name),
                  h("p", j.stage + " · " + money(j.total * 100)),
                ]),
              )
            : [empty("Немає доступних проєктів із цією прив’язкою 1С.")],
        ),
        h("div", { hidden: tab.value !== 2 }, [
          h("p", "Сформовані документи без підтвердження надсилання"),
          ...d.quotes.map((q) =>
            record(
              [q.stamp, q.kind, q.by_name || "№" + q.author].join(" · "),
              q.title + " № " + q.number,
              money(q.cents),
            ),
          ),
        ]),
        h("div", { hidden: tab.value !== 3 }, [
          h("details", [
            h("summary", "＋ Додати покупку вручну"),
            h(
              "form",
              {
                class: "cl-sale",
                onSubmit: (e: Event) => {
                  e.preventDefault();
                  const f = e.target as HTMLFormElement,
                    a = Object.fromEntries(new FormData(f));
                  save(
                    "",
                    {
                      ref: key,
                      day: a.day,
                      document: a.document,
                      description: a.description,
                      cents: Math.round(Number(a.amount) * 100),
                      cost_cents:
                        a.cost === "" ? null : Math.round(Number(a.cost) * 100),
                    },
                    f,
                  );
                },
              },
              [
                input("day", "Дата покупки", {
                  type: "date",
                  defaultValue: day,
                }),
                input("document", "Номер документа", { maxlength: 120 }),
                input("description", "Що придбали", { maxlength: 500 }),
                input("amount", "Сума продажу, грн", {
                  type: "number",
                  min: 0.01,
                  step: 0.01,
                }),
                input("cost", "Собівартість, грн (за наявності)", {
                  type: "number",
                  required: false,
                  min: 0,
                  step: 0.01,
                }),
                submit("Зберегти покупку"),
              ],
            ),
          ]),
          ...d.sales.map((s) =>
            record(
              s.day + " · №" + s.document,
              s.description + " · " + money(s.cents),
              "Собівартість · " + money(s.cost_cents),
            ),
          ),
        ]),
      ]),
    ]),
  ];
}
const reminderError = ref("");
createApp({
  render: () =>
    h("div", [
      key
        ? h("a", { href: link(), class: "cl-back" }, "← До списку клієнтів")
        : null,
      error.value
        ? h("p", { role: "alert" }, [
            error.value,
            " ",
            btn("Повторити завантаження", () => load()),
          ])
        : null,
      reminderError.value
        ? h("p", { role: "alert" }, reminderError.value)
        : null,
      message.value ? h("p", { role: "status" }, message.value) : null,
      key
        ? card.value
          ? detail(card.value)
          : busy.value
            ? empty("Завантаження…")
            : null
        : directory(),
    ]),
}).mount("#clients");
if (!key)
  api<Reminder[]>("/reminders")
    .then((r) => (reminders.value = r))
    .catch(() => (reminderError.value = "Не вдалося завантажити нагадування"));
load();
