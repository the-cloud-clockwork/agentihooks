"""A tick step's store budget: once the step's seconds are spent every further call refuses, so a store that answers
slowly holds the step for its budget and one call, never longer. A step that saves its state after a spent budget does
so on the client itself, one more call."""

import copy
import time


class Spent(Exception):
    pass


class Budget:
    def __init__(self, client, seconds: float):
        self._client, self._seconds = client, seconds
        self._deadline = time.monotonic() + seconds
        self.why = ""

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            if time.monotonic() >= self._deadline:
                self.why = f"its {self._seconds} second Redis budget is spent"
                raise Spent(self.why)
            return attr(*args, **kwargs)

        return call


def bounded(store, budget: Budget):
    source, bound = store.redis, copy.copy(store)
    for name, value in vars(store).items():
        if value is source:
            setattr(bound, name, budget)
        elif getattr(value, "redis", None) is source or getattr(value, "store", None) is store:
            part = copy.copy(value)
            if getattr(value, "redis", None) is source:
                part.redis = budget
            if getattr(value, "store", None) is store:
                part.store = bound
            setattr(bound, name, part)
    return bound
