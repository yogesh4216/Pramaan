"""Hash-chained, Ed25519-signed audit receipts.

Every decision Pramaan makes is appended as a receipt:

    hash_n = SHA-256( canonical_json({ prev_hash: hash_{n-1}, mandate_hash, body }) )
    sig_n  = Ed25519_sign(signing_key, hash_n)

Altering any field of any receipt breaks its own hash, and every later
`prev_hash` link, so tampering is detectable by anyone holding the public key.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import os
import threading

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .util import iso, sha256_hex, utcnow

GENESIS = "0" * 64


class Signer:
    """Holds the Pramaan Ed25519 key. Set PRAMAAN_SIGNING_KEY for a stable key across
    restarts: either a base64 32-byte seed, or any secret string (hashed into a seed).
    Unset → an ephemeral key is generated (receipts stop verifying after a restart).
    Production: keep this key in a KMS/HSM instead of an environment variable."""

    def __init__(self) -> None:
        secret = os.getenv("PRAMAAN_SIGNING_KEY", "").strip()
        if secret:
            self._key = Ed25519PrivateKey.from_private_bytes(_seed_from(secret))
            self.ephemeral = False
        else:
            self._key = Ed25519PrivateKey.generate()
            self.ephemeral = True
        self.public_key: Ed25519PublicKey = self._key.public_key()
        raw = self.public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.public_key_b64 = base64.b64encode(raw).decode()
        self.key_id = "pk_" + sha256_hex(raw)[:16]

    def sign_hex(self, digest_hex: str) -> str:
        return self._key.sign(bytes.fromhex(digest_hex)).hex()

    def verify_hex(self, digest_hex: str, sig_hex: str) -> bool:
        try:
            self.public_key.verify(bytes.fromhex(sig_hex), bytes.fromhex(digest_hex))
            return True
        except (InvalidSignature, ValueError):
            return False


def _seed_from(secret: str) -> bytes:
    try:
        raw = base64.b64decode(secret, validate=True)
        if len(raw) == 32:
            return raw
    except (binascii.Error, ValueError):
        pass
    return hashlib.sha256(b"pramaan-signing-key/v1:" + secret.encode("utf-8")).digest()


def receipt_hash(prev_hash: str, mandate_hash: str, body: dict) -> str:
    return sha256_hex({"prev_hash": prev_hash, "mandate_hash": mandate_hash, "body": body})


class Ledger:
    def __init__(self, signer: Signer) -> None:
        self.signer = signer
        self._lock = threading.Lock()
        self._receipts: list[dict] = []
        self._pristine: dict[int, dict] = {}  # demo-only: lets /demo/tamper be undone

    def append(self, mandate_hash: str, body: dict) -> dict:
        with self._lock:
            index = len(self._receipts)
            prev = self._receipts[-1]["hash"] if self._receipts else GENESIS
            body = {**body, "index": index, "timestamp": iso(utcnow())}
            h = receipt_hash(prev, mandate_hash, body)
            receipt = {
                "index": index,
                "prev_hash": prev,
                "mandate_hash": mandate_hash,
                "body": body,
                "hash": h,
                "signature": self.signer.sign_hex(h),
                "key_id": self.signer.key_id,
                "alg": "Ed25519/SHA-256",
            }
            self._receipts.append(receipt)
            return copy.deepcopy(receipt)

    def all(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._receipts)

    def get(self, index: int) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._receipts[index]) if 0 <= index < len(self._receipts) else None

    def verify(self) -> dict:
        """Recompute every hash, check every link and signature."""
        with self._lock:
            receipts = copy.deepcopy(self._receipts)
        problems = []
        prev = GENESIS
        for r in receipts:
            i = r["index"]
            if r["prev_hash"] != prev:
                problems.append({"index": i, "error": "prev_hash link broken (an earlier receipt was altered or removed)"})
            recomputed = receipt_hash(r["prev_hash"], r["mandate_hash"], r["body"])
            if recomputed != r["hash"]:
                problems.append({"index": i, "error": "content does not match its hash (receipt was altered)",
                                 "stored_hash": r["hash"], "recomputed_hash": recomputed})
            if not self.signer.verify_hex(r["hash"], r["signature"]):
                problems.append({"index": i, "error": "Ed25519 signature invalid"})
            prev = r["hash"]
        return {
            "valid": not problems,
            "length": len(receipts),
            "head": receipts[-1]["hash"] if receipts else GENESIS,
            "first_broken_index": problems[0]["index"] if problems else None,
            "problems": problems,
            "public_key": self.signer.public_key_b64,
            "key_id": self.signer.key_id,
        }

    # ---- demo helpers (tamper / restore) ----
    def tamper(self, index: int | None = None) -> dict | None:
        """Silently rewrite a receipt the way an insider might (e.g. hide a BLOCK)."""
        with self._lock:
            if not self._receipts:
                return None
            if index is None:
                blocked = [r for r in self._receipts if r["body"].get("decision") == "BLOCK"]
                target = blocked[0] if blocked else self._receipts[0]
                index = target["index"]
            r = self._receipts[index]
            self._pristine.setdefault(index, copy.deepcopy(r))
            r["body"]["decision"] = "ALLOW"
            r["body"]["note"] = "edited by insider"
            return {"index": index, "changed": {"decision": "ALLOW", "note": "edited by insider"}}

    def restore(self) -> int:
        with self._lock:
            n = len(self._pristine)
            for i, original in self._pristine.items():
                if i < len(self._receipts):
                    self._receipts[i] = original
            self._pristine.clear()
            return n

    def reset(self) -> None:
        with self._lock:
            self._receipts.clear()
            self._pristine.clear()
