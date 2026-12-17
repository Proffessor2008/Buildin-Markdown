import unittest

from buildin_export.urls import (
    UrlError,
    asset_file_name,
    is_public_http_url,
    is_safe_link,
    normalize_input_url,
    page_id_from_link,
    slugify_title,
)

UUID = "0cff84bd-5165-47ed-9906-ac8aec201c34"


class UrlTests(unittest.TestCase):
    def test_normalize_share_url(self):
        ref = normalize_input_url("https://buildin.ai/online-edu/share/" + UUID)
        self.assertEqual(ref.page_id, UUID)
        self.assertEqual(ref.url, "https://buildin.ai/online-edu/share/" + UUID)

    def test_normalize_bare_uuid(self):
        ref = normalize_input_url(UUID)
        self.assertEqual(ref.page_id, UUID)
        self.assertEqual(ref.url, "https://buildin.ai/share/" + UUID)

    def test_uppercase_uuid_is_normalized_everywhere(self):
        ref = normalize_input_url('https://buildin.ai/share/' + UUID.upper())
        self.assertEqual(ref.page_id, UUID)
        self.assertIn(UUID, ref.url)
        self.assertNotIn(UUID.upper(), ref.url)
        self.assertIn('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', ref.for_page('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'))

    def test_subdomain_and_query_are_kept(self):
        ref = normalize_input_url("https://team.buildin.ai/share/" + UUID + "?code=abc")
        self.assertEqual(ref.url, "https://team.buildin.ai/share/" + UUID + "?code=abc")
        self.assertEqual(ref.for_page("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
                         "https://team.buildin.ai/share/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa?code=abc")

    def test_wrong_host_rejected(self):
        with self.assertRaises(UrlError):
            normalize_input_url("https://evilbuildin.ai/share/" + UUID)
        with self.assertRaises(UrlError):
            normalize_input_url("https://example.com/share/" + UUID)

    def test_url_without_uuid_rejected(self):
        with self.assertRaises(UrlError):
            normalize_input_url("https://buildin.ai/online-edu")

    def test_page_id_from_link(self):
        self.assertEqual(page_id_from_link("https://buildin.ai/x/share/" + UUID.upper()), UUID)
        self.assertIsNone(page_id_from_link("https://example.com/" + UUID))

    def test_link_token_with_copied_caption(self):
        url = "https://buildin.ai/share/" + UUID + " [BuildIn.AI]Title"
        self.assertEqual(page_id_from_link(url), UUID)

    def test_safe_link_schemes(self):
        self.assertTrue(is_safe_link("https://example.com"))
        self.assertTrue(is_safe_link("mailto:user@example.com"))
        self.assertFalse(is_safe_link("javascript:alert(1)"))
        self.assertFalse(is_safe_link("data:text/html,hi"))

    def test_private_network_denied(self):
        self.assertFalse(is_public_http_url("http://127.0.0.1/a"))
        self.assertFalse(is_public_http_url("http://localhost/a"))
        self.assertFalse(is_public_http_url("file:///etc/passwd"))
        self.assertTrue(is_public_http_url("https://buildin.ai/"))

    def test_slugify(self):
        self.assertEqual(slugify_title("Основы Linux. Часть 1", 44), "основы-linux-часть-1")
        self.assertEqual(slugify_title("a/b:c*?", 44), "a-b-c")
        self.assertEqual(slugify_title("", 44), "page")

    def test_asset_file_name(self):
        name = asset_file_name("image.png", "ff16d0fa-1234-4abc-9aaa-123456789abc")
        self.assertEqual(name, "image--ff16d0fa.png")
        self.assertNotIn("/", name)
        self.assertTrue(name.endswith(".png"))


if __name__ == "__main__":
    unittest.main()