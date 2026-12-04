"""
Geração e persistência local de chave ECDSA P-256 e certificado X.509v3 autoassinado (PEM) para KDE Connect.

Zero dependências externas (usa apenas stdlib: secrets, hashlib, base64, datetime). O certificado gerado usa
curva prime256v1 (secp256r1) + assinatura ecdsa-with-SHA256 e CN=<device_id>, compatível com Qt/OpenSSL 3 e com
os apps oficiais KDE Connect (Android e iOS).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import secrets
import uuid
from pathlib import Path
from typing import Optional

# Parâmetros da curva NIST P-256 (secp256r1 / prime256v1)
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5


def _point_add(p1: Optional[tuple[int, int]], p2: Optional[tuple[int, int]]) -> Optional[tuple[int, int]]:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        lam = ((3 * x1 * x1 + _A) * pow((2 * y1) % _P, -1, _P)) % _P
    else:
        lam = ((y2 - y1) * pow((x2 - x1) % _P, -1, _P)) % _P
    x3 = (lam * lam - x1 - x2) % _P
    y3 = (lam * (x1 - x3) - y1) % _P
    return x3, y3


def _point_mul(k: int, point: tuple[int, int] = (_GX, _GY)) -> tuple[int, int]:
    res: Optional[tuple[int, int]] = None
    addend: Optional[tuple[int, int]] = point
    k %= _N
    while k:
        if k & 1:
            res = _point_add(res, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    assert res is not None
    return res


def _ecdsa_sign_sha256(priv: int, data: bytes) -> tuple[int, int]:
    z = int.from_bytes(hashlib.sha256(data).digest(), "big")
    while True:
        k = secrets.randbelow(_N - 1) + 1
        r = _point_mul(k)[0] % _N
        if r == 0:
            continue
        s = (pow(k, -1, _N) * (z + r * priv)) % _N
        if s == 0:
            continue
        # S canônico (low-S) para máxima compatibilidade com OpenSSL/BoringSSL
        if s > _N // 2:
            s = _N - s
        return r, s


# --- Codificador ASN.1 DER mínimo ---

def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _der_tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(value)) + value


def _der_seq(*items: bytes) -> bytes:
    return _der_tlv(0x30, b"".join(items))


def _der_set(*items: bytes) -> bytes:
    return _der_tlv(0x31, b"".join(items))


def _der_int(val: int) -> bytes:
    if val == 0:
        b = b"\x00"
    else:
        b = val.to_bytes((val.bit_length() + 7) // 8, "big")
        if b[0] & 0x80:
            b = b"\x00" + b
    return _der_tlv(0x02, b)


def _der_bit_string(data: bytes) -> bytes:
    return _der_tlv(0x03, b"\x00" + data)


def _der_octet_string(data: bytes) -> bytes:
    return _der_tlv(0x04, data)


def _der_oid(parts: tuple[int, ...]) -> bytes:
    out = bytearray([40 * parts[0] + parts[1]])
    for p in parts[2:]:
        if p == 0:
            out.append(0)
        else:
            chunks = []
            while p:
                chunks.append(p & 0x7F)
                p >>= 7
            for i in range(len(chunks) - 1, -1, -1):
                out.append(chunks[i] | (0x80 if i else 0))
    return _der_tlv(0x06, bytes(out))


def _der_utf8(text: str) -> bytes:
    return _der_tlv(0x0C, text.encode("utf-8"))


def _der_utc_time(ts: dt.datetime) -> bytes:
    return _der_tlv(0x17, ts.strftime("%y%m%d%H%M%SZ").encode("ascii"))


def _to_pem(label: str, der: bytes) -> bytes:
    b64 = base64.encodebytes(der).decode("ascii").replace("\n", "")
    lines = [b64[i: i + 64] for i in range(0, len(b64), 64)]
    body = "\n".join(lines)
    return f"-----BEGIN {label}-----\n{body}\n-----END {label}-----\n".encode("ascii")


OID_EC_PUBLIC_KEY = _der_oid((1, 2, 840, 10045, 2, 1))
OID_PRIME256V1 = _der_oid((1, 2, 840, 10045, 3, 1, 7))
OID_ECDSA_SHA256 = _der_oid((1, 2, 840, 10045, 4, 3, 2))
OID_CN = _der_oid((2, 5, 4, 3))
OID_O = _der_oid((2, 5, 4, 10))


def generate_self_signed_ec_pem(device_id: str, validity_days: int = 3650) -> tuple[bytes, bytes]:
    """Gera (key_pem, cert_pem) ECDSA P-256 autoassinado com CN=device_id."""
    priv = secrets.randbelow(_N - 1) + 1
    pub_x, pub_y = _point_mul(priv)
    pub_uncompressed = b"\x04" + pub_x.to_bytes(32, "big") + pub_y.to_bytes(32, "big")

    # Chave privada PKCS#8 (aceita direto por QSslKey(PEM, Ec) e OpenSSL 3)
    ec_priv_sec1 = _der_seq(
        _der_int(1),
        _der_octet_string(priv.to_bytes(32, "big")),
        _der_tlv(0xA1, _der_bit_string(pub_uncompressed)),
    )
    pkcs8_der = _der_seq(
        _der_int(0),
        _der_seq(OID_EC_PUBLIC_KEY, OID_PRIME256V1),
        _der_octet_string(ec_priv_sec1),
    )

    # Certificado X.509v3
    now = dt.datetime.now(dt.timezone.utc)
    not_before = now - dt.timedelta(days=1)
    not_after = now + dt.timedelta(days=validity_days)
    serial = secrets.randbits(63) or 1
    name = _der_seq(
        _der_set(_der_seq(OID_CN, _der_utf8(device_id))),
        _der_set(_der_seq(OID_O, _der_utf8("Aimedget"))),
    )
    sig_alg = _der_seq(OID_ECDSA_SHA256)
    spki = _der_seq(_der_seq(OID_EC_PUBLIC_KEY, OID_PRIME256V1), _der_bit_string(pub_uncompressed))
    tbs = _der_seq(
        _der_tlv(0xA0, _der_int(2)),  # version v3
        _der_int(serial),
        sig_alg,
        name,                         # issuer
        _der_seq(_der_utc_time(not_before), _der_utc_time(not_after)),
        name,                         # subject
        spki,
    )
    r, s = _ecdsa_sign_sha256(priv, tbs)
    sig_der = _der_seq(_der_int(r), _der_int(s))
    cert_der = _der_seq(tbs, sig_alg, _der_bit_string(sig_der))
    return _to_pem("PRIVATE KEY", pkcs8_der), _to_pem("CERTIFICATE", cert_der)


def fingerprint_code(cert_der: bytes) -> str:
    """Código curto de verificação (8 hex maiúsculos em pares) a partir do SHA-256 do certificado DER."""
    digest = hashlib.sha256(cert_der).hexdigest()[:8].upper()
    return f"{digest[:4]}-{digest[4:]}"


def cert_sha256(cert_der: bytes) -> str:
    return hashlib.sha256(cert_der).hexdigest().lower()


def load_or_create_identity(storage_dir: Path, device_id: Optional[str] = None) -> tuple[str, bytes, bytes]:
    """Carrega ou cria (device_id, key_pem, cert_pem) de forma persistente na pasta indicada."""
    storage_dir.mkdir(parents=True, exist_ok=True)
    id_path = storage_dir / "device_id.txt"
    key_path = storage_dir / "key.pem"
    cert_path = storage_dir / "cert.pem"

    if id_path.exists() and key_path.exists() and cert_path.exists():
        stored_id = id_path.read_text(encoding="utf-8").strip()
        if stored_id:
            return stored_id, key_path.read_bytes(), cert_path.read_bytes()

    dev_id = (device_id or uuid.uuid4().hex).replace("-", "")
    key_pem, cert_pem = generate_self_signed_ec_pem(dev_id)
    id_path.write_text(dev_id, encoding="utf-8")
    key_path.write_bytes(key_pem)
    cert_path.write_bytes(cert_pem)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return dev_id, key_pem, cert_pem
