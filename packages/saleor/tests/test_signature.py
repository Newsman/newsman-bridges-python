from __future__ import annotations

import hashlib
import hmac
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from newsman import InvalidArgumentError

from newsman_bridge_saleor import JWKS_PATH, fetch_jwks, is_signature_valid, signature_key_id

from .helpers import SMALL_D, SMALL_N, b64url, fixture, jwk, saleor_jwks, sign

BODY = b'{"user": {"email": "ana@newsman.dev"}}'
KEYS = {"keys": [jwk()]}
KEPT = [
    "order_created_guest",
    "order_created_customer",
    "order_fully_paid",
    "customer_created",
    "customer_updated",
]


@pytest.mark.parametrize("name", KEPT)
def test_the_signature_of_a_real_saleor_webhook_is_valid(name: str) -> None:
    headers, body = fixture(name)

    assert is_signature_valid(body, headers["Saleor-Signature"], jwks=saleor_jwks())
    # Saleor 3.23 still sends the old header names too, with the same values.
    assert headers["X-Saleor-Signature"] == headers["Saleor-Signature"]


def test_a_real_signature_is_a_detached_rs256_signature_with_a_key_id() -> None:
    signature = fixture("order_created_guest")[0]["Saleor-Signature"]
    _, middle, last = signature.split(".")

    assert middle == ""
    assert len(last) == 342  # 256 bytes: a 2048 bit key
    assert signature_key_id(signature) == saleor_jwks()["keys"][0]["kid"]


@pytest.mark.parametrize("name", KEPT)
def test_a_changed_body_makes_a_real_signature_wrong(name: str) -> None:
    headers, body = fixture(name)
    signature = headers["Saleor-Signature"]

    assert not is_signature_valid(body + b" ", signature, jwks=saleor_jwks())
    assert not is_signature_valid(body.replace(b"@", b"+@", 1), signature, jwks=saleor_jwks())


def test_the_signature_of_another_webhook_is_wrong() -> None:
    body = fixture("customer_created")[1]
    other = fixture("customer_updated")[0]["Saleor-Signature"]

    assert not is_signature_valid(body, other, jwks=saleor_jwks())


def test_a_signature_made_by_the_signer_of_the_tests_is_valid() -> None:
    assert is_signature_valid(BODY, sign(BODY), jwks=KEYS)
    assert is_signature_valid(bytearray(BODY), sign(BODY), jwks=KEYS)
    assert not is_signature_valid(BODY + b"\n", sign(BODY), jwks=KEYS)


def test_a_signature_by_another_key_under_the_same_key_id_is_wrong() -> None:
    saleor_key_id = saleor_jwks()["keys"][0]["kid"]

    assert not is_signature_valid(BODY, sign(BODY, kid=saleor_key_id), jwks=saleor_jwks())


def test_a_key_id_that_is_not_in_the_key_set_is_wrong() -> None:
    assert not is_signature_valid(BODY, sign(BODY, kid="another"), jwks=KEYS)


def test_a_signature_without_a_key_id_is_tried_with_every_key() -> None:
    keys = {"keys": [saleor_jwks()["keys"][0], jwk("second")]}

    assert is_signature_valid(BODY, sign(BODY, kid=None), jwks=keys)


def test_the_right_key_is_found_among_several() -> None:
    keys = {"keys": [{"kty": "EC", "kid": "test-key"}, "junk", saleor_jwks()["keys"][0], jwk()]}

    assert is_signature_valid(BODY, sign(BODY), jwks=keys)


@pytest.mark.parametrize("algorithm", ["none", "HS256", "RS512", "rs256", None])
def test_only_rs256_is_accepted(algorithm: str | None) -> None:
    assert not is_signature_valid(BODY, sign(BODY, header={"alg": algorithm}), jwks=KEYS)


def test_an_unsigned_token_is_wrong() -> None:
    first = b64url(b'{"alg":"none","b64":false,"crit":["b64"]}')

    assert not is_signature_valid(BODY, f"{first}..", jwks=KEYS)


def test_the_public_key_used_as_an_hmac_secret_is_wrong() -> None:
    first = b64url(b'{"alg":"HS256","b64":false,"crit":["b64"],"kid":"test-key"}')
    secret = json.dumps(jwk()).encode()
    forged = hmac.new(secret, first.encode() + b"." + BODY, hashlib.sha256).digest()

    assert not is_signature_valid(BODY, f"{first}..{b64url(forged)}", jwks=KEYS)


def test_a_critical_header_that_is_not_understood_is_refused() -> None:
    assert not is_signature_valid(BODY, sign(BODY, header={"crit": ["b64", "exp"]}), jwks=KEYS)
    assert not is_signature_valid(BODY, sign(BODY, header={"crit": "b64"}), jwks=KEYS)


def test_a_detached_signature_over_the_encoded_body_is_valid_too() -> None:
    # RFC 7515 without the "b64" header: the body is signed in its base64url form.
    signature = sign(BODY, header={"b64": None, "crit": None})

    assert is_signature_valid(BODY, signature, jwks=KEYS)
    assert not is_signature_valid(BODY + b" ", signature, jwks=KEYS)


def test_a_token_that_carries_its_own_payload_is_refused() -> None:
    first, _, last = sign(BODY).split(".")

    assert not is_signature_valid(BODY, f"{first}.{b64url(BODY)}.{last}", jwks=KEYS)


def test_a_key_under_2048_bits_is_refused() -> None:
    small = {"keys": [jwk(n=SMALL_N)]}

    assert not is_signature_valid(BODY, sign(BODY, n=SMALL_N, d=SMALL_D), jwks=small)


def test_a_signature_of_another_length_than_the_key_is_refused() -> None:
    first, _, last = sign(BODY).split(".")

    assert not is_signature_valid(BODY, f"{first}..{b64url(b'short')}", jwks=KEYS)
    assert not is_signature_valid(BODY, f"{first}..AA{last}", jwks=KEYS)


@pytest.mark.parametrize(
    "signature", [None, "", "..", "abc", "a.b.c", "é..é", "e30..e30", "W10..AAAA", 12]
)
def test_what_is_not_a_signature_is_wrong_without_an_error(signature: Any) -> None:
    assert not is_signature_valid(BODY, signature, jwks=KEYS)
    assert signature_key_id(signature) is None


@pytest.mark.parametrize("keys", [{}, {"keys": None}, {"keys": [{"kty": "RSA"}]}, "none"])
def test_a_key_set_without_a_usable_key_makes_the_signature_wrong(keys: Any) -> None:
    assert not is_signature_valid(BODY, sign(BODY, kid=None), jwks=keys)


def test_a_webhook_with_a_secret_key_is_checked_with_hmac() -> None:
    signature = hmac.new(b"s3cret", BODY, hashlib.sha256).hexdigest()

    assert is_signature_valid(BODY, signature, secret_key="s3cret")
    assert not is_signature_valid(BODY, signature, secret_key="another")
    assert not is_signature_valid(BODY + b" ", signature, secret_key="s3cret")
    # A signature made with the RSA key is not what such a webhook carries.
    assert not is_signature_valid(BODY, sign(BODY), secret_key="s3cret")


def test_something_to_check_the_signature_with_is_required() -> None:
    with pytest.raises(InvalidArgumentError, match="key set of Saleor"):
        is_signature_valid(BODY, sign(BODY))
    with pytest.raises(InvalidArgumentError, match="key set of Saleor"):
        is_signature_valid(BODY, sign(BODY), secret_key="")


def test_the_body_must_be_the_bytes_received() -> None:
    with pytest.raises(InvalidArgumentError, match="bytes of the request"):
        is_signature_valid(BODY.decode(), sign(BODY), jwks=KEYS)  # type: ignore[arg-type]


class _Saleor(BaseHTTPRequestHandler):
    """Answers like a Saleor that publishes ``answer`` as its key set."""

    answer: Any = KEYS
    paths: list[str]

    def do_GET(self) -> None:
        self.paths.append(self.path)
        body = json.dumps(self.answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return None


@pytest.fixture
def saleor() -> Iterator[tuple[str, type[_Saleor]]]:
    handler = type("Handler", (_Saleor,), {"paths": []})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", handler
    finally:
        server.shutdown()
        server.server_close()


def test_the_key_set_is_read_from_the_well_known_address(
    saleor: tuple[str, type[_Saleor]],
) -> None:
    address, handler = saleor

    assert fetch_jwks(f"{address}/graphql/") == KEYS
    assert fetch_jwks(address, timeout=5) == KEYS
    assert handler.paths == [JWKS_PATH, JWKS_PATH] == ["/.well-known/jwks.json"] * 2


def test_an_answer_that_is_not_a_key_set_is_an_error(saleor: tuple[str, type[_Saleor]]) -> None:
    address, handler = saleor
    handler.answer = {"errors": ["no"]}

    with pytest.raises(ValueError, match="key set"):
        fetch_jwks(address)


@pytest.mark.parametrize("address", ["file:///etc/passwd", "shop.example.org", "", None])
def test_only_an_http_address_is_read(address: Any) -> None:
    with pytest.raises(InvalidArgumentError, match="must start with https://"):
        fetch_jwks(address)
