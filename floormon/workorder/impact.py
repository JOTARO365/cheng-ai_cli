"""What switching a device off cuts.  Links say "from feeds to".  A device is cut when no path from any source (a device nothing feeds) reaches
it without going through the one that is switched off.  A device that has another way round stays up."""
from __future__ import annotations


def impact(links: list[dict], device_id: str) -> list[str]:
    feeds: dict[str, set[str]] = {}
    fed: set[str] = set()
    nodes: set[str] = set()
    for link in links:
        if not isinstance(link, dict):
            continue
        a, b = link.get("from"), link.get("to")
        if isinstance(a, str) and isinstance(b, str):
            feeds.setdefault(a, set()).add(b)
            nodes |= {a, b}
            fed.add(b)
    if device_id not in nodes:
        return []
    sources = {n for n in nodes if n not in fed}
    reached: set[str] = set()
    stack = [s for s in sources if s != device_id]
    while stack:
        n = stack.pop()
        if n in reached or n == device_id:
            continue
        reached.add(n)
        stack.extend(feeds.get(n, ()))
    return sorted(nodes - reached - {device_id})
