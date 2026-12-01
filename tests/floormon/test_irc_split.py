"""
Tests for floormon.irc.split — UTF-8-safe line splitter.

Property tests use a seeded random generator (hypothesis not installed).

Properties verified for every generated string:
  P1. join("".join(lines)) == original text
  P2. len(line.encode("utf-8")) <= max_bytes  for every line
  P3. split_utf8("") == []

Explicit cases:
  - ASCII only
  - Thai only (3 bytes/char)
  - Emoji only (4 bytes/char)
  - Mixed Thai + emoji + ASCII
  - Exactly max_bytes, one over, two over
  - Single character larger than max_bytes (safety net — degenerate input)
"""
from __future__ import annotations

import random

import pytest

from floormon.irc.split import split_utf8


# ---------------------------------------------------------------------------
# Explicit unit tests
# ---------------------------------------------------------------------------


def test_empty_string_returns_empty_list():
    assert split_utf8("") == []


def test_empty_string_zero_bytes():
    assert split_utf8("", max_bytes=400) == []


def test_ascii_fits_in_one_chunk():
    text = "hello world"
    result = split_utf8(text, max_bytes=400)
    assert result == [text]


def test_exact_max_bytes_ascii():
    text = "a" * 400
    result = split_utf8(text, max_bytes=400)
    assert result == [text]
    assert len(result[0].encode("utf-8")) == 400


def test_one_over_max_bytes_ascii():
    text = "a" * 401
    result = split_utf8(text, max_bytes=400)
    assert len(result) == 2
    assert result[0] == "a" * 400
    assert result[1] == "a"
    for chunk in result:
        assert len(chunk.encode("utf-8")) <= 400


def test_thai_text_fits_in_one_chunk():
    # "สวัสดีครับ" is 10 chars × 3 bytes = 30 bytes
    text = "สวัสดีครับ"
    result = split_utf8(text, max_bytes=400)
    assert result == [text]


def test_thai_text_no_mid_char_cut():
    # 134 Thai chars × 3 bytes = 402 bytes → must split after char 133
    text = "ก" * 134
    result = split_utf8(text, max_bytes=400)
    assert len(result) >= 2
    for chunk in result:
        # Each chunk must be decodeable (no cut mid-char)
        chunk.encode("utf-8")          # would raise if corrupted
        assert len(chunk.encode("utf-8")) <= 400
    assert "".join(result) == text


def test_thai_exactly_400_bytes():
    # 400 / 3 = 133 Thai chars with 1 byte left; 133 chars = 399 bytes
    text = "ก" * 133
    assert len(text.encode("utf-8")) == 399
    result = split_utf8(text, max_bytes=400)
    assert result == [text]


def test_emoji_no_mid_char_cut():
    # Emoji = 4 bytes each; 100 emoji = 400 bytes exactly
    text = "😀" * 100
    result = split_utf8(text, max_bytes=400)
    assert len(result) == 1
    assert result[0] == text


def test_emoji_401_bytes():
    # 101 emoji = 404 bytes → split needed
    text = "😀" * 101
    result = split_utf8(text, max_bytes=400)
    # First 100 emoji = 400 bytes
    assert result[0] == "😀" * 100
    assert result[1] == "😀"
    for chunk in result:
        assert len(chunk.encode("utf-8")) <= 400


def test_mixed_thai_emoji_ascii():
    text = "สวัสดี 😀 hello ครับ 🎉"
    result = split_utf8(text, max_bytes=400)
    assert "".join(result) == text
    for chunk in result:
        assert len(chunk.encode("utf-8")) <= 400


def test_long_mixed_message():
    # 50 Thai + 50 emoji + 50 ASCII = 150+200+50 = 400 bytes
    text = "ก" * 50 + "😀" * 50 + "a" * 50
    assert len(text.encode("utf-8")) == 400
    result = split_utf8(text, max_bytes=400)
    assert result == [text]


def test_long_mixed_message_over_limit():
    # 51 Thai + 50 emoji + 50 ASCII = 153+200+50 = 403 bytes
    text = "ก" * 51 + "😀" * 50 + "a" * 50
    assert len(text.encode("utf-8")) == 403
    result = split_utf8(text, max_bytes=400)
    assert "".join(result) == text
    for chunk in result:
        assert len(chunk.encode("utf-8")) <= 400


def test_all_chunks_decodeable_ascii():
    text = "x" * 1200
    result = split_utf8(text, max_bytes=400)
    assert len(result) == 3
    for chunk in result:
        assert len(chunk.encode("utf-8")) == 400


def test_single_thai_char():
    text = "ก"
    result = split_utf8(text, max_bytes=400)
    assert result == ["ก"]


def test_single_emoji():
    text = "😀"
    result = split_utf8(text, max_bytes=400)
    assert result == ["😀"]


def test_max_bytes_smaller_than_char_safety_net():
    # max_bytes=2 but Thai char needs 3 bytes.
    # Safety net: emit the char even if it exceeds the limit to avoid infinite loop.
    text = "กข"   # 6 bytes
    result = split_utf8(text, max_bytes=2)
    # Each chunk is a whole character (3 bytes, slightly over limit).
    assert "".join(result) == text
    for chunk in result:
        # Every chunk is a valid UTF-8 string (no broken bytes).
        chunk.encode("utf-8")


# ---------------------------------------------------------------------------
# Property tests (seeded random — hypothesis not installed)
# ---------------------------------------------------------------------------

THAI_CHARS = "กขคงจฉชซฌญฎฏฐฑฒณดตถทธนบปผฝพฟภมยรลวศษสหฬอฮ"
THAI_VOWELS = "าิีึืุูเแโใไอัะ"
EMOJI_CHARS = "😀😂🎉🎊🌟💥🔥🎯🏆🚀"
ASCII_CHARS = "abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,!?"
ALL_CHARS = THAI_CHARS + THAI_VOWELS + EMOJI_CHARS + ASCII_CHARS


def _gen_text(rng: random.Random, min_len: int = 0, max_len: int = 1500) -> str:
    length = rng.randint(min_len, max_len)
    return "".join(rng.choice(ALL_CHARS) for _ in range(length))


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 42, 99, 137, 256, 999, 2026])
def test_property_join_eq_original(seed: int) -> None:
    """P1: joining all chunks reproduces the original text."""
    rng = random.Random(seed)
    for _ in range(100):
        text = _gen_text(rng)
        result = split_utf8(text, max_bytes=400)
        assert "".join(result) == text, (
            f"seed={seed} text[:40]={text[:40]!r} len={len(text)}"
        )


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 42, 99, 137, 256, 999, 2026])
def test_property_each_chunk_within_limit(seed: int) -> None:
    """P2: every chunk is at most max_bytes UTF-8 bytes."""
    rng = random.Random(seed)
    for _ in range(100):
        text = _gen_text(rng)
        result = split_utf8(text, max_bytes=400)
        for i, chunk in enumerate(result):
            byte_len = len(chunk.encode("utf-8"))
            assert byte_len <= 400, (
                f"seed={seed} chunk[{i}] is {byte_len} bytes (> 400)"
            )


@pytest.mark.parametrize("seed", [0, 42, 2026])
def test_property_no_mid_char_cut(seed: int) -> None:
    """P3: every chunk is a valid UTF-8 string (no byte cut inside a char)."""
    rng = random.Random(seed)
    for _ in range(200):
        text = _gen_text(rng)
        result = split_utf8(text, max_bytes=400)
        for chunk in result:
            try:
                chunk.encode("utf-8").decode("utf-8")
            except UnicodeDecodeError as exc:
                pytest.fail(f"seed={seed}: chunk has invalid UTF-8: {exc}")


def test_property_empty_input_always_empty_list() -> None:
    """P4: empty text always returns []."""
    rng = random.Random(0)
    for _ in range(50):
        # Vary max_bytes too.
        mb = rng.randint(1, 800)
        assert split_utf8("", max_bytes=mb) == []


def test_property_various_max_bytes() -> None:
    """P5: properties hold for max_bytes 1..800 on a fixed text sample."""
    rng = random.Random(42)
    text = _gen_text(rng, min_len=100, max_len=800)
    for mb in range(1, 801):
        result = split_utf8(text, max_bytes=mb)
        assert "".join(result) == text, f"max_bytes={mb}"
        for chunk in result:
            assert len(chunk.encode("utf-8")) <= mb or len(chunk) == 1, (
                # Single-char safety net may exceed limit when char > mb bytes.
                f"max_bytes={mb} chunk={chunk!r}"
            )
