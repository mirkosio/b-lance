"""Percorsi critici ancora scoperti dall'audit: export, ricorrenze, sessioni,
idempotenza offline, CSV e password lunghe.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, strategies as st
from sqlalchemy import select

from app.auth import hash_password, verify_password
from app.core.csv_import import MAX_BYTES, MAX_ROWS, ImportError_, parse_csv
from app.core.money import split_evenly
from app.core.recurring import next_occurrence
from app.database import SessionLocal
from app.models import Payment


def _register(client: TestClient, name: str, email: str) -> dict:
    r = client.post(
        "/api/register",
        json={"name": name, "email": email, "password": "secret123"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _auth(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['token']}"}


def _group(client: TestClient, user: dict, name: str = "Weekend") -> dict:
    r = client.post(
        "/api/groups", json={"name": name, "base_currency": "EUR"},
        headers=_auth(user),
    )
    assert r.status_code == 200, r.text
    return r.json()


def _count_expenses(client: TestClient, user: dict, gid: int, description: str) -> int:
    detail = client.get(f"/api/groups/{gid}", headers=_auth(user)).json()
    return sum(1 for e in detail["expenses"] if e["description"] == description)


# ------------------------------------------------------------------- export
def test_export_account_contiene_dati_e_non_secret(client: TestClient) -> None:
    client.post(
        "/register",
        data={"name": "Marco", "email": "marco@example.com", "password": "secret123"},
        follow_redirects=False,
    )
    r = client.post(
        "/groups/new",
        data={"name": "Viaggio", "kind": "trip", "base_currency": "EUR"},
        follow_redirects=False,
    )
    gid = int(r.headers["location"].rstrip("/").split("/")[-1].split("?")[0])
    client.post(
        f"/groups/{gid}/expenses",
        data={
            "description": "Cena", "amount": "30", "paid_by": "1",
            "members": ["1"], "split_method": "even",
        },
        follow_redirects=False,
    )

    r = client.get("/account/export")
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith("attachment")
    payload = r.json()
    assert payload["account"]["email"] == "marco@example.com"
    assert any(e["description"] == "Cena" for e in payload["expenses"])
    assert any(m["group_id"] == gid for m in payload["memberships"])
    assert "password_hash" not in payload["account"]
    assert "token" not in payload
    assert "session_version" not in payload["account"]

    # L'API accetta anche il cookie di sessione: stesso payload del sito.
    api_payload = client.get("/api/me/export").json()
    assert api_payload == payload


def test_csv_export_non_esegue_formule(client: TestClient) -> None:
    client.post(
        "/register",
        data={"name": "Marco", "email": "marco@example.com", "password": "secret123"},
        follow_redirects=False,
    )
    r = client.post(
        "/groups/new",
        data={"name": "=1+1", "kind": "trip", "base_currency": "EUR"},
        follow_redirects=False,
    )
    gid = int(r.headers["location"].rstrip("/").split("/")[-1].split("?")[0])
    client.post(
        f"/groups/{gid}/expenses",
        data={
            "description": "@SUM(A1:A9)", "amount": "10", "paid_by": "1",
            "members": ["1"], "split_method": "even",
        },
        follow_redirects=False,
    )
    csv_text = client.get(f"/groups/{gid}/export.csv").text
    assert "'=1+1" in csv_text
    assert "'@SUM(A1:A9)" in csv_text


def test_csv_import_rispetta_limiti() -> None:
    with pytest.raises(ImportError_):
        parse_csv(b"a,b\n" + b"x" * (MAX_BYTES + 1))
    rows = "a,b\n" + "x,y\n" * (MAX_ROWS + 2)
    with pytest.raises(ImportError_):
        parse_csv(rows.encode())


# --------------------------------------------------------------- idempotenza
def test_client_id_idempotente_per_spese_e_pagamenti(client: TestClient) -> None:
    a = _register(client, "Marco", "marco@example.com")
    b = _register(client, "Luca", "luca@example.com")
    g1 = _group(client, a)
    g2 = _group(client, a, "Altro gruppo")
    client.post(
        "/api/groups/join", json={"code": g1["invite_code"]}, headers=_auth(b)
    )
    cid = str(uuid.uuid4())
    payload = {
        "description": "Cena", "amount": "30.00",
        "paid_by": a["user"]["id"], "members": [a["user"]["id"]],
        "client_id": cid,
    }
    first = client.post(
        f"/api/groups/{g1['id']}/expenses", json=payload, headers=_auth(a)
    )
    second = client.post(
        f"/api/groups/{g1['id']}/expenses", json=payload, headers=_auth(a)
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert _count_expenses(client, a, g1["id"], "Cena") == 1

    # Lo stesso client_id non può essere riutilizzato in un altro gruppo.
    reused = client.post(
        f"/api/groups/{g2['id']}/expenses", json=payload, headers=_auth(a)
    )
    assert reused.status_code == 409

    payment = {
        "from_user": b["user"]["id"], "to_user": a["user"]["id"],
        "amount": "5.00", "client_id": str(uuid.uuid4()),
    }
    p1 = client.post(
        f"/api/groups/{g1['id']}/payments", json=payment, headers=_auth(a)
    )
    p2 = client.post(
        f"/api/groups/{g1['id']}/payments", json=payment, headers=_auth(a)
    )
    assert p1.status_code == p2.status_code == 200
    assert p1.json()["id"] == p2.json()["id"]
    with SessionLocal() as db:
        rows = db.scalars(
            select(Payment).where(Payment.group_id == g1["id"])
        ).all()
        assert len(rows) == 1


# ------------------------------------------------------------------ sessioni
def test_sessione_scaduta_e_token_malformato(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _register(client, "Marco", "marco@example.com")
    assert client.get("/api/me", headers=_auth(user)).status_code == 200
    monkeypatch.setattr("app.auth.SESSION_MAX_AGE", -1)
    assert client.get("/api/me", headers=_auth(user)).status_code == 401
    assert client.get(
        "/api/me", headers={"Authorization": "Bearer non-un-token"}
    ).status_code == 401


def test_cambio_password_revoca_le_altre_sessioni(client: TestClient) -> None:
    user = _register(client, "Marco", "marco@example.com")
    old = _auth(user)
    r = client.post(
        "/api/me/password",
        json={"current": "secret123", "new": "nuovapassword"},
        headers=old,
    )
    assert r.status_code == 200, r.text
    assert client.get("/api/me", headers=old).status_code == 401
    new = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/api/me", headers=new).status_code == 200


def test_password_oltre_72_byte_funziona(client: TestClient) -> None:
    long_password = "b-lance-" + "x" * 120
    r = client.post(
        "/register",
        data={
            "name": "Marco", "email": "marco@example.com", "password": long_password,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    ok = client.post(
        "/login",
        data={"email": "marco@example.com", "password": long_password},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    client.post("/logout", follow_redirects=False)
    bad = client.post(
        "/login",
        data={"email": "marco@example.com", "password": long_password + "y"},
        follow_redirects=False,
    )
    assert bad.status_code == 400
    # Gli hash storici senza pre-hash restano validi.
    legacy = hash_password("vecchia")
    assert verify_password("vecchia", legacy)
    assert verify_password("sbagliata", legacy) is False


# ---------------------------------------------------------------- ricorrenze
def test_next_occurrence_fine_mese_e_frequenze() -> None:
    jan = datetime(2026, 1, 31, tzinfo=timezone.utc)
    assert next_occurrence(jan, "monthly").day == 28
    assert next_occurrence(jan, "yearly").year == 2027
    assert next_occurrence(jan, "weekly") == jan + timedelta(days=7)
    assert next_occurrence(jan, "daily", 3) == jan + timedelta(days=3)
    with pytest.raises(ValueError):
        next_occurrence(jan, "ora")


def test_ricorrenza_catchup_idempotente_e_disattivazione(
    client: TestClient,
) -> None:
    a = _register(client, "Marco", "marco@example.com")
    b = _register(client, "Luca", "luca@example.com")
    group = _group(client, a)
    gid = group["id"]
    client.post(
        "/api/groups/join", json={"code": group["invite_code"]}, headers=_auth(b)
    )
    start = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    rule = client.post(
        f"/api/groups/{gid}/recurring",
        json={
            "description": "Affitto", "amount": "6.00",
            "paid_by": a["user"]["id"],
            "members": [a["user"]["id"], b["user"]["id"]],
            "frequency": "daily", "interval": 1, "start_date": start,
        },
        headers=_auth(a),
    )
    assert rule.status_code == 200, rule.text
    rule_id = rule.json()["rule"]["id"]
    assert _count_expenses(client, a, gid, "Affitto") >= 2
    created = _count_expenses(client, a, gid, "Affitto")
    client.get(f"/api/groups/{gid}", headers=_auth(a))
    assert _count_expenses(client, a, gid, "Affitto") == created  # idempotente

    # Saldo dell'altro membro azzerato: ora può uscire e la regola si ferma.
    detail = client.get(f"/api/groups/{gid}", headers=_auth(a)).json()
    b_net = next(
        m["net_minor"] for m in detail["members"]
        if m["user_id"] == b["user"]["id"]
    )
    assert b_net < 0
    client.post(
        f"/api/groups/{gid}/payments",
        json={
            "from_user": b["user"]["id"], "to_user": a["user"]["id"],
            "amount": f"{abs(b_net) / 100:.2f}",
        },
        headers=_auth(a),
    )
    removed = client.delete(
        f"/api/groups/{gid}/members/{b['user']['id']}", headers=_auth(a)
    )
    assert removed.status_code == 200, removed.text
    client.get(f"/api/groups/{gid}", headers=_auth(a))  # materializzazione
    rules = client.get(f"/api/groups/{gid}/recurring", headers=_auth(a)).json()
    assert all(r["id"] != rule_id or r["active"] is False for r in rules["rules"])


# ------------------------------------------------------------------ proprietà
@given(amount=st.integers(min_value=0, max_value=10**9), people=st.integers(1, 30))
def test_split_evenly_conserva_e_limita_il_resto(amount: int, people: int) -> None:
    shares = split_evenly(amount, people)
    assert len(shares) == people
    assert sum(shares) == amount
    assert max(shares) - min(shares) <= 1


# ------------------------------------------------------------- parità API/web
def test_api_ripristina_spesa_e_pagamento(client: TestClient) -> None:
    """Le azioni di undo del sito esistono anche nell'API, con gli stessi permessi."""
    a = _register(client, "Marco", "marco@example.com")
    b = _register(client, "Luca", "luca@example.com")
    group = _group(client, a)
    gid = group["id"]
    client.post(
        "/api/groups/join", json={"code": group["invite_code"]}, headers=_auth(b)
    )
    expense = client.post(
        f"/api/groups/{gid}/expenses",
        json={
            "description": "Cena", "amount": "10.00",
            "paid_by": a["user"]["id"], "members": [a["user"]["id"]],
        },
        headers=_auth(a),
    ).json()
    assert client.delete(
        f"/api/groups/{gid}/expenses/{expense['id']}", headers=_auth(a)
    ).status_code == 200
    # Luca non ha inserito la spesa e non ha expense_manage.
    assert client.post(
        f"/api/groups/{gid}/expenses/{expense['id']}/restore", headers=_auth(b)
    ).status_code == 403
    assert client.post(
        f"/api/groups/{gid}/expenses/{expense['id']}/restore", headers=_auth(a)
    ).status_code == 200
    detail = client.get(f"/api/groups/{gid}", headers=_auth(a)).json()
    row = next(e for e in detail["expenses"] if e["id"] == expense["id"])
    assert row["voided_at"] is None
    # Ripristinare due volte è un conflitto esplicito, non un silenzio.
    assert client.post(
        f"/api/groups/{gid}/expenses/{expense['id']}/restore", headers=_auth(a)
    ).status_code == 409

    payment = client.post(
        f"/api/groups/{gid}/payments",
        json={
            "from_user": b["user"]["id"], "to_user": a["user"]["id"],
            "amount": "3.00",
        },
        headers=_auth(a),
    ).json()
    assert client.delete(
        f"/api/groups/{gid}/payments/{payment['id']}", headers=_auth(b)
    ).status_code == 200
    assert client.post(
        f"/api/groups/{gid}/payments/{payment['id']}/restore", headers=_auth(b)
    ).status_code == 200
    detail = client.get(f"/api/groups/{gid}", headers=_auth(a)).json()
    row = next(p for p in detail["payments"] if p["id"] == payment["id"])
    assert row["voided"] is False


# ------------------------------------------------------------- osservabilità
def test_request_id_in_log_e_risposta(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    generated = r.headers["x-request-id"]
    assert len(generated) == 16

    r = client.get("/health", headers={"X-Request-ID": "abc-123_ok"})
    assert r.headers["x-request-id"] == "abc-123_ok"

    # Un valore con caratteri strani non finisce mai nell'header.
    r = client.get("/health", headers={"X-Request-ID": "bad id\r\nX-Evil: 1"})
    assert r.headers["x-request-id"] != "bad id\r\nX-Evil: 1"
    assert "x-evil" not in r.headers


# --------------------------------------------------------------- cold start
def test_schema_meta_evita_il_setup_ripetuto(client: TestClient) -> None:
    """Con lo schema alla versione corrente init_db costa una sola SELECT."""
    from sqlalchemy import text

    from app.database import _schema_fingerprint, init_db

    with SessionLocal() as db:
        assert db.execute(text('select fingerprint from schema_meta')).scalar() == _schema_fingerprint()
    init_db()  # seconda chiamata: nessun errore, nessuna riga duplicata
    with SessionLocal() as db:
        assert db.execute(text('select count(*) from schema_meta')).scalar() == 1


def test_schema_si_riallinea_alle_colonne_mancanti() -> None:
    """Un DB esistente senza le colonne del modello viene completato da solo."""
    from sqlalchemy import inspect, text

    from app.database import Base, engine, init_db

    Base.metadata.drop_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text('DROP TABLE IF EXISTS schema_meta'))
        conn.execute(text('CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(255))'))
    init_db()
    columns = {c['name'] for c in inspect(engine).get_columns('users')}
    assert {'name', 'password_hash', 'color', 'handle', 'session_version', 'created_at'} <= columns


def test_cambi_non_bloccano_la_richiesta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Senza tassi già scaricati si risponde subito col fallback statico."""
    import time

    monkeypatch.setenv('BLANCE_FX_LIVE', '0')
    from app.core import exchange

    started = time.monotonic()
    rates = exchange.current_rates()
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, elapsed
    assert 'USD' in rates
