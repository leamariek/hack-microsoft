"""End-to-end ingestor test against tests/mock_server.py.

Run: .venv/bin/python -m tests.test_ingestor
"""
import asyncio
import sqlite3
import tempfile
from pathlib import Path

from ingestor.ingest import Api, Ingestor
from ingestor.store import Store
from tests.mock_server import World, WsControl, start_http, start_ws

HTTP_PORT, WS_PORT = 18741, 18742


async def wait_for(cond, timeout=8.0):
    t0 = asyncio.get_running_loop().time()
    while not cond():
        if asyncio.get_running_loop().time() - t0 > timeout:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.05)


async def main():
    world, ctl = World(), WsControl()
    world.make(5)                                     # seqs 1..5 already in the ring
    http = start_http(world, HTTP_PORT)
    ws_srv = await start_ws(world, ctl, WS_PORT)
    tmp = Path(tempfile.mkdtemp()) / "stream.db"
    ing = Ingestor(Api(f"http://127.0.0.1:{HTTP_PORT}", "sr-test"), Store(tmp), f"ws://127.0.0.1:{WS_PORT}")
    task = asyncio.create_task(ing.run())
    db = sqlite3.connect(tmp)
    seqs = lambda: [r[0] for r in db.execute("SELECT seq FROM packets WHERE stream_epoch = ? ORDER BY seq", (world.epoch,))]
    checks = []

    # 1. first boot replays the ring from after_seq=0
    await wait_for(lambda: seqs() == [1, 2, 3, 4, 5])
    assert world.connect_after[0] == 0
    checks.append("first boot replays 1..5 with after_seq=0")

    # 2. live packets
    await wait_for(lambda: ctl.queue is not None)
    for p in world.make(2):
        await ctl.queue.put(("send", p))
    await wait_for(lambda: seqs() == list(range(1, 8)))
    checks.append("live packets 6..7 stored")

    # 3. seq gap: server makes 8, 9, 10 but only pushes 10 -> HTTP backfill fetches 8, 9
    p8, p9, p10 = world.make(3)
    await ctl.queue.put(("send", p10))
    await wait_for(lambda: seqs() == list(range(1, 11)))
    checks.append("seq gap 8..9 backfilled over HTTP")

    # 4. stream_lagged: 11..14 never pushed, lag notice triggers backfill
    world.make(4)
    await ctl.queue.put(("lag", 4))
    await wait_for(lambda: seqs() == list(range(1, 15)))
    checks.append("stream_lagged backfilled 11..14")

    # 5. duplicate delivery is ignored
    await ctl.queue.put(("send", p9))
    await asyncio.sleep(0.3)
    assert seqs() == list(range(1, 15)) and ing.stats["dupes"] >= 1
    checks.append("duplicate seq 9 ignored")

    # 6. disconnect, packets keep flowing, reconnect resumes from cursor
    old_q = ctl.queue
    await old_q.put(("close",))
    world.make(3)                                     # 15..17 produced while we are offline
    await wait_for(lambda: seqs() == list(range(1, 18)))
    assert world.connect_after[-1] == 14, world.connect_after
    checks.append("reconnect with after_seq=14 replays 15..17")

    # 7. epoch reset: server restarts, new epoch, seqs start again at 1
    await wait_for(lambda: ctl.queue is not old_q)
    q_before = ctl.queue
    world.reset_epoch()
    world.make(3)
    await q_before.put(("close",))
    await wait_for(lambda: seqs() == [1, 2, 3])
    assert world.snapshots >= 1
    old_epoch_rows = db.execute("SELECT COUNT(*) FROM packets WHERE stream_epoch = 0").fetchone()[0]
    assert old_epoch_rows == 17
    cur = db.execute("SELECT stream_epoch, last_seq FROM cursor").fetchone()
    assert cur == (1, 3), cur
    checks.append("epoch reset: epoch 0 history kept (17 rows), epoch 1 re-bootstrapped from 0, snapshot taken")

    ing.stop.set()
    await task
    ws_srv.close()
    http.shutdown()
    kinds = db.execute("SELECT COUNT(DISTINCT kind) FROM packets").fetchone()[0]
    for c in checks:
        print("PASS", c)
    print(f"stats {ing.stats}; {kinds} packet kinds seen; log rows "
          f"{db.execute('SELECT COUNT(*) FROM stream_log').fetchone()[0]}")


if __name__ == "__main__":
    asyncio.run(main())
