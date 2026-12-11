"""Start and verify StockMesh's independent, dated hackathon stack on Windows."""

import argparse
import csv
from datetime import date, datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from urllib.request import ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
HTTP = build_opener(ProxyHandler({}))


def secret(path):
    if not path.exists():
        with path.open('x', encoding='ascii') as file:
            file.write(secrets.token_hex(32))
    return path.read_text(encoding='ascii').strip()


def request(base, path, *, headers=None, method='GET'):
    with HTTP.open(Request(base + path, headers=headers or {}, method=method), timeout=20) as response:
        return json.load(response)


def provision_logins(compose, key_directory):
    command = [*compose, 'exec', '-T', 'api', 'python', '/workspace/scripts/provision_shop_logins.py']
    status = json.loads(subprocess.check_output([*command, '--list'], cwd=ROOT))
    private = key_directory / 'shop-auth'
    private.mkdir(exist_ok=True)
    owner = next(csv.reader(subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh'], text=True).splitlines()))[1]
    subprocess.run(['icacls', str(private), '/inheritance:r', '/grant:r', f'*{owner}:(OI)(CI)F'],
                   stdout=subprocess.DEVNULL, check=True)
    path = private / 'shop-logins.json'
    if not path.exists():
        if status['account_count']:
            raise RuntimeError('Shop accounts already exist. Restore the original local credential file before provisioning.')
        credentials = [{'username': f'shop{shop}', 'shop_id': shop, 'password': secrets.token_urlsafe(24)}
                       for shop in status['shop_ids']]
        with path.open('x', encoding='utf-8') as file:
            json.dump(credentials, file, indent=2)
    subprocess.run(command, cwd=ROOT, input=path.read_bytes(), check=True)
    return path


def main():
    today = datetime.now(ZoneInfo('Asia/Kolkata')).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of-date', type=date.fromisoformat, default=today)
    parser.add_argument('--port', type=int, default=8003)
    args = parser.parse_args()
    if not 0 <= (today - args.as_of_date).days <= 2:
        parser.error('use today or one of the previous two days in Asia/Kolkata')
    if not 1024 <= args.port <= 65535:
        parser.error('port must be between 1024 and 65535')
    model_directory = ROOT / 'artifacts/models'
    metadata = model_directory / 'metadata.json'
    if not metadata.is_file():
        parser.error('the existing trained model is required in artifacts/models')
    model_file = json.loads(metadata.read_text(encoding='utf-8')).get('model_file')
    if not model_file or not (model_directory / model_file).is_file():
        parser.error('the model file named by artifacts/models/metadata.json is missing')

    local = Path(os.environ['LOCALAPPDATA'])
    stamp = args.as_of_date.isoformat()
    keys = local / 'StockMesh' / 'Hackathon' / stamp
    keys.mkdir(parents=True, exist_ok=True)
    env_file = keys / 'compose.env'
    token = secret(keys / 'admin-token.txt')
    env_file.write_text(
        f'STOCKMESH_HACKATHON_DATE={stamp}\nSTOCKMESH_HACKATHON_PORT={args.port}\n'
        f'STOCKMESH_HACKATHON_DB_PASSWORD={secret(keys / "database-password.txt")}\n'
        f'STOCKMESH_HACKATHON_ADMIN_TOKEN={token}\n', encoding='ascii',
    )
    docker = shutil.which('docker') or str(local / 'Programs/DockerDesktop/resources/bin/docker.exe')
    compose = [docker, 'compose', '--env-file', str(env_file), '-p', 'stockmesh-hackathon',
               '-f', str(ROOT / 'compose.hackathon.yaml')]
    subprocess.run([*compose, 'up', '-d', '--wait', '--wait-timeout', '120'], cwd=ROOT, check=True)
    subprocess.run([*compose, 'exec', '-T', 'api', 'python', '/workspace/scripts/prepare_hackathon_demo.py', stamp],
                   cwd=ROOT, check=True)
    logins = provision_logins(compose, keys)
    output = ROOT / 'build' / 'hackathon' / stamp
    output.mkdir(parents=True, exist_ok=True)
    subprocess.run([*compose, 'cp', 'api:/app/data/hackathon/.', str(output)], cwd=ROOT, check=True)

    base = f'http://localhost:{args.port}'
    headers = {'X-Admin-Token': token}
    result = json.loads((output / 'results.json').read_text(encoding='utf-8'))
    for shop in result['primary_shops'].values():
        key_path = keys / f'shop-{shop}-api-key.txt'
        if not key_path.exists():
            issued = request(base, f'/admin/shops/{shop}/api-keys?key_name=hackathon-local', headers=headers, method='POST')
            with key_path.open('x', encoding='ascii') as file:
                file.write(issued['api_key'])
        shop_record = request(base, f'/shops/{shop}', headers={'Authorization': f'Bearer {key_path.read_text().strip()}'})
        if shop_record['shop_id'] != shop:
            raise RuntimeError(f'Demo shop {shop} failed credential verification')
    if request(base, '/health') != {'status': 'ok', 'database': 'postgresql'}:
        raise RuntimeError('The demo PostgreSQL health check failed')
    print(f'Shop login: {base}/login\nScenario files: {output}\nShop credentials: {logins}')


if __name__ == '__main__':
    main()
