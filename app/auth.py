"""Autenticazione e sessioni.

Scelte "azienda":
- Hash password con bcrypt (non MD5/SHA crudi).
- Sessione lato server via cookie firmato (itsdangerous), non JWT.
  Più semplice, revocabile, e perfetto per un'app server-rendered.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets as _secrets

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import User

# SECRET_KEY da env var in produzione (Render/Vercel/Neon). Se manca, ne
# genera una random SOLO per sviluppo: in produzione una chiave casuale
# invaliderebbe tutte le sessioni a ogni riavvio (e renderebbe inutili i
# token di recupero emessi prima). Qui il fail-fast è esplicito, non un
# warning nei log.
def _is_production() -> bool:
    flags = ("VERCEL", "RENDER", "BLANCE_PRODUCTION")
    if any(os.getenv(name, "").strip().lower() not in ("", "0", "false", "no")
           for name in flags):
        return True
    return os.getenv("NODE_ENV", "").strip().lower() == "production"


_RAW_SECRET = os.getenv("SECRET_KEY", "").strip()
if not _RAW_SECRET and _is_production():
    raise RuntimeError(
        "SECRET_KEY obbligatoria in produzione: imposta la variabile d'ambiente "
        "con un valore casuale lungo (almeno 32 byte) prima di avviare l'app."
    )
SECRET_KEY = _RAW_SECRET or _secrets.token_hex(32)
_SESSION_SALT = "b-lance-session"
# Le sessioni scadono: un token rubato non vale per sempre.
SESSION_MAX_AGE = int(os.getenv("SESSION_MAX_AGE_DAYS", "30")) * 24 * 60 * 60
_serializer = URLSafeTimedSerializer(SECRET_KEY, salt=_SESSION_SALT)


def _bcrypt_input(password: str) -> bytes:
    """Pre-hash SHA-256 in base64: 44 byte, sempre entro il limite bcrypt.

    bcrypt 5 rifiuta password oltre 72 byte invece di troncarle. Pre-hashing
    elimina il limite e impedisce che due password diverse ma con lo stesso
    prefisso di 72 byte aprano lo stesso account.
    """
    return base64.b64encode(hashlib.sha256(password.encode()).digest())


def _check(candidate: bytes, hashed: bytes) -> bool:
    try:
        return bcrypt.checkpw(candidate, hashed)
    except (ValueError, TypeError):
        return False


def hash_password(password: str) -> str:
    """Genera l'hash bcrypt della password (con pre-hash SHA-256)."""
    return bcrypt.hashpw(_bcrypt_input(password), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    """Verifica la password, anche contro hash vecchi senza pre-hash."""
    stored = hashed.encode()
    # Il primo tentativo mantiene la compatibilità con gli account creati
    # prima del pre-hash; il secondo è lo schema usato ora.
    return _check(password.encode(), stored) or _check(_bcrypt_input(password), stored)


MIN_PASSWORD_LENGTH = 8

# Le password più usate al mondo: bcrypt non basta se la password è "password".
_COMMON_PASSWORDS = frozenset({
    "12345678", "123456789", "1234567890", "password", "password1",
    "qwerty123", "abc12345", "iloveyou", "admin123", "letmein1",
    "welcome1", "monkey123", "dragon123", "football", "baseball",
    "sunshine", "princess", "superman", "password123", "qwertyuiop",
})


def password_error(password: str) -> str | None:
    """Regola unica per sito e app: None se va bene, altrimenti il motivo."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"La password deve avere almeno {MIN_PASSWORD_LENGTH} caratteri."
    if password.lower() in _COMMON_PASSWORDS:
        return "Questa password è troppo comune: scegline una diversa."
    if len(set(password)) == 1:
        return "La password non può essere un solo carattere ripetuto."
    return None


def create_session_token(user_id: int, session_version: int = 0) -> str:
    """Crea il cookie di sessione per un utente.

    Include la versione di sessione: se l'utente fa "esci da tutti i
    dispositivi", i token vecchi non corrispondono più e vengono rifiutati.
    """
    return _serializer.dumps({"uid": user_id, "v": session_version})


def read_session_token(token: str) -> tuple[int, int] | None:
    """Legge (uid, versione) dal token. None se scaduto o non valido.

    Il token porta il timestamp: max_age lo fa scadere da solo. I token del
    formato vecchio (senza timestamp) risultano invalidi: tutti rifanno il
    login una volta dopo l'aggiornamento.
    """
    if not token:
        return None
    try:
        data = _serializer.loads(token, max_age=SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    uid = data.get("uid")
    if not isinstance(uid, int):
        return None
    return uid, int(data.get("v", 0))


def get_current_user(db: Session, token: str | None) -> User | None:
    """Ricava l'utente dalla sessione, o None se non loggato.

    Un token con versione diversa da quella dell'utente è stato revocato.
    """
    parsed = read_session_token(token or "")
    if parsed is None:
        return None
    uid, version = parsed
    user = db.get(User, uid)
    if user is None or user.session_version != version:
        return None
    return user


def get_user_by_email(db: Session, email: str) -> User | None:
    """Cerca un utente per email (case-insensitive)."""
    return db.scalar(select(User).where(User.email == email.strip().lower()))


# ------------------------------------------------------- codici di recupero
# Alfabeto senza caratteri ambigui (niente I, L, O, 0, 1): facili da copiare
# a mano da un foglio stampato. 12 caratteri = circa 60 bit di entropia.
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def generate_recovery_codes(count: int = 8) -> list[str]:
    """Genera codici nel formato XXXX-XXXX-XXXX, mostrati una sola volta."""
    codes: list[str] = []
    for _ in range(count):
        raw = "".join(_secrets.choice(_RECOVERY_ALPHABET) for _ in range(12))
        codes.append("-".join(raw[i : i + 4] for i in range(0, 12, 4)))
    return codes


def normalize_recovery_code(code: str) -> str:
    """Accetta spazi, minuscole e trattini: resta solo A-Z e 2-9."""
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    """HMAC-SHA256 con la SECRET_KEY: veloce e sicuro per token ad alta entropia."""
    normalized = normalize_recovery_code(code)
    return hmac.new(
        SECRET_KEY.encode(), normalized.encode(), hashlib.sha256
    ).hexdigest()


def verify_recovery_code(code: str, hashed: str) -> bool:
    """Confronto a tempo costante contro l'hash salvato."""
    if not hashed:
        return False
    return hmac.compare_digest(hash_recovery_code(code), hashed)
