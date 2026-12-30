import assert from "node:assert/strict";
import { build } from "esbuild";
const { outputFiles } = await build({
  entryPoints: ["pricing.ts"],
  bundle: true,
  write: false,
  format: "esm",
});
const { calculate, line } = await import(
  "data:text/javascript;base64," +
    Buffer.from(outputFiles[0].contents).toString("base64")
);
const goods = { price: 100, qty: 2, markup: 20 };
const labor = { price: 20, qty: 1.5, is_work: true, client_price: 50 };
const totals = calculate([goods, labor], {}, { travel: 10, expenses: 5 });
assert.deepEqual(totals, {
  goods: 240,
  work: 75,
  total: 315,
  purchases: 200,
  wages: 30,
  profit: 70,
  missing: 0,
  markup: (100 * 85) / 230,
});
assert.equal(calculate([goods, { ...labor, price: 0 }], {}, {}).profit, null);
assert.equal(
  line({ ...goods, retail: 10.25, qty: 3 }, { tpl_discount: 10 }),
  27.68,
);
assert.equal(line({ ...goods, retail: 90, client_price: 10.125 }, {}), 20.24);
assert.equal(line({ price: 100 }, { tpl_markup: 15 }), 115);
assert.equal(calculate([goods], {}, { travel: 100 }).profit, -60);
