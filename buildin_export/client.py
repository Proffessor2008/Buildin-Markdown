"""HTTP-клиент к публичному JSON API Buildin.ai.

Публичные страницы Buildin получают данные через `/api/docs/<uuid>`.
Клиент не использует браузер, cookie или авторизацию: он работает только с
публично опубликованными страницами.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from .urls import assert_public_http_url

DEFAULT_API_BASE = os.environ.get("BUILDIN_API_BASE", "https://buildin.ai/api").rstrip("/")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
API_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "x-product": "buildin",
    "x-app-origin": "web",
    "x-platform": "web-cookie",
    "Origin": "https://buildin.ai",
    "Referer": "https://buildin.ai/",
}


class BuildinError(RuntimeError):
    """Ошибка обращения к API Buildin с человекочитаемым сообщением."""

    def __init__(self, message: str, *, kind: str = "api", status: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.status = status


class AssetDownloadError(RuntimeError):
    """Не удалось скачать вложение."""


class AssetTooLargeError(AssetDownloadError):
    """Вложение превышает заданный лимит."""


def _translate_http_error(status: int, raw: bytes, content_type: str = "") -> BuildinError:
    message = ""
    code = None
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(payload, dict):
            code = payload.get("code")
            message = str(payload.get("message") or payload.get("msg") or "")
    except (ValueError, TypeError):
        pass

    if status in (401, 403) or code in ("credentials_required", "unauthorized", "forbidden"):
        return BuildinError(
            "Страница не опубликована публично или требует входа в аккаунт Buildin.",
            kind="auth",
            status=status,
        )
    if status == 404:
        return BuildinError("Страница Buildin не найдена. Проверьте ссылку.", kind="not_found", status=status)
    if status == 429:
        return BuildinError("Buildin временно ограничил частоту запросов. Попробуйте ещё раз позже.", kind="rate", status=status)
    if status >= 500:
        return BuildinError(f"Сервис Buildin временно недоступен (HTTP {status}). Попробуйте позже.", kind="server", status=status)
    detail = f" ({message})" if message else ""
    return BuildinError(f"Buildin отклонил запрос: HTTP {status}{detail}.", kind="api", status=status)


def _payload_error(payload: Any) -> BuildinError:
    code = payload.get("code") if isinstance(payload, dict) else None
    message = ""
    if isinstance(payload, dict):
        message = str(payload.get("message") or payload.get("msg") or "")
    if code in ("credentials_required", "unauthorized", "forbidden") or code in (401, 403):
        return BuildinError(
            "Страница не опубликована публично или требует входа в аккаунт Buildin.",
            kind="auth",
        )
    if code in (404, "not_found"):
        return BuildinError("Страница Buildin не найдена. Проверьте ссылку.", kind="not_found")
    detail = f": {message}" if message else f" (код {code})"
    return BuildinError("Buildin не отдал данные страницы" + detail + ".", kind="api")


class BuildinClient:
    """Небольшой синхронный клиент внутреннего публичного API Buildin."""

    def __init__(
        self,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 45.0,
        min_interval: float = 0.07,
        retries: int = 3,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.min_interval = min_interval
        self.retries = max(1, retries)
        self._last_request = 0.0

    # ------------------------------------------------------------------ HTTP
    def _wait_turn(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _request_json(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        url = path if path.startswith("http") else self.api_base + "/" + path.lstrip("/")
        data = None
        headers = dict(API_HEADERS)
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        last_error: Optional[BuildinError] = None
        for attempt in range(self.retries):
            self._wait_turn()
            try:
                request = Request(url, data=data, headers=headers, method=method)
                with urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                    content_type = response.headers.get("content-type", "")
            except HTTPError as exc:
                raw = exc.read() if hasattr(exc, "read") else b""
                last_error = _translate_http_error(exc.code, raw, exc.headers.get("content-type", "") if exc.headers else "")
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(0.8 * (2 ** attempt))
                    continue
                raise last_error from None
            except (URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = BuildinError(
                    "Не удалось связаться с Buildin.ai. Проверьте интернет-соединение и повторите попытку.",
                    kind="network",
                )
                if attempt < self.retries - 1:
                    time.sleep(0.8 * (2 ** attempt))
                    continue
                raise last_error from exc

            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                snippet = raw[:250].decode("utf-8", errors="replace").lower()
                if "text/html" in content_type.lower() or "<!doctype html" in snippet or "<html" in snippet:
                    raise BuildinError(
                        "Buildin вернул HTML вместо данных. Возможно, API изменился или страница недоступна.",
                        kind="bad_response",
                    )
                raise BuildinError("Buildin вернул ответ в неожиданном формате.", kind="bad_response")
            return payload

        raise last_error or BuildinError("Не удалось выполнить запрос к Buildin.", kind="network")

    # ------------------------------------------------------------- documents
    def fetch_document(self, doc_id: str) -> dict:
        """Вернуть `data` документа: blocks, collectionViews, comments и т.д."""
        payload = self._request_json("GET", f"docs/{doc_id}")
        if not isinstance(payload, dict):
            raise BuildinError("Buildin вернул документ в неожиданном формате.", kind="bad_response")
        if payload.get("code") != 200:
            raise _payload_error(payload)
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("blocks"), dict):
            raise BuildinError("Buildin вернул документ без данных блоков.", kind="bad_response")
        if doc_id not in data["blocks"]:
            raise BuildinError("Страница не найдена внутри ответа Buildin.", kind="not_found")
        return data

    def fetch_public_data(self, doc_id: str) -> dict:
        """Необязательные публичные метаданные пространства (может не быть)."""
        try:
            payload = self._request_json("GET", f"docs/{doc_id}/publicData")
        except BuildinError:
            return {}
        if isinstance(payload, dict) and payload.get("code") == 200 and isinstance(payload.get("data"), dict):
            return payload["data"]
        return {}

    # ----------------------------------------------------------------- files
    def create_urls(self, batch: Iterable[dict]) -> list[Optional[str]]:
        """Получить временные подписанные URL для внутренних файлов Buildin.

        Каждый элемент batch: {"blockId": "...", "ossName": "s3/..."}.
        Возвращает список строк/None в том же порядке.
        """
        items = list(batch)
        if not items:
            return []
        result: list[Optional[str]] = []
        chunk_size = 30
        for start in range(0, len(items), chunk_size):
            chunk = items[start : start + chunk_size]
            try:
                result.extend(self._create_urls_chunk(chunk))
            except BuildinError as exc:
                # Если весь батч не принят (например, из-за одного битого
                # ossName), пробуем по одному. Сетевые/авторизационные ошибки
                # не имеет смысла умножать на число файлов.
                if exc.kind in {"auth", "network", "rate", "server"} or len(chunk) == 1:
                    result.extend([None] * len(chunk))
                    continue
                for one in chunk:
                    try:
                        one_res = self._create_urls_chunk([one])
                        result.append(one_res[0] if one_res else None)
                    except BuildinError:
                        result.append(None)
        return result

    def _create_urls_chunk(self, chunk: list[dict]) -> list[Optional[str]]:
        payload = self._request_json("POST", "file/create_urls", {"batch": chunk})
        if not isinstance(payload, dict):
            raise BuildinError("Buildin вернул неожиданный ответ при подписи файла.", kind="bad_response")
        if payload.get("code") != 200:
            raise _payload_error(payload)
        data = payload.get("data")
        if data is None:
            return [None] * len(chunk)
        if not isinstance(data, list) or len(data) != len(chunk):
            raise BuildinError("Buildin вернул неполный список ссылок на файлы.", kind="bad_response")
        urls: list[Optional[str]] = []
        for item in data:
            if isinstance(item, str) and item:
                urls.append(item)
            elif isinstance(item, dict) and isinstance(item.get("url"), str) and item.get("url"):
                urls.append(item["url"])
            else:
                urls.append(None)
        return urls


class _NoRedirect(HTTPRedirectHandler):
    """Не следуем редиректам автоматически, чтобы проверять каждый hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def download_file(url: str, destination: Path | str, max_bytes: int, *, timeout: float = 70.0) -> int:
    """Скачать публичный файл, не превышая max_bytes. Возвращает размер в байтах.

    Проверяет каждый URL (включая редиректы) перед обращением: только http(s)
    и только публичные IP-адреса. Это защищает локальный сервис от SSRF через
    ссылки из спарсенной страницы.
    """
    if max_bytes <= 0:
        raise AssetTooLargeError("Скачивание вложений отключено лимитом.")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    opener = build_opener(_NoRedirect())

    current = url.strip()
    for hop in range(6):
        try:
            assert_public_http_url(current)
        except ValueError as exc:
            raise AssetDownloadError(str(exc)) from exc
        request = Request(
            current,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*,*/*;q=0.8",
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                "Referer": "https://buildin.ai/",
            },
        )
        try:
            response = opener.open(request, timeout=timeout)
        except HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location") if exc.headers else None
                exc.close()
                if not location:
                    raise AssetDownloadError("Редирект без адреса назначения.") from None
                current = urljoin(current, location)
                continue
            exc.close()
            raise AssetDownloadError(f"Сервер вложения ответил HTTP {exc.code}.") from None
        except (URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise AssetDownloadError("Не удалось подключиться к серверу вложения.") from exc

        try:
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise AssetTooLargeError("Файл больше заданного лимита.")
            total = 0
            try:
                with open(part, "wb") as handle:
                    while True:
                        piece = response.read(64 * 1024)
                        if not piece:
                            break
                        total += len(piece)
                        if total > max_bytes:
                            raise AssetTooLargeError("Файл больше заданного лимита.")
                        handle.write(piece)
            except AssetTooLargeError:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            if total == 0:
                raise AssetDownloadError("Сервер вернул пустой файл.")
            os.replace(part, destination)
            return total
        except AssetDownloadError:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        except OSError as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise AssetDownloadError(f"Ошибка записи файла: {exc}") from exc
        finally:
            response.close()

    raise AssetDownloadError("Слишком много редиректов при скачивании вложения.")