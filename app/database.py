"""Configurazione e database session."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./b-lance.db")


class BadDatabaseURL(ValueError):
    """DATABASE_URL non e' una stringa di connessione Postgres valida."""


def _normalize_url(url: str) -> str:
    """Normalizza l'URL per funzionare con SQLite, Neon e Render.

    - Pulisce spazi e virgolette residui del copiaincolla dal dashboard.
    - "postgres://" e "postgresql://" diventano "postgresql+psycopg://"
      perche' usiamo psycopg (v3): senza il prefisso SQLAlchemy cerca
      psycopg2 (non installato) e va in errore.
    - Un URL che inizia con http(s):// NON e' un DSN: significa che e' stato
      copiato l'indirizzo del sito, non la connection string. Errore chiaro.
    - Aggiunge sslmode=require se mancante: Neon richiede TLS.
    """
    url = (url or "").strip().strip("\"'").strip()
    if not url:
        return "sqlite:///./b-lance.db"
    if url.startswith("sqlite"):
        return url

    scheme = url.split(":", 1)[0].lower()
    if scheme in ("http", "https"):
        raise BadDatabaseURL(
            f"DATABASE_URL inizia con '{scheme}://' ma serve la stringa di "
            "connessione Postgres, che inizia con 'postgresql://'. "
            "Su Neon: Dashboard -> Connection Details -> copia la "
            "'Connection string' (non l'URL del sito)."
        )

    # Prefisso del driver: usiamo psycopg3.
    if url.lower().startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.lower().startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]

    # Neon rifiuta le connessioni senza TLS: assicura che sslmode ci sia.
    if "sslmode=" not in url.lower():
        url += "&sslmode=require" if "?" in url else "?sslmode=require"
    return url


try:
    DATABASE_URL = _normalize_url(DATABASE_URL)
except BadDatabaseURL as exc:
    raise BadDatabaseURL(f"\n[ B-Lance ] {exc}\n") from None

# check_same_thread=False serve solo per SQLite con FastAPI multi-thread.
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

# pool_pre_ping: verifica la connessione prima di usarla. Importante in
# produzione (Neon chiude le connessioni inattive, evita errori "server closed").
engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    """Base per tutti i modelli ORM."""


def get_db() -> Generator[Session, None, None]:
    """Dependency FastAPI: fornisce una sessione per richiesta."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _migrate() -> None:
    """Migrazione leggera per colonne aggiunte dopo il primo deploy.

    create_all() NON modifica tabelle esistenti: su Render/Neon le tabelle ci
    sono gia', quindi le colonne nuove vanno aggiunte a mano. Idempotente:
    a ogni avvio controlla e aggiunge solo se manca.
    """
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(engine).get_columns("group_members")}
    if "perms" not in columns:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE group_members "
                    "ADD COLUMN perms VARCHAR(200) NOT NULL DEFAULT ''"
                )
            )

    user_columns = {c["name"] for c in inspect(engine).get_columns("users")}
    if "session_version" not in user_columns:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE users "
                    "ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"
                )
            )
    if "handle" not in user_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE users ADD COLUMN handle VARCHAR(30)"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_handle "
                    "ON users (handle)"
                )
            )

    expense_columns = {c["name"] for c in inspect(engine).get_columns("expenses")}
    if "updated_at" not in expense_columns:
        with engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE expenses ADD COLUMN updated_at TIMESTAMP")
            )

    payment_columns = {c["name"] for c in inspect(engine).get_columns("payments")}
    if "voided_at" not in payment_columns:
        with engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE payments ADD COLUMN voided_at TIMESTAMP")
            )
    if "client_id" not in payment_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE payments ADD COLUMN client_id VARCHAR(36)"))
    if "created_by" not in payment_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE payments ADD COLUMN created_by INTEGER"))
    if "client_id" not in expense_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE expenses ADD COLUMN client_id VARCHAR(36)"))
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_expense_client_id "
            "ON expenses (created_by, client_id)"
        ))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_client_id "
            "ON payments (created_by, client_id)"
        ))

    group_columns = {c["name"] for c in inspect(engine).get_columns("groups")}
    if "share_token" not in group_columns:
        with engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE groups ADD COLUMN share_token VARCHAR(64)")
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_groups_share_token "
                    "ON groups (share_token)"
                )
            )
    if "share_created_at" not in group_columns:
        with engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE groups ADD COLUMN share_created_at TIMESTAMP")
            )
    if "updated_at" not in group_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE groups ADD COLUMN updated_at TIMESTAMP"))
    if "updated_by" not in group_columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE groups ADD COLUMN updated_by INTEGER"))


# Impronta dello schema calcolata dai modelli: nessuna versione da ricordare a
# mano. Se cambia anche una sola colonna, il guard si invalida e il setup
# completo riesegue una volta sola. Il guard evita comunque create_all +
# ispezioni a ogni cold start (su Neon erano secondi di latenza).
def _schema_fingerprint() -> str:
    import hashlib

    parts = [
        f"{table.name}[{','.join(f'{c.name}:{c.type}' for c in table.columns)}]"
        for table in Base.metadata.sorted_tables
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def _schema_is_current() -> bool:
    """Una sola query quando lo schema è già quello dei modelli."""
    from sqlalchemy import text

    try:
        with engine.connect() as conn:
            value = conn.execute(text("SELECT fingerprint FROM schema_meta LIMIT 1")).scalar()
        return value == _schema_fingerprint()
    except Exception:
        return False


def _sync_missing_columns() -> None:
    """Aggiunge al DB esistente le colonne presenti nei modelli.

    `create_all` non modifica le tabelle già create: senza questo passaggio un
    campo nuovo nel modello esiste solo sui database nuovi e in produzione
    ogni query che lo tocca fallisce. Le righe esistenti ricevono un valore di
    partenza innocuo.
    """
    from sqlalchemy import String, Text, inspect, text

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in tables:
            continue
        present = {column["name"] for column in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in present:
                continue
            ddl = (
                f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" '
                f"{column.type.compile(engine.dialect)}"
            )
            if not column.nullable:
                if column.server_default is not None:
                    literal = str(column.server_default.arg)
                    if isinstance(column.type, (String, Text)):
                        literal = "'" + literal.replace("'", "''") + "'"
                elif isinstance(column.type, (String, Text)):
                    literal = "''"
                elif "DATE" in str(column.type).upper() or "TIME" in str(column.type).upper():
                    literal = "CURRENT_TIMESTAMP"
                else:
                    literal = "0"
                ddl += f" NOT NULL DEFAULT {literal}"
            with engine.begin() as conn:
                conn.execute(text(ddl))


def init_db(retries: int = 5, delay: float = 2.0) -> None:
    """Crea le tabelle e applica le migrazioni MINORI.

    Il database gratuito (Neon) si sospende dopo l'inattività: al risveglio
    la prima connessione può fallire. Senza retry l'app uscirebbe all'avvio
    e Render risponderebbe con errore a ogni richiesta finché non si sveglia.

    Se lo schema è già alla versione corrente, il costo è una sola SELECT.
    """
    from . import models  # noqa: F401

    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            if _schema_is_current():
                return
            Base.metadata.create_all(bind=engine)
            _migrate()
            _sync_missing_columns()
            from sqlalchemy import text

            with engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS schema_meta"))
                conn.execute(text("CREATE TABLE schema_meta (fingerprint TEXT NOT NULL)"))
                conn.execute(
                    text("INSERT INTO schema_meta (fingerprint) VALUES (:v)"),
                    {"v": _schema_fingerprint()},
                )
            return
        except Exception as exc:  # db non ancora pronto: aspetto e riprovo
            last_exc = exc
            if attempt < retries:
                logging.getLogger("b-lance").warning(
                    "DB non pronto (tentativo %d/%d): %s", attempt, retries, exc
                )
                time.sleep(delay)
    raise last_exc  # type: ignore[misc]
