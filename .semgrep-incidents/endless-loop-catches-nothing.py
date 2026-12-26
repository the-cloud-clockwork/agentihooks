import asyncio
import contextlib
import itertools
import logging
import sys
import threading
import time
from collections.abc import Iterator
from itertools import count
from typing import Any

logger = logging.getLogger(__name__)


async def evict_forever(pool: Any, wait: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        await wait(60)
        await pool.evict_idle()


async def evict_past_errors(pool: Any, wait: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        try:
            await wait(60)
            await pool.evict_idle()
        except Exception:
            logger.exception("the eviction failed")
            await asyncio.sleep(60)


async def cancelled(pool: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        try:
            await pool.evict_idle()
        except asyncio.CancelledError:
            raise


async def cancelled_around(pool: Any) -> None:
    try:
        # ruleid: endless-loop-catches-nothing
        while True:
            await pool.evict_idle()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pool.close()


def raised_again(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        try:
            work()
        except Exception:
            raise


def ended_by_one_and_past_the_rest(work: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        try:
            work()
        except ConnectionAbortedError:
            raise
        except Exception:
            logger.exception("the round failed")


def break_of_an_inner_loop(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        for item in work():
            if item:
                item.do()
                break
        time.sleep(1)


def break_past_an_inner_loop(work: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        for item in work():
            if item:
                break
        else:
            break


def return_of_an_inner_function(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:

        def one() -> Any:
            return work()

        time.sleep(one())


def handler_of_an_inner_function(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:

        def one() -> None:
            try:
                work()
            except Exception:
                logger.exception("the work failed")

        work(one)


def inner_loop_that_ends(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        # ok: endless-loop-catches-nothing
        while True:
            if work():
                break
        time.sleep(1)


def return_from_an_inner_loop(work: Any) -> Any:
    # ok: endless-loop-catches-nothing
    while True:
        for item in work():
            if item:
                return item


def granted(ask: Any) -> Any:
    return ask()


class Flagged:
    def poll(self) -> None:
        # ruleid: endless-loop-catches-nothing
        while self.running:
            self.work()

    def drain(self) -> None:
        # ruleid: endless-loop-catches-nothing
        while not self._closed:
            self.work()

    def poll_past_errors(self) -> None:
        # ok: endless-loop-catches-nothing
        while self.running:
            try:
                self.work()
            except Exception:
                logger.exception("the round failed")

    def empty(self) -> None:
        # ok: endless-loop-catches-nothing
        while self.pending:
            self.pending.pop()


class Holder:
    def ask(self) -> Any:
        try:
            return granted(self.work)
        except Exception as error:
            return error

    def serve(self, server: Any) -> None:
        # ruleid: endless-loop-catches-nothing
        while 1:
            conn, _ = server.accept()
            threading.Thread(target=self.answer, args=(conn,), daemon=True).start()

    def serve_past_errors(self, server: Any) -> None:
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


def renew(stop: Any, redis: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while not stop.is_set():
        redis.renew()


def renew_until_stopped(stop: Any, redis: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while not stop.is_set():
        if stop.wait(5):
            return
        redis.renew()


def beat(stop: Any, redis: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while not stop.wait(5):
        redis.beat()


def rest(stop: Any) -> None:
    # ok: endless-loop-catches-nothing
    while not stop.wait(5):
        pass


def counted(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    for _ in itertools.count():
        work()


def counted_by_name(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    for number in count(1):
        work(number)


def passes_or_forever(work: Any, passes: Any = None) -> None:
    # ruleid: endless-loop-catches-nothing
    for _ in itertools.count() if passes is None else passes:
        work()


def pages(read: Any) -> None:
    found: list[Any] = []
    # ok: endless-loop-catches-nothing
    while True:
        page = read(len(found))
        found.extend(page)
        if not page:
            return


def first_free(taken: Any) -> int:
    # ok: endless-loop-catches-nothing
    for number in itertools.count():
        if not taken(number):
            break
    return number


def rows(cursor: Any) -> Iterator[Any]:
    # ok: endless-loop-catches-nothing
    while True:
        yield cursor.fetch()


def suppressed(work: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        with contextlib.suppress(OSError):
            work()
        time.sleep(1)


def reported(work: Any) -> None:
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


def run(work: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        work()


def one_life(work: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        work()


def keep(work: Any) -> None:
    # ok: endless-loop-catches-nothing
    while True:
        try:
            one_life(work)
        except Exception as error:
            print(error, file=sys.stderr)
            time.sleep(1)


def called_once(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        work()


def call_once(work: Any) -> None:
    try:
        called_once(work)
    except Exception as error:
        work.report(error)


def main(work: Any, stop: Any) -> None:
    # ok: endless-loop-catches-nothing
    while not stop.is_set():
        work()


class Worker:
    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self) -> None:
        # ruleid: endless-loop-catches-nothing
        while True:
            self.work()


class Publisher:
    def run(self) -> None:
        # ruleid: endless-loop-catches-nothing
        while True:
            self.work()

    def queue(self, item: Any) -> None:
        with self.queued:
            if self.worker is None:
                self.worker = threading.Thread(target=self.run, name="publish", daemon=True)
                self.worker.start()


class Process:
    def run(self) -> None:
        # ok: endless-loop-catches-nothing
        while not self.stopping.is_set():
            self.work()

    def answer(self) -> None:
        threading.Thread(target=self.reply, daemon=True).start()


def supervise(work: Any) -> None:
    # ruleid: endless-loop-catches-nothing
    while True:
        work()


def start_supervise(work: Any) -> None:
    thread = threading.Thread(target=supervise, args=(work,), daemon=True)
    thread.start()
