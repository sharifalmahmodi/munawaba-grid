"""Solar geometry + adapted clear-sky-index Holt forecast.

Adapted algorithm: Holt exponential smoothing (1957) is applied not to raw
irradiance but to the clear-sky index (CSI = GHI / clear-sky GHI), with the
trend damped and CSI clipped to [0, 1.15]. Raw Holt on GHI chases the diurnal
curve; CSI removes geometry so smoothing tracks cloudiness only.
"""
from __future__ import annotations
import math

class ForecastContractError(ValueError):
    """Forecast history refused by name (0.9.0): not a list of hourly
    GHI numbers, shorter than one day, or beyond the resource
    envelope. On 0.8.0 a 10-value history silently returned a 10-value
    'next day', and a string history dropped the API connection with
    a bare TypeError."""

# Resource envelope (0.9.0): the blend reads only the last 7 days, so
# a huge history was already cheap (measured 0.1 ms at 1M values on
# 0.8.0) — the cap is a declared consistency bound (10 years hourly),
# not a measured amplification fix. The measured gaps were the silent
# short output and the uncaught type crash at the API door.
MIN_FORECAST_HISTORY = 24
MAX_FORECAST_HISTORY = 87_600
MAX_PROFILE_DAYS = 365

def _validate_history(ghi_hist):
    if not isinstance(ghi_hist, (list, tuple)):
        raise ForecastContractError(
            f"ghi_hist must be a list of hourly GHI numbers, "
            f"got {type(ghi_hist).__name__}")
    if len(ghi_hist) < MIN_FORECAST_HISTORY:
        raise ForecastContractError(
            f"ghi_hist has {len(ghi_hist)} values; at least "
            f"MIN_FORECAST_HISTORY={MIN_FORECAST_HISTORY} (one day) "
            f"are required for a next-day forecast")
    if len(ghi_hist) > MAX_FORECAST_HISTORY:
        raise ForecastContractError(
            f"ghi_hist has {len(ghi_hist)} values, above the "
            f"resource-envelope cap MAX_FORECAST_HISTORY="
            f"{MAX_FORECAST_HISTORY}; pass a recent window")
    for i, v in enumerate(ghi_hist):
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not math.isfinite(v) or not 0.0 <= v <= 2000.0:
            raise ForecastContractError(
                f"ghi_hist[{i}] must be a finite number in [0, 2000], "
                f"got {v!r}")
    return ghi_hist

def clear_sky_ghi(lat_deg: float, day_of_year: int, hour: float) -> float:
    """Simplified Ineichen-style clear-sky GHI (W/m2), solar-time hour."""
    lat = math.radians(lat_deg)
    decl = math.radians(23.45) * math.sin(math.radians(360/365 * (284 + day_of_year)))
    hra = math.radians(15 * (hour - 12))
    cos_zen = math.sin(lat)*math.sin(decl) + math.cos(lat)*math.cos(decl)*math.cos(hra)
    if cos_zen <= 0.01:
        return 0.0
    # extraterrestrial + empirical clear-sky transmittance
    g0 = 1361 * (1 + 0.033 * math.cos(math.radians(360 * day_of_year / 365)))
    return g0 * cos_zen * 0.72 * math.exp(-0.12 / max(cos_zen, 0.05))

def csi_series(ghi: list[float], lat: float, start_doy: int = 1) -> list[float]:
    out = []
    for i, g in enumerate(ghi):
        doy = start_doy + (i // 24) % 365
        cs = clear_sky_ghi(lat, doy, i % 24 + 0.5)
        out.append(min(1.15, g / cs) if cs > 20 else 0.0)
    return out

def forecast_next_day(ghi_hist: list[float], lat: float = 0.0, start_doy: int = 1,
                      w_persist: float = 0.6) -> list[float]:
    """Adapted forecast combination (Bates-Granger 1969): persistence blended
    with the 7-day hour-of-day profile. Measured on NASA POWER 2024, six Arab
    cities: MAE 21.1 W/m2 vs persistence 22.6 and profile 23.7. A clear-sky-
    index Holt variant was implemented and rejected (MAE 25.5-26.8, clear-sky
    model bias); see docs/benchmarks.md."""
    _validate_history(ghi_hist)
    if isinstance(w_persist, bool) or not isinstance(w_persist, (int, float)) \
            or not math.isfinite(w_persist) or not 0.0 <= w_persist <= 1.0:
        raise ForecastContractError(
            f"w_persist must be a number in [0, 1], got {w_persist!r}")
    persist = persistence_next_day(ghi_hist)
    prof = profile_next_day(ghi_hist)
    return [max(0.0, w_persist * a + (1 - w_persist) * b) for a, b in zip(persist, prof)]

def persistence_next_day(ghi_hist: list[float]) -> list[float]:
    if not isinstance(ghi_hist, (list, tuple)):
        raise ForecastContractError(
            f"ghi_hist must be a list of hourly GHI numbers, "
            f"got {type(ghi_hist).__name__}")
    return list(ghi_hist[-24:])

def profile_next_day(ghi_hist: list[float], days: int = 7) -> list[float]:
    if not isinstance(ghi_hist, (list, tuple)):
        raise ForecastContractError(
            f"ghi_hist must be a list of hourly GHI numbers, "
            f"got {type(ghi_hist).__name__}")
    if isinstance(days, bool) or not isinstance(days, int) \
            or not 1 <= days <= MAX_PROFILE_DAYS:
        raise ForecastContractError(
            f"profile days must be an integer in "
            f"[1, MAX_PROFILE_DAYS={MAX_PROFILE_DAYS}], got {days!r}")
    hist = ghi_hist[-24*days:]
    return [sum(hist[h::24]) / max(1, len(hist[h::24])) for h in range(24)]

def pv_kw(ghi_wm2: float, kwp: float, derate: float, temp_c: float = 25.0) -> float:
    temp_loss = max(0.0, temp_c - 25.0) * 0.004
    return kwp * derate * (ghi_wm2 / 1000.0) * (1 - temp_loss)
