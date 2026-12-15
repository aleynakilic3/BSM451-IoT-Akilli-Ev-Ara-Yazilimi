"""Edge ana programı (#6): çekirdeği ve üç adaptörü (MQTT, HTTP, BLE) birlikte çalıştırır.

Çalıştırma (repo kökünden, .venv açıkken):

    python -m edge.main                 # http://0.0.0.0:EDGE_HTTP_PORT (vars. 8001)
    python -m edge.main --no-mqtt       # broker olmadan (yalnızca HTTP priz + BLE)
    python -m edge.main --no-uplink     # buluta aktarım olmadan (yalnızca yerel SQLite)

| Parça          | Nereden                       | Ne dinler                          |
|----------------|-------------------------------|------------------------------------|
| HTTP adaptörü  | edge/adapters/http_adapter.py | POST /ingest/http, /ack/http, GET /cmd/{id} |
| BLE adaptörü   | edge/adapters/ble_adapter.py  | UDP BLE_UDP_PORT (vars. 47000)     |
| MQTT adaptörü  | edge/adapters/mqtt_adapter.py | broker MQTT_HOST:MQTT_PORT         |
| Bakım döngüsü  | bu dosya                      | her 5 sn: ACK gelmeyen komutlar → failed |
| Özet döngüsü   | bu dosya                      | her 10 sn: core.flush() → açık dakika özetleri kapanır |
| Buluta aktarım | edge/uplink/service.py        | her 10 sn veri (outbox), her 2 sn komut  |
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from edge import core
from edge.adapters import ble_adapter, http_adapter
from edge.adapters.mqtt_adapter import MqttAdapter
from edge.uplink.service import Uplink

logger = logging.getLogger("iot.edge")

MAINTENANCE_SEC = 5      # ACK zaman aşımı kontrolü
FLUSH_SEC = 10           # dakika özeti (CONTRACTS.md bölüm 10: "her 10 sn'de flush()")


async def _periodic(every: float, step) -> None:
    """step()'i her `every` saniyede bir çağırır; hata olursa günlüğe yazar ve devam eder."""
    while True:
        await asyncio.sleep(every)
        try:
            await step()
        except Exception:
            logger.exception("periyodik görev hatası (%s)", step.__name__)


def create_app(db_path: str | None = None, *, mqtt: bool = True, ble: bool = True,
               ble_port: int | None = None, uplink: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        edge = await core.init(db_path)
        mqtt_adapter = ble_transport = cloud = None
        if mqtt:
            mqtt_adapter = MqttAdapter.from_env()
            await mqtt_adapter.start()
        if ble:
            ble_transport = await ble_adapter.start(port=ble_port)
        if uplink:
            cloud = Uplink.from_env(edge)          # EDGE_SECRET yoksa None
            if cloud is not None:
                await cloud.start()
        tasks = [asyncio.create_task(_periodic(MAINTENANCE_SEC, core.expire_commands)),
                 asyncio.create_task(_periodic(FLUSH_SEC, core.flush))]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            if cloud is not None:
                await cloud.stop()
            if ble_transport is not None:
                ble_transport.close()
            if mqtt_adapter is not None:
                await mqtt_adapter.stop()
            await core.close()
            logger.info("edge durdu")

    app = FastAPI(title="IoT Akıllı Ev · Edge", lifespan=lifespan)
    app.include_router(http_adapter.router)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "edge_id": os.getenv("EDGE_ID", "edge-01")}

    return app


# `uvicorn edge.main:app --port 8001` ile de çalışır
app = create_app(uplink=True)


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="IoT akıllı ev edge ara yazılımı")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.getenv("EDGE_HTTP_PORT", "8001")))
    parser.add_argument("--db", default=os.getenv("EDGE_DB_PATH", "edge.db"))
    parser.add_argument("--no-mqtt", action="store_true", help="MQTT adaptörünü başlatma")
    parser.add_argument("--no-ble", action="store_true", help="BLE (UDP) adaptörünü başlatma")
    parser.add_argument("--no-uplink", action="store_true", help="buluta aktarımı başlatma")
    parser.add_argument("-v", "--verbose", action="store_true", help="ayrıntılı günlük (DEBUG)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    uvicorn.run(create_app(args.db, mqtt=not args.no_mqtt, ble=not args.no_ble,
                           uplink=not args.no_uplink),
                host=args.host, port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
