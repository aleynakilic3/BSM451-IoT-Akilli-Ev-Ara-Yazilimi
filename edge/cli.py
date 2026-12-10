"""Edge veritabanına bakmak ve elle komut koymak için küçük araç (#6).

Edge çalışırken ikinci bir terminalden kullanılabilir (SQLite WAL kipinde).

    python -m edge.cli ozet                     # cihazlar + son ölçümler + son güvenlik olayları
    python -m edge.cli olcumler --cihaz th01    # son ölçümler
    python -m edge.cli olaylar                  # güvenlik olayları (replay, bad_tag, ...)
    python -m edge.cli komut pl01 power 0       # komutu kuyruğa koy (edge sırası gelince gönderir)
    python -m edge.cli komutlar                 # komutların durumu (pending/sent/acked/failed)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

from common.devices import DEVICES
from edge.storage.db import EdgeDB

TR = timezone(timedelta(hours=3))


def _t(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, TR).strftime("%H:%M:%S") if ts else "-"


async def _devices(db: EdgeDB) -> None:
    print(f"\n{'cihaz':<6}{'protokol':<9}{'durum':<9}{'son görülme':<12}")
    for d in await db.devices():
        print(f"{d.id:<6}{d.protocol:<9}{d.status:<9}{_t(d.last_seen):<12}")


async def _readings(db: EdgeDB, device: str | None, limit: int) -> None:
    rows = await db.readings(device, limit)
    print(f"\nSon {len(rows)} ölçüm")
    for r in rows:
        print(f"  {_t(r.ts)}  {r.device_id}  {r.metric:<12}{r.value:>8g}  {r.flag or ''}"
              f"  hash={r.hash[:12]}…")


async def _events(db: EdgeDB, limit: int) -> None:
    rows = await db.security_events(limit)
    print(f"\nSon {len(rows)} güvenlik olayı")
    for e in rows:
        print(f"  {_t(e.ts)}  {e.kind:<15}{e.protocol:<5}{e.device_id or '-':<6}{e.detail}")


async def _commands(db: EdgeDB, limit: int) -> None:
    rows = await db.commands(limit=limit)
    print(f"\nSon {len(rows)} komut")
    for c in rows:
        print(f"  #{c.id:<4}{c.device_id}  {c.command}={c.value:<5}{c.status:<8}{_t(c.updated_ts)}  "
              f"{c.detail or ''}")


async def run(args: argparse.Namespace) -> int:
    db = EdgeDB(args.db)
    await db.connect()
    try:
        if args.cmd == "ozet":
            await _devices(db)
            await _readings(db, None, 10)
            await _events(db, 10)
        elif args.cmd == "olcumler":
            await _readings(db, args.cihaz, args.limit)
        elif args.cmd == "olaylar":
            await _events(db, args.limit)
        elif args.cmd == "komutlar":
            await _commands(db, args.limit)
        elif args.cmd == "komut":
            dev = DEVICES.get(args.device_id)
            spec = next((c for c in dev.commands if c.name == args.command), None) if dev else None
            if spec is None or not spec.min <= args.value <= spec.max:
                print("geçersiz: cihazın komutları ->",
                      ", ".join(f"{c.name} {c.min}..{c.max}" for c in dev.commands) if dev else "cihaz yok")
                return 1
            c = await db.add_command(args.device_id, args.command, args.value)
            print(f"komut #{c.id} kuyrukta: {c.device_id} {c.command}={c.value} (pending)")
    finally:
        await db.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Edge veritabanı aracı")
    p.add_argument("--db", default=os.getenv("EDGE_DB_PATH", "edge.db"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ozet")
    o = sub.add_parser("olcumler")
    o.add_argument("--cihaz")
    o.add_argument("--limit", type=int, default=20)
    sub.add_parser("olaylar").add_argument("--limit", type=int, default=20)
    sub.add_parser("komutlar").add_argument("--limit", type=int, default=20)
    k = sub.add_parser("komut")
    k.add_argument("device_id")
    k.add_argument("command")
    k.add_argument("value", type=int)
    return asyncio.run(run(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
