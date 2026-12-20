"""The test key pair of the license tests (part 3 of the open-source release plan).

The tests use their own key pair, not the key of a customer. The public key goes to a
file the store reads; the private key signs the tokens of the tests and stays in the
process. The tests point the store at this key with the settings
``KENWEAVE_LICENSE_PUBLIC_KEY_PATH`` and ``KENWEAVE_LICENSE_KEY``.
"""

import base64
import json
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_private = Ed25519PrivateKey.generate()
PUBLIC_KEY_B64 = base64.b64encode(_private.public_key().public_bytes_raw()).decode()

# The public key in a file the store reads. One file for the whole test process.
_PUBLIC_DIR = Path(tempfile.mkdtemp(prefix="kenweave-license-test-"))
PUBLIC_KEY_FILE = _PUBLIC_DIR / "public_key.txt"
PUBLIC_KEY_FILE.write_text(PUBLIC_KEY_B64 + "\n")


def sign(
    customer="test", plan="test", features=(), agent_keys=None, users=None, end_date="2099-12-31"
) -> str:
    """Make a token the test key signs: the payload and the signature, base64url, a dot."""
    data = {
        "customer": customer,
        "plan": plan,
        "features": list(features),
        "agent_keys": agent_keys,
        "users": users,
        "end_date": end_date,
    }
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    signature = _private.sign(payload)
    encoded_payload = base64.urlsafe_b64encode(payload).decode()
    encoded_signature = base64.urlsafe_b64encode(signature).decode()
    return f"{encoded_payload}.{encoded_signature}"
