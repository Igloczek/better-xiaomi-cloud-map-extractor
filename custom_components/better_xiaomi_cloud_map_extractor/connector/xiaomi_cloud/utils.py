import base64
import hashlib
import json
import os
import random
from typing import Any

from Crypto.Cipher import ARC4


def generate_nonce(millis: int):
    nonce_bytes = os.urandom(8) + (int(millis / 60000)).to_bytes(4, byteorder='big')
    return base64.b64encode(nonce_bytes).decode()


def generate_agent() -> str:
    agent_id = random_text(65, 69, 13)
    prefix = random_text(97, 122, 18)
    return f"{prefix}-{agent_id} APP/com.xiaomi.mihome APPV/10.5.201"


def generate_device_id() -> str:
    return random_text(97, 122, 6)


def generate_enc_signature(url, method: str, signed_nonce: str, params: dict[str, str]) -> str:
    signature_params = [str(method).upper(), url.split("com")[1].replace("/app/", "/")]
    for k, v in params.items():
        signature_params.append(f"{k}={v}")
    signature_params.append(signed_nonce)
    signature_string = "&".join(signature_params)
    return base64.b64encode(hashlib.sha1(signature_string.encode('utf-8')).digest()).decode()


def generate_enc_params(url: str, method: str, signed_nonce: str, nonce: str, params: dict[str, str],
                        ssecurity: str) -> dict[str, str]:
    encrypted = dict(params)
    encrypted["rc4_hash__"] = generate_enc_signature(url, method, signed_nonce, encrypted)
    for k, v in encrypted.items():
        encrypted[k] = encrypt_rc4(signed_nonce, v)
    encrypted.update({
        "signature": generate_enc_signature(url, method, signed_nonce, encrypted),
        "ssecurity": ssecurity,
        "_nonce": nonce,
    })
    return encrypted


PASSPORT_PREFIX = "&&&START&&&"


def passport_json(text: str) -> dict[str, Any] | None:
    """A Xiaomi account answer: a JSON object, often behind `&&&START&&&`; None when it is anything else."""
    if text.startswith(PASSPORT_PREFIX):
        text = text[len(PASSPORT_PREFIX):]
    try:
        result = json.loads(text)
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def encrypt_rc4(password: str, payload: str) -> str:
    r = ARC4.new(base64.b64decode(password))
    r.encrypt(bytes(1024))
    return base64.b64encode(r.encrypt(payload.encode())).decode()


def decrypt_rc4(password: str, payload: str) -> bytes:
    r = ARC4.new(base64.b64decode(password))
    r.encrypt(bytes(1024))
    return r.encrypt(base64.b64decode(payload))


def random_text(chr_from: int, chr_to: int, length: int) -> str:
    return "".join([chr(random.randint(chr_from, chr_to)) for _ in range(length)])
