"""Reader for PLASSYS binary .log files (layout reverse-engineered from sample logs).

File layout (little endian):
  header : b'Wl' | u16 version | u32 n_channels | f32 sample interval [s]
  channels (n times): u16 flag | str name | str format | payload
           str = u16 length + cp1252 bytes ; payload = 4 bytes (DO/DI) or 2 x f32 max,min (AO/AI)
  records: [n_digital x u16][n_analog x f32] back to back until end of file
Channels are ordered DO, DI, AO, AI. Channel names carry a 2-letter type prefix.
"""
import struct
from dataclasses import dataclass
from typing import Dict, List, Sequence

MAGIC = b"Wl"


class LogFormatError(Exception):
    """File is not a (supported) PLASSYS log."""


@dataclass
class LogHeader:
    version: int
    interval_s: float
    names: List[str]          # full channel names, file order
    n_dig: int
    n_ana: int
    data_offset: int

    @property
    def record_size(self) -> int:
        return 2 * self.n_dig + 4 * self.n_ana


def _read_str(buf, pos):
    (n,) = struct.unpack_from("<H", buf, pos)
    pos += 2
    if n > 255 or pos + n > len(buf):
        raise LogFormatError("bad string in header")
    return buf[pos:pos + n].decode("cp1252"), pos + n


def parse_header(buf: bytes) -> LogHeader:
    if len(buf) < 12 or buf[:2] != MAGIC:
        raise LogFormatError("not a PLASSYS log (bad magic)")
    version, = struct.unpack_from("<H", buf, 2)
    nch, interval = struct.unpack_from("<If", buf, 4)
    if not (0 < nch <= 500) or not (0.001 < interval < 3600):
        raise LogFormatError("implausible header values")
    pos, names, n_dig, n_ana = 12, [], 0, 0
    try:
        for _ in range(nch):
            pos += 2                                   # flag word
            name, pos = _read_str(buf, pos)
            _fmt, pos = _read_str(buf, pos)
            kind = name[:2]
            if kind in ("DO", "DI"):
                if n_ana:
                    raise LogFormatError("digital channel after analog channel")
                pos += 4
                n_dig += 1
            elif kind in ("AO", "AI"):
                pos += 8
                n_ana += 1
            else:
                raise LogFormatError(f"unknown channel type in '{name}'")
            names.append(name)
    except struct.error:
        raise LogFormatError("truncated header")
    if pos > len(buf):
        raise LogFormatError("truncated header")
    return LogHeader(version, interval, names, n_dig, n_ana, pos)


def read_columns(path: str, wanted: Sequence[str], optional: Sequence[str] = ()):
    """Read selected channels. `wanted` / `optional` are channel names WITHOUT the 2-letter prefix.
    Returns (columns: {name: tuple}, header, n_records). Missing required channel -> LogFormatError."""
    with open(path, "rb") as f:
        buf = f.read()
    h = parse_header(buf)
    index = {n[3:]: i for i, n in enumerate(h.names)}
    missing = [w for w in wanted if w not in index]
    if missing:
        raise LogFormatError("missing channel(s): " + ", ".join(missing))
    n = (len(buf) - h.data_offset) // h.record_size      # a half-written last record is ignored
    if n < 2:
        raise LogFormatError("no data records")
    fmt = "<" + "H" * h.n_dig + "f" * h.n_ana
    rows = struct.iter_unpack(fmt, memoryview(buf)[h.data_offset:h.data_offset + n * h.record_size])
    columns = list(zip(*rows))
    out = {k: columns[index[k]] for k in list(wanted) + [o for o in optional if o in index]}
    return out, h, n
