"""Install the locally held shop passwords as Argon2 hashes in the demo database."""

import json
import sys

from stockmesh.api.auth import PASSWORDS
from stockmesh.db.database import Database


def main():
    db = Database()
    if db.url.rsplit('@', 1)[-1] != 'db:5432/stockmesh_hackathon':
        raise SystemExit('Shop-login provisioning requires the isolated hackathon database.')
    with db.connection() as connection:
        shops = db.execute(connection, 'SELECT shop_id, name FROM shops ORDER BY shop_id').fetchall()
        if len(shops) != 24 or any(not shop['name'].startswith('[SYNTHETIC DEMO] ') for shop in shops):
            raise SystemExit('Expected the 24 existing synthetic demo shops.')
        shop_ids = [shop['shop_id'] for shop in shops]
        existing = {row['shop_id']: row for row in db.execute(connection, 'SELECT * FROM shop_accounts').fetchall()}
    if sys.argv[1:] == ['--list']:
        print(json.dumps({'shop_ids': shop_ids, 'account_count': len(existing)}))
        return
    credentials = json.load(sys.stdin)
    if [(entry['shop_id'], entry['username']) for entry in credentials] != [(shop, f'shop{shop}') for shop in shop_ids]:
        raise SystemExit('The credential file does not match the current demo shop IDs.')
    passwords = [entry['password'] for entry in credentials]
    if len(set(passwords)) != len(shops) or any(not 24 <= len(password) <= 256 for password in passwords):
        raise SystemExit('Expected a separate generated password for every shop.')
    new_accounts = []
    for entry in credentials:
        shop, username, password = entry['shop_id'], entry['username'], entry['password']
        if saved := existing.get(shop):
            if saved['username'] != username or not PASSWORDS.verify(password, saved['password_hash']):
                raise SystemExit(f'The saved credential for shop {shop} does not match the database.')
        else:
            new_accounts.append((shop, username, PASSWORDS.hash(password)))
    if new_accounts:
        with db.transaction() as connection:
            db.executemany(connection, 'INSERT INTO shop_accounts (shop_id, username, password_hash) VALUES (?, ?, ?)',
                           new_accounts)
    print(f'Verified {len(shops)} shop login accounts.')


if __name__ == '__main__':
    main()
