"""Командная строка Buildin → Markdown.

    python -m buildin_export serve [--host 127.0.0.1] [--port 8000]
    python -m buildin_export export <url> [--out DIR] [--max-pages N] [--max-depth N]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Optional

from . import __version__
from .exporter import (
    BuildinExporter,
    ExportError,
    ExportOptions,
    build_archive,
    make_archive_root_name,
)
from .urls import UrlError, normalize_input_url


def _cmd_serve(args: argparse.Namespace) -> int:
    from .server import run_server

    # Явный флаг сильнее окружения. Переменные HOST/PORT/DATA_DIR нужны для
    # контейнеров (Layero, Docker): там порт передаётся платформой, а не флагом.
    host = args.host or os.environ.get("HOST") or "127.0.0.1"
    raw_port = args.port if args.port is not None else (os.environ.get("PORT") or "8000")
    try:
        port = int(raw_port)
        if not 1 <= port <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        print(f"Некорректный порт: {raw_port!r}. Нужно целое число от 1 до 65535.", file=sys.stderr)
        return 2
    data_dir = args.data_dir or os.environ.get("DATA_DIR") or "data"
    return run_server(
        host=host,
        port=port,
        data_dir=data_dir,
        open_browser=not args.no_browser,
    )


def _cmd_export(args: argparse.Namespace) -> int:
    try:
        ref = normalize_input_url(args.url)
    except UrlError as exc:
        print(f"Ошибка в ссылке: {exc}", file=sys.stderr)
        return 2

    if args.out:
        export_dir = Path(args.out).expanduser()
    else:
        export_dir = Path("exports") / ("buildin-" + ref.page_id[:8])

    if export_dir.exists() and any(export_dir.iterdir()):
        print(
            f"Папка {export_dir} уже не пуста. Укажите новую через --out или удалите её.",
            file=sys.stderr,
        )
        return 2

    options = ExportOptions(
        max_pages=args.max_pages,
        max_depth=args.max_depth,
        follow_links=not args.no_follow,
        max_asset_mb=args.max_asset_mb,
    ).normalized()

    last_phase = None

    def on_event(event: dict) -> None:
        nonlocal last_phase
        name = event.get("event")
        if name == "phase":
            last_phase = event.get("phase")
            message = event.get("message")
            if message:
                print(f"→ {message}")
        elif name == "page_loaded" and event.get("pages_done") == event.get("pages_total"):
            print(f"  обработано страниц: {event.get('pages_done')}")
        elif name == "asset_progress":
            total = event.get("assets_total", 0)
            done = event.get("assets_done", 0)
            if done == total or done % 20 == 0:
                print(f"  вложения: {done}/{total}")

    def on_log(level: str, message: str) -> None:
        if level in {"warning", "error"}:
            print(("⚠ " if level == "warning" else "✖ ") + message, file=sys.stderr)

    print(f"Экспортируем: {ref.url}")
    try:
        exporter = BuildinExporter()
        result = exporter.export(
            ref.url, export_dir, options, on_event=on_event, on_log=on_log
        )
    except (ExportError, UrlError) as exc:
        print(f"Не удалось выполнить экспорт: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Непредвиденная ошибка: {exc}", file=sys.stderr)
        return 1

    stats = result.get("stats", {})
    print()
    print(f"Готово: {result.get('title')}")
    print(f"  страниц: {stats.get('pages', 0)}")
    print(f"  вложений скачано: {stats.get('assets_downloaded', 0)}")
    print(f"  вложений пропущено: {stats.get('assets_skipped', 0)}")
    print(f"  папка: {export_dir.resolve()}")

    if not args.no_zip:
        archive_root = make_archive_root_name(result.get("title", ""), ref.page_id)
        archive_path = export_dir.parent / (archive_root + ".zip")
        try:
            build_archive(export_dir, archive_path, archive_root)
            print(f"  ZIP:   {archive_path.resolve()}")
        except OSError as exc:
            print(f"Не удалось собрать ZIP: {exc}", file=sys.stderr)
            return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="buildin_export",
        description="Экспорт публичных страниц Buildin.ai в Markdown вместе с подстраницами и вложениями.",
    )
    parser.add_argument("--version", action="version", version="buildin-md-exporter " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="КОМАНДА")

    serve = sub.add_parser("serve", help="Запустить веб-интерфейс")
    serve.add_argument("--host", default=None, help="Адрес (по умолчанию 127.0.0.1 или $HOST)")
    serve.add_argument("--port", type=int, default=None, help="Порт (по умолчанию 8000 или $PORT)")
    serve.add_argument("--data-dir", default=None, help="Папка для задач и архивов (по умолчанию data или $DATA_DIR)")
    serve.add_argument("--no-browser", action="store_true", help="Не открывать браузер автоматически")
    serve.set_defaults(func=_cmd_serve)

    exp = sub.add_parser("export", help="Экспортировать страницу из командной строки")
    exp.add_argument("url", help="Ссылка на публичную страницу Buildin.ai")
    exp.add_argument("--out", help="Папка экспорта (по умолчанию exports/buildin-<id8>)")
    exp.add_argument("--max-pages", type=int, default=100, help="Максимум страниц (1–1000)")
    exp.add_argument("--max-depth", type=int, default=5, help="Максимальная глубина ссылок (0–15)")
    exp.add_argument("--max-asset-mb", type=float, default=20.0, help="Лимит размера одного файла, МБ (0 — не скачивать)")
    exp.add_argument("--no-follow", action="store_true", help="Не переходить по вложенным страницам")
    exp.add_argument("--no-zip", action="store_true", help="Не собирать ZIP-архив")
    exp.set_defaults(func=_cmd_export)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return int(args.func(args))