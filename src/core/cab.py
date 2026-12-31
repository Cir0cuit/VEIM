"""Microsoft's cabinet files, as far as the definitions need them: one folder,
compressed with LZX, which nothing in Python's library unpacks. For catalogs of
a few megabytes; it is far too slow for more."""
import struct
from typing import Dict, List

MAX_UNPACKED = 32 * 1024 * 1024
FRAME = 32768


class BadCabinet(Exception):
    pass


class _Bits:
    """LZX's bits: 16-bit little-endian words, each read from its top."""

    def __init__(self, data: bytes):
        self.data, self.at, self.held, self.count = data, 0, 0, 0

    def _fill(self, n: int) -> None:
        while self.count < n:
            word = self.data[self.at:self.at + 2]
            self.at += 2
            if self.at > len(self.data) + 32:
                raise BadCabinet("it ends too early")
            self.held = (self.held << 16) | (int.from_bytes(word, "little") if len(word) == 2 else 0)
            self.count += 16

    def peek(self, n: int) -> int:
        self._fill(n)
        return (self.held >> (self.count - n)) & ((1 << n) - 1)

    def drop(self, n: int) -> None:
        self.count -= n
        self.held &= (1 << self.count) - 1

    def read(self, n: int) -> int:
        if not n:
            return 0
        value = self.peek(n)
        self.drop(n)
        return value

    def align(self) -> None:
        self.drop(self.count % 16)


class _Codes:
    """A canonical Huffman code, given by the length of each symbol's."""

    def __init__(self, lengths: List[int]):
        self.longest = max(lengths, default=0)
        self.table: Dict[int, tuple] = {}
        code = 0
        for length in range(1, self.longest + 1):
            for symbol, of in enumerate(lengths):
                if of == length:
                    self.table[(length, code)] = symbol
                    code += 1
            code <<= 1
        # Looked up at once for whatever comes, instead of bit by bit.
        self.fast = [None] * (1 << self.longest)
        for (length, code), symbol in self.table.items():
            start = code << (self.longest - length)
            for i in range(start, start + (1 << (self.longest - length))):
                if i >= len(self.fast):
                    raise BadCabinet("a code that cannot be")
                self.fast[i] = (symbol, length)

    def next(self, bits: _Bits) -> int:
        found = self.fast[bits.peek(self.longest)] if self.longest else None
        if found is None:
            raise BadCabinet("a code that is not there")
        bits.drop(found[1])
        return found[0]


def _slots(window_bits: int) -> int:
    return {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50}[window_bits]


_EXTRA = [0 if i < 4 else min((i - 2) // 2, 17) for i in range(51)]
_BASE = [0]
for _bits in _EXTRA[:-1]:
    _BASE.append(_BASE[-1] + (1 << _bits))


def _undo_calls(out: bytearray, size: int) -> None:
    """LZX rewrites what looks like a processor's call instruction, in text
    as well. This turns it back, frame by frame."""
    for start in range(0, len(out), FRAME):
        end = min(start + FRAME, len(out)) - 10
        at = out.find(b"\xe8", start)
        while start <= at < end:
            target, = struct.unpack_from("<i", out, at + 1)
            if -at <= target < size:
                struct.pack_into("<i", out, at + 1, target - at if target >= 0 else target + size)
            at = out.find(b"\xe8", at + 5)


class _Lzx:
    def __init__(self, data: bytes, window_bits: int):
        self.bits, self.slots = _Bits(data), _slots(window_bits)
        self.main_lengths = [0] * (256 + 8 * self.slots)
        self.length_lengths = [0] * 249

    def _read_lengths(self, lengths: List[int], start: int, end: int) -> None:
        bits = self.bits
        pre = _Codes([bits.read(4) for _ in range(20)])
        at = start
        while at < end:
            symbol = pre.next(bits)
            if symbol == 17:
                run, value = bits.read(4) + 4, 0
            elif symbol == 18:
                run, value = bits.read(5) + 20, 0
            elif symbol == 19:
                run = bits.read(1) + 4
                value = (lengths[at] - pre.next(bits)) % 17
            else:
                run, value = 1, (lengths[at] - symbol) % 17
            if at + run > end:
                raise BadCabinet("code lengths run over")
            lengths[at:at + run] = [value] * run
            at += run

    def unpack(self, size: int) -> bytes:
        bits, out = self.bits, bytearray()
        r0 = r1 = r2 = 1
        translated = bits.read(32) if bits.read(1) else 0
        left = kind = 0
        main = length_codes = aligned = None
        while len(out) < size:
            frame_end = min(len(out) - len(out) % FRAME + FRAME, size)
            while len(out) < frame_end:
                if not left:
                    if kind == 3 and self.odd:
                        bits.at += 1
                    kind, left = bits.read(3), bits.read(24)
                    if kind in (1, 2):
                        if kind == 2:
                            aligned = _Codes([bits.read(3) for _ in range(8)])
                        self._read_lengths(self.main_lengths, 0, 256)
                        self._read_lengths(self.main_lengths, 256, len(self.main_lengths))
                        main = _Codes(self.main_lengths)
                        self._read_lengths(self.length_lengths, 0, 249)
                        length_codes = _Codes(self.length_lengths)
                    elif kind == 3:
                        # Up to 16 bits of padding: a full word when aligned.
                        bits.read(bits.count % 16 or 16)
                        bits.at -= bits.count // 8
                        bits.held = bits.count = 0
                        r0, r1, r2 = struct.unpack_from("<III", bits.data, bits.at)
                        bits.at += 12
                        self.odd = left % 2
                    else:
                        raise BadCabinet("a block of an unknown kind")
                if kind == 3:
                    n = min(left, frame_end - len(out))
                    out += bits.data[bits.at:bits.at + n]
                    bits.at += n
                    left -= n
                    continue
                symbol = main.next(bits)
                if symbol < 256:
                    out.append(symbol)
                    left -= 1
                    continue
                symbol -= 256
                length = symbol & 7
                if length == 7:
                    length += length_codes.next(bits)
                length += 2
                slot = symbol >> 3
                if slot == 0:
                    offset = r0
                elif slot == 1:
                    offset, r1 = r1, r0
                    r0 = offset
                elif slot == 2:
                    offset, r2 = r2, r0
                    r0 = offset
                else:
                    extra = _EXTRA[slot]
                    if kind == 2 and extra >= 3:
                        offset = _BASE[slot] - 2 + (bits.read(extra - 3) << 3) + aligned.next(bits)
                    else:
                        offset = _BASE[slot] - 2 + bits.read(extra)
                    r0, r1, r2 = offset, r0, r1
                if offset > len(out) or length > left:
                    raise BadCabinet("a repetition of what is not there")
                left -= length
                if offset >= length:
                    out += out[-offset:len(out) - offset + length]
                else:
                    piece = bytes(out[-offset:])
                    out += (piece * (length // offset + 1))[:length]
            if len(out) > frame_end:
                raise BadCabinet("a frame runs over")
            if kind != 3 or not left:
                if bits.count % 16:
                    bits.align()
        if translated:
            _undo_calls(out, translated)
        return bytes(out)

    odd = 0


def unpack(data: bytes) -> Dict[str, bytes]:
    """{name: content} of the cabinet. Raises BadCabinet."""
    try:
        return _unpack(data)
    except (struct.error, IndexError, KeyError) as e:
        raise BadCabinet("it is damaged") from e


def _unpack(data: bytes) -> Dict[str, bytes]:
    if data[:4] != b"MSCF":
        raise BadCabinet("it is no cabinet")
    files_at, = struct.unpack_from("<I", data, 16)
    folders, count, flags = struct.unpack_from("<HHH", data, 26)
    at, folder_extra, block_extra = 36, 0, 0
    if flags & 4:
        header_extra, folder_extra, block_extra = struct.unpack_from("<HBB", data, 36)
        at += 4 + header_extra
    if folders != 1 or flags & 3:
        raise BadCabinet("it is of a kind that is not needed here")
    blocks_at, blocks, kind = struct.unpack_from("<IHH", data, at)
    if kind & 15 != 3:
        raise BadCabinet("it is not compressed with LZX")
    packed, size, at = b"", 0, blocks_at
    pieces = []
    for _ in range(blocks):
        _sum, n, whole = struct.unpack_from("<IHH", data, at)
        at += 8 + block_extra
        pieces.append(data[at:at + n])
        at += n
        size += whole
    if size > MAX_UNPACKED:
        raise BadCabinet("it is far larger than it should be")
    packed = b"".join(pieces)
    content = _Lzx(packed, kind >> 8 & 31).unpack(size)
    out, at = {}, files_at
    for _ in range(count):
        n, start = struct.unpack_from("<II", data, at)
        end = data.index(b"\0", at + 16)
        out[data[at + 16:end].decode("utf-8", "replace")] = content[start:start + n]
        at = end + 1
    return out
