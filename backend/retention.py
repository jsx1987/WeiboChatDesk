# -*- coding: utf-8 -*-
"""滚动保留：只留最近 N 天（北京时间自然日），更早的消息 / 媒体 / 缓存定期删掉。

配置（config.json）：
  retention_days  0=全部保留（默认，与原行为一致）；N>0=保留今天在内的最近 N 天
  image_max_side  0=不压缩（默认）；>0 时把长边超过它的 JPEG 原图缩小
  image_quality   压缩质量（默认 85）

清理范围只限 media_root 与 cache_root 之下；演示模式不运行。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from pathlib import Path

log = logging.getLogger("weibochatdesk.retention")

DAY_MS = 86400000
BJ_OFFSET_MS = 8 * 3600000
LOG_MAX_BYTES = 10 * 1024 * 1024     # 日志超过 10MB 截断
LOG_KEEP_BYTES = 2 * 1024 * 1024     # 截断后保留最后 2MB
_CACHE_SUBDIRS = ("proxy", "video", "audio", "links")


def cutoff_ms(cfg: dict, now_ms: int | None = None) -> int:
    """保留期起点（北京时间某天 00:00 的毫秒时间戳）；未开启保留返回 0。"""
    try:
        days = int(cfg.get("retention_days") or 0)
    except (TypeError, ValueError):
        days = 0
    if days <= 0:
        return 0
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    today0 = now - ((now + BJ_OFFSET_MS) % DAY_MS)
    return today0 - (days - 1) * DAY_MS


def raw_time_ms(raw: dict) -> int:
    """REST / CometD 原始消息的发送时间（毫秒）；取不到返回 0（调用方按「保留」处理）。"""
    if not isinstance(raw, dict):
        return 0
    info = raw.get("info") if isinstance(raw.get("info"), dict) else raw
    t = info.get("time") or raw.get("time") or 0
    try:
        t = int(t)
    except (TypeError, ValueError):
        return 0
    return t * 1000 if 0 < t < 1_000_000_000_000 else t


def _under(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def shrink_jpeg(path: str, max_side: int, quality: int = 85,
                min_bytes: int = 512 * 1024) -> int:
    """把 JPEG 缩到长边 <= max_side，原路径原扩展名覆盖；返回节省的字节数（未处理为 0）。

    只处理 .jpg/.jpeg；小于 min_bytes 且尺寸已达标的跳过；省不到 10% 就保留原文件。
    """
    if max_side <= 0 or not str(path).lower().endswith((".jpg", ".jpeg")):
        return 0
    try:
        before = os.path.getsize(path)
        from PIL import Image, ImageOps
        with Image.open(path) as im:
            if im.format != "JPEG":
                return 0
            if max(im.size) <= max_side and before < min_bytes:
                return 0
            im = ImageOps.exif_transpose(im)      # 去掉 EXIF 前先把方向转正
            im.thumbnail((max_side, max_side), Image.LANCZOS)
            if im.mode != "RGB":
                im = im.convert("RGB")
            tmp = f"{path}.{os.getpid()}.shrink"
            im.save(tmp, "JPEG", quality=int(quality), optimize=True, progressive=True)
        after = os.path.getsize(tmp)
        # 至少省 10% 才替换：已压缩过的图再编码只会省几个字节，却每次都多一轮画质损失
        if after > before * 0.9:
            os.unlink(tmp)
            return 0
        os.replace(tmp, path)
        return before - after
    except Exception as e:
        log.warning("压缩失败 %s: %s", path, e)
        try:
            os.unlink(f"{path}.{os.getpid()}.shrink")
        except OSError:
            pass
        return 0


def _dir_size(p: Path) -> int:
    total = 0
    for dp, _dn, fns in os.walk(p):
        for fn in fns:
            try:
                total += os.path.getsize(os.path.join(dp, fn))
            except OSError:
                pass
    return total


def usage(cfg: dict) -> dict:
    """各部分磁盘占用（字节）+ 消息时间范围。"""
    db = Path(cfg.get("db_path") or "")
    media = Path(cfg.get("media_root") or "")
    cache = Path(cfg.get("cache_root") or "")
    out = {
        "media": _dir_size(media) if media.is_dir() else 0,
        "cache": _dir_size(cache) if cache.is_dir() else 0,
        "db": sum(os.path.getsize(f) for f in (db, Path(f"{db}-wal"), Path(f"{db}-shm"))
                  if f.is_file()),
        "messages": 0, "oldest_ts": 0, "newest_ts": 0,
        "retention_days": int(cfg.get("retention_days") or 0),
        "image_max_side": int(cfg.get("image_max_side") or 0),
    }
    if db.is_file():
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            n, lo, hi = c.execute(
                "SELECT COUNT(*), MIN(created_at), MAX(created_at) FROM messages").fetchone()
            c.close()
            out.update(messages=n or 0, oldest_ts=lo or 0, newest_ts=hi or 0)
        except Exception as e:
            log.debug("usage db: %s", e)
    out["total"] = out["media"] + out["cache"] + out["db"]
    return out


def run(cfg: dict, dry_run: bool = False, now_ms: int | None = None) -> dict:
    """执行一次清理，返回统计。dry_run=True 只统计不删除。"""
    res = {"dry_run": dry_run, "cutoff": 0, "messages": 0, "files": 0, "file_bytes": 0,
           "cache_files": 0, "cache_bytes": 0, "compressed": 0, "compressed_saved": 0,
           "gids": [], "vacuum": False, "error": None}
    if cfg.get("demo_mode"):
        res["error"] = "demo"
        return res
    cut = cutoff_ms(cfg, now_ms)
    res["cutoff"] = cut
    media_root = Path(cfg.get("media_root") or "")
    cache_root = Path(cfg.get("cache_root") or "")
    db_path = cfg.get("db_path") or ""

    if cut and db_path and Path(db_path).is_file():
        _prune_db(db_path, cut, media_root, dry_run, res)
    if cut and cache_root.is_dir():
        _prune_cache(cache_root, cut, dry_run, res)
    max_side = int(cfg.get("image_max_side") or 0)
    if max_side > 0 and media_root.is_dir():
        q = int(cfg.get("image_quality") or 85)
        for p in sorted((media_root / "images").glob("*")) if (media_root / "images").is_dir() else []:
            if not p.is_file() or not p.name.lower().endswith((".jpg", ".jpeg")):
                continue
            if dry_run:
                continue
            saved = shrink_jpeg(str(p), max_side, q)
            if saved:
                res["compressed"] += 1
                res["compressed_saved"] += saved
    if not dry_run:
        _trim_log(Path(cfg.get("cache_root") or "").parent / "logs" / "server.log")
    log.info("保留期清理%s：截止 %s，消息 %d 条，文件 %d 个 %.1fMB，缓存 %d 个 %.1fMB，"
             "压缩 %d 张省 %.1fMB",
             "（预演）" if dry_run else "",
             time.strftime("%Y-%m-%d %H:%M", time.gmtime((cut + BJ_OFFSET_MS) / 1000)) if cut else "-",
             res["messages"], res["files"], res["file_bytes"] / 1048576,
             res["cache_files"], res["cache_bytes"] / 1048576,
             res["compressed"], res["compressed_saved"] / 1048576)
    return res


def _prune_db(db_path: str, cut: int, media_root: Path, dry_run: bool, res: dict) -> None:
    conn = sqlite3.connect(db_path, timeout=60)
    try:
        conn.execute("PRAGMA busy_timeout=60000")
        old = conn.execute(
            "SELECT DISTINCT media_local_path FROM messages "
            "WHERE created_at < ? AND media_local_path != ''", (cut,)).fetchall()
        keep = {r[0] for r in conn.execute(
            "SELECT DISTINCT media_local_path FROM messages "
            "WHERE created_at >= ? AND media_local_path != ''", (cut,))}
        res["messages"] = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE created_at < ?", (cut,)).fetchone()[0]
        res["gids"] = [r[0] for r in conn.execute(
            "SELECT DISTINCT gid FROM messages WHERE created_at < ?", (cut,))]
        victims = []
        for (lp,) in old:
            if lp in keep:
                continue          # 同一文件仍被保留期内的消息引用
            p = Path(lp)
            if p.is_file() and _under(media_root, p):
                victims.append(p)
        res["files"] = len(victims)
        res["file_bytes"] = sum(p.stat().st_size for p in victims)
        if dry_run or not res["messages"]:
            return
        # 先删库再删文件：中途失败最多留下孤儿文件，不会出现「库里有路径、文件没了」的破图
        conn.execute("DELETE FROM messages WHERE created_at < ?", (cut,))
        conn.execute("DELETE FROM media_files WHERE fid NOT IN "
                     "(SELECT fid FROM messages WHERE fid IS NOT NULL AND fid != '')")
        # 成员汇总表按剩余消息重算（插入触发器只会累加，不会因删除而减少）
        conn.execute("DELETE FROM group_senders")
        conn.execute("""
            INSERT INTO group_senders(gid, sender_id, name, cnt, last_ts)
            SELECT gid, sender_id, MAX(sender_name), COUNT(*), MAX(created_at)
            FROM messages WHERE sender_id != 0 GROUP BY gid, sender_id""")
        for gid in res["gids"]:
            row = conn.execute("SELECT MIN(mid), MAX(mid) FROM messages WHERE gid=?",
                               (gid,)).fetchone()
            if row and row[0]:
                conn.execute("UPDATE groups SET min_mid=?, max_mid=? WHERE gid=?",
                             (row[0], row[1], gid))
        conn.commit()
        for p in victims:
            try:
                p.unlink()
            except OSError as e:
                log.warning("删除文件失败 %s: %s", p, e)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            res["vacuum"] = True
        except sqlite3.Error as e:
            log.info("VACUUM 未执行（%s），空间会在之后的写入中复用", e)
    finally:
        conn.close()


def _prune_cache(cache_root: Path, cut: int, dry_run: bool, res: dict) -> None:
    cut_s = cut / 1000
    for sub in _CACHE_SUBDIRS:
        d = cache_root / sub
        if not d.is_dir():
            continue
        for dp, _dn, fns in os.walk(d):
            for fn in fns:
                p = Path(dp) / fn
                try:
                    st = p.stat()
                    if st.st_mtime >= cut_s or not _under(cache_root, p):
                        continue
                    res["cache_files"] += 1
                    res["cache_bytes"] += st.st_size
                    if not dry_run:
                        p.unlink()
                except OSError:
                    pass


def _trim_log(path: Path) -> None:
    try:
        if not path.is_file() or path.stat().st_size <= LOG_MAX_BYTES:
            return
        with open(path, "rb") as f:
            f.seek(-LOG_KEEP_BYTES, os.SEEK_END)
            tail = f.read()
        with open(path, "r+b") as f:     # 原地截断：写日志的进程用追加模式，继续写不受影响
            f.write(tail)
            f.truncate()
    except OSError as e:
        log.debug("trim log: %s", e)
