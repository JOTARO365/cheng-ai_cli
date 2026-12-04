"""Builds the VISSANIC master logo SVGs (filled paths only: no text, no strokes) into docs/brand/logo/.

    python scripts/dev/build_logo.py

The variants and web icons are exported from these masters with the logo-design skill's
export_variants.py (commands in docs/brand/logo/README.md).
"""
import math
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "docs" / "brand" / "logo"
T, B, H, SW = 100, 176, 76, 14
def d(pts): return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pts) + "Z"
def stroke_poly(samples):
    """samples: list of (x, y, nx, ny) -> closed outline of a stroke SW wide."""
    a = [(x + nx * SW / 2, y + ny * SW / 2) for x, y, nx, ny in samples]
    b = [(x - nx * SW / 2, y - ny * SW / 2) for x, y, nx, ny in samples]
    return d(a + b[::-1])
def ellipse(cx, cy, rx, ry, t0, t1, n=40):
    out = []
    for i in range(n + 1):
        t = math.radians(t0 + (t1 - t0) * i / n)
        x, y = cx + rx * math.cos(t), cy + ry * math.sin(t)
        dx, dy = -rx * math.sin(t), ry * math.cos(t)
        if t1 < t0: dx, dy = -dx, -dy
        l = math.hypot(dx, dy); out.append((x, y, dy / l, -dx / l))
    return out
def V(x):  return 56, d([(x,T),(x+15,T),(x+28,T+28),(x+41,T),(x+56,T),(x+28,B)])
def I(x):  return SW, d([(x,T),(x+SW,T),(x+SW,B),(x,B)])
def A(x):
    outer = [(x,B),(x+28,T),(x+56,B),(x+41,B),(x+36.9,B-15),(x+19.1,B-15),(x+15,B)]
    hole = [(x+28,T+28),(x+34.5,B-24),(x+21.5,B-24)]
    return 56, d(outer) + d(hole)
def N(x):
    return 56, d([(x,T),(x+18,T),(x+42,T+48),(x+42,T),(x+56,T),(x+56,B),(x+38,B),(x+14,T+28),(x+14,B),(x,B)])
def X(x):
    """Two crossing diagonals, 15 wide at the ends like the V (the strokes of the V and the N set the weight)."""
    w, h = 56, H
    pts = [(0, 0), (15, 0), (28, .317 * h), (41, 0), (56, 0), (35.5, .5 * h), (56, h), (41, h), (28, .683 * h), (15, h), (0, h), (20.5, .5 * h)]
    return w, d([(x + px, T + py) for px, py in pts])
AFTER = {"V": 9, "I": 15, "S": 12, "A": 10, "N": 15}

def smooth(points):
    """Catmull-Rom through points -> cubic bezier segments (an open curve, starting with M)."""
    P = [points[0]] + points + [points[-1]]
    out = f"M{P[1][0]:.1f} {P[1][1]:.1f}"
    for i in range(1, len(P) - 2):
        p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        out += f"C{c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {p2[0]:.1f} {p2[1]:.1f}"
    return out
def ribbon(samples):
    a = [(x + nx * SW / 2, y + ny * SW / 2) for x, y, nx, ny in samples]
    b = [(x - nx * SW / 2, y - ny * SW / 2) for x, y, nx, ny in samples][::-1]
    return smooth(a) + f"L{b[0][0]:.1f} {b[0][1]:.1f}" + smooth(b)[smooth(b).index("C"):] + "Z"
def S(x):
    rx = 20; ry = (H - SW) / 4; cx = x + rx + SW / 2; cy1 = T + SW / 2 + ry; cy2 = B - SW / 2 - ry
    s = ellipse(cx, cy1, rx, ry, -38, -270, 9) + ellipse(cx, cy2, rx, ry, -90, 142, 9)[1:]
    return 2 * rx + SW, ribbon(s)
def C(x):
    rx, ry = 27, (H - SW) / 2; cx = x + SW / 2 + rx; cy = (T + B) / 2
    return 2 * rx + SW, ribbon(ellipse(cx, cy, rx, ry, -42, -318, 14))
x, parts = 246, []
for ch in "VISSANIX":
    w, path = {"V": V, "I": I, "S": S, "A": A, "N": N, "X": X}[ch](x)
    parts.append(f'<path fill-rule="evenodd" d="{path}"/>'); end = x + w; x = end + AFTER.get(ch, 0)
word = "".join(parts)
INK = "#1e4fa8"
V = "M40 60H92L128 148L142.7 112H186.7L128 216Z"
# The camera: a ceiling dome camera.  SHELL = mounting plate + dome with a hollow glass; BODY = the
# camera inside it (a small block with its lens hole).  The login page pans BODY +-45 degrees: it
# moves 11 units sideways and narrows to cos(45 deg) = .71 of its width.
SHELL = ("M157 50H219A3 3 0 0 1 222 53V57A3 3 0 0 1 219 60H157A3 3 0 0 1 154 57V53A3 3 0 0 1 157 50Z"
         "M158 60H218A30 30 0 0 1 158 60ZM166 60H210A22 22 0 0 1 166 60Z")
BODY = ("M183 64H193A3 3 0 0 1 196 67V73A3 3 0 0 1 193 76H183A3 3 0 0 1 180 73V67A3 3 0 0 1 183 64Z"
        "M188 66.5A3.5 3.5 0 1 0 188 73.5A3.5 3.5 0 1 0 188 66.5Z")
# small cut (below 32 px): thicker glass wall, a bigger block, no lens hole
SMALL_SHELL = ("M157 50H219A3 3 0 0 1 222 53V57A3 3 0 0 1 219 60H157A3 3 0 0 1 154 57V53A3 3 0 0 1 157 50Z"
               "M158 60H218A30 30 0 0 1 158 60ZM169 60H207A19 19 0 0 1 169 60Z")
SMALL_BODY = "M181 63H195A3 3 0 0 1 198 66V72A3 3 0 0 1 195 75H181A3 3 0 0 1 178 72V66A3 3 0 0 1 181 63Z"
def svg(vb, body, title):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" role="img"><title>{title}</title>{body}</svg>\n'
symbol = f'<g fill="{INK}"><path d="{V}"/><path fill-rule="evenodd" d="{SHELL}"/><path fill-rule="evenodd" d="{BODY}"/></g>'
(OUT / "vissanic-symbol.svg").write_text(svg("40 40 184 176", symbol, "VISSANIC"), encoding="utf-8")
small = f'<g fill="{INK}"><path d="{V}"/><path fill-rule="evenodd" d="{SMALL_SHELL}"/><path d="{SMALL_BODY}"/></g>'
(OUT / "vissanic-symbol-small.svg").write_text(svg("40 40 184 176", small, "VISSANIC"), encoding="utf-8")
wm = f'<g fill="{INK}">{word}</g>'
(OUT / "vissanic-horizontal.svg").write_text(svg(f"40 40 {end-40:.0f} 176", symbol + wm, "VISSANIC"), encoding="utf-8")
(OUT / "vissanic-wordmark.svg").write_text(svg(f"246 100 {end-246:.0f} 76", wm, "VISSANIC"), encoding="utf-8")
# stacked: symbol 1.5x centred above the name
ww = end - 246; s = 1.5; cw = ww; sym_w = 184 * s
tx = cw / 2 - 132 * s
stack = (f'<g transform="translate({tx:.1f} {-40*s+0:.1f}) scale({s})">{symbol}</g>'
         f'<g transform="translate({-246} {264-100+60:.0f})">{wm}</g>')
# symbol occupies y 0..264 ; name top at 264+60=324? name height 76
h = 264 + 60 + 76
(OUT / "vissanic-stacked.svg").write_text(svg(f"0 0 {cw:.0f} {h}", stack.replace(f"{-40*s+0:.1f}", f"{-40*s:.1f}"), "VISSANIC"), encoding="utf-8")
print("end", end, "w", ww, "stack", cw, h)
