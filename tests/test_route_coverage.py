"""Copertura mirata di route rimaste senza test.

Ogni caso asserisce il comportamento REALE letto nel codice, non quello
ipotizzato dall'audit: dove la descrizione dell'audit non coincide con
l'implementazione, il test lo documenta con un commento.
"""

from __future__ import annotations

import base64
import re

import pytest
from fastapi.testclient import TestClient


# ------------------------------------------------------------------ helper web
def _web_register(client: TestClient, name: str, email: str) -> None:
    r = client.post(
        "/register",
        data={"name": name, "email": email, "password": "secret123"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def _web_login(client: TestClient, email: str) -> None:
    r = client.post(
        "/login",
        data={"email": email, "password": "secret123"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def _as(client: TestClient, name: str, email: str) -> None:
    """Passa a quell'utente: registra se non esiste, altrimenti fa il login."""
    client.post("/logout", follow_redirects=False)
    r = client.post(
        "/register",
        data={"name": name, "email": email, "password": "secret123"},
        follow_redirects=False,
    )
    if r.status_code != 303:
        _web_login(client, email)


def _create_group(client: TestClient, name: str = "Viaggio") -> int:
    r = client.post(
        "/groups/new",
        data={"name": name, "kind": "trip", "base_currency": "EUR"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("?")[0].rstrip("/").split("/")[-1])


def _invite_code(client: TestClient, group_id: int) -> str:
    page = client.get(f"/groups/{group_id}").text
    return re.search(r"/join/([A-Z0-9]+)", page).group(1)


# ------------------------------------------------------------------ helper API
def _api_auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _api_register(client: TestClient, name: str, email: str) -> dict:
    r = client.post(
        "/api/register",
        json={"name": name, "email": email, "password": "secret123"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _jpeg_data_url() -> str:
    raw = b"\xff\xd8\xff\xd9"
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()


# ----------------------------------------- 1. POST /groups/{id}/invite (web)
def test_invite_regeneration_rotates_code_and_needs_members_manage(
    client: TestClient,
) -> None:
    _web_register(client, "Marco", "marco@example.com")
    group_id = _create_group(client)
    old_code = _invite_code(client, group_id)

    # Un membro semplice (senza members_manage) riceve 403.
    _as(client, "Luca", "luca@example.com")
    assert client.post(f"/join/{old_code}", follow_redirects=False).status_code == 303
    denied = client.post(f"/groups/{group_id}/invite", follow_redirects=False)
    assert denied.status_code == 403

    # Il rifiuto non ha cambiato il codice; l'owner lo rigenera.
    _as(client, "Marco", "marco@example.com")
    assert _invite_code(client, group_id) == old_code
    r = client.post(f"/groups/{group_id}/invite", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/groups/{group_id}"
    new_code = _invite_code(client, group_id)
    assert new_code != old_code

    # Il vecchio codice non funziona più, il nuovo sì.
    _as(client, "Anna", "anna@example.com")
    assert client.get(f"/join/{old_code}", follow_redirects=False).status_code == 404
    joined = client.post(f"/join/{new_code}", follow_redirects=False)
    assert joined.status_code == 303
    assert joined.headers["location"] == f"/groups/{group_id}"
    assert client.get(f"/groups/{group_id}").status_code == 200


# ----------------------------------------- 1b. POST /api/groups/{id}/invite
def test_api_invite_regeneration_returns_fresh_code(client: TestClient) -> None:
    marco = _api_register(client, "Marco", "marco@example.com")
    h_marco = _api_auth(marco["token"])
    r = client.post(
        "/api/groups",
        json={"name": "Casa", "base_currency": "EUR"},
        headers=h_marco,
    )
    assert r.status_code == 200, r.text
    group = r.json()
    gid, old_code = group["id"], group["invite_code"]

    luca = _api_register(client, "Luca", "luca@example.com")
    h_luca = _api_auth(luca["token"])
    client.post("/api/groups/join", json={"code": old_code}, headers=h_luca)
    assert (
        client.post(f"/api/groups/{gid}/invite", headers=h_luca).status_code == 403
    )

    regen = client.post(f"/api/groups/{gid}/invite", headers=h_marco)
    assert regen.status_code == 200
    new_code = regen.json()["invite_code"]
    assert new_code and new_code != old_code
    assert client.get(f"/api/invites/{old_code}").status_code == 404
    assert client.get(f"/api/invites/{new_code}").status_code == 200

    anna = _api_register(client, "Anna", "anna@example.com")
    h_anna = _api_auth(anna["token"])
    assert (
        client.post(
            "/api/groups/join", json={"code": old_code}, headers=h_anna
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/groups/join", json={"code": new_code}, headers=h_anna
        ).status_code
        == 200
    )


# ----------------------------------------- 2. GET /api/avatar/{user_id}
def test_api_avatar_serves_only_uploaded_photos(client: TestClient) -> None:
    """La route serve SOLO foto caricate: i preset SVG stanno nell'HTML.

    Il codice (`app/api.py:522-535` e `app/main.py:1988-2002`) risponde 404
    per preset e per chi non ha avatar: non è un errore 500, è il contratto
    reale. Il disegno SVG dei preset viene reso inline da `avatar_html`.
    """
    _web_register(client, "Marco", "marco@example.com")
    user_id = client.get("/api/me").json()["user"]["id"]

    # Nessun avatar: risposta valida (404 JSON), non un crash.
    r = client.get(f"/api/avatar/{user_id}")
    assert r.status_code == 404
    assert r.json()["detail"] == "Foto non trovata"

    # Avatar preset: esiste, ma non è servito da questa route.
    saved = client.post(
        "/account/avatar",
        data={"kind": "preset", "background": "#654321", "preset": "7"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert "<svg" in client.get("/account").text  # il preset è reso inline
    assert client.get(f"/api/avatar/{user_id}").status_code == 404

    # Foto caricata: bytes originali e mime dichiarato.
    saved = client.post(
        "/account/avatar",
        data={"kind": "photo", "background": "#5F8D6E", "photo": _jpeg_data_url()},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    img = client.get(f"/api/avatar/{user_id}")
    assert img.status_code == 200
    assert img.headers["content-type"].startswith("image/jpeg")
    assert img.content == b"\xff\xd8\xff\xd9"

    # Utente inesistente: 404.
    assert client.get("/api/avatar/999999").status_code == 404

    # Senza sessione: 401 JSON, non redirect al login.
    client.post("/logout", follow_redirects=False)
    assert client.get(f"/api/avatar/{user_id}").status_code == 401


# ----------------------------------------- 3. DELETE /api/friends/{other_id}
def test_api_friend_remove_is_symmetric_and_idempotent(client: TestClient) -> None:
    anna = _api_register(client, "Anna", "anna@example.com")
    beppe = _api_register(client, "Beppe", "beppe@example.com")
    h_anna = _api_auth(anna["token"])
    h_beppe = _api_auth(beppe["token"])
    code = client.get("/api/friends", headers=h_anna).json()["code"]

    # Beppe chiede l'amicizia ad Anna tramite il codice di lei; Anna accetta.
    assert (
        client.post(
            "/api/friends/request", json={"query": code}, headers=h_beppe
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/friends/{beppe['user']['id']}/accept", headers=h_anna
        ).status_code
        == 200
    )
    assert (
        client.get("/api/friends", headers=h_anna).json()["friends"][0]["status"]
        == "accepted"
    )

    # La rimozione sparisce da entrambi i lati.
    removed = client.delete(
        f"/api/friends/{anna['user']['id']}", headers=h_beppe
    )
    assert removed.status_code == 200
    assert removed.json() == {"ok": True}
    assert client.get("/api/friends", headers=h_anna).json()["friends"] == []
    assert client.get("/api/friends", headers=h_beppe).json()["friends"] == []

    # Rimuovere un non-amico (o un id inesistente) non esplode: idempotente.
    again = client.delete(f"/api/friends/{anna['user']['id']}", headers=h_beppe)
    assert again.status_code == 200
    assert again.json() == {"ok": True}
    assert (
        client.delete("/api/friends/999999", headers=h_beppe).json() == {"ok": True}
    )

    # Senza token: 401.
    assert client.delete("/api/friends/1").status_code == 401


# ----------------------------------------- 4. POST /resend-verification
class _FakeSMTP:
    """SMTP fittizio: raccoglie (destinatario, corpo) senza uscire in rete."""

    messages: list[tuple[str, str]] = []

    def __init__(self, host, port, timeout=10):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, msg):
        self.messages.append((msg["To"], msg.get_content()))


@pytest.fixture()
def _email_on(monkeypatch):
    """Attiva conferma email + SMTP fittizio per un singolo test."""
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "1")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.test")
    monkeypatch.setattr("app.email_flow.smtplib.SMTP", _FakeSMTP)
    _FakeSMTP.messages = []
    return _FakeSMTP.messages


def test_resend_verification_same_response_without_email(client: TestClient) -> None:
    """Senza conferma email attiva: stessa risposta per email nota e ignota."""
    _web_register(client, "Marco", "marco@example.com")
    known = client.post(
        "/resend-verification",
        data={"email": "marco@example.com"},
        follow_redirects=False,
    )
    unknown = client.post(
        "/resend-verification",
        data={"email": "nessuno@example.com"},
        follow_redirects=False,
    )
    for r in (known, unknown):
        assert r.status_code == 303
        assert r.headers["location"] == "/login?resent=1"
    assert known.content == unknown.content


def test_resend_verification_same_response_with_email(
    client: TestClient, _email_on
) -> None:
    """Con conferma attiva: risposta identica, ma la mail parte solo se esisti."""
    r = client.post(
        "/register",
        data={"name": "Marco", "email": "marco@example.com", "password": "secret123"},
        follow_redirects=False,
    )
    assert r.status_code == 200  # conferma attiva: nessuna sessione
    _email_on.clear()  # butta la mail di registrazione

    known = client.post(
        "/resend-verification",
        data={"email": "marco@example.com"},
        follow_redirects=False,
    )
    assert known.status_code == 303
    assert known.headers["location"] == "/login?resent=1"
    assert len(_email_on) == 1
    to, body = _email_on[0]
    assert to == "marco@example.com"
    assert "/verify-email?token=" in body

    _email_on.clear()
    unknown = client.post(
        "/resend-verification",
        data={"email": "nessuno@example.com"},
        follow_redirects=False,
    )
    assert unknown.status_code == 303
    assert unknown.headers["location"] == "/login?resent=1"
    assert _email_on == []  # nessuna mail per chi non è iscritto

    # Anti-enumerazione: la risposta HTTP è identica nei due casi.
    assert (known.status_code, known.headers["location"], known.content) == (
        unknown.status_code,
        unknown.headers["location"],
        unknown.content,
    )


# ----------------------------------------- 5. POST /groups/{id}/share/revoke
def test_share_revoke_from_web_kills_public_link(client: TestClient) -> None:
    _web_register(client, "Marco", "marco@example.com")
    group_id = _create_group(client)

    created = client.post(f"/groups/{group_id}/share", follow_redirects=False)
    assert created.status_code == 303
    page = client.get(f"/groups/{group_id}").text
    token = re.search(r"/s/([A-Za-z0-9_-]+)", page).group(1)
    assert client.get(f"/s/{token}").status_code == 200

    revoked = client.post(
        f"/groups/{group_id}/share/revoke", follow_redirects=False
    )
    assert revoked.status_code == 303
    assert client.get(f"/s/{token}").status_code == 404
    after = client.get(f"/groups/{group_id}").text
    assert "Crea link condivisibile" in after
    assert f"/s/{token}" not in after
