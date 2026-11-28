"""Tests for demo.core (named *_test.py so unittest discovery skips it)."""

import pytest


@pytest.fixture
def greeter():
    return object()


def test_greet(greeter):
    assert greeter


class TestGreeter:
    def test_name(self):
        assert True

    def helper(self):
        return None
