"""Встроенный веб-сервер Buildin → Markdown (только стандартная библиотека).

Запуск:
    python -m buildin_export serve
    python run.py
"""

from __future__ import annotations

import json
import mimetypes
import posixpath
import re
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import __version__
from .exporter import ExportOptions
from .jobs import JobManager
from .urls import UrlError, normalize_input_url

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "styles.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml",
    "vendor/marked.umd.js": "text/javascript; charset=utf-8",
    "vendor/purify.min.js": "text/javascript; charset=utf-8",
}
MAX_REQUEST_BYTES = 1024 * 1024


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "bad_request") -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


class AppHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], manager: JobManager) -> None:
        self.manager = manager
        super().__init__(server_address, RequestHandler)


def _iso_now() -> str:
    from .exporter import _utc_now

    return _utc_now()


def _safe_static_path(relative: str) -> Optional[Path]:
    if relative not in STATIC_FILES:
        return None
    path = (WEB_DIR / relative).resolve()
    if not path.is_file():
        return None
    return path


def _resolve_export_file(export_dir: Path, relative: str) -> Optional[Path]:
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        return None
    # В URL-пути всегда прямой слеш; обратный слеш запрещаем как признак обхода.
    if "\\" in relative or relative.startswith("/"):
        return None
    normalized = posixpath.normpath(relative)
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        return None
    root = export_dir.resolve()
    target = (export_dir / normalized).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if not target.is_file():
        return None
    return target


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BuildinMarkdownExporter/" + __version__

    @property
    def manager(self) -> JobManager:
        return self.server.manager  # type: ignore[attr-defined]

    # ------------------------------------------------------------- plumbing
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Тихий лог: ошибки обработчиков печатаем отдельно.
        return

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, status: int, message: str, code: str = "error") -> None:
        self._json(status, {"error": {"code": code, "message": message}})

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        *,
        status: int = 200,
        cache: str = "no-store",
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_asset_file(self, path: Path, *, download: bool = False, filename: str = "") -> None:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() in {".md", ".markdown", ".txt", ".json"} and "charset" not in content_type:
            content_type += "; charset=utf-8"
        extra: dict[str, str] = {}
        if download:
            download_name = filename or path.name
            extra["Content-Disposition"] = _content_disposition(download_name)
        self._send_bytes(path.read_bytes(), content_type, cache="private, max-age=60", extra_headers=extra)

    # ------------------------------------------------------------- routes
    def do_GET(self) -> None:  # noqa: N802
        try:
            self._handle_get()
        except ApiError as exc:
            self._error(exc.status, exc.message, exc.code)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._error(500, "Внутренняя ошибка сервера.")
            except Exception:
                pass

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._handle_post()
        except ApiError as exc:
            self._error(exc.status, exc.message, exc.code)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._error(500, "Внутренняя ошибка сервера.")
            except Exception:
                pass

    def _handle_get(self) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)

        if path in {"/", "/index.html"}:
            index = WEB_DIR / "index.html"
            if not index.is_file():
                raise ApiError(500, "Не найден интерфейс приложения (web/index.html).", "no_ui")
            self._send_bytes(
                index.read_bytes(),
                "text/html; charset=utf-8",
                extra_headers={
                    "Content-Security-Policy": (
                        "default-src 'self'; img-src 'self' data: blob: https: http:; style-src 'self'; "
                        "script-src 'self'; connect-src 'self'; font-src 'self'; "
                        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
                    ),
                    "Referrer-Policy": "no-referrer",
                },
            )
            return

        if path.startswith("/static/"):
            name = path[len("/static/"):]
            target = _safe_static_path(name)
            if target is None:
                raise ApiError(404, "Файл интерфейса не найден.", "not_found")
            self._send_bytes(
                target.read_bytes(), STATIC_FILES[name], cache="public, max-age=300"
            )
            return

        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/health":
            self._json(
                200,
                {
                    "ok": True,
                    "name": "Buildin → Markdown",
                    "version": __version__,
                    "active_jobs": self.manager.active_count(),
                },
            )
            return

        if path == "/api/jobs":
            query = parse_qs(parsed.query)
            try:
                limit = int((query.get("limit") or ["20"])[0])
            except (TypeError, ValueError):
                limit = 20
            self._json(200, {"jobs": self.manager.list_jobs(limit)})
            return

        match = re.fullmatch(r"/api/jobs/([a-f0-9]{12})", path)
        if match:
            job = self.manager.get_job(match.group(1))
            if job is None:
                raise ApiError(404, "Задача не найдена.", "job_not_found")
            self._json(200, {"job": job})
            return

        match = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/archive", path)
        if match:
            job_id = match.group(1)
            job = self.manager.get_job(job_id)
            if job is None:
                raise ApiError(404, "Задача не найдена.", "job_not_found")
            if job.get("status") != "completed":
                raise ApiError(409, "Архив ещё не готов. Дождитесь завершения экспорта.", "not_ready")
            archive = self.manager.archive_path(job_id)
            if not archive.is_file():
                raise ApiError(404, "Архив не найден на диске.", "not_found")
            archive_name = str((job.get("result") or {}).get("archive_name") or "buildin-export.zip")
            fallback = "buildin-export-" + job_id + ".zip"
            extra = {
                "Content-Disposition": (
                    'attachment; filename="' + fallback + '"; filename*=UTF-8\'\''
                    + quote(archive_name, safe="")
                ),
                "Cache-Control": "no-store",
            }
            size = archive.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            try:
                with open(archive, "rb") as handle:
                    while True:
                        piece = handle.read(256 * 1024)
                        if not piece:
                            break
                        self.wfile.write(piece)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        match = re.fullmatch(r"/api/jobs/([a-f0-9]{12})/file", path)
        if match:
            job_id = match.group(1)
            job = self.manager.get_job(job_id)
            if job is None:
                raise ApiError(404, "Задача не найдена.", "job_not_found")
            query = parse_qs(parsed.query)
            rel = (query.get("path") or [""])[0]
            if not rel:
                raise ApiError(400, "Не указан путь к файлу (path).", "missing_path")
            target = _resolve_export_file(self.manager.export_dir(job_id), rel)
            if target is None:
                raise ApiError(404, "Файл не найден в экспорте.", "file_not_found")
            download = (query.get("download") or ["0"])[0] in {"1", "true", "yes"}
            self._send_asset_file(
                target,
                download=download,
                filename=posixpath.basename(rel),
            )
            return

        if path.startswith("/api/"):
            raise ApiError(404, "Метод API не найден.", "not_found")
        raise ApiError(404, "Страница не найдена.", "not_found")

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ApiError(400, "Некорректный заголовок Content-Length.", "bad_request") from None
        if length <= 0:
            raise ApiError(400, "Пустое тело запроса.", "bad_request")
        if length > MAX_REQUEST_BYTES:
            raise ApiError(413, "Слишком большой запрос.", "too_large")
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "Тело запроса должно быть корректным JSON.", "bad_json") from None
        if not isinstance(body, dict):
            raise ApiError(400, "Ожидался JSON-объект.", "bad_json")
        return body

    def _handle_post(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path != "/api/jobs":
            raise ApiError(404, "Метод API не найден.", "not_found")
        body = self._read_json_body()
        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ApiError(400, "Вставьте ссылку на страницу Buildin.ai.", "missing_url")
        if len(url) > 4000:
            raise ApiError(400, "Слишком длинная ссылка.", "bad_url")
        try:
            normalized = normalize_input_url(url)
        except UrlError as exc:
            raise ApiError(400, str(exc), "bad_url") from None

        raw_options = body.get("options") if isinstance(body.get("options"), dict) else {}
        max_pages = raw_options.get("max_pages", 100)
        max_depth = raw_options.get("max_depth", 5)
        follow_links = raw_options.get("follow_links", True)
        max_asset_mb = raw_options.get("max_asset_mb", 20)

        # Проверяем только то, что пользователь реально может ввести в UI;
        # остальное мягко нормализуем внутри ExportOptions.
        try:
            max_pages = int(max_pages)
            if max_pages < 1 or max_pages > 1000:
                raise ValueError
        except (TypeError, ValueError):
            raise ApiError(400, "Лимит страниц должен быть целым числом от 1 до 1000.", "bad_options") from None
        try:
            max_depth = int(max_depth)
            if max_depth < 0 or max_depth > 15:
                raise ValueError
        except (TypeError, ValueError):
            raise ApiError(400, "Глубина обхода должна быть целым числом от 0 до 15.", "bad_options") from None
        if not isinstance(follow_links, bool):
            follow_links = str(follow_links).lower() in {"1", "true", "yes", "on"}
        try:
            max_asset_mb = float(max_asset_mb)
            if not (0 <= max_asset_mb <= 2000):
                raise ValueError
        except (TypeError, ValueError):
            raise ApiError(400, "Лимит размера файла должен быть числом от 0 до 2000 МБ.", "bad_options") from None

        opts = ExportOptions(
            max_pages=max_pages,
            max_depth=max_depth,
            follow_links=follow_links,
            max_asset_mb=max_asset_mb,
        ).normalized()
        try:
            job = self.manager.create_job(normalized.url, opts)
        except UrlError as exc:
            raise ApiError(400, str(exc), "bad_url") from None
        self._json(202, {"job": job})


def _content_disposition(name: str) -> str:
    ascii_fallback = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-") else "_" for ch in name)
    if not ascii_fallback.strip("._"):
        ascii_fallback = "download"
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quote(name, safe="")}'


def create_server(
    manager: JobManager, host: str = "127.0.0.1", port: int = 8000
) -> AppHTTPServer:
    server = AppHTTPServer((host, port), manager)
    return server


def run_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    data_dir: str | Path = "data",
    open_browser: bool = True,
) -> int:
    if not WEB_DIR.is_dir():
        print(f"Ошибка: не найдена папка интерфейса {WEB_DIR}", file=sys.stderr)
        return 1
    manager = JobManager(data_dir)
    try:
        server = create_server(manager, host, port)
    except OSError as exc:
        print(f"Не удалось запустить сервер на {host}:{port}: {exc}", file=sys.stderr)
        print("Возможно, порт занят. Укажите другой: --port 8080", file=sys.stderr)
        manager.shutdown(wait=False)
        return 1

    actual_host, actual_port = server.server_address[0], server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print()
    print("  Buildin → Markdown  |  экспорт публичных страниц Buildin.ai")
    print("  " + "─" * 58)
    print(f"  Откройте в браузере: {url}")
    print(f"  Данные и готовые архивы: {Path(data_dir).resolve()}")
    print("  Остановить сервер: Ctrl+C")
    print()
    sys.stdout.flush()

    if open_browser:
        def _open() -> None:
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Timer(0.5, _open).start()

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nОстанавливаем сервер…")
    finally:
        server.server_close()
        manager.shutdown(wait=False)
    return 0