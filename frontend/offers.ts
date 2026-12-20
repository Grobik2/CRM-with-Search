import "./catalog";
import { createApp, h, ref, shallowRef, nextTick } from "vue";
type Offer = { site: string; sku: string; name: string; price: number };
type Job = {
  id: number;
  name: string;
  archived: boolean;
  rev: number;
  stage: number;
};
type Point = { day: string; price: number };
const dialog = document.createElement("dialog");
dialog.id = "offer-dialog";
dialog.setAttribute("aria-labelledby", "offer-title");
document.body.append(dialog);
const offer = shallowRef<Offer>(),
  jobs = shallowRef<Job[]>([]),
  points = shallowRef<Point[]>([]);
const history = ref(false),
  busy = ref(false),
  error = ref(""),
  saved = ref(0),
  qty = ref("1"),
  chosen = ref("");
let generation = 0;
async function request(path: string, body?: unknown) {
  const res = await fetch(
    "/api/projects" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "Не вдалося виконати запит",
    );
  return data;
}
async function show(p: Offer, chart: boolean) {
  const token = ++generation;
  offer.value = p;
  history.value = chart;
  error.value = "";
  saved.value = 0;
  busy.value = true;
  qty.value = "1";
  chosen.value = "";
  jobs.value = [];
  points.value = [];
  await nextTick();
  dialog.showModal();
  try {
    const data = await request(
      chart
        ? "/history?" +
            new URLSearchParams({ sku: p.sku, site: p.site, days: "90" })
        : "",
    );
    if (token !== generation) return;
    if (chart) points.value = data;
    else
      jobs.value = data.jobs.filter((j: Job) => !j.archived && j.stage !== 5);
  } catch (e) {
    if (token === generation) error.value = String(e);
  } finally {
    if (token === generation) busy.value = false;
  }
}
async function submit(e: Event) {
  e.preventDefault();
  const job = jobs.value.find((j) => j.id === Number(chosen.value)),
    p = offer.value;
  if (!job || !p || busy.value) return;
  busy.value = true;
  error.value = "";
  const token = generation;
  try {
    await request("/" + job.id + "/catalog-item", {
      site: p.site,
      sku: p.sku,
      name: p.name,
      price: p.price,
      qty: Number(qty.value),
      rev: job.rev,
    });
    if (token === generation) saved.value = job.id;
  } catch (err) {
    if (token === generation)
      error.value = err instanceof Error ? err.message : "Перевірте з’єднання";
  } finally {
    if (token === generation) busy.value = false;
  }
}
function graph() {
  const rows = points.value;
  if (!rows.length)
    return h(
      "p",
      "Для цього артикулу ще немає історії. Ціни фіксуються під час синхронізації прайсів.",
    );
  const prices = rows.map((r) => r.price),
    min = Math.min(...prices),
    max = Math.max(...prices);
  const start = Date.parse(rows[0].day),
    end = Date.parse(rows[rows.length - 1].day);
  const coords = rows.map((r) => [
    10 + (380 * (Date.parse(r.day) - start)) / (end - start || 1),
    max === min ? 65 : 115 - (100 * (r.price - min)) / (max - min),
  ]);
  return h("div", [
    h(
      "p",
      rows.length === 1
        ? "Доступна одна ціна"
        : "Діапазон за 90 днів · " + min + " – " + max + " грн",
    ),
    h(
      "svg",
      {
        viewBox: "0 0 400 130",
        role: "img",
        "aria-label": "Динаміка цін у гривнях",
      },
      [
        h("polyline", {
          points: coords.map((c) => c.join(",")).join(" "),
          stroke: "currentColor",
          "stroke-width": 3,
          fill: "none",
        }),
        ...coords.map(([cx, cy], i) =>
          h("circle", { cx, cy, r: 4, fill: "currentColor" }, [
            h("title", rows[i].day + " · " + prices[i] + " грн"),
          ]),
        ),
      ],
    ),
    h(
      "div",
      { class: "price-log" },
      rows
        .slice()
        .reverse()
        .map((r) => h("div", [r.day, h("b", r.price + " грн")])),
    ),
  ]);
}
createApp({
  render() {
    const p = offer.value;
    if (!p) return null;
    return h("form", { onSubmit: submit }, [
      h(
        "h2",
        { id: "offer-title" },
        history.value ? "Історія цін" : "Додати до кошторису",
      ),
      h("div", p.name),
      h("strong", p.site + " · " + p.price + " грн"),
      busy.value ? h("p", { role: "status" }, "Зачекайте…") : null,
      error.value ? h("p", { role: "alert" }, error.value) : null,
      history.value
        ? !busy.value && !error.value
          ? graph()
          : null
        : saved.value
          ? h(
              "a",
              { href: "/proposal?project=" + saved.value },
              "Додано · Відкрити кошторис →",
            )
          : jobs.value.length
            ? h("div", { class: "offer-fields" }, [
                h("label", [
                  "Активний проєкт",
                  h(
                    "select",
                    {
                      required: true,
                      value: chosen.value,
                      onChange: (e: Event) =>
                        (chosen.value = (e.target as HTMLSelectElement).value),
                    },
                    [
                      h("option", { value: "" }, "Виберіть проєкт"),
                      ...jobs.value.map((j) =>
                        h(
                          "option",
                          { value: String(j.id) },
                          "№" + j.id + " · " + j.name,
                        ),
                      ),
                    ],
                  ),
                ]),
                h("label", [
                  "Кількість, шт",
                  h("input", {
                    type: "number",
                    min: 0.01,
                    max: 1000000,
                    step: 0.01,
                    required: true,
                    value: qty.value,
                    onInput: (e: Event) =>
                      (qty.value = (e.target as HTMLInputElement).value),
                  }),
                ]),
                h(
                  "small",
                  "Якщо така позиція вже є за цією ціною, її кількість збільшиться.",
                ),
                h(
                  "button",
                  { type: "submit", disabled: busy.value || !chosen.value },
                  "Додати · " +
                    (Number(qty.value) * p.price).toLocaleString("uk-UA", {
                      maximumFractionDigits: 2,
                    }) +
                    " грн",
                ),
              ])
            : !busy.value && !error.value
              ? h("a", { href: "/projects" }, "Створити активний проєкт →")
              : null,
      h("button", { type: "button", onClick: () => dialog.close() }, "Закрити"),
    ]);
  },
}).mount(dialog);
Object.assign(window, { showOffer: show });
