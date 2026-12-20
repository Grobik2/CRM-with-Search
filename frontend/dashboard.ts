import { createApp, h, ref, shallowRef } from "vue";
type Task = {
  id: number;
  title: string;
  due_date?: string | null;
  priority: string;
  status: string;
};
const widgets = ["greeting", "metrics", "tasks", "actions"] as const;
type Widget = typeof widgets[number];
type Layout = {
  widgets?: Widget[];
  widths?: Partial<Record<Widget, number>>;
  task_rows?: number;
} & Partial<Record<Widget, boolean>>;
const layout = shallowRef<Layout>({});
const pageSize = () => layout.value.task_rows || 6;
function applyLayout(settings: Layout) {
  const old = layout.value;
  layout.value = settings;
  if (old.task_rows !== settings.task_rows) limit.value = pageSize();
  if (settings.metrics === false && filter.value) {
    filter.value = 0;
    limit.value = pageSize();
  }
}
type User = {
  workspace?: Layout;
  id: number;
  name: string;
  role: string;
  rights?: { chat?: boolean };
};
type Data = {
  me: User;
  tasks: Task[];
  today: string;
  open: (id: number) => void;
  retry: () => void;
};
const data = shallowRef<Data>();
const failed = ref(false),
  filter = ref(0),
  limit = ref(6);
const selectedDay = ref(""),
  search = ref(""),
  urgent = ref(false);
function resetFilters() {
  filter.value = 0;
  selectedDay.value = search.value = "";
  urgent.value = false;
  limit.value = pageSize();
}
const icons = [
  "M4 5h16v15H4z M8 10l2 2 5-5 M8 16h8",
  "M12 3a9 9 0 1 0 9 9 M12 3v9h9A9 9 0 0 0 12 3Z",
  "M4 5h16v16H4z M8 3v4 M16 3v4 M4 10h16 M9 15l2 2 4-4",
  "M12 3a9 9 0 1 0 .01 0 M12 8v5 M12 16v.3",
  "M3 5h7l2 3h9v12H3z M8 14h8",
  "M4 20V5h16v12H8z M8 9h8 M8 13h5",
  "M10 3a7 7 0 1 0 .01 0 M15 15l6 6",
  "M4 13v7h16v-7 M12 3v12 M7 8l5-5 5 5",
  "M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6 M9 16h4",
  "M5 12h14 M13 6l6 6-6 6",
];
const icon = (i: number) =>
  h(
    "svg",
    {
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.7,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
      "aria-hidden": "true",
    },
    [h("path", { d: icons[i] })],
  );
const labels = ["Відкриті", "У роботі", "На сьогодні", "Прострочені"];
function render() {
  const s = data.value;
  const error = failed.value
    ? h("div", { class: "dash-error", role: "alert" }, [
        "Не вдалося оновити задачі. ",
        h("button", { onClick: () => s?.retry() }, "Повторити"),
      ])
    : null;
  if (!s) return h("p", { role: "status" }, "Завантажуємо задачі…");
  const { tasks, today, me } = s;
  const open = tasks
    .filter((t) => t.status !== "done")
    .sort(
      (a, b) =>
        (a.due_date || "9999").localeCompare(b.due_date || "9999") ||
        Number(b.priority === "high") - Number(a.priority === "high") ||
        b.id - a.id,
    );
  const groups = [
    open,
    open.filter((t) => t.status === "in_progress"),
    open.filter((t) => t.due_date === today),
    open.filter((t) => t.due_date && t.due_date < today),
  ];
  const days = Array.from({ length: 7 }, (_, offset) => {
    const d = new Date(today + "T12:00:00Z");
    d.setUTCDate(d.getUTCDate() + offset);
    const iso = d.toISOString().slice(0, 10);
    return {
      iso,
      label: d.toLocaleDateString("uk-UA", {
        weekday: "short",
        timeZone: "UTC",
      }),
      day: d.getUTCDate(),
      count: open.filter((t) => t.due_date === iso).length,
    };
  });
  const q = search.value.toLowerCase().trim();
  const displayed = groups[filter.value].filter(
    (t) =>
      (!selectedDay.value || t.due_date === selectedDay.value) &&
      (!urgent.value || t.priority === "high") &&
      (t.title + " №" + t.id).toLowerCase().includes(q),
  );
  const activeFilter = !!(q || urgent.value || selectedDay.value);
  const caption = selectedDay.value
    ? new Date(selectedDay.value + "T12:00:00").toLocaleDateString("uk-UA", {
        day: "numeric",
        month: "long",
      })
    : labels[filter.value];
  const actions = [
    ["Проєкти", "/projects"],
    ["Командний чат", "/projects?chat"],
    ["Пошук товарів", "/search"],
    ["Імпорт Excel або PDF", "/excel"],
    ["Пропозиція", "/proposal"],
  ];
  let picked = 0;
  try {
    picked = Object.keys(
      JSON.parse(localStorage.getItem("cvit_picked_v2") || "{}"),
    ).length;
  } catch {}
  const now = new Date(today + "T12:00:00");
  const prefs = layout.value;
  const blocks = {
    greeting: h("div", { class: "dash-hero" }, [
      h(
        "div",
        now.toLocaleDateString("uk-UA", {
          weekday: "long",
          day: "numeric",
          month: "long",
        }),
      ),
      h("h1", "Вітаю, " + (me.name.trim().split(/\s+/)[0] || "колего") + "!"),
      h("a", { href: "/crm/?view=board" }, ["Відкрити дошку", icon(9)]),
    ]),
    metrics: h(
      "div",
      {
        class: "dash-metrics",
        role: "group",
        "aria-label": "Фільтри моїх задач",
      },
      labels.map((label, i) =>
        h(
          "button",
          {
            key: i,
            "aria-pressed": filter.value === i,
            onClick: () => {
              selectedDay.value = "";
              filter.value = i;
              limit.value = pageSize();
            },
          },
          [h("i", [icon(i)]), h("span", label), h("strong", groups[i].length)],
        ),
      ),
    ),
    tasks: h("section", [
        h("div", { class: "dash-head" }, [
          h("h2", "Мої задачі"),
          h(
            "span",
            { "aria-live": "polite" },
            caption + " · " + displayed.length,
          ),
        ]),
        h(
          "div",
          {
            class: "dash-week",
            role: "group",
            "aria-label": "Терміни на сім днів",
          },
          days.map((d) =>
            h(
              "button",
              {
                key: d.iso,
                "aria-pressed": selectedDay.value === d.iso,
                "aria-label": d.iso + " · відкритих задач " + d.count,
                title: d.iso + " · відкритих задач " + d.count,
                onClick: () => {
                  filter.value = 0;
                  selectedDay.value = selectedDay.value === d.iso ? "" : d.iso;
                  limit.value = pageSize();
                },
              },
              [
                h("span", d.label),
                h("strong", String(d.day)),
                h("small", d.count ? String(d.count) : "—"),
              ],
            ),
          ),
        ),
        h("div", { class: "dash-tools" }, [
          h("input", {
            type: "search",
            placeholder: "Назва або № задачі",
            "aria-label": "Пошук відкритих задач",
            value: search.value,
            onInput: (event: Event) => {
              search.value = (event.target as HTMLInputElement).value;
              limit.value = pageSize();
            },
          }),
          h(
            "button",
            {
              "aria-pressed": urgent.value,
              onClick: () => {
                urgent.value = !urgent.value;
                limit.value = pageSize();
              },
            },
            "Термінові",
          ),
          activeFilter
            ? h("button", { onClick: resetFilters }, "Скинути")
            : null,
        ]),
        ...displayed.slice(0, limit.value).map((t) =>
          h(
            "button",
            { class: "dash-row", key: t.id, onClick: () => s.open(t.id) },
            [
              h("i", {
                class: t.status === "in_progress" ? "doing" : "",
                title: t.status === "in_progress" ? "У роботі" : "Відкрита",
              }),
              h("span", [
                t.title,
                t.priority === "high" ? h("small", "Терміново") : null,
              ]),
              h(
                "time",
                {
                  datetime: t.due_date || undefined,
                  class: t.due_date && t.due_date < today ? "expired" : "",
                },
                !t.due_date
                  ? "Без терміну"
                  : t.due_date === today
                    ? "Сьогодні"
                    : new Date(t.due_date + "T12:00:00").toLocaleDateString(
                        "uk-UA",
                        {
                          day: "numeric",
                          month: "short",
                          year:
                            t.due_date.slice(0, 4) !== today.slice(0, 4)
                              ? "numeric"
                              : undefined,
                        },
                      ),
              ),
            ],
          ),
        ),
        !displayed.length
          ? h(
              "p",
              failed.value
                ? "Дані недоступні"
                : activeFilter
                  ? "Немає задач за вибраними умовами"
                  : filter.value === 3
                    ? "Немає прострочених задач"
                    : filter.value === 2
                      ? "На сьогодні задач немає"
                      : "Немає задач у цій категорії",
            )
          : null,
        displayed.length > limit.value
          ? h(
              "button",
              { class: "dash-more", onClick: () => (limit.value += pageSize()) },
              "Показати ще",
            )
          : null,
      ]),
    actions: h("section", [
        h("h2", "Швидкі дії"),
        ...actions.map(([name, href], i) =>
          (i === 1 && me.rights?.chat === false) ||
          (i > 1 && me.role === "installer")
            ? null
            : h("a", { href, key: href }, [
                icon(i + 4),
                name,
                i === 4 && picked ? h("b", picked) : null,
                icon(9),
              ]),
        ),
      ]),
  };
  const active = (prefs.widgets || widgets).filter(k =>
    prefs[k] !== false && (k !== "metrics" || prefs.tasks !== false));
  const span = (key: Widget) => {
    if (prefs.widths?.[key]) return prefs.widths[key];
    if (active.includes("tasks") && active.includes("actions") &&
        Math.abs(active.indexOf("tasks") - active.indexOf("actions")) === 1) {
      if (key === "tasks" || key === "actions") {
        const other = prefs.widths?.[key === "tasks" ? "actions" : "tasks"];
        if (other) return other === 6 ? 6 : 6 - other;
        return key === "tasks" ? 4 : 2;
      }
    }
    return 6;
  };
  return h("div", { class: "dash" }, [
    h("div", { class: "dash-toolbar" }, [
      h("button", { type: "button", onClick: () => {
        document.querySelector<HTMLElement>(".sb-preferences")?.click();
        document.querySelector(".cv-settings .cv-layout")?.scrollIntoView({ block: "start" });
      } }, "Налаштувати віджети"),
    ]),
    error,
    h("div", { class: "dash-grid" }, active.map(key =>
      h("div", { key, class: "dash-widget", "data-widget": key,
        style: { "--span": span(key) } }, [blocks[key]]))),
  ]);
}
const root = document.getElementById("overview");
if (root) {
  createApp({ render }).mount(root);
  let current: { account: number; prefs: Layout } | undefined;
  window.addEventListener("cvit:layout", (event) => {
    current = (event as CustomEvent).detail;
    if (current && data.value?.me.id === current.account) applyLayout(current.prefs);
  });
  Object.assign(window, {
    resetDashboard: () => {
      current = undefined;
      layout.value = {};
      data.value = undefined;
      failed.value = false;
    },
    updateDashboard: (next: Data, offline = false) => {
      const same = data.value?.me.id === next.me.id;
      if (!same) {
        applyLayout(current?.account === next.me.id ? current.prefs : next.me.workspace || {});
        resetFilters();
      }
      if (selectedDay.value && selectedDay.value < next.today)
        selectedDay.value = "";
      data.value =
        offline && same ? { ...next, tasks: data.value!.tasks } : next;
      failed.value = offline;
    },
  });
}
