"""
UTF-8-safe line splitter.

Splits text into lines where each line is at most *max_bytes* UTF-8 bytes.
Never cuts inside a multi-byte UTF-8 character (Thai = 3 bytes, emoji = 4 bytes).

IRC line length limit is 512 bytes including the prefix; the bot uses 400 bytes
to leave room for the PRIVMSG prefix (channel name, nick, colon, spaces).

Usage:
    from floormon.irc.split import split_utf8

    lines = split_utf8("สวัสดีครับ hello 😀", max_bytes=400)
    # ["สวัสดีครับ hello 😀"]  — fits in one line
"""
from __future__ import annotations

__all__ = ["split_utf8"]


def split_utf8(text: str, max_bytes: int = 400) -> list[str]:
    """
    Split *text* into chunks, each at most *max_bytes* UTF-8 bytes.

    Rules:
    - Each chunk.encode("utf-8") has length <= max_bytes.
    - No Unicode code point is ever split across chunks.
    - Joining all chunks produces the original text.
    - Empty text returns [].
    - If a single character exceeds max_bytes (impossible for valid Unicode
      with max_bytes >= 4), that character is emitted alone as a best-effort chunk.

    Args:
        text:      Any Python str (all code points valid UTF-8).
        max_bytes: Maximum UTF-8 byte count per chunk.  Default 400.

    Returns:
        List of str, each encodable in <= max_bytes bytes.
    """
    if not text:
        return []

    encoded: bytes = text.encode("utf-8")
    total: int = len(encoded)

    if total <= max_bytes:
        return [text]

    chunks: list[str] = []
    start: int = 0

    while start < total:
        end: int = min(start + max_bytes, total)

        # Walk back past UTF-8 continuation bytes (10xxxxxx = 0x80..0xBF).
        # This ensures we stop at the start of a multi-byte character.
        if end < total:
            while end > start and (encoded[end] & 0xC0) == 0x80:
                end -= 1

        if end == start:
            # Safety net: max_bytes is smaller than one character's byte count.
            # Emit the character even if it exceeds the limit to avoid an
            # infinite loop.  Callers should use max_bytes >= 4.
            # Find the end of the current multi-byte sequence.
            end = start + 1
            while end < total and (encoded[end] & 0xC0) == 0x80:
                end += 1

        chunks.append(encoded[start:end].decode("utf-8"))
        start = end

    return chunks
