"""Core logic."""

import functools

MAX_RETRIES: int = 3
default_name = "world"


class Greeter:
    """Greets people."""

    def __init__(self, name: str):
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def _reset(self) -> None:
        self._name = ""

    @staticmethod
    def make(name):
        return Greeter(name)

    async def fetch(self, url: str, *, timeout: float = 1.0) -> bytes:
        """Fetch a URL."""
        return b""


async def ping(host, port: int = 80) -> bool:
    return True


@functools.lru_cache(maxsize=None)
def _cached(*args, **kwargs):
    def inner():
        return args

    return inner


if __name__ == "__main__":
    print(Greeter("x").name)
