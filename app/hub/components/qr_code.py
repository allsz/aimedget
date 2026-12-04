"""
Codificador QR ISO/IEC 18004 mínimo (modo Byte, ECC nível M, versões 1..6) + QrCodeWidget desenhado com QPainter.

Zero dependências externas: gera matrizes QR reais e escaneáveis por qualquer câmera Android/iOS (usado para os
links da Google Play e App Store do KDE Connect no Hub).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

# Tabela ISO/IEC 18004 (ECC Nível M): versão -> (data_codewords, blocks, ecc_per_block, alignment_centers)
_VERSIONS: dict[int, tuple[int, int, int, tuple[int, ...]]] = {
    1: (16, 1, 10, ()),
    2: (28, 1, 16, (6, 18)),
    3: (44, 1, 26, (6, 22)),
    4: (64, 2, 18, (6, 26)),
    5: (86, 2, 24, (6, 30)),
    6: (108, 4, 16, (6, 34)),
}

# GF(256) com polinômio primitivo 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if (a == 0 or b == 0) else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: bytes, ecc_len: int) -> bytes:
    gen = _rs_generator(ecc_len)
    rem = [0] * ecc_len
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for i in range(ecc_len):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return bytes(rem)


def _format_bits(mask: int) -> int:
    # ECC Level M = 00
    data = (0b00 << 3) | (mask & 0x7)
    rem = data << 10
    for i in range(14, 9, -1):
        if rem & (1 << i):
            rem ^= 0x537 << (i - 10)
    return ((data << 10) | rem) ^ 0x5412


def _mask_fn(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty(mat: list[list[int]]) -> int:
    n = len(mat)
    score = 0
    # Linhas e colunas consecutivas
    for r in range(n):
        run = 1
        for c in range(1, n):
            if mat[r][c] == mat[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(n):
        run = 1
        for r in range(1, n):
            if mat[r][c] == mat[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    # Blocos 2x2
    for r in range(n - 1):
        for c in range(n - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3
    # Balanço claro/escuro
    dark = sum(sum(row) for row in mat)
    score += abs(dark * 20 - n * n * 10) // (n * n) * 10
    return score


def encode_qr(text: str) -> list[list[bool]]:
    """Retorna matriz booleana NxN (True = módulo escuro) do QR Code ISO/IEC 18004 (ECC M)."""
    payload = text.encode("utf-8")
    version = next((v for v, (cap, *_) in _VERSIONS.items() if len(payload) + 2 <= cap), None)
    if version is None:
        raise ValueError(f"Texto longo demais para QR v1..6 ({len(payload)} bytes)")
    data_cap, num_blocks, ecc_len, aligns = _VERSIONS[version]
    size = 17 + 4 * version

    # 1. Bitstream: modo Byte (0100) + tamanho (8 bits) + dados + terminador + padding
    bits: list[int] = [0, 1, 0, 0]
    for b in (len(payload), *payload):
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)
    bits.extend([0] * min(4, data_cap * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    codewords = bytearray(
        sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)
    )
    pad = (0xEC, 0x11)
    idx = 0
    while len(codewords) < data_cap:
        codewords.append(pad[idx & 1])
        idx += 1

    # 2. Blocos Reed-Solomon + entrelaçamento
    blk_len = data_cap // num_blocks
    data_blocks = [bytes(codewords[i * blk_len: (i + 1) * blk_len]) for i in range(num_blocks)]
    ecc_blocks = [_rs_remainder(blk, ecc_len) for blk in data_blocks]
    stream = bytearray()
    for i in range(blk_len):
        for blk in data_blocks:
            stream.append(blk[i])
    for i in range(ecc_len):
        for blk in ecc_blocks:
            stream.append(blk[i])

    # 3. Grade base com padrões de função
    base = [[0] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: int):
        base[r][c] = val
        is_func[r][c] = True

    def place_finder(r0: int, c0: int):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                on = (0 <= dr <= 6 and 0 <= dc <= 6 and
                      (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)))
                set_func(r, c, 1 if on else 0)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    for r in aligns:
        for c in aligns:
            if is_func[r][c]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    on = max(abs(dr), abs(dc)) != 1
                    set_func(r + dr, c + dc, 1 if on else 0)

    for i in range(8, size - 8):
        set_func(6, i, 1 if i % 2 == 0 else 0)
        set_func(i, 6, 1 if i % 2 == 0 else 0)

    # Reservar bits de formato + módulo escuro fixo
    for i in range(9):
        if i != 6:
            set_func(8, i, 0)
            set_func(i, 8, 0)
    for i in range(8):
        set_func(8, size - 1 - i, 0)
        set_func(size - 1 - i, 8, 0)
    set_func(size - 8, 8, 1)

    # 4. Colocar bits de dados no zigue-zague vertical
    bit_idx = 0
    total_bits = len(stream) * 8
    up = True
    c = size - 1
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                cc = c + dc
                if not is_func[r][cc]:
                    bit = (stream[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1 if bit_idx < total_bits else 0
                    base[r][cc] = bit
                    bit_idx += 1
        up = not up
        c -= 2

    # 5. Escolher a melhor das 8 máscaras
    best_mat = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for col in range(size):
                if not is_func[r][col] and _mask_fn(mask, r, col):
                    cand[r][col] ^= 1
        fmt = _format_bits(mask)
        for i in range(6):
            cand[8][i] = (fmt >> (14 - i)) & 1
        cand[8][7] = (fmt >> 8) & 1
        cand[8][8] = (fmt >> 7) & 1
        cand[7][8] = (fmt >> 6) & 1
        for i in range(6):
            cand[5 - i][8] = (fmt >> (5 - i)) & 1
        for i in range(7):
            cand[size - 1 - i][8] = (fmt >> (14 - i)) & 1
        cand[size - 8][8] = 1
        for i in range(8):
            cand[8][size - 8 + i] = (fmt >> (7 - i)) & 1
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand

    assert best_mat is not None
    return [[bool(cell) for cell in row] for row in best_mat]


class QrCodeWidget(QWidget):
    """Desenha um QR Code real com zona de silêncio branca (legível por qualquer câmera em claro, escuro ou OLED)."""

    def __init__(self, text: str = "", size_px: int = 84, parent=None):
        super().__init__(parent)
        self._matrix: list[list[bool]] = []
        self.setFixedSize(size_px, size_px)
        if text:
            self.set_text(text)

    def set_text(self, text: str):
        self._matrix = encode_qr(text) if text else []
        self.update()

    def paintEvent(self, _event):
        if not self._matrix:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())

        # Fundo branco arredondado (zona de silêncio obrigatória para leitura rápida pela câmera)
        bg_path = QPainterPath()
        bg_path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 8.0, 8.0)
        p.fillPath(bg_path, QColor("#FFFFFF"))

        n = len(self._matrix)
        quiet = 2
        cell = (min(rect.width(), rect.height()) - 4.0) / (n + 2 * quiet)
        ox = (rect.width() - cell * n) / 2.0
        oy = (rect.height() - cell * n) / 2.0

        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setBrush(QColor("#141414"))
        p.setPen(Qt.PenStyle.NoPen)
        for r, row in enumerate(self._matrix):
            for c, on in enumerate(row):
                if on:
                    p.drawRect(QRectF(ox + c * cell, oy + r * cell, cell + 0.15, cell + 0.15))
        p.end()
