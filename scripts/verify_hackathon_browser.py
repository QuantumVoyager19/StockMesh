"""Exercise the running synthetic demo in headless Edge and print observed results."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request
from zoneinfo import ZoneInfo

from websockets.sync.client import connect

from start_hackathon_demo import HTTP, ROOT, request


def until(check, description, seconds=45):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        if result := check():
            return result
        sleep(.25)
    raise TimeoutError(description)


class Browser:
    def __init__(self, socket, base):
        self.socket, self.base = socket, base
        self.calls = 0
        self.exceptions, self.responses = [], {}
        self.call('Runtime.enable')
        self.call('Network.enable')

    def call(self, method, **params):
        self.calls += 1
        self.socket.send(json.dumps({'id': self.calls, 'method': method, 'params': params}))
        while True:
            event = json.loads(self.socket.recv(timeout=30))
            if event.get('method') == 'Network.responseReceived':
                response = event['params']['response']
                self.responses[response['url']] = response['status']
            elif event.get('method') == 'Runtime.exceptionThrown':
                self.exceptions.append(event['params']['exceptionDetails']['text'])
            if event.get('id') == self.calls:
                if 'error' in event or 'exceptionDetails' in event.get('result', {}):
                    raise RuntimeError(f'Browser command {method} failed')
                return event['result']

    def evaluate(self, expression):
        return self.call('Runtime.evaluate', expression=expression, returnByValue=True)['result'].get('value')

    def wait(self, expression, description, error='false', seconds=45):
        def check():
            if detail := self.evaluate(error):
                raise RuntimeError(detail)
            return self.evaluate(expression)
        return until(check, description, seconds)

    def open(self, path):
        self.call('Page.navigate', url=self.base + path)
        self.wait(f'location.pathname === {json.dumps(path)} && document.readyState === "complete"', path)

    def fill(self, fields):
        self.evaluate(f'''(() => {{
          for (const [id, value] of Object.entries({json.dumps(fields)})) {{
            const field = document.getElementById(id);
            field.value = value;
            field.dispatchEvent(new Event('change', {{ bubbles: true }}));
          }}
        }})()''')

    def click(self, selector):
        self.evaluate(f'document.querySelector({json.dumps(selector)}).click()')

    def submit(self, form):
        self.evaluate(f'document.getElementById({json.dumps(form)}).requestSubmit()')


def check_swagger(browser, credentials, shop):
    base = browser.base
    schema = request(base, '/openapi.json')
    assert schema['components']['securitySchemes']['ShopKey']['scheme'] == 'bearer'
    browser.open('/docs')
    browser.wait('typeof ui !== "undefined" && !!document.querySelector(".authorize")', 'Swagger authorization controls')
    browser.evaluate(f'ui.preauthorizeApiKey("ShopKey", {json.dumps(credentials)}); void 0')
    operation_id = schema['paths']['/shops/{shop_id}']['get']['operationId']
    operation = f'.opblock[id$="-{operation_id}"]'
    browser.click(f'{operation} .opblock-summary-control')
    browser.wait(f'!!document.querySelector({json.dumps(operation + " .try-out__btn")})', 'Swagger Try it out')
    browser.click(f'{operation} .try-out__btn')
    parameter = json.dumps(f'{operation} tr[data-param-name="shop_id"] input')
    browser.evaluate(f'document.querySelector({parameter}).focus()')
    browser.call('Input.insertText', text=str(shop))
    browser.wait(f'document.querySelector({parameter}).value === {json.dumps(str(shop))}', 'Swagger shop ID input')
    browser.call('Input.dispatchKeyEvent', type='keyDown', key='Tab', code='Tab', windowsVirtualKeyCode=9)
    browser.call('Input.dispatchKeyEvent', type='keyUp', key='Tab', code='Tab', windowsVirtualKeyCode=9)
    sleep(.75)  # Swagger commits debounced parameter edits before validating the request.
    browser.click(f'{operation} .execute')
    try:
        until(lambda: browser.evaluate('document.readyState') and browser.responses.get(f'{base}/shops/{shop}') == 200,
              'Swagger authenticated GET shop', 12)
    except TimeoutError as error:
        status_cell = json.dumps(f'{operation} .live-responses-table .response-col_status')
        diagnostics = browser.evaluate(f'''({{
          parameter: document.querySelector({parameter}).value,
          invalid: document.querySelector({parameter}).classList.contains('invalid'),
          authorized: ui.authSelectors.authorized().has('ShopKey'),
          response: document.querySelector({status_cell})?.innerText ?? null
        }})''')
        raise TimeoutError(f'{error}: {diagnostics}') from error
    try:
        request(base, f'/shops/{shop + 1}', headers={'Authorization': f'Bearer {credentials}'})
    except HTTPError as error:
        assert error.code == 401
    else:
        raise AssertionError('Shop credentials escaped their scope')
    print('Swagger Try it out sent the shop bearer key successfully; cross-shop access returned 401.', flush=True)


def check_shop_login(browser, account):
    shop = account['shop_id']
    browser.call('Page.navigate', url=browser.base + '/')
    browser.wait('location.pathname === "/login" && !!document.querySelector("#login-form")', 'protected root redirects')
    browser.fill({'username': account['username'], 'password': 'incorrect test password'})
    browser.submit('login-form')
    browser.wait('document.querySelector("#login-status").innerText === "Incorrect username or password"',
                 'incorrect password is rejected')
    browser.fill({'password': account['password']})
    browser.submit('login-form')
    browser.wait(f'location.pathname === "/dashboard" && document.querySelector("#status")?.innerText.startsWith("Loaded shop {shop} ·")',
                 'login opens the matching dashboard')
    cookies = browser.call('Network.getCookies', urls=[browser.base])['cookies']
    session_cookie = next(cookie for cookie in cookies if cookie['name'] == 'stockmesh_session')
    assert session_cookie['httpOnly'] and session_cookie['sameSite'] == 'Lax'
    previous_document = browser.evaluate('performance.timeOrigin')
    browser.call('Page.reload', ignoreCache=True)
    browser.wait(f'performance.timeOrigin > {previous_document} && document.querySelector("#status")?.innerText.startsWith("Loaded shop {shop} ·")',
                 'dashboard refresh keeps session')
    browser.click('#refresh-button')
    until(lambda: browser.evaluate('document.readyState') and
          browser.responses.get(f'{browser.base}/shops/{shop}/alerts/refresh') == 200,
          'authenticated alert refresh with CSRF')
    browser.wait('!document.querySelector("#refresh-button").disabled', 'dashboard update finished')
    browser.click('a[href="/dashboard/map"]')
    until(lambda: browser.evaluate('document.readyState') and any(
        f'/shops/{shop}/geo/businesses?' in url and code == 200 for url, code in browser.responses.items()), 'shop map loads with session')
    browser.click('a[href="/dashboard/analytics"]')
    browser.wait('location.pathname === "/dashboard/analytics"', 'analytics page navigation')
    browser.wait('!document.querySelector("#bi-results").hidden', 'shop analytics loads with session')
    browser.click('a[href="/dashboard/simulation"]')
    browser.wait('location.pathname === "/dashboard/simulation"', 'digital twin page navigation')
    browser.wait('!document.querySelector("[data-shop-logout]").hidden', 'session survives digital twin navigation')
    print(f'Shop {shop} login, incorrect password, refresh, map, analytics, and digital twin navigation passed.', flush=True)


def check_logout(browser):
    browser.click('[data-shop-logout]')
    browser.wait('location.pathname === "/login" && !!document.querySelector("#login-form")', 'logout returns to login')
    browser.call('Page.navigate', url=browser.base + '/dashboard')
    browser.wait('location.pathname === "/login" && document.readyState === "complete"', 'logged-out dashboard is protected')
    print('Browser logout succeeded and the dashboard requires a new login.', flush=True)


def check(browser, token, credentials, plans, shop, account):
    base = browser.base
    admin = {'X-Admin-Token': token}
    auth = {'Authorization': f'Bearer {credentials}'}

    def metrics(path):
        report = request(base, path, headers=admin)
        return {metric['key']: metric['value'] for section in report['sections'] for metric in section['metrics']}

    inventory = request(base, f'/shops/{shop}/analysis?horizon_days=7', headers=auth)
    before_sim = [(row['shop_product_id'], row['current_stock'], row['reserved_stock']) for row in inventory['products']]
    check_shop_login(browser, account)
    browser.open('/dashboard')
    rows = browser.wait('document.querySelectorAll("#inventory-rows tr").length', 'inventory rows',
                        'document.querySelector("#status.error")?.textContent')
    assert rows == len(inventory['products'])
    forecast = request(base, f'/shops/{shop}/forecasts', headers=auth)
    assert all(row['forecast_method'] == 'xgboost' for row in forecast['forecasts'])
    print(f'Inventory rendered {rows} XGBoost product forecasts.', flush=True)

    browser.open('/dashboard/map')
    browser.evaluate('document.querySelector("#geo-connect").closest("details").open = true')
    browser.fill({'geo-token': token})
    browser.submit('geo-connect')
    map_status = browser.wait(r'document.querySelector("#geo-status").innerText.match(/^\d+ visible features/)?.[0]',
                              'network markers', 'document.querySelector("#geo-status.error")?.textContent')
    browser.click('#geo-layers input[value="heat"]')
    for metric in ('predicted', 'unmet'):
        browser.fill({'geo-metric': metric})
        layer = request(base, f'/admin/geo/heat?metric={metric}', headers=admin)
        assert layer['features'], metric
        until(lambda: browser.evaluate('!!document.querySelector("#geo-heat-legend").innerText') and any(
            '/admin/geo/heat?' in url and f'metric={metric}' in url and code == 200
            for url, code in browser.responses.items()), f'{metric} heat layer')
        print(f'Map {metric} heat endpoint returned {len(layer["features"])} features.', flush=True)
    browser.fill({'geo-preview-json': (plans / 'planning.json').read_text(encoding='utf-8')})
    browser.click('#geo-preview')
    preview_status = browser.wait('document.querySelector("#geo-status").innerText.match(/^Planning preview.*$/)?.[0]',
                                  'planning preview', 'document.querySelector("#geo-status.error")?.textContent', 120)
    assert int(re.search(r'preview · (\d+) features', preview_status).group(1)) > 0
    print(f'Map DOM: {map_status}; {preview_status}', flush=True)

    finance = metrics('/admin/analytics/finance')
    assert int(finance['settled']) > 0 and int(finance['outstanding']) == 0
    browser.open('/dashboard/analytics')
    browser.evaluate('document.querySelector("#bi-access").closest("details").open = true')
    browser.fill({'bi-shop': '', 'bi-token': token})
    browser.submit('bi-access')
    browser.wait('!document.querySelector("#bi-results").hidden', 'analytics overview',
                 'document.querySelector("#bi-notice.error")?.textContent')
    browser.click('#bi-sections a[href="#finance"]')
    browser.wait('!document.querySelector("#bi-results").hidden && document.querySelector("#bi-heading").innerText === "Financial"',
                 'analytics finance', 'document.querySelector("#bi-notice.error")?.textContent')
    paid = int(finance['settled'])
    assert browser.evaluate(f'''document.querySelector("#bi-metrics").innerText.includes(
      '₹' + new Intl.NumberFormat('en-IN').format({paid // 100}) + '.{paid % 100:02}')''')
    with HTTP.open(Request(base + '/admin/analytics/reports/settlements.csv', headers=admin), timeout=30) as export:
        assert b'settled_paise' in export.read()
    print(f'Analytics DOM matched {paid} paise recorded by the finance API; CSV exported.', flush=True)
    for section in ('inventory', 'demand', 'procurement', 'logistics', 'transactions', 'sustainability', 'recommendations'):
        selector = f'#bi-sections a[href="#{section}"]'
        browser.click(selector)
        browser.wait(f'''!document.querySelector('#bi-results').hidden &&
            document.querySelector({json.dumps(selector)}).getAttribute('aria-current') === 'page' ''',
                     section, 'document.querySelector("#bi-notice.error")?.textContent')
    actions = browser.evaluate('document.querySelectorAll("#bi-actions article").length')
    expected_actions = request(base, '/admin/analytics/recommendations?limit=30', headers=admin)['recommendations']
    assert actions == len(expected_actions)
    print(f'Analytics tabs loaded, including {actions} recommendations matching the API.', flush=True)

    browser.open('/dashboard/simulation')
    browser.fill({'sim-token': token, 'sim-name': 'supplier_disruption', 'sim-shops': 4, 'sim-days': 5, 'sim-reps': 2})
    browser.submit('sim-form')
    summary = browser.wait('!document.querySelector("#sim-results").hidden && document.querySelectorAll("#sim-summary tbody tr").length',
                           'digital twin results', 'document.querySelector("#sim-message.error")?.textContent', 150)
    experiment = browser.evaluate('document.querySelector("#sim-id").value')
    sim = request(base, f'/admin/simulations/{experiment}/report.json', headers=admin)
    print(f'Digital twin rendered {summary} strategy rows for supplier disruption. Experiment {experiment}.', flush=True)
    (plans / 'browser-simulation.json').write_text(json.dumps(sim, indent=2), encoding='utf-8')
    after_sim = request(base, f'/shops/{shop}/analysis?horizon_days=7', headers=auth)
    assert before_sim == [(row['shop_product_id'], row['current_stock'], row['reserved_stock']) for row in after_sim['products']]

    browser.wait('!document.querySelector("[data-shop-logout]").hidden', 'sign-out control')
    check_logout(browser)
    check_swagger(browser, credentials, shop)
    assert not browser.exceptions, browser.exceptions
    failed = [(url, status) for url, status in browser.responses.items()
              if url.startswith(base) and status >= 400 and url not in {base + '/favicon.ico', base + '/auth/login'}]
    assert not failed, failed
    print('No browser JavaScript exceptions or unexpected local HTTP errors.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of-date', default=datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat())
    parser.add_argument('--port', type=int, default=8003)
    parser.add_argument('--swagger-only', action='store_true')
    parser.add_argument('--login-only', action='store_true')
    args = parser.parse_args()
    base = f'http://localhost:{args.port}'
    keys = Path(os.environ['LOCALAPPDATA']) / 'StockMesh' / 'Hackathon' / args.as_of_date
    plans = ROOT / 'build' / 'hackathon' / args.as_of_date
    shop = json.loads((plans / 'results.json').read_text(encoding='utf-8'))['primary_shops']['donor']
    edge = Path(os.environ['ProgramFiles(x86)']) / 'Microsoft/Edge/Application/msedge.exe'
    with TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        process = subprocess.Popen([str(edge), '--headless=new', '--remote-debugging-port=0',
                                    '--no-first-run', f'--user-data-dir={profile}', 'about:blank'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(profile) / 'DevToolsActivePort'
            until(port_file.is_file, 'Edge debugging port')
            port = port_file.read_text().splitlines()[0]
            target = next(page for page in request(f'http://127.0.0.1:{port}', '/json/list') if page['type'] == 'page')
            with connect(target['webSocketDebuggerUrl'], open_timeout=10) as socket:
                browser = Browser(socket, base)
                credentials = (keys / f'shop-{shop}-api-key.txt').read_text().strip()
                if args.swagger_only:
                    check_swagger(browser, credentials, shop)
                else:
                    accounts = json.loads((keys / 'shop-auth/shop-logins.json').read_text(encoding='utf-8'))
                    account = next(entry for entry in accounts if entry['shop_id'] == shop)
                    if args.login_only:
                        check_shop_login(browser, account)
                        check_logout(browser)
                    else:
                        check(browser, (keys / 'admin-token.txt').read_text().strip(), credentials, plans, shop, account)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


if __name__ == '__main__':
    main()
