import {
  createApp,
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
};
type State = {
  uid: number;
  role: string;
  jobs: Job[];
  people: { id: number; name: string }[];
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
const filters = reactive({ q: "", stage: "", scope: "all", list: false });
function mountProjects(
  root: HTMLElement,
  state: State,
  save: Save,
  money: Money,
) {
  const host = new Board();
  root.replaceChildren(host);
  const tech = state.role === "installer";
  const people = new Map(state.people.map((p) => [p.id, p.name]));
  const lead = (j: Job) => people.get(j.lead) || "Без менеджера";
  const jobs = shallowRef(state.jobs.filter((j) => !j.archived));
  const saving = ref(0),
    error = ref(""),
    notice = ref(""),
    target = ref(-1);
  let dragging: Job | null = null;
  const last = state.stages.length - 1;
  const active = computed(() => jobs.value.filter((j) => j.stage !== last));
  const scopes = [
    { id: "all", label: "Усі", test: () => true },
    {
      id: "mine",
      label: "Мої",
      test: (j: Job) => j.owner === state.uid || j.lead === state.uid,
    },
    { id: "active", label: "У роботі", test: (j: Job) => j.stage !== last },
    { id: "install", label: "Монтаж", test: (j: Job) => j.stage === 4 },
  ];
  const visible = computed(() => {
    const match = scopes.find((s) => s.id === filters.scope)!.test;
    const q = filters.q.trim().toLowerCase();
    return jobs.value.filter(
      (j) =>
        match(j) &&
        (!filters.stage || j.stage === Number(filters.stage)) &&
        (j.name + " " + lead(j) + " №" + j.id).toLowerCase().includes(q),
    );
  });
  function reset() {
    filters.q = "";
    filters.stage = "";
    filters.scope = "all";
  }
  async function move(j: Job, stage: number) {
    if (tech || saving.value || j.stage === stage) return;
    saving.value = j.id;
    error.value = "";
    notice.value = "";
    try {
      const rev = await save(j, stage);
      Object.assign(j, { stage, rev });
      jobs.value = [j, ...jobs.value.filter((x) => x.id !== j.id)];
      notice.value =
        "№" + j.id + " · " + state.stages[stage] + " · Версія " + rev;
    } catch (e) {
      error.value = e instanceof Error ? e.message : "Не вдалося змінити етап";
    } finally {
      saving.value = 0;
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
  function card(j: Job) {
    const name = lead(j);
    return h(
      "article",
      {
        class: "kb-card",
        key: j.id,
        "data-stage": j.stage,
        draggable: !tech && !saving.value,
        onDragstart: (e: DragEvent) => {
          if (tech || saving.value) return e.preventDefault();
          dragging = j;
          e.dataTransfer?.setData("text/plain", String(j.id));
        },
        onDragend: () => {
          dragging = null;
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
            h("strong", j.name),
            h("span", { class: "kb-lead" }, [
              h("i", { "aria-hidden": true }, name.slice(0, 1).toUpperCase()),
              name,
            ]),
            tech ? null : h("b", money(j.total ?? null)),
          ],
        ),
        h("div", { class: "kb-state" }, [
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
          tech
            ? h("span", state.stages[j.stage])
            : selector(String(j.stage), "Етап проєкту №" + j.id, (v) =>
                move(j, Number(v)),
              ),
        ]),
      ],
    );
  }
  function scrollBoard(direction: number) {
    const board = host.querySelector(".kb-board");
    const lane = board?.querySelector(".kb-lane");
    if (board && lane)
      board.scrollBy({ left: direction * (lane.clientWidth + 14) });
  }

  function column(name: string, id: number) {
    const items = visible.value.filter((j) => j.stage === id);
    if (
      !items.length &&
      (filters.q.trim() || filters.scope !== "all" || filters.stage)
    )
      return null;
    return h(
      "section",
      {
        key: id,
        class: ["kb-lane", target.value === id ? "drop" : ""],
        "data-stage": id,
        onDragover: (e: DragEvent) => {
          if (dragging) {
            e.preventDefault();
            target.value = id;
          }
        },
        onDragleave: (e: DragEvent) => {
          if (
            !(e.currentTarget as Node).contains(e.relatedTarget as Node | null)
          )
            target.value = -1;
        },
        onDrop: (e: DragEvent) => {
          e.preventDefault();
          if (dragging) move(dragging, id);
          dragging = null;
          target.value = -1;
        },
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
        h("div", { class: "kb-summary" }, [
          ...scopes.map((s) =>
            h(
              "button",
              {
                "aria-pressed": filters.scope === s.id,
                onClick: () => {
                  filters.scope = s.id;
                  filters.stage = "";
                },
              },
              [s.label, h("b", jobs.value.filter(s.test).length)],
            ),
          ),
          tech
            ? null
            : h("span", ["Активні КП ", h("strong", money(subtotal))]),
        ]),
        h("div", { class: "kb-tools" }, [
          h("input", {
            type: "search",
            "aria-label": "Пошук проєктів",
            placeholder: "Назва, номер або менеджер",
            value: filters.q,
            onInput: (e: Event) =>
              (filters.q = (e.target as HTMLInputElement).value),
          }),
          selector(
            filters.stage,
            "Фільтр за етапом",
            (v) => {
              filters.stage = v;
              if (
                filters.scope === "install" ||
                (filters.scope === "active" && v === String(last))
              )
                filters.scope = "all";
            },
            true,
          ),
          h(
            "div",
            { class: "kb-switch" },
            ["Дошка", "Список"].map((label, i) =>
              h(
                "button",
                {
                  "aria-pressed": filters.list === !!i,
                  onClick: () => (filters.list = !!i),
                },
                label,
              ),
            ),
          ),
          filters.list
            ? null
            : h(
                "div",
                { class: "kb-pages" },
                [-1, 1].map((direction) =>
                  h(
                    "button",
                    {
                      "aria-label":
                        direction === 1 ? "Наступний етап" : "Попередній етап",
                      onClick: () => scrollBoard(direction),
                    },
                    direction === 1 ? "→" : "←",
                  ),
                ),
              ),
          h(
            "button",
            {
              "data-fn": "tab:list",
              disabled: !!saving.value,
              title: "Оновити проєкти",
              "aria-label": "Оновити проєкти",
            },
            "↻",
          ),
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
          : filters.list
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
      ]);
    },
  });
  host.app.mount(host);
}
Object.assign(window, { mountProjects });
