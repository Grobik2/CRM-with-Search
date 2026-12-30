// Універсальне розпізнавання товарів на сторінці результатів пошуку постачальника.
// Виконується всередині сторінки (Playwright page.evaluate). Повертає список товарів:
// {name, price, currency, prices, stock, sku, url, how}
// Три способи: JSON-LD, таблиці (у т.ч. div-таблиці з role=row), картки товарів.
(cfg) => {
  cfg = cfg || {};
  const CUR = [
    [/грн|₴|uah/i, "UAH"], [/\$|usd|дол/i, "USD"], [/€|eur|євро/i, "EUR"],
  ];
  const NUM = "(\\d{1,3}(?:[\\s\\u00a0\\u202f]\\d{3})+|\\d+)(?:[.,](\\d{1,2}))?";
  const RE_POST = new RegExp(NUM + "\\s*(грн\\.?|₴|uah|\\$|usd|у\\.?\\s?о\\.?|дол\\.?|€|eur)", "i");
  const RE_PRE = new RegExp("(\\$|€|₴|usd|uah)\\s*" + NUM, "i");
  const RE_BARE = new RegExp("^\\s*" + NUM + "\\s*$");
  const STOCK_RE = /(в\s*наявн|є\s*в\s*наявн|наявн|немає|нема\b|відсутн|під\s*замовл|закінчу|очікуєт|в\s*дорозі|на\s*складі|склад|in\s*stock|out\s*of\s*stock|резерв|достатньо|мало|багато|>\s*\d+|\d+\s*шт)/i;
  const SKU_RE = /(артикул|арт\.|код\s*товару|код|sku|p\/n|part\s*n(?:o|umber)|модель)\s*[:#№]?\s*([A-Za-z0-9][\w\-\/\.]{2,40})/i;
  const BAD_LINK = /^(купити|в\s*кошик|детальніше|докладніше|порівняти|до\s*порівняння|в\s*обране|замовити|більше|show|buy|add|подробнее|купить)$/i;
  const MONTHLY = /\/\s*міс|на\s*місяць|в\s*кредит|кредит|частин/i;

  const txt = el => (el ? (el.innerText || el.textContent || "") : "").replace(/\s+/g, " ").trim();
  const vis = el => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none";
  };
  const num = (a, b) => parseFloat(String(a).replace(/[\s\u00a0\u202f]/g, "") + (b ? "." + b : ""));
  const curOf = s => { for (const [re, c] of CUR) if (re.test(s)) return c; return ""; };
  function parsePrice(s, defCur) {
    s = String(s || "");
    if (MONTHLY.test(s)) return null;
    let m = s.match(RE_POST);
    if (m) return { value: num(m[1], m[2]), currency: curOf(m[3]) || defCur || "" };
    m = s.match(RE_PRE);
    if (m) return { value: num(m[2], m[3]), currency: curOf(m[1]) || defCur || "" };
    if (defCur !== undefined) {
      m = s.match(RE_BARE);
      if (m) return { value: num(m[1], m[2]), currency: defCur || "" };
    }
    return null;
  }
  const abs = href => { try { return new URL(href, location.href).href; } catch (e) { return ""; } };

  const out = [];
  const push = (it, how) => {
    if (!it.name || it.name.length < 3) return;
    it.how = how;
    out.push(it);
  };

  // CMS search pages also contain unrelated prices outside the results.
  if (cfg.portal === "cms") {
    const seen = new Set();
    for (const card of document.querySelectorAll(".content-page .products .item-product")) {
      const link = card.querySelector(".caption a.name-p[href]");
      const price = card.querySelector(".caption .price-p");
      const sku = txt(card.querySelector(".caption .model-p"));
      if (!link || !sku || seen.has(sku) || !vis(price)) continue;
      const label = txt(price);
      if (!/^[\d\s]+(?:[.,]\d{1,2})?\s*(?:грн\.?|₴|UAH)$/i.test(label)) continue;
      const value = Number(label.replace(/\s|грн\.?|₴|UAH/gi, "").replace(",", "."));
      if (!(value > 0 && Number.isFinite(value))) continue;
      push({sku, name: txt(link), url: link.href, price: value, currency: "UAH"}, "cms");
      seen.add(sku);
    }
    return out.slice(0, cfg.max || 80);
  }

  // ---------- 1. JSON-LD ----------
  try {
    const walk = (o) => {
      if (!o || typeof o !== "object") return;
      if (Array.isArray(o)) return o.forEach(walk);
      const t = [].concat(o["@type"] || []).join(",");
      if (/Product/i.test(t) && o.name) {
        let off = o.offers || {};
        if (Array.isArray(off)) off = off[0] || {};
        const p = off.price || off.lowPrice;
        push({
          name: String(o.name), price: p ? parseFloat(p) : 0, currency: off.priceCurrency || "",
          stock: String(off.availability || "").replace(/.*\//, ""), sku: String(o.sku || o.mpn || ""),
          url: abs(o.url || off.url || ""), prices: [],
        }, "jsonld");
      }
      if (o.itemListElement) walk(o.itemListElement);
      if (o.item) walk(o.item);
      if (o["@graph"]) walk(o["@graph"]);
    };
    document.querySelectorAll('script[type="application/ld+json"]').forEach(s => {
      try { walk(JSON.parse(s.textContent)); } catch (e) {}
    });
  } catch (e) {}

  // ---------- 2. Таблиці ----------
  const H = {
    name: /назва|найменуван|наименован|товар|опис|description|name|product|модель/i,
    price: /ціна|цена|price|вартіст|вхід|дилер|опт|ваша|закуп|cost/i,
    rrp: /ррц|роздр|rrp|retail|рекоменд/i,
    stock: /наявн|склад|залиш|остат|stock|qty|кільк|доступ/i,
    sku: /артикул|код|sku|p\/n|part|арт\./i,
  };
  function gridRows(root) {
    if (root.tagName === "TABLE") {
      return Array.from(root.rows).map(r => Array.from(r.cells));
    }
    return Array.from(root.querySelectorAll('[role="row"]')).map(r =>
      Array.from(r.querySelectorAll('[role="cell"],[role="gridcell"],[role="columnheader"],[role="rowheader"]')));
  }
  const grids = Array.from(document.querySelectorAll('table, [role="grid"], [role="table"], [role="treegrid"]'))
    .filter(vis).filter(g => !g.closest('[role="grid"] [role="grid"]'));
  for (const g of grids) {
    const rows = gridRows(g).filter(r => r.length >= 2);
    if (rows.length < 2) continue;
    // заголовок: перший рядок з th/columnheader, або перший рядок
    let hi = rows.findIndex(r => r.some(c => c.tagName === "TH" || c.getAttribute("role") === "columnheader"));
    if (hi < 0 || hi > 3) hi = 0;
    const head = rows[hi].map(c => txt(c).toLowerCase());
    const col = {};
    const used = new Set();
    for (const k of ["rrp", "sku", "stock", "price", "name"]) {
      const i = head.findIndex((h, j) => !used.has(j) && h && h.length < 60 && H[k].test(h)
        && !(k === "price" && H.rrp.test(h)));
      if (i >= 0) { col[k] = i; used.add(i); }
    }
    const body = rows.slice(hi + 1).filter(r => r.length >= Math.max(2, head.length - 2));
    if (!body.length) continue;
    // якщо назву не знайдено по заголовку — найдовший текстовий стовпець
    if (col.name === undefined) {
      let best = -1, bl = 0;
      for (let j = 0; j < head.length; j++) {
        if (used.has(j)) continue;
        const avg = body.reduce((a, r) => a + txt(r[j]).length, 0) / body.length;
        if (avg > bl) { bl = avg; best = j; }
      }
      if (bl >= 8) col.name = best;
    }
    if (col.price === undefined) {
      // стовпець, у якому більшість клітинок — ціни
      for (let j = 0; j < head.length; j++) {
        if (j === col.name || used.has(j)) continue;
        const ok = body.filter(r => parsePrice(txt(r[j])) || parsePrice(txt(r[j]), curOf(head[j]) || undefined)).length;
        if (ok >= body.length * 0.6 && (curOf(head[j]) || body.some(r => parsePrice(txt(r[j]))))) { col.price = j; break; }
      }
    }
    if (col.name === undefined || col.price === undefined) continue;
    const hcur = curOf(head[col.price]);
    for (const r of body) {
      const nameCell = r[col.name];
      const name = txt(nameCell);
      const pr = parsePrice(txt(r[col.price]), hcur);
      if (!name || !pr || !(pr.value > 0)) continue;
      const a = nameCell && (nameCell.querySelector("a[href]") || r.map(c => c.querySelector && c.querySelector("a[href]")).find(Boolean));
      const prices = [];
      if (col.rrp !== undefined) {
        const rr = parsePrice(txt(r[col.rrp]), curOf(head[col.rrp]));
        if (rr) prices.push({ label: "РРЦ", value: rr.value, currency: rr.currency });
      }
      push({
        name: name.slice(0, 300), price: pr.value, currency: pr.currency, prices,
        stock: col.stock !== undefined ? txt(r[col.stock]).slice(0, 60) : "",
        sku: col.sku !== undefined ? txt(r[col.sku]).slice(0, 60) : "",
        url: a ? abs(a.getAttribute("href")) : "",
      }, "table");
    }
  }

  // ---------- 3. Картки ----------
  if (out.filter(x => x.how === "table").length < 2) {
    const priceEls = [];
    const all = document.body ? document.body.querySelectorAll("*") : [];
    for (const el of all) {
      if (el.closest("del,s,strike,[class*=old],[class*=Old],nav,header,footer,[class*=cart],[class*=basket],[class*=minicart]")) continue;
      // елемент, власний текст якого — ціна
      const own = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join(" ").trim();
      const t = own.length >= 1 ? txt(el) : "";
      if (!t || t.length > 45) continue;
      const p = parsePrice(t);
      if (p && p.value > 0 && vis(el)) priceEls.push([el, p]);
    }
    const cards = new Map();
    for (const [el, p] of priceEls) {
      let card = el.parentElement, depth = 0, found = null;
      while (card && card !== document.body && depth < 9) {
        const links = Array.from(card.querySelectorAll("a[href]")).filter(a => {
          const lt = txt(a);
          return lt.length >= 8 && !BAD_LINK.test(lt) && /[a-zа-яіїєґ]{3}/i.test(lt);
        });
        if (links.length) {
          if (txt(card).length > 2000) break;
          found = { card, links };
          break;
        }
        card = card.parentElement; depth++;
      }
      if (!found) continue;
      const rec = cards.get(found.card) || { links: found.links, prices: [] };
      rec.prices.push(p);
      cards.set(found.card, rec);
    }
    // прибрати картки, що містять інші картки (лишаємо найменші)
    const list = Array.from(cards.keys());
    for (const c of list) {
      if (list.some(o => o !== c && c.contains(o))) cards.delete(c);
    }
    for (const [card, rec] of cards) {
      const head = card.querySelector('h1,h2,h3,h4,h5,[class*=title],[class*=Title],[class*=name],[class*=Name]');
      let name = head && txt(head).length >= 8 && !parsePrice(txt(head)) ? txt(head) : "";
      if (!name) name = rec.links.map(txt).sort((a, b) => b.length - a.length)[0] || "";
      const link = (head && head.closest("a[href]")) || (head && head.querySelector("a[href]")) || rec.links[0];
      const ct = txt(card);
      let stock = "";
      for (const e of card.querySelectorAll("*")) {
        const t = txt(e);
        if (t && t.length <= 50 && STOCK_RE.test(t) && !e.querySelector("*:not(br):not(span):not(i):not(b)")) { stock = t; break; }
      }
      const sm = ct.match(SKU_RE);
      const ps = rec.prices.slice().sort((a, b) => a.value - b.value);
      push({
        name: name.slice(0, 300), price: ps[0].value, currency: ps[0].currency,
        prices: ps.slice(1).map(p => ({ label: "", value: p.value, currency: p.currency })),
        stock, sku: sm ? sm[2] : "", url: link ? abs(link.getAttribute("href")) : "",
      }, "card");
    }
  }

  // дублікати (одне посилання/назва)
  const seen = new Set();
  return out.filter(x => {
    const k = (x.url || "") + "|" + x.name.toLowerCase();
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  }).slice(0, cfg.max || 80);
}
