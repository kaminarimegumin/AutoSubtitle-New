# -*- coding: utf-8 -*-
"""统一入口：无参数启动新版 GUI；有参数时完整转交新版 CLI。"""
import os
import sys


def _widen_console_encoding():
    """让打包后的 exe 在 cmd 里正常显示日文/中文，而不是一串问号。

    PyInstaller 的 exe 走 Windows 默认代码页（简中为 936），日文文件名和
    中文提示无法编码，控制台会打印乱码。这里把代码页切到 UTF-8 并让
    stdout/stderr 使用 UTF-8；GUI（无控制台）模式两处都静默跳过。
    """
    if os.name != 'nt':
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


def main():
    _widen_console_encoding()
    if len(sys.argv) > 1:
        from cli import main as cli_main
        return cli_main()
    from gui_app import run_gui
    return run_gui()


if __name__ == '__main__':
    raise SystemExit(main())
