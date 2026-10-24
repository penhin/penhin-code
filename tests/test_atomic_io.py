import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.infrastructure import atomic_io


def test_atomic_write_cleans_temp_file_on_replace_failure() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "target.txt"

        with patch.object(Path, "replace", side_effect=OSError("replace failed")):
            try:
                atomic_io.atomic_write_text(path, "content")
            except OSError:
                pass
            else:
                raise AssertionError("expected replace failure")

        assert not list(path.parent.glob(".target.txt.*.tmp"))
        assert not path.exists()
