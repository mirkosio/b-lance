import atexit
import os
import shutil
import tempfile

import pytest
from fastapi.testclient import TestClient

# I test devono essere deterministici e NON devono mai toccare il database di
# sviluppo: con 22 fixture che facevano drop_all(), puntare al sqlite della
# root cancellava b-lance.db a ogni esecuzione. Il percorso viene scelto qui,
# prima che qualsiasi modulo di test importi app.database e crei l'engine.
os.environ.setdefault("BLANCE_FX_LIVE", "0")
os.environ.setdefault("SECRET_KEY", "test-secret-key-non-produzione")

# Un job CI può chiedere esplicitamente di provare un altro database (Postgres
# effimero): solo in quel caso rispettiamo la URL fornita. Senza flag usiamo
# sempre un file temporaneo, anche se l'ambiente ha DATABASE_URL impostata.
_EXPLICIT_TEST_DB = os.getenv("BLANCE_TEST_DATABASE_URL", "").strip()
if _EXPLICIT_TEST_DB:
    os.environ["DATABASE_URL"] = _EXPLICIT_TEST_DB
else:
    # Con pytest-xdist ogni worker ha il suo database: altrimenti i drop_all
    # dei test paralleli si cancellerebbero a vicenda.
    _WORKER = os.getenv("PYTEST_XDIST_WORKER", "master")
    _TEST_DB_DIR = tempfile.mkdtemp(prefix=f"blance-tests-{_WORKER}-")
    _TEST_DB = os.path.join(_TEST_DB_DIR, "test.db")
    os.environ["DATABASE_URL"] = "sqlite:///" + _TEST_DB
    atexit.register(shutil.rmtree, _TEST_DB_DIR, True)

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    """Unica fixture client: database pulito per ogni test.

    In precedenza era duplicata in 21 file, con il rischio che una copia
    dimenticata riportasse al database di sviluppo.
    """
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with TestClient(app) as c:
        yield c
