import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from samples.generate_samples import generate_all  # noqa: E402


@pytest.fixture(scope="session")
def samples_dir(tmp_path_factory):
    """Fresh copy of the fictional sample PDFs + answer keys for each test session."""
    base = tmp_path_factory.mktemp("samples")
    generate_all(base)
    return base
