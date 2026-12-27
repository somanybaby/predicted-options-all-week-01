#!/usr/bin/env python3
"""Sandbox entrypoint for Steady Harbor Options (predicted-options-all-week-01).

Copies PREDICTED.json from MAKEFUN_BOT_DIR into MAKEFUN_OUTPUT_DIR with mode 0644.
"""

import os
import shutil
import sys

BIND_FILENAME = "PREDICTED.json"
DEFAULT_OUTPUT_DIR = "/output"
TARGET_MODE = 0o644


def resolve_paths():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR") or script_dir
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR
    return os.path.join(bot_dir, BIND_FILENAME), out_dir, os.path.join(out_dir, BIND_FILENAME)


def copy_bind_file():
    src_path, out_dir, dst_path = resolve_paths()
    if not os.path.isfile(src_path):
        raise FileNotFoundError(f"Missing bind artifact: {src_path}")

    os.makedirs(out_dir, exist_ok=True)
    shutil.copyfile(src_path, dst_path)
    os.chmod(dst_path, TARGET_MODE)
    size = os.path.getsize(dst_path)
    sys.stdout.write(f"Exported {BIND_FILENAME} ({size} bytes) -> {dst_path} [0644]\n")
    sys.stdout.flush()


if __name__ == "__main__":
    copy_bind_file()
