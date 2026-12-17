import io
import os
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from buildin_export import cli


class ServeEnvTests(unittest.TestCase):
    def _run(self, argv, env):
        captured = {}

        def fake_run_server(**kwargs):
            captured.update(kwargs)
            return 0

        with patch.dict(os.environ, env, clear=False), patch(
            "buildin_export.server.run_server", side_effect=fake_run_server
        ):
            code = cli.main(argv)
        return code, captured

    def test_serve_reads_host_port_data_dir_from_environment(self):
        code, captured = self._run(
            ["serve", "--no-browser"],
            {"HOST": "0.0.0.0", "PORT": "8080", "DATA_DIR": "/home/app/data"},
        )
        self.assertEqual(code, 0)
        self.assertEqual(captured, {
            "host": "0.0.0.0", "port": 8080,
            "data_dir": "/home/app/data", "open_browser": False,
        })

    def test_explicit_flags_override_environment(self):
        code, captured = self._run(
            ["serve", "--host", "127.0.0.1", "--port", "9001", "--data-dir", "custom", "--no-browser"],
            {"HOST": "0.0.0.0", "PORT": "8080", "DATA_DIR": "/home/app/data"},
        )
        self.assertEqual(code, 0)
        self.assertEqual(captured, {
            "host": "127.0.0.1", "port": 9001,
            "data_dir": "custom", "open_browser": False,
        })

    def test_bad_port_environment_is_reported(self):
        err = io.StringIO()
        with patch.dict(os.environ, {"PORT": "not-a-port"}, clear=False), redirect_stderr(err):
            code = cli.main(["serve", "--no-browser"])
        self.assertEqual(code, 2)
        self.assertIn("Некорректный порт", err.getvalue())


if __name__ == "__main__":
    unittest.main()
