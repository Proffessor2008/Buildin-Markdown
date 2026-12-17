import unittest
from pathlib import Path

from buildin_export import server

WEB = Path(__file__).resolve().parents[1] / "buildin_export" / "web"


class WebAssetsTests(unittest.TestCase):
    def test_reader_vendor_assets_exist_and_are_registered(self):
        for name in ("marked.umd.js", "purify.min.js", "LICENSE-marked.md", "LICENSE-dompurify.txt"):
            self.assertTrue((WEB / "vendor" / name).is_file(), name)
        self.assertIn("vendor/marked.umd.js", server.STATIC_FILES)
        self.assertIn("vendor/purify.min.js", server.STATIC_FILES)
        html = (WEB / "index.html").read_text("utf-8")
        self.assertIn("/static/vendor/marked.umd.js", html)
        self.assertIn("/static/vendor/purify.min.js", html)
        self.assertIn("https://github.com/Proffessor2008/Buildin-Markdown", html)
        self.assertIn("Поставьте звёздочку репозиторию на GitHub", html)
        self.assertIn('class="support-card"', html)
        self.assertIn('class="topnav-repo"', html)
        self.assertIn('href="#export-form"', html)
        self.assertIn('class="support-link"', html)
        self.assertIn('.support-card', (WEB / 'styles.css').read_text('utf-8'))
        for element_id in (
            "view-tab-reader", "view-tab-graph", "reader-view", "graph-view",
            "markdown-reader", "markdown-preview", "reader-toc-nav", "branch-graph",
        ):
            self.assertIn('id="' + element_id + '"', html)

    def test_reader_and_graph_code_is_wired(self):
        app = (WEB / "app.js").read_text("utf-8")
        for marker in (
            "function showReaderArticle", "function buildBranchGraph", "function rewriteReaderLinks",
            "function applyView", "function fitGraphToWidth", "window.marked.parse", "DOMPurify.sanitize",
        ):
            self.assertIn(marker, app)
        css = (WEB / "styles.css").read_text("utf-8")
        for marker in (".markdown-reader", ".branch-graph", ".graph-edge", ".graph-node", ".view-tabs"):
            self.assertIn(marker, css)


if __name__ == "__main__":
    unittest.main()