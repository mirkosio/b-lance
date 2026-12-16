"""Digital Asset Links: collega l'APK firmato al dominio.

Senza questo file Chrome mostra la barra "sito non verificato"
nell'app installata.
"""

from __future__ import annotations

from fastapi.testclient import TestClient




def test_assetlinks_serve_lapk(client: TestClient):
    r = client.get("/.well-known/assetlinks.json")
    assert r.status_code == 200
    data = r.json()
    target = data[0]["target"]
    assert target["namespace"] == "android_app"
    assert target["package_name"] == "com.mirkosio.blance"
    # La fingerprint SHA-256 del keystore che firma l'APK pubblicato.
    fingerprints = target["sha256_cert_fingerprints"]
    assert fingerprints == [
        "9E:E6:2B:F2:32:4B:FC:D1:3C:88:ED:0D:D5:9F:B8:96:99:92:FD:A8:95:80:37:AD:7A:56:65:11:C6:3E:0A:96"
    ]
    for value in fingerprints:
        assert len(value.split(":")) == 32
        int(value.replace(":", ""), 16)  # esadecimale valido
    assert data[0]["relation"] == ["delegate_permission/common.handle_all_urls"]
