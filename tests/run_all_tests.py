#!/usr/bin/env python3
"""
run_all_tests.py - video-translator 自动化回归测试统一入口（仅开发/维护/主动验证时运行）
用法：
  python tests/run_all_tests.py          # 运行全部回归测试（含 30.5 分钟长视频累积漂移测试）
  python tests/run_all_tests.py --fast   # 快速回归（跳过 30.5 分钟长视频生成）
"""
import argparse
import os
import sys
import unittest
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="video-translator 自动化回归测试套件")
    parser.add_argument("--fast", action="store_true", help="跳过 30.5 分钟长视频测试以加快日常开发回归")
    args = parser.parse_args()

    os.environ["VT_RUN_LONG_TEST"] = "0" if args.fast else "1"
    tests_dir = Path(__file__).resolve().parent
    loader = unittest.TestLoader()
    suite = loader.discover(str(tests_dir), pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
