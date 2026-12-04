import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session", autouse=True)
def generate_stubs():
    """Régénère toujours les stubs gRPC à partir de protos/tunihara.proto (rapide)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_proto.py")], check=True)
