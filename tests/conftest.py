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

_TEST_DB_DIR = tempfile.mkdtemp(prefix="blance-tests-")
_TEST_DB = os.path.join(_TEST_DB_DIR, "test.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _TEST_DB
atexit.register(shutil.rmtree, _TEST_DB_DIR, True)
