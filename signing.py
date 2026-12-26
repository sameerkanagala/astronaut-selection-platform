"""Ed25519 signatures for saved runs, so an edited run file can be detected.

The private key lives only in the RUN_SIGNING_KEY environment variable. Public
keys live in signing_keys.json, which is committed, so anyone can check a run:

    python signing.py generate | pbcopy      # new key: private half to clipboard
    python signing.py verify run.json        # check a downloaded run

A valid signature means the holder of the private key signed exactly this
content. It does NOT prove when, that no run was deleted, or that the key's
holder didn't sign something false. Those need an independent party.
"""
import base64
import hashlib
import json
import logging
import os
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (Ed25519PrivateKey,
                                                               Ed25519PublicKey)

log = logging.getLogger(__name__)

KEYS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signing_keys.json")
_CONTEXT = b"astronaut-run-v1\n"  # a signature made for another purpose can't be reused here
_NOT_SIGNED_FIELDS = ("signature", "signature_check")


def _message(run: dict) -> bytes:
    body = {k: v for k, v in run.items() if k not in _NOT_SIGNED_FIELDS}
    return _CONTEXT + json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _public_bytes(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes_raw()


def key_id(public: bytes) -> str:
    return "key-" + hashlib.sha256(public).hexdigest()[:12]


def _public_keys() -> dict:
    try:
        with open(KEYS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def sign(run: dict):
    """The signature record for a run, or None if no usable key is configured."""
    secret = os.environ.get("RUN_SIGNING_KEY", "").strip()
    if not secret:
        return None
    try:
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(secret, validate=True))
    except ValueError:
        # Never log the value itself.
        log.error("RUN_SIGNING_KEY is not a valid Ed25519 key; saving this run unsigned")
        return None
    return {"algorithm": "Ed25519", "key_id": key_id(_public_bytes(key)),
            "value": base64.b64encode(key.sign(_message(run))).decode("ascii")}


def check(run: dict, filename: str = None) -> str:
    """"valid", "invalid", "unknown_key" or "unsigned"."""
    sig = run.get("signature")
    if not sig:
        return "unsigned"
    try:
        public = _public_keys().get(sig["key_id"])
        if public is None:
            return "unknown_key"
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(
            base64.b64decode(sig["value"], validate=True), _message(run))
    except (InvalidSignature, ValueError, KeyError, TypeError, AttributeError):
        return "invalid"
    # A genuine run copied over another run's file is still wrong.
    if filename is not None and run.get("filename") != filename:
        return "invalid"
    return "valid"


def _generate() -> None:
    key = Ed25519PrivateKey.generate()
    public = _public_bytes(key)
    keys = {**_public_keys(), key_id(public): base64.b64encode(public).decode("ascii")}
    if sys.stdout.isatty():
        sys.exit("This prints a secret. Send it to the clipboard instead:\n"
                 "  python signing.py generate | pbcopy")
    with open(KEYS_FILE, "w", encoding="utf-8") as f:
        json.dump(keys, f, indent=2)
        f.write("\n")
    print(base64.b64encode(key.private_bytes_raw()).decode("ascii"), end="")
    print(f"Added {key_id(public)} to signing_keys.json (public, commit it).\n"
          "The private key went to stdout: save it as RUN_SIGNING_KEY in Railway.",
          file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["generate"]:
        _generate()
    elif len(sys.argv) == 3 and sys.argv[1] == "verify":
        with open(sys.argv[2], encoding="utf-8") as f:
            result = check(json.load(f))
        print(result)
        sys.exit(0 if result == "valid" else 1)
    else:
        sys.exit("Usage: python signing.py generate | pbcopy\n"
                 "       python signing.py verify run.json")
