import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";

export async function verifySimulation({ cdp, evaluate, until, base, scratch, requests }) {
  await cdp("Page.navigate", { url: base + "/dashboard/simulation" });
  await until(() => evaluate("document.readyState === 'complete' && typeof Chart === 'function'"), "digital twin dashboard");
  const token = JSON.stringify(process.env.STOCKMESH_GEO_BROWSER_TOKEN);
  await evaluate("(() => { document.querySelector('#sim-token').value = " + token +
    "; document.querySelector('#sim-days').value = '1'; document.querySelector('#sim-reps').value = '1'; " +
    "document.querySelector('#sim-form').requestSubmit(); })()");
  await until(() => evaluate("document.querySelector('#sim-message').textContent.includes('completed') && " +
    "!!Chart.getChart(document.querySelector('#sim-chart'))"), "finished experiment with rendered results");
  assert.ok(await evaluate("document.querySelector('#sim-progress').value === 4"));
  assert.ok(await evaluate("document.querySelector('#sim-paired').innerText.includes('D vs A')"));
  await evaluate("(() => { const metric = document.querySelector('#sim-metric'); metric.value = 'gross_margin_paise'; " +
    "metric.dispatchEvent(new Event('change')); document.querySelector('#sim-chart').scrollIntoView({block:'center'}); })()");
  assert.ok(await evaluate("Chart.getChart(document.querySelector('#sim-chart')).data.datasets[0].label.includes('gross margin')"));
  const screenshot = await cdp("Page.captureScreenshot", { format: "png" });
  await writeFile(process.env.STOCKMESH_SIMULATION_SCREENSHOT || join(scratch, "simulation.png"),
    Buffer.from(screenshot.data, "base64"));
  await evaluate("document.querySelector('#sim-csv').click()");
  await until(() => requests.some(url => url.includes("/report.csv")), "authenticated CSV download");
  await cdp("Emulation.setDeviceMetricsOverride", { width: 420, height: 920, deviceScaleFactor: 1, mobile: false });
  await until(() => evaluate("innerWidth === 420 && document.documentElement.scrollWidth <= 420"), "digital twin layout at 420 px");
}
