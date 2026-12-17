import unittest

from buildin_export.renderer import MarkdownRenderer, escape_text, plain_text
from buildin_export.urls import normalize_input_url

PAGE = "11111111-1111-4111-8111-111111111111"
CHILD = "22222222-2222-4222-8222-222222222222"
URL = normalize_input_url("https://buildin.ai/share/" + PAGE)


def block(uuid, btype, *, text=None, segments=None, sub_nodes=None, **data):
    if segments is None:
        segments = [{"type": 0, "text": text or "", "enhancer": {}}]
    if "segments" not in data:
        data["segments"] = segments
    return {"uuid": uuid, "type": btype, "title": text or "", "data": data, "subNodes": sub_nodes or [], "status": 1}


def render(blocks, page=PAGE, path="index.md", pages=None, assets=None):
    pages = pages or {page: {"title": "Root", "path": path, "source_url": "https://buildin.ai/share/" + page}}
    if page not in blocks:
        blocks = dict(blocks)
        blocks[page] = {"uuid": page, "type": 0, "title": "Root", "data": {"segments": []}, "subNodes": list(blocks.keys()), "status": 1}
    r = MarkdownRenderer(blocks, page_id=page, page_path=path, pages=pages, assets=assets or {}, url_builder=URL)
    return r.render_body()


class RendererTests(unittest.TestCase):
    def test_paragraph_and_inline_formatting(self):
        b = block("p1", 1, segments=[
            {"type": 0, "text": "Обычный ", "enhancer": {}},
            {"type": 0, "text": "жирный", "enhancer": {"bold": True}},
            {"type": 0, "text": " текст", "enhancer": {}},
        ])
        out = render({"p1": b})
        self.assertEqual(out, "Обычный **жирный** текст")

    def test_inline_code_style_gets_single_backticks(self):
        b = block("p1", 1, segments=[{"type": 0, "text": "sudo", "enhancer": {"code": True, "bold": True}}])
        self.assertIn("**`sudo`**", render({"p1": b}))

    def test_link_and_page_link(self):
        pages = {PAGE: {"title": "Root", "path": "index.md"}, CHILD: {"title": "Child", "path": "pages/01-child--22222222/index.md"}}
        p = block("p1", 1, segments=[{"type": 3, "url": "https://buildin.ai/share/" + CHILD, "text": "внутрь", "enhancer": {}}])
        out = render({"p1": p}, pages=pages)
        self.assertIn("[внутрь](pages/01-child--22222222/index.md)", out)

    def test_nested_list_and_ordered_numbers(self):
        b1 = block("l1", 4, text="Родитель", sub_nodes=["l2"])
        b2 = block("l2", 4, text="Ребёнок")
        b3 = block("o1", 5, text="Первый", **{"format": {"listStartIndex": 3}})
        b4 = block("o2", 5, text="Второй")
        out = render({"l1": b1, "l2": b2, "o1": b3, "o2": b4})
        self.assertIn("- Родитель\n\n  - Ребёнок", out)
        self.assertIn("3. Первый\n\n4. Второй", out)

    def test_code_fence_handles_backticks_and_language(self):
        b = block("c1", 25, text="echo ``hi``", **{"format": {"language": "Shell"}})
        out = render({"c1": b})
        self.assertTrue(out.startswith("```bash\n"))
        self.assertIn("echo ``hi``", out)

    def test_table_with_collection_properties(self):
        cols = ["c1", "c2"]
        row1 = {"uuid": "r1", "type": 28, "data": {"collectionProperties": {"c1": [{"type": 0, "text": "A"}], "c2": [{"type": 0, "text": "B"}]}}, "subNodes": []}
        row2 = {"uuid": "r2", "type": 28, "data": {"collectionProperties": {"c1": [{"type": 0, "text": "x|y"}], "c2": []}}, "subNodes": []}
        tb = {"uuid": "tbl", "type": 27, "data": {"format": {"tableBlockColumnOrder": cols}}, "subNodes": ["r1", "r2"]}
        out = render({"tbl": tb, "r1": row1, "r2": row2})
        self.assertIn("| A | B |", out)
        self.assertIn("| x\\|y |  |", out)

    def test_collection_view_renders_records_and_children(self):
        schema = {"title": {"name": "Name", "type": "title"}, "st": {"name": "Status", "type": "select"}}
        row = {"uuid": "row1", "type": 0, "title": "Item", "data": {"segments": [{"type": 0, "text": "Item"}], "collectionProperties": {"st": [{"type": 0, "text": "Done"}]}}, "subNodes": ["note"]}
        cv = {"uuid": "cv", "type": 19, "title": "List", "data": {"segments": [{"type": 0, "text": "List"}], "schema": schema}, "subNodes": ["row1"]}
        note = block("note", 1, text="Подробность")
        out = render({"cv": cv, "row1": row, "note": note})
        self.assertIn("| Name | Status |", out)
        self.assertIn("| Item | Done |", out)
        self.assertIn("### Item", out)
        self.assertIn("Подробность", out)

    def test_escape_does_not_break_plain_text(self):
        self.assertEqual(escape_text("1. not a list"), "1\\. not a list")
        self.assertEqual(escape_text("a*b"), "a\\*b")

    def test_cycle_is_safe(self):
        a = block("a", 4, text="A", sub_nodes=["b"])
        b = block("b", 4, text="B", sub_nodes=["a"])
        out = render({"a": a, "b": b})
        self.assertIn("A", out)
        self.assertIn("B", out)


if __name__ == "__main__":
    unittest.main()