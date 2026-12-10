"""Checks that a webhook was sent by the Saleor it claims to come from.

Saleor signs the body of every webhook and sends the signature in the ``Saleor-Signature``
header. The signature is a JSON Web Signature with a detached payload (RFC 7515 and
RFC 7797), made with the RSA key of the Saleor instance (RS256); the public half of that key
is at ``<saleor>/.well-known/jwks.json``.

    from newsman_bridge_saleor import fetch_jwks, is_signature_valid

    jwks = fetch_jwks("https://shop.example.org/graphql/")      # once; keep the answer
    if not is_signature_valid(body, headers["Saleor-Signature"], jwks=jwks):
        ...  # answer 401

Take the address of Saleor from your own settings, never from the ``Saleor-Api-Url`` header
of the request: the request is what is being checked.

A webhook made with a ``secretKey`` (an option Saleor keeps for old apps) is signed with
HMAC-SHA256 instead: pass ``secret_key=`` in place of ``jwks=``.

Only the standard library is used. Checking an RS256 signature needs only the public key:
one modular power, and a comparison with the padded hash the signer must have produced.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import urllib.request
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import urlsplit

from newsman import InvalidArgumentError

__all__ = ["JWKS_PATH", "fetch_jwks", "is_signature_valid", "signature_key_id"]

#: Where a Saleor instance publishes its public keys.
JWKS_PATH: Final = "/.well-known/jwks.json"

#: The fixed bytes that come before a SHA-256 hash in an RS256 signature (RFC 8017, 9.2).
_SHA256_PREFIX: Final = bytes.fromhex("3031300d060960864801650304020105000420")
#: RFC 7518, 3.3: a key of 2048 bits or more.
_MIN_KEY_BITS: Final = 2048


def is_signature_valid(
    body: bytes | bytearray,
    signature: str | None,
    *,
    jwks: Mapping[str, Any] | None = None,
    secret_key: str | None = None,
) -> bool:
    """True when the signature is the one Saleor makes for this body.

        if not is_signature_valid(body, headers.get("Saleor-Signature"), jwks=jwks):
            ...  # answer 401

    :param body: The request body, byte for byte as it was received (not decoded and encoded
        again)
    :param signature: The value of the ``Saleor-Signature`` header
    :param jwks: The key set of the Saleor instance, as :func:`fetch_jwks` returns it
    :param secret_key: The ``secretKey`` the webhook was made with, when it has one; the
        signature is then a hex HMAC-SHA256 and ``jwks`` is not used
    :raises InvalidArgumentError: When neither ``jwks`` nor ``secret_key`` is given, or the
        body is not bytes
    """
    if not isinstance(body, (bytes, bytearray)):
        raise InvalidArgumentError("The body must be the bytes of the request, as received.")
    if not secret_key and jwks is None:
        raise InvalidArgumentError("Give the key set of Saleor (jwks) or the secret key.")
    if not isinstance(signature, str) or signature == "":
        return False
    if secret_key:
        expected = hmac.new(secret_key.encode("utf-8"), body, hashlib.sha256).hexdigest()

        return hmac.compare_digest(expected.encode("ascii"), signature.encode("utf-8"))

    parts = signature.split(".")
    header = _header(signature)
    # A detached payload: the middle part of the signature is empty.
    if header is None or len(parts) != 3 or parts[1] != "" or header.get("alg") != "RS256":
        return False
    # "crit" names the headers that must be understood: only "b64" is.
    critical = header.get("crit", [])
    if not isinstance(critical, list) or any(name != "b64" for name in critical):
        return False
    if header.get("b64", True) is False:
        # RFC 7797: the body is signed as it is.
        signed = parts[0].encode("ascii") + b"." + bytes(body)
    else:
        signed = parts[0].encode("ascii") + b"." + base64.urlsafe_b64encode(body).rstrip(b"=")
    rsa_signature = _decode(parts[2])
    if rsa_signature is None:
        return False

    key_id = header.get("kid")
    keys = _mapping(jwks).get("keys")
    for key in keys if isinstance(keys, list) else []:
        if not isinstance(key, Mapping) or key.get("kty") != "RSA":
            continue
        if key_id is not None and key.get("kid") != key_id:
            continue
        if key.get("use", "sig") == "sig" and _rs256(signed, rsa_signature, key):
            return True

    return False


def signature_key_id(signature: str | None) -> str | None:
    """The id of the key a signature says it was made with (``kid``); None when it has none.

    Useful to tell a signature made with a key you do not have yet (Saleor's key was changed:
    read the key set again) from a wrong one. The id is not proof of anything by itself.
    """
    key_id = (_header(signature) or {}).get("kid")

    return key_id if isinstance(key_id, str) else None


def fetch_jwks(saleor_url: str, *, timeout: float = 10.0) -> dict[str, Any]:
    """Reads the public keys of a Saleor instance.

        jwks = fetch_jwks("https://shop.example.org/graphql/")

    The keys change only when the RSA key of the instance is changed: read them once and keep
    the answer (in memory, in a cache), not on every webhook.

    :param saleor_url: The address of the Saleor instance; its API address
        ("https://shop.example.org/graphql/") is fine, only the scheme and the host are used
    :param timeout: Seconds the call may take
    :returns: The key set: ``{"keys": [...]}``
    :raises InvalidArgumentError: When the address is not an http(s) address
    :raises OSError: When Saleor cannot be reached
    :raises ValueError: When the answer is not a key set
    """
    url = urlsplit(saleor_url if isinstance(saleor_url, str) else "")
    if url.scheme not in ("http", "https") or url.netloc == "":
        raise InvalidArgumentError(
            "The address of Saleor must start with https:// (or http://), for example "
            "'https://shop.example.org/graphql/'."
        )

    request = urllib.request.Request(  # noqa: S310 - the scheme is checked above.
        f"{url.scheme}://{url.netloc}{JWKS_PATH}", headers={"Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        jwks = json.loads(response.read())
    if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
        raise ValueError("Saleor did not answer with a key set.")

    return jwks


def _rs256(signed: bytes, signature: bytes, key: Mapping[str, Any]) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.2), with the public key of a JWK."""
    modulus = _number(key.get("n"))
    exponent = _number(key.get("e"))
    if modulus is None or exponent is None or exponent < 3:
        return False
    if modulus.bit_length() < _MIN_KEY_BITS:
        return False
    size = (modulus.bit_length() + 7) // 8
    number = int.from_bytes(signature, "big")
    if len(signature) != size or number >= modulus:
        return False

    # The whole padded block is built and compared, so nothing in it is left unchecked.
    digest = hashlib.sha256(signed).digest()
    padding = b"\xff" * (size - len(_SHA256_PREFIX) - len(digest) - 3)
    expected = b"\x00\x01" + padding + b"\x00" + _SHA256_PREFIX + digest
    found = pow(number, exponent, modulus).to_bytes(size, "big")

    return hmac.compare_digest(found, expected)


def _header(signature: str | None) -> dict[str, Any] | None:
    """The first part of a signature, decoded; None when it is not a JSON object."""
    if not isinstance(signature, str):
        return None
    raw = _decode(signature.split(".", 1)[0])
    if raw is None:
        return None
    try:
        header = json.loads(raw)
    except ValueError:
        return None

    return header if isinstance(header, dict) else None


def _decode(text: object) -> bytes | None:
    """Base64url without padding (RFC 7515, 2) as bytes; None when the text is not that."""
    if not isinstance(text, str) or text == "":
        return None
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None


def _number(text: object) -> int | None:
    raw = _decode(text)

    return None if raw is None else int.from_bytes(raw, "big")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
