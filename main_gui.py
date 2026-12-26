#!/usr/bin/env python3
"""BattLab 图形界面入口（PyQt6 原生窗口，打包为 BattLab.exe）。

源码运行：python main_gui.py
命令行版本：python main.py info|test|report|demo|doctor
"""
import sys

if __name__ == "__main__":
    from battlab.qt_ui import main

    sys.exit(main())
