"""Vocabulary rules and durable delivery queue for the personal bot."""

import re
import sqlite3
from pathlib import Path
from urllib.parse import quote


THRESHOLD = 3
BATCH_SIZE = 10
HELP = (
    "Отправляй слово один раз за каждый новый текст. Например: resilient.\n"
    "Можно добавить перевод: resilient = стойкий. Это тоже одна встреча.\n"
    "После трёх встреч слово попадёт в словарь. За каждые десять новых слов "
    "я пришлю файл для Anki и Quizlet.\n/status — прогресс."
)
WORD = re.compile(r"[a-z]+(?:[-'][a-z]+)*", re.ASCII | re.IGNORECASE)


def parse_entry(text: str) -> tuple[str, str] | None:
    term, separator, meaning = text.partition("=")
    term = term.strip().replace("’", "'")
    meaning = meaning.strip()
    if not WORD.fullmatch(term) or len(term) > 80:
        return None
    if separator and (not meaning or len(meaning) > 250 or not meaning.isprintable()):
        return None
    return term.lower(), meaning


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS words (
            term TEXT PRIMARY KEY,
            meaning TEXT NOT NULL,
            hits INTEGER NOT NULL CHECK (hits BETWEEN 1 AND 3),
            batch INTEGER
        );
        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY,
            body TEXT NOT NULL,
            filename TEXT
        );
    """)
    return db


def status(db: sqlite3.Connection) -> str:
    row = db.execute("""
        SELECT COUNT(CASE WHEN hits < 3 THEN 1 END) AS learning,
               COUNT(CASE WHEN hits = 3 THEN 1 END) AS qualified,
               COUNT(CASE WHEN hits = 3 AND batch IS NULL THEN 1 END) AS waiting
        FROM words
    """).fetchone()
    return (f"Ждут третьей встречи: {row['learning']}. В словаре: {row['qualified']}. "
            f"В следующей подборке: {row['waiting']}/{BATCH_SIZE}.")


def queue_batch(db: sqlite3.Connection) -> None:
    rows = db.execute(
        "SELECT term, meaning FROM words WHERE hits = ? AND batch IS NULL ORDER BY term",
        (THRESHOLD,),
    ).fetchall()
    if len(rows) < BATCH_SIZE:
        return
    batch = db.execute("SELECT COALESCE(MAX(batch), 0) + 1 FROM words").fetchone()[0]
    lines = []
    for row in rows:
        term = row["term"]
        back = row["meaning"] or f"https://dictionary.cambridge.org/dictionary/english/{quote(term)}"
        # A leading quote marks a quoted field in Anki's delimited-text reader.
        if back.startswith('"'):
            back = "Перевод: " + back
        lines.append(f"{term}\t{back}\n")
    db.execute(
        "INSERT INTO outbox (body, filename) VALUES (?, ?)",
        ("".join(lines), f"vocabulary-{batch:04d}.txt"),
    )
    db.execute("UPDATE words SET batch = ? WHERE hits = ? AND batch IS NULL", (batch, THRESHOLD))


def handle_message(db: sqlite3.Connection, message_id: int, text: str) -> None:
    """Commit a private owner message, its reply and any export in one transaction."""
    with db:
        if not db.execute("INSERT OR IGNORE INTO messages VALUES (?)", (message_id,)).rowcount:
            return
        text = text.strip()
        qualified = False
        if text in {"/start", "/help"}:
            reply = HELP
        elif text == "/status":
            reply = status(db)
        elif entry := parse_entry(text):
            term, meaning = entry
            row = db.execute("SELECT hits, batch FROM words WHERE term = ?", (term,)).fetchone()
            previous = row["hits"] if row else 0
            if previous == THRESHOLD:
                reply = f"«{term}» уже в словаре."
                if meaning and row["batch"] is None:
                    db.execute("UPDATE words SET meaning = ? WHERE term = ?", (meaning, term))
                    reply += " Перевод для подборки обновлён."
            else:
                hits = previous + 1
                db.execute("""
                    INSERT INTO words (term, meaning, hits) VALUES (?, ?, ?)
                    ON CONFLICT(term) DO UPDATE SET hits = excluded.hits,
                        meaning = CASE WHEN excluded.meaning = '' THEN words.meaning
                                       ELSE excluded.meaning END
                """, (term, meaning, hits))
                qualified = hits == THRESHOLD
                reply = (f"«{term}» добавлено в словарь!" if qualified
                         else f"«{term}»: {hits}/{THRESHOLD}.")
        else:
            reply = "Пришли одно английское слово или слово с переводом: resilient = стойкий."
        db.execute("INSERT INTO outbox (body) VALUES (?)", (reply,))
        if qualified:
            queue_batch(db)
