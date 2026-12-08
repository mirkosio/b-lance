import atexit
import os
import shutil
import tempfile

# I test devono essere deterministici e NON devono mai toccare il database di
# sviluppo: con 22 fixture che fanno drop_all(), puntare al sqlite della root
# cancellava b-lance.db a ogni esecuzione. Il percorso viene scelto qui, prima
# che qualsiasi modulo di test importi app.database e crei l'engine.
os.environ.setdefault("BLANCE_FX_LIVE", "0")
os.environ.setdefault("SECRET_KEY", "test-secret-key-non-produzione")

# Un job CI può chiedere esplicitamente di provare un altro database (Postgres
# effimero): solo in quel caso rispettiamo la URL fornita. Senza flag usiamo
# sempre un file temporaneo, anche se l'ambiente ha DATABASE_URL impostata.
_EXPLICIT_TEST_DB = os.getenv("BLANCE_TEST_DATABASE_URL", "").strip()
if _EXPLICIT_TEST_DB:
    os.environ["DATABASE_URL"] = _EXPLICIT_TEST_DB
else:
    _TEST_DB_DIR = tempfile.mkdtemp(prefix="blance-tests-")
    _TEST_DB = os.path.join(_TEST_DB_DIR, "test.db")
    os.environ["DATABASE_URL"] = "sqlite:///" + _TEST_DB
    atexit.register(shutil.rmtree, _TEST_DB_DIR, True)
