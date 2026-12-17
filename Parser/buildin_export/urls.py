"""Разбор адресов Buildin.ai и безопасные имена файлов.

Модуль не зависит от сети: здесь только проверка URL, извлечение UUID страницы
и нормализация имён для файловой системы.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import unicodedata
from dataclasses import dataclass
from typing import Optional
from urllib.parse import unquote, urlsplit, urlunsplit

UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
BUILDIN_SUFFIX = ".buildin.ai"
BUILDIN_HOST = "buildin.ai"
ALLOWED_LINK_SCHEMES = {"http", "https", "mailto", "tel"}


class UrlError(ValueError):
    """Пользователь ввёл адрес, который мы не можем разобрать."""


@dataclass(frozen=True)
class BuildinUrl:
    """Нормализованная ссылка на публичную страницу Buildin."""

    page_id: str
    url: str
    host: str

    def for_page(self, page_id: str) -> str:
        """Вернуть ссылку на другую страницу того же пространства/шаблона URL."""
        page_id = page_id.lower()
        if page_id == self.page_id:
            return self.url
        return _replace_uuid(self.url, self.page_id, page_id)


def is_buildin_host(hostname: Optional[str]) -> bool:
    if not hostname:
        return False
    host = hostname.rstrip(".").lower()
    return host == BUILDIN_HOST or host.endswith(BUILDIN_SUFFIX)


def normalize_input_url(value: str) -> BuildinUrl:
    """Принимает ссылку Buildin.ai (или «голый» UUID) и возвращает BuildinUrl.

    Поддерживаются стандартные ссылки шаринга, например
    https://buildin.ai/online-edu/share/<uuid> и https://buildin.ai/share/<uuid>.
    """
    if not isinstance(value, str):
        raise UrlError("Вставьте ссылку на страницу Buildin.ai.")
    raw = value.strip()
    if not raw:
        raise UrlError("Вставьте ссылку на страницу Buildin.ai.")

    if len(raw) == 36 and UUID_RE.fullmatch(raw):
        page_id = raw.lower()
        url = "https://buildin.ai/share/" + page_id
        return BuildinUrl(page_id=page_id, url=url, host=BUILDIN_HOST)

    if "://" not in raw:
        raw = "https://" + raw

    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise UrlError("Не удалось разобрать ссылку. Проверьте её формат.") from exc

    if parts.scheme.lower() not in {"http", "https"}:
        raise UrlError("Поддерживаются только HTTP/HTTPS-ссылки Buildin.ai.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not is_buildin_host(host):
        raise UrlError("Это не ссылка на Buildin.ai. Нужен адрес вида https://buildin.ai/…/share/<id>.")

    path_id = UUID_RE.search(unquote(parts.path))
    query_id = UUID_RE.search(unquote(parts.query + " " + parts.fragment))
    found = path_id or query_id
    if not found:
        raise UrlError(
            "В ссылке не найден идентификатор страницы (UUID). "
            "Нужна ссылка вида https://buildin.ai/…/share/<id>."
        )

    page_id = found.group(0).lower()
    # Фрагмент и учётные query-параметры вводимого адреса сохраняем: по ним
    # Buildin иногда выдаёт доступ к закрытой по паролю публикации.
    # UUID нормализуем к нижнему регистру прямо в URL: иначе for_page() не
    # найдёт исходный идентификатор, если пользователь вставил его в верхнем регистре.
    path_canon = parts.path.replace(found.group(0), page_id)
    query_canon = parts.query.replace(found.group(0), page_id)
    url = urlunsplit((parts.scheme.lower(), parts.netloc, path_canon, query_canon, ""))
    return BuildinUrl(page_id=page_id, url=url, host=host)


def _replace_uuid(url: str, old_id: str, new_id: str) -> str:
    """Заменить UUID в ссылке, сохранив путь, query и схему."""
    parts = urlsplit(url)
    path = parts.path.replace(old_id, new_id)
    query = parts.query.replace(old_id, new_id)
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


def page_id_from_link(url: object) -> Optional[str]:
    """Извлечь UUID страницы из внутренней ссылки Buildin (или вернуть None)."""
    if not isinstance(url, str):
        return None
    candidate = _first_url_token(url)
    if not candidate:
        return None
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    if not is_buildin_host((parts.hostname or "").rstrip(".")):
        return None
    found = UUID_RE.search(unquote(parts.path)) or UUID_RE.search(
        unquote(parts.query + " " + parts.fragment)
    )
    return found.group(0).lower() if found else None


def _first_url_token(url: str) -> str:
    """Buildin иногда кладёт в ссылку подпись через пробел — берём только URL."""
    text = url.strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        if parts.scheme in {"http", "https"}:
            # В path/query не должно быть пробелов; всё после первого пробела —
            # случайно вклеенный заголовок страницы.
            return text.split()[0].rstrip(").,;>\"'")
    except ValueError:
        pass
    return text


def is_safe_link(url: object) -> bool:
    """Разрешаем только безопасные схемы для ссылок в Markdown."""
    if not isinstance(url, str):
        return False
    candidate = _first_url_token(url)
    if not candidate:
        return False
    if candidate.startswith(("#", "/", "./", "../")):
        return True
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return False
    return parts.scheme.lower() in ALLOWED_LINK_SCHEMES


def is_public_http_url(url: object) -> bool:
    """Грубая проверка до сетевого запроса: http(s) и не локальный хост."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        return False
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        return _ip_is_public(ip)
    except ValueError:
        return True


_NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_public_http_url(url: str) -> None:
    """Полная проверка URL перед скачиванием: включая DNS-резолвинг.

    Не даёт странице-источнику заставить сервис качать файлы с localhost или
    из внутренней сети (на случай запуска не только на 127.0.0.1).
    """
    if not is_public_http_url(url):
        raise ValueError("Недопустимый адрес вложения.")
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("Не удалось найти сервер вложения по DNS.") from exc
    if not infos:
        raise ValueError("Не удалось найти сервер вложения по DNS.")
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError:
            raise ValueError("Некорректный IP-адрес сервера вложения.")
        if _ip_is_public(ip):
            continue
        # NAT64 (64:ff9b::/96) на хостах без native IPv6: адрес помечен
        # как reserved, но ведёт к публичному IPv4, зашитому в последних 32 битах.
        if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_NETWORK:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            if _ip_is_public(embedded):
                continue
        raise ValueError("Адрес вложения ведёт во внутреннюю сеть.")


def slugify_title(value: str, max_len: int = 44) -> str:
    """Безопасное имя папки/файла с сохранением кириллицы."""
    text = unicodedata.normalize("NFKC", value or "").strip().lower()
    text = text.replace("ё", "е")
    # Убираем управляющие символы и запрещённые в Windows символы.
    text = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]+', " ", text)
    text = re.sub(r"\s+", "-", text)
    text = re.sub(r"[^\w.\-]+", "-", text, flags=re.UNICODE)
    text = re.sub(r"[-_.]{2,}", "-", text).strip("-._")
    if len(text) > max_len:
        text = text[:max_len].rstrip("-._")
        if not text:
            text = "page"
    return text or "page"


def asset_file_name(original_name: str, block_id: str, fallback_ext: str = "") -> str:
    """Собрать безопасное уникальное имя вложения: <имя>--<id8>.<ext>."""
    name = unquote((original_name or "").split("?")[0].split("#")[0])
    name = name.replace("\\", "/").rstrip("/").split("/")[-1] or ""
    # В ossName пробелы иногда записаны как '+'.
    name = name.replace("+", " ")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    ext = re.sub(r"[^a-zA-Z0-9]", "", ext).lower()[:8]
    if not ext:
        ext = re.sub(r"[^a-zA-Z0-9]", "", fallback_ext or "").lower()[:8]
    stem = slugify_title(stem, 42)
    if not dot and not ext:
        stem = slugify_title(name, 42)
    suffix = re.sub(r"[^a-f0-9]", "", (block_id or "asset").lower())[:8] or "asset"
    return f"{stem}--{suffix}" + (f".{ext}" if ext else "")