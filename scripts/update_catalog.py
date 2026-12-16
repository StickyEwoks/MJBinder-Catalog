"""Build MJBinder's UTF-8 catalog locally. Publication belongs to the workflow."""
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROUTE = "routes/catalogs/clothes.$gender"
CDN = "https://cdn.majestic-files.net/public/master/static/clothesImages/"


def decode(raw):
    table = json.loads(raw.partition(b"\n")[0])

    @cache
    def resolve(index):
        if index < 0:
            return None
        value = table[index]
        if isinstance(value, dict):
            return {table[int(k[1:])] if k.startswith("_") else k: resolve(v)
                    for k, v in value.items()}
        if isinstance(value, list):
            if value and isinstance(value[0], str):
                return value[1] if value[0] == "D" else None
            return [resolve(v) for v in value]
        return value

    for key, ref in table[0].items():
        if table[int(key[1:])] == ROUTE:
            data = resolve(ref)["data"]
            return data.get("data", data)
    raise ValueError("Missing clothing route")


def fetch(gender, page):
    url = f"https://wiki.majestic-rp.ru/ru/clothes/{gender}.data?page={page}"
    for attempt in range(3):
        try:
            target = url if attempt else url + "&_routes=routes%2Fcatalogs%2Fclothes.%24gender"
            req = Request(target, headers={"User-Agent": "MJBinder-Catalog/1.0"})
            with urlopen(req, timeout=30) as response:
                return decode(response.read())
        except HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
        except (URLError, TimeoutError, ValueError, KeyError, IndexError):
            if attempt == 2:
                raise
        time.sleep(3 * (attempt + 1))


def number(value):
    if not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError("Invalid catalog number")
    return int(value)


def flag(value):
    if value not in (True, False, 0, 1):
        raise ValueError("Invalid catalog flag")
    return str(int(value))


def rows(read=fetch):
    for gender in ("male", "female"):
        seen = set()
        offset = 0
        page = 1
        while True:
            data = read(gender, page)
            if page == 1:
                total, limit = number(data["total"]), number(data["limit"])
            items = data["results"]
            if (not total or not limit or number(data["skip"]) != offset
                    or number(data["total"]) != total or number(data["limit"]) != limit
                    or len(items) != min(limit, total - offset)):
                raise ValueError(f"Incomplete {gender} page {page}")
            emitted = 0
            for item in items:
                kind, index = item["type"], number(item["drawable"])
                if (item["gender"] != gender or not re.fullmatch(r"[A-Za-z0-9_-]+", kind)
                        or (kind, index) in seen):
                    raise ValueError(f"Invalid or duplicate item {gender}/{kind}/{index}")
                seen.add((kind, index))
                colors = {}
                for texture in item["textures"]:
                    image = texture["imageUrl"].removeprefix(CDN)
                    color = number(texture["textureIndex"])
                    if color in colors or not re.fullmatch(r"[\w.-]+\.webp", image, re.ASCII | re.I):
                        raise ValueError("Invalid or duplicate texture")
                    name = re.sub(r"[\x00-\x1f]", " ", texture.get("name") or "").strip()
                    colors[color] = "\x1f".join((name, image, flag(texture["isStateAllowed"]), str(color)))
                if colors:
                    emitted += 1
                    yield "\t".join((gender[0], kind, str(index), flag(item["isFresh"]),
                                     "\x1e".join(colors.values())))
            if not emitted:
                raise ValueError("Page without textures")
            offset += len(items)
            if offset == total:
                break
            page += 1


def build(directory, read=fetch):
    lines = list(rows(read))
    body = "\n".join(lines).encode()
    # Each row starts with one texture, then one separator per extra texture.
    textures = len(lines) + body.count(b"\x1e")
    digest = hashlib.sha256(body).hexdigest()
    previous = directory / "previous.json"
    if previous.exists():
        old = json.loads(previous.read_bytes())
        if old["body_sha256"] == digest:
            print("Catalog unchanged")
            return
        if len(lines) * 10 < old["items"] * 9:
            raise ValueError("Item count dropped by more than 10%, inspect the source")
        if "textures" in old and textures * 10 < old["textures"] * 9:
            raise ValueError("Texture count dropped by more than 10%, inspect the source")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    raw = stamp.encode() + b"\n" + body
    manifest = {"schema": 1, "tag": "catalog-" + stamp, "items": len(lines), "textures": textures,
                "body_sha256": digest, "sha256": hashlib.sha256(raw).hexdigest()}
    out = directory / "dist"
    out.mkdir(exist_ok=True)
    (out / "catalog.txt").write_bytes(raw)
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    print(f"Built {len(lines)} items")


if __name__ == "__main__":
    build(Path.cwd())
