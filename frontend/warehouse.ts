import { createApp, h, ref, shallowRef, type App } from "vue";
type Lot = {
  id: number;
  version: number;
  oid: number;
  name: string;
  sku: string;
  project: string;
  place: string;
  state: number;
  qty: string;
  unit: string;
  serial: string | null;
  warranty: string | null;
  days: number | null;
  team: number[];
  holder: number | null;
  history: {
    action: string;
    stamp: string;
    qty: string;
    actor: number;
    holder: number | null;
  }[];
};
type Stock = {
  rows: Lot[];
  places: string[];
  levels: {
    asset: number;
    name: string;
    place: string;
    sku: string;
    unit: string;
    minimum: string;
    free: string;
    shortage: string;
  }[];
};
type Tools = {
  tech: boolean;
  canEdit?: boolean;
  canReceive?: boolean;
  people: { id: number; role: string; name: string }[];
  byId: (id: number) => string;
  api: (path: string, data?: unknown, method?: string) => Promise<any>;
  scan: () => Promise<string>;
  photo: (f: File) => Promise<string>;
  receive: () => void;
  print: (x: Lot) => Promise<void>;
};
class Warehouse extends HTMLElement {
  app?: App;
  disconnectedCallback() {
    this.app?.unmount();
  }
}
customElements.define("cvit-warehouse", Warehouse);
const states = ["Вільно", "У резерві", "У монтажника", "Встановлено"];
const tag = (x: Lot) => "CVIT-" + x.id + "-L";
const norm = (s: string) => s.trim().toUpperCase();
const value = (e: Event) => (e.target as HTMLInputElement).value;
function mountWarehouse(host: Warehouse, initial: Stock, t: Tools) {
  const stock = shallowRef(initial),
    place = ref(""),
    status = ref(""),
    query = ref(""),
    busy = ref(false),
    notice = ref(""),
    error = ref(""),
    active = ref(0);
  const counting = ref(false),
    code = ref(""),
    counts = ref<Record<number, string>>({});
  const eligible = () =>
    stock.value.rows.filter((x) => x.place === place.value && x.state < 2);
  const counted = () => eligible().filter((x) => counts.value[x.id]?.trim());
  async function run(fn: () => Promise<void>) {
    if (busy.value) return;
    busy.value = true;
    error.value = notice.value = "";
    try {
      await fn();
    } catch (e) {
      error.value = String((e as Error).message || e);
    } finally {
      busy.value = false;
    }
  }
  async function save(url: string, data: unknown, method = "POST") {
    const res = await t.api("/warehouse" + url, data, method);
    active.value = 0;
    if (url === "/count") {
      counts.value = {};
      counting.value = false;
      notice.value = `Перевірено партій · ${res.checked}. Розбіжностей · ${res.differences}. Залишки без змін.`;
    } else notice.value = "Збережено";
    try {
      stock.value = await t.api("/warehouse/overview");
    } catch {
      throw Error("Зміни записано. Оновіть сторінку для перегляду.");
    }
  }
  const btn = (label: string, fn: () => void, cls = "") =>
    h(
      "button",
      { type: "button", class: cls, disabled: busy.value, onClick: fn },
      label,
    );
  function scanCode(raw: string) {
    const key = norm(raw);
    if (!key) return;
    if (!counting.value) {
      query.value = key;
      return;
    }
    const matches = eligible().filter((x) =>
      [tag(x), x.serial, x.sku].some((s) => s && norm(s) === key),
    );
    if (matches.length !== 1)
      throw Error(
        matches.length
          ? "Кілька партій. Скануйте етикетку CVIT або введіть кількість вручну."
          : "Код не знайдено на цьому складі серед вільних та зарезервованих партій.",
      );
    const x = matches[0];
    const qty = Number(counts.value[x.id] || 0);
    if (x.serial && qty >= 1) throw Error("Цей серійний номер уже враховано");
    counts.value[x.id] = String(+(qty + 1).toFixed(10));
    notice.value = `№${x.id} · ${x.name} · факт ${counts.value[x.id]} ${x.unit}`;
  }
  function scanners() {
    return [
      btn("Сканувати", () => run(async () => scanCode(await t.scan()))),
      h("label", { class: "wh-photo" }, [
        "Фото коду",
        h("input", {
          type: "file",
          accept: "image/*",
          capture: "environment",
          disabled: busy.value,
          onChange: (e: Event) => {
            const input = e.target as HTMLInputElement,
              f = input.files?.[0];
            input.value = "";
            if (f) run(async () => scanCode(await t.photo(f)));
          },
        }),
      ]),
    ];
  }
  function stocktake() {
    const rows = eligible(),
      selected = counted();
    return h("section", { class: "wh-box" }, [
      h("strong", "Інвентаризація · " + place.value),
      h(
        "p",
        "Кожне сканування додає одиницю. Для відсутнього товару введіть 0. Порожні рядки пропускаються. Звірка фіксує розбіжності без списання.",
      ),
      h(
        "form",
        {
          class: "wh-bar",
          onSubmit: (e: Event) => {
            e.preventDefault();
            const raw = code.value;
            code.value = "";
            run(async () => scanCode(raw));
          },
        },
        [
          h("input", {
            placeholder: "Етикетка, S/N або артикул + Enter",
            value: code.value,
            onInput: (e: Event) => (code.value = value(e)),
          }),
          h("button", { disabled: busy.value }, "Додати 1"),
          ...scanners(),
        ],
      ),
      h("div", { class: "wh-bar" }, [
        btn(
          "Записати звірку (" + selected.length + ")",
          () =>
            run(async () => {
              if (!selected.length) throw Error("Вкажіть фактичну кількість");
              if (selected.some((x) => Number(counts.value[x.id]) < 0))
                throw Error("Кількість не може бути від’ємною");
              await save("/count", {
                place: place.value,
                counts: selected.map((x) => ({
                  asset: x.id,
                  version: x.version,
                  qty: counts.value[x.id],
                })),
              });
            }),
          "primary",
        ),
        btn("Скасувати", () => {
          if (!selected.length || confirm("Скасувати введені підрахунки?")) {
            counts.value = {};
            counting.value = false;
            notice.value = error.value = "";
          }
        }),
      ]),
      ...rows.map((x) =>
        h("div", { class: "wh-count", key: x.id }, [
          h("div", [
            h("strong", `№${x.id} · ${x.name}`),
            h(
              "small",
              [x.sku, x.serial, x.project, states[x.state]]
                .filter(Boolean)
                .join(" · "),
            ),
          ]),
          h("span", "Облік " + Number(x.qty) + " " + x.unit),
          h("input", {
            type: "number",
            step: "any",
            min: 0,
            disabled: busy.value,
            placeholder: "Факт",
            "aria-label": "Факт №" + x.id,
            value: counts.value[x.id] || "",
            onInput: (e: Event) => (counts.value[x.id] = value(e)),
          }),
          h(
            "b",
            counts.value[x.id]
              ? "Δ " + Number((+counts.value[x.id] - Number(x.qty)).toFixed(10))
              : "—",
          ),
        ]),
      ),
      !rows.length ? "Немає партій для звірки" : null,
    ]);
  }
  function minimum(id: number, location: string, current = "") {
    return btn("Мінімум · " + (current || "задати"), () =>
      run(async () => {
        const amount = prompt(
          "Мінімальний вільний залишок · " + location + " (0 видаляє поріг)",
          current,
        );
        if (amount?.trim())
          await save(
            "/" + id + "/minimum",
            { place: location, amount: amount.trim().replace(",", ".") },
            "PUT",
          );
      }),
    );
  }
  function editor(x: Lot) {
    const destinations = stock.value.places.filter((s) => s !== x.place);
    const submit = (action: string, label: string) =>
      h("button", { value: action, disabled: busy.value }, label);
    return h(
      "form",
      {
        onSubmit: (e: SubmitEvent) => {
          e.preventDefault();
          const action = (e.submitter as HTMLButtonElement)?.value;
          if (
            !action ||
            (action === "install" &&
              !confirm("Підтвердити встановлення цієї партії?"))
          )
            return;
          const data = Object.fromEntries(
            new FormData(e.target as HTMLFormElement),
          );
          run(() =>
            save("/" + x.id, {
              ...data,
              action,
              version: x.version,
              warranty: data.warranty || null,
              holder: Number(data.holder) || null,
            }),
          );
        },
      },
      [
        h("div", { class: "grid" }, [
          h("label", [
            "Кількість",
            h("input", {
              type: "number",
              name: "qty",
              step: "any",
              required: true,
              min: 0,
              max: x.qty,
              readonly: x.state >= 2 || !!x.serial,
              defaultValue: x.qty,
            }),
          ]),
          h("label", [
            "Серійний номер",
            h("input", {
              name: "serial",
              maxlength: 160,
              defaultValue: x.serial || "",
            }),
          ]),
          h("label", [
            "Гарантія до",
            h("input", {
              type: "date",
              name: "warranty",
              defaultValue: x.warranty || "",
            }),
          ]),
          x.state === 1
            ? h("label", [
                "Монтажник",
                h("select", { name: "holder" }, [
                  h("option", { value: "" }, "Оберіть для видачі"),
                  ...t.people
                    .filter(
                      (p) => p.role === "installer" && x.team.includes(p.id),
                    )
                    .map((p) => h("option", { value: p.id }, p.name)),
                ]),
              ])
            : null,
        ]),
        h("div", { class: "wh-bar" }, [
          submit("edit", "Зберегти дані"),
          h(
            "button",
            {
              type: "button",
              disabled: busy.value,
              onClick: (e: Event) => {
                const input = (
                  e.target as HTMLButtonElement
                ).form!.elements.namedItem("serial") as HTMLInputElement;
                run(async () => {
                  const s = await t.scan();
                  if (s) input.value = s;
                });
              },
            },
            "Сканувати S/N",
          ),
          x.state === 0
            ? submit("reserve", "У резерв")
            : x.state === 1
              ? [submit("issue", "Видати"), submit("release", "Зняти резерв")]
              : x.state === 2
                ? [
                    submit("install", "Встановлено"),
                    submit("return", "Повернути в резерв"),
                  ]
                : null,
        ]),
        x.state < 2 && destinations.length
          ? h("div", { class: "wh-bar" }, [
              h(
                "select",
                { name: "destination", "aria-label": "Куди перемістити" },
                destinations.map((s) => h("option", { value: s }, s)),
              ),
              submit("transfer", "Перемістити"),
            ])
          : null,
      ],
    );
  }
  function card(x: Lot) {
    const open = active.value === x.id;
    return h("article", { class: "wh-box", key: x.id }, [
      h(
        "button",
        {
          class: "wh-lot",
          "aria-expanded": open,
          onClick: () => (active.value = open ? 0 : x.id),
        },
        [
          h("div", [
            h("strong", x.name),
            h(
              "small",
              [
                "№" + x.id,
                x.sku,
                x.place,
                x.project,
                x.holder ? t.byId(x.holder) : "",
              ]
                .filter(Boolean)
                .join(" · "),
            ),
          ]),
          h("span", { class: "badge" }, states[x.state]),
          h("b", Number(x.qty) + " " + x.unit),
          open ? "−" : "+",
        ],
      ),
      x.serial || x.warranty
        ? h(
            "small",
            [
              x.serial ? "S/N " + x.serial : "",
              x.days !== null
                ? "Гарантія до " +
                  x.warranty +
                  (x.days < 0 ? " · закінчилась" : " · " + x.days + " дн.")
                : "",
            ]
              .filter(Boolean)
              .join(" · "),
          )
        : null,
      open
        ? [
            h("p", "Закупівля №" + x.oid + " · " + tag(x)),
            !t.tech && t.canEdit !== false ? editor(x) : null,
            h("div", { class: "wh-bar" }, [
              btn("Друк етикетки", () => run(() => t.print(x))),
              t.tech || t.canEdit === false
                ? null
                : minimum(
                    x.id,
                    x.place,
                    stock.value.levels.find(
                      (l) =>
                        l.place === x.place &&
                        l.unit === x.unit &&
                        (x.sku
                          ? norm(l.sku || "") === norm(x.sku)
                          : !l.sku && norm(l.name) === norm(x.name)),
                    )?.minimum,
                  ),
            ]),
            h("details", [
              h("summary", "Історія руху"),
              ...x.history.map((m) =>
                h(
                  "p",
                  [
                    m.stamp,
                    m.action,
                    m.qty,
                    t.byId(m.actor),
                    m.holder ? t.byId(m.holder) : "",
                  ]
                    .filter(Boolean)
                    .join(" · "),
                ),
              ),
            ]),
          ]
        : null,
    ]);
  }
  function browse() {
    const { rows, places, levels } = stock.value;
    const local = rows.filter((x) => !place.value || x.place === place.value);
    const q = norm(query.value);
    const shown = local.filter(
      (x) =>
        (!status.value ||
          (status.value === "soon"
            ? x.days !== null && x.days >= 0 && x.days <= 30
            : status.value === "expired"
              ? x.days !== null && x.days < 0
              : x.state === +status.value)) &&
        [
          x.name,
          x.sku,
          x.serial,
          x.project,
          x.oid,
          x.holder ? t.byId(x.holder) : "",
          tag(x),
        ]
          .join(" ")
          .toUpperCase()
          .includes(q),
    );
    const limits = levels.filter(
      (l) => !place.value || l.place === place.value,
    );
    return [
      h("div", { class: "wh-bar" }, [
        h(
          "select",
          {
            "aria-label": "Склад",
            value: place.value,
            onChange: (e: Event) => (place.value = value(e)),
          },
          [
            h("option", { value: "" }, "Усі склади"),
            ...places.map((s) => h("option", { value: s }, s)),
          ],
        ),
        t.tech || t.canEdit === false
          ? null
          : [
              btn("＋ Склад", () =>
                run(async () => {
                  const name = prompt("Назва складу");
                  if (name) await save("/places", { name });
                }),
              ),
              btn("Інвентаризація", () => {
                if (!place.value && places.length > 1) {
                  error.value = "Спершу виберіть один склад";
                  return;
                }
                place.value ||= places[0];
                counting.value = true;
                error.value = notice.value = code.value = "";
              }),
            ],
        !t.tech && t.canReceive !== false ? btn("＋ Приймання за ТТН", () => t.receive(), "primary") : null,
      ]),
      h(
        "div",
        { class: "wh-stats" },
        states.map((s, i) =>
          h(
            "button",
            {
              "aria-pressed": status.value === String(i),
              onClick: () =>
                (status.value = status.value === String(i) ? "" : String(i)),
            },
            [s, h("b", local.filter((x) => x.state === i).length)],
          ),
        ),
      ),
      limits.length
        ? h("details", { class: "wh-box" }, [
            h(
              "summary",
              "Нижче мінімуму · " +
                limits.filter((l) => +l.shortage > 0).length +
                " / " +
                limits.length,
            ),
            ...limits.map((l) =>
              h("div", { class: "wh-bar" }, [
                h(
                  "span",
                  `${l.place} · ${l.name} ${l.sku || ""} · вільно ${+l.free} ${l.unit}`,
                ),
                +l.shortage
                  ? h(
                      "strong",
                      { class: "wh-alert" },
                      "Бракує " + Number(l.shortage),
                    )
                  : null,
                minimum(l.asset, l.place, l.minimum),
              ]),
            ),
          ])
        : null,
      h("div", { class: "wh-bar" }, [
        h("input", {
          type: "search",
          placeholder: "Назва, S/N, монтажник, проєкт, артикул",
          value: query.value,
          onInput: (e: Event) => (query.value = value(e)),
        }),
        ...scanners(),
        h(
          "select",
          {
            value: status.value,
            "aria-label": "Стан",
            onChange: (e: Event) => (status.value = value(e)),
          },
          [
            h("option", { value: "" }, "Усі партії"),
            ...states.map((s, i) => h("option", { value: String(i) }, s)),
            h("option", { value: "soon" }, "Гарантія до 30 днів"),
            h("option", { value: "expired" }, "Гарантія закінчилась"),
          ],
        ),
      ]),
      h(
        "small",
        t.tech
          ? "Обладнання, видане вам"
          : "Приймання на склад «Основний». Резерв діє в межах проєкту закупівлі. Для одного S/N вкажіть кількість 1. Мінімум враховує вільні залишки доступних проєктів.",
      ),
      ...(shown.length ? shown.map(card) : [h("p", "Партій немає")]),
    ];
  }
  host.app = createApp({
    render: () =>
      h("div", { class: "wh-root" }, [
        error.value || notice.value
          ? h(
              "div",
              {
                class: ["wh-box", "wh-msg", error.value ? "wh-alert" : ""],
                role: "status",
              },
              error.value || notice.value,
            )
          : null,
        counting.value ? stocktake() : browse(),
      ]),
  });
  host.app.mount(host);
}
Object.assign(window, { mountWarehouse });
