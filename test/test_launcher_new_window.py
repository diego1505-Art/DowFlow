"""Tests for the DowFlow window's new-window routing.

Stremio opens an addon's Configure page with ``window.open()``. The launcher
keeps that local page inside the DowFlow window instead of sending it to the
default browser, while external links still open outside.
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import launcher


def test_local_addon_configuration_urls_stay_in_the_window() -> None:
    assert launcher._is_local_configuration_url("http://127.0.0.1:8090/configure")
    assert launcher._is_local_configuration_url("http://localhost:8090/configure/")
    assert launcher._is_local_configuration_url("https://127.0.0.1:8090/configure?x=1")


def test_other_urls_keep_opening_outside() -> None:
    assert not launcher._is_local_configuration_url("http://127.0.0.1:8080/")
    assert not launcher._is_local_configuration_url("http://127.0.0.1:8090/dowflow")
    assert not launcher._is_local_configuration_url("https://www.imdb.com/title/tt1")
    assert not launcher._is_local_configuration_url("stremio://addon")
    assert not launcher._is_local_configuration_url("pas une url")
