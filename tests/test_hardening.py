"""Regressioni per il livello P0 del workflow qualità.

Ogni test corrisponde a un rischio concreto emerso dall'audit: database di
sviluppo cancellato dai test, SECRET_KEY casuale in produzione, cookie non
Secure dietro proxy, risposte private in cache, contratti API incompleti,
colori sotto la soglia AA.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.models import Payment

ROOT = Path(__file__).resolve().parents[1]



def _register(client: TestClient, name: str, email: str) -> dict:
    r = client.post(
        "/api/register",
        json={"name": name, "email": email, "password": "secret123"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _auth(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['token']}"}


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    first, second = _luminance(a), _luminance(b)
    return (max(first, second) + 0.05) / (min(first, second) + 0.05)


def _token(css: str, name: str) -> str:
    match = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", css)
    assert match, name
    return match.group(1)


# --------------------------------------------------------------- infrastruttura
def test_database_dei_test_non_e_quello_di_sviluppo() -> None:
    url = os.environ["DATABASE_URL"]
    assert url != "sqlite:///./b-lance.db", url
    if os.getenv("BLANCE_TEST_DATABASE_URL"):
        assert url == os.environ["BLANCE_TEST_DATABASE_URL"]
    else:
        assert url.startswith("sqlite:///"), url
        path = url[len("sqlite:///"):]
        assert Path(path).name == "test.db", url
        assert path != str(ROOT / "b-lance.db")


def test_la_suite_non_cancella_b_lance_db() -> None:
    """Anche dopo una richiesta che fa drop_all, il DB reale resta intatto."""
    Base.metadata.drop_all(bind=engine)
    assert os.environ["DATABASE_URL"] != "sqlite:///./b-lance.db"


def test_secret_key_obbligatoria_in_produzione() -> None:
    env = dict(os.environ)
    env.pop("SECRET_KEY", None)
    for flag in ("VERCEL", "RENDER", "BLANCE_PRODUCTION", "NODE_ENV"):
        env.pop(flag, None)
    env["VERCEL"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", "import app.auth"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0, result.stdout
    assert "SECRET_KEY obbligatoria in produzione" in result.stderr


# ------------------------------------------------------------------- sessione
def test_cookie_secure_con_proxy_https(client: TestClient) -> None:
    """Dietro Vercel lo schema può essere http: conta X-Forwarded-Proto."""
    r = client.post(
        "/register",
        data={"name": "Giulia", "email": "giulia@example.com", "password": "secret123"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    cookie = r.headers["set-cookie"]
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie


def test_header_di_sicurezza_su_pagina_pubblica(client: TestClient) -> None:
    r = client.get("/faq")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "Strict-Transport-Security" not in r.headers  # richiesta http


def test_hsts_su_richiesta_https(client: TestClient) -> None:
    r = client.get("/faq", headers={"X-Forwarded-Proto": "https"})
    assert r.headers["strict-transport-security"] == (
        "max-age=31536000; includeSubDomains"
    )


# ------------------------------------------------------------------- contratti
def test_dettaglio_gruppo_restituisce_base_aggiornata(client: TestClient) -> None:
    """Con `base` nella risposta, la seconda modifica non dà 409 falso."""
    a = _register(client, "Marco", "marco@example.com")
    b = _register(client, "Luca", "luca@example.com")
    group = client.post(
        "/api/groups",
        json={"name": "Weekend", "base_currency": "EUR"},
        headers=_auth(a),
    ).json()
    gid = group["id"]
    client.post(
        "/api/groups/join",
        json={"code": group["invite_code"]},
        headers=_auth(b),
    )
    created = client.post(
        f"/api/groups/{gid}/expenses",
        json={
            "description": "Cena", "amount": "100.00",
            "paid_by": a["user"]["id"],
            "members": [a["user"]["id"], b["user"]["id"]],
        },
        headers=_auth(a),
    ).json()

    detail = client.get(f"/api/groups/{gid}", headers=_auth(a)).json()
    expense = next(e for e in detail["expenses"] if e["id"] == created["id"])
    assert expense["base"] == expense["created_at"]
    assert expense["updated_at"] is None

    payload = {
        "description": "Cena aggiornata", "amount": "100.00",
        "paid_by": a["user"]["id"],
        "members": [a["user"]["id"], b["user"]["id"]],
        "base": expense["base"],
    }
    edited = client.patch(
        f"/api/groups/{gid}/expenses/{created['id']}",
        json=payload, headers=_auth(a),
    )
    assert edited.status_code == 200, edited.text

    detail = client.get(f"/api/groups/{gid}", headers=_auth(a)).json()
    expense = next(e for e in detail["expenses"] if e["id"] == created["id"])
    assert expense["updated_at"] is not None
    assert expense["base"] == expense["updated_at"]

    # Il giro successivo usa la base appena letta: nessun conflitto spurio.
    payload["description"] = "Cena finale"
    payload["base"] = expense["base"]
    again = client.patch(
        f"/api/groups/{gid}/expenses/{created['id']}",
        json=payload, headers=_auth(a),
    )
    assert again.status_code == 200, again.text


def test_pagamento_web_registra_chi_lo_ha_fatto(client: TestClient) -> None:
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
    code = re.search(r"/join/([A-Z0-9]+)", client.get(f"/groups/{gid}").text).group(1)

    client.post("/logout", follow_redirects=False)
    client.post(
        "/register",
        data={"name": "Luca", "email": "luca@example.com", "password": "secret123"},
        follow_redirects=False,
    )
    client.post(f"/join/{code}")
    client.post("/logout", follow_redirects=False)
    client.post(
        "/login",
        data={"email": "marco@example.com", "password": "secret123"},
        follow_redirects=False,
    )

    r = client.post(
        f"/groups/{gid}/payments",
        data={"from_user": "2", "to_user": "1", "amount": "4", "note": "contanti"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    with SessionLocal() as db:
        row = db.scalar(select(Payment).where(Payment.group_id == gid))
        assert row is not None
        assert row.created_by == 1  # Marco, che era loggato
        assert row.from_user == 2


# ------------------------------------------------------------------- contrasto
def test_contrasto_token_dell_area_app() -> None:
    css = (ROOT / "app/static/app.css").read_text()
    light, dark = css.split(':root[data-theme="dark"]', 1)
    for token, background in (("pos", "#e6eae0"), ("neg", "#e6eae0"),
                              ("danger", "#e6eae0")):
        ratio = _contrast(_token(light, token), background)
        assert ratio >= 4.5, (token, ratio)
    for token in ("pos", "neg", "danger"):
        ratio = _contrast(_token(dark, token), "#19261e")
        assert ratio >= 4.5, (token, ratio)
    assert "rgba(160, 67, 47" not in css  # vecchio sfondo terracotta


def test_backup_android_disattivato() -> None:
    manifest = (ROOT / "app-android/android/app/src/main/AndroidManifest.xml").read_text()
    rules = (ROOT / "app-android/android/app/src/main/res/xml/data_extraction_rules.xml")
    assert 'android:allowBackup="false"' in manifest
    assert 'android:dataExtractionRules="@xml/data_extraction_rules"' in manifest
    assert rules.exists()
    text = rules.read_text()
    assert "cloud-backup" in text and "device-transfer" in text
    assert text.count('<exclude domain="sharedpref" />') == 2


def test_contrasto_bottone_e_errori_auth() -> None:
    editorial = (ROOT / "frontend/src/editorial.css").read_text()
    public = (ROOT / "frontend/src/public-pages.css").read_text()
    sage = _token(editorial, "s-sage")
    color = re.search(r"\.s-btn-light\s*\{[^}]*color:\s*(#[0-9a-fA-F]{6})",
                      editorial, re.S).group(1)
    assert _contrast(color, sage) >= 4.5
    assert ".auth-card .field-error { color: var(--s-cream); }" in public


# ---------------------------------------------------------------------- CSRF
def test_origine_cross_site_rifiutata_solo_sulle_scritture(client: TestClient) -> None:
    evil = {"Origin": "https://evil.example"}
    payload = {"name": "Mallory", "email": "mallory@example.com", "password": "secret123"}

    blocked = client.post("/register", data=payload, headers=evil, follow_redirects=False)
    assert blocked.status_code == 403
    # La richiesta rifiutata non ha creato nulla.
    assert client.post(
        "/login", data={"email": payload["email"], "password": payload["password"]}
    ).status_code == 400

    # GET non è toccato dal controllo.
    assert client.get("/faq", headers=evil).status_code == 200

    # Referer estraneo, senza Origin.
    blocked = client.post(
        "/register",
        data={**payload, "email": "mallory2@example.com"},
        headers={"Referer": "https://evil.example/form"},
        follow_redirects=False,
    )
    assert blocked.status_code == 403

    # Stessa origine: passa.
    ok = client.post(
        "/register",
        data={**payload, "email": "mallory3@example.com"},
        headers={"Origin": "http://testserver"},
        follow_redirects=False,
    )
    assert ok.status_code == 303

    # Client non-browser (app Android): nessun Origin, passa.
    ok = client.post(
        "/register",
        data={**payload, "email": "mallory4@example.com"},
        follow_redirects=False,
    )
    assert ok.status_code == 303


# ---------------------------------------------------------------- password
def test_policy_password(client: TestClient) -> None:
    base = {"name": "Mario", "email": "mario@example.com"}
    for i, bad in enumerate(("corta1", "password", "aaaaaaaa")):
        r = client.post(
            "/register",
            data={**base, "email": f"mario{i}@example.com", "password": bad},
            follow_redirects=False,
        )
        assert r.status_code == 400, bad
        assert "password" in r.text.lower()
    ok = client.post(
        "/register",
        data={**base, "password": "segretissima"},
        follow_redirects=False,
    )
    assert ok.status_code == 303


# ------------------------------------------------------------ lunghezze
def test_limiti_di_lunghezza(client: TestClient) -> None:
    r = client.post(
        "/register",
        data={"name": "x" * 61, "email": "lungo@example.com", "password": "segretissima"},
        follow_redirects=False,
    )
    assert r.status_code == 400
    ok = client.post(
        "/register",
        data={"name": "Ok", "email": "ok@example.com", "password": "segretissima"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    g = client.post(
        "/groups/new",
        data={"name": "G", "kind": "other", "base_currency": "EUR"},
        follow_redirects=False,
    )
    gid = int(g.headers["location"].rstrip("/").split("/")[-1].split("?")[0])
    exp = client.post(
        f"/groups/{gid}/expenses",
        data={
            "description": "y" * 201,
            "amount": "10",
            "paid_by": "1",
            "members": ["1"],
            "split_method": "even",
        },
        follow_redirects=False,
    )
    assert exp.status_code == 400
    assert "troppo lunga" in exp.text

    api_user = client.post(
        "/api/register",
        json={"name": "Api", "email": "api@example.com", "password": "segretissima"},
    ).json()
    headers = {"Authorization": f"Bearer {api_user['token']}"}
    group = client.post(
        "/api/groups", json={"name": "ApiG", "base_currency": "EUR"}, headers=headers
    ).json()
    bad = client.post(
        f"/api/groups/{group['id']}/expenses",
        json={
            "description": "z" * 201,
            "amount": "10.00",
            "paid_by": api_user["user"]["id"],
            "members": [api_user["user"]["id"]],
        },
        headers=headers,
    )
    assert bad.status_code == 400


# ------------------------------------------------------------ asset versioni
def test_versioni_asset_da_un_unico_punto() -> None:
    """Nessun ?v= numerico scritto a mano nei template o nella pagina share."""
    base = (ROOT / "app/templates/base.html").read_text()
    assert not re.search(r"\?v=\d", base)
    assert "asset_version" in base
    main = (ROOT / "app/main.py").read_text()
    assert "ASSET_VERSION" in main
    assert not re.search(r"\?v=\d", main)
