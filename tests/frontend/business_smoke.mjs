import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";

export async function verifyAnalytics({ cdp, evaluate, until, base, scratch, requests }) {
  await cdp("Page.navigate", { url: base + "/dashboard/analytics" });
  await until(() => evaluate("document.readyState === 'complete' && typeof Chart === 'function'"), "analytics dashboard");
  const token = JSON.stringify(process.env.STOCKMESH_GEO_BROWSER_TOKEN);
  await evaluate("(() => { const scope = document.querySelector('#bi-scope'); scope.value = 'admin'; " +
    "scope.dispatchEvent(new Event('change')); document.querySelector('#bi-token').value = " + token +
    "; document.querySelector('#bi-access').requestSubmit(); })()");
  await until(() => evaluate("document.querySelector('#bi-metrics').innerText.includes('₹1,131.00')"),
    "reconciled overview metrics");
  assert.ok(await evaluate("document.querySelector('#bi-metadata').textContent.includes('Includes synthetic data')"));
  const overview = await cdp("Page.captureScreenshot", { format: "png" });
  await writeFile(process.env.STOCKMESH_BI_OVERVIEW_SCREENSHOT || join(scratch, "overview.png"), Buffer.from(overview.data, "base64"));
  await evaluate("Array.from(document.querySelectorAll('#bi-sections a')).find(a => a.hash === '#inventory').click()");
  await until(() => evaluate("document.querySelector('#bi-table').innerText.includes('<b>literal</b>')"), "escaped business name");
  assert.equal(await evaluate("!!document.querySelector('#bi-table b')"), false);
  await evaluate("(() => { const product = document.querySelector('#bi-product'); product.value = '1001'; " +
    "product.dispatchEvent(new Event('change')); Array.from(document.querySelectorAll('#bi-sections a')).find(a => a.hash === '#demand').click(); " +
    "document.querySelector('#bi-compare').click(); })()");
  await until(() => evaluate("document.querySelector('#bi-heading').innerText === 'Demand' && " +
    "!!Chart.getChart(document.querySelector('#bi-chart'))"), "filtered Chart.js trend");
  assert.ok(requests.some(url => url.includes("/admin/analytics/demand?") &&
    url.includes("product_id=1001") && url.includes("compare_previous=true")));
  await evaluate("document.querySelector('#bi-chart-panel').scrollIntoView({block:'center'})");
  const demand = await cdp("Page.captureScreenshot", { format: "png" });
  await writeFile(process.env.STOCKMESH_BI_DEMAND_SCREENSHOT || join(scratch, "demand.png"), Buffer.from(demand.data, "base64"));
  await evaluate("document.querySelector('#bi-export').click()");
  await until(() => requests.some(url => url.includes("/admin/analytics/reports/demand.csv?")), "authorized CSV request");
  await until(() => evaluate("!document.querySelector('#bi-export').disabled"), "CSV response");
  await cdp("Emulation.setDeviceMetricsOverride", { width: 420, height: 920, deviceScaleFactor: 1, mobile: false });
  await until(() => evaluate("innerWidth === 420 && document.documentElement.scrollWidth <= 420"), "analytics layout at 420 px");
  assert.ok(await evaluate("Array.from(document.links).some(link => link.pathname === '/dashboard/map')"));
}
