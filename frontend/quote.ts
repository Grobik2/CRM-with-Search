import { createApp, h, ref, shallowRef } from "vue";
import { calculate, line, sale, type Item, type Meta } from "./pricing";

type Row = Item & {
  name: string;
  sku?: string;
  code?: string;
  section?: string;
  unit?: string;
};
type Field = "qty" | "client_price" | "discount_pct" | "markup";
type Edit = (key: string, field: Field, value: number | null) => void;
const fmt = new Intl.NumberFormat("uk-UA", {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const money = (n: number) => fmt.format(n) + " ₴";

function mountQuote(map: Record<string, Row>, meta: Meta, edit: Edit) {
  const rows = shallowRef(map);
  const query = ref("");
  const active = ref(Object.keys(map)[0]);
  function field(key: string, row: Row, name: Field, label: string, hint: string) {
    const initial = () => name === "markup" ? row.markup_pct ?? row.markup : row[name];
    return h("label", [label, h("input", {
      type: "number", step: "0.01", required: name === "qty",
      min: name === "markup" ? -100 : name === "discount_pct" ? 0 : 0.01,
      max: name === "discount_pct" ? 100 : undefined,
      value: initial() ?? "", placeholder: hint, "aria-label": label,
      onInput(e: Event) {
        const input = e.target as HTMLInputElement;
        if (!input.validity.valid) {
          input.setAttribute("aria-invalid","true");
          return;
        }
        input.removeAttribute("aria-invalid");
        const value = input.value === "" ? null : input.valueAsNumber;
        if (name === "markup") delete row.markup_pct;
        if (value == null) delete row[name];
        else row[name] = value;
        rows.value = { ...rows.value };
        edit(key, name, value);
      },
      onBlur(e: Event) {
        const input = e.target as HTMLInputElement;
        if (!input.validity.valid) {
          input.value = String(initial() ?? "");
          input.removeAttribute("aria-invalid");
        }
      },
    })]);
  }
  const app = createApp({
    render() {
      const all = Object.entries(rows.value);
      const total = calculate(Object.values(rows.value), meta, {}).total;
      const q = query.value.toLowerCase().trim();
      const found = all.filter(([,p]) =>
        [p.name,p.sku,p.code,p.section].join(" ").toLowerCase().includes(q));
      return h("div", {class:"quote-items"}, [
        h("div", {class:"quote-head"}, [
          h("div", [h("span", "Сума КП"), h("strong", money(total))]),
          h("input", {type:"search", placeholder:"Назва, артикул або розділ",
            "aria-label":"Знайти позицію", value:query.value,
            onInput: (e:Event) => { query.value = (e.target as HTMLInputElement).value; },
          }),
        ]),
        found.length ? null : h("p", "Позицій не знайдено"),
        ...found.map(([key,p]) => {
          const open = key === active.value || found.length === 1;
          const retail = Number(p.retail) > 0;
          const fixed = Number(p.client_price) > 0;
          return h("section", {key, class:"quote-row"}, [
            h("button", {type:"button", "aria-expanded":open,
              onClick:()=>{ active.value = open && found.length > 1 ? "" : key; }}, [
              h("strong",p.name || "Позиція без назви"),
              h("small",[p.section,p.sku || p.code].filter(Boolean).join(" · ")),
              h("div", [
                h("span",(p.qty || 1)+" "+(p.unit || "шт")+" · "+money(sale(p,meta))+" за од."),
                h("b",money(line(p,meta))),
              ]),
            ]),
            open ? h("div",{class:"quote-edit"},[
              field(key,p,"qty","Кількість", "1"),
              field(key,p,"client_price","Фіксована ціна, ₴","Авто"),
              fixed ? h("button",{type:"button",class:"btn small",onClick:()=>{
                delete p.client_price;
                rows.value={...rows.value};
                edit(key,"client_price",null);
              }},"Автоціна") : retail
                ? field(key,p,"discount_pct","Знижка, %",String(meta.tpl_discount || 0))
                : field(key,p,"markup","Націнка, %",String(meta.tpl_markup || 0)),
              h("small", fixed ? "Фіксована ціна за одиницю" : retail
                  ? "Знижка на всю позицію" : "Націнка від закупівлі"),
            ]) : null,
          ]);
        }),
      ]);
    },
  });
  app.mount("#docItems");
  return () => app.unmount();
}
Object.assign(window, { mountQuote });
