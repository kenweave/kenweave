"""Make the key pair of the people-requester plugin (the key-kind plan, part 3).

Usage: python make_keypair.py <path of the private key file>

The script writes the private key, the base64 of the raw Ed25519 key, to the file
with the mode 600, and prints the public key, the base64 of the raw public key, to
the terminal.

Give the public key to the store with:

    keys requester-key <key> <public key>

and give the bot the path of the private key file in the config of the plugin,
under plugins.entries.people-requester.settings.private_key.
"""

import base64
import os
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python make_keypair.py <path of the private key file>", file=sys.stderr)
        return 2
    path = sys.argv[1]
    private = Ed25519PrivateKey.generate()
    private_b64 = base64.b64encode(private.private_bytes_raw()).decode("ascii")
    public_b64 = base64.b64encode(private.public_key().public_bytes_raw()).decode("ascii")
    with open(path, "w") as f:
        f.write(private_b64)
    # The private key holds the identity of the bot; the mode 600 keeps it for the
    # owner of the file.
    os.chmod(path, 0o600)
    print(public_b64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
