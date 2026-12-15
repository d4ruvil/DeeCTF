"""TOTP (RFC 6238 / 4226) and a tiny QR encoder (byte mode, ECC M, versions 1-15, fixed mask 0). Stdlib only."""

import base64
import hmac
import os
import struct
import time
from urllib.parse import quote


def new_secret():
    return base64.b32encode(os.urandom(20)).decode()  # 160 bits, 32 chars, no padding


def hotp(key, counter, digits=6, digest="sha1"):
    h = hmac.new(key, struct.pack(">Q", counter), digest).digest()
    o = h[-1] & 15
    return str((struct.unpack(">I", h[o : o + 4])[0] & 0x7FFFFFFF) % 10**digits).zfill(
        digits
    )


def b32key(secret):
    s = secret.replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def totp(secret, t=None, step=30, digits=6, digest="sha1"):
    return hotp(
        b32key(secret), int((time.time() if t is None else t) // step), digits, digest
    )


def match(secret, code, last_step=0, t=None, window=1):
    """-> the time step the code belongs to (now +-window, newer than last_step: no replay), or None."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != 6:
        return None
    now = int((time.time() if t is None else t) // 30)
    key = b32key(secret)
    for s in range(now - window, now + window + 1):
        if s > (last_step or 0) and hmac.compare_digest(hotp(key, s), code):
            return s
    return None


def uri(secret, account, issuer):
    label = quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


# ---------------- QR code ----------------
ECC_M = [
    None,
    10,
    16,
    26,
    18,
    24,
    16,
    18,
    22,
    22,
    26,
    30,
    22,
    22,
    24,
    24,
]  # ecc codewords per block, by version
BLOCKS_M = [None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10]


def _raw_modules(v):
    r = (16 * v + 128) * v + 64
    if v >= 2:
        n = v // 7 + 2
        r -= (25 * n - 10) * n - 55
        if v >= 7:
            r -= 36
    return r


def _gmul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs(data, degree):
    div = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            div[j] = _gmul(div[j], root)
            if j + 1 < degree:
                div[j] ^= div[j + 1]
        root = _gmul(root, 2)
    rem = [0] * degree
    for b in data:
        f = b ^ rem.pop(0)
        rem.append(0)
        for i, c in enumerate(div):
            rem[i] ^= _gmul(c, f)
    return rem


def qr_matrix(text):
    data = text.encode()
    for v in range(1, 16):
        ndata = _raw_modules(v) // 8 - ECC_M[v] * BLOCKS_M[v]
        if 4 + (8 if v < 10 else 16) + 8 * len(data) <= ndata * 8:
            break
    else:
        raise ValueError("too long for QR v15")
    # data bits
    bits = (
        "0100"
        + format(len(data), "08b" if v < 10 else "016b")
        + "".join(format(b, "08b") for b in data)
    )
    bits += "0" * min(4, ndata * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    cw = [int(bits[i : i + 8], 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(cw) < ndata:
        cw.append(pad)
        pad ^= 0xEC ^ 0x11
    # ecc + interleave
    nb, el, raw = BLOCKS_M[v], ECC_M[v], _raw_modules(v) // 8
    nshort, shortlen = nb - raw % nb, raw // nb
    blocks, k = [], 0
    for i in range(nb):
        d = cw[k : k + shortlen - el + (0 if i < nshort else 1)]
        k += len(d)
        e = _rs(d, el)
        if i < nshort:
            d.append(0)
        blocks.append(d + e)
    out = [
        b[i]
        for i in range(len(blocks[0]))
        for j, b in enumerate(blocks)
        if i != shortlen - el or j >= nshort
    ]

    size = v * 4 + 17
    m = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        m[y][x], fn[y][x] = bool(dark), True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < size and 0 <= cy + dy < size:
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    if v > 1:
        n = v // 7 + 2
        step = (v * 8 + n * 3 + 5) // (n * 4 - 4) * 2
        pos = [6] + sorted(size - 7 - i * step for i in range(n - 1))
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, n - 1), (n - 1, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        put(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
    # format bits (ECC M = 00, mask 0)
    rem = 0
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    fb = (0 << 10 | rem) ^ 0x5412
    bit = lambda x, i: (x >> i) & 1  # noqa: E731
    for i in range(6):
        put(8, i, bit(fb, i))
    put(8, 7, bit(fb, 6))
    put(8, 8, bit(fb, 7))
    put(7, 8, bit(fb, 8))
    for i in range(9, 15):
        put(14 - i, 8, bit(fb, i))
    for i in range(8):
        put(size - 1 - i, 8, bit(fb, i))
    for i in range(8, 15):
        put(8, size - 15 + i, bit(fb, i))
    put(8, size - 8, True)
    if v >= 7:
        rem = v
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vb = v << 12 | rem
        for i in range(18):
            put(size - 11 + i % 3, i // 3, bit(vb, i))
            put(i // 3, size - 11 + i % 3, bit(vb, i))
    # codewords, zigzag, mask 0 ((x+y) even flips)
    i, right = 0, size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x]:
                    dark = i < len(out) * 8 and bit(out[i >> 3], 7 - (i & 7))
                    i += 1
                    m[y][x] = bool(dark) ^ ((x + y) % 2 == 0)
        right -= 2
    return m


def qr_svg(text, scale=5):
    m = qr_matrix(text)
    n = len(m) + 8
    path = "".join(
        f"M{x + 4},{y + 4}h1v1h-1z"
        for y, row in enumerate(m)
        for x, d in enumerate(row)
        if d
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" width="{n * scale}" height="{n * scale}" '
        f'shape-rendering="crispEdges"><rect width="{n}" height="{n}" fill="#fff"/><path d="{path}" fill="#000"/></svg>'
    )
