import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from scripts import update_catalog as catalog


def sample(gender, page):
    return {"total": 2, "limit": 1, "skip": page - 1, "results": [{
        "gender": gender, "type": "top", "drawable": page, "isFresh": True,
        "textures": [{"textureIndex": i, "name": "Ёлка\tсиняя",
                      "imageUrl": catalog.CDN + f"img{i}.webp", "isStateAllowed": i == 0}
                     for i in range(2)]}]}


class CatalogTests(unittest.TestCase):
    def test_quick_daily_and_changed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            read = MagicMock(side_effect=sample)
            catalog.check(root, read)
            self.assertEqual(read.call_count, 4)
            (root / "dist/manifest.json").rename(root / "previous.json")
            read.reset_mock()
            catalog.check(root, read)
            self.assertEqual(read.call_count, 2)
            self.assertFalse((root / "dist/manifest.json").exists())
            state = root / "probe.json"
            saved = json.loads(state.read_bytes())
            saved["day"] = "2000-01-01"
            state.write_text(json.dumps(saved))
            read.reset_mock()
            catalog.check(root, read)
            self.assertEqual(read.call_count, 4)
            self.assertFalse((root / "dist/manifest.json").exists())
            read.reset_mock()
            catalog.check(root, read, force=True)
            self.assertEqual(read.call_count, 4)

            def changed(gender, page):
                data = sample(gender, page)
                if gender == "female" and page == 1:
                    data["results"][0]["textures"][0]["isStateAllowed"] = False
                return data

            read = MagicMock(side_effect=changed)
            catalog.check(root, read)
            self.assertEqual(read.call_count, 4)
            self.assertTrue((root / "dist/manifest.json").exists())
            # A failed publication must not suppress the next scan.
            read.reset_mock()
            catalog.check(root, read)
            self.assertEqual(read.call_count, 4)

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
            self.assertEqual(meta["textures"], 8)
            self.assertIn("Ёлка синяя\x1fimg0.webp\x1f1\x1f0\x1e".encode(), raw)
            (root / "dist/manifest.json").rename(root / "previous.json")
            catalog.build(root, sample)
            self.assertFalse((root / "dist/manifest.json").exists())
            (root / "previous.json").write_text('{"items":10,"body_sha256":"old"}')
            with self.assertRaises(ValueError):
                catalog.build(root, sample)

    def test_count_limits(self):
        for field in ("items", "textures"):
            for count in (91, 90, 89):
                with self.subTest(field=field, count=count), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    old = {"body_sha256": "old", "items": 100 if field == "items" else 50,
                           "textures": 200 if field == "items" else 100}
                    (root / "previous.json").write_text(json.dumps(old))

                    def read(gender, page):
                        total = count if field == "items" else 50
                        size = total // 2 if gender == "male" else total - total // 2
                        data = sample(gender, page)
                        data["total"] = size
                        if field == "textures" and gender == "male" and page <= 100 - count:
                            data["results"][0]["textures"].pop()
                        return data

                    if count == 89:
                        reason = "Item count" if field == "items" else "Texture count"
                        with self.assertRaisesRegex(ValueError, reason):
                            catalog.build(root, read)
                        self.assertFalse((root / "dist").exists())
                    else:
                        catalog.build(root, read)
                        self.assertEqual(json.loads((root / "dist/manifest.json").read_bytes())[field], count)

    def test_legacy_manifest(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "previous.json").write_text('{"items":4,"body_sha256":"old"}')
            catalog.build(root, sample)
            self.assertEqual(json.loads((root / "dist/manifest.json").read_bytes())["textures"], 8)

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
    @patch.object(catalog.time, "sleep")
    def test_retry_after_server_error(self, sleep, request):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            [{"_1": 2}, catalog.ROUTE, {"_3": 4}, "data", {"_5": 6}, "total", 42]
        ).encode()
        request.side_effect = [HTTPError("test", 500, "Server error", {}, None), response]
        self.assertEqual(catalog.fetch("male", 1), {"total": 42})
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once()

    @patch.object(catalog, "urlopen")
    @patch.object(catalog.time, "sleep")
    def test_timeout_limit(self, sleep, request):
        request.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            catalog.fetch("male", 1)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch.object(catalog, "urlopen")
    def test_rate_limit_stops(self, request):
        request.side_effect = HTTPError("test", 429, "Too many requests", {}, None)
        with self.assertRaises(HTTPError):
            catalog.fetch("male", 1)
        request.assert_called_once()
