"""Client for the ENTSO-E Transparency Platform, the one source of market data.

The platform answers in XML. A document holds one or more time series, each with one or more
periods, and each period numbers its points from 1. In a series with the curve type A03 a
missing point repeats the one before it, so a day can come back with fewer points than it has
quarter hours.

The token is read from the environment variable ENTSO (a `.env` file works locally). It is sent
as a query parameter, which is the only way the platform takes it, so every error message is
stripped of it before it is raised or logged.
"""

from __future__ import annotations

import os
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx
import pandas as pd

from .http import USER_AGENT

URL = "https://web-api.tp.entsoe.eu/api"
TOKEN_VARIABLE = "ENTSO"
# The platform takes at most one year per request.
CHUNK_DAYS = 365
RESOLUTIONS = {"PT15M": 15, "PT30M": 30, "PT60M": 60, "P1D": 1440, "P7D": 10080}
REPEATS_LAST_VALUE = "A03"


class MissingToken(RuntimeError):
    pass


def token() -> str:
    value = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not value:
        raise MissingToken(
            f"No ENTSO-E token. Put {TOKEN_VARIABLE}=<token> in the environment or in .env."
        )
    return value


@dataclass
class Block:
    """One time series of a document: what it describes and its values by start time in UTC."""

    attributes: dict[str, str]
    minutes: int
    values: pd.Series


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _time(text: str) -> pd.Timestamp:
    return pd.Timestamp(datetime.strptime(text, "%Y-%m-%dT%H:%MZ"), tz="UTC")


def parse(xml: str) -> list[Block]:
    """Every time series of a document. An answer that says there is no data gives no blocks."""
    root = ET.fromstring(xml)
    if "Acknowledgement" in _local(root.tag):
        reason = " ".join(e.text or "" for e in root.iter() if _local(e.tag) == "text")
        if "No matching data" in reason:
            return []
        raise RuntimeError(f"ENTSO-E refused the request: {reason[:300]}")

    blocks = []
    for series in (e for e in root if _local(e.tag) == "TimeSeries"):
        attributes = {_local(e.tag): e.text or "" for e in series if len(e) == 0}
        # The production type sits one level down.
        attributes.update(
            {_local(e.tag): e.text or "" for e in series.iter() if _local(e.tag) == "psrType"}
        )
        repeats = attributes.get("curveType") == REPEATS_LAST_VALUE
        for period in (e for e in series if _local(e.tag) == "Period"):
            start = end = None
            minutes = 0
            points: dict[int, float] = {}
            for element in period:
                name = _local(element.tag)
                if name == "timeInterval":
                    start, end = (_time(e.text) for e in element)
                elif name == "resolution":
                    minutes = RESOLUTIONS[element.text]
                elif name == "Point":
                    fields = {_local(e.tag): e.text for e in element}
                    value = fields.get("price.amount", fields.get("quantity"))
                    points[int(fields["position"])] = float(value)
            step = pd.Timedelta(minutes=minutes)
            count = int((end - start) / step)
            values: dict[pd.Timestamp, float] = {}
            last = None
            for position in range(1, count + 1):
                if position in points:
                    last = points[position]
                elif not repeats:
                    continue
                if last is not None:
                    values[start + step * (position - 1)] = last
            index = pd.DatetimeIndex(list(values), tz="UTC")
            blocks.append(
                Block(attributes, minutes, pd.Series(list(values.values()), index, float))
            )
    return blocks


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "<token>") if secret else text


def get(params: dict[str, str], timeout: float = 120, tries: int = 5) -> list[Block]:
    """One request. Retries on timeouts and server errors, which the platform has now and then."""
    secret = token()
    last = ""
    for attempt in range(tries):
        try:
            response = httpx.get(
                URL,
                params={"securityToken": secret, **params},
                timeout=timeout,
                headers={"User-Agent": USER_AGENT},
            )
        except httpx.HTTPError as error:
            last = _redact(f"{type(error).__name__}: {error}", secret)
        else:
            if response.status_code == 200 or (
                response.status_code == 400 and "No matching data" in response.text
            ):
                return parse(response.text)
            if response.status_code in (401, 403):
                raise RuntimeError(f"ENTSO-E rejected the token (HTTP {response.status_code}).")
            last = _redact(f"HTTP {response.status_code}: {response.text[:200]}", secret)
            if response.status_code == 400:
                break
        time.sleep(2**attempt)
    described = ", ".join(f"{k}={v}" for k, v in params.items())
    raise RuntimeError(f"ENTSO-E request failed ({described}): {last}")


def _stamp(day: date) -> str:
    return f"{day:%Y%m%d}0000"


def fetch(params: dict[str, str], start: date, end: date) -> list[Block]:
    """Everything from the start of `start` to the start of `end`, both in UTC."""
    blocks: list[Block] = []
    cursor = start
    while cursor < end:
        stop = min(cursor + timedelta(days=CHUNK_DAYS), end)
        blocks += get({**params, "periodStart": _stamp(cursor), "periodEnd": _stamp(stop)})
        cursor = stop
    return blocks


def hourly_mean(blocks: list[Block]) -> pd.Series:
    """Mean per UTC hour of blocks that describe the same quantity. Where two resolutions cover
    the same hour the finer one is used, and an hour is kept only if all its periods are there."""
    hours: dict[int, pd.Series] = {}
    for minutes in sorted({b.minutes for b in blocks}, reverse=True):
        parts = [b.values for b in blocks if b.minutes == minutes and len(b.values)]
        if not parts or minutes > 60:
            continue
        values = pd.concat(parts)
        values = values[~values.index.duplicated(keep="last")].sort_index()
        grouped = values.groupby(values.index.floor("h"))
        hours[minutes] = grouped.mean()[grouped.count() >= 60 // minutes]
    result = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    # Coarsest first, so that a finer resolution overwrites it.
    for minutes in sorted(hours, reverse=True):
        result = hours[minutes].combine_first(result)
    return result.sort_index()
