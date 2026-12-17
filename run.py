#!/usr/bin/env python3
"""Быстрый запуск веб-интерфейса: python run.py [--port 8000] [--no-browser]."""

from __future__ import annotations

import sys

from buildin_export.cli import main

if __name__ == "__main__":
    args = sys.argv[1:]
    # Без подкоманды run.py запускает сервер (как двойной клик по start.bat).
    if not args or args[0].startswith("-"):
        args = ["serve", *args]
    raise SystemExit(main(args))
