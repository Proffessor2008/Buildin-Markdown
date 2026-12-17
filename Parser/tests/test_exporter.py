import json
import shutil
import unittest
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from buildin_export.client import BuildinError
from buildin_export.exporter import (
    BuildinExporter,
    ExportOptions,
    build_archive,
    find_page_links,
    iter_content_blocks,
)
from buildin_export.renderer import escape_text


@contextmanager
def workspace_temp():
    root = Path(__file__).resolve().parent / '.tmp'
    root.mkdir(exist_ok=True)
    path = root / ('case-' + uuid.uuid4().hex[:8])
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)

ROOT = "11111111-1111-4111-8111-111111111111"
CHILD = "22222222-2222-4222-8222-222222222222"
GRANDCHILD = "33333333-3333-4333-8333-333333333333"
IMAGE = "44444444-4444-4444-8444-444444444444"
ROW = "55555555-5555-4555-8555-555555555555"
ROW_NOTE = "66666666-6666-4666-8666-666666666666"
TEST_URL = "https://buildin.ai/test/share/" + ROOT


def seg(text, **enhancer):
    return {"type": 0, "text": text, "enhancer": enhancer}


def make_block(uuid, btype, *, text="", segments=None, sub_nodes=None, **data):
    if segments is None:
        segments = [seg(text)] if text else []
    data["segments"] = segments
    return {
        "uuid": uuid,
        "type": btype,
        "title": text,
        "data": data,
        "subNodes": sub_nodes or [],
        "status": 1,
    }


def make_docs():
    root_children = ["h-root", "p-root", IMAGE, "page-child", "video"]
    root = make_block(ROOT, 0, text="Корень", sub_nodes=root_children)
    heading = make_block("h-root", 7, text="Введение", level=2)
    para = make_block("p-root", 1, segments=[
        seg("Жирный", bold=True),
        seg(" и ссылка: "),
        {"type": 3, "url": "https://example.com/doc", "text": "сайт", "enhancer": {}},
        seg("; ещё "),
        {"type": 3, "url": "https://buildin.ai/test/share/" + CHILD + "?code=abc", "text": "внутрь ветки", "enhancer": {}},
    ])
    image = make_block(IMAGE, 14, text="диаграмма.png", display="image", ossName="s3/a/image.png", size=8, extName="png")
    child = make_block(CHILD, 0, text="Дочерняя")  # page-блок в родительском документе
    video = make_block("video", 14, text="видео.mp4", display="video", ossName="s3/a/video.mp4", size=100 * 1024 * 1024, extName="mp4")
    docs = {ROOT: {"blocks": {"root": root} | {b["uuid"]: b for b in (heading, para, image, child, video)}}}
    root_full = make_block(ROOT, 0, text="Корень", sub_nodes=root_children)
    docs[ROOT]["blocks"][ROOT] = root_full

    back = make_block("p-back", 1, segments=[{"type": 3, "url": TEST_URL + "?x=1", "text": "Назад к корню", "enhancer": {}}])
    child_text = make_block("p-child", 1, text="Текст дочерней страницы.")
    child_root = make_block(CHILD, 0, text="Дочерняя", sub_nodes=["p-child", "p-back"])
    docs[CHILD] = {"blocks": {CHILD: child_root, "p-child": child_text, "p-back": back}}
    return docs


class FakeClient:
    def __init__(self, docs):
        self.docs = docs
        self.calls = []

    def fetch_document(self, doc_id):
        self.calls.append(("doc", doc_id))
        if doc_id not in self.docs:
            raise BuildinError("Страница не найдена.", kind="not_found")
        return self.docs[doc_id]

    def fetch_public_data(self, doc_id):
        return {"spaceTitle": "Тестовое пространство"}

    def create_urls(self, batch):
        self.calls.append(("urls", list(batch)))
        return ["https://cdn.invalid/" + item["blockId"] + ".bin" for item in batch]


def download_side_effect(url, destination, max_bytes):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = b"fake-image"
    destination.write_bytes(payload)
    return len(payload)


class ExporterTests(unittest.TestCase):
    def test_tree_markdown_assets_manifest_and_zip(self):
        docs = make_docs()
        client = FakeClient(docs)
        with workspace_temp() as temp:
            root = Path(temp)
            export_dir = root / "export"
            with patch("buildin_export.exporter.download_file", side_effect=download_side_effect):
                result = BuildinExporter(client).export(
                    TEST_URL, export_dir, ExportOptions(max_pages=20, max_depth=5, max_asset_mb=1)
                )
            self.assertEqual(result["title"], "Корень")
            self.assertEqual(len(result["pages"]), 2)
            self.assertEqual(result["stats"]["assets_total"], 2)
            self.assertEqual(result["stats"]["assets_downloaded"], 1)
            self.assertEqual(result["stats"]["assets_skipped"], 1)
            self.assertGreaterEqual(len(result["warnings"]), 1)  # видео не скачано из-за лимита

            index = (export_dir / "index.md").read_text("utf-8")
            self.assertIn("# Корень", index)
            self.assertIn("## Введение", index)
            self.assertIn("**Жирный**", index)
            self.assertIn("[сайт](https://example.com/doc)", index)
            child_path = result["pages"][1]["path"]
            self.assertTrue(child_path.startswith("pages/") and child_path.endswith("/index.md"))
            self.assertIn("](%s)" % child_path, index)
            self.assertIn("![диаграмма.png](assets/диаграмма--44444444.png)", index)
            self.assertIn("видео.mp4", index)
            self.assertTrue((export_dir / "assets" / "диаграмма--44444444.png").is_file())
            self.assertEqual((export_dir / "assets" / "диаграмма--44444444.png").read_bytes(), b"fake-image")

            child_md = (export_dir / child_path).read_text("utf-8")
            self.assertIn("# Дочерняя", child_md)
            self.assertIn("Текст дочерней страницы.", child_md)
            self.assertIn("../../index.md", child_md)  # обратная ссылка на root
            self.assertIn("Родительская страница", child_md)

            manifest = json.loads((export_dir / "manifest.json").read_text("utf-8"))
            self.assertEqual(manifest["root_page_id"], ROOT)
            self.assertEqual(manifest["space_title"], "Тестовое пространство")
            self.assertEqual(len(manifest["pages"]), 2)
            statuses = sorted(a["status"] for a in manifest["assets"])
            self.assertEqual(statuses, ["downloaded", "skipped"])
            self.assertEqual(manifest["pages"][0]["path"], "index.md")

            archive = build_archive(export_dir, root / "result.zip", "buildin-test")
            with zipfile.ZipFile(archive) as zf:
                names = zf.namelist()
                self.assertTrue(all(n.startswith("buildin-test/") for n in names))
                self.assertIn("buildin-test/index.md", names)
                self.assertIn("buildin-test/manifest.json", names)
                self.assertTrue(any(n.endswith("assets/диаграмма--44444444.png") for n in names))

    def test_max_pages_limit_stops_crawl(self):
        docs = make_docs()
        client = FakeClient(docs)
        with workspace_temp() as temp:
            with patch("buildin_export.exporter.download_file", side_effect=download_side_effect):
                result = BuildinExporter(client).export(
                    TEST_URL, Path(temp) / "e", ExportOptions(max_pages=1, max_asset_mb=1)
                )
            self.assertEqual(len(result["pages"]), 1)
            self.assertEqual(result["stats"]["links_skipped"], 1)
            self.assertTrue(any("лимит страниц" in w for w in result["warnings"]))
            self.assertNotIn(CHILD, [p["id"] for p in result["pages"]])

    def test_root_error_is_export_error(self):
        class BrokenClient(FakeClient):
            def fetch_document(self, doc_id):
                raise BuildinError("Страница не опубликована.", kind="auth")
        with workspace_temp() as temp:
            with self.assertRaises(Exception) as ctx:
                BuildinExporter(BrokenClient({})).export(TEST_URL, Path(temp) / "e", ExportOptions())
            self.assertIn("не опубликована", str(ctx.exception))


class GraphTests(unittest.TestCase):
    def test_find_page_links_skips_collection_rows_but_walks_their_content(self):
        root = make_block(ROOT, 0, sub_nodes=["p1", "cv"])
        p1 = make_block("p1", 1, segments=[{"type": 3, "url": "https://buildin.ai/share/" + CHILD, "text": "child", "enhancer": {}}])
        row = make_block(ROW, 0, text="Строка", sub_nodes=[ROW_NOTE])
        row_note = make_block(ROW_NOTE, 1, segments=[{"type": 4, "uuid": GRANDCHILD, "text": "внутри строки", "enhancer": {}}])
        not_content = make_block("nested-page-child", 0, text="Вложенная")
        cv = make_block("cv", 19, text="Таблица", sub_nodes=[ROW], schema={"title": {"name": "Name", "type": "title"}})
        blocks = {b["uuid"]: b for b in (root, p1, row, row_note, cv, not_content)}
        links = find_page_links(ROOT, blocks)
        self.assertEqual([l["target_id"] for l in links], [CHILD, GRANDCHILD])
        content_ids = {b["uuid"] for b in iter_content_blocks(ROOT, blocks)}
        self.assertIn(ROW, content_ids)
        self.assertIn(ROW_NOTE, content_ids)
        self.assertNotIn(not_content["uuid"], content_ids)


if __name__ == "__main__":
    unittest.main()