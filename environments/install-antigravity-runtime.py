"""Include the same pinned SDK's native ARM harness for ARM Docker hosts.

The science environment/validator remain amd64. The SDK's static ARM executable
can run natively on ARM kernels, avoiding a crash in amd64 CPU emulation.
"""

import hashlib
import io
import os
import zipfile
from pathlib import Path
from urllib.request import urlopen

URL = "https://files.pythonhosted.org/packages/3d/2b/8ae68143e638cd7ac4db9824cc9b0fb6036b2ad92f8a15c4467602d53dfd/google_antigravity-0.1.24-py3-none-manylinux_2_17_aarch64.musllinux_1_1_aarch64.whl"
SHA256 = "55c95c04b00c417667d37a000931638c23479d0f1fa0fbe6e89abb8c60057cda"

with urlopen(URL, timeout=120) as response:
    archive = response.read(100 * 1024**2)
if hashlib.sha256(archive).hexdigest() != SHA256:
    raise ValueError("Antigravity ARM wheel checksum mismatch")
with zipfile.ZipFile(io.BytesIO(archive)) as wheel:
    data = wheel.read("google/antigravity/bin/localharness")
target = Path("/opt/antigravity-runtime/linux-aarch64/localharness")
target.parent.mkdir(parents=True, exist_ok=True)
target.write_bytes(data)
os.chmod(target, 0o755)
