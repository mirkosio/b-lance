"""Applicazione b-lance — FastAPI.

App per dividere le spese con amici: weekend, gite, cene.
Punti di forza rispetto ai competitor:
- importi in centesimi (niente conti che non tornano)
- pagamento parziale reale ("ha saldato 20 su 47,50")
- divisione in un numero minimo di bonifici
- invito via link/WhatsApp senza installare niente
"""

from __future__ import annotations

import asyncio
import base64
import io
import re as _re_import
import binascii
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import (
    Depends, FastAPI, File, Form, HTTPException, Query, Request, Response,
    UploadFile,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import qrcode
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session, selectinload
from starlette.exceptions import HTTPException as StarletteHTTPException
from xml.sax.saxutils import escape

from .account import anonymize_user
from .avatars import (
    avatar_html,
    clean_color as clean_avatar_color,
    decode_photo,
    preset_svg,
    PRESET_NAMES,
    DEFAULT_BG,
    MAX_PHOTO_BYTES,
)
from .analytics import (
    EVENTS,
    daily as usage_daily,
    guard_event_request,
    has_consent,
    record_event,
    totals as usage_totals,
)
from .api import router as api_router
from .auth import (
    create_session_token,
    generate_recovery_codes,
    get_current_user,
    get_user_by_email,
    hash_password,
    hash_recovery_code,
    verify_password,
    verify_recovery_code,
)
from .core.currencies import is_valid_currency, sorted_currencies
from .core.categories import CATEGORIES, category_label, clean_category
from .core.money import (
    MoneyError,
    format_amount,
    format_amount_plain,
    parse_user_amount,
)
from .core.recurring import deactivate_rules_for_user, materialize_due
from .core.csv_import import (
    ImportError_,
    guess_columns,
    parse_csv,
    validate_rows,
)
from .core.share import share_expires_at, share_is_expired
from .core.stats import build_stats
from .core.wallets import WALLET_PROVIDERS, clean_wallet
from .core.splitting import SplitMethod, compute_shares
from .database import get_db, init_db
from .email_flow import (
    EmailUnavailable,
    consume_token,
    discard_tokens,
    is_verified,
    new_token,
    send_mail,
    smtp_configured,
    verification_required,
)
from .friends import friend_code, find_user, friend_ids, friendship_between
from .export import group_csv, group_pdf, summary_pdf
from .models import (
    Expense,
    Group,
    GroupBudget,
    GroupMember,
    Payment,
    RecoveryCode,
    RecurringExpense,
    Friendship,
    UserWallet,
    UserAvatar,
    Share,
    User,
    utcnow,
)
from .permissions import (
    ALL_PERMS,
    EDITABLE_ROLES,
    PERMISSIONS,
    can,
    clamped_perms,
    effective_perms,
)
from .services import compute_balances
from .throttle import (
    clear_login_failures,
    guard_email_request,
    guard_login,
    guard_register,
    record_login_failure,
    record_register,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Crea le tabelle all'avvio. Sostituisce il deprecato on_event."""
    init_db()
    yield


BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="b-lance", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

SESSION_COOKIE = "bl_session"


def _is_https(request: Request) -> bool:
    """Schema effettivo dietro il proxy (Vercel/Render terminano il TLS).

    `request.url.scheme` da solo può essere http anche quando il client ha
    parlato HTTPS con il reverse proxy: il cookie deve comunque avere Secure.
    """
    forwarded = request.headers.get("x-forwarded-proto", "")
    if forwarded:
        return forwarded.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


# Una sola fonte per la versione mostrata nelle pagine informative del sito.
# Il test test_versione_coerente la confronta con ui.dart e con il README.
APP_VERSION = "1.9.5"
logger = logging.getLogger("b-lance")


class DBColdStartRetry:
    """Riprova una volta se il database si sta svegliando.

    Neon gratuito si sospende dopo qualche minuto: la prima richiesta può
    fallire con errore di connessione e mandare un 500 al browser. Aspetto
    1,5s e riprovo una volta sola — a quel punto il DB è sveglio.

    Regole: solo GET (mai ritentare una mutazione) e solo se il server non
    ha ancora iniziato a rispondere. Middleware ASGI puro: richiamare l'app
    è lecito, mentre con il doppio call_next di BaseHTTP si finisce in
    anyio.EndOfStream.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return

        started = False

        async def send_wrapper(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        for attempt in (1, 2):
            try:
                await self.app(scope, receive, send_wrapper)
                return
            except (OperationalError, PoolTimeoutError) as exc:
                if attempt == 2 or started:
                    raise
                logger.warning(
                    "DB non pronto su %s %s, riprovo: %s",
                    scope["method"],
                    scope["path"],
                    exc,
                )
                await asyncio.sleep(1.5)


app.add_middleware(DBColdStartRetry)

# API JSON per l'app Android nativa: stessa logica del web (app/api.py).
app.include_router(api_router)


@app.middleware("http")
async def service_worker_no_cache(request: Request, call_next):
    """sw.js MAI dalla cache del browser: altrimenti la PWA resta bloccata
    sulla versione vecchia (HTML nuovo + CSS vecchio = layout distrutto)."""
    response = await call_next(request)
    if request.url.path == "/static/sw.js":
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        # Il worker vive sotto /static, ma deve controllare tutto il sito.
        response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.middleware("http")
async def private_no_store(request: Request, call_next):
    """Le pagine con dati dell'account non finiscano nella cache del browser."""
    response = await call_next(request)
    path = request.url.path
    private = (
        path.startswith(("/account", "/groups", "/api/", "/join/", "/s/"))
        or path in ("/login", "/register", "/recover")
        or (path == "/" and request.cookies.get(SESSION_COOKIE))
    )
    if private:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def vercel_function_prefix(request: Request, call_next):
    """Su Vercel l'app e' montata sotto /api/index (preset FastAPI) e le
    richieste arrivano con quel prefisso nel path: senza toglierlo ogni
    rotta darebbe 404. In produzione normale (Render) il prefisso non
    c'e' e questo non fa nulla."""
    path = request.url.path
    if path == "/api/index":
        request.scope["path"] = "/"
    elif path.startswith("/api/index/"):
        request.scope["path"] = path[len("/api/index"):]
    return await call_next(request)


# CSP: oggi i template usano ancora script e stili inline, quindi
# 'unsafe-inline' è temporaneo. Il resto chiude i vettori classici (object,
# base, frame, form verso altri domini) e limita font/immagini al dominio e
# ai provider già usati dal progetto.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "worker-src 'self' blob:"
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Header di sicurezza anche quando non siamo dietro Vercel."""
    response = await call_next(request)
    if "Content-Security-Policy" not in response.headers:
        response.headers["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY
    if "Strict-Transport-Security" not in response.headers and _is_https(request):
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


# Request id accettato dal client solo se innocuo (niente header injection).
_REQUEST_ID_RE = _re_import.compile(r"[A-Za-z0-9_-]{1,64}")


@app.middleware("http")
async def access_log(request: Request, call_next):
    """Log una riga su Vercel: request id, metodo, path, status, user-agent.

    L'UA 'Dart/...' e' l'impronta dell'app Android: cosi' si vede subito
    se un telefono arriva davvero al server. Il request id torna anche
    all'utente, per correlare una segnalazione con i log.
    """
    raw_id = request.headers.get("x-request-id", "")
    request_id = (
        raw_id
        if _REQUEST_ID_RE.fullmatch(raw_id)
        else secrets.token_hex(8)
    )
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    ua = request.headers.get("user-agent", "-")
    print(
        f"[req] {request_id} {request.method} {request.url.path} "
        f"-> {response.status_code} ua={ua}"
    )
    return response

# Pagina di errore "umana": niente "Internal Server Error" a freddo.
# Il traceback completo finisce comunque nei log di Render.
ERROR_PAGE = """<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Errore — B-Lance</title>
<style>
 body{background:#f5f4ef;color:#242b27;font-family:Inter,system-ui,-apple-system,sans-serif;
      display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
 .box{text-align:center;max-width:420px;padding:28px;background:#fff;border:1px solid #e5e2d8;
      border-radius:16px;box-shadow:0 10px 26px rgba(31,41,35,.06)}
 h1{font-size:1.35rem;margin:0 0 10px}
 p{color:#6c776f;line-height:1.5;font-size:.95rem}
 a{display:inline-block;margin-top:18px;padding:10px 18px;border-radius:11px;
   background:#47684f;color:#fff;text-decoration:none;font-weight:700}
</style></head>
<body><div class="box">
 <h1>Qualcosa è andato storto</h1>
 <p>Errore momentaneo: riprova tra qualche secondo. I saldi non sono persi.</p>
 <a href="/">Torna alla home</a>
</div></body></html>"""


def _back_with_err(request: Request, message: str) -> RedirectResponse:
    """Rimanda l'utente da dove veniva, col messaggio per il toast custom."""
    back = request.headers.get("referer", "")
    path = urlsplit(back).path if back else "/"
    if not path.startswith("/"):
        path = "/"
    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}err={quote(message)}", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """Niente pagine nere su bianco: nel browser l'errore torna come toast.

    I test e le chiamate API (che non mandano Accept: text/html) tengono il
    JSON classico con lo stesso codice di stato.
    """
    # Nota: gli headers di Starlette sono dict CASE-SENSITIVE ("Location",
    # non "location"): cercalo in modo case-insensitive.
    location = None
    if exc.headers:
        for key, value in exc.headers.items():
            if key.lower() == "location":
                location = value
                break
    if location:
        # Redirect voluti (es. require_user -> /login): rispettali com'erano.
        return RedirectResponse(location, status_code=exc.status_code)
    detail = exc.detail if isinstance(exc.detail, str) else ""
    if not detail or detail == "Not Found":
        detail = "Pagina non trovata"
    if request.url.path.startswith("/api/"):
        # L'app nativa riceve SEMPRE JSON, mai redirect HTML con ?err=.
        return JSONResponse({"detail": detail}, status_code=exc.status_code)
    if "text/html" in request.headers.get("accept", ""):
        return _back_with_err(request, detail)
    return JSONResponse({"detail": detail}, status_code=exc.status_code)


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> HTMLResponse:
    """500: nel browser torni da dove venivi con un toast, mai testo crudo."""
    logger.exception("Errore non gestito su %s %s", request.method, request.url.path)
    if request.url.path.startswith("/api/"):
        # Mai HTML all'app: solo JSON con codice di stato.
        return JSONResponse(
            {"detail": "Errore momentaneo: riprova tra qualche secondo."},
            status_code=500,
        )
    if (
        "text/html" in request.headers.get("accept", "")
        and request.url.path != "/"
        and "err=" not in (request.url.query or "")
    ):
        # Loop-safe: se anche la home fa 500, qui non reindirizza più.
        return _back_with_err(
            request,
            "Errore momentaneo: riprova tra qualche secondo. I saldi non sono persi.",
        )
    return HTMLResponse(ERROR_PAGE, status_code=500)


@app.get("/.well-known/assetlinks.json", response_class=JSONResponse)
async def assetlinks():
    """Digital Asset Links: collega l'APK firmato al dominio.

    Senza questo file Chrome mostrerebbe la barra "sito non verificato"
    dentro l'app installata.
    """
    return [
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": "com.mirkosio.blance",
                "sha256_cert_fingerprints": [
                    # Firma reale dell'APK (keystore b-lance).
                    "9F:D8:69:2E:7F:92:8E:B9:07:5D:5F:47:C9:F5:76:A7:45:A7:5B:E7:5C:6E:76:19:49:A2:49:84:6D:E2:F0:3C"
                ],
            },
        }
    ]


# ---------------------------------------------------------------- filtri Jinja
def _currency_exponent(code: str = "EUR") -> int:
    """Cifre decimali della valuta: 2 per l'euro, 0 per lo yen, 3 per il kd."""
    from .core.currencies import get_currency

    try:
        return get_currency(code).exponent
    except ValueError:
        return 2


def _jinja_filters() -> None:
    # Formattazione generica (default EUR).
    templates.env.filters["money"] = lambda minor, code="EUR": format_amount(int(minor), code)
    templates.env.filters["money_input"] = lambda minor, code="EUR": format_amount_plain(int(minor), code)
    templates.env.filters["eur"] = lambda minor: format_amount(int(minor), "EUR")
    templates.env.filters["euro_major"] = lambda minor: f"{int(minor) / 100:.2f}"
    # Valute senza tasso automatico: il form deve chiedere il tasso a mano.
    from .core.currencies import CURRENCIES
    from .core.exchange import RATES_VS_EUR

    templates.env.globals["no_rate_codes"] = sorted(
        c for c in CURRENCIES if c != "EUR" and c not in RATES_VS_EUR
    )
    templates.env.globals["categories"] = CATEGORIES
    templates.env.globals["category_label"] = category_label
    # Esponente della valuta (cifre decimali): serve al contatore animato
    # per formattare come il backend. 2 per l'euro, 0 per lo yen.
    templates.env.globals["currency_exponent"] = _currency_exponent
    templates.env.globals["preset_svg"] = preset_svg
    templates.env.globals["preset_names"] = PRESET_NAMES


_jinja_filters()


# ---------------------------------------------------------------- dipendenze
def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """Utente loggato oppure None. Le rotte protette lo rifiutano."""
    token = request.cookies.get(SESSION_COOKIE)
    user = get_current_user(db, token)
    if user is not None:
        request.state.avatar = db.get(UserAvatar, user.id)
        request.state.user_id = user.id
    return user


def _avatar_tag(request: Request, user: User, size: int = 40, avatar=None) -> str:
    """Tag HTML dell'avatar, usato dai template con |safe."""
    if avatar is None:
        avatar = getattr(request.state, "avatar", None)
    return avatar_html(user.id, user.name, user.color, size, avatar)


# Registrato dopo la definizione: _jinja_filters() gira all'import del modulo.
templates.env.globals["avatar_html"] = _avatar_tag
templates.env.globals["avatar_piece"] = avatar_html


def _safe_next(target: str | None) -> str:
    """Dove tornare dopo login/registrazione: solo pagine interne.

    Blocca l'open redirect: niente https://esterno, //dominio o backslash.
    """
    t = (target or "").strip()
    if t.startswith("/") and not t.startswith("//") and ":" not in t and "\\" not in t:
        return t
    return "/"


def require_user(
    request: Request, user: User | None = Depends(current_user)
) -> User:
    """Come current_user ma con redirect: dopo il login torni dove eri.

    Fondamentale per gli inviti: chi apre il link non loggato finisce su
    /login?next=/join/CODE e dopo essersi registrato entra DAVVERO nel gruppo.
    """
    if user is None:
        dest = quote(request.url.path, safe="/")
        raise HTTPException(status_code=303, headers={"Location": f"/login?next={dest}"})
    return user


def _make_invite_code() -> str:
    """Codice invito corto e leggibile (no caratteri ambigui)."""
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _get_group_for_user(db: Session, group_id: int, user: User) -> Group:
    """Carica un gruppo solo se l'utente ne fa parte, altrimenti 404."""
    group = db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Gruppo non trovato")
    is_member = db.scalar(
        select(GroupMember.id).where(
            GroupMember.group_id == group_id, GroupMember.user_id == user.id
        )
    )
    if is_member is None:
        # Non riveliamo l'esistenza di gruppi a cui non partecipi.
        raise HTTPException(status_code=404, detail="Gruppo non trovato")
    return group


def _member_row(db: Session, group_id: int, user: User) -> GroupMember:
    """Membership dell'utente nel gruppo (già verificata come membro)."""
    member = db.scalar(
        select(GroupMember).where(
            GroupMember.group_id == group_id, GroupMember.user_id == user.id
        )
    )
    if member is None:
        raise HTTPException(status_code=404, detail="Gruppo non trovato")
    return member


def _has_history(db: Session, group_id: int) -> bool:
    """True se il gruppo ha già spese o pagamenti registrati."""
    has_expense = db.scalar(
        select(Expense.id).where(Expense.group_id == group_id).limit(1)
    )
    has_payment = db.scalar(
        select(Payment.id).where(Payment.group_id == group_id).limit(1)
    )
    return has_expense is not None or has_payment is not None


def _require_perm(
    db: Session, group_id: int, user: User, perm: str
) -> tuple[Group, GroupMember]:
    """Gruppo + membership, solo se l'utente ha quel permesso.

    404 se non è membro (non si rivela il gruppo), 403 se manca il permesso.
    """
    group = _get_group_for_user(db, group_id, user)
    member = _member_row(db, group_id, user)
    if not can(member.role, member.perms, perm):
        raise HTTPException(
            status_code=403,
            detail="Non hai il permesso per fare questa operazione",
        )
    return group, member


# ---------------------------------------------------------------- pagine pubbliche
@app.get("/health")
def health() -> dict:
    return {"status": "ok", "app": "b-lance"}


@app.get("/robots.txt")
def robots(request: Request) -> Response:
    base = str(request.base_url).rstrip("/")
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /account\n"
        "Disallow: /recover\n"
        "Disallow: /groups/\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return Response(body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml")
def sitemap(request: Request) -> Response:
    base = str(request.base_url).rstrip("/")
    urls = [
        "/",
        "/about",
        "/come-funziona",
        "/android",
        "/faq",
        "/privacy",
        "/come-manteniamo",
        "/chi-siamo",
        "/guida-vacanza",
        "/amici",
        "/i-tuoi-dati",
        "/andamento",
        "/demo",
        "/login",
        "/register",
    ]
    items = "".join(f"<url><loc>{base}{path}</loc></url>" for path in urls)
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{items}</urlset>"
    )
    return Response(body, media_type="application/xml; charset=utf-8")


@app.get("/")
def home(request: Request, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    """Landing o dashboard. Se loggato mostro i suoi gruppi."""
    if user is None:
        return templates.TemplateResponse(request, "landing.html", {"request": request})

    groups = db.scalars(
        select(Group)
        .join(GroupMember, GroupMember.group_id == Group.id)
        .where(GroupMember.user_id == user.id)
        .options(selectinload(Group.members).selectinload(GroupMember.user))
    ).all()

    # Saldo aggregato PER VALUTA: non sommo mai EUR con JPY.
    # Ritorna {currency: net_minor} così il template mostra ogni valuta.
    net_by_currency: dict[str, int] = {}
    group_nets: dict[int, int] = {}
    for g in groups:
        materialize_due(db, g.id)
        view = compute_balances(db, g)
        for m in view.members:
            if m.user_id == user.id:
                code = g.base_currency
                net_by_currency[code] = net_by_currency.get(code, 0) + m.net_minor
                group_nets[g.id] = m.net_minor

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "request": request,
            "user": user,
            "groups": groups,
            "net_by_currency": net_by_currency,
            "group_nets": group_nets,
        },
    )


# ---------------------------------------------------------------- auth
@app.get("/register")
def register_form(
    request: Request,
    user: User | None = Depends(current_user),
    next_url: str = Query("", alias="next"),
):
    if user:
        return RedirectResponse(_safe_next(next_url), status_code=303)
    return templates.TemplateResponse(
        request, "register.html", {"request": request, "next": next_url}
    )


@app.post("/register")
def register(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    next_url: str = Form("", alias="next"),
    db: Session = Depends(get_db),
):
    guard_register(db, request)
    email = email.strip().lower()
    if len(password) < 6:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "request": request,
                "error": "La password deve avere almeno 6 caratteri.",
                "next": next_url,
            },
            status_code=400,
        )
    if get_user_by_email(db, email):
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "request": request,
                "error": "Esiste già un account con questa email.",
                "next": next_url,
            },
            status_code=400,
        )
    palette = ["#6366f1", "#ec4899", "#f59e0b", "#10b981", "#0ea5e9", "#8b5cf6"]
    user = User(
        name=name.strip(),
        email=email,
        password_hash=hash_password(password),
        color=palette[len(email) % len(palette)],
    )
    db.add(user)
    db.commit()
    record_register(db, request)
    record_event(db, request, "register")

    if verification_required():
        if not smtp_configured():
            # Meglio non creare un account che nessuno potrebbe confermare.
            discard_tokens(db, user.id)
            db.delete(user)
            db.commit()
            return templates.TemplateResponse(
                request,
                "register.html",
                {
                    "request": request,
                    "next": next_url,
                    "error": (
                        "La conferma email è attiva ma il servizio email non "
                        "è configurato. Riprova più tardi o scrivici su GitHub."
                    ),
                },
                status_code=503,
            )
        token = new_token(db, user.id, "verify", hours=24)
        link = str(request.base_url).rstrip("/") + f"/verify-email?token={token}"
        try:
            send_mail(
                email,
                "Conferma la tua email — b-lance",
                "Ciao,\n\nconferma il tuo indirizzo aprendo questo link "
                "(vale 24 ore e si può usare una sola volta):\n\n"
                f"{link}\n\n"
                "Se non hai creato tu questo account, ignora il messaggio.\n",
            )
        except EmailUnavailable:
            discard_tokens(db, user.id)
            db.delete(user)
            db.commit()
            return templates.TemplateResponse(
                request,
                "register.html",
                {
                    "request": request,
                    "next": next_url,
                    "error": (
                        "Non siamo riusciti a mandare la email di conferma. "
                        "Nessun account è stato creato: riprova più tardi."
                    ),
                },
                status_code=503,
            )
        return templates.TemplateResponse(
            request,
            "register.html",
            {"request": request, "next": next_url, "sent": email},
        )

    # Torna dove stava l'utente (es. il link di invito al gruppo).
    resp = RedirectResponse(_safe_next(next_url), status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        create_session_token(user.id, user.session_version),
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return resp


@app.get("/login")
def login_form(
    request: Request,
    user: User | None = Depends(current_user),
    next_url: str = Query("", alias="next"),
    reset: str = Query(""),
):
    if user:
        return RedirectResponse(_safe_next(next_url), status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {"request": request, "next": next_url, "reset": bool(reset.strip())},
    )


@app.post("/login")
def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    next_url: str = Form("", alias="next"),
    db: Session = Depends(get_db),
):
    guard_login(db, request, email)
    user = get_user_by_email(db, email)
    if not user or not verify_password(password, user.password_hash):
        record_login_failure(db, request, email)
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "request": request,
                "error": "Email o password errati.",
                "next": next_url,
            },
            status_code=400,
        )
    clear_login_failures(db, email)
    if verification_required() and not is_verified(db, user.id):
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "request": request,
                "next": next_url,
                "error": (
                    "Conferma prima il tuo indirizzo email: controlla la "
                    "posterella o chiedi un nuovo link qui sotto."
                ),
                "unverified_email": user.email,
            },
            status_code=403,
        )
    # Torna dove stava l'utente (es. il link di invito al gruppo).
    resp = RedirectResponse(_safe_next(next_url), status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        create_session_token(user.id, user.session_version),
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ------------------------------------------------- recupero password
@app.get("/recover")
def recover_form(
    request: Request,
    user: User | None = Depends(current_user),
    email: str = Query(""),
):
    if user:
        return RedirectResponse("/account", status_code=303)
    return templates.TemplateResponse(
        request, "recover.html", {"request": request, "email": email}
    )


@app.post("/recover")
def recover_password(
    request: Request,
    email: str = Form(...),
    code: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    """Rientro con un codice monouso: nessuna email da inviare.

    Messaggio identico per email inesistente e codice errato, così non si
    può capire quali email sono registrate.
    """
    def render_error(message: str, status_code: int = 400):
        return templates.TemplateResponse(
            request,
            "recover.html",
            {"request": request, "email": email.strip(), "error": message},
            status_code=status_code,
        )

    if len(password) < 6:
        return render_error("La nuova password deve avere almeno 6 caratteri.")

    user = get_user_by_email(db, email)
    matched: RecoveryCode | None = None
    if user is not None:
        unused = db.scalars(
            select(RecoveryCode).where(
                RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)
            )
        ).all()
        for candidate in unused:
            if verify_recovery_code(code, candidate.code_hash):
                matched = candidate
                break

    if user is None or matched is None:
        return render_error("Email o codice di recupero non validi.")

    user.password_hash = hash_password(password)
    # Butta fuori tutte le sessioni vecchie: se il codice era stato rubato,
    # chi era dentro non resta dentro.
    user.session_version += 1
    matched.used_at = utcnow()
    db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)


# ------------------------------------------- conferma email e link di recupero
@app.get("/verify-email")
def verify_email(
    request: Request,
    token: str = Query(""),
    db: Session = Depends(get_db),
):
    row = consume_token(db, token, "verify")
    if row is None:
        return templates.TemplateResponse(
            request, "verify_email.html", {"request": request, "ok": False}
        )
    user = db.get(User, row.user_id)
    if user is None:
        return templates.TemplateResponse(
            request, "verify_email.html", {"request": request, "ok": False}
        )
    row.used_at = utcnow()
    db.commit()
    return templates.TemplateResponse(
        request, "verify_email.html", {"request": request, "ok": True}
    )


@app.post("/resend-verification")
def resend_verification(
    request: Request,
    email: str = Form(...),
    db: Session = Depends(get_db),
):
    """Risposta identica per email sconosciuta: non riveliamo chi è iscritto."""
    guard_email_request(db, request, "verify")
    if verification_required() and smtp_configured():
        user = get_user_by_email(db, email)
        if user is not None and not is_verified(db, user.id):
            token = new_token(db, user.id, "verify", hours=24)
            link = str(request.base_url).rstrip("/") + f"/verify-email?token={token}"
            try:
                send_mail(
                    user.email,
                    "Conferma la tua email — b-lance",
                    "Conferma il tuo indirizzo (link valido 24 ore, monouso):\n\n"
                    f"{link}\n",
                )
            except EmailUnavailable:
                pass
    return RedirectResponse("/login?resent=1", status_code=303)


@app.get("/recover-email")
def recover_email_form(
    request: Request,
    user: User | None = Depends(current_user),
):
    if user:
        return RedirectResponse("/account", status_code=303)
    return templates.TemplateResponse(
        request, "recover_email.html", {"request": request}
    )


@app.post("/recover-email")
def recover_email(
    request: Request,
    email: str = Form(...),
    db: Session = Depends(get_db),
):
    def render(**extra):
        return templates.TemplateResponse(
            request,
            "recover_email.html",
            {"request": request, "email": email.strip(), **extra},
        )

    if not smtp_configured():
        return render(
            error=(
                "Il recupero via email non è disponibile su questa istanza. "
                "Se hai i codici di recupero, usa l'altra pagina."
            )
        )
    guard_email_request(db, request, "recover")
    user = get_user_by_email(db, email)
    if user is not None:
        token = new_token(db, user.id, "recover", hours=1)
        link = str(request.base_url).rstrip("/") + f"/reset-password?token={token}"
        send_mail(
            user.email,
            "Reimposta la password — b-lance",
            "Hai chiesto una nuova password. Apri questo link entro un'ora "
            "(si può usare una sola volta):\n\n"
            f"{link}\n\n"
            "Se non sei stato tu, ignora il messaggio: la password resta invariata.\n",
        )
    return render(sent=True)


@app.get("/reset-password")
def reset_password_form(
    request: Request,
    token: str = Query(""),
):
    return templates.TemplateResponse(
        request, "reset_password.html", {"request": request, "token": token}
    )


@app.post("/reset-password")
def reset_password(
    request: Request,
    token: str = Form(""),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    def render_error(message: str):
        return templates.TemplateResponse(
            request,
            "reset_password.html",
            {"request": request, "token": token, "error": message},
            status_code=400,
        )

    if len(password) < 6:
        return render_error("La nuova password deve avere almeno 6 caratteri.")
    row = consume_token(db, token, "recover")
    if row is None:
        return render_error("Il link non è valido, è scaduto o è già stato usato.")
    user = db.get(User, row.user_id)
    if user is None:
        return render_error("Il link non è valido, è scaduto o è già stato usato.")
    user.password_hash = hash_password(password)
    user.session_version += 1
    row.used_at = utcnow()
    db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)


# ---------------------------------------------------------------- amici
def _friends_context(request: Request, user: User, db: Session, **extra) -> dict:
    rows = db.scalars(
        select(Friendship).where(
            or_(
                Friendship.requester_id == user.id,
                Friendship.addressee_id == user.id,
            )
        ).order_by(Friendship.created_at.desc())
    ).all()
    people = []
    for row in rows:
        other_id = (
            row.addressee_id if row.requester_id == user.id
            else row.requester_id
        )
        other = db.get(User, other_id)
        if other is None:
            continue
        people.append({
            "id": other.id,
            "name": other.name,
            "handle": other.handle or "",
            "status": row.status,
            "incoming": row.addressee_id == user.id,
            "avatar": db.get(UserAvatar, other.id),
        })
    base = {
        "request": request,
        "user": user,
        "people": people,
        "my_code": friend_code(db, user.id),
        "link": str(request.base_url).rstrip("/") + "/amici?add=" + friend_code(db, user.id),
    }
    base.update(extra)
    return base


@app.get("/amici")
def friends_page(
    request: Request,
    add: str = Query(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    return templates.TemplateResponse(
        request,
        "friends.html",
        _friends_context(request, user, db, add=add.strip().upper()),
    )


@app.post("/amici/request")
def friend_request(
    request: Request,
    query: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    target = find_user(db, query)
    if target is None:
        return templates.TemplateResponse(
            request,
            "friends.html",
            _friends_context(
                request, user, db,
                error="Nessun utente con quel nome o codice. Controlla e riprova.",
            ),
            status_code=404,
        )
    if target.id == user.id:
        return templates.TemplateResponse(
            request,
            "friends.html",
            _friends_context(request, user, db, error="Non puoi aggiungere te stesso."),
            status_code=400,
        )
    existing = friendship_between(db, user.id, target.id)
    if existing is None:
        db.add(
            Friendship(
                requester_id=user.id,
                addressee_id=target.id,
                status="pending",
            )
        )
        db.commit()
    return RedirectResponse("/amici?ok=1", status_code=303)


@app.post("/amici/{other_id}/accept")
def friend_accept(
    other_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    row = friendship_between(db, user.id, other_id)
    if row is not None and row.addressee_id == user.id:
        row.status = "accepted"
        row.updated_at = utcnow()
        db.commit()
    return RedirectResponse("/amici?ok=1", status_code=303)


@app.post("/amici/{other_id}/remove")
def friend_remove(
    other_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    row = friendship_between(db, user.id, other_id)
    if row is not None:
        db.delete(row)
        db.commit()
    return RedirectResponse("/amici?ok=1", status_code=303)


# ---------------------------------------------------------------- informazioni
@app.get("/about")
def about_page(
    request: Request,
    user: User | None = Depends(current_user),
):
    return templates.TemplateResponse(
        request,
        "about.html",
        {"request": request, "user": user, "app_version": APP_VERSION},
    )


_INFO_PAGES = {
    "come-funziona": {
        "eyebrow": "In pochi passaggi",
        "title": "Come funziona",
        "intro": (
            "Segna le spese mentre siete insieme. b-lance tiene il conto e, "
            "alla fine, ti dice chi paga chi con il minor numero di bonifici."
        ),
        "facts": ["Al centesimo", "Pagamenti parziali", "Bonifici minimi"],
        "layout": "steps",
        "example": {
            "eyebrow": "Un esempio concreto",
            "title": "Weekend a Bologna, in tre",
            "body": (
                "Tre amici, tre spese pagate da persone diverse. Nessuno deve "
                "rifare i calcoli o ricordare chi ha anticipato cosa."
            ),
            "rows": [
                {"label": "Cena", "detail": "pagata da Marco", "amount": "90,00 €"},
                {"label": "Benzina", "detail": "pagata da Sara", "amount": "60,00 €"},
                {"label": "Casa", "detail": "pagata da Luca", "amount": "240,00 €"},
            ],
            "total": "390,00 €",
            "result": (
                "Alla fine bastano due bonifici: Marco versa 40,00 € a Luca "
                "e Sara 70,00 € a Luca. Il conto è saldato."
            ),
        },
        "sections": [
            {
                "mark": "01",
                "title": "Crea il gruppo",
                "body": (
                    "Dai un nome al viaggio, alla casa o alla cena. Invita chi "
                    "partecipa con un link, un QR o il suo username: la rubrica "
                    "del telefono resta fuori."
                ),
            },
            {
                "mark": "02",
                "title": "Aggiungi le spese",
                "body": (
                    "Scrivi chi ha pagato e come dividere: parti uguali, importi "
                    "esatti o percentuali. Puoi anche segnare una spesa "
                    "ricorrente, come l'affitto o l'abbonamento."
                ),
            },
            {
                "mark": "03",
                "title": "Registra i pagamenti",
                "body": (
                    "Quando qualcuno salda, anche solo in parte, registralo. Il "
                    "saldo scende subito e il resto resta visibile a tutti."
                ),
            },
            {
                "mark": "04",
                "title": "Chiudi i conti",
                "body": (
                    "Il riepilogo propone i trasferimenti necessari. Puoi "
                    "condividerlo come link, immagine o PDF senza mostrare le "
                    "spese."
                ),
            },
        ],
        "closing": (
            "Non serve un foglio Excel e non serve ricordare chi ha pagato cosa: "
            "lo storico resta nel gruppo, anche quando una spesa viene annullata."
        ),
        "cta": {
            "href": "/register",
            "label": "Crea il tuo primo gruppo",
            "auth_href": "/groups/new",
            "auth_label": "Crea un gruppo",
        },
        "secondary": {"href": "/faq", "label": "Hai una domanda? Leggi le FAQ"},
    },
    "android": {
        "eyebrow": "Sempre con te",
        "title": "App Android",
        "intro": (
            "L'app Android è Flutter nativo: usa la stessa API del sito, ma è "
            "pensata per essere usata con una mano. Il Cassiere funziona anche "
            "senza rete."
        ),
        "facts": ["Nativa, non WebView", "Cassiere offline", "Aggiornamenti da GitHub"],
        "layout": "steps",
        "sections": [
            {
                "mark": "01",
                "title": "Scarica l'APK",
                "body": (
                    "Apri la pagina delle release e scarica l'ultima versione "
                    f"(v{APP_VERSION}). Android potrebbe chiederti di consentire "
                    "l'installazione da questa fonte: è normale per un'app "
                    "distribuita fuori dal Play Store."
                ),
            },
            {
                "mark": "02",
                "title": "Accedi o usa il Cassiere",
                "body": (
                    "Con l'account ritrovi i gruppi online. Il Cassiere, invece, "
                    "resta sul telefono: utile per una cena o una gita senza "
                    "connessione."
                ),
            },
            {
                "mark": "03",
                "title": "Aggiorna senza sorprese",
                "body": (
                    "Le prossime versioni manterranno la stessa firma. Se passi "
                    "dalla 1.5.0 alla 1.6.0, disinstalla prima la vecchia "
                    "versione: la chiave di firma è cambiata. I gruppi online "
                    "restano; quelli solo Cassiere possono andare persi."
                ),
            },
            {
                "mark": "04",
                "title": "Requisiti",
                "body": (
                    "Serve Android 7.0 o successivo. Il sito resta completo su "
                    "iPhone e su qualsiasi browser, anche senza installare "
                    "nulla."
                ),
            },
            {
                "mark": "05",
                "title": "Link web per chi non ha l'app",
                "body": (
                    "Dal foglio \"Condividi riepilogo\" scegli \"Link web\": chi "
                    "lo apre vede saldi e bonifici nel browser, senza account. "
                    "I dati stanno dentro il link, dopo il simbolo #, quindi il "
                    "server non li riceve."
                ),
            },
        ],
        "closing": (
            "L'app non chiede la rubrica e non usa la posizione. I permessi "
            "servono solo per condividere un file o aprire un link del gruppo."
        ),
        "cta": {
            "href": "https://github.com/mirkosio/b-lance/releases",
            "label": "Apri le release",
        },
        "secondary": {"href": "/faq", "label": "Domande sull'app? Leggi le FAQ"},
    },
    "faq": {
        "eyebrow": "Risposte semplici",
        "title": "Domande frequenti",
        "intro": (
            "Le risposte rapide su gruppi, pagamenti e dati. Se non trovi la "
            "tua domanda, apri una issue su GitHub: il progetto è aperto."
        ),
        "facts": ["Gratis", "Senza rubrica", "Link a scadenza"],
        "layout": "faq",
        "sections": [
            {
                "title": "b-lance è gratis?",
                "body": (
                    "Sì. Le funzioni disponibili sono gratuite, senza "
                    "pubblicità e senza vendita di dati. Il codice è aperto su "
                    "GitHub."
                ),
            },
            {
                "title": "Devo caricare la rubrica del telefono?",
                "body": (
                    "No. Inviti le persone con un link, un QR o il loro "
                    "username. La rubrica non viene mai richiesta né caricata."
                ),
            },
            {
                "title": "Come posso dividere una spesa?",
                "body": (
                    "In parti uguali, con importi esatti o percentuali. Nel "
                    "Cassiere puoi anche assegnare i singoli articoli alle "
                    "persone, come su uno scontrino."
                ),
            },
            {
                "title": "Posso registrare un pagamento parziale?",
                "body": (
                    "Sì. Il saldo scende dell'importo versato e il resto resta "
                    "in evidenza. Serve per chi salda a rate o in contanti."
                ),
            },
            {
                "title": "Due persone modificano il gruppo insieme: cosa succede?",
                "body": (
                    "Niente sovrascritture in silenzio. Se il gruppo è stato "
                    "cambiato mentre avevi il form aperto, vedrai le due "
                    "versioni fianco a fianco e scegli quale tenere: la tua "
                    "o quella dell'altro dispositivo."
                ),
            },
            {
                "title": "Cosa succede quando annullo una spesa?",
                "body": (
                    "Resta nello storico in grigio e barrata, ma non conta più "
                    "nei saldi. Subito dopo compare “Ripristina”: se hai "
                    "sbagliato, la spesa torna attiva e i saldi si ricalcolano. "
                    "Nessuno cancella la storia del gruppo."
                ),
            },
            {
                "title": "Ho dimenticato la password: come rientro?",
                "body": (
                    "Dall'account puoi generare 8 codici di recupero monouso. "
                    "Conservali offline: dalla pagina di accesso, “Password "
                    "dimenticata?” ti chiede email, un codice e la nuova "
                    "password. Senza codici non possiamo verificare che "
                    "l'account sia tuo, quindi non c'è un recupero via email."
                ),
            },
            {
                "title": "Funziona su iPhone?",
                "body": (
                    "Sì, dal browser. L'app nativa è per Android; il sito ha le "
                    "stesse funzioni principali e si adatta al telefono."
                ),
            },
            {
                "title": "Posso installare il sito sul telefono?",
                "body": (
                    "Sì, senza store. Su Android apri il menu di Chrome e scegli "
                    "\"Installa app\". Su iPhone apri il sito in Safari, tocca "
                    "Condividi e poi \"Aggiungi alla schermata Home\". Le pagine "
                    "già visitate restano leggibili offline; per saldi e "
                    "modifiche serve la connessione."
                ),
            },
            {
                "title": "Il link condiviso scade?",
                "body": (
                    "Sì, dopo 30 giorni. Puoi revocarlo prima o rigenerarlo dal "
                    "gruppo. Mostra solo saldi e bonifici, non le spese, le "
                    "note o le email."
                ),
            },
            {
                "title": "I dati del Cassiere vanno online?",
                "body": (
                    "No. I gruppi Cassiere restano sul dispositivo. Se cancelli "
                    "i dati dell'app o disinstalli, possono andare persi. Puoi "
                    "comunque condividere un riepilogo di sola lettura: i dati "
                    "viaggiano nel link, non vengono caricati su un server."
                ),
            },
            {
                "title": "Come condivido un riepilogo del Cassiere?",
                "body": (
                    "Dall'app, in \"Condividi riepilogo\", scegli \"Link web\". "
                    "Chi lo apre vede saldi e bonifici senza installare niente e "
                    "senza accedere. Il link contiene i dati dopo il simbolo #: "
                    "il server non li riceve. Se lo incolli in un messaggio "
                    "pubblico, però, chiunque lo apra può leggerlo: trattalo come "
                    "un documento, non come una password."
                ),
            },
            {
                "title": "Il link del Cassiere scade?",
                "body": (
                    "No: non c'è una data di scadenza perché non c'è un server "
                    "che lo custodisce. Chi riceve il link lo conserva finché non "
                    "lo cancella. Se vuoi revocarlo, smetti di condividerlo: i "
                    "dati restano solo nei messaggi già inviati."
                ),
            },
            {
                "title": "Posso esportare i conti?",
                "body": (
                    "Sì: CSV e PDF per ogni gruppo, più un archivio JSON "
                    "dell'account dalle impostazioni del profilo."
                ),
            },
            {
                "title": "Come elimino l'account?",
                "body": (
                    "Dalle impostazioni del profilo. Il profilo viene "
                    "anonimizzato: email, password e username spariscono, "
                    "mentre le spese restano nei gruppi per non rompere i saldi "
                    "degli altri."
                ),
            },
            {
                "title": "Come aggiorno l'app Android?",
                "body": (
                    "Dalla pagina delle release. Dalla 1.6.0 usiamo una nuova "
                    "firma: se arrivi dalla 1.5.0, disinstalla prima la "
                    "vecchia versione."
                ),
            },
        ],
        "closing": (
            "Una risposta chiara vale più di un'informativa lunga. Se qualcosa "
            "non torna, scrivilo nelle issue: aiuta anche gli altri."
        ),
        "cta": {
            "href": "/register",
            "label": "Prova b-lance gratis",
            "auth_href": "/",
            "auth_label": "Torna ai tuoi gruppi",
        },
        "secondary": {"href": "/come-funziona", "label": "Scopri come funziona"},
        "aside_note": "Non trovi la risposta?",
        "aside_link": {
            "href": "https://github.com/mirkosio/b-lance/issues",
            "label": "Apri una issue su GitHub",
        },
    },
    "privacy": {
        "eyebrow": "I tuoi dati, con chiarezza",
        "title": "Privacy",
        "intro": (
            "Usiamo solo i dati che servono a far funzionare gruppi, spese e "
            "pagamenti. Niente rubrica, niente pubblicità, niente vendita di "
            "dati."
        ),
        "facts": ["Niente pubblicità", "Niente rubrica", "Dati minimi"],
        "layout": "prose",
        "sections": [
            {
                "title": "Cosa raccogliamo",
                "body": (
                    "Per l'account: nome, email, password (salvata come hash), "
                    "colore e, se vuoi, username. Per i gruppi: spese, "
                    "pagamenti, membri e note che inserisci."
                ),
            },
            {
                "title": "Cosa non facciamo",
                "body": (
                    "Non leggiamo la rubrica, non chiediamo il numero di "
                    "telefono, non usiamo i tuoi dati per pubblicità o "
                    "profilazione e non li vendiamo."
                ),
                "list": [
                    "Nessun accesso ai contatti del telefono.",
                    "Nessun cookie pubblicitario o pixel di tracciamento.",
                    "Nessuna condivisione dei dati con inserzionisti.",
                ],
            },
            {
                "title": "Link condivisi",
                "body": (
                    "Un link pubblico mostra solo saldi e bonifici, non spese, "
                    "note o email. Scade dopo 30 giorni e può essere revocato o "
                    "rigenerato in qualsiasi momento."
                ),
            },
            {
                "title": "Link del Cassiere",
                "body": (
                    "Il riepilogo di un gruppo solo-casella si apre come pagina "
                    "di sola lettura: i dati stanno dopo il simbolo # del link, "
                    "quindi il server non li riceve e non li conserva. Non c'è "
                    "scadenza né revoca da remoto: se il link circola, chi lo ha "
                    "ricevuto lo può rileggere."
                ),
            },
            {
                "title": "Modalità Cassiere",
                "body": (
                    "I gruppi Cassiere sono salvati sul dispositivo e non "
                    "vengono caricati sui server. Se cancelli i dati dell'app o "
                    "disinstalli, possono andare persi: per questo il riepilogo "
                    "si può esportare come immagine o PDF."
                ),
            },
            {
                "title": "Conservazione e cancellazione",
                "body": (
                    "I dati restano finché l'account è attivo. Se elimini "
                    "l'account, email, password e username vengono rimossi e il "
                    "profilo diventa \"Ex-membro\"; le spese restano nei gruppi "
                    "per non alterare i saldi degli altri."
                ),
            },
            {
                "title": "Cookie e preferenze",
                "body": (
                    "Usiamo un cookie di sessione per l'accesso e la memoria "
                    "locale per tema e stato della sidebar. Non usiamo cookie "
                    "pubblicitari."
                ),
            },
            {
                "title": "I tuoi diritti",
                "body": (
                    "Puoi esportare i dati dell'account in JSON, correggere nome "
                    "e username, cambiare password o eliminare l'account dalle "
                    "impostazioni. Per altre richieste, apri una issue su "
                    "GitHub."
                ),
            },
        ],
        "closing": (
            "Se qualcosa non è chiaro, chiedi: una risposta comprensibile vale "
            "più di un'informativa lunga."
        ),
        "cta": {
            "href": "/register",
            "label": "Crea un account",
            "auth_href": "/account",
            "auth_label": "Gestisci il tuo account",
        },
        "secondary": {"href": "/faq", "label": "Leggi le domande frequenti"},
    },
    "come-manteniamo": {
        "eyebrow": "Fiducia",
        "title": "Come si mantiene b-lance",
        "intro": (
            "b-lance è gratis e senza pubblicità. Questa pagina dice chi paga "
            "i costi oggi, quanto costano e cosa succede se crescono."
        ),
        "facts": ["Gratis", "Open source", "Costi dichiarati"],
        "layout": "prose",
        "sections": [
            {
                "title": "Chi paga, oggi",
                "body": (
                    "b-lance lo mantiene una sola persona, che paga di tasca "
                    "propria l'hosting del sito e l'app. Nessuna società, "
                    "nessun investitore."
                ),
            },
            {
                "title": "Cosa costa",
                "body": (
                    "Due cose: un server per il sito e la banca dati, e la "
                    "distribuzione dell'app, che è gratuita via GitHub. Il "
                    "codice sorgente è pubblico su GitHub: chi vuole può "
                    "verificare da solo cosa gira sui server."
                ),
                "list": [
                    "Il codice di sito e app è aperto: github.com/mirkosio/b-lance.",
                    "Le release dell'app sono firmate e con checksum pubblico.",
                    "Le decisioni di prodotto sono documentate nel repository.",
                ],
            },
            {
                "title": "Quello che non c'è",
                "body": (
                    "Il servizio non si finanzia vendendo dati o attenzione. "
                    "Niente inserzionisti, niente piani a pagamento, niente "
                    "recensioni o numeri d'uso trascinati dalla campagna."
                ),
            },
            {
                "title": "Se i costi cresceranno",
                "body": (
                    "Oggi i costi sono piccoli e li copre il creatore. Se un "
                    "giorno crescessero, la scelta sarà pubblicata prima su "
                    "questa pagina e su GitHub, con numeri veri: le donazioni, "
                    "se verranno, avranno un registro pubblico. In ogni caso "
                    "esportare i dati del tuo account resterà gratis e "
                    "possibile in qualsiasi momento."
                ),
            },
            {
                "title": "Cosa puoi controllare tu",
                "body": (
                    "Dall'account puoi esportare tutti i dati in JSON, "
                    "correggere il profilo, cambiare password o eliminare "
                    "l'account. I gruppi in cui sei membro restano ai membri, "
                    "non a b-lance."
                ),
            },
        ],
        "closing": (
            "Domande sui costi o sul modello? Apri una issue su GitHub: "
            "rispondiamo in pubblico."
        ),
        "cta": {
            "href": "https://github.com/mirkosio/b-lance",
            "label": "Vedi il codice su GitHub",
        },
        "secondary": {"href": "/privacy", "label": "Come trattiamo i dati"},
    },
    "i-tuoi-dati": {
        "eyebrow": "Trasparenza",
        "title": "I tuoi dati",
        "intro": (
            "Qui trovi, in parole semplici, cosa b-lance salva su di te e "
            "cosa puoi fare con questi dati. Niente promesse che non "
            "possiamo mantenere."
        ),
        "facts": ["Export in JSON", "Account cancellabile", "Nessuna vendita"],
        "layout": "prose",
        "sections": [
            {
                "title": "Cosa salviamo",
                "body": (
                    "Il tuo nome, l'email, la password in forma hashed, il "
                    "colore scelto e l'eventuale nome utente. Poi i gruppi a "
                    "cui partecipi, le spese, i pagamenti e le quote di "
                    "ciascuno. Salvare le quote è il modo in cui teniamo i "
                    "conti giusti, non un profilo per la pubblicità."
                ),
            },
            {
                "title": "Cosa non salviamo",
                "body": (
                    "Non vendiamo dati, non li usiamo per profilarti e non "
                    "mostriamo pubblicità. I riepiloghi che condividi dal "
                    "Cassiere viaggiano nel frammento del link, dopo il #, "
                    "quindi non arrivano al server."
                ),
            },
            {
                "title": "Scaricare tutto",
                "body": (
                    "Dall'account puoi scaricare in qualsiasi momento un "
                    "archivio JSON con profilo, gruppi, spese e pagamenti "
                    "collegati al tuo account. L'export è gratuito e non "
                    "c'è bisogno di chiedere permesso a nessuno."
                ),
                "cta": {"href": "/account", "label": "Vai al tuo account"},
            },
            {
                "title": "Correggere o cancellare",
                "body": (
                    "Sempre dall'account puoi cambiare nome, email, nome "
                    "utente e password. Puoi anche eliminare l'account: "
                    "l'operazione richiede una conferma e rimuove il tuo "
                    "profilo e le tue sessioni. Le spese restano nei gruppi "
                    "condivisi perché gli altri membri devono ancora poter "
                    "vedere e saldare i conti: non sono un tuo dato privato."
                ),
            },
            {
                "title": "Codici di recupero e sessioni",
                "body": (
                    "I codici di recupero sono salvati come hash e mostrati "
                    "una sola volta. Cambiare password revoca tutte le "
                    "sessioni aperte. Le pagine con dati del tuo account "
                    "non vengono messe nella cache del browser."
                ),
            },
        ],
        "closing": (
            "Per le domande sui dati c'è anche la pagina Privacy, scritta "
            "per essere letta senza conoscenze tecniche."
        ),
        "cta": {
            "href": "/account",
            "label": "Vai al tuo account",
            "auth_href": "/account",
            "auth_label": "Vai al tuo account",
        },
        "secondary": {"href": "/privacy", "label": "Leggi la Privacy"},
    },
    "chi-siamo": {
        "eyebrow": "Il progetto",
        "title": "Chi siamo",
        "intro": (
            "b-lance è nato per risolvere un fastidio concreto: finire una "
            "gita e non sapere chi deve cosa a chi. Dietro c'è una persona, "
            "non un'azienda."
        ),
        "facts": ["Una persona", "Codice aperto", "Nessun investitore"],
        "layout": "prose",
        "sections": [
            {
                "title": "Chi lo fa",
                "body": (
                    "Il progetto è mantenuto da una sola persona, che lo "
                    "sviluppa e paga l'hosting di tasca propria. Non c'è un "
                    "team, non ci sono investitori e non c'è una società "
                    "dietro. Il codice è pubblico: chi vuole può leggerlo "
                    "e controllare cosa fa."
                ),
            },
            {
                "title": "Perché esiste",
                "body": (
                    "Perché i fogli di calcolo si sbagliano, le quote scritte "
                    "a mano non tornano e 'poi vediamo' non è un modo per "
                    "chiudere un viaggio in amicizia. b-lance calcola le "
                    "quote al centesimo, tiene lo storico e suggerisce il "
                    "minor numero di bonifici."
                ),
            },
            {
                "title": "Cosa non è",
                "body": (
                    "Non è una banca, non gestisce pagamenti e non vende "
                    "dati. Non mostra recensioni o numeri d'uso inventati: "
                    "le uniche statistiche sono quelle che puoi leggere "
                    "nella pagina apposita, raccolte solo con il tuo consenso."
                ),
            },
            {
                "title": "Come parlarci",
                "body": (
                    "Apri una issue nel repository GitHub per segnalare un "
                    "problema o proporre una funzione. Le risposte e le "
                    "decisioni restano pubbliche: anche questo è un modo "
                    "per fidarsi."
                ),
            },
        ],
        "closing": (
            "Se vuoi capire quanto costa mantenere il progetto o quali dati "
            "salviamo, le pagine dedicate sono a un clic."
        ),
        "cta": {
            "href": "https://github.com/mirkosio/b-lance",
            "label": "Vedi il codice su GitHub",
        },
        "secondary": {"href": "/come-manteniamo", "label": "Come si mantiene"},
    },
    "guida-vacanza": {
        "eyebrow": "Guida pratica",
        "title": "Dividere le spese di una vacanza",
        "intro": (
            "Una guida in cinque passi, pensata per chi deve organizzare "
            "un viaggio con amici e vuole tornare a casa con i conti chiusi."
        ),
        "facts": ["5 passi", "Nessun account per provare", "Saldi sempre visibili"],
        "layout": "prose",
        "sections": [
            {
                "title": "1. Prova prima con la demo",
                "body": (
                    "La demo ti fa aggiungere una spesa e mostra subito saldi "
                    "e bonifici. I dati restano nella pagina e non vengono "
                    "inviati: serve solo a capire se il metodo ti torna."
                ),
                "cta": {"href": "/demo", "label": "Apri la demo"},
            },
            {
                "title": "2. Crea il gruppo e invita gli altri",
                "body": (
                    "Dai un nome al gruppo e scegli la valuta usata per i "
                    "saldi. Condividi il codice o il link d'invito: chi entra "
                    "non deve installare nulla per vedere il gruppo dal browser."
                ),
            },
            {
                "title": "3. Registra le spese mentre succedono",
                "body": (
                    "Per ogni spesa scrivi importo, chi ha pagato e chi "
                    "partecipa. Puoi dividere in parti uguali, inserire "
                    "importi esatti o percentuali. Le quote devono sempre "
                    "sommare al totale: se non torna, il form te lo dice "
                    "e ti tiene i campi compilati."
                ),
            },
            {
                "title": "4. Segna i pagamenti parziali",
                "body": (
                    "Se un amico ti restituisce 20 € su un debito più grande, "
                    "registra 20 €: lo storico resta e il saldo si aggiorna. "
                    "Non serve aspettare di saldare tutto in una volta."
                ),
            },
            {
                "title": "5. Chiudi con i bonifici suggeriti",
                "body": (
                    "Il gruppo mostra chi deve dare cosa a chi con il minor "
                    "numero di bonifici. Se hai sbagliato, puoi annullare "
                    "spese e pagamenti: restano nello storico barrati e i "
                    "saldi tornano indietro."
                ),
            },
        ],
        "closing": (
            "Per i casi diversi dalla divisione equa — per esempio una "
            "spesa pagata da due persone — leggi anche le domande frequenti."
        ),
        "cta": {"href": "/register", "label": "Crea il tuo gruppo"},
        "secondary": {"href": "/faq", "label": "Domande frequenti"},
    },
}


def _info_topic(request: Request, slug: str, user: User | None):
    return templates.TemplateResponse(
        request,
        "info_topic.html",
        {
            "request": request,
            "user": user,
            "info": _INFO_PAGES[slug],
            "app_version": APP_VERSION,
        },
    )


@app.get("/come-funziona")
def how_it_works_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "come-funziona", user)


@app.get("/android")
def android_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "android", user)


@app.get("/faq")
def faq_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "faq", user)


@app.get("/privacy")
def privacy_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "privacy", user)


@app.get("/come-manteniamo")
def sustain_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "come-manteniamo", user)


@app.get("/i-tuoi-dati")
def your_data_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "i-tuoi-dati", user)


@app.get("/chi-siamo")
def who_we_are_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "chi-siamo", user)


@app.get("/guida-vacanza")
def vacation_guide_page(request: Request, user: User | None = Depends(current_user)):
    return _info_topic(request, "guida-vacanza", user)


@app.get("/cashier-link")
def cashier_link_page(
    request: Request, user: User | None = Depends(current_user)
):
    """Pagina read-only di un riepilogo del Cassiere.

    I dati arrivano DOPO il cancelletto (`#c=...`), quindi il browser non li
    invia al server: qui non c'è nessun dato da leggere, solo il guscio della
    pagina. La logica di saldi gira nel browser.
    """
    return templates.TemplateResponse(
        request,
        "cashier_link.html",
        {"request": request, "user": user},
    )


@app.get("/demo")
def demo_page(request: Request, user: User | None = Depends(current_user)):
    """Demo client-side: nessun dato viene salvato sul server."""
    return templates.TemplateResponse(
        request, "demo.html", {"request": request, "user": user}
    )


# ---------------------------------------------------------------- account
def _wallets_for(db: Session, user_ids: list[int]) -> dict[int, dict[str, str]]:
    if not user_ids:
        return {}
    rows = db.scalars(
        select(UserWallet).where(UserWallet.user_id.in_(user_ids))
    ).all()
    out: dict[int, dict[str, str]] = {}
    for row in rows:
        out.setdefault(row.user_id, {})[row.provider] = row.handle
    return out


def _account_context(
    request: Request,
    user: User,
    db: Session,
    ok: bool = False,
    err: str = "",
    recovery_codes: list[str] | None = None,
) -> dict:
    """Dati comuni alla pagina account, incluso lo stato dei codici di recupero."""
    remaining = len(
        db.scalars(
            select(RecoveryCode.id).where(
                RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)
            )
        ).all()
    )
    return {
        "request": request,
        "user": user,
        "ok": ok,
        "err": err,
        "recovery_codes": recovery_codes,
        "recovery_remaining": remaining,
        "wallets": _wallets_for(db, [user.id]).get(user.id, {}),
        "wallet_providers": WALLET_PROVIDERS,
        "avatar": db.get(UserAvatar, user.id),
        "preset_count": 16,
        "avatar_max_kb": MAX_PHOTO_BYTES // 1024,
    }


@app.get("/avatar/{user_id}")
def avatar_image(
    user_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Foto profilo: solo immagini caricate dall'utente, nessun file pubblico."""
    row = db.get(UserAvatar, user_id)
    if row is None or row.kind != "photo" or not row.data:
        raise HTTPException(404, detail="Foto non trovata")
    return Response(
        content=row.data,
        media_type=row.mime or "image/jpeg",
        headers={"Cache-Control": "private, no-cache"},
    )


@app.post("/account/avatar")
async def account_avatar(
    request: Request,
    kind: str = Form(...),
    preset: int = Form(0),
    background: str = Form(DEFAULT_BG),
    photo: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Salva foto, uno dei 16 disegni o la sola iniziale con colore scelto."""
    try:
        bg = clean_avatar_color(background)
        if kind not in ("photo", "preset", "initial"):
            raise ValueError("Tipo di avatar non valido")
        if kind == "preset" and not (0 <= preset < 16):
            raise ValueError("Disegno non valido")
        if kind == "photo":
            data, mime = decode_photo(photo)
        else:
            data, mime = None, None
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "account.html",
            _account_context(request, user, db, err=str(exc)),
            status_code=400,
        )

    row = db.get(UserAvatar, user.id)
    if row is None:
        row = UserAvatar(user_id=user.id, kind=kind)
        db.add(row)
    row.kind = kind
    row.background = bg
    row.preset = preset if kind == "preset" else None
    row.updated_at = utcnow()
    if kind == "photo":
        row.data, row.mime = data, mime
    else:
        row.data, row.mime = None, None
    db.commit()
    return RedirectResponse("/account?ok=1", status_code=303)


@app.post("/account/wallets")
def account_wallets(
    request: Request,
    provider: str = Form(...),
    handle: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Salva o rimuove un wallet. Nessun pagamento viene gestito qui."""
    try:
        clean = clean_wallet(provider, handle)
        code = provider.strip().lower()
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))
    existing = db.scalar(
        select(UserWallet).where(
            UserWallet.user_id == user.id,
            UserWallet.provider == code,
        )
    )
    if not clean:
        if existing is not None:
            db.delete(existing)
            db.commit()
        return RedirectResponse("/account?ok=1", status_code=303)
    if existing is None:
        db.add(
            UserWallet(
                user_id=user.id,
                provider=code,
                handle=clean,
            )
        )
    else:
        existing.handle = clean
    db.commit()
    return RedirectResponse("/account?ok=1", status_code=303)


@app.get("/account")
def account_page(
    request: Request,
    ok: str = Query(""),
    err: str = Query(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    return templates.TemplateResponse(
        request,
        "account.html",
        _account_context(request, user, db, ok=bool(ok), err=err),
    )


@app.post("/account/recovery")
def account_recovery_generate(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Genera 8 codici monouso e li mostra una sola volta.

    I codici precedenti vengono invalidati: chi ne ha ancora uno vecchio non
    può rientrare. È una scelta esplicita, confermata nel form.
    """
    db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    codes = generate_recovery_codes()
    for code in codes:
        db.add(RecoveryCode(user_id=user.id, code_hash=hash_recovery_code(code)))
    db.commit()
    return templates.TemplateResponse(
        request,
        "account.html",
        _account_context(request, user, db, ok=True, recovery_codes=codes),
    )


@app.get("/account/export")
def account_export(
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Esporta i dati dell’account e le attività che lo riguardano."""
    memberships = db.scalars(
        select(GroupMember)
        .options(selectinload(GroupMember.group))
        .where(GroupMember.user_id == user.id)
    ).all()
    group_ids = [membership.group_id for membership in memberships]
    group_names = {m.group_id: m.group.name for m in memberships}

    expense_query = select(Expense).options(selectinload(Expense.shares)).where(
        or_(Expense.created_by == user.id, Expense.paid_by == user.id)
    )
    if group_ids:
        expense_query = select(Expense).options(selectinload(Expense.shares)).where(
            or_(
                Expense.created_by == user.id,
                Expense.paid_by == user.id,
                Expense.group_id.in_(group_ids),
            )
        )
    expenses = db.scalars(expense_query.order_by(Expense.created_at)).all()
    payment_query = select(Payment).where(
        or_(
            Payment.created_by == user.id,
            Payment.from_user == user.id,
            Payment.to_user == user.id,
        )
    )
    if group_ids:
        payment_query = select(Payment).where(
            or_(
                Payment.created_by == user.id,
                Payment.from_user == user.id,
                Payment.to_user == user.id,
                Payment.group_id.in_(group_ids),
            )
        )
    payments = db.scalars(payment_query.order_by(Payment.created_at)).all()
    recurring = (
        db.scalars(
            select(RecurringExpense)
            .where(RecurringExpense.group_id.in_(group_ids))
            .order_by(RecurringExpense.created_at)
        ).all()
        if group_ids
        else []
    )

    def iso(value):
        return value.isoformat() if value else None

    payload = {
        "exported_at": date.today().isoformat(),
        "account": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "handle": user.handle,
            "color": user.color,
            "created_at": iso(user.created_at),
        },
        "memberships": [
            {
                "group_id": m.group_id,
                "group_name": m.group.name,
                "role": m.role,
                "permissions": m.perms,
                "joined_at": iso(m.joined_at),
            }
            for m in memberships
        ],
        "expenses": [
            {
                "id": e.id,
                "group_id": e.group_id,
                "group_name": group_names.get(e.group_id),
                "description": e.description,
                "category": e.category,
                "amount_minor": e.amount_minor,
                "currency": e.currency,
                "base_amount_minor": e.base_amount_minor,
                "base_currency": e.base_currency,
                "fx_rate": e.fx_rate,
                "paid_by": e.paid_by,
                "created_by": e.created_by,
                "created_at": iso(e.created_at),
                "updated_at": iso(e.updated_at),
                "voided_at": iso(e.voided_at),
                "shares": [
                    {"user_id": share.user_id, "amount_minor": share.amount_minor}
                    for share in e.shares
                ],
            }
            for e in expenses
        ],
        "payments": [
            {
                "id": payment.id,
                "group_id": payment.group_id,
                "group_name": group_names.get(payment.group_id),
                "from_user": payment.from_user,
                "to_user": payment.to_user,
                "amount_minor": payment.amount_minor,
                "currency": payment.currency,
                "note": payment.note,
                "created_at": iso(payment.created_at),
                "voided_at": iso(payment.voided_at),
            }
            for payment in payments
        ],
        "recurring_expenses": [
            {
                "id": rule.id,
                "group_id": rule.group_id,
                "group_name": group_names.get(rule.group_id),
                "description": rule.description,
                "category": rule.category,
                "amount_minor": rule.amount_minor,
                "currency": rule.currency,
                "base_amount_minor": rule.base_amount_minor,
                "base_currency": rule.base_currency,
                "fx_rate": rule.fx_rate,
                "split_method": rule.split_method,
                "paid_by": rule.paid_by,
                "members": json.loads(rule.members_json or "[]"),
                "values": json.loads(rule.values_json or "{}"),
                "shares": json.loads(rule.shares_json or "{}"),
                "frequency": rule.frequency,
                "interval": rule.interval,
                "next_run": iso(rule.next_run),
                "last_run_at": iso(rule.last_run_at),
                "active": rule.active,
                "created_at": iso(rule.created_at),
            }
            for rule in recurring
        ],
    }
    filename = f"b-lance-export-{date.today():%Y%m%d}.json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/account")
def account_update(
    request: Request,
    name: str = Form(...),
    color: str = Form(...),
    handle: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    import re

    clean_name = name.strip()
    clean_handle = handle.strip().lower().lstrip("@") or None
    clean_color = color.strip().upper()
    error = None
    if not 1 <= len(clean_name) <= 60:
        error = "Il nome deve avere da 1 a 60 caratteri."
    elif clean_handle and not re.fullmatch(r"[a-z0-9_]{3,20}", clean_handle):
        error = "Username: 3-20 caratteri, lettere minuscole, numeri o _."
    elif not re.fullmatch(r"#[0-9A-F]{6}([0-9A-F]{2})?", clean_color):
        error = "Colore non valido (es. #5F8D6E)."
    elif clean_handle and db.scalar(
        select(User).where(User.handle == clean_handle, User.id != user.id)
    ):
        error = f"@{clean_handle} è già in uso."
    if error:
        return templates.TemplateResponse(
            request,
            "account.html",
            {"request": request, "user": user, "error": error},
            status_code=400,
        )
    user.name = clean_name
    user.color = clean_color
    user.handle = clean_handle
    db.commit()
    return RedirectResponse("/account?ok=1", status_code=303)


@app.post("/account/password")
def account_password(
    request: Request,
    current: str = Form(...),
    new: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not verify_password(current, user.password_hash):
        return RedirectResponse(
            "/account?err=Password+attuale+errata", status_code=303
        )
    if len(new) < 6:
        return RedirectResponse(
            "/account?err=La+nuova+password+deve+avere+almeno+6+caratteri",
            status_code=303,
        )
    user.password_hash = hash_password(new)
    user.session_version += 1
    db.commit()
    resp = RedirectResponse("/account?ok=1", status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        create_session_token(user.id, user.session_version),
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return resp


@app.post("/account/delete")
def account_delete(
    user: User = Depends(require_user), db: Session = Depends(get_db)
):
    anonymize_user(db, user)
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ---------------------------------------------------------------- gruppi
@app.get("/groups/new")
def new_group_form(request: Request, user: User = Depends(require_user)):
    return templates.TemplateResponse(
        request,
        "group_new.html",
        {"request": request, "user": user, "currencies": sorted_currencies()},
    )


@app.post("/groups/new")
def create_group(
    request: Request,
    name: str = Form(...),
    kind: str = Form("other"),
    base_currency: str = Form("EUR"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    code = (base_currency or "EUR").strip().upper()
    if not is_valid_currency(code):
        raise HTTPException(status_code=400, detail=f"Valuta non valida: {code}")
    group = Group(
        name=name.strip(),
        kind=kind.strip() or "other",
        base_currency=code,
        invite_code=_make_invite_code(),
        created_by=user.id,
    )
    db.add(group)
    db.flush()
    db.add(GroupMember(group_id=group.id, user_id=user.id, role="owner"))
    db.commit()
    record_event(db, request, "group_create")
    return RedirectResponse(f"/groups/{group.id}?welcome=1", status_code=303)


def _parse_day(value: str) -> date | None:
    """Data ISO da query string; valori non validi diventano 'nessun filtro'."""
    try:
        return date.fromisoformat(value.strip()) if value.strip() else None
    except ValueError:
        return None


def _empty_draft() -> dict:
    """Dipendenza interna: nessuna bozza, tranne quando la passa il form."""
    return {}


def _empty_form_error() -> str:
    """Dipendenza interna: nessun messaggio di errore accanto al form."""
    return ""


@app.get("/groups/{group_id}/import")
def import_form(
    request: Request,
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group, _ = _require_perm(db, group_id, user, "expense_manage")
    return templates.TemplateResponse(
        request,
        "import_csv.html",
        {"request": request, "user": user, "group": group, "step": "upload"},
    )


@app.post("/groups/{group_id}/import")
async def import_preview(
    request: Request,
    group_id: int,
    file: UploadFile = File(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group, _ = _require_perm(db, group_id, user, "expense_manage")
    raw = await file.read()
    try:
        headers, rows = parse_csv(raw)
    except (ImportError_, UnicodeDecodeError) as exc:
        return templates.TemplateResponse(
            request,
            "import_csv.html",
            {
                "request": request, "user": user, "group": group,
                "step": "upload", "error": str(exc),
            },
        )
    return templates.TemplateResponse(
        request,
        "import_csv.html",
        {
            "request": request,
            "user": user,
            "group": group,
            "step": "preview",
            "headers": headers,
            "rows": rows[:8],
            "total_rows": len(rows),
            "mapping": guess_columns(headers),
            "payload": base64.b64encode(raw).decode("ascii"),
        },
    )


@app.post("/groups/{group_id}/import/confirm")
async def import_confirm(
    request: Request,
    group_id: int,
    payload: str = Form(...),
    col_data: str = Form(""),
    col_descrizione: str = Form(""),
    col_importo: str = Form(""),
    col_pagatore: str = Form(""),
    col_categoria: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group, _ = _require_perm(db, group_id, user, "expense_manage")
    try:
        raw = base64.b64decode(payload, validate=True)
        headers, rows = parse_csv(raw)
    except (binascii.Error, ValueError, ImportError_, UnicodeDecodeError) as exc:
        raise HTTPException(400, detail=f"File non valido: {exc}")
    mapping = {
        "data": col_data,
        "descrizione": col_descrizione,
        "importo": col_importo,
        "pagatore": col_pagatore,
        "categoria": col_categoria,
    }
    mapping = {key: value for key, value in mapping.items() if value in headers}
    view = compute_balances(db, group)
    names = {
        m.name.strip().lower(): m.user_id
        for m in view.members if m.active
    }
    prepared, errors = validate_rows(rows, mapping, names, user.id)
    if errors or not prepared:
        return templates.TemplateResponse(
            request,
            "import_csv.html",
            {
                "request": request,
                "user": user,
                "group": group,
                "step": "preview",
                "headers": headers,
                "rows": rows[:8],
                "total_rows": len(rows),
                "mapping": mapping,
                "payload": payload,
                "errors": errors or ["Nessuna riga valida da importare."],
            },
            status_code=400,
        )

    member_ids = sorted(m.user_id for m in view.members if m.active)
    for item in prepared:
        shares = compute_shares(item["amount_minor"], SplitMethod.EVEN, member_ids)
        expense = Expense(
            group_id=group.id,
            description=item["description"],
            category=item["category"],
            amount_minor=item["amount_minor"],
            currency=group.base_currency,
            base_amount_minor=item["amount_minor"],
            base_currency=group.base_currency,
            fx_rate="1.0",
            split_method=SplitMethod.EVEN.value,
            paid_by=item["payer_id"],
            created_by=user.id,
        )
        db.add(expense)
        db.flush()
        for uid, amount in shares.items():
            db.add(Share(expense_id=expense.id, user_id=uid, amount_minor=amount))
    db.commit()
    return RedirectResponse(
        f"/groups/{group.id}?ok=Importate+{len(prepared)}+spese", status_code=303
    )


@app.get("/groups/{group_id}/stats")
def group_stats_page(
    request: Request,
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Statistiche del gruppo: numeri veri dallo storico, niente grafici vuoti."""
    group = _get_group_for_user(db, group_id, user)
    expenses = db.scalars(
        select(Expense)
        .options(selectinload(Expense.shares))
        .where(Expense.group_id == group.id)
    ).all()
    view = compute_balances(db, group)
    stats = build_stats(
        expenses,
        {m.user_id: m.name for m in view.members},
    )
    current_month = utcnow().strftime("%Y-%m")
    budget = db.scalar(
        select(GroupBudget).where(
            GroupBudget.group_id == group.id,
            GroupBudget.month == current_month,
        )
    )
    return templates.TemplateResponse(
        request,
        "group_stats.html",
        {
            "request": request,
            "user": user,
            "group": group,
            "stats": stats,
            "budget": budget.limit_minor if budget else 0,
            "current_month": current_month,
            "month_spent": next(
                (m["amount_minor"] for m in stats["months"]
                 if m["key"] == current_month),
                0,
            ),
        },
    )


@app.post("/groups/{group_id}/budget")
def set_budget(
    group_id: int,
    month: str = Form(...),
    amount: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Limite mensile facoltativo: non blocca le spese, solo le mette a confronto."""
    group, _ = _require_perm(db, group_id, user, "group_edit")
    import re as _re

    if not _re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month.strip()):
        raise HTTPException(400, detail="Mese non valido")
    limit = parse_user_amount(
        amount.strip(), exponent=_currency_exponent(group.base_currency)
    )
    if limit < 0:
        raise HTTPException(400, detail="Il budget non può essere negativo")
    existing = db.scalar(
        select(GroupBudget).where(
            GroupBudget.group_id == group.id, GroupBudget.month == month.strip()
        )
    )
    if limit == 0:
        if existing is not None:
            db.delete(existing)
            db.commit()
        return RedirectResponse(f"/groups/{group.id}/stats", status_code=303)
    if existing is None:
        db.add(
            GroupBudget(
                group_id=group.id, month=month.strip(), limit_minor=limit
            )
        )
    else:
        existing.limit_minor = limit
    db.commit()
    return RedirectResponse(f"/groups/{group.id}/stats", status_code=303)


@app.get("/groups/{group_id}")
def group_detail(
    request: Request,
    group_id: int,
    q: str = Query(""),
    welcome: str = Query(""),
    category: str = Query("", alias="categoria"),
    member_raw: str = Query("", alias="membro"),
    date_from: str = Query("", alias="da"),
    date_to: str = Query("", alias="a"),
    undo_expense: int | None = Query(None),
    undo_payment: int | None = Query(None),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
    # NOTA: parametri interni via Depends. Con la sola annotazione `dict`,
    # FastAPI li considererebbe un corpo JSON: su una GET consumerebbe lo
    # stream della richiesta e il retry per DB "addormentato" resterebbe
    # appeso. Così non finiscono nemmeno nell'URL pubblico.
    draft: dict = Depends(_empty_draft),
    form_error: str = Depends(_empty_form_error),
):
    group = _get_group_for_user(db, group_id, user)
    member = _member_row(db, group_id, user)
    materialize_due(db, group.id)
    view = compute_balances(db, group)

    expenses = db.scalars(
        select(Expense)
        .options(selectinload(Expense.shares))
        .where(Expense.group_id == group_id)
        .order_by(Expense.created_at.desc())
    ).all()
    needle = q.strip().lower()
    for e in expenses:
        e.payer_name = next(
            (m.name for m in view.members if m.user_id == e.paid_by), "?"
        )

    category_key = category.strip().lower()
    category_filter = category_key if category_key in CATEGORIES else ""
    try:
        member_id = int(member_raw) if member_raw.strip() else None
    except ValueError:
        member_id = None
    member_filter = (
        member_id if any(m.user_id == member_id for m in view.members) else None
    )
    day_from = _parse_day(date_from)
    day_to = _parse_day(date_to)
    if day_from and day_to and day_from > day_to:
        day_from, day_to = day_to, day_from

    def expense_matches(e: Expense) -> bool:
        if needle and not (
            needle in e.description.lower()
            or needle in e.payer_name.lower()
            or needle in category_label(e.category).lower()
            or needle in e.category.lower()
        ):
            return False
        if category_filter and e.category != category_filter:
            return False
        if member_filter and e.paid_by != member_filter and not any(
            s.user_id == member_filter for s in e.shares
        ):
            return False
        created = e.created_at.date() if e.created_at else None
        if day_from and (created is None or created < day_from):
            return False
        if day_to and (created is None or created > day_to):
            return False
        return True

    expenses = [e for e in expenses if expense_matches(e)]

    payments = db.scalars(
        select(Payment)
        .where(Payment.group_id == group_id)
        .order_by(Payment.created_at.desc())
    ).all()
    for p in payments:
        p.from_name = next((m.name for m in view.members if m.user_id == p.from_user), "?")
        p.to_name = next((m.name for m in view.members if m.user_id == p.to_user), "?")

    def payment_matches(p: Payment) -> bool:
        if needle and not (
            needle in (p.note or "").lower()
            or needle in p.from_name.lower()
            or needle in p.to_name.lower()
        ):
            return False
        if (
            member_filter
            and p.from_user != member_filter
            and p.to_user != member_filter
        ):
            return False
        created = p.created_at.date() if p.created_at else None
        if day_from and (created is None or created < day_from):
            return False
        if day_to and (created is None or created > day_to):
            return False
        return True

    payments = [p for p in payments if payment_matches(p)]
    filters_active = bool(
        needle or category_filter or member_filter or day_from or day_to
    )

    if expenses:
        record_event(db, request, "balance_view")

    return templates.TemplateResponse(
        request,
        "group_detail.html",
        {
            "request": request,
            "user": user,
            "group": group,
            "view": view,
            "expenses": expenses,
            "payments": payments,
            "query": q.strip(),
            "welcome": bool(welcome.strip()),
            "category_filter": category_filter,
            "member_filter": member_filter,
            "date_from": day_from.isoformat() if day_from else "",
            "date_to": day_to.isoformat() if day_to else "",
            "filters_active": filters_active,
            "undo_expense": undo_expense,
            "undo_payment": undo_payment,
            # Bozza dell'ultimo invio fallito: i campi compilati non si perdono.
            "draft": draft or {},
            "form_error": form_error,
            "split_methods": list(SplitMethod),
            "currencies": sorted_currencies(),
            # Permessi di CHI STA GUARDANDO la pagina (per mostrare/nascondere).
            "perms": effective_perms(member.role, member.perms),
            "perm_defs": PERMISSIONS,
            "is_owner": member.role == "owner",
            "share_token": group.share_token,
            "share_url": (
                str(request.base_url).rstrip("/") + f"/s/{group.share_token}"
                if group.share_token
                else ""
            ),
            "share_expires_at": share_expires_at(group.share_created_at),
            "share_expired": share_is_expired(group.share_created_at),
            "wallets": _wallets_for(
                db, [m.user_id for m in view.members]
            ),
            "avatars": {
                m.user_id: db.get(UserAvatar, m.user_id)
                for m in view.members
            },
            "friend_choices": [
                {
                    "id": fid,
                    "name": (db.get(User, fid).name if db.get(User, fid) else "?"),
                    "handle": (
                        db.get(User, fid).handle or ""
                        if db.get(User, fid) else ""
                    ),
                }
                for fid in friend_ids(db, user.id)
                if db.get(User, fid) is not None and db.get(User, fid).handle
            ],
        },
    )


@app.get("/groups/{group_id}/export.csv")
def export_group_csv(
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group = _get_group_for_user(db, group_id, user)
    return Response(
        content=group_csv(db, group),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="b-lance-gruppo-{group.id}.csv"'
        },
    )


@app.get("/groups/{group_id}/export.pdf")
def export_group_pdf(
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group = _get_group_for_user(db, group_id, user)
    return Response(
        content=group_pdf(db, group),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="b-lance-gruppo-{group.id}.pdf"'
        },
    )


@app.post("/groups/{group_id}/invite-handle")
def invite_by_handle(
    request: Request,
    group_id: int,
    handle: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group, _actor = _require_perm(db, group_id, user, "members_manage")
    import re

    clean = handle.strip().lower().lstrip("@")
    if not re.fullmatch(r"[a-z0-9_]{3,20}", clean):
        return _back_with_err(request, "Username non valido: 3-20 caratteri.")
    target = db.scalar(select(User).where(User.handle == clean))
    if target is None:
        return _back_with_err(request, f"Nessuno con @{clean}.")
    existing = db.scalar(
        select(GroupMember).where(
            GroupMember.group_id == group.id,
            GroupMember.user_id == target.id,
        )
    )
    if existing is not None:
        return _back_with_err(request, f"@{clean} è già nel gruppo.")
    db.add(GroupMember(group_id=group.id, user_id=target.id, role="member"))
    db.commit()
    return RedirectResponse(f"/groups/{group.id}?ok=Persona+aggiunta", status_code=303)


@app.post("/groups/{group_id}/invite")
def regenerate_invite(
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Rigenera il codice invito: serve il permesso di gestire i membri."""
    group, _ = _require_perm(db, group_id, user, "members_manage")
    group.invite_code = _make_invite_code()
    db.commit()
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


@app.post("/groups/{group_id}/share")
def share_group(
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Attiva il link read-only del riepilogo (solo membri)."""
    group = _get_group_for_user(db, group_id, user)
    if not group.share_token or share_is_expired(group.share_created_at):
        group.share_token = secrets.token_urlsafe(24)
        group.share_created_at = utcnow()
        db.commit()
    return RedirectResponse(
        f"/groups/{group.id}?ok=Riepilogo+condivisibile+attivo", status_code=303
    )


@app.post("/groups/{group_id}/share/revoke")
def revoke_group_share(
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Revoca il link pubblico: chi lo aveva salvato non vede più nulla."""
    group = _get_group_for_user(db, group_id, user)
    group.share_token = None
    group.share_created_at = None
    db.commit()
    return RedirectResponse(
        f"/groups/{group.id}?ok=Link+del+riepilogo+revocato", status_code=303
    )


@app.get("/join/{code}")
def join_by_code(
    code: str,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Unisciti a un gruppo via codice/link condiviso."""
    group = db.scalar(select(Group).where(Group.invite_code == code.strip().upper()))
    if group is None:
        raise HTTPException(status_code=404, detail="Codice non valido")
    existing = db.scalar(
        select(GroupMember).where(
            GroupMember.group_id == group.id, GroupMember.user_id == user.id
        )
    )
    if existing is None:
        db.add(GroupMember(group_id=group.id, user_id=user.id, role="member"))
        db.commit()
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


# ---------------------------------------------------------------- gestione gruppo
@app.get("/groups/{group_id}/edit")
def edit_group_form(
    request: Request,
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Form di modifica del gruppo (solo con permesso group_edit)."""
    group, member = _require_perm(db, group_id, user, "group_edit")
    # Il form porta con sé lo stato che l'utente sta vedendo: al salvataggio
    # si confronta con quello attuale, per non sovrascrivere in silenzio
    # una modifica fatta da un altro dispositivo nel frattempo.
    return templates.TemplateResponse(
        request,
        "group_edit.html",
        {
            "request": request,
            "user": user,
            "group": group,
            "currencies": sorted_currencies(),
            "locked": _has_history(db, group.id),
            "is_owner": member.role == "owner",
            "base": group.updated_at.isoformat() if group.updated_at else "",
            "last_editor": (
                db.scalar(select(User.name).where(User.id == group.updated_by))
                if group.updated_by
                else None
            ),
        },
    )


@app.post("/groups/{group_id}/edit")
def edit_group_save(
    request: Request,
    group_id: int,
    name: str = Form(...),
    kind: str = Form("other"),
    base_currency: str = Form("EUR"),
    base: str = Form(""),
    force: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Salva le modifiche al gruppo (solo con permesso group_edit).

    Se il gruppo è cambiato dopo che l'utente ha aperto il form (altro
    dispositivo o altra persona), nessun sovrascrivimento in silenzio: si
    mostra un conflitto con le due versioni e la scelta esplicita.
    """
    group, _ = _require_perm(db, group_id, user, "group_edit")

    clean = name.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Il nome non può essere vuoto")
    if len(clean) > 160:
        raise HTTPException(status_code=400, detail="Nome troppo lungo (max 160)")

    code = (base_currency or group.base_currency).strip().upper()
    if not is_valid_currency(code):
        raise HTTPException(status_code=400, detail=f"Valuta non valida: {code}")

    # Conflitto: lo stato del form non è più quello del server.
    stored = group.updated_at.isoformat() if group.updated_at else ""
    if not force and base != stored:
        changed = (
            clean != group.name
            or (kind.strip() or "other") != group.kind
            or code != group.base_currency
        )
        # Se l'utente non ha cambiato niente, non c'è una "sua versione":
        # non serve un conflitto, basta tornare al gruppo.
        if changed:
            editor_name = (
                db.scalar(select(User.name).where(User.id == group.updated_by))
                if group.updated_by
                else None
            )
            return templates.TemplateResponse(
                request,
                "group_edit_conflict.html",
                {
                    "request": request,
                    "user": user,
                    "group": group,
                    "editor_name": editor_name or "Qualcuno",
                    "my_name": clean,
                    "my_kind": (kind.strip() or "other"),
                    "my_currency": code,
                    "locked": _has_history(db, group.id),
                    "base": base,
                    "kind_labels": [
                        ("other", "Altro"),
                        ("trip", "Viaggio"),
                        ("home", "Casa / roommate"),
                        ("event", "Evento"),
                    ],
                },
                status_code=409,
            )

    if code != group.base_currency:
        # Cambiare valuta con lo storico dentro corromperebbe i saldi:
        # le spese e i pagamenti sono già nella vecchia valuta base.
        if _has_history(db, group.id):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Non puoi cambiare la valuta: ci sono già spese o "
                    "pagamenti nel gruppo."
                ),
            )
        group.base_currency = code

    group.name = clean
    group.kind = (kind.strip() or "other")[:32]
    # Marca la modifica: la prossima persona che salva con un form aperto
    # da prima vedrà il conflitto, invece di sovrascrivere senza saperlo.
    group.updated_at = utcnow()
    group.updated_by = user.id
    db.commit()
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


@app.post("/groups/{group_id}/delete")
def delete_group(
    group_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Elimina il gruppo: solo il creatore, con la cascata su tutto lo storico."""
    group = _get_group_for_user(db, group_id, user)
    member = _member_row(db, group_id, user)
    if member.role != "owner":
        raise HTTPException(
            status_code=403, detail="Solo il creatore del gruppo può eliminarlo"
        )
    db.query(RecurringExpense).filter(
        RecurringExpense.group_id == group.id
    ).delete(synchronize_session=False)
    db.delete(group)  # cascata ORM: membri, quote, spese, pagamenti
    db.commit()
    return RedirectResponse("/", status_code=303)


# ---------------------------------------------------------------- membri e permessi
def _get_target_member(
    db: Session, group: Group, target_user_id: int
) -> GroupMember:
    target = db.scalar(
        select(GroupMember).where(
            GroupMember.group_id == group.id,
            GroupMember.user_id == target_user_id,
        )
    )
    if target is None:
        raise HTTPException(status_code=404, detail="Membro non trovato")
    return target


@app.post("/groups/{group_id}/members/{target_user_id}")
async def update_member(
    group_id: int,
    target_user_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Cambia ruolo e permessi di un membro (serve members_manage)."""
    group, actor = _require_perm(db, group_id, user, "members_manage")
    target = _get_target_member(db, group, target_user_id)

    if target.id == actor.id:
        raise HTTPException(status_code=400, detail="Non puoi modificare te stesso")
    if target.role == "owner":
        raise HTTPException(
            status_code=400, detail="Il creatore del gruppo non si tocca"
        )

    form = await request.form()
    role = str(form.get("role", "member")).strip()
    if role not in EDITABLE_ROLES:
        raise HTTPException(status_code=400, detail="Ruolo non valido")

    grantable = effective_perms(actor.role, actor.perms)
    if role == "admin" and grantable != ALL_PERMS:
        # Regola: non puoi creare un admin più potente di te.
        raise HTTPException(
            status_code=403,
            detail="Solo il creatore o un admin può promuovere un admin",
        )

    target.role = role
    # Taglia i permessi a quelli che ha chi li concede.
    target.perms = clamped_perms(actor.role, actor.perms, form.getlist("perm"))
    db.commit()
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


@app.post("/groups/{group_id}/members/{target_user_id}/remove")
def remove_member(
    group_id: int,
    target_user_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Toglie un membro dal gruppo (serve members_manage)."""
    group, actor = _require_perm(db, group_id, user, "members_manage")
    target = _get_target_member(db, group, target_user_id)

    if target.role == "owner":
        raise HTTPException(
            status_code=400, detail="Il creatore del gruppo non si tocca"
        )
    if target.id == actor.id:
        raise HTTPException(status_code=400, detail="Non puoi rimuovere te stesso")

    # Un saldo aperto non sparisce con la rimozione: i soldi resterebbero
    # sospesi e il gruppo non tornerebbe più in pari (prima: 500 totale).
    view = compute_balances(db, group)
    target_net = next(
        (m.net_minor for m in view.members if m.user_id == target_user_id), 0
    )
    if target_net != 0:
        from .core.money import format_amount

        name = target.user.name
        amount = format_amount(abs(target_net), group.base_currency)
        if target_net > 0:
            detail = f"{name} è ancora in credito di {amount}: salda prima di toglierlo dal gruppo"
        else:
            detail = f"{name} deve ancora {amount}: salda prima di toglierlo dal gruppo"
        raise HTTPException(status_code=400, detail=detail)

    deactivate_rules_for_user(db, group.id, target_user_id)
    db.delete(target)
    db.commit()
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


@app.post("/groups/{group_id}/payments/{payment_id}/delete")
def delete_payment(
    group_id: int,
    payment_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Annulla un pagamento: solo se sei coinvolto o hai payment_manage.

    Non si cancella: resta nello storico barrato e non entra nei saldi.
    """
    group = _get_group_for_user(db, group_id, user)
    payment = db.get(Payment, payment_id)
    if payment is None or payment.group_id != group.id:
        raise HTTPException(status_code=404)
    member = _member_row(db, group_id, user)
    involved = payment.from_user == user.id or payment.to_user == user.id
    if not involved and not can(member.role, member.perms, "payment_manage"):
        raise HTTPException(
            status_code=403,
            detail="Puoi eliminare solo i pagamenti in cui sei coinvolto",
        )
    payment.voided_at = utcnow()
    db.commit()
    return RedirectResponse(
        f"/groups/{group.id}?undo_payment={payment.id}#pagamenti", status_code=303
    )


@app.post("/groups/{group_id}/payments/{payment_id}/restore")
def restore_payment(
    group_id: int,
    payment_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Ripristina un pagamento annullato per errore (undo immediato)."""
    group = _get_group_for_user(db, group_id, user)
    payment = db.get(Payment, payment_id)
    if payment is None or payment.group_id != group.id:
        raise HTTPException(status_code=404)
    member = _member_row(db, group_id, user)
    involved = payment.from_user == user.id or payment.to_user == user.id
    if not involved and not can(member.role, member.perms, "payment_manage"):
        raise HTTPException(
            status_code=403,
            detail="Puoi ripristinare solo i pagamenti in cui sei coinvolto",
        )
    if payment.voided_at is None:
        raise HTTPException(
            status_code=409,
            detail="Questo pagamento non è annullato: nessun ripristino necessario.",
        )
    payment.voided_at = None
    db.commit()
    return RedirectResponse(f"/groups/{group.id}#pagamenti", status_code=303)


# ---------------------------------------------------------------- spese
@app.post("/groups/{group_id}/expenses")
async def add_expense(
    request: Request,
    group_id: int,
    description: str = Form(...),
    amount: str = Form(...),
    paid_by: int = Form(...),
    split_method: str = Form("even"),
    members: list[int] = Form(...),
    currency: str = Form(""),
    fx_rate: str = Form(""),
    category: str = Form("other"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    group = _get_group_for_user(db, group_id, user)
    form = await request.form()
    # Se qualcosa non torna, rimostriamo la pagina con i campi compilati:
    # un errore sulle quote non deve cancellare dieci importi scritti a mano.
    draft = {
        "description": description,
        "amount": amount,
        "category": category,
        "currency": (currency or group.base_currency).strip().upper(),
        "paid_by": paid_by,
        "members": [str(v) for v in members],
        "split_method": split_method,
        "fx_rate": fx_rate,
        "shares": {
            key: value for key, value in form.items()
            if key.startswith(("exact_", "pct_"))
        },
    }
    try:
        # Valuta della spesa: default = valuta base del gruppo.
        exp_code = (currency or group.base_currency).strip().upper()
        from .core.currencies import get_currency

        exp_cur = get_currency(exp_code)  # solleva se sconosciuta

        amount_minor = parse_user_amount(amount, exponent=exp_cur.exponent)
        if amount_minor <= 0:
            raise MoneyError("l'importo deve essere maggiore di zero")
        method = SplitMethod(split_method)
        # Normalizzo: niente duplicati, ordine stabile.
        member_ids = sorted(set(int(m) for m in members))
        if not member_ids:
            raise MoneyError("seleziona almeno una persona")

        # Verifico che i partecipanti SIANO tutti membri del gruppo.
        valid_ids = set(
            db.scalars(
                select(GroupMember.user_id).where(GroupMember.group_id == group.id)
            ).all()
        )
        if not set(member_ids).issubset(valid_ids):
            raise MoneyError("partecipanti non validi")
        # FIX sicurezza: anche chi PAGA deve essere un membro.
        if paid_by not in valid_ids:
            raise MoneyError("chi ha pagato non è un membro del gruppo")

        # Conversione in valuta base (se diversa) con tasso al registro.
        from .core.exchange import convert, get_rate, rate_snapshot

        if exp_code == group.base_currency:
            base_amount_minor = amount_minor
            rate_str = "1.0"
        else:
            manual = fx_rate.strip() if fx_rate and fx_rate.strip() else None
            # Calcolo il tasso effettivo minor->minor per lo snapshot.
            rate = get_rate(exp_code, group.base_currency, manual=manual)
            base_amount_minor = convert(
                amount_minor, exp_code, group.base_currency, manual=manual
            )
            rate_str = rate_snapshot(rate)

        # Quote: per even si divide la base; per exact/percent servono i campi.
        if method == SplitMethod.EVEN:
            shares = compute_shares(base_amount_minor, method, member_ids)
        else:
            # Raccolgo i campi dinamici dal form (exact_<uid> / pct_<uid>).
            if method == SplitMethod.EXACT:
                raw: dict[int, int] = {}
                for uid in member_ids:
                    val = form.get(f"exact_{uid}", "0")
                    raw[uid] = parse_user_amount(val, exponent=exp_cur.exponent)
                shares = compute_shares(
                    base_amount_minor, method, member_ids, exact_shares=raw,
                    exponent=exp_cur.exponent, currency=exp_code,
                )
            else:  # PERCENT
                from decimal import Decimal, InvalidOperation

                pcts: dict[int, Decimal] = {}
                for uid in member_ids:
                    # Campo vuoto o scritto male = 0: decide poi compute_shares
                    # con un messaggio pulito (prima: crash 500).
                    val = form.get(f"pct_{uid}", "0") or "0"
                    try:
                        pcts[uid] = Decimal(str(val).replace(",", "."))
                    except InvalidOperation:
                        raise MoneyError("percentuale non valida: controlla i campi")
                shares = compute_shares(base_amount_minor, method, member_ids, percentages=pcts)

        expense = Expense(
            group_id=group.id,
            paid_by=paid_by,
            description=description.strip(),
            category=clean_category(category),
            amount_minor=amount_minor,
            currency=exp_code,
            base_amount_minor=base_amount_minor,
            base_currency=group.base_currency,
            fx_rate=rate_str,
            split_method=method.value,
            created_by=user.id,
        )
        db.add(expense)
        db.flush()
        for uid, share_amount in shares.items():
            db.add(Share(expense_id=expense.id, user_id=uid, amount_minor=share_amount))
        db.commit()
    except (MoneyError, ValueError, ArithmeticError) as exc:
        # ExchangeError eredita da ValueError. Rimapiamo la pagina con la
        # bozza intatta e il messaggio accanto al form (non un toast che
        # sparisce dopo 5 secondi e non dice dove correggere).
        response = group_detail(
            request, group_id,
            q="", welcome="", category="", member_raw="",
            date_from="", date_to="",
            undo_expense=None, undo_payment=None,
            user=user, db=db,
            draft=draft, form_error=str(exc),
        )
        response.status_code = 400
        return response
    record_event(db, request, "expense_add")
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


@app.post("/groups/{group_id}/expenses/{expense_id}/void")
def void_expense(
    group_id: int,
    expense_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Annulla una spesa (non la cancella: storico immutabile).

    Regola: annulli la TUA spesa, oppure qualsiasi se hai expense_manage.
    """
    group = _get_group_for_user(db, group_id, user)
    expense = db.get(Expense, expense_id)
    if expense is None or expense.group_id != group.id:
        raise HTTPException(status_code=404)
    member = _member_row(db, group_id, user)
    if expense.created_by != user.id and not can(
        member.role, member.perms, "expense_manage"
    ):
        raise HTTPException(
            status_code=403,
            detail="Puoi annullare solo le spese che hai inserito tu",
        )
    if expense.voided_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Questa spesa è già stata annullata da qualcun altro.",
        )
    from .models import utcnow

    expense.voided_at = utcnow()
    db.commit()
    return RedirectResponse(
        f"/groups/{group.id}?undo_expense={expense.id}#spese", status_code=303
    )


@app.post("/groups/{group_id}/expenses/{expense_id}/restore")
def restore_expense(
    group_id: int,
    expense_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Ripristina una spesa annullata per errore (undo immediato)."""
    group = _get_group_for_user(db, group_id, user)
    expense = db.get(Expense, expense_id)
    if expense is None or expense.group_id != group.id:
        raise HTTPException(status_code=404)
    member = _member_row(db, group_id, user)
    if expense.created_by != user.id and not can(
        member.role, member.perms, "expense_manage"
    ):
        raise HTTPException(
            status_code=403,
            detail="Puoi ripristinare solo le spese che hai inserito tu",
        )
    if expense.voided_at is None:
        raise HTTPException(
            status_code=409,
            detail="Questa spesa non è annullata: nessun ripristino necessario.",
        )
    expense.voided_at = None
    db.commit()
    return RedirectResponse(f"/groups/{group.id}#spese", status_code=303)


# ---------------------------------------------------------------- pagamenti
@app.post("/groups/{group_id}/payments")
def add_payment(
    request: Request,
    group_id: int,
    from_user: int = Form(...),
    to_user: int = Form(...),
    amount: str = Form(...),
    note: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Registra un pagamento (anche parziale) fra due membri."""
    group = _get_group_for_user(db, group_id, user)
    try:
        amount_minor = parse_user_amount(amount, exponent=2)
        if amount_minor <= 0:
            raise MoneyError("l'importo deve essere maggiore di zero")
        if from_user == to_user:
            raise MoneyError("scegli due persone diverse")
        # FIX sicurezza: entrambi devono essere membri del gruppo.
        valid_ids = set(
            db.scalars(
                select(GroupMember.user_id).where(GroupMember.group_id == group.id)
            ).all()
        )
        if from_user not in valid_ids or to_user not in valid_ids:
            raise MoneyError("uno o entrambi i membri non fanno parte del gruppo")
        payment = Payment(
            group_id=group.id,
            from_user=from_user,
            to_user=to_user,
            amount_minor=amount_minor,
            currency=group.base_currency,
            note=note.strip() or None,
            created_by=user.id,
        )
        db.add(payment)
        db.commit()
    except (MoneyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(f"/groups/{group.id}", status_code=303)


@app.get("/qr")
def qr_image(request: Request, path: str = Query("")):
    """QR di un link interno: inviti e riepiloghi. Niente URL esterni."""
    if not _re_import.fullmatch(
        r"/(join|s)/[A-Za-z0-9_-]{4,64}", path.strip()
    ):
        raise HTTPException(400, detail="Percorso non valido per il QR")
    url = str(request.base_url).rstrip("/") + path.strip()
    image = qrcode.make(url, box_size=8, border=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return Response(
        content=buffer.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.post("/api/events")
async def api_event(request: Request, db: Session = Depends(get_db)):
    """Evento d'uso: solo con consenso, nessun dato personale salvato."""
    guard_event_request(db, request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, detail="JSON non valido")
    event = body.get("event") if isinstance(body, dict) else None
    if event not in EVENTS:
        raise HTTPException(400, detail="Evento non riconosciuto")
    saved = record_event(db, request, event)
    return {"ok": saved}


@app.get("/andamento")
def usage_page(
    request: Request,
    user: User | None = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Numeri reali raccolti con consenso. Nessun target prima della baseline."""
    counts = usage_totals(db)
    series = usage_daily(db, "page_view")
    return templates.TemplateResponse(
        request,
        "usage.html",
        {
            "request": request,
            "user": user,
            "counts": counts,
            "series": series,
            "consento": has_consent(request),
            "max_count": max((d["count"] for d in series), default=0),
        },
    )


@app.get("/s/{token}", response_class=HTMLResponse)
def public_share_page(token: str, request: Request, db: Session = Depends(get_db)):
    """Pagina pubblica read-only del riepilogo di gruppo.

    Nessun login richiesto. Mostra nome, valuta, saldi attivi e bonifici
    consigliati. Nessuna email o spesa dettagliata. Se il token non esiste
    o è stato revocato, ritorna 404.
    """
    token = token.strip()
    if not token:
        raise HTTPException(status_code=404, detail="Riepilogo non trovato")
    group = db.scalar(select(Group).where(Group.share_token == token))
    if group is None:
        raise HTTPException(status_code=404, detail="Riepilogo non trovato o revocato")
    if share_is_expired(group.share_created_at):
        raise HTTPException(status_code=404, detail="Riepilogo scaduto")
    materialize_due(db, group.id)
    view = compute_balances(db, group)
    base_url = str(request.base_url).rstrip("/")
    share_url = f"{base_url}/s/{token}"
    updated = (
        group.share_created_at.strftime("%d/%m/%Y")
        if group.share_created_at
        else None
    )
    expires = share_expires_at(group.share_created_at)
    handles = dict(
        db.execute(
            select(GroupMember.user_id, User.handle)
            .join(User, User.id == GroupMember.user_id)
            .where(GroupMember.group_id == group.id)
        ).all()
    )

    def public_member_name(member) -> str:
        alias = handles.get(member.user_id)
        alias_html = (
            f'<small style="display:block;color:var(--muted);font-size:.78rem">'
            f'@{escape(alias)}</small>'
            if alias
            else ""
        )
        initials = escape(member.name[:1].upper() or "?")
        return (
            '<div class="person">'
            f'<span class="avatar" style="background:{escape(member.color)}">{initials}</span>'
            '<span>'
            f'<strong>{escape(member.name)}</strong>{alias_html}'
            '</span></div>'
        )

    html = f"""<!doctype html>
<html lang="it">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title>{escape(group.name)} — b-lance</title>
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="b-lance">
  <meta property="og:title" content="{escape(group.name)} — riepilogo b-lance">
  <meta property="og:description" content="Saldi e bonifici consigliati per chiudere i conti. Nessuna spesa, nota o email.">
  <meta property="og:url" content="{share_url}">
  <meta property="og:image" content="{base_url}/static/og.png">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="630">
  <meta property="og:image:alt" content="b-lance">
  <meta name="twitter:card" content="summary_large_image">
  <link rel="stylesheet" href="/static/fonts.css?v=1">
  <link rel="stylesheet" href="/static/app.css?v=61">
  <link rel="stylesheet" href="/static/motion.css?v=6">
</head>
<body class="guest">
<a class="skip-link" href="#main">Salta al contenuto</a>
<header class="topbar publicnav">
  <a href="/" class="brand" aria-label="b-lance">
    <img class="brand-badge" src="/static/logo-mark.svg?v=6" alt="">
  </a>
  <span class="right">
    <a class="btn sm ghost" href="/login">Accedi</a>
    <a class="btn sm" href="/register">Registrati</a>
  </span>
</header>
<main id="main" class="wrap" style="max-width:680px;padding:32px 16px">
  <div class="card" style="margin-bottom:20px">
    <span class="eyebrow">Riepilogo condivisibile</span>
    <h1 style="font-family:Fraunces,Georgia,serif;font-size:1.8rem;margin:6px 0 10px">{escape(group.name)}</h1>
    <p class="muted">Valuta base: <b>{group.base_currency}</b> · Totale speso: <b>{view.total_expenses_display()}</b></p>
    {f'<p class="muted small">Aggiornato al {updated}</p>' if updated else ''}
    {f'<p class="muted small">Link valido fino al {expires.strftime("%d/%m/%Y")}</p>' if expires else ''}
    <div class="row" style="margin-top:14px">
      <a class="btn sm" href="/s/{token}/pdf">Scarica PDF</a>
    </div>
  </div>

  <div class="card" style="margin-bottom:20px">
    <div class="section-title">Saldi dei membri</div>
    {"".join(f'<div class="balance-row">{public_member_name(m)}<span style="font-weight:700" class="{"pos" if m.net_minor > 0 else "neg" if m.net_minor < 0 else ""}">{m.display(group.base_currency)}</span></div>' for m in view.members if m.active)}
    <p class="muted small" style="margin-top:10px">+ verde = gli devono · - rosso = deve · 0 = in pari</p>
  </div>

  <div class="card">
    <div class="section-title">Chi paga a chi (bonifici consigliati)</div>
    {"".join(f'<div class="transfer"><span>{escape(view.member_name(t.payer_id))}</span><span class="arrow">→</span><span>{escape(view.member_name(t.payee_id))}</span><span style="margin-left:auto;font-weight:700">{format_amount(t.amount_minor, group.base_currency, symbol=True)}</span></div>' for t in view.transfers) if view.transfers else '<div class="empty">Nessun debito in sospeso. Conto saldato.</div>'}
  </div>
</main>
<footer style="text-align:center;padding:24px;color:var(--muted);font-size:.85rem">
  <a class="btn sm" href="/register">Crea il tuo gruppo</a>
  <div style="margin-top:10px">Generato da b-lance</div>
</footer>
</body>
</html>"""
    resp = HTMLResponse(html)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/s/{token}/pdf")
def public_share_pdf(token: str, db: Session = Depends(get_db)):
    """PDF pubblico del riepilogo."""
    token = token.strip()
    if not token:
        raise HTTPException(status_code=404, detail="Riepilogo non trovato")
    group = db.scalar(select(Group).where(Group.share_token == token))
    if group is None:
        raise HTTPException(status_code=404, detail="Riepilogo non trovato o revocato")
    if share_is_expired(group.share_created_at):
        raise HTTPException(status_code=404, detail="Riepilogo scaduto")
    materialize_due(db, group.id)
    pdf_bytes = summary_pdf(db, group)
    resp = Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="b-lance-riepilogo-{group.id}.pdf"'
        },
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp
