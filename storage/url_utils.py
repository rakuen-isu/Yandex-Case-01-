import re

from urllib.parse import urlsplit, urlunsplit


def normalize_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Пустой URL")

    url = url.strip()

    if re.search(r"[\s\x00-\x1f\x7f]", url):
        raise ValueError(f"Некорректный URL: {url}")

    parts = urlsplit(url)

    if parts.scheme not in ("http", "https"):
        raise ValueError(f"Некорректный URL: {url}")

    if not parts.hostname:
        raise ValueError(f"Отсутствует домен: {url}")

    if parts.port == 0:
        raise ValueError(f"Некорректный порт: {url}")

    scheme = parts.scheme.lower()
    host = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"

    return urlunsplit((
        scheme,
        host,
        path,
        "",
        "",
    ))