#!/usr/bin/env python3
"""旧版 GUI 启动入口。"""

from vcompress import __version__
from vcompress.gui import VideoCompressApp, main

__all__ = ["VideoCompressApp", "_setup_style", "__version__", "main"]


def _setup_style(root) -> None:
    from vcompress.gui_style import setup_style

    setup_style(root)


if __name__ == "__main__":
    raise SystemExit(main())
