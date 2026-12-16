import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import update_catalog as catalog


def sample(gender, page):
    return {"total": 2, "limit": 1, "skip": page - 1, "results": [{
        "gender": gender, "type": "top", "drawable": page, "isFresh": True,
        "textures": [{"textureIndex": i, "name": "Ёлка\tсиняя",
                      "imageUrl": catalog.CDN + f"img{i}.webp", "isStateAllowed": i == 0}
                     for i in range(2)]}]}


class CatalogTests(unittest.TestCase):
    def test_stream(self):
        table = [{"_1": 2}, catalog.ROUTE, {"_3": 4}, "data", {"_5": 6}, "results", [7], {"_8": 9}, "id", 42]
        self.assertEqual(catalog.decode(json.dumps(table).encode() + b"\nextra"), {"results": [{"id": 42}]})

    def test_build(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog.build(root, sample)
            raw = (root / "dist/catalog.txt").read_bytes()
            meta = json.loads((root / "dist/manifest.json").read_bytes())
            self.assertEqual(meta["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(meta["items"], 4)
            self.assertIn("Ёлка синяя\x1fimg0.webp\x1f1\x1f0\x1e".encode(), raw)
            (root / "dist/manifest.json").rename(root / "previous.json")
            catalog.build(root, sample)
            self.assertFalse((root / "dist/manifest.json").exists())
            (root / "previous.json").write_text('{"items":10,"body_sha256":"old"}')
            with self.assertRaises(ValueError):
                catalog.build(root, sample)

    def test_reject_bad_data(self):
        for change in (lambda d: d.update(skip=9), lambda d: d.update(results=[]),
                       lambda d: d["results"][0].update(drawable=1),
                       lambda d: d["results"][0]["textures"][0].update(imageUrl="../x.webp"),
                       lambda d: d["results"][0]["textures"][0].update(textureIndex=1)):
            def broken(gender, page):
                data = sample(gender, page)
                change(data)
                return data
            with self.assertRaises(ValueError):
                list(catalog.rows(broken))

    @patch.object(catalog, "urlopen")
    def test_rate_limit_stops(self, request):
        request.side_effect = HTTPError("test", 429, "Too many requests", {}, None)
        with self.assertRaises(HTTPError):
            catalog.fetch("male", 1)
        request.assert_called_once()
