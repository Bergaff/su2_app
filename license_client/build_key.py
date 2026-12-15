"""Pin the signing key at build time, never from a license response."""
import base64
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .license_checker import LicenseChecker


def validate(value):
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(value, validate=True))


def obtain(server):
    if urlsplit(server).scheme != "https":
        raise ValueError("Для получения открытого ключа нужен HTTPS")
    url = server.rstrip("/") + "/v1/public_key"
    with urlopen(url, timeout=12) as response:
        if response.geturl() != url:
            raise ValueError("Перенаправление при получении ключа")
        data = json.loads(response.read(4096))
    if data["algorithm"] != "Ed25519" or data.get("ok") is not True:
        raise ValueError("Нет ключа Ed25519")
    value = data["public_key"]
    payload = json.dumps({"algorithm": "Ed25519", "public_key": value}, separators=(",", ":"))
    validate(value).verify(base64.b64decode(data["signature"], validate=True), payload.encode())
    return value


def prepare(folder):
    path = Path(folder) / "ed25519.pub"
    explicit = os.getenv("AEROOPT_ED25519_PUBLIC_KEY", "").strip()
    if path.exists():
        value = path.read_text(encoding="ascii").strip()
        validate(value)
        if explicit and explicit != value:
            raise ValueError("Открытый ключ в окружении отличается от license_client/ed25519.pub")
        return path
    if explicit:
        validate(explicit)
        value = explicit
    else:
        if os.getenv("AEROOPT_LICENSE_SERVER", "").rstrip("/") not in ("", LicenseChecker.DEFAULT_URL):
            raise ValueError("Для собственного сервера задайте открытый ключ явно")
        value = obtain(LicenseChecker.DEFAULT_URL)
    with path.open("x", encoding="ascii") as output:
        output.write(value)
    return path
