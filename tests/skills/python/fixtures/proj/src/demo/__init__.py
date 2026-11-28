"""Demo package."""

__all__ = ["greet", "VERSION"]

VERSION = "0.1.0"


def greet(name: str) -> str:
    """Return a greeting."""
    return f"hello {name}"


def helper(x):
    return x


def _secret():
    return 42
