from stockmesh.db.database import Database


class RecordingCursor:
    def executemany(self, query, rows):
        self.query = query
        self.rows = rows
        return self


class RecordingConnection:
    def __init__(self):
        self.executemany_cursor = RecordingCursor()

    def cursor(self):
        return self.executemany_cursor


def test_postgresql_executemany_uses_a_cursor():
    database = Database("postgresql://user:password@localhost/stockmesh")
    connection = RecordingConnection()

    cursor = database.executemany(
        connection, "INSERT INTO items (item_id) VALUES (?)", [(1,), (2,)]
    )

    assert cursor is connection.executemany_cursor
    assert cursor.query == "INSERT INTO items (item_id) VALUES (%s)"
    assert cursor.rows == [(1,), (2,)]
