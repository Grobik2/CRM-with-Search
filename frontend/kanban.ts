import {
  createApp,
  nextTick,
  h,
  ref,
  computed,
  reactive,
  shallowRef,
  type App,
} from "vue";
type Job = {
  id: number;
  name: string;
  archived: boolean;
  stage: number;
  rev: number;
  lead: number;
  owner: number;
  expires: string | null;
  total?: number | null;
  profit?: number | null;
  deadline: string | null;
  priority: string;
};
type State = {
  uid: number;
  today: string;
  role: string;
  rights?: { project_edit?: boolean; costs?: boolean };
  license?: { readonly?: boolean };
  jobs: Job[];
  people: { id: number; name: string; role: string }[];
  stages: string[];
};
type Save = (job: Job, stage: number) => Promise<number>;
type Money = (amount: number | null) => string;
class Board extends HTMLElement {
  app?: App;
  disconnectedCallback() {
    this.app?.unmount();
  }
}
customElements.define("cvit-projects", Board);
type Changes = Pick<Job, "name" | "lead" | "priority" | "deadline" | "stage">;
const priorities = new Map([
  ["normal", "Звичайний"],
  ["high", "Високий"],
  ["urgent", "Терміновий"],
]);
const views = [
  { id: "table", label: "Таблиця", path: "M3 4h18v16H3z M3 9h18 M3 14h18 M10 9v11" },
  { id: "list", label: "Список", path: "M3 5h3v3H3z M10 6.5h11 M3 11h3v3H3z M10 12.5h11 M3 17h3v3H3z M10 18.5h11" },
  { id: "board", label: "Дошка", path: "M3 4h4v16H3z M10 4h4v12h-4z M17 4h4v9h-4z" },
] as const;
type View = typeof views[number]["id"];
function icon(path: string) {
  return h("svg", {
    "aria-hidden": true, viewBox: "0 0 24 24", width: 18, height: 18,
    fill: "none", stroke: "currentColor", "stroke-width": 1.7,
    "stroke-linecap": "round", "stroke-linejoin": "round",
  }, [h("path", { d: path })]);
}
const collator = new Intl.Collator("uk", { numeric: true, sensitivity: "base" });
const defaults = {
  q: "",
  stage: "",
  scope: "all",
  manager: "",
  priority: "",
  due: "",
  sort: "",
};
const filters = reactive({ ...defaults });
let filterOwner = 0;
const view = ref<View>("board");
function mountProjects(
  root: HTMLElement,
  state: State,
  save: Save,
  money: Money,
  edit: (job: Job, changes: Changes) => Promise<number>,
) {
  const viewKey = "cvit.projects.view." + state.uid;
  if (filterOwner !== state.uid) {
    Object.assign(filters, defaults);
    filterOwner = state.uid;
    view.value = "board";
    try {
      const saved = localStorage.getItem(viewKey);
      view.value = views.find(v => v.id === saved)?.id ?? "board";
    } catch {} // Storage may be disabled in a private browser.
  }
  function switchView(next: View) {
    view.value = next;
    try { localStorage.setItem(viewKey, next); } catch {}
  }
  const host = new Board();
  root.replaceChildren(host);
  const tech = state.role === "installer" || state.rights?.costs === false;
  const readOnly = tech || state.rights?.project_edit === false || !!state.license?.readonly;
  const people = new Map(state.people.map((p) => [p.id, p.name]));
  const lead = (j: Job) => people.get(j.lead) || "Без менеджера";
  const jobs = shallowRef(state.jobs.filter((j) => !j.archived));
  const updated = ref(0);
  const saving = ref(0),
    error = ref(""),
    notice = ref(""),
    target = ref(-1);
  const dragging = shallowRef<Job | null>(null);
  const last = state.stages.length - 1;
  const day = 86400000;
  const today = Date.parse(state.today);
  const dateAfter = (days: number) =>
    new Date(today + days * day).toISOString().slice(0, 10);
  const remaining = (j: Job) =>
    j.deadline && j.stage !== last ? (Date.parse(j.deadline) - today) / day : Infinity;
  const dueFilters = new Map([
    ["today", "Сьогодні"],
    ["soon", "Найближчі 3 дні"],
    ["week", "Найближчі 7 днів"],
    ["none", "Без терміну"],
  ]);
  function matchesDue(j: Job) {
    const days = remaining(j);
    switch (filters.due) {
      case "today": return days === 0;
      case "soon": return days >= 0 && days < 3;
      case "week": return days >= 0 && days < 7;
      case "none": return !j.deadline && j.stage !== last;
      default: return true;
    }
  }
  function deadlineTag(j: Job) {
    const days = remaining(j);
    if (!Number.isFinite(days)) return null;
    const label = days < 0 ? "Прострочено на " + (-days) + " дн."
      : days === 0 ? "Сьогодні" : days === 1 ? "Завтра"
      : days < 7 ? "Через " + days + " дн." : "До";
    return h("small", { class: days < 0 ? "late" : days < 3 ? "soon" : "due" },
      label + " · " + j.deadline!.split("-").reverse().join("."));
  }
  const priorityRank = (j: Job) =>
    j.priority === "urgent" ? 0 : j.priority === "high" ? 1 : 2;
  const leads = state.people.filter((p) => p.role !== "installer");
  const overdue = (j: Job) =>
    j.stage !== last && !!j.deadline && j.deadline < state.today;
  const active = computed(() => visible.value.filter((j) => j.stage !== last));
  const scopes = [
    { id: "all", label: "Усі", test: () => true },
    {
      id: "mine",
      label: "Мої",
      test: (j: Job) => j.owner === state.uid || j.lead === state.uid,
    },
    { id: "active", label: "У роботі", test: (j: Job) => j.stage !== last },
    { id: "late", label: "Прострочено", test: overdue },
    { id: "install", label: "Монтаж", test: (j: Job) => j.stage === 4 },
  ];
  type Column = {
    key: string;
    label: string;
    value: (j: Job) => string | number | null | undefined;
  };
  const columns: Column[] = [
    { key: "id", label: "№", value: j => j.id },
    { key: "name", label: "Проєкт", value: j => j.name },
    { key: "stage", label: "Етап", value: j => j.stage },
    { key: "manager", label: "Відповідальний", value: lead },
    { key: "deadline", label: "Термін", value: j => j.stage === last ? null : j.deadline },
    { key: "priority", label: "Пріоритет", value: priorityRank },
  ];
  if (!tech) columns.push(
    { key: "total", label: "Сума КП", value: j => j.total },
    { key: "profit", label: "План. прибуток", value: j => j.profit },
  );
  const sortColumn = computed(() => columns.find(c => c.key === filters.sort.replace(/^-/, "")));
  const descending = computed(() => filters.sort.startsWith("-"));
  const sortChoices = computed(() => {
    const choices = new Map([
      ["deadline", "Спочатку найближчі терміни"],
      ["priority", "Спочатку термінові"],
    ]);
    if (sortColumn.value && !choices.has(filters.sort))
      choices.set(filters.sort, sortColumn.value.label + (descending.value ? " ↓" : " ↑"));
    return choices;
  });
  const visible = computed(() => {
    const match = scopes.find((s) => s.id === filters.scope)!.test;
    const q = filters.q.trim().toLowerCase();
    const rows = jobs.value.filter(
      (j) =>
        match(j) && matchesDue(j) &&
        (!filters.manager || j.lead === Number(filters.manager)) &&
        (!filters.priority || j.priority === filters.priority) &&
        (!filters.stage || j.stage === Number(filters.stage)) &&
        (j.name + " " + lead(j) + " №" + j.id).toLowerCase().includes(q),
    );
    const column = sortColumn.value;
    if (column) {
      const direction = descending.value ? -1 : 1;
      rows.sort((a, b) => {
        const x = column.value(a), y = column.value(b);
        // Unset dates and incomplete financials stay last in either direction.
        if (x == null || y == null) return Number(x == null) - Number(y == null);
        const diff = typeof x === "number" && typeof y === "number"
          ? x - y : collator.compare(String(x), String(y));
        if (diff) return direction * diff;
        if (column.key === "deadline") return priorityRank(a) - priorityRank(b);
        if (column.key === "priority") return remaining(a) - remaining(b) || 0;
        return 0;
      });
    }
    return rows;
  });
  function reset() {
    filters.manager = filters.priority = filters.due = filters.sort = "";
    filters.q = "";
    filters.stage = "";
    filters.scope = "all";
  }
  const editing = shallowRef<Job | null>(null);
  const dialog = ref<HTMLDialogElement>();
  function move(j: Job, stage: number) {
    if (stage !== j.stage) return persist(j, stage);
  }
  async function persist(j: Job, stage: number, changes?: Changes) {
    if (readOnly || saving.value) return;
    updated.value = 0;
    saving.value = j.id;
    error.value = "";
    notice.value = "";
    try {
      const previous = j.stage;
      const rev = changes ? await edit(j, changes) : await save(j, stage);
      Object.assign(j, changes, { stage, rev });
      if (changes) dialog.value?.close();
      jobs.value = [j, ...jobs.value.filter((x) => x.id !== j.id)];
      updated.value = j.id;
      notice.value =
        "№" + j.id + " · " + (previous === stage ? "" : state.stages[previous] + " → ") +
        state.stages[stage] + " · Версія " + rev +
        (visible.value.includes(j) ? "" : " · Приховано фільтрами");
    } catch (e) {
      error.value =
        e instanceof Error ? e.message : "Не вдалося зберегти проєкт";
    } finally {
      saving.value = 0;
    }
    await nextTick();
    if (!host.isConnected || dialog.value?.open) return;
    const card = host.querySelector<HTMLElement>(`[data-job="${j.id}"]`);
    if (card && !error.value) {
      card.scrollIntoView({ block: "nearest", inline: "nearest" });
    } else {
      host.querySelector(".kb-feedback")?.scrollIntoView({ block: "nearest" });
    }
  }
  function selector(
    value: string,
    label: string,
    change: (v: string) => void,
    all = false,
  ) {
    return h(
      "select",
      {
        "aria-label": label,
        value,
        disabled: !all && !!saving.value,
        onChange: (e: Event) => {
          const el = e.target as HTMLSelectElement;
          const next = el.value;
          el.value = value;
          change(next);
        },
      },
      [
        all ? h("option", { value: "" }, "Усі етапи") : null,
        ...state.stages.map((name, id) =>
          h("option", { value: String(id) }, name),
        ),
      ],
    );
  }
  function choose(
    label: string,
    value: string,
    choices: Map<string, string>,
    set: (v: string) => void,
  ) {
    return h(
      "select",
      {
        "aria-label": label,
        value,
        onChange: (e: Event) => set((e.target as HTMLSelectElement).value),
      },
      [
        h("option", { value: "" }, label),
        ...Array.from(choices, ([value, text]) => h("option", { value }, text)),
      ],
    );
  }
  function editor() {
    const job = editing.value;
    const canAssign =
      job && (state.role === "admin" || job.owner === state.uid);
    return h(
      "dialog",
      {
        ref: dialog,
        class: "kb-editor",
        "aria-labelledby": "kb-title",
        onCancel: (e: Event) => {
          if (saving.value) e.preventDefault();
        },
        onClose: () => {
          editing.value = null;
          error.value = "";
        },
      },
      job
        ? [
            h(
              "form",
              {
                key: job.id,
                onInput: (e: Event) => {
                  const field = e.target as HTMLInputElement;
                  switch (field.name) {
                    case "name":
                      job.name = field.value;
                      break;
                    case "lead":
                      job.lead = Number(field.value);
                      break;
                    case "priority":
                      job.priority = field.value;
                      break;
                    case "stage":
                      job.stage = Number(field.value);
                      break;
                    case "deadline":
                      job.deadline = field.value || null;
                      break;
                  }
                },
                onSubmit: (e: Event) => {
                  e.preventDefault();
                  const data = new FormData(e.target as HTMLFormElement);
                  const name = String(data.get("name")).trim();
                  if (!name) {
                    error.value = "Вкажіть назву";
                    return;
                  }
                  const stage = Number(data.get("stage"));
                  persist(
                    jobs.value.find((j) => j.id === job.id)!,
                    stage,
                    {
                      name,
                      stage,
                      priority: String(data.get("priority")),
                      lead: canAssign ? Number(data.get("lead")) : job.lead,
                      deadline: String(data.get("deadline") || "") || null,
                    },
                  );
                },
              },
              [
                h("h2", { id: "kb-title" }, "Проєкт №" + job.id),
                h("fieldset", { disabled: !!saving.value }, [
                  h("label", [
                    "Назва",
                    h("input", {
                      name: "name",
                      required: true,
                      maxlength: 160,
                      value: job.name,
                    }),
                  ]),
                  h("label", [
                    "Відповідальний",
                    h(
                      "select",
                      {
                        name: "lead",
                        value: job.lead,
                        disabled: !canAssign,
                        required: true,
                      },
                      [
                        ...leads.map((p) =>
                          h("option", { value: p.id }, p.name),
                        ),
                        !leads.some((p) => p.id === job.lead)
                          ? h(
                              "option",
                              { value: job.lead, disabled: true },
                              "Оберіть менеджера",
                            )
                          : null,
                      ],
                    ),
                  ]),
                  h("label", [
                    "Етап",
                    h(
                      "select",
                      { name: "stage", value: job.stage },
                      state.stages.map((name, i) =>
                        h("option", { value: i }, name),
                      ),
                    ),
                  ]),
                  h("label", [
                    "Пріоритет",
                    h(
                      "select",
                      { name: "priority", value: job.priority },
                      Array.from(priorities, ([value, label]) =>
                        h("option", { value }, label),
                      ),
                    ),
                  ]),
                  h("label", [
                    "Виконати до",
                    h("input", {
                      name: "deadline",
                      type: "date",
                      value: job.deadline || "",
                    }),
                  ]),
                  h("div", { class: "kb-dates" }, [
                    ...[[0, "Сьогодні"], [1, "Завтра"], [3, "+3 дні"], [7, "+7 днів"], [-1, "Без терміну"]]
                      .map(([days, label]) => h("button", {
                        type: "button",
                        onClick: (e: Event) => {
                          const field = (e.currentTarget as HTMLButtonElement).form!
                            .elements.namedItem("deadline") as HTMLInputElement;
                          field.value = days === -1 ? "" : dateAfter(Number(days));
                          field.dispatchEvent(new Event("input", { bubbles: true }));
                        },
                      }, String(label))),
                  ]),
                  h("div", { role: "alert" }, error.value),
                  h("footer", [
                    h(
                      "button",
                      { type: "button", onClick: () => dialog.value?.close() },
                      "Скасувати",
                    ),
                    h(
                      "button",
                      { type: "submit" },
                      saving.value ? "Зберігаємо…" : "Зберегти",
                    ),
                  ]),
                ]),
              ],
            ),
          ]
        : [],
    );
  }
  function editButton(j: Job, compact = false) {
    if (readOnly) return null;
    const label = "Редагувати проєкт №" + j.id;
    return h("button", {
      class: compact ? "kb-pencil" : "kb-edit",
      disabled: !!saving.value, title: label, "aria-label": label,
      onClick: () => {
        error.value = "";
        editing.value = { ...j };
        nextTick(() => dialog.value?.showModal());
      },
    }, compact ? [icon("M4 16 16 4a2.8 2.8 0 0 1 4 4L8 20l-5 1z M14 6l4 4")] : "Редагувати");
  }
  function card(j: Job) {
    const name = lead(j);
    return h(
      "article",
      {
        class: ["kb-card", {
          "kb-moving": dragging.value === j,
          "kb-updated": updated.value === j.id,
        }],
        "data-job": j.id,
        key: j.id,
        "data-stage": j.stage,
        draggable: !readOnly && !saving.value,
        onDragstart: (e: DragEvent) => {
          if (readOnly || saving.value) return e.preventDefault();
          if ((e.target as Element).closest("select, input")) return e.preventDefault();
          dragging.value = j;
          if (e.dataTransfer) e.dataTransfer.effectAllowed = "move";
          e.dataTransfer?.setData("text/plain", String(j.id));
        },
        onDragend: () => {
          dragging.value = null;
          target.value = -1;
        },
      },
      [
        h(
          "button",
          {
            class: "kb-open",
            "data-fn": "open:" + j.id,
            disabled: !!saving.value,
          },
          [
            h("span", { class: "kb-number" }, "№" + j.id + " · v" + j.rev),
            h("span", { class: "kb-title" }, [
              h("strong", j.name),
              h("span", { class: "kb-tags" }, [
                j.priority && j.priority !== "normal"
                  ? h(
                      "small",
                      { class: j.priority },
                      priorities.get(j.priority),
                    )
                  : null,
                deadlineTag(j),
              ]),
            ]),
            h("span", { class: "kb-lead" }, [
              h("i", { "aria-hidden": true }, name.slice(0, 1).toUpperCase()),
              name,
            ]),
            tech
              ? null
              : h("span", { class: "kb-finance" }, [
                  h("b", "КП " + money(j.total ?? null)),
                  h(
                    "small",
                    { class: (j.profit ?? 0) < 0 ? "loss" : "" },
                    "Плановий прибуток · " + money(j.profit ?? null),
                  ),
                ]),
          ],
        ),
        h("div", { class: "kb-state" }, [
          editButton(j),
          !readOnly && j.stage < last
            ? h("button", {
                class: "kb-next", disabled: !!saving.value,
                title: j.stage === 2 ? "Погодження може створити чернетки закупівель" : "Наступний етап",
                "aria-label": "Проєкт №" + j.id + " → " + state.stages[j.stage + 1],
                onClick: () => move(j, j.stage + 1),
              }, "→ " + state.stages[j.stage + 1])
            : null,
          h(
            "div",
            {
              class: "kb-steps",
              role: "img",
              "aria-label":
                "Етап " +
                (j.stage + 1) +
                " з " +
                state.stages.length +
                " · " +
                state.stages[j.stage],
            },
            state.stages.map((_, i) =>
              h("i", { class: i <= j.stage ? "filled" : "" }),
            ),
          ),
          readOnly
            ? h("span", state.stages[j.stage])
            : selector(String(j.stage), "Етап проєкту №" + j.id, (v) =>
                move(j, Number(v)),
              ),
        ]),
      ],
    );
  }
  function cell(j: Job, key: string) {
    switch (key) {
      case "id": return j.id;
      case "name":
        return h("div", { class: "kb-project" }, [
          h("button", {
            class: "kb-project-name", "data-fn": "open:" + j.id,
            disabled: !!saving.value, title: j.name,
          }, [h("span", j.name)]),
          editButton(j, true),
        ]);
      case "stage": return h("span", { class: "kb-stage" }, state.stages[j.stage]);
      case "manager": return lead(j);
      case "priority":
        return j.priority === "urgent" || j.priority === "high"
          ? h("span", { class: "kb-tags" }, [h("small", { class: j.priority }, priorities.get(j.priority))])
          : h("span", { class: "kb-normal" }, "Звичайний");
      case "deadline":
        return j.deadline && j.stage !== last
          ? h("time", { datetime: j.deadline, class: { "kb-late": overdue(j) } },
              (overdue(j) ? "⚠ " : "") + j.deadline.split("-").reverse().join("."))
          : "—";
      case "total": return money(j.total ?? null);
      case "profit": return h("span", { class: { loss: (j.profit ?? 0) < 0 } }, money(j.profit ?? null));
    }
  }
  function table() {
    return h("div", {
      class: "kb-scroll", tabindex: 0, role: "region", "aria-label": "Таблиця проєктів",
    }, [
      h("table", { class: "kb-table", "aria-label": "Проєкти" }, [
        h("thead", [h("tr", columns.map(c => {
          const sorted = sortColumn.value === c;
          return h("th", {
            key: c.key, scope: "col", "data-col": c.key,
            "aria-sort": sorted ? (descending.value ? "descending" : "ascending") : undefined,
          }, [h("button", {
            type: "button", title: "Сортувати за колонкою «" + c.label + "»",
            onClick: () => { filters.sort = filters.sort === c.key ? "-" + c.key : c.key; },
          }, [c.label, h("span", { "aria-hidden": true },
            sorted ? (descending.value ? "↓" : "↑") : "↕")])]);
        }))]),
        h("tbody", visible.value.map(j => h("tr", {
          key: j.id, "data-job": j.id, "data-stage": j.stage,
          class: { "kb-updated": updated.value === j.id },
          onClick: (e: MouseEvent) => {
            if ((e.target as Element).closest("button") || window.getSelection()?.toString()) return;
            (e.currentTarget as HTMLElement).querySelector<HTMLButtonElement>(".kb-project-name")?.click();
          },
        }, columns.map(c => h("td", { key: c.key, "data-col": c.key }, [cell(j, c.key)]))))),
      ]),
    ]);
  }
  function scrollBoard(direction: number) {
    const board = host.querySelector(".kb-board");
    const lane = board?.querySelector(".kb-lane");
    if (board && lane)
      board.scrollBy({ left: direction * (lane.clientWidth + 14) });
  }

  function destination(id: number) {
    return {
      onDragover: (e: DragEvent) => {
        if (!dragging.value || saving.value || dragging.value.stage === id) return;
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
        target.value = id;
      },
      onDragleave: (e: DragEvent) => {
        if (target.value === id &&
            !(e.currentTarget as Node).contains(e.relatedTarget as Node | null))
          target.value = -1;
      },
      onDrop: (e: DragEvent) => {
        e.preventDefault();
        const job = dragging.value;
        dragging.value = null;
        target.value = -1;
        if (job) move(job, id);
      },
    };
  }
  function stageTray(job: Job) {
    return h("div", { class: "kb-tray", "aria-label": "Перетягніть на потрібний етап" },
      state.stages.map((name, id) => h("div", {
        key: id, "data-stage": id,
        class: { drop: target.value === id, current: id === job.stage },
        ...destination(id),
      }, name)));
  }
  function column(name: string, id: number) {
    const items = visible.value.filter((j) => j.stage === id);
    if (
      !items.length &&
      (filters.q.trim() ||
        filters.scope !== "all" || filters.due ||
        filters.stage ||
        filters.priority ||
        filters.manager)
    )
      return null;
    return h(
      "section",
      {
        key: id,
        class: ["kb-lane", target.value === id ? "drop" : ""],
        "data-stage": id,
        ...destination(id),
      },
      [
        h("h2", [h("i"), name, h("span", items.length)]),
        ...items.map(card),
        !items.length ? h("p", "Немає проєктів") : null,
      ],
    );
  }
  host.app = createApp({
    render() {
      const subtotal = active.value.some((j) => j.total == null)
        ? null
        : active.value.reduce((n, j) => n + j.total!, 0);
      return h("div", { class: "kb" }, [
        readOnly ? null : editor(),
        h("div", { class: "kb-summary" }, [
          ...scopes.map((s) =>
            h(
              "button",
              {
                "aria-pressed": filters.scope === s.id,
                onClick: () => {
                  filters.scope = s.id;
                  if (s.id === "late") filters.due = "";
                  filters.stage = "";
                },
              },
              [s.label, h("b", jobs.value.filter(s.test).length)],
            ),
          ),
          tech
            ? null
            : h("span", [
                "Активні КП у вибірці ",
                h("strong", money(subtotal)),
              ]),
        ]),
        h("div", { class: "kb-bar" }, [
          h("input", {
            type: "search",
            "aria-label": "Пошук проєктів",
            placeholder: "Назва, № або менеджер",
            value: filters.q,
            onInput: (e: Event) =>
              (filters.q = (e.target as HTMLInputElement).value),
          }),
          h("span", { class: "kb-count", "aria-live": "polite" },
            "Показано " + visible.value.length + " з " + jobs.value.length),
          view.value === "board" ? h("div", { class: "kb-pages" }, [-1, 1].map(direction =>
            h("button", {
              "aria-label": direction === 1 ? "Наступний етап" : "Попередній етап",
              onClick: () => scrollBoard(direction),
            }, direction === 1 ? "→" : "←"),
          )) : null,
          h("button", {
            class: "kb-refresh", "data-fn": "tab:list", disabled: !!saving.value,
            title: "Оновити проєкти", "aria-label": "Оновити проєкти",
          }, [icon("M20 10a8 8 0 1 0-1 6 M20 4v6h-6")]),
          h("div", { class: "kb-switch", role: "group", "aria-label": "Вигляд проєктів" },
            views.map(v => h("button", {
              key: v.id, title: v.label, "aria-pressed": view.value === v.id,
              onClick: () => switchView(v.id),
            }, [icon(v.path), v.label]))),
        ]),
        h("div", { class: "kb-tools" }, [
          choose(
            "Усі менеджери",
            filters.manager,
            new Map(leads.map((p) => [String(p.id), p.name])),
            (v) => (filters.manager = v),
          ),
          choose(
            "Усі пріоритети",
            filters.priority,
            priorities,
            (v) => (filters.priority = v),
          ),
          selector(
            filters.stage,
            "Фільтр за етапом",
            (v) => {
              filters.stage = v;
              if (v === String(last)) filters.due = "";
              if (
                filters.scope === "install" ||
                (["active", "late"].includes(filters.scope) &&
                  v === String(last))
              )
                filters.scope = "all";
            },
            true,
          ),
          choose("Усі терміни", filters.due, dueFilters, (v) => {
            filters.due = v;
            if (v && filters.scope === "late") filters.scope = "all";
            if (v && filters.stage === String(last)) filters.stage = "";
          }),
          choose("За оновленням", filters.sort, sortChoices.value, (v) => (filters.sort = v)),
          filters.due || filters.sort ||
          filters.q ||
          filters.priority ||
          filters.stage ||
          filters.manager ||
          filters.scope !== "all"
            ? h("button", { onClick: reset }, "Скинути")
            : null,
        ]),
        h(
          "div",
          { class: "kb-feedback", role: "status" },
          saving.value ? "Зберігаємо зміни…" : error.value || notice.value,
        ),
        !visible.value.length
          ? h("div", { class: "kb-empty" }, [
              h(
                "h2",
                jobs.value.length ? "Збігів немає" : "Проєктів поки немає",
              ),
              jobs.value.length
                ? h("button", { onClick: reset }, "Скинути фільтри")
                : null,
            ])
          : null,
        !visible.value.length
          ? null
          : view.value === "table" ? table()
          : view.value === "list"
            ? h("div", { class: "kb-list" }, visible.value.map(card))
            : h(
                "div",
                {
                  class: "kb-board",
                  tabindex: 0,
                  "aria-label": "Етапи проєктів",
                },
                state.stages.map((name, i) =>
                  filters.stage && Number(filters.stage) !== i
                    ? null
                    : column(name, i),
                ),
              ),
        dragging.value ? stageTray(dragging.value) : null,
      ]);
    },
  });
  host.app.mount(host);
}
Object.assign(window, { mountProjects });
