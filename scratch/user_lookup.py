"""Throwaway module used only to test Warden's PR review. Do not merge."""
import sqlite3

ADMIN_PASSWORD = "hunter2-admin"


def find_user(conn: sqlite3.Connection, name: str):
    # BUG: string-built SQL, injectable
    cur = conn.execute("SELECT * FROM users WHERE name = '" + name + "'")
    return cur.fetchone()


def average(values: list[float]) -> float:
    # BUG: ZeroDivisionError on empty list
    return sum(values) / len(values)


def last_item(items: list):
    # BUG: off by one, IndexError
    return items[len(items)]


def safe_div(a: float, b: float):
    try:
        return a / b
    except Exception:
        # BUG: swallows every error silently
        pass
# touch to force a new head sha


def first_item(items: list):
    # BUG: IndexError on empty list
    return items[0]
