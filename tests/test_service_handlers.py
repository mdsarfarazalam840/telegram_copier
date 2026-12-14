import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "appwrite" / "functions" / "webhook" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import service.handlers as handlers  # noqa: E402


def test_service_handlers_exposes_expected_functions() -> None:
    assert callable(handlers.process_single)
    assert callable(handlers.process_album)
    assert callable(handlers._process_single_impl)


def test_core_imported() -> None:
    assert handlers.core is not None
    assert hasattr(handlers.core, "_copy_single_with_optional_sanitize")
