"""Integrate the QCM rate into thickness per crucible pocket."""
from typing import Dict, List, Tuple

from .config import Config
from .logparser import read_columns

REQUIRED = ("Xtal Rate", "Crucible Position")
OPTIONAL = ("Evap EBG HV", "Evap Shutter Substrate O")
UNASSIGNED = "unassigned"


def integrate_file(path: str, cfg: Config) -> Dict[str, List[float]]:
    """Returns {pocket_key: [qcm_nm, substrate_nm]} where pocket_key is the pocket number as string
    or 'unassigned'. qcm = all material seen by the QCM; substrate = only while substrate shutter open."""
    cols, header, n = read_columns(path, REQUIRED, OPTIONAL)
    dt = cfg.sample_interval_s or header.interval_s
    rate, pos = cols["Xtal Rate"], cols["Crucible Position"]
    hv = cols.get("Evap EBG HV")
    shut = cols.get("Evap Shutter Substrate O")

    cache = {}

    def pocket_of(x):
        r = cache.get(x)
        if r is None:
            best = None
            for p in cfg.pockets:
                d = abs(x - p.position_mm)
                if d <= cfg.pocket_tolerance_mm and (best is None or d < best[0]):
                    best = (d, p)
            r = cache[x] = (str(best[1].number), best[1].tooling) if best else (UNASSIGNED, 1.0)
        return r

    out: Dict[str, List[float]] = {}
    min_rate, min_hv = cfg.min_rate_nm_s, cfg.min_hv_kV
    prev = 0.0
    prev_open = 0
    for i in range(n):
        r = rate[i]
        if r < min_rate or (hv is not None and hv[i] < min_hv):
            r = 0.0                                    # noise / gun off: negative rates also end up here
        if r or prev:
            key, tooling = pocket_of(round(pos[i], 1))
            inc = 0.5 * (r + prev) * dt * tooling      # trapezoid
            acc = out.setdefault(key, [0.0, 0.0])
            acc[0] += inc
            if shut is not None:                       # step is weighted by the mean shutter state of its ends
                acc[1] += inc * 0.5 * ((shut[i] == 1) + prev_open)
        prev = r
        prev_open = 1 if (shut is not None and shut[i] == 1) else 0
    return out
