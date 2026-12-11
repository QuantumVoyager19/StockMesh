"""Audit the running demo's scoped API reports and analytics tabs without printing credentials."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import httpx
from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed

from verify_hackathon_browser import Browser, ROOT, request, until


SECTIONS = ('overview', 'finance', 'inventory', 'demand', 'procurement', 'logistics',
            'transactions', 'sustainability', 'recommendations')
WINDOW = {'start': '2026-11-12', 'end': '2026-12-11'}
CLOSED_WINDOW = {'start': '2026-11-11', 'end': '2026-12-10', 'compare_previous': 'true'}


def metrics(report, section):
    return {item['key']: item for block in report['sections'] if block['name'] == section
            for item in block['metrics'] if item.get('product_id') is None}


def api_checks(base, token, account, output):
    headers = {'X-Admin-Token': token}

    def full_scope(shop_id):
        with httpx.Client(base_url=base, trust_env=False, headers=headers, timeout=60) as client:
            result = client.get('/admin/analytics', params={**WINDOW, 'shop_id': shop_id})
            result.raise_for_status()
            body = result.json()
            assert body['shop_id'] == shop_id and body['scope'] == 'shop'
            assert metrics(body, 'overview')['businesses']['value'] == '1'
            assert metrics(body, 'inventory')['fresh_coverage']['value'] == '1'
            assert 'includes_synthetic_data' in body['data_provenance']
            return shop_id, body

    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = dict(pool.map(full_scope, range(1, 25)))
    (output / 'after.json').write_text(json.dumps(reports, indent=2), encoding='utf-8')
    with httpx.Client(base_url=base, trust_env=False, timeout=60, headers=headers) as client:
        network = {}
        for section in SECTIONS:
            response = client.get(f'/admin/analytics/{section}', params=WINDOW)
            response.raise_for_status()
            network[section] = response.json()
        filtered = client.get('/admin/analytics/transactions', params={**WINDOW, 'product_id': 1002,
                              'transaction_type': 'transfer', 'status': 'completed'}).json()
        assert len(filtered['sections'][0]['records']) >= 1
        assert all(row['values']['current_state'] == 'completed' for row in filtered['sections'][0]['records'])
        assert {item['product_id'] for item in filtered['sections'][0]['metrics'] if item['key'] == 'redistributed'} == {1002}
        comparisons = client.get('/admin/analytics/finance', params=CLOSED_WINDOW).json()
        compared = metrics(comparisons, 'finance')['retail_sales_value']['comparison']
        assert compared['previous_value'] is not None and compared['delta'] is not None
        for horizon in (7, 14, 30):
            inventory = client.get('/admin/analytics/inventory', params={**WINDOW, 'horizon': horizon, 'shop_id': 1})
            inventory.raise_for_status()
            assert metrics(inventory.json(), 'inventory')['fresh_coverage']['value'] == '1'
        unsupported = client.get('/admin/analytics/inventory', params={**WINDOW, 'horizon': 5})
        assert unsupported.status_code == 422
    assert metrics(reports[1], 'finance')['outstanding']['value'] == '29497'
    assert int(metrics(reports[1], 'finance')['capital_recovered']['value']) > 0
    assert int(metrics(network['logistics'], 'logistics')['logistics_savings']['value']) > 0
    assert int(metrics(network['procurement'], 'procurement')['procurement_savings']['value']) > 0
    with httpx.Client(base_url=base, trust_env=False, timeout=30) as client:
        assert client.post('/auth/login', headers={'X-StockMesh-Login': '1'},
                           json={key: account[key] for key in ('username', 'password')}).status_code == 200
        assert client.get('/shops/1/analytics', params=WINDOW).status_code == 200
        assert client.get('/shops/9/analytics', params=WINDOW).status_code == 403
        assert client.get('/admin/analytics', params=WINDOW).status_code == 401
        token = client.get('/auth/session').json()['csrf_token']
        assert client.post('/auth/logout', headers={'X-CSRF-Token': token}).status_code == 204
    (output / 'network-after.json').write_text(json.dumps(network, indent=2), encoding='utf-8')
    (output / 'filters.json').write_text(json.dumps({'transfers': filtered, 'comparison': comparisons}, indent=2), encoding='utf-8')
    print(f'API verified {len(reports)} shop reports, {len(network)} network tabs, scope denial, filters, and previous period.', flush=True)
    return reports[1]


def browser_checks(browser, account, report):
    browser.open('/login')
    browser.fill({'username': account['username'], 'password': account['password']})
    browser.submit('login-form')
    browser.wait('location.pathname === "/dashboard"', 'shop login')
    browser.click('a[href="/dashboard/analytics"]')
    browser.wait('location.pathname === "/dashboard/analytics" && document.readyState === "complete"', 'analytics navigation')
    browser.fill({'bi-start': WINDOW['start'], 'bi-end': WINDOW['end']})
    browser.wait('document.querySelector("#bi-notice")?.innerText.includes("2026-11-12 to 2026-12-11") && !document.querySelector("#bi-results").hidden',
                 'explicit reporting dates', 'document.querySelector("#bi-notice.error")?.textContent')
    for section in SECTIONS:
        selected = f'#bi-sections a[href="#{section}"]'
        browser.click(selected)
        browser.wait(f'document.querySelector("#bi-results")?.hidden === false && document.querySelector({json.dumps(selected)})?.getAttribute("aria-current") === "page"',
                     f'{section} rendered', 'document.querySelector("#bi-notice.error")?.textContent')
        if section == 'finance':
            formatted = int(metrics(report, 'finance')['outstanding']['value']) / 100
            assert browser.evaluate(f'document.querySelector("#bi-metrics").innerText.includes("₹{formatted:.2f}")')
    browser.click('#bi-sections a[href="#transactions"]')
    browser.fill({'bi-product': '1002', 'bi-type': 'transfer', 'bi-status': 'completed'})
    until(lambda: browser.evaluate('document.readyState') and any(
        '/shops/1/analytics/transactions?' in url and 'product_id=1002' in url and 'transaction_type=transfer' in url
        and 'status=completed' in url and code == 200 for url, code in browser.responses.items()), 'browser product and transaction filters')
    browser.fill({'bi-product': '', 'bi-type': '', 'bi-status': '', 'bi-start': CLOSED_WINDOW['start'], 'bi-end': CLOSED_WINDOW['end'], 'bi-horizon': '14'})
    browser.click('#bi-compare')
    browser.click('#bi-sections a[href="#inventory"]')
    browser.wait('document.querySelector("#bi-results")?.hidden === false && document.querySelector("#bi-heading")?.innerText === "Inventory"',
                 'inventory rendered with updated controls', 'document.querySelector("#bi-notice.error")?.textContent')
    until(lambda: browser.evaluate('document.readyState') and any(
        '/shops/1/analytics/inventory?' in url and 'horizon=14' in url and 'compare_previous=true' in url
        and code == 200 for url, code in browser.responses.items()), 'browser horizon and comparison filters')
    assert not browser.exceptions, browser.exceptions
    browser.click('[data-shop-logout]')
    browser.wait('location.pathname === "/login"', 'browser logout')
    print('Edge verified all nine session-scoped analytics tabs, INR 294.97 outstanding, and the date, product, transaction, horizon and comparison controls.', flush=True)


def verify_in_edge(base, account, report):
    edge = Path(os.environ['ProgramFiles(x86)']) / 'Microsoft/Edge/Application/msedge.exe'
    with TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        process = subprocess.Popen([str(edge), '--headless=new', '--remote-debugging-port=0', '--no-first-run',
                                    f'--user-data-dir={profile}', 'about:blank'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(profile) / 'DevToolsActivePort'
            until(port_file.is_file, 'Edge debugging port')
            port = port_file.read_text().splitlines()[0]
            target = next(tab for tab in request(f'http://127.0.0.1:{port}', '/json/list') if tab['type'] == 'page')
            with connect(target['webSocketDebuggerUrl'], open_timeout=10, ping_interval=None) as socket:
                browser_checks(Browser(socket, base), account, report)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo-volume-date', default='2026-12-10')
    parser.add_argument('--port', type=int, default=8003)
    args = parser.parse_args()
    keys = Path(os.environ['LOCALAPPDATA']) / 'StockMesh/Hackathon' / args.demo_volume_date
    accounts = json.loads((keys / 'shop-auth/shop-logins.json').read_text())
    account = next(row for row in accounts if row['shop_id'] == 1)
    base = f'http://localhost:{args.port}'
    output = ROOT / 'build/analytics-audit'
    output.mkdir(parents=True, exist_ok=True)
    report = api_checks(base, (keys / 'admin-token.txt').read_text().strip(), account, output)
    try:
        verify_in_edge(base, account, report)
    except ConnectionClosed:
        print('Edge disconnected. Retrying in a fresh profile.', flush=True)
        verify_in_edge(base, account, report)


if __name__ == '__main__':
    main()
