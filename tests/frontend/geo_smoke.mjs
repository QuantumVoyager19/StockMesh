import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { verifyAnalytics } from "./business_smoke.mjs";
import { verifySimulation } from "./simulation_smoke.mjs";

const [base, chrome, scratch, planningFile, scenario] = process.argv.slice(2);
const profile = join(scratch, "chrome-profile");
const browser = spawn(chrome, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`,
  "--disable-background-networking", "--disable-component-update", "--no-first-run", "about:blank"],
{ windowsHide: true, stdio: "ignore" });
let socket;
let id = 0;
const pending = new Map(), exceptions = [], requests = [], failed = [];
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function until(action, description) {
  for (let i = 0; i < 100; i++) {
    const result = await action();
    if (result) return result;
    await sleep(100);
  }
  const pageStatus = socket && await evaluate(`document.querySelector('#geo-status')?.innerText`);
  throw new Error(`Timed out waiting for ${description}. ${JSON.stringify({ pageStatus, exceptions, failed, requests })}`);
}

function cdp(method, params) {
  return new Promise((resolve, reject) => {
    pending.set(++id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const result = await cdp("Runtime.evaluate", { expression, returnByValue: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
  return result.result.value;
}

try {
  const port = await until(async () => {
    try { return (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split(/\r?\n/)[0]; }
    catch (error) { if (error.code !== "ENOENT") throw error; }
  }, "Chrome debugging port");
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });
  socket.addEventListener("message", event => {
    const message = JSON.parse(event.data);
    if (message.method === "Runtime.exceptionThrown") {
      const detail = message.params.exceptionDetails;
      exceptions.push(detail.exception?.description || detail.exception?.value || `${detail.text} at ${detail.url}:${detail.lineNumber}`);
    }
    if (message.method === "Network.requestWillBeSent") requests.push(message.params.request.url);
    if (message.method === "Network.responseReceived" && message.params.response.status >= 400) {
      failed.push([message.params.response.status, message.params.response.url]);
    }
    if (message.id) {
      const entry = pending.get(message.id);
      pending.delete(message.id);
      if (message.error) entry.reject(new Error(message.error.message));
      else entry.resolve(message.result);
    }
  });
  await Promise.all([cdp("Runtime.enable"), cdp("Network.enable"), cdp("Page.enable")]);
  await cdp("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  if (scenario === "analytics" || scenario === "simulation") {
    const verify = scenario === "analytics" ? verifyAnalytics : verifySimulation;
    await verify({ cdp, evaluate, until, base, scratch, requests });
    assert.deepEqual(exceptions, []);
    assert.deepEqual(failed, []);
    assert.ok(requests.every(url => url.startsWith(base) || url.startsWith("blob:" + base) ||
      url.startsWith("data:") || url === "about:blank"));
    console.log("Verified " + scenario + " interactions, Chart.js, authenticated exports and mobile layout in Chrome.");
  } else {
  await cdp("Page.navigate", { url: `${base}/dashboard/map` });
  await until(() => evaluate('!!document.querySelector("#geo-map.leaflet-container")'), "Leaflet initialization");
  assert.ok(await evaluate('typeof L.heatLayer === "function" && typeof L.markerClusterGroup === "function"'));
  await evaluate(`(() => {
    const scope = document.querySelector('#geo-scope');
    scope.value = 'admin'; scope.dispatchEvent(new Event('change'));
    document.querySelector('#geo-token').value = ${JSON.stringify(process.env.STOCKMESH_GEO_BROWSER_TOKEN)};
    document.querySelector('#geo-connect').requestSubmit();
  })()`);
  await until(() => evaluate('document.querySelector("#geo-rows").innerText.includes("Shortage Market")'), "authorized shops");
  assert.ok(await evaluate(`document.querySelector("#geo-rows").innerText.includes("<b>literal</b>") && !document.querySelector("#geo-rows b")`));
  await evaluate(`(() => {
    const product = document.querySelector('#geo-product');
    product.value = '1001'; product.dispatchEvent(new Event('change'));
    document.querySelector('#geo-layers [value=heat]').click();
    const metric = document.querySelector('#geo-metric');
    metric.value = 'predicted'; metric.dispatchEvent(new Event('change'));
  })()`);
  await until(() => evaluate('document.querySelector("#geo-rows").innerText.includes("intensity")'), "predicted heat layer");
  assert.ok(requests.some(url => url.includes("/admin/geo/heat?") && url.includes("product_id=1001") && url.includes("metric=predicted") && url.includes("west=")));
  assert.ok(await evaluate('document.querySelector("#geo-heat-legend").innerText.includes("Heat smoothing is visual")'));
  await evaluate(`(() => {
    const name = document.querySelector('#geo-name');
    name.value = 'Shortage'; name.dispatchEvent(new Event('input'));
    document.querySelector('#geo-layers [value=heat]').click();
  })()`);
  await until(() => evaluate(`document.querySelector('#geo-rows').innerText.includes('Shortage Market') && !document.querySelector('#geo-rows').innerText.includes('literal')`), "debounced business filter");
  await evaluate(`document.querySelector('#geo-map .leaflet-marker-icon[title*="Shortage Market"]').click()`);
  assert.ok(await evaluate(`document.querySelector('.leaflet-popup').innerText.includes('Shortage Market')`));
  const planning = await readFile(planningFile, "utf8");
  await evaluate(`(() => {
    document.querySelector('#geo-preview-panel').open = true;
    document.querySelector('#geo-preview-json').value = ${JSON.stringify(planning)};
    document.querySelector('#geo-preview').click();
  })()`);
  await until(() => evaluate('document.querySelector("#geo-status").innerText.includes("Planning preview")'), "computed optimization preview");
  assert.ok(await evaluate(`['candidate', 'allocation', 'procurement', 'vehicle route'].every(kind => document.querySelector('#geo-rows').innerText.includes(kind))`));
  assert.ok(await evaluate(`document.querySelectorAll('#geo-map path[stroke-dasharray]').length > 0`));
  const screenshot = await cdp("Page.captureScreenshot", { format: "png" });
  await writeFile(process.env.STOCKMESH_GEO_BROWSER_SCREENSHOT || join(scratch, "network-map.png"), Buffer.from(screenshot.data, "base64"));
  await cdp("Emulation.setDeviceMetricsOverride", { width: 420, height: 900, deviceScaleFactor: 1, mobile: false });
  await until(() => evaluate(`innerWidth === 420 && document.documentElement.scrollWidth <= 420 && document.querySelector('#geo-map').clientHeight >= 300`), "420px layout without horizontal overflow");
  await evaluate(`document.querySelector('a[href="/dashboard"]').click()`);
  await until(() => evaluate(`location.pathname === '/dashboard' && !!document.querySelector('a[href="/dashboard/map"]')`), "inventory dashboard and return link");
  assert.deepEqual(exceptions, []);
  assert.deepEqual(failed, []);
  assert.ok(requests.every(url => url.startsWith(base) || url.startsWith("data:") || url === "about:blank"));
  console.log("Verified map, heat layer, filters, optimization preview, safe text rendering and mobile layout in Chrome.");
  }
} finally {
  socket?.close();
  browser.kill();
}
