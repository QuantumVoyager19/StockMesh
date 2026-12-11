const get = id => document.getElementById("sim-" + id);
const api = "/admin/simulations";
const formatter = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 3 });
const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const percent = new Intl.NumberFormat("en-IN", { style: "percent", maximumFractionDigits: 2 });
let token, id, timer, generation = 0, report, chart;
const terminal = new Set(["completed", "cancelled", "failed"]);
StockMeshSession.current().catch(error => notice(error.message, true));

function make(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function label(value) {
  return value.replaceAll("_", " ").replace(/ paise$/, "");
}

function notice(message, error = false) {
  get("message").textContent = message;
  get("message").classList.toggle("error", error);
}

function authenticate() {
  if (get("token").value.trim()) token = get("token").value.trim();
  if (!token) throw new Error("Enter the administrator token");
  get("token").value = "";
}

async function request(path, options = {}) {
  const response = await fetch(api + path, { ...options, cache: "no-store",
    headers: { "X-Admin-Token": token, ...options.headers } });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail :
      body.detail?.map?.(item => item.msg).join(" · ") || "Request failed (" + response.status + ")");
  }
  return response;
}

function settings() {
  const value = key => Number(get(key).value);
  const body = { experiment: {
    scenario: { name: get("name").value, shops: value("shops"), products: value("products"), days: value("days"),
      participation: value("participation") / 100, freight_paise_per_km: value("freight") },
    seed: value("seed"), replications: value("reps"), allocation_solver: get("solver").value,
    strategies: [...get("form").querySelectorAll("input[name=strategy]:checked")].map(item => item.value),
    ablations: get("ablations").checked
  } };
  if (get("factor").value) {
    if (!get("alternative").value) throw new Error("Enter the alternative value for sensitivity analysis");
    body.sensitivity = { factor: get("factor").value, value: get("alternative").value };
  }
  return body;
}

function state(status) {
  get("progress").max = status.total_days;
  get("progress").value = status.completed_days;
  get("start").disabled = !terminal.has(status.state);
  get("cancel").disabled = terminal.has(status.state) || status.state === "cancelling";
  notice(label(status.state) + " · " + status.completed_days + "/" + status.total_days + " strategy days" +
    (status.current_run ? " · " + status.current_run : "") + (status.error ? " · " + status.error : ""), status.state === "failed");
}

async function poll(ticket) {
  try {
    const status = await (await request("/" + id)).json();
    if (ticket !== generation) return;
    state(status);
    if (!terminal.has(status.state)) {
      timer = setTimeout(() => poll(ticket), 550);
    } else if (status.state === "completed") {
      const current = await (await request("/" + id + "/report.json")).json();
      if (ticket !== generation) return;
      report = current;
      initializeReport();
    }
  } catch (error) {
    if (ticket === generation) {
      notice(error.message, true);
      get("start").disabled = false;
      get("cancel").disabled = true;
    }
  }
}

function open(identifier) {
  clearTimeout(timer);
  report = null;
  get("results").hidden = true;
  id = identifier;
  get("id").value = identifier;
  get("start").disabled = true;
  poll(++generation);
}

function format(value, unit, difference = false) {
  if (value === null || value === undefined) return "Unavailable";
  if (unit === "paise") return money.format(value / 100);
  if (unit === "ratio") return difference ? formatter.format(value * 100) + " pp" : percent.format(value);
  return formatter.format(value);
}

function table(id, headings, rows) {
  const root = get(id), header = make("thead"), top = make("tr"), body = make("tbody");
  for (const name of headings) {
    const column = make("th", name);
    column.scope = "col";
    top.append(column);
  }
  header.append(top);
  for (const row of rows) {
    const line = make("tr");
    for (const value of row) line.append(make("td", value));
    body.append(line);
  }
  root.replaceChildren(header, body);
}

function initializeReport() {
  get("results").hidden = false;
  get("view").options[1].disabled = !report.sensitivity;
  get("view").value = "primary";
  get("metric").replaceChildren(...Object.entries(report.units).map(([key, unit]) => {
    const option = make("option", label(key) + " · " + unit);
    option.value = key;
    return option;
  }));
  get("metric").value = "fulfilment";
  render();
}

function render() {
  if (!report) return;
  const metric = get("metric").value, unit = report.units[metric];
  const alternate = get("view").value === "sensitivity" && report.sensitivity;
  const summary = alternate ? alternate.paired_differences : report.summary;
  const interval = stats => stats.ci95 ? stats.ci95.map(value => format(value, unit, Boolean(alternate))).join(" to ") : "Unavailable";
  const chosen = report.summary.D || report.summary[Object.keys(report.summary)[0]];
  get("cards").replaceChildren(...["fulfilment", "contribution_margin_paise", "expired_packs", "freight_paise"].map(key => {
    const card = make("article", undefined, "panel metric");
    card.append(make("h3", label(key)), make("strong", format(chosen[key].mean, report.units[key])),
      make("p", (report.summary.D ? "Strategy D" : "Selected control") + " · " + chosen[key].n + " replications", "muted"));
    return card;
  }));
  table("summary", ["Strategy", "Mean", "Median", "Standard deviation", "95% confidence interval", "Replications"],
    Object.entries(summary).map(([key, group]) => [key, format(group[metric].mean, unit, Boolean(alternate)),
      format(group[metric].median, unit, Boolean(alternate)), format(group[metric].stddev, unit, Boolean(alternate)),
      interval(group[metric]), String(group[metric].n)]));
  const paired = Object.entries(report.paired_differences).map(([key, group]) => {
    const item = group[metric];
    return [key, format(item.mean, unit, true), item.ci95 ? item.ci95.map(value => format(value, unit, true)).join(" to ") : "Unavailable",
      item.relative_change_pct == null ? "Unavailable" : formatter.format(item.relative_change_pct) + "%",
      String(item.n)];
  });
  table("paired", ["Comparison", "Mean difference", "95% confidence interval", "Relative change", "Matched seeds"], paired);
  chart?.destroy();
  if (!globalThis.Chart) return;
  const series = Object.entries(summary);
  chart = new Chart(get("chart"), {
    type: "bar",
    data: { labels: series.map(([name]) => name), datasets: [{
      label: label(metric) + (alternate ? " · sensitivity difference" : " · synthetic means"),
      data: series.map(([, group]) => group[metric].mean),
      backgroundColor: series.map(([name]) => name === "D" ? "#24634e" : "#78a694")
    }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false,
      scales: { y: { ticks: { callback: value => format(value, unit, Boolean(alternate)) } } },
      plugins: { tooltip: { callbacks: { label: item =>
        format(item.raw, unit, Boolean(alternate)) + " · 95% CI " + interval(series[item.dataIndex][1][metric]) } } } }
  });
}

get("form").addEventListener("submit", async event => {
  event.preventDefault();
  get("start").disabled = true;
  try {
    authenticate();
    const payload = settings();
    notice("Starting isolated replay…");
    const reply = await request("", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    open((await reply.json()).id);
  } catch (error) {
    notice(error.message, true);
    get("start").disabled = false;
  }
});

get("open").addEventListener("click", () => {
  try {
    authenticate();
    const value = get("id").value.trim();
    if (!/^[\da-f-]{32,36}$/i.test(value)) throw new Error("Enter a valid experiment ID");
    open(value);
  } catch (error) {
    notice(error.message, true);
  }
});

get("cancel").addEventListener("click", async () => {
  try {
    state(await (await request("/" + id + "/cancel", { method: "POST" })).json());
  } catch (error) {
    notice(error.message, true);
  }
});

for (const kind of ["json", "csv"]) {
  get(kind).addEventListener("click", async () => {
    try {
      const result = await request("/" + id + "/report." + kind);
      const url = URL.createObjectURL(await result.blob());
      const link = make("a");
      link.href = url;
      link.download = "stockmesh-synthetic-" + id + "." + kind;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    } catch (error) {
      notice(error.message, true);
    }
  });
}
get("metric").addEventListener("change", render);
get("view").addEventListener("change", render);
