import sqlite3
import tempfile
from pathlib import Path

# ponytail: синхронный sqlite, таблицы на десятки строк; aiosqlite — если начнёт блокировать loop
_conn: sqlite3.Connection | None = None

SCHEMA_VERSION = 2


def init(path: str = "bot.db") -> None:
    global _conn
    _conn = sqlite3.connect(path)
    with _conn:
        version = _conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            _conn.execute(
                "CREATE TABLE IF NOT EXISTS names("
                "user_id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
            )
            _conn.execute(
                "CREATE TABLE IF NOT EXISTS summary_chats("
                "chat_id INTEGER PRIMARY KEY, title TEXT)"
            )
        if version < 2:
            _conn.execute(
                "CREATE TABLE IF NOT EXISTS call_groups("
                "chat_id INTEGER NOT NULL, name TEXT NOT NULL, emoji TEXT NOT NULL, "
                "public INTEGER NOT NULL, PRIMARY KEY(chat_id, name))"
            )
            _conn.execute(
                "CREATE TABLE IF NOT EXISTS call_group_members("
                "chat_id INTEGER NOT NULL, name TEXT NOT NULL, user_id INTEGER NOT NULL, "
                "PRIMARY KEY(chat_id, name, user_id))"
            )
        # Будущие изменения схемы: if version < 3: ALTER ... (существующие таблицы не трогать).
        _conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _db() -> sqlite3.Connection:
    if _conn is None:
        raise RuntimeError("storage.init() was not called")
    return _conn


def set_name(user_id: int, name: str) -> None:
    with _db() as c:
        c.execute(
            "INSERT INTO names(user_id, name) VALUES(?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name",
            (user_id, name),
        )


def delete_name(user_id: int) -> None:
    with _db() as c:
        c.execute("DELETE FROM names WHERE user_id = ?", (user_id,))


def get_names() -> dict[int, str]:
    return dict(_db().execute("SELECT user_id, name FROM names ORDER BY name"))


def add_chat(chat_id: int, title: str | None) -> None:
    with _db() as c:
        c.execute(
            "INSERT INTO summary_chats(chat_id, title) VALUES(?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title",
            (chat_id, title),
        )


def remove_chat(chat_id: int) -> None:
    with _db() as c:
        c.execute("DELETE FROM summary_chats WHERE chat_id = ?", (chat_id,))


def get_chats() -> dict[int, str | None]:
    return dict(
        _db().execute("SELECT chat_id, title FROM summary_chats ORDER BY title")
    )


def is_chat_allowed(chat_id: int) -> bool:
    row = (
        _db()
        .execute("SELECT 1 FROM summary_chats WHERE chat_id = ?", (chat_id,))
        .fetchone()
    )
    return row is not None


def create_group(chat_id: int, name: str, emoji: str, public: bool = True) -> bool:
    with _db() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO call_groups(chat_id, name, emoji, public) "
            "VALUES(?, ?, ?, ?)",
            (chat_id, name, emoji, int(public)),
        )
        return cur.rowcount == 1


def delete_group(chat_id: int, name: str) -> None:
    with _db() as c:  # одна транзакция: FK нет, состав чистим явно
        c.execute(
            "DELETE FROM call_group_members WHERE chat_id = ? AND name = ?",
            (chat_id, name),
        )
        c.execute(
            "DELETE FROM call_groups WHERE chat_id = ? AND name = ?", (chat_id, name)
        )


def set_public(chat_id: int, name: str, public: bool) -> None:
    with _db() as c:
        c.execute(
            "UPDATE call_groups SET public = ? WHERE chat_id = ? AND name = ?",
            (int(public), chat_id, name),
        )


def get_groups(chat_id: int) -> list[tuple[str, str, bool, int]]:
    rows = _db().execute(
        "SELECT g.name, g.emoji, g.public, COUNT(m.user_id) FROM call_groups g "
        "LEFT JOIN call_group_members m ON m.chat_id = g.chat_id AND m.name = g.name "
        "WHERE g.chat_id = ? GROUP BY g.name ORDER BY g.name",
        (chat_id,),
    )
    return [(n, e, bool(p), cnt) for n, e, p, cnt in rows]


def get_group(chat_id: int, name: str) -> tuple[str, bool] | None:
    row = (
        _db()
        .execute(
            "SELECT emoji, public FROM call_groups WHERE chat_id = ? AND name = ?",
            (chat_id, name),
        )
        .fetchone()
    )
    return (row[0], bool(row[1])) if row else None


def toggle_member(chat_id: int, name: str, user_id: int) -> bool:
    """True = пользователь теперь в группе."""
    with _db() as c:
        cur = c.execute(
            "DELETE FROM call_group_members "
            "WHERE chat_id = ? AND name = ? AND user_id = ?",
            (chat_id, name, user_id),
        )
        if cur.rowcount:
            return False
        c.execute(
            "INSERT INTO call_group_members(chat_id, name, user_id) VALUES(?, ?, ?)",
            (chat_id, name, user_id),
        )
        return True


def get_members(chat_id: int, name: str) -> list[int]:
    rows = _db().execute(
        "SELECT user_id FROM call_group_members WHERE chat_id = ? AND name = ? "
        "ORDER BY user_id",
        (chat_id, name),
    )
    return [r[0] for r in rows]


def get_user_groups(chat_id: int, user_id: int) -> set[str]:
    rows = _db().execute(
        "SELECT name FROM call_group_members WHERE chat_id = ? AND user_id = ?",
        (chat_id, user_id),
    )
    return {r[0] for r in rows}


if __name__ == "__main__":
    init(":memory:")
    assert get_names() == {} and get_chats() == {}
    assert not is_chat_allowed(-100)  # пустой список = /summary выключен везде
    set_name(1, "Айдын")
    set_name(1, "Айдын2")
    set_name(2, "Боб")
    assert get_names() == {1: "Айдын2", 2: "Боб"}
    delete_name(1)
    assert get_names() == {2: "Боб"}
    add_chat(-100, "Чат")
    add_chat(-100, "Чат2")
    assert get_chats() == {-100: "Чат2"} and is_chat_allowed(-100)
    assert not is_chat_allowed(-200)
    remove_chat(-100)
    assert get_chats() == {} and not is_chat_allowed(-100)
    init(":memory:")  # повторный init не падает
    # группы
    assert create_group(-1, "b", "🎮") and not create_group(-1, "b", "x")
    assert create_group(-1, "a", "👥", public=False) and create_group(-2, "b", "👥")
    assert get_group(-1, "b") == ("🎮", True) and get_group(-1, "a") == ("👥", False)
    assert get_group(-1, "zzz") is None
    assert toggle_member(-1, "b", 10) and toggle_member(-1, "b", 11)
    assert toggle_member(-1, "a", 10)
    assert get_members(-1, "b") == [10, 11] and get_members(-2, "b") == []
    assert get_user_groups(-1, 10) == {"a", "b"} and get_user_groups(-2, 10) == set()
    assert get_groups(-1) == [("a", "👥", False, 1), ("b", "🎮", True, 2)]
    assert not toggle_member(-1, "b", 11) and get_members(-1, "b") == [10]
    set_public(-1, "b", False)
    assert get_group(-1, "b") == ("🎮", False)
    delete_group(-1, "b")
    assert get_group(-1, "b") is None and get_members(-1, "b") == []
    assert get_groups(-1) == [("a", "👥", False, 1)] and get_groups(-2)[0][0] == "b"
    # миграция v1 -> v2
    with tempfile.TemporaryDirectory() as d:
        path = str(Path(d) / "v1.db")
        old = sqlite3.connect(path)
        with old:
            old.execute(
                "CREATE TABLE names(user_id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
            )
            old.execute(
                "CREATE TABLE summary_chats(chat_id INTEGER PRIMARY KEY, title TEXT)"
            )
            old.execute("INSERT INTO names VALUES(5, 'Старый')")
            old.execute("PRAGMA user_version = 1")
        old.close()
        init(path)
        assert get_names() == {5: "Старый"}
        assert create_group(-1, "g", "👥") and get_groups(-1) == [("g", "👥", True, 0)]
        assert _db().execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        _db().close()
    print("ok")
