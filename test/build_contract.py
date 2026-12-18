"""Exercise the deployed ZIP allowlist against the actual minified distribution."""
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

from deploy.publish import extract_static


class BuildTests(unittest.TestCase):
    def test_dist_round_trip(self):
        source = Path(__file__).parents[1] / "dist"
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in source.rglob("*"):
                archive.write(path, path.relative_to(source))
        with tempfile.TemporaryDirectory() as temp:
            files = extract_static(data.getvalue(), Path(temp))
            for name in files:
                self.assertEqual((Path(temp) / name).read_bytes(), (source / name).read_bytes())
