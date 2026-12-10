"""What the tests share: the webhooks kept from a real Saleor, and a signer of their own.

The files in ``fixtures/`` are webhooks a Saleor 3.23 with its demo data sent: the headers, the
body exactly as it arrived, and the key set of that instance (``jwks.json``).

The RSA keys below were made for these tests and are used nowhere else.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Final

FIXTURES: Final = Path(__file__).parent / "fixtures"

E: Final = 65537
N: Final = int(
    "c32b7ba1a194cdda1e21e4991c0db9ed84b93a77796f9dc97f9e3e6e6e908142e4db6003ab28a6848f7186da"
    "99fb10140b3bd855ed2421ff26e27104e5c8bf2eaae8928d7be4ce60ec3ffc8d149b4aa3f86419c6aa0b65f7"
    "9142644d747461cf9d93cf6d8bf8a20881115935d2c7963cc43bc21083738fd2f713de0ab700e63d643d104b"
    "21047cc01230a7b4a733f5d3ab940f3b281a272614a6aac36b63ee7410cd6d90f32969f8754b171b71923e4f"
    "0f14c56051b9830017975b9fe670bd1b1629e9b3eab75bdf621c0aee54c1501f31ff5f1d2a73d59f3b172fb8"
    "ebd3cd14805bf205454b688b68da6e53a5020cb1905759321369014e4f347f279ece4067",
    16,
)
D: Final = int(
    "2e906d4abed655d6b861b5bca1e8d4774ab736afd29542bc146a98d2982679f08fd19732c8df45fb528def72"
    "b0522a1fde1e451b1b1d07cf6c63923b6ce75c55b209130e16851c881b5598d7c016dcd40a2b37cb223eddf1"
    "1703141336b99dac7f1808e14607e800c76a70325b3bab288c590590130cbb3fc61b435aa316dfd7527153a3"
    "bc4722a24fa41c4e3dc2ca17b9e4f970bc02d4b30c5f58bce9bd5b905c69ff46fedb6e0cbd58654efe865669"
    "9255e418a35fa9a3bd4253616a198040f45ea589617dd037f96965a06f8cfdc1d07ba69ab2e7d4d31fd4efbe"
    "ab728bf841ecbcf0cadaaccb342db407e329e73b981f033df861ce48045853831e0cb581",
    16,
)
SMALL_N: Final = int(
    "b1f8e537c12202f90d4e490da2772117b57036b57234597cec341baa78ae1378ab5177feac5c4ad03335bbf2"
    "9d90609f1316c956bf4f7f6ffbdf7f86ca88086a849ae2cc93cddab85ebe69cc161f3873f1909454fd7230fa"
    "50558cec5b99d8e2e18868fb899845140a46c582ed20c81bf41c84978c89f98b590e3a86b9bc4707",
    16,
)
SMALL_D: Final = int(
    "27c253eaf5c1946a713789087bc0236b79843d24a203e1ee0f92c08f7ff05bb73c86b1c8fa568ffc1d44a6dd"
    "57a7f67df334c6fc13373e601523e40887dc860c6e6cb1dac053de1ea7f3e5781526486c9aaa8bea2ec6b56f"
    "6babc340d71eaefd2b0c37a564e869f266c7dee382daf25ffc23837747509789abede334b2dc8179",
    16,
)


def fixture(name: str) -> tuple[dict[str, str], bytes]:
    """The headers and the body of a kept webhook."""
    kept = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))

    return kept["headers"], kept["body"].encode("utf-8")


def payload(name: str) -> dict[str, Any]:
    """The decoded body of a kept webhook, amounts as plain floats."""
    decoded: dict[str, Any] = json.loads(fixture(name)[1])

    return decoded


def saleor_jwks() -> dict[str, Any]:
    """The key set of the Saleor that sent the kept webhooks."""
    decoded: dict[str, Any] = json.loads((FIXTURES / "jwks.json").read_text(encoding="utf-8"))

    return decoded


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def jwk(kid: str = "test-key", *, n: int = N) -> dict[str, Any]:
    """The public half of a test key, the way Saleor publishes its own."""
    return {
        "kty": "RSA",
        "key_ops": ["verify"],
        "n": b64url(n.to_bytes((n.bit_length() + 7) // 8, "big")),
        "e": b64url(E.to_bytes(3, "big")),
        "use": "sig",
        "kid": kid,
        "alg": "RS256",
    }


def sign(
    body: bytes,
    *,
    kid: str | None = "test-key",
    n: int = N,
    d: int = D,
    header: dict[str, Any] | None = None,
) -> str:
    """A signature the way Saleor makes it: RS256 over the header, a dot and the body."""
    fields: dict[str, Any] = {"alg": "RS256", "b64": False, "crit": ["b64"], "typ": "JWT"}
    if kid is not None:
        fields["kid"] = kid
    fields.update(header or {})
    fields = {name: value for name, value in fields.items() if value is not None}
    first = b64url(json.dumps(fields, separators=(",", ":"), sort_keys=True).encode())
    if fields.get("b64", True) is False:
        signed = first.encode() + b"." + body
    else:
        signed = first.encode() + b"." + b64url(body).encode()

    size = (n.bit_length() + 7) // 8
    digest_info = bytes.fromhex("3031300d060960864801650304020105000420")
    digest_info += hashlib.sha256(signed).digest()
    block = b"\x00\x01" + b"\xff" * (size - len(digest_info) - 3) + b"\x00" + digest_info
    signature = pow(int.from_bytes(block, "big"), d, n).to_bytes(size, "big")

    return f"{first}..{b64url(signature)}"
