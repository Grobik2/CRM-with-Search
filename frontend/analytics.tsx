import { useState, useMemo } from "react";
import { createRoot, type Root } from "react-dom/client";
type Job = {
  id: number;
  name: string;
  lead: number;
  stage: number;
  total: number;
  profit: number | null;
};
type Person = { id: number; name: string; tasks: number; late: number };
type Props = {
  jobs: Job[];
  staff: Person[];
  orders: { pending: number; transit: number; late: number };
  stages: string[];
};
const formatter = new Intl.NumberFormat("uk-UA", { maximumFractionDigits: 2 });
function cash(n: number | null) {
  return n == null ? "—" : formatter.format(n) + " ₴";
}
const active = (j: Job) => j.stage !== 5;
function Analytics({ jobs, staff, orders, stages }: Props) {
  const [stage, setStage] = useState("active"),
    [lead, setLead] = useState(""),
    [q, setQ] = useState(""),
    [limit, setLimit] = useState(12),
    [risk, setRisk] = useState(false);
  const byId = new Map(staff.map((p) => [p.id, p.name]));
  const team = useMemo(
    () =>
      staff.map((p) => ({
        ...p,
        count: jobs.filter((j) => j.lead === p.id && active(j)).length,
      })),
    [staff, jobs],
  );
  const maxTasks = Math.max(1, ...team.map((p) => p.tasks));
  const base = useMemo(
    () =>
      jobs.filter(
        (j) =>
          (!lead || j.lead === +lead) &&
          (!risk || j.profit == null || j.profit < 0) &&
          (j.name + " №" + j.id).toLowerCase().includes(q.trim().toLowerCase()),
      ),
    [jobs, lead, risk, q],
  );
  const rows = base.filter(
    (j) =>
      stage === "all" || (stage === "active" ? active(j) : j.stage === +stage),
  );
  const known = rows.filter((j) => j.profit != null && j.total > 0);
  const sum = (list: Job[], k: "profit" | "total") =>
    list.reduce((a, j) => a + (j[k] ?? 0), 0);
  const profit = known.length ? sum(known, "profit") : null;
  const figures = [
    ["Проєкти", rows.length],
    ["Сума КП", cash(sum(rows, "total"))],
    ["Плановий прибуток", cash(profit)],
    [
      "Планова маржа",
      profit == null
        ? "—"
        : formatter.format((profit * 100) / sum(known, "total")) + " %",
    ],
  ];
  const counts = stages.map((_, i) => base.filter((j) => j.stage === i).length);
  function reset() {
    setStage("active");
    setLead("");
    setQ("");
    setRisk(false);
    setLimit(12);
  }
  return (
    <div className="insight">
      <div className="ins-tools">
        <input
          type="search"
          placeholder="Назва або № проєкту"
          aria-label="Пошук проєктів"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setLimit(12);
          }}
        />
        <select
          aria-label="Відповідальний"
          value={lead}
          onChange={(e) => {
            setLead(e.target.value);
            setLimit(12);
          }}
        >
          <option value="">Уся команда</option>
          {team.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name} · №{p.id}
            </option>
          ))}
        </select>
        <select
          aria-label="Етап"
          value={stage}
          onChange={(e) => {
            setStage(e.target.value);
            setLimit(12);
          }}
        >
          <option value="active">Активні проєкти</option>
          <option value="all">Усі етапи</option>
          {stages.map((s, i) => (
            <option key={s} value={i}>
              {s}
            </option>
          ))}
        </select>
        <button onClick={reset}>Скинути</button>
      </div>
      <div className="ins-kpis" aria-live="polite">
        {figures.map(([label, value]) => (
          <div key={label}>
            <small>{label}</small>
            <strong>{value}</strong>
          </div>
        ))}
      </div>
      <p className="ins-note">
        Прибуток і маржа за кошторисами з повною собівартістю та додатною сумою
        · {known.length} із {rows.length}. Оплати дивіться у{" "}
        <a href="/projects?section=finance">фінансах</a>.
      </p>
      <div className="ins-panels">
        <section>
          <h2>Етапи проєктів</h2>
          <small>Оберіть етап, щоб побачити проєкти нижче.</small>
          {stages.map((s, i) => (
            <button
              key={s}
              className="ins-stage"
              aria-pressed={stage === String(i)}
              onClick={() => {
                setStage(stage === String(i) ? "all" : String(i));
                setLimit(12);
              }}
            >
              <span>{s}</span>
              <i>
                <b
                  style={{
                    width: (100 * counts[i]) / Math.max(1, ...counts) + "%",
                  }}
                />
              </i>
              <strong>{counts[i]}</strong>
            </button>
          ))}
        </section>
        <section>
          <h2>Завантаженість команди</h2>
          <small>Усі відкриті задачі та активні проєкти</small>
          <div className="ins-team">
            {team.map((p) => (
              <button
                key={p.id}
                aria-pressed={lead === String(p.id)}
                onClick={() => {
                  setLead(lead === String(p.id) ? "" : String(p.id));
                  setLimit(12);
                }}
              >
                <span>
                  <b>{p.name}</b>
                  <small>
                    Проєктів · {p.count}　Задач · {p.tasks}
                  </small>
                </span>
                <span className={p.late ? "ins-red" : ""}>
                  Прострочено · {p.late}
                </span>
                <i>
                  <b style={{ width: (100 * p.tasks) / maxTasks + "%" }} />
                </i>
              </button>
            ))}
          </div>
        </section>
      </div>
      <section className="ins-orders">
        <h2>Усі доставки</h2>
        <span>
          Очікуємо <b>{orders.pending}</b>
        </span>
        <span>
          У дорозі <b>{orders.transit}</b>
        </span>
        <span className={orders.late ? "ins-red" : ""}>
          Прострочено <b>{orders.late}</b>
        </span>
        <a href="/projects?section=orders">Закупівлі →</a>
      </section>
      <section>
        <div className="row">
          <h2>Економіка проєктів</h2>
          <button
            aria-pressed={risk}
            onClick={() => {
              setRisk(!risk);
              setLimit(12);
            }}
          >
            Збиткові або без собівартості
          </button>
        </div>
        {rows.slice(0, limit).map((j) => (
          <a className="ins-job" key={j.id} href={"/projects?job=" + j.id}>
            <span>
              <b>{j.name}</b>
              <small>
                {byId.get(j.lead) || "№" + j.lead} · {stages[j.stage]}
              </small>
            </span>
            <span>
              <small>Сума КП</small>
              {cash(j.total)}
            </span>
            <span className={j.profit != null && j.profit < 0 ? "ins-red" : ""}>
              <small>Плановий прибуток</small>
              {j.profit == null ? "Неповні дані" : cash(j.profit)}
            </span>
            <span aria-hidden="true">→</span>
          </a>
        ))}
        {!rows.length && <p role="status">Проєктів за цими фільтрами немає.</p>}
        {rows.length > limit && (
          <button onClick={() => setLimit(limit + 12)}>Показати ще</button>
        )}
      </section>
    </div>
  );
}
class ManagerReport extends HTMLElement {
  root?: Root;
  disconnectedCallback() {
    this.root?.unmount();
  }
}
customElements.define("cvit-analytics", ManagerReport);
Object.assign(window, {
  mountAnalytics(host: ManagerReport, props: Props) {
    host.root = createRoot(host);
    host.root.render(<Analytics {...props} />);
  },
});
