type Item = {
  price?: number;
  qty?: number;
  is_work?: boolean;
  client_price?: number;
  markup?: number;
  markup_pct?: number;
  discount_pct?: number;
  retail?: number;
  purchase?: number;
};
type Meta = { tpl_markup?: number; tpl_discount?: number };
type Costs = { travel?: number; expenses?: number };
const number = (x: unknown, fallback = 0) =>
  x === "" || x == null || !Number.isFinite(Number(x)) ? fallback : Number(x);
// Python round(x,2) rounds exact half-cent ties to even. Binary floats can
// represent these exactly only at odd multiples of one eighth.
function cents(n: number) {
  const eighths = n * 8;
  if (Number.isSafeInteger(eighths) && Math.abs(eighths % 2) === 1) {
    const floor = Math.floor(n * 100);
    return (floor + Math.abs(floor % 2)) / 100;
  }
  return Number(n.toFixed(2));
}
function sale(item: Item, meta: Meta) {
  if (number(item.client_price) > 0) return cents(number(item.client_price));
  if (number(item.retail) > 0)
    return cents(
      number(item.retail) *
        (1 - number(item.discount_pct, number(meta.tpl_discount)) / 100),
    );
  const markup = number(
    item.markup_pct,
    number(item.markup, number(meta.tpl_markup)),
  );
  return cents(number(item.purchase, number(item.price)) * (1 + markup / 100));
}
function line(item: Item, meta: Meta) {
  const qty = number(item.qty) || 1;
  return number(item.client_price) <= 0 && number(item.retail) > 0
    ? cents(
        number(item.retail) *
          qty *
          (1 - number(item.discount_pct, number(meta.tpl_discount)) / 100),
      )
    : cents(sale(item, meta) * qty);
}
function calculate(items: Item[], meta: Meta, costs: Costs) {
  let goods = 0,
    work = 0,
    purchases = 0,
    wages = 0,
    missing = 0;
  for (const item of items) {
    const cost = number(item.price) * (number(item.qty) || 1);
    if (cost <= 0) missing++;
    if (item.is_work) {
      work += line(item, meta);
      wages += cost;
    } else {
      goods += line(item, meta);
      purchases += cost;
    }
  }
  const total = goods + work,
    cost = purchases + wages;
  const profit = missing
    ? null
    : cents(
        total -
          wages -
          purchases -
          number(costs.travel) -
          number(costs.expenses),
      );
  const markup = missing || !cost ? null : (100 * (total - cost)) / cost;
  return { goods, work, total, purchases, wages, profit, missing, markup };
}
export { calculate, sale, line, type Item, type Meta, type Costs };
