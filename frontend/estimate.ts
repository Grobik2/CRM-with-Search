import "./quote";
import { createApp, h, shallowRef, Teleport } from "vue";
import {
  calculate,
  sale,
  line,
  type Item,
  type Meta,
  type Costs,
} from "./pricing";
const summary = shallowRef(calculate([], {}, {}));
const fmt = new Intl.NumberFormat("uk-UA", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const money = (n: number | null) => (n === null ? "—" : fmt.format(n) + " ₴");
const metric = (label: string, value: string, cls = "") =>
  h("div", { class: "est-metric " + cls }, [
    h("span", label),
    h("strong", value),
  ]);
Object.assign(window, {
  estimate: {
    sale,
    line,
    update: (items: Item[], meta: Meta, costs: Costs) =>
      (summary.value = calculate(items, meta, costs)),
  },
});
createApp({
  render() {
    const s = summary.value;
    const markup =
      s.markup === null
        ? "—"
        : s.markup.toLocaleString("uk-UA", { maximumFractionDigits: 1 }) + " %";
    return h("div", { class: "est-summary" }, [
      metric("Товари", money(s.goods)),
      metric("Роботи", money(s.work)),
      metric("Націнка", markup),
      metric(
        "Плановий прибуток",
        money(s.profit),
        s.profit !== null && s.profit < 0 ? "loss" : "",
      ),
      metric("Сума КП", money(s.total), "grand"),
      s.missing
        ? h(
            "a",
            { href: "#tableWrap", class: "est-warning" },
            "Без собівартості · " + s.missing,
          )
        : null,
      h(Teleport, { to: "#totals" }, [
        metric("Націнка", markup, "mobile-markup"),
        metric("Сума КП", money(s.total), "mobile-markup"),
        metric("Закупівля товарів", money(s.purchases)),
        metric("Собівартість робіт", money(s.wages)),
        metric(
          "Маржа до витрат",
          money(s.missing ? null : s.total - s.purchases - s.wages),
        ),
        metric("У т. ч. ПДВ 20%", money((s.total * 0.2) / 1.2)),
      ]),
    ]);
  },
}).mount("#estimateSummary");
