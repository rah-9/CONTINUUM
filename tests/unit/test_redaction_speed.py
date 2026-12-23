# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Secrets are removed in time proportional to the text: hooks run this on every call."""

from __future__ import annotations

import time

from continuum.core.redaction import Redactor


def test_one_long_unbroken_string_is_not_quadratic() -> None:
    began = time.monotonic()
    Redactor([]).text("a" * 300_000)                 # took minutes: e.g. a pasted base64 image
    assert time.monotonic() - began < 5


def test_a_password_in_a_url_is_removed_whatever_stands_before_it() -> None:
    for before in ("", "1", "x", "q" * 90):
        assert "Secr3tpass" not in Redactor([]).text(f"{before}http://u:Secr3tpass@host/db")
