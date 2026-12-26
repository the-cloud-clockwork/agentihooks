import asyncio
import contextlib
import itertools
import logging
import sys
import threading
import time
from itertools import count

logger = logging.getLogger(__name__)


async def evict_forever(pool, wait):
    # ruleid: endless-loop-catches-nothing
    while True:
        await wait(60)
        await pool.evict_idle()


async def evict_past_errors(pool, wait):
    # ok: endless-loop-catches-nothing
    while True:
        try:
            await wait(60)
            await pool.evict_idle()
        except Exception:
            logger.exception("the eviction failed")
            await asyncio.sleep(60)


async def cancelled(pool):
    # ruleid: endless-loop-catches-nothing
    while True:
        try:
            await pool.evict_idle()
        except asyncio.CancelledError:
            raise


async def cancelled_around(pool):
    try:
        # ruleid: endless-loop-catches-nothing
        while True:
            await pool.evict_idle()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pool.close()


class Holder:
    def serve(self, server):
        # ruleid: endless-loop-catches-nothing
        while 1:
            conn, _ = server.accept()
            threading.Thread(target=self.answer, args=(conn,), daemon=True).start()

    def serve_past_errors(self, server):
        # ok: endless-loop-catches-nothing
        while True:
            try:
                conn, _ = server.accept()
            except ConnectionAbortedError:
                continue
            except OSError as error:
                print(error, file=sys.stderr)
            else:
                self.answer(conn)
            finally:
                self.count()


def renew(stop, redis):
    # ruleid: endless-loop-catches-nothing
    while not stop.is_set():
        redis.renew()


def renew_until_stopped(stop, redis):
    # ruleid: endless-loop-catches-nothing
    while not stop.is_set():
        if stop.wait(5):
            return
        redis.renew()


def beat(stop, redis):
    # ruleid: endless-loop-catches-nothing
    while not stop.wait(5):
        redis.beat()


def rest(stop):
    # ok: endless-loop-catches-nothing
    while not stop.wait(5):
        pass


def counted(work):
    # ruleid: endless-loop-catches-nothing
    for _ in itertools.count():
        work()


def counted_by_name(work):
    # ruleid: endless-loop-catches-nothing
    for number in count(1):
        work(number)


def passes_or_forever(work, passes=None):
    # ruleid: endless-loop-catches-nothing
    for _ in itertools.count() if passes is None else passes:
        work()


def pages(read):
    found = []
    # ok: endless-loop-catches-nothing
    while True:
        page = read(len(found))
        found.extend(page)
        if not page:
            return


def first_free(taken):
    # ok: endless-loop-catches-nothing
    for number in itertools.count():
        if not taken(number):
            break
    return number


def rows(cursor):
    # ok: endless-loop-catches-nothing
    while True:
        yield cursor.fetch()


def suppressed(work):
    # ok: endless-loop-catches-nothing
    while True:
        with contextlib.suppress(OSError):
            work()
        time.sleep(1)


def reported(work):
    try:
        # ok: endless-loop-catches-nothing
        while True:
            work()
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print(error, file=sys.stderr)
    finally:
        work.close()


def run(work):
    # ok: endless-loop-catches-nothing
    while True:
        work()


def one_life(work):
    # ok: endless-loop-catches-nothing
    while True:
        work()


def keep(work):
    # ok: endless-loop-catches-nothing
    while True:
        try:
            one_life(work)
        except Exception as error:
            print(error, file=sys.stderr)
            time.sleep(1)


def main(work, stop):
    # ok: endless-loop-catches-nothing
    while not stop.is_set():
        work()


class Worker:
    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        # ruleid: endless-loop-catches-nothing
        while True:
            self.work()


def supervise(work):
    # ruleid: endless-loop-catches-nothing
    while True:
        work()


def start_supervise(work):
    thread = threading.Thread(target=supervise, args=(work,), daemon=True)
    thread.start()
