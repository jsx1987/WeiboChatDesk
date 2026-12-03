# -*- coding: utf-8 -*-
"""手动执行一次滚动保留清理（规则见 backend/retention.py，参数取自 config.json）。

用法：
  python scripts/storage_clean.py --dry-run   # 只统计会删什么
  python scripts/storage_clean.py             # 真正执行
  python scripts/storage_clean.py --days 5    # 临时覆盖 retention_days
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import retention, settings  # noqa: E402


def _mb(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="只统计，不删除")
    ap.add_argument("--days", type=int, help="临时覆盖 retention_days")
    args = ap.parse_args()

    cfg = dict(settings.load_config())
    if args.days is not None:
        cfg["retention_days"] = args.days
    if cfg.get("demo_mode"):
        print("演示模式不执行清理")
        return 1
    if not int(cfg.get("retention_days") or 0) and not int(cfg.get("image_max_side") or 0):
        print("config.json 里 retention_days 和 image_max_side 都是 0：没有要做的事")
        return 0

    before = retention.usage(cfg)
    res = retention.run(cfg, dry_run=args.dry_run)
    print(f"保留最近 {cfg.get('retention_days') or '全部'} 天"
          + (f"（起点 {res['cutoff']}）" if res["cutoff"] else ""))
    print(f"{'将' if args.dry_run else '已'}删除：消息 {res['messages']} 条，"
          f"媒体文件 {res['files']} 个 {_mb(res['file_bytes'])}，"
          f"缓存 {res['cache_files']} 个 {_mb(res['cache_bytes'])}")
    if not args.dry_run:
        print(f"已压缩：{res['compressed']} 张，节省 {_mb(res['compressed_saved'])}")
        after = retention.usage(cfg)
        print(f"占用：{_mb(before['total'])} → {_mb(after['total'])}")
    else:
        print(f"当前占用：{_mb(before['total'])}（预演不压缩，压缩效果以实际执行为准）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
