"""Фоновые задачи экспорта: очередь, прогресс, персистентность.

JobManager хранит состояние задач в data/jobs/<id>/job.json, а готовые файлы —
в data/jobs/<id>/export/ и data/jobs/<id>/export.zip. Это позволяет обновить
страницу интерфейса или перезапустить сервис без потери готовых экспортов.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from .client import BuildinClient, BuildinError
from .exporter import (
    BuildinExporter,
    ExportError,
    ExportOptions,
    _utc_now,
    build_archive,
    make_archive_root_name,
)
from .urls import UrlError, normalize_input_url


def _now_iso() -> str:
    return _utc_now()


class JobManager:
    """Очередь фоновых экспортов с сохранением состояния на диск."""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        max_workers: int = 2,
        client_factory: Optional[Callable[[], BuildinClient]] = None,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, max_workers), thread_name_prefix="buildin-job"
        )
        self._client_factory = client_factory or BuildinClient
        self._load_existing()

    # ---------------------------------------------------------- persistence
    def _job_dir(self, job_id: str) -> Path:
        # job_id генерируется только нами как hex, но подстрахуемся от обхода путей.
        safe = "".join(ch for ch in job_id if ch in "0123456789abcdef")
        if not safe or safe != job_id:
            raise FileNotFoundError(job_id)
        return self.jobs_dir / safe

    def export_dir(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "export"

    def archive_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "export.zip"

    def _save_locked(self, job: dict) -> None:
        directory = self._job_dir(job["id"])
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "job.json"
        temp = directory / "job.json.tmp"
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(job, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp, path)

    def _load_existing(self) -> None:
        if not self.jobs_dir.exists():
            return
        paths = sorted(
            self.jobs_dir.glob("*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )[:100]
        recovered = False
        for path in reversed(paths):
            try:
                job = json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(job, dict) or not isinstance(job.get("id"), str):
                continue
            if job.get("status") in {"queued", "running"}:
                job["status"] = "failed"
                job["phase"] = "error"
                job["message"] = "Сервер перезапускался во время экспорта. Запустите задачу заново."
                job["error"] = {"message": job["message"]}
                job["finished_at"] = _now_iso()
                job.setdefault("log", []).append(
                    {"at": _now_iso(), "level": "error", "message": job["message"]}
                )
                recovered = True
                try:
                    self._save_locked(job)
                except OSError:
                    pass
            self._jobs[job["id"]] = job
        if recovered:
            pass

    # --------------------------------------------------------------- public
    def create_job(self, url: str, options: Optional[ExportOptions | dict] = None) -> dict:
        ref = normalize_input_url(url)
        opts = BuildinExporter._coerce_options(options)
        job_id = uuid.uuid4().hex[:12]
        now = _now_iso()
        job: dict[str, Any] = {
            "id": job_id,
            "url": ref.url,
            "root_page_id": ref.page_id,
            "status": "queued",
            "phase": "queued",
            "message": "Задача в очереди…",
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "title": None,
            "space_title": None,
            "options": opts.to_public_dict(),
            "progress": {
                "pages_done": 0,
                "pages_total": 0,
                "assets_done": 0,
                "assets_total": 0,
                "render_done": 0,
                "render_total": 0,
                "percent": 0,
            },
            "stats": {
                "pages": 0,
                "pages_failed": 0,
                "links_found": 0,
                "links_skipped": 0,
                "assets_total": 0,
                "assets_downloaded": 0,
                "assets_skipped": 0,
                "assets_failed": 0,
                "bytes_downloaded": 0,
                "words": 0,
                "warnings": 0,
            },
            "pages": [],
            "assets": [],
            "warnings": [],
            "skipped_pages": [],
            "log": [],
            "error": None,
            "result": None,
        }
        with self._lock:
            self._job_dir(job_id).mkdir(parents=True, exist_ok=True)
            self._jobs[job_id] = job
            self._save_locked(job)
        self._executor.submit(self._run_job, job_id, opts)
        return copy.deepcopy(job)

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job is not None else None

    def list_jobs(self, limit: int = 20) -> list[dict]:
        with self._lock:
            jobs = sorted(
                self._jobs.values(), key=lambda j: j.get("created_at") or "", reverse=True
            )[: max(1, min(limit, 100))]
            return [self._summary(j) for j in jobs]

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.get("status") in {"queued", "running"})

    def shutdown(self, wait: bool = False) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=True)

    @staticmethod
    def _summary(job: dict) -> dict:
        result = job.get("result") or {}
        return {
            "id": job.get("id"),
            "url": job.get("url"),
            "status": job.get("status"),
            "phase": job.get("phase"),
            "message": job.get("message"),
            "title": job.get("title"),
            "space_title": job.get("space_title"),
            "created_at": job.get("created_at"),
            "finished_at": job.get("finished_at"),
            "percent": (job.get("progress") or {}).get("percent", 0),
            "stats": job.get("stats") or {},
            "archive_name": result.get("archive_name"),
            "archive_size": result.get("archive_size"),
        }

    # ---------------------------------------------------------------- worker
    def _run_job(self, job_id: str, options: ExportOptions) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job["status"] = "running"
            job["started_at"] = _now_iso()
            job["phase"] = "fetching"
            job["message"] = "Загружаем страницы…"
            self._save_locked(job)

        def handle_event(event: dict) -> None:
            self._handle_event(job_id, event)

        def handle_log(level: str, message: str) -> None:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                self._append_log(job, level, message)
                self._save_locked(job)

        try:
            export_dir = self.export_dir(job_id)
            export_dir.mkdir(parents=True, exist_ok=True)
            exporter = BuildinExporter(self._client_factory())
            summary = exporter.export(
                self._jobs[job_id]["url"],
                export_dir,
                options,
                on_event=handle_event,
                on_log=handle_log,
            )

            with self._lock:
                job = self._jobs[job_id]
                job["title"] = summary.get("title")
                job["space_title"] = summary.get("space_title")
                job["stats"] = summary.get("stats") or job.get("stats")
                job["pages"] = summary.get("pages") or []
                job["warnings"] = summary.get("warnings") or []
                job["skipped_pages"] = summary.get("skipped_pages") or []
                job["assets"] = summary.get("assets") or []
                job["phase"] = "packaging"
                job["message"] = "Упаковываем ZIP-архив…"
                job["progress"]["percent"] = max(97, int(job["progress"].get("percent", 0)))
                self._append_log(job, "info", "Собираем ZIP-архив…")
                self._save_locked(job)

            archive_root = make_archive_root_name(
                str(summary.get("title") or "buildin-export"),
                str(summary.get("root_page_id") or job_id),
            )
            archive_name = archive_root + ".zip"
            archive_file = self.archive_path(job_id)
            build_archive(export_dir, archive_file, archive_root)
            archive_size = archive_file.stat().st_size

            public_result = {
                k: v
                for k, v in summary.items()
                if k not in {"pages", "assets", "warnings", "skipped_pages"}
            }
            public_result["archive_name"] = archive_name
            public_result["archive_size"] = archive_size
            public_result["archive_root"] = archive_root

            with self._lock:
                job = self._jobs[job_id]
                job["result"] = public_result
                job["status"] = "completed"
                job["phase"] = "done"
                job["message"] = "Готово — можно скачивать Markdown-архив."
                job["finished_at"] = _now_iso()
                job["progress"]["percent"] = 100
                self._append_log(job, "info", "Экспорт завершён. ZIP-архив готов.")
                self._save_locked(job)
        except Exception as exc:  # noqa: BLE001
            message = self._friendly_error(exc)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                job["status"] = "failed"
                job["phase"] = "error"
                job["message"] = message
                job["error"] = {"message": message}
                job["finished_at"] = _now_iso()
                self._append_log(job, "error", message)
                try:
                    self._job_dir(job_id).mkdir(parents=True, exist_ok=True)
                    with open(self._job_dir(job_id) / "error.log", "w", encoding="utf-8") as handle:
                        handle.write(traceback.format_exc())
                except OSError:
                    pass
                try:
                    self._save_locked(job)
                except OSError:
                    pass

    @staticmethod
    def _friendly_error(exc: Exception) -> str:
        if isinstance(exc, (ExportError, UrlError)):
            return str(exc)
        if isinstance(exc, BuildinError):
            return exc.message
        return f"Внутренняя ошибка экспорта: {exc}"

    # --------------------------------------------------------------- events
    def _append_log(self, job: dict, level: str, message: str) -> None:
        if not message:
            return
        message = str(message).strip()
        if len(message) > 1200:
            message = message[:1197] + "…"
        log = job.setdefault("log", [])
        log.append({"at": _now_iso(), "level": level, "message": message})
        if len(log) > 120:
            del log[: len(log) - 120]

    @staticmethod
    def _merge_page(job: dict, page: dict) -> None:
        pages = job.setdefault("pages", [])
        existing = next((p for p in pages if p.get("id") == page.get("id")), None)
        if existing is None:
            pages.append(copy.deepcopy(page))
        else:
            existing.update(copy.deepcopy(page))

    @staticmethod
    def _recalculate_percent(job: dict) -> None:
        progress = job.get("progress") or {}
        phase = job.get("phase")
        percent = float(progress.get("percent", 0) or 0)
        pages_done = progress.get("pages_done", 0) or 0
        pages_total = progress.get("pages_total", 0) or 0
        assets_done = progress.get("assets_done", 0) or 0
        assets_total = progress.get("assets_total", 0) or 0
        render_done = progress.get("render_done", 0) or 0
        render_total = progress.get("render_total", 0) or 0

        if phase == "fetching":
            fraction = pages_done / max(pages_total, pages_done, 1)
            target = 4 + 41 * fraction
        elif phase == "downloading":
            target = 45 + 40 * (assets_done / max(assets_total, 1)) if assets_total else 48
        elif phase == "rendering":
            target = 86 + 10 * (render_done / max(render_total, 1)) if render_total else 88
        elif phase == "packaging":
            target = 97.0
        elif phase == "done":
            target = 100.0
        elif phase == "error":
            target = percent
        else:
            target = 0.0
        progress["percent"] = int(max(percent, min(100.0, target)))
        job["progress"] = progress

    @staticmethod
    def _page_title(page: dict) -> str:
        return str(page.get("title") or "Без названия")

    def _handle_event(self, job_id: str, event: dict) -> None:
        event_name = event.get("event")
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            progress = job.setdefault("progress", {})
            if event_name == "phase":
                phase = str(event.get("phase") or "")
                if phase in {"fetching", "downloading", "rendering", "packaging", "done", "error"}:
                    job["phase"] = phase
                if event.get("message"):
                    job["message"] = str(event["message"])
                    self._append_log(job, "info", str(event["message"]))
            elif event_name == "page_loaded":
                page = event.get("page") or {}
                self._merge_page(job, page)
                progress["pages_done"] = int(event.get("pages_done") or 0)
                progress["pages_total"] = max(
                    int(event.get("pages_total") or 0), len(job.get("pages") or [])
                )
                if page.get("depth") == 0:
                    job["title"] = page.get("title") or job.get("title")
                self._append_log(
                    job,
                    "info",
                    f"Загружена страница ({progress['pages_done']}/{progress['pages_total']}): {self._page_title(page)}",
                )
            elif event_name == "page_discovered":
                progress["pages_total"] = max(
                    int(progress.get("pages_total") or 0),
                    int(event.get("pages_total") or 0),
                    len(job.get("pages") or []),
                )
            elif event_name == "page_failed":
                progress["pages_done"] = int(event.get("pages_done") or progress.get("pages_done", 0))
                progress["pages_total"] = max(
                    int(event.get("pages_total") or 0), progress.get("pages_total", 0)
                )
            elif event_name == "pages_ready":
                job["pages"] = copy.deepcopy(event.get("pages") or [])
                progress["pages_done"] = int(event.get("pages_done") or len(job["pages"]))
                progress["pages_total"] = int(event.get("pages_total") or len(job["pages"]))
                progress["render_total"] = len(job["pages"])
                self._append_log(
                    job, "info", f"Дерево страниц построено: {len(job['pages'])} стр. Начинаем скачивание вложений."
                )
            elif event_name == "assets_planned":
                progress["assets_total"] = int(event.get("total") or 0)
                progress["assets_done"] = int(event.get("assets_downloaded", 0) or 0) + int(
                    event.get("assets_skipped", 0) or 0
                ) + int(event.get("assets_failed", 0) or 0)
                self._append_log(
                    job,
                    "info",
                    f"Вложений найдено: {progress['assets_total']}. "
                    f"Уже готово/пропущено: {progress['assets_done']}.",
                )
            elif event_name == "asset_progress":
                for key in (
                    "assets_total", "assets_done", "assets_downloaded", "assets_skipped", "assets_failed"
                ):
                    if key in event:
                        progress[key] = int(event.get(key) or 0)
            elif event_name == "page_rendered":
                progress["render_done"] = int(event.get("pages_done") or 0)
                progress["render_total"] = int(event.get("pages_total") or progress.get("render_total", 0) or 0)
                path = event.get("path") or ""
                self._append_log(job, "info", f"Собран Markdown: {path}")
            elif event_name == "complete":
                # Итоговые поля заполнит _run_job после сборки архива.
                pass
            self._recalculate_percent(job)
            try:
                self._save_locked(job)
            except OSError:
                pass
