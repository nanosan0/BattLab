#!/usr/bin/env python3
"""BattLab 启动入口。

用法见 README.md，或运行：python main.py --help
"""
import sys

if __name__ == "__main__":
    from battlab.cli import main

    sys.exit(main())
