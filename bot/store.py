"""Заказы, вопросы оператору и статистика запросов. SQLite в одном файле."""
import json
import os
import sqlite3
from datetime import datetime

STATUSES = ("новый", "принят", "готов", "отменён")


class Store:
    def __init__(self, path: str | None = None):
        self.db = sqlite3.connect(path or os.getenv("DB_PATH", "orders.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.fresh: list[tuple[str, int]] = []        # что записано за текущее сообщение: нужно, чтобы гость мог удалить своё
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, guest TEXT, status TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS questions (id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, guest TEXT, text TEXT);
            CREATE TABLE IF NOT EXISTS events (created TEXT, kind TEXT, value TEXT);""")

    def add_order(self, guest: str, data: dict, now: datetime) -> int:
        with self.db:
            order_id = self.db.execute("INSERT INTO orders (created, guest, status, data) VALUES (?, ?, ?, ?)",
                                   (now.isoformat(" ", "minutes"), guest, STATUSES[0], json.dumps(data, ensure_ascii=False))).lastrowid
        self.fresh.append(("orders", order_id))
        return order_id

    def add_question(self, guest: str, text: str, now: datetime) -> None:
        with self.db:
            row = self.db.execute("INSERT INTO questions (created, guest, text) VALUES (?, ?, ?)", (now.isoformat(" ", "minutes"), guest, text[:500]))
        self.fresh.append(("questions", row.lastrowid))

    def take_fresh(self) -> list[tuple[str, int]]:
        fresh, self.fresh = self.fresh, []
        return fresh

    def delete(self, records: list[tuple[str, int]]) -> None:
        with self.db:
            for table, row_id in records:                  # table задаёт только наш код: orders или questions
                self.db.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))

    def event(self, kind: str, value: str, now: datetime) -> None:
        """kind: cuisine, dish, missing (искали и не нашли)."""
        with self.db:
            self.db.execute("INSERT INTO events VALUES (?, ?, ?)", (now.isoformat(" ", "minutes"), kind, value.lower()[:80]))

    def set_status(self, order_id: int, status: str) -> bool:
        if status not in STATUSES:
            return False
        with self.db:
            return self.db.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id)).rowcount == 1

    def panel(self) -> dict:
        def top(kind: str) -> list[dict]:
            return [dict(r) for r in self.db.execute("SELECT value, COUNT(*) AS n FROM events WHERE kind = ? GROUP BY value ORDER BY n DESC, value LIMIT 10", (kind,))]
        orders = [dict(r) | {"data": json.loads(r["data"])} for r in self.db.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 100")]
        return {"orders": orders, "questions": [dict(r) for r in self.db.execute("SELECT * FROM questions ORDER BY id DESC LIMIT 50")],
                "cuisines": top("cuisine"), "dishes": top("dish"), "missing": top("missing"), "statuses": STATUSES}
