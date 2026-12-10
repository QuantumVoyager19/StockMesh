const get = id => document.getElementById("bi-" + id);
const tabs = [...get("sections").querySelectorAll("a")];
const names = Object.fromEntries(tabs.map(tab => [tab.hash.slice(1), tab.textContent]));
const decimal = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 6 });
const whole = new Intl.NumberFormat("en-IN");
const percent = new Intl.NumberFormat("en-IN", { style: "percent", maximumFractionDigits: 2 });
let credentials, controller, timer, chart, report, loadedQuery;
let page = 0;
const pageSize = 30;

function create(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}

function title(value) {
  const text = String(value ?? "—").replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function cash(value) {
  if (!/^-?\d+(\.0+)?$/.test(String(value))) return decimal.format(Number(value) / 100) + " INR";
  const amount = BigInt(String(value).split(".")[0]);
  const absolute = amount < 0n ? -amount : amount;
  return (amount < 0n ? "−" : "") + "₹" + whole.format(absolute / 100n) + "." + String(absolute % 100n).padStart(2, "0");
}

function format(value, unit) {
  if (value === null || value === undefined) return "Unavailable";
  if (unit === "paise") return cash(value);
  if (unit === "ratio") return percent.format(Number(value));
  return decimal.format(Number(value)) + (unit === "count" ? "" : " " + unit);
}

function notice(text, error = false) {
  get("notice").textContent = text;
  get("notice").classList.toggle("error", error);
}

function section() {
  const key = location.hash.slice(1);
  return Object.hasOwn(names, key) ? key : "overview";
}

function params(offset = page) {
  const query = new URLSearchParams({ limit: pageSize, offset: offset * pageSize });
  for (const [id, key] of Object.entries({
    start: "start", end: "end", product: "product_id", category: "category", supplier: "supplier",
    type: "transaction_type", status: "status", horizon: "horizon", interval: "interval"
  })) {
    const value = get(id).value.trim();
    if (value) query.set(key, value);
  }
  if (credentials.admin && get("shop").value) query.set("shop_id", get("shop").value);
  if (credentials.admin && section() === "sustainability") {
    for (const [id, key] of Object.entries({
      "transaction-id": "transaction_id", "independent-distance": "independent_distance_m",
      "distance-source": "distance_baseline_source", co2e: "co2e_grams_per_km", "factor-source": "factor_source"
    })) {
      const value = get(id).value.trim();
      if (value) query.set(key, value);
    }
  }
  if (get("compare").checked) query.set("compare_previous", "true");
  return query;
}

function authorize(who) {
  return who.admin ? { "X-Admin-Token": who.token } : { "Authorization": "Bearer " + who.token };
}

async function responseError(response) {
  const body = await response.json().catch(() => ({}));
  if (typeof body.detail === "string") return body.detail;
  if (Array.isArray(body.detail)) return body.detail.map(error => error.msg).join(" · ");
  return "Request failed (" + response.status + ")";
}

async function load() {
  if (!credentials) return;
  controller?.abort();
  const who = credentials, selected = section();
  get("environment").hidden = !who.admin || selected !== "sustainability";
  controller = new AbortController();
  const signal = controller.signal;
  notice("Loading " + names[selected].toLowerCase() + "…");
  get("results").hidden = true;
  get("metadata").textContent = "";
  const query = params().toString();
  try {
    const result = await fetch(who.prefix + "/" + selected + "?" + query, {
      headers: authorize(who), cache: "no-store", signal
    });
    if (!result.ok) throw new Error(await responseError(result));
    const body = await result.json();
    if (signal.aborted || who !== credentials || section() !== selected) return;
    report = body;
    loadedQuery = query;
    render(body, selected);
    const provenance = body.data_provenance.map(title).join(" · ");
    get("metadata").textContent = provenance + (body.latest_forecast_at ? " · Latest snapshot " +
      new Date(body.latest_forecast_at).toLocaleString() : "");
    notice(body.period.start + " to " + body.period.end + " (UTC) · " +
      (body.scope === "network" ? "Network scope" : "Shop " + body.shop_id));
    get("results").hidden = false;
    showTrend();
  } catch (error) {
    if (!signal.aborted) notice(error.message, true);
  }
}

function schedule() {
  controller?.abort();
  clearTimeout(timer);
  page = 0;
  timer = setTimeout(load, 240);
}

function table(element, labels, data) {
  element.replaceChildren();
  const header = create("thead"), headings = create("tr");
  for (const label of labels) {
    const cell = create("th", label);
    cell.scope = "col";
    headings.append(cell);
  }
  header.append(headings);
  const body = create("tbody");
  for (const record of data) {
    const row = create("tr");
    for (const value of record) row.append(create("td", value ?? "—"));
    body.append(row);
  }
  element.append(header, body);
}

function card(item) {
  const panel = create("article", undefined, "panel metric");
  const label = item.label + (item.product_id ? " · #" + item.product_id : "");
  const basis = title(item.basis) + (item.status === "partial" ? " · Partial coverage" : "");
  panel.append(create("h3", label), create("strong", format(item.value, item.unit)),
    create("p", basis, "basis"), create("p", item.reason || item.assumption, "definition"));
  const coverage = item.coverage;
  panel.append(create("p", "Coverage " + coverage.observed + (coverage.eligible == null ? "" : "/" + coverage.eligible) +
    " " + coverage.observation, "muted"));
  if (item.comparison) {
    const previous = item.comparison.previous_value;
    const change = item.comparison.relative_change;
    panel.append(create("p", previous == null ? item.comparison.note : "Previous period " + format(previous, item.unit) +
      (change == null ? " · " + item.comparison.note : " · Change " + percent.format(Number(change))), "muted"));
  }
  return panel;
}

function funnel(data, visible) {
  const panel = get("funnel");
  panel.hidden = !visible;
  panel.replaceChildren();
  if (!visible || !data) return;
  const stages = Object.fromEntries(data.metrics.map(item => [item.key, Number(item.value)]));
  panel.append(create("h3", "Conversion of proposals created during this period"));
  if (!stages.proposals) {
    panel.append(create("p", "No proposals in the selected cohort.", "muted"));
    return;
  }
  for (const [name, label] of [["proposals", "Created"], ["approved", "Approved"],
    ["cohort_dispatched", "Dispatched"], ["cohort_completed", "Completed"]]) {
    const step = create("div", undefined, "funnel-step");
    const gauge = create("meter");
    gauge.max = stages.proposals;
    gauge.value = stages[name];
    gauge.setAttribute("aria-label", label);
    step.append(create("span", label), gauge, create("span", whole.format(stages[name])));
    panel.append(step);
  }
}

function render(body, selected) {
  tabs.forEach(tab => tab.hash === "#" + selected ? tab.setAttribute("aria-current", "page") : tab.removeAttribute("aria-current"));
  get("heading").textContent = names[selected];
  const data = body.sections[0];
  funnel(data, selected === "transactions");
  get("metrics").replaceChildren(...(data?.metrics || []).map(card));
  get("actions").replaceChildren();
  get("series").replaceChildren(...(data?.trends || []).map((series, index) => {
    const option = create("option", series.label);
    option.value = index;
    return option;
  }));
  const records = data?.records || [];
  const keys = [...new Set(records.flatMap(row => Object.keys(row.values)))];
  if (records.length) table(get("table"), ["Record", ...keys.map(title)],
    records.map(row => [row.label, ...keys.map(key => key.endsWith("_paise") && row.values[key] != null ?
      cash(row.values[key]) : row.values[key])]));
  get("detail-panel").hidden = !records.length && !data?.has_more && !page && selected !== "recommendations";
  get("prev").disabled = page === 0;
  get("next").disabled = !(data?.has_more || body.has_more_recommendations);
  if (selected === "recommendations") {
    get("detail-panel").hidden = !page && !body.has_more_recommendations;
    get("table").replaceChildren();
    for (const item of body.recommendations) {
      const block = create("article", undefined, "panel");
      block.append(create("h3", item.action),
        create("p", title(item.priority) + " priority · Shop " + item.shop_id + " · Product #" + item.product_id),
        create("p", item.evidence), create("p", "Data quality " + title(item.data_quality), "muted"));
      if (item.benefit_paise != null) block.append(create("p", "Estimated benefit " + cash(item.benefit_paise)));
      if (["/dashboard", "/dashboard/map", "/dashboard/analytics#procurement"].includes(item.reference)) {
        const anchor = create("a", "Open supporting view");
        anchor.href = item.reference;
        block.append(anchor);
      }
      get("actions").append(block);
    }
    if (!body.recommendations.length) get("actions").append(create("p", "No recommendation meets the evidence rules.", "panel"));
  } else if (!data?.metrics.length && !records.length) {
    get("metrics").append(create("p", "No records for the selected filters.", "panel"));
  }
}

function showTrend() {
  chart?.destroy();
  chart = undefined;
  const selected = report?.sections[0]?.trends[Number(get("series").value)];
  get("chart-panel").hidden = !selected;
  if (!selected) return;
  table(get("trend-table"), ["Bucket starts", "Through", "Window", selected.unit],
    selected.points.map(point => [point.start, point.through, point.partial ? "Partial" : "Complete",
      format(point.value, selected.unit)]));
  if (!globalThis.Chart) return;
  chart = new Chart(get("chart"), {
    type: "line",
    data: {
      labels: selected.points.map(point => point.start + (point.partial ? " (partial)" : "")),
      datasets: [{ label: selected.label, data: selected.points.map(point => point.value == null ? null : Number(point.value)),
        borderColor: "#23634d", backgroundColor: "#82ad95", tension: .15, pointRadius: 3 }],
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      plugins: { tooltip: { callbacks: { label: item => format(selected.points[item.dataIndex].value, selected.unit) } } },
      scales: { y: { ticks: { callback: value => format(value, selected.unit) } } },
    },
  });
}

get("scope").addEventListener("change", () => {
  get("shop").required = get("scope").value === "shop";
  get("shop").value = get("shop").required ? "1" : "";
});
get("scope").dispatchEvent(new Event("change"));
get("access").addEventListener("submit", event => {
  event.preventDefault();
  const admin = get("scope").value === "admin";
  const token = get("token").value;
  credentials = { admin, token, prefix: admin ? "/admin/analytics" : "/shops/" + Number(get("shop").value) + "/analytics" };
  get("token").value = "";
  get("refresh").disabled = false;
  clearTimeout(timer);
  page = 0;
  load();
});
get("refresh").addEventListener("click", load);
for (const id of ["start", "end", "product", "category", "supplier", "type", "status", "horizon", "interval", "compare"]) {
  get(id).addEventListener(id === "category" || id === "supplier" ? "input" : "change", schedule);
}
window.addEventListener("hashchange", schedule);
get("series").addEventListener("change", showTrend);
get("prev").addEventListener("click", () => { page -= 1; load(); });
get("next").addEventListener("click", () => { page += 1; load(); });
get("export").addEventListener("click", async () => {
  if (!credentials || !report) return;
  const who = credentials, kind = get("export-type").value || section();
  get("export").disabled = true;
  try {
    const result = await fetch(who.prefix + "/reports/" + kind + ".csv?" + loadedQuery, { headers: authorize(who), cache: "no-store" });
    if (!result.ok) throw new Error(await responseError(result));
    const blob = await result.blob();
    if (who !== credentials) return;
    const url = URL.createObjectURL(blob), link = create("a");
    link.href = url;
    link.download = "stockmesh-" + kind + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  } catch (error) {
    if (who === credentials) notice(error.message, true);
  } finally {
    get("export").disabled = false;
  }
});
