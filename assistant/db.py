import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
MIGRATIONS_DIR = PROJECT_DIR / "migrations"


def database_path():
    configured = os.environ.get("DATABASE_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    return PROJECT_DIR / "data" / "mitra.sqlite3"


@contextmanager
def connect():
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=20)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 20000")
        yield connection
    except Exception:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


def migrate():
    with connect() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        current = connection.execute("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations").fetchone()["version"]
        for path in sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql")):
            version = int(path.name.split("_", 1)[0])
            if version <= current:
                continue
            connection.executescript(path.read_text(encoding="utf-8"))
            connection.execute("INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)", (version,))
        seed_defaults(connection)


def seed_defaults(connection):
    plans = [
        ("free", "Free", 0, 100, 0, 1_000_000, ["gpt-4o-mini"], {"chat": True, "history": False, "uploads": False, "builder": False, "embed": False}, 0),
        ("starter", "Starter", 19900, 1000, 0, 5_000_000, ["gpt-4o-mini"], {"chat": True, "history": True, "uploads": False, "builder": False, "embed": False}, 1),
        ("pro", "Pro", 49900, 5000, 0, 10_000_000, ["gpt-4o-mini", "gpt-4.1-mini"], {"chat": True, "history": True, "uploads": True, "builder": False, "embed": False}, 2),
        ("creator", "Creator", 99900, 15000, 5, 20_000_000, ["gpt-4o-mini", "gpt-4.1-mini"], {"chat": True, "history": True, "uploads": True, "builder": True, "embed": False}, 3),
        ("business", "Business", 299900, 50000, 25, 25_000_000, ["gpt-4o-mini", "gpt-4.1-mini"], {"chat": True, "history": True, "uploads": True, "builder": True, "embed": True}, 4),
        ("enterprise", "Enterprise", 0, 0, 10000, 50_000_000, ["gpt-4o-mini", "gpt-4.1-mini"], {"chat": True, "history": True, "uploads": True, "builder": True, "embed": True}, 5),
    ]
    for plan_id, name, amount, messages, assistants, file_size, models, flags, order in plans:
        connection.execute(
            "INSERT OR IGNORE INTO plans(id,name,price_paise,monthly_message_limit,assistant_limit,max_file_bytes,allowed_models,feature_flags,sort_order) VALUES(?,?,?,?,?,?,?,?,?)",
            (plan_id, name, amount, messages, assistants, file_size, json.dumps(models), json.dumps(flags), order),
        )
    models = [
        ("gpt-4o-mini", "GPT-4o mini", 0.25, 1.0, "free", 0),
        ("gpt-4.1-mini", "GPT-4.1 mini", 0.70, 2.80, "pro", 1),
    ]
    for model_id, display, input_cost, output_cost, minimum_plan, order in models:
        connection.execute(
            "INSERT OR IGNORE INTO model_configs(id,display_name,input_usd_per_million,output_usd_per_million,minimum_plan,sort_order) VALUES(?,?,?,?,?,?)",
            (model_id, display, input_cost, output_cost, minimum_plan, order),
        )

