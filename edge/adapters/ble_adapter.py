"""
Edge BLE adaptörü (#19): kapı sensörü (dr01) ve nabız bilekliği (hr01) yayınlarını UDP'den alır.

CONTRACTS.md bölüm 7 ve 9. BLE yayın paketi (advertisement) UDP datagramı ile taklit edilir.
Datagram, gerçek BLE'deki gibi uzunluk–tip–veri (AD structure) dizisidir:

    02 01 06                      Flags
    L  FF FF FF <zarf baytları>   Manufacturer Specific Data, şirket kimliği 0xFFFF (little-endian)

Adaptör yalnızca zarfı ayıklayıp edge çekirdeğine verir: şifre çözmez, veritabanına dokunmaz.
BLE cihazları komut almaz, ACK yoktur.

edge/main.py içinde (FastAPI lifespan ya da startup olayında):

    from edge.adapters import ble_adapter
    ble_transport = await ble_adapter.start()      # 0.0.0.0:BLE_UDP_PORT dinler
    ...
    ble_transport.close()                          # kapanışta
"""
from __future__ import annotations

import asyncio
import logging
import os

from common.devices import BLE_COMPANY_ID, BLE_UDP_PORT
from edge import core

logger = logging.getLogger("iot.edge.ble")

AD_TYPE_FLAGS = 0x01
AD_TYPE_MANUFACTURER = 0xFF
COMPANY_LE = BLE_COMPANY_ID.to_bytes(2, "little")      # b"\xff\xff"
MAX_ADV = 255            # BLE 5 genişletilmiş yayın; daha büyük datagram yok sayılır


def parse_adv(datagram: bytes) -> bytes | None:
    """AD yapılarını dolaşır; tipi 0xFF ve şirket kimliği FF FF olanın kalanını (zarfı) döndürür.

    Bozuk (taşan) yapı, uygun yapı yoksa ya da datagram MAX_ADV'den büyükse None.
    Uzunluk baytı 0 olan yapı, BLE'deki gibi verinin erken bittiği anlamına gelir.
    """
    if not datagram or len(datagram) > MAX_ADV:
        return None
    i = 0
    n = len(datagram)
    while i < n:
        length = datagram[i]
        if length == 0:                     # erken bitiş
            return None
        end = i + 1 + length
        if end > n:                         # yapı datagramın dışına taşıyor
            return None
        ad_type = datagram[i + 1]
        data = datagram[i + 2:end]
        if ad_type == AD_TYPE_MANUFACTURER and data[:2] == COMPANY_LE and len(data) > 2:
            return bytes(data[2:])
        i = end
    return None


class BleProtocol(asyncio.DatagramProtocol):
    """Her datagramdan zarfı ayıklar ve `core.ingest(zarf, "ble")` çağırır."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task] = set()     # görevler çöp toplayıcıya gitmesin

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        packet = parse_adv(data)
        if packet is None:
            logger.debug("BLE: %s'den gelen %d baytta zarf yok, yok sayıldı", addr, len(data))
            return
        task = asyncio.get_running_loop().create_task(self._ingest(packet, addr))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ingest(self, packet: bytes, addr: tuple) -> str | None:
        try:
            status = await core.ingest(packet, "ble", "telemetry")
        except Exception:                              # çekirdek hatası dinleyiciyi düşürmesin
            logger.exception("BLE: core.ingest hata verdi (%s)", addr)
            return None
        if status != "ok":
            logger.info("BLE yayını reddedildi: %s (%s)", status, addr)
        return status

    def error_received(self, exc: Exception) -> None:
        logger.warning("BLE UDP hatası: %s", exc)


async def start(host: str = "0.0.0.0", port: int | None = None) -> asyncio.DatagramTransport:
    """UDP dinleyicisini başlatır ve transport'u döndürür (kapatmak için `.close()`).

    port verilmezse BLE_UDP_PORT ortam değişkeni, o da yoksa 47000.
    """
    if port is None:
        port = int(os.getenv("BLE_UDP_PORT", BLE_UDP_PORT))
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(BleProtocol, local_addr=(host, port))
    logger.info("BLE adaptörü dinliyor: udp://%s:%d", host, port)
    return transport
