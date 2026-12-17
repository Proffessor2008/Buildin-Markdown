"""Рекурсивный экспорт публичной страницы Buildin.ai в Markdown.

Пайплайн:
1. получает корневой документ через публичный /api/docs/<uuid>;
2. обходит найденные ссылки на страницы (вложенные страницы, ссылки в тексте) в ширину;
3. строит дерево страниц и назначает пути вида pages/01-…/index.md;
4. скачивает изображения/вложения (с лимитом размера) и подписывает внутренние файлы;
5. рендерит Markdown, manifest.json и отдаёт сводку для сервера/CLI.

Модуль не зависит от веб-сервера: его можно использовать как библиотеку.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from . import __version__
from .client import (
    AssetDownloadError,
    AssetTooLargeError,
    BuildinClient,
    BuildinError,
    download_file,
)
from .renderer import (
    COLLECTION_TYPES,
    DOC_PAGE,
    EXTERNAL_FILE,
    FILE,
    IMAGE,
    MarkdownRenderer,
    compatible_text,
    escape_label,
    escape_text,
    format_md_link,
    human_size,
    plain_text,
)
from .urls import (
    UUID_RE,
    BuildinUrl,
    asset_file_name,
    normalize_input_url,
    page_id_from_link,
    slugify_title,
)


class ExportError(RuntimeError):
    """Ошибка, которую нужно показать пользователю как причину сбоя задачи."""


@dataclass
class ExportOptions:
    max_pages: int = 100
    max_depth: int = 5
    follow_links: bool = True
    max_asset_mb: float = 20.0
    asset_workers: int = 4

    @property
    def max_asset_bytes(self) -> int:
        try:
            return int(float(self.max_asset_mb) * 1024 * 1024)
        except (TypeError, ValueError):
            return 0

    def normalized(self) -> "ExportOptions":
        def clamp_int(value: Any, default: int, low: int, high: int) -> int:
            try:
                number = int(value)
            except (TypeError, ValueError):
                number = default
            return max(low, min(high, number))

        try:
            mb = float(self.max_asset_mb)
        except (TypeError, ValueError):
            mb = 20.0
        if mb < 0:
            mb = 0.0
        mb = min(mb, 2000.0)
        return ExportOptions(
            max_pages=clamp_int(self.max_pages, 100, 1, 1000),
            max_depth=clamp_int(self.max_depth, 5, 0, 15),
            follow_links=bool(self.follow_links),
            max_asset_mb=round(mb, 1),
            asset_workers=clamp_int(self.asset_workers, 4, 1, 8),
        )

    def to_public_dict(self) -> dict:
        return {
            "max_pages": self.max_pages,
            "max_depth": self.max_depth,
            "follow_links": self.follow_links,
            "max_asset_mb": self.max_asset_mb,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_title(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _valid_uuid(value: Any) -> bool:
    return isinstance(value, str) and bool(UUID_RE.fullmatch(value))


def _sha1_short(value: str) -> str:
    import hashlib

    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]


def iter_content_blocks(doc_id: str, blocks: dict) -> Iterable[dict]:
    """Все блоки содержимого страницы, включая содержимое строк коллекций.

    Вложенные page-блоки (обычные подстраницы) не раскрываются: их содержимое
    загружается отдельным документом. А вот строки баз данных — это page-блоки
    внутри collection-блока; их свойства и вложенные блоки принадлежат этой же
    странице, поэтому мы их обходим.
    """
    visited: set[str] = set()

    def walk(block_id: str, collection_child: bool = False) -> Iterable[dict]:
        if not isinstance(block_id, str) or block_id in visited:
            return
        block = blocks.get(block_id)
        if not isinstance(block, dict):
            return
        btype = block.get("type")
        if btype == DOC_PAGE and block_id != doc_id and not collection_child:
            return
        visited.add(block_id)
        yield block
        child_default = btype in COLLECTION_TYPES
        for child_id in block.get("subNodes") or []:
            if not isinstance(child_id, str):
                continue
            child = blocks.get(child_id)
            if not isinstance(child, dict):
                continue
            yield from walk(child_id, child_default or (btype in COLLECTION_TYPES and child.get("type") == DOC_PAGE))

    root = blocks.get(doc_id)
    if not isinstance(root, dict):
        return
    if root.get("type") in COLLECTION_TYPES:
        for child_id in root.get("subNodes") or []:
            if isinstance(child_id, str):
                child = blocks.get(child_id)
                yield from walk(child_id, isinstance(child, dict) and child.get("type") == DOC_PAGE)
    else:
        yield from walk(doc_id, False)


def find_page_links(doc_id: str, blocks: dict) -> list[dict]:
    """Найти исходящие ссылки на страницы Buildin в документе.

    Возвращает [{"target_id": uuid, "label": str}] в порядке первого появления.
    Ссылки внутри строк баз данных тоже учитываются; сами строки страницами
    назначения не считаются.
    """
    results: list[dict] = []
    seen_targets: set[str] = set()
    visited_blocks: set[str] = set()

    def add(target: Any, label: str = "") -> None:
        if not _valid_uuid(target):
            return
        target = target.lower()
        if target == doc_id or target in seen_targets:
            return
        seen_targets.add(target)
        results.append({"target_id": target, "label": _clean_title(label)})

    def scan_data(block: dict) -> None:
        data = block.get("data") if isinstance(block.get("data"), dict) else {}
        btype = block.get("type")

        ref = data.get("ref")
        ref_uuid = ref.get("uuid") if isinstance(ref, dict) else None
        if btype == 16 and data.get("display") == "linkPage" and isinstance(ref_uuid, str):
            add(ref_uuid, plain_text(data.get("segments") or []) or block.get("title") or "")
        if btype in (2, 24, 34, 37, 42, 45):
            target = data.get("pageId") or (ref_uuid if isinstance(ref_uuid, str) else None)
            if not target and btype == 2:
                target = block.get("uuid")
            add(target, plain_text(data.get("segments") or []) or block.get("title") or "")

        # Ссылки в rich-text: обычный URL, page-url и упоминание блока/страницы.
        for seg in data.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            if seg.get("type") == 3:
                target = page_id_from_link(seg.get("url"))
                if target:
                    add(target, compatible_text(seg.get("text")) or "")
            elif seg.get("type") in (4, 9):
                add(seg.get("uuid"), compatible_text(seg.get("text")) or "")

        # Bookmark / embed / внешний файл могут вести на другую страницу Buildin.
        if btype in (20, 21, 26):
            target = page_id_from_link(data.get("link"))
            if target:
                add(target, plain_text(data.get("caption") or []) or block.get("title") or "")
        # Некоторые ссылки хранятся в поле url (например, у встроенных блоков).
        if btype in (2, 16, 24, 34, 37, 42, 45) and isinstance(data.get("url"), str):
            target = page_id_from_link(data.get("url"))
            if target:
                add(target, block.get("title") or "")

    def walk(block_id: str, collection_row: bool = False) -> None:
        if not isinstance(block_id, str) or block_id in visited_blocks:
            return
        block = blocks.get(block_id)
        if not isinstance(block, dict):
            return
        if block.get("status") not in (None, 1):
            return
        btype = block.get("type")
        if btype == DOC_PAGE and block_id != doc_id and not collection_row:
            visited_blocks.add(block_id)
            label = plain_text((block.get("data") or {}).get("segments") or []) or block.get("title") or "Страница"
            add(block_id, label)
            return

        visited_blocks.add(block_id)
        scan_data(block)

        if btype in COLLECTION_TYPES:
            # Дети collection-блока — строки таблицы (page-блоки), а не подстраницы.
            for child_id in block.get("subNodes") or []:
                if not isinstance(child_id, str):
                    continue
                child = blocks.get(child_id)
                if not isinstance(child, dict):
                    continue
                if child.get("type") == DOC_PAGE:
                    # Заголовок/свойства строки не являются ссылкой на подстраницу;
                    # но во вложенных блоках строки могут быть настоящие ссылки.
                    for grandchild_id in child.get("subNodes") or []:
                        if isinstance(grandchild_id, str):
                            walk(grandchild_id, False)
                else:
                    walk(child_id, False)
            return

        for child_id in block.get("subNodes") or []:
            if isinstance(child_id, str):
                walk(child_id, False)

    root = blocks.get(doc_id)
    if isinstance(root, dict):
        walk(doc_id, False)
    return results


class BuildinExporter:
    """Оркестратор экспорта одной страницы и всей её доступной ветки."""

    def __init__(self, client: Optional[BuildinClient] = None) -> None:
        self.client = client or BuildinClient()

    # ------------------------------------------------------------- public
    def export(
        self,
        url: str,
        export_dir: str | Path,
        options: Optional[ExportOptions | dict] = None,
        *,
        on_event: Optional[Callable[[dict], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
    ) -> dict:
        started_monotonic = time.monotonic()
        export_root = Path(export_dir)
        export_root.mkdir(parents=True, exist_ok=True)
        if any(export_root.iterdir()):
            raise ExportError("Папка экспорта уже не пуста. Выберите другую папку.")
        url_ref = normalize_input_url(url)
        opts = self._coerce_options(options)

        warnings: list[str] = []
        skipped_pages: list[dict] = []

        def emit(event: str, **payload: Any) -> None:
            if on_event is None:
                return
            try:
                on_event({"event": event, **payload})
            except Exception:
                # Ошибка в callback прогресса не должна ломать экспорт.
                pass

        def log(message: str, level: str = "info") -> None:
            if on_log is not None:
                try:
                    on_log(level, message)
                except Exception:
                    pass

        def warn(message: str) -> None:
            if len(warnings) < 300:
                warnings.append(message)
            log(message, "warning")

        emit("phase", phase="fetching", message="Загружаем корневую страницу и ищем дочерние…")
        log(f"Старт экспорта: {url_ref.url}")

        pages: dict[str, dict] = {
            url_ref.page_id: {
                "id": url_ref.page_id,
                "title": "",
                "parent_id": None,
                "depth": 0,
                "order": 0,
                "source_url": url_ref.url,
                "children": [],
                "status": "queued",
                "error": None,
            }
        }
        docs: dict[str, dict] = {}
        queue: deque[str] = deque([url_ref.page_id])
        next_order = 1
        attempted_pages = 0
        links_found = 0
        skip_keys: set[tuple[str, str]] = set()
        root_public: dict = {}

        def record_skip(target_id: str, label: str, parent_id: str, reason: str) -> None:
            key = (target_id, reason)
            if key in skip_keys:
                return
            skip_keys.add(key)
            skipped_pages.append(
                {
                    "id": target_id if target_id != "__limit__" else None,
                    "title": _clean_title(label) or "Страница",
                    "parent_id": parent_id,
                    "reason": reason,
                }
            )

        while queue:
            current_id = queue.popleft()
            current = pages[current_id]
            attempted_pages += 1
            try:
                doc = docs.get(current_id)
                if doc is None:
                    doc = self.client.fetch_document(current_id)
                    docs[current_id] = doc
            except BuildinError as exc:
                current["status"] = "failed"
                current["error"] = exc.message
                if current_id == url_ref.page_id:
                    raise ExportError(exc.message) from None
                warn(f"Не удалось загрузить страницу «{current.get('title') or current_id}»: {exc.message}")
                emit(
                    "page_failed",
                    page_id=current_id,
                    message=exc.message,
                    pages_done=attempted_pages,
                    pages_total=len(pages),
                )
                continue

            blocks = doc.get("blocks") if isinstance(doc, dict) else None
            if not isinstance(blocks, dict) or not isinstance(blocks.get(current_id), dict):
                message = "Buildin вернул документ без корневого блока страницы."
                current["status"] = "failed"
                current["error"] = message
                if current_id == url_ref.page_id:
                    raise ExportError(message)
                warn(f"Не удалось разобрать страницу {current_id}: {message}")
                continue

            root_block = blocks[current_id]
            root_title = _clean_title(
                plain_text((root_block.get("data") or {}).get("segments") or [])
                or root_block.get("title")
                or ""
            )
            current["title"] = root_title or current.get("title") or "Без названия"
            current["root_type"] = root_block.get("type", 0)
            current["status"] = "done"
            current["error"] = None

            if current_id == url_ref.page_id:
                try:
                    root_public = self.client.fetch_public_data(current_id)
                except Exception:
                    root_public = {}

            emit(
                "page_loaded",
                page=self._public_page(current, with_children=False),
                pages_done=attempted_pages,
                pages_total=len(pages),
            )

            if not opts.follow_links:
                continue

            outgoing = find_page_links(current_id, blocks)
            links_found += len(outgoing)
            for link in outgoing:
                target_id = link["target_id"]
                if target_id in pages:
                    continue
                if len(pages) >= opts.max_pages:
                    record_skip(target_id, link.get("label") or "", current_id, "max_pages")
                    continue
                if current["depth"] + 1 > opts.max_depth:
                    record_skip(target_id, link.get("label") or "", current_id, "max_depth")
                    continue
                pages[target_id] = {
                    "id": target_id,
                    "title": _clean_title(link.get("label") or "") or "Страница",
                    "parent_id": current_id,
                    "depth": current["depth"] + 1,
                    "order": next_order,
                    "source_url": url_ref.for_page(target_id),
                    "children": [],
                    "status": "queued",
                    "error": None,
                }
                next_order += 1
                current["children"].append(target_id)
                queue.append(target_id)
                emit(
                    "page_discovered",
                    page_id=target_id,
                    parent_id=current_id,
                    depth=current["depth"] + 1,
                    pages_total=len(pages),
                )

        done_ids = [pid for pid, page in pages.items() if page.get("status") == "done"]
        if url_ref.page_id not in done_ids:
            raise ExportError("Не удалось загрузить корневую страницу.")
        # Дети, которые не загрузились, в дерево не попадают.
        for pid in done_ids:
            pages[pid]["children"] = [
                cid for cid in pages[pid].get("children", []) if cid in done_ids
            ]

        # Сколько страниц не обошли из-за лимитов — сообщаем одной строкой.
        limits_reached = {"max_pages", "max_depth"} & {item["reason"] for item in skipped_pages}
        if "max_pages" in limits_reached:
            warn(
                f"Достигнут лимит страниц ({opts.max_pages}). "
                "Часть найденных ссылок не была обойдена; увеличьте лимит и запустите снова."
            )
        if "max_depth" in limits_reached:
            warn(
                f"Достигнут лимит глубины ({opts.max_depth}). "
                "Страницы глубже не загружались; при необходимости увеличьте глубину."
            )
        log(
            f"Загружено страниц: {len(done_ids)}; пропущено из-за лимитов: {len(skipped_pages)}."
        )

        # ------------------------------------------------ пути и дерево
        pages[url_ref.page_id]["path"] = "index.md"

        def assign_children(parent_id: str) -> None:
            parent = pages[parent_id]
            kids = list(parent.get("children") or [])
            if not kids:
                return
            if parent_id == url_ref.page_id:
                base = "pages"
            else:
                base = posixpath.dirname(parent["path"])
            width = max(2, len(str(len(kids))))
            for index, child_id in enumerate(kids, start=1):
                child = pages[child_id]
                slug = slugify_title(child.get("title") or "page", 44)
                folder = f"{index:0{width}d}-{slug}--{child_id[:8]}"
                child["path"] = posixpath.join(base, folder, "index.md")
                assign_children(child_id)

        assign_children(url_ref.page_id)

        for pid, page in pages.items():
            if page.get("status") == "done" and not page.get("path"):
                # На всякий случай: недостижимый page-блок не должен ломать экспорт.
                page["path"] = posixpath.join("pages", f"misc-{pid[:8]}", "index.md")

        page_order = sorted(done_ids, key=lambda pid: (pages[pid].get("order", 0), pid))
        page_views: dict[str, dict] = {
            pid: {
                "id": pid,
                "title": pages[pid].get("title") or "Без названия",
                "path": pages[pid]["path"],
                "source_url": pages[pid].get("source_url") or url_ref.for_page(pid),
                "parent_id": pages[pid].get("parent_id"),
                "depth": pages[pid].get("depth", 0),
            }
            for pid in page_order
        }

        emit(
            "pages_ready",
            pages=[self._public_page(pages[pid], with_children=True) for pid in page_order],
            pages_done=len(page_order),
            pages_total=len(page_order),
        )

        # --------------------------------------------- поиск вложений
        emit("phase", phase="downloading", message="Скачиваем изображения и вложения…")
        tasks: dict[str, dict] = {}
        for pid in page_order:
            doc = docs[pid]
            blocks = (doc.get("data") or {}).get("blocks") if isinstance(doc.get("data"), dict) else doc.get("blocks")
            if not isinstance(blocks, dict):
                continue
            for block in iter_content_blocks(pid, blocks):
                btype = block.get("type")
                if btype not in (IMAGE, FILE, EXTERNAL_FILE):
                    continue
                data = block.get("data") if isinstance(block.get("data"), dict) else {}
                display = "image" if btype == IMAGE else str(data.get("display") or "file")
                if display == "folder":
                    continue
                if btype == EXTERNAL_FILE and display != "image":
                    # Прочие внешние файлы оставляем обычными ссылками (не тянем
                    # потенциально огромные/неизвестные URL).
                    continue
                oss_name = data.get("ossName") if isinstance(data.get("ossName"), str) else ""
                external_url = data.get("link") if isinstance(data.get("link"), str) else ""
                if not oss_name and not external_url:
                    continue
                block_id = block.get("uuid")
                if not isinstance(block_id, str) or block_id in tasks:
                    continue
                original_name = (
                    plain_text(data.get("segments") or [])
                    or block.get("title")
                    or data.get("extName")
                    or "file"
                )
                filename = asset_file_name(
                    str(original_name), block_id, str(data.get("extName") or "")
                )
                size = data.get("size")
                try:
                    size_num = int(size) if size is not None else None
                except (TypeError, ValueError):
                    size_num = None
                kind = "image" if display == "image" else display
                tasks[block_id] = {
                    "block_id": block_id,
                    "page_id": pid,
                    "kind": kind,
                    "display": display,
                    "name": str(original_name),
                    "size": size_num,
                    "oss_name": oss_name,
                    "external_url": "" if oss_name else external_url,
                    "url": external_url or "",
                    "archive_path": posixpath.join("assets", filename),
                    "status": "pending",
                    "downloaded_bytes": None,
                    "error": None,
                }

        # Подписываем внутренние файлы пачкой (публичный /api/file/create_urls).
        internal_tasks = [task for task in tasks.values() if task["oss_name"]]
        if internal_tasks:
            urls = self.client.create_urls(
                [{"blockId": t["block_id"], "ossName": t["oss_name"]} for t in internal_tasks]
            )
            for task, signed in zip(internal_tasks, urls):
                if signed:
                    task["url"] = signed
                else:
                    task["status"] = "failed"
                    task["error"] = "Buildin не выдал ссылку на файл."

        # Проверяем лимит до скачивания, чтобы не тратить трафик на видео.
        limit_bytes = opts.max_asset_bytes
        for task in tasks.values():
            if task["status"] == "failed":
                continue
            if limit_bytes <= 0:
                task["status"] = "skipped"
                task["error"] = "Скачивание вложений отключено (лимит 0 МБ)."
                continue
            size = task.get("size")
            if isinstance(size, int) and size > limit_bytes:
                task["status"] = "skipped"
                task["error"] = f"Размер {human_size(size)} больше лимита {opts.max_asset_mb:g} МБ."
                continue
            if not task.get("url"):
                task["status"] = "failed"
                task["error"] = "Нет ссылки для скачивания."

        to_download = [task for task in tasks.values() if task["status"] == "pending"]
        total_assets = len(tasks)
        done_assets = total_assets - len(to_download)

        def asset_counts() -> dict:
            downloaded = sum(1 for t in tasks.values() if t["status"] == "downloaded")
            skipped = sum(1 for t in tasks.values() if t["status"] == "skipped")
            failed = sum(1 for t in tasks.values() if t["status"] == "failed")
            return {
                "assets_total": total_assets,
                "assets_done": done_assets if to_download else total_assets,
                "assets_downloaded": downloaded,
                "assets_skipped": skipped,
                "assets_failed": failed,
            }

        emit("assets_planned", total=total_assets, **{k: v for k, v in asset_counts().items() if k != "assets_done"})

        if to_download:
            def download_one(task: dict) -> tuple[str, bool, Optional[int], Optional[str]]:
                destination = export_root / task["archive_path"]
                try:
                    size = download_file(task["url"], destination, limit_bytes)
                    return task["block_id"], True, size, None
                except AssetTooLargeError as exc:
                    return task["block_id"], False, None, str(exc) or "Файл больше лимита."
                except AssetDownloadError as exc:
                    return task["block_id"], False, None, str(exc) or "Ошибка скачивания."
                except Exception as exc:  # noqa: BLE001 - не роняем весь экспорт из-за файла
                    return task["block_id"], False, None, f"Ошибка скачивания: {exc}"

            workers = max(1, min(opts.asset_workers, 8))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="buildin-asset") as pool:
                futures = [pool.submit(download_one, task) for task in to_download]
                for future in as_completed(futures):
                    block_id, ok, size, error = future.result()
                    task = tasks[block_id]
                    if ok:
                        task["status"] = "downloaded"
                        task["downloaded_bytes"] = size
                    else:
                        task["status"] = "failed"
                        task["error"] = error or "Ошибка скачивания."
                    done_assets += 1
                    emit("asset_progress", **asset_counts())

        # Предупреждения о крупных/недоступных вложениях — кратко, без спама.
        skipped_large = [
            t for t in tasks.values()
            if t["status"] == "skipped" and t.get("size") and t["size"] > limit_bytes > 0
        ]
        if skipped_large:
            warn(
                f"Не скачано крупных вложений: {len(skipped_large)} "
                f"(лимит {opts.max_asset_mb:g} МБ на файл). Они остались ссылками."
            )
        failed_assets = [t for t in tasks.values() if t["status"] == "failed"]
        if failed_assets:
            sample = "; ".join(f"{t.get('name')}: {t.get('error')}" for t in failed_assets[:3])
            warn(f"Не удалось скачать вложений: {len(failed_assets)}. {sample}")

        assets_map = tasks  # MarkdownRenderer ожидает словарь по uuid блока.

        # ---------------------------------------------- рендер Markdown
        emit("phase", phase="rendering", message="Собираем Markdown-файлы…")
        exported_at = _utc_now()
        total_words = 0
        generated_files: list[dict] = []
        for index, pid in enumerate(page_order, start=1):
            page = pages[pid]
            doc = docs[pid]
            blocks = (doc.get("data") or {}).get("blocks") if isinstance(doc.get("data"), dict) else doc.get("blocks")
            if not isinstance(blocks, dict):
                blocks = {}
            renderer = MarkdownRenderer(
                blocks,
                page_id=pid,
                page_path=page["path"],
                pages=page_views,
                assets=assets_map,
                url_builder=url_ref,
            )
            body = renderer.render_body()
            markdown = self._compose_page_markdown(
                page=page,
                pages=pages,
                page_views=page_views,
                body=body,
                exported_at=exported_at,
                space_title=str(root_public.get("spaceTitle") or ""),
                url_builder=url_ref,
            )
            target = export_root / page["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(markdown)
            words = len(re.findall(r"\w+", body, flags=re.UNICODE))
            total_words += words
            page["word_count"] = words
            page["markdown_bytes"] = len(markdown.encode("utf-8"))
            generated_files.append({"id": pid, "path": page["path"], "bytes": page["markdown_bytes"]})
            emit(
                "page_rendered",
                page_id=pid,
                path=page["path"],
                pages_done=index,
                pages_total=len(page_order),
            )

        # ------------------------------------------------------- manifest
        finished = _utc_now()
        stats = {
            "pages": len(page_order),
            "pages_failed": sum(1 for p in pages.values() if p.get("status") == "failed"),
            "links_found": links_found,
            "links_skipped": len(skipped_pages),
            "assets_total": len(tasks),
            "assets_downloaded": sum(1 for t in tasks.values() if t["status"] == "downloaded"),
            "assets_skipped": sum(1 for t in tasks.values() if t["status"] == "skipped"),
            "assets_failed": sum(1 for t in tasks.values() if t["status"] == "failed"),
            "bytes_downloaded": sum(int(t.get("downloaded_bytes") or 0) for t in tasks.values()),
            "words": total_words,
            "warnings": len(warnings),
        }

        manifest = {
            "generator": f"buildin-md-exporter/{__version__}",
            "exported_at": exported_at,
            "finished_at": finished,
            "source_url": url_ref.url,
            "root_page_id": url_ref.page_id,
            "space_title": str(root_public.get("spaceTitle") or ""),
            "options": opts.to_public_dict(),
            "stats": stats,
            "pages": [self._public_page(pages[pid], with_children=True) for pid in page_order],
            "assets": [
                {
                    key: value
                    for key, value in task.items()
                    if key not in {"external_url", "oss_name"}
                }
                for task in tasks.values()
            ],
            "skipped_pages": skipped_pages[:500],
            "warnings": warnings,
        }
        with open(export_root / "manifest.json", "w", encoding="utf-8", newline="\n") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2)
            handle.write("\n")

        log(
            f"Готово: страниц — {stats['pages']}, вложений скачано — {stats['assets_downloaded']}, "
            f"пропущено — {stats['assets_skipped']}, ошибок — {stats['assets_failed']}."
        )
        result = {
            "title": pages[url_ref.page_id]["title"],
            "root_page_id": url_ref.page_id,
            "source_url": url_ref.url,
            "space_title": str(root_public.get("spaceTitle") or ""),
            "pages": [self._public_page(pages[pid], with_children=True) for pid in page_order],
            "assets": manifest["assets"],
            "stats": stats,
            "warnings": warnings[:100],
            "skipped_pages": skipped_pages[:200],
            "options": opts.to_public_dict(),
            "generated_at": exported_at,
            "duration_ms": int((time.monotonic() - started_monotonic) * 1000),
            "file_count": len(generated_files) + 1,
            "total_bytes_markdown": sum(f["bytes"] for f in generated_files),
            "exported_at": exported_at,
        }
        emit("complete", result=result)
        self._last_manifest = manifest
        return result

    # ----------------------------------------------------------- helpers
    @staticmethod
    def _coerce_options(options: Optional[ExportOptions | dict]) -> ExportOptions:
        if options is None:
            return ExportOptions().normalized()
        if isinstance(options, ExportOptions):
            return options.normalized()
        if isinstance(options, dict):
            return ExportOptions(
                max_pages=options.get("max_pages", 100),
                max_depth=options.get("max_depth", 5),
                follow_links=options.get("follow_links", True),
                max_asset_mb=options.get("max_asset_mb", 20.0),
                asset_workers=options.get("asset_workers", 4),
            ).normalized()
        raise ExportError("Некорректные параметры экспорта.")

    @staticmethod
    def _public_page(page: dict, *, with_children: bool = True) -> dict:
        result = {
            "id": page.get("id"),
            "title": page.get("title") or "Без названия",
            "parent_id": page.get("parent_id"),
            "depth": page.get("depth", 0),
            "path": page.get("path"),
            "source_url": page.get("source_url"),
            "status": page.get("status"),
        }
        if with_children:
            result["children"] = list(page.get("children") or [])
            result["word_count"] = page.get("word_count", 0)
            result["markdown_bytes"] = page.get("markdown_bytes", 0)
        if page.get("error"):
            result["error"] = page["error"]
        return result

    @staticmethod
    def _compose_page_markdown(
        *,
        page: dict,
        pages: dict,
        page_views: dict,
        body: str,
        exported_at: str,
        space_title: str,
        url_builder: BuildinUrl,
    ) -> str:
        pid = page["id"]
        title = _clean_title(page.get("title") or "Без названия") or "Без названия"
        parent_id = page.get("parent_id")
        page_dir = posixpath.dirname(page["path"]) or "."

        lines: list[str] = ["---"]
        lines.append("title: " + json.dumps(title, ensure_ascii=False))
        lines.append("source: " + json.dumps(page.get("source_url") or url_builder.for_page(pid), ensure_ascii=False))
        lines.append("page_id: " + json.dumps(pid))
        lines.append("parent_id: " + (json.dumps(parent_id) if parent_id else "null"))
        lines.append(f"depth: {int(page.get('depth') or 0)}")
        if space_title:
            lines.append("space: " + json.dumps(space_title, ensure_ascii=False))
        lines.append("exported_at: " + json.dumps(exported_at))
        lines.append("---")
        rendered: list[str] = ["\n".join(lines), "# " + escape_text(title)]

        source_url = page.get("source_url") or url_builder.for_page(pid)
        meta_lines = [
            "> **Источник:** " + format_md_link("открыть страницу на Buildin.ai", source_url)
        ]
        if parent_id and parent_id in pages:
            parent = pages[parent_id]
            rel_parent = posixpath.relpath(parent["path"], page_dir)
            meta_lines.append(
                "> **Родительская страница:** "
                + format_md_link(escape_label(parent.get("title") or "Без названия"), rel_parent)
            )
        rendered.append("\n".join(meta_lines))
        if body.strip():
            rendered.append(body.strip())

        children = [cid for cid in (page.get("children") or []) if cid in pages]
        if children:
            nav = ["## Дочерние страницы", ""]
            for child_id in children:
                child = pages[child_id]
                rel = posixpath.relpath(child["path"], page_dir)
                nav.append("- " + format_md_link(escape_label(child.get("title") or "Без названия"), rel))
            rendered.append("\n".join(nav))

        return "\n\n".join(rendered).rstrip() + "\n"


def build_archive(export_dir: str | Path, archive_path: str | Path, root_folder: str) -> Path:
    """Упаковать папку экспорта в ZIP с одним корневым каталогом."""
    import zipfile

    export_dir = Path(export_dir)
    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = archive_path.with_name(archive_path.name + ".part")
    prefix = root_folder.strip("/\\") or "buildin-export"
    with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(export_dir.rglob("*")):
            if path.is_dir():
                continue
            arcname = prefix + "/" + path.relative_to(export_dir).as_posix()
            zf.write(path, arcname)
    os.replace(temp_path, archive_path)
    return archive_path


def make_archive_root_name(title: str, page_id: str) -> str:
    slug = slugify_title(title or "buildin-export", 52)
    return f"buildin-{slug}-{page_id[:8]}"
