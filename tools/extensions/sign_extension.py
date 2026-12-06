"""Sign an official extension folder. Run from the Trigami repo with its Python:

    python tools/extensions/sign_extension.py <extension folder> <private-jwk-file>

Writes <folder>/trigami-extension.sig. The private key is read from a FILE you name (made by
tools/licensing/gen_keys.mjs) and is never printed. Any change to the folder after signing breaks the signature.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from trigami.extensions.discover import _folder_parts, digest_of  # noqa: E402
from trigami.extensions.signing import SIG_NAME, sign_digest  # noqa: E402
from trigami.licensing.token import b64u_decode  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    folder, keyfile = Path(argv[0]), Path(argv[1])
    jwk = json.loads(keyfile.read_text(encoding="utf-8"))
    key = Ed25519PrivateKey.from_private_bytes(b64u_decode(jwk["d"]))
    digest = digest_of(_folder_parts(folder))
    (folder / SIG_NAME).write_text(sign_digest(digest, key), encoding="utf-8")
    print(f"signed {folder} (digest {digest[:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
