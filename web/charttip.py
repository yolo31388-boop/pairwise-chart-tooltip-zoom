"""Chart tooltip behaviour for linked, zoomable line charts.

Behaviours implemented here:

* ``cht_nearest_point`` -- hover hit-testing picks the data point nearest to
  the cursor instead of the point adjacent in the array.
* ``cht_viewport_range`` -- the tooltip range comes from the current viewport,
  never from the complete data set.
* ``cht_link_broadcast`` -- a hover event is broadcast to every linked chart.
* ``cht_touch_hold`` -- a long press keeps the tooltip visible after release.
* ``cht_empty_placeholder`` -- missing values render as a placeholder.
* ``cht_unit_format`` -- numbers are formatted according to their unit.

Every public function accepts a mapping payload or positional arguments and
never raises for malformed input; failures are reported in the returned
mapping so the functions are safe to call from pointer/touch handlers.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
from datetime import date, datetime, time, timezone
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "cht_nearest_point",
    "cht_viewport_range",
    "cht_link_broadcast",
    "cht_touch_hold",
    "cht_empty_placeholder",
    "cht_unit_format",
    "load_charttip",
    "build_charttip",
    "render_charttip",
    "validate_charttip",
    "metrics_charttip",
    "audit_charttip",
    "fallback_charttip",
    "determinism_charttip",
    "replay_charttip",
]

PLACEHOLDER = "—"
EMPTY_TOKENS = {
    "",
    "null",
    "none",
    "nil",
    "nan",
    "undefined",
    "-",
    "n/a",
    "na",
}


# ---------------------------------------------------------------------------
# internal helpers
# ---------------------------------------------------------------------------
def _payload(payload: Any, args: Sequence[Any], names: Sequence[str]) -> dict:
    """Normalise positional/keyword input into a mapping.

    A non-mapping payload becomes ``names[0]``; any further positional
    arguments map to the following names.
    """
    if isinstance(payload, Mapping):
        return dict(payload)
    data: dict[str, Any] = {}
    if payload is not None:
        data[names[0]] = payload
    for name, value in zip(names[1:], args):
        data[name] = value
    return data


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and (not isinstance(value, float) or math.isfinite(value))
    )


def _to_float(value: Any) -> float | None:
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _timestamp(value: Any) -> float | None:
    """Convert numbers/dates/ISO strings into epoch seconds."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, date):
        return _timestamp(datetime(value.year, value.month, value.day))
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        number = _to_float(text)
        if number is not None:
            return number
        try:
            return _timestamp(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def _point_xy(point: Any) -> tuple[Any, Any]:
    """Extract (x, y) coordinates from a point of any accepted shape.

    Values are returned in their original type (numbers or date strings) so
    callers can echo them back to the UI; use ``_to_float`` for arithmetic.
    """
    if isinstance(point, Mapping):
        x = point.get("x", point.get("time", point.get("ts", point.get("label"))))
        y = point.get("y", point.get("value", point.get("v")))
        return x, y
    if isinstance(point, (list, tuple)):
        if len(point) >= 2:
            return point[0], point[1]
        if len(point) == 1:
            return point[0], None
    return point, None


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        return list(value.values())
    return [value]


def _coord(value: Any) -> float | None:
    """Numeric position for a value that may be a number, date or label."""
    number = _to_float(value)
    if number is not None:
        return number
    return _timestamp(value)


def _infer_label(value: Any, points: Sequence[Any]) -> Any:
    """Map a normalised numeric x back to the original label if possible."""
    if value is None:
        return None
    for point in points:
        raw, _ = _point_xy(point)
        if isinstance(raw, (str, date, datetime)):
            raw_value = _timestamp(raw)
            if raw_value == value:
                return raw
    return value


# ---------------------------------------------------------------------------
# behaviour 1: nearest point hit-testing
# ---------------------------------------------------------------------------
def cht_nearest_point(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Return the data point nearest to a cursor position.

    Accepted input mapping keys: ``points``/``data``, ``x``/``query_x``,
    ``y``/``query_y`` (optional), ``threshold`` (optional), ``mode``
    (``"xy"`` or ``"x"``).  Points may be ``{"x": .., "y": ..}`` mappings,
    ``(x, y)`` pairs, or bare values (x = index).
    """
    names = ("points", "x", "y")
    data = _payload(payload, args, names)
    data.update(kwargs)
    points = _as_list(data.get("points", data.get("data")))
    if not points:
        return {
            "ok": False,
            "found": False,
            "index": None,
            "point": None,
            "distance": None,
            "reason": "no points",
        }

    cursor_x = _coord(data.get("x", data.get("query_x", data.get("cursor_x"))))
    cursor_y = _to_float(data.get("y", data.get("query_y", data.get("cursor_y"))))
    mode = str(data.get("mode", "xy" if cursor_y is not None else "x")).lower()
    threshold = _to_float(data.get("threshold", data.get("max_distance")))

    best_index: int | None = None
    best_distance: float | None = None
    best_point: Any = None
    best_raw: tuple[Any, Any] = (None, None)

    for index, point in enumerate(points):
        raw_x, raw_y = _point_xy(point)
        px = _coord(raw_x)
        py = _to_float(raw_y)
        if px is None and py is None:
            continue
        if px is None:
            px = float(index)
        if cursor_x is None and cursor_y is None:
            continue
        dx = abs(px - cursor_x) if cursor_x is not None else 0.0
        if mode == "xy" and cursor_y is not None and py is not None:
            dy = abs(py - cursor_y)
            distance = math.hypot(dx, dy)
        else:
            distance = dx
        if best_distance is None or distance < best_distance or (
            distance == best_distance and index < best_index
        ):
            best_index = index
            best_distance = distance
            best_point = point
            best_raw = (raw_x if raw_x is not None else px, raw_y)

    if best_index is None:
        return {
            "ok": False,
            "found": False,
            "index": None,
            "point": None,
            "distance": None,
            "reason": "no usable points",
        }

    within = threshold is None or best_distance <= threshold
    return {
        "ok": True,
        "found": within,
        "index": best_index,
        "point": best_point,
        "x": best_raw[0],
        "y": best_raw[1],
        "distance": best_distance,
        "within_threshold": within,
        "strategy": "nearest",
        "count": len(points),
    }


# ---------------------------------------------------------------------------
# behaviour 2: viewport-scoped range
# ---------------------------------------------------------------------------
def cht_viewport_range(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Return the tooltip range for the current viewport.

    Accepted keys: ``points``/``data``, ``viewport``/``window``/``range``
    (a ``{"start": .., "end": ..}`` mapping, ``[start, end]`` pair, or two
    numbers), or top-level ``start``/``end``.  The reported range always
    follows the viewport; the full data range is reported separately.
    """
    names = ("points", "viewport")
    data = _payload(payload, args, names)
    data.update(kwargs)
    points = _as_list(data.get("points", data.get("data")))

    viewport = data.get("viewport", data.get("window", data.get("range")))
    start = data.get("start", data.get("x0"))
    end = data.get("end", data.get("x1"))
    if isinstance(viewport, Mapping):
        start = viewport.get("start", viewport.get("x0", viewport.get("min", start)))
        end = viewport.get("end", viewport.get("x1", viewport.get("max", end)))
    elif isinstance(viewport, (list, tuple)) and len(viewport) >= 2:
        start, end = viewport[0], viewport[1]

    xs: list[float] = []
    for point in points:
        x, _ = _point_xy(point)
        value = _coord(x)
        if value is not None:
            xs.append(value)

    x_start = _coord(start) if start is not None else None
    x_end = _coord(end) if end is not None else None
    if x_start is None and xs:
        x_start = min(xs)
    if x_end is None and xs:
        x_end = max(xs)
    if x_start is not None and x_end is not None and x_start > x_end:
        x_start, x_end = x_end, x_start

    def inside(point: Any) -> bool:
        x, _ = _point_xy(point)
        value = _coord(x)
        if value is None:
            return False
        if x_start is not None and value < x_start:
            return False
        if x_end is not None and value > x_end:
            return False
        return True

    visible = [point for point in points if inside(point)]
    full_start = min(xs) if xs else None
    full_end = max(xs) if xs else None
    start_out = start if start is not None or full_start is None else _infer_label(xs[0], points)
    end_out = end if end is not None or full_end is None else _infer_label(xs[-1], points)

    return {
        "start": start_out,
        "end": end_out,
        "range": [start_out, end_out],
        "points": visible,
        "visible": visible,
        "count": len(visible),
        "total": len(points),
        "full_start": _infer_label(full_start, points),
        "full_end": _infer_label(full_end, points),
        "zoomed": bool(
            x_start is not None
            and x_end is not None
            and full_start is not None
            and full_end is not None
            and (x_start > full_start or x_end < full_end)
        ),
        "source": "viewport",
    }


# ---------------------------------------------------------------------------
# behaviour 3: linked-chart event broadcast
# ---------------------------------------------------------------------------
def cht_link_broadcast(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Broadcast one hover/leave event to all linked charts.

    Accepted keys: ``event``, ``charts``/``targets``/``subscribers``,
    ``source``/``origin``.  The source chart is never sent its own event
    back.  Chart entries may be ids or ``{"id": ..}`` mappings.
    """
    names = ("event", "charts", "source")
    data = _payload(payload, args, names)
    data.update(kwargs)
    event = data.get("event", data.get("payload"))
    charts = _as_list(data.get("charts", data.get("targets", data.get("subscribers"))))
    source = data.get("source", data.get("origin", data.get("chart")))

    target_ids: list[Any] = []
    for chart in charts:
        if isinstance(chart, Mapping):
            chart_id = chart.get("id", chart.get("chart", chart.get("name")))
            if chart.get("enabled", chart.get("linked", True)) is False:
                continue
        else:
            chart_id = chart
        if chart_id is None or chart_id == source:
            continue
        if chart_id not in target_ids:
            target_ids.append(chart_id)

    deliveries = [
        {"chart": chart_id, "event": event, "source": source, "broadcast": True}
        for chart_id in target_ids
    ]
    return {
        "ok": True,
        "event": event,
        "source": source,
        "targets": target_ids,
        "deliveries": deliveries,
        "count": len(deliveries),
        "echo": False,
    }


# ---------------------------------------------------------------------------
# behaviour 4: long-press touch hold
# ---------------------------------------------------------------------------
def cht_touch_hold(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Decide whether a touch gesture keeps the tooltip open.

    Accepted keys: ``press``/``start`` and ``release``/``end`` timestamps
    (milliseconds), ``moves``/``move`` with ``{"x": .., "y": ..}`` positions,
    ``position``/``start_position``, ``hold_ms`` (default 500) and
    ``tolerance`` (default 10).  Alternatively ``events`` may be a list of
    pointer events.  A press longer than ``hold_ms`` stays visible after
    release; moving beyond the tolerance cancels it; a short tap dismisses it.
    """
    names = ("press", "release")
    data = _payload(payload, args, names)
    data.update(kwargs)

    press = data.get("press", data.get("start"))
    release = data.get("release", data.get("end"))
    moves = _as_list(data.get("moves", data.get("move")))
    hold_ms = _to_float(data.get("hold_ms", data.get("hold_duration", 500))) or 500
    tolerance = _to_float(data.get("tolerance", data.get("move_tolerance", 10)))
    if tolerance is None:
        tolerance = 10

    events = _as_list(data.get("events"))
    if events and press is None:
        for event in events:
            if not isinstance(event, Mapping):
                continue
            kind = str(event.get("type", event.get("kind", ""))).lower()
            stamp = event.get("t", event.get("time", event.get("timestamp")))
            if kind in ("down", "press", "pointerdown", "touchstart") or press is None:
                press = stamp
                if data.get("position") is None:
                    data["position"] = {
                        "x": event.get("x", event.get("clientX")),
                        "y": event.get("y", event.get("clientY")),
                    }
            elif kind in ("move", "pointermove", "touchmove"):
                moves.append(
                    {
                        "t": stamp,
                        "x": event.get("x", event.get("clientX")),
                        "y": event.get("y", event.get("clientY")),
                    }
                )
            elif kind in ("up", "release", "pointerup", "touchend"):
                release = stamp

    t_press = _timestamp(press)
    t_release = _timestamp(release)
    duration = None
    if t_press is not None and t_release is not None:
        duration = max(0.0, t_release - t_press)
        if duration < 10:  # timestamps given in seconds rather than ms
            duration *= 1000.0

    position = data.get("position", data.get("start_position"))
    origin = _point_xy(position) if position is not None else (None, None)

    max_move = 0.0
    for move in moves:
        mx, my = _point_xy(move)
        if origin[0] is not None and mx is not None:
            dx = abs(mx - origin[0])
            dy = abs(my - origin[1]) if origin[1] is not None and my is not None else 0.0
            max_move = max(max_move, math.hypot(dx, dy))

    moved = max_move > tolerance
    held = duration is not None and duration >= hold_ms

    if moved:
        state = "cancelled"
        visible = False
        reason = "moved beyond tolerance"
    elif held:
        state = "held"
        visible = True
        reason = "long press keeps tooltip"
    elif duration is None:
        state = "active"
        visible = True
        reason = "press in progress"
    else:
        state = "dismissed"
        visible = False
        reason = "short tap dismisses tooltip"

    return {
        "ok": True,
        "state": state,
        "visible": visible,
        "sticky": state == "held",
        "duration": duration,
        "hold_ms": hold_ms,
        "tolerance": tolerance,
        "max_move": max_move,
        "moved": moved,
        "held": held,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# behaviour 5: empty-value placeholder
# ---------------------------------------------------------------------------
def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str):
        return value.strip().lower() in EMPTY_TOKENS
    return False


def cht_empty_placeholder(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Render missing values as a placeholder instead of ``null``.

    Accepts a scalar value, a ``{"value": .., "placeholder": ..}`` mapping,
    or ``{"values": [...]}`` for a list of series values.
    """
    names = ("value", "placeholder")
    data = _payload(payload, args, names)
    data.update(kwargs)
    placeholder = data.get("placeholder", data.get("empty_text", PLACEHOLDER))
    if _is_empty(placeholder):
        placeholder = PLACEHOLDER

    values = data.get("values")
    if values is not None:
        items = []
        for value in _as_list(values):
            empty = _is_empty(value)
            items.append(
                {
                    "value": value,
                    "empty": empty,
                    "text": placeholder if empty else value,
                }
            )
        return {
            "ok": True,
            "placeholder": placeholder,
            "items": items,
            "texts": [item["text"] for item in items],
            "empty_count": sum(1 for item in items if item["empty"]),
            "count": len(items),
        }

    value = data.get("value")
    empty = _is_empty(value)
    return {
        "ok": True,
        "value": value,
        "empty": empty,
        "text": placeholder if empty else value,
        "placeholder": placeholder,
    }


# ---------------------------------------------------------------------------
# behaviour 6: unit-aware number formatting
# ---------------------------------------------------------------------------
_UNITS = {
    # unit -> (prefix, suffix, decimals)
    "": ("", "", 2),
    "plain": ("", "", 2),
    "number": ("", "", 2),
    "count": ("", "", 0),
    "%": ("", "%", 1),
    "percent": ("", "%", 1),
    "usd": ("$", "", 2),
    "$": ("$", "", 2),
    "eur": ("\u20ac", "", 2),
    "\u20ac": ("\u20ac", "", 2),
    "gbp": ("\u00a3", "", 2),
    "\u00a3": ("\u00a3", "", 2),
    "cny": ("\u00a5", "", 2),
    "jpy": ("\u00a5", "", 2),
    "\u00a5": ("\u00a5", "", 2),
    "ms": ("", "ms", 0),
    "s": ("", "s", 1),
    "sec": ("", "s", 1),
    "min": ("", "min", 1),
    "h": ("", "h", 1),
}

_BYTE_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def _format_bytes(value: float, precision: int) -> tuple[str, str]:
    sign = "-" if value < 0 else ""
    size = abs(float(value))
    unit_index = 0
    while size >= 1024 and unit_index < len(_BYTE_UNITS) - 1:
        size /= 1024.0
        unit_index += 1
    suffix = _BYTE_UNITS[unit_index]
    number = f"{size:.{precision}f}".rstrip("0").rstrip(".")
    return sign, f"{number} {suffix}"


def cht_unit_format(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Format one value according to its unit.

    Accepted keys: ``value``, ``unit``, ``precision`` (decimals, default from
    the unit), ``grouping`` (thousands separator), ``compact`` (``1.2K``
    style), ``currency``.  ``%`` treats values within ``[-1, 1]``
    as fractions (``0.42`` -> ``42.0%``).  Supported units: percent,
    currency symbols/codes, bytes, durations and plain numbers.  Non-numeric
    or missing values return the placeholder text.
    """
    names = ("value", "unit")
    data = _payload(payload, args, names)
    data.update(kwargs)
    value = data.get("value")
    unit = str(data.get("unit", data.get("currency", "")) or "").strip()
    grouping = bool(data.get("grouping", data.get("thousands", True)))
    compact = bool(data.get("compact", False))

    number = _to_float(value)
    if number is None:
        return {
            "ok": True,
            "value": value,
            "unit": unit,
            "text": data.get("placeholder", PLACEHOLDER),
            "empty": True,
            "numeric": None,
        }

    key = unit.lower()
    if key in ("bytes", "byte", "b") or key in _BYTE_UNITS:
        precision = data.get("precision")
        precision = 1 if precision is None else int(_to_float(precision) or 1)
        if key in _BYTE_UNITS:
            number *= 1024 ** _BYTE_UNITS.index(key)
        sign, body = _format_bytes(number, precision)
        prefix, suffix, formatted = sign, "", body
    else:
        prefix, suffix, default_precision = _UNITS.get(key, ("", unit, 2))
        if key in ("%", "percent") and abs(number) <= 1.0:
            number *= 100
        precision = data.get("precision")
        precision = default_precision if precision is None else int(_to_float(precision) or 0)
        formatted = f"{number:,.{precision}f}" if grouping else f"{number:.{precision}f}"
        if compact and abs(number) >= 1000:
            magnitude = 0
            short = number
            while abs(short) >= 1000 and magnitude < 4:
                short /= 1000.0
                magnitude += 1
            suffix = f"{'KMBT'[magnitude - 1]}{suffix}"
            formatted = f"{short:.1f}".rstrip("0").rstrip(".")

    text = f"{prefix}{formatted}{suffix}" if prefix or suffix else formatted
    return {
        "ok": True,
        "value": value,
        "numeric": number,
        "unit": unit,
        "text": text,
        "formatted": text,
        "prefix": prefix,
        "suffix": suffix,
        "empty": False,
    }


# ---------------------------------------------------------------------------
# pipeline: load -> build -> render
# ---------------------------------------------------------------------------
def _normalise_series(raw: Any) -> list[dict]:
    """Turn any accepted series shape into ``{"id", "points"}`` records."""
    if isinstance(raw, Mapping) and "points" not in raw and "data" not in raw:
        items = [dict(id=key, points=value) for key, value in raw.items()]
    else:
        items = _as_list(raw)
    series: list[dict] = []
    for item in items:
        if isinstance(item, Mapping):
            points = item.get("points", item.get("data"))
            if points is None and ("x" in item or "y" in item):
                points = [item]
            series.append(
                {
                    "id": item.get("id", item.get("name", item.get("label"))),
                    "unit": item.get("unit", ""),
                    "points": _as_list(points),
                    "color": item.get("color"),
                }
            )
        else:
            series.append({"id": None, "unit": "", "points": _as_list(item), "color": None})
    return series


def load_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Load chart data from a JSON path, inline JSON mapping or series list.

    Accepted payloads: ``{"source": path_or_json}``, ``{"data": ...}``,
    ``{"series": ...}`` or a bare series list.  Returns ``{"ok", "source",
    "series", "count"}`` and reports failures in the mapping (``ok: False,
    ``error: ...``) instead of raising.
    """
    names = ("source",)
    data = _payload(payload, args, names)
    data.update(kwargs)
    source = data.get(
        "source",
        data.get("path", data.get("data", data.get("series", data.get("datasets", payload)))),
    )
    raw: Any = source
    origin = "memory"
    error = None

    if isinstance(source, (str, os.PathLike)):
        path = os.fspath(source)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = json.load(handle)
                origin = path
            except (OSError, ValueError) as exc:
                raw, error = None, str(exc)
        else:
            try:
                raw = json.loads(path)
                origin = "inline"
            except ValueError:
                raw, error = None, "not a file path or JSON document"

    if raw is None:
        series = []
    elif isinstance(raw, Mapping):
        series = _normalise_series(raw.get("series", raw.get("datasets", raw.get("data", raw))))
    else:
        series = _normalise_series(raw)

    return {
        "ok": error is None,
        "source": origin,
        "error": error,
        "series": series,
        "count": sum(len(item["points"]) for item in series),
        "series_count": len(series),
    }


def build_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Build the normalised tooltip model from raw series and options."""
    names = ("series", "viewport")
    data = _payload(payload, args, names)
    data.update(kwargs)
    raw = data.get("series", data.get("data", data.get("points")))
    series = _normalise_series(raw) if raw is not None else []
    viewport = data.get("viewport", data.get("window"))
    unit = data.get("unit", "")
    placeholder = data.get("placeholder", PLACEHOLDER)

    for item in series:
        item["unit"] = item.get("unit") or unit
        item["visible"] = cht_viewport_range({"points": item["points"], "viewport": viewport})["points"]

    return {
        "ok": True,
        "series": series,
        "viewport": viewport,
        "unit": unit,
        "placeholder": placeholder if not _is_empty(placeholder) else PLACEHOLDER,
        "point_count": sum(len(item["points"]) for item in series),
        "visible_count": sum(len(item["visible"]) for item in series),
        "empty": not any(item["points"] for item in series),
    }


def render_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Render the tooltip for a cursor position.

    Uses nearest-point hit-testing, viewport-scoped range, unit-aware
    formatting and empty-value placeholders.  Output contains ``text`` and
    escaped ``html``.
    """
    names = ("model", "cursor")
    data = _payload(payload, args, names)
    data.update(kwargs)
    model = data.get("model", data.get("chart", data.get("series")))
    if isinstance(model, Mapping) and "series" in model:
        built = model
    else:
        built = build_charttip(
            {
                "series": data.get("series", model),
                "viewport": data.get("viewport"),
                "unit": data.get("unit", ""),
                "placeholder": data.get("placeholder", PLACEHOLDER),
            }
        )
    series = built.get("series") or []
    if not series:
        return {
            "ok": False,
            "text": built.get("placeholder", PLACEHOLDER),
            "html": built.get("placeholder", PLACEHOLDER),
            "rows": [],
            "reason": "no data",
        }

    cursor = data.get("cursor", data.get("point"))
    position = data.get("position", data.get("x"))
    query: dict[str, Any] = {}
    if isinstance(cursor, Mapping):
        query = dict(cursor)
    elif isinstance(position, Mapping):
        query = dict(position)
    elif position is not None:
        query["x"] = position
    if "x" not in query and "time" not in query:
        first = series[0]["points"]
        query["x"] = 0 if not first else _point_xy(first[0])[0]

    rows = []
    label = None
    for item in series:
        points = item.get("visible") or item["points"]
        hit = cht_nearest_point({"points": points, "x": query.get("x"), "y": query.get("y")})
        x, y = (hit["x"], hit["y"]) if hit["found"] else (None, None)
        if label is None and x is not None:
            label = x
        formatted = cht_unit_format(
            {
                "value": y,
                "unit": item.get("unit", built.get("unit", "")),
                "placeholder": built.get("placeholder", PLACEHOLDER),
            }
        )
        rows.append(
            {
                "series": item.get("id"),
                "index": hit.get("index"),
                "x": x,
                "value": y,
                "empty": formatted["empty"],
                "text": formatted["text"],
            }
        )

    texts = [row["text"] for row in rows]
    text = ", ".join(str(value) for value in ([label] if label is not None else []) + texts)
    escaped = html.escape(text)
    return {
        "ok": True,
        "text": text,
        "html": escaped,
        "rows": rows,
        "label": label,
        "range": cht_viewport_range({"points": series[0]["points"], "viewport": built.get("viewport")})["range"],
    }


def validate_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Validate a tooltip model and report issues without raising.

    Checks series shape, non-finite coordinates, duplicate x values,
    unsorted points, unknown units and malformed viewports.
    """
    names = ("model",)
    data = _payload(payload, args, names)
    data.update(kwargs)
    model = data.get("model", data.get("chart", data.get("series", payload)))
    if isinstance(model, Mapping) and "series" in model:
        built = model
    else:
        built = build_charttip({"series": model, "viewport": data.get("viewport")})

    issues: list[dict] = []
    for position, item in enumerate(built.get("series") or []):
        points = item.get("points") or []
        if not points:
            issues.append({"level": "warning", "code": "empty_series", "series": position})
            continue
        xs: list[float] = []
        for index, point in enumerate(points):
            x, y = _point_xy(point)
            if x is None:
                issues.append({"level": "warning", "code": "missing_x", "series": position, "index": index})
            if isinstance(y, float) and not math.isfinite(y):
                issues.append({"level": "error", "code": "non_finite_value", "series": position, "index": index})
            if x is not None:
                if xs and x < xs[-1]:
                    issues.append({"level": "warning", "code": "unsorted", "series": position, "index": index})
                if x in xs:
                    issues.append({"level": "warning", "code": "duplicate_x", "series": position, "index": index})
                xs.append(x)
        unit = str(item.get("unit", ""))
        if unit and unit.lower() not in _UNITS and unit.lower() not in ("bytes", "byte", "b"):
            issues.append({"level": "info", "code": "unknown_unit", "series": position, "unit": unit})

    viewport = built.get("viewport")
    if viewport is not None:
        first_series = (built.get("series") or [{}])[0]
        ranged = cht_viewport_range({"points": first_series.get("points", []), "viewport": viewport})
        if ranged["start"] is None or ranged["end"] is None:
            issues.append({"level": "error", "code": "invalid_viewport", "viewport": viewport})

    errors = sum(1 for issue in issues if issue["level"] == "error")
    return {
        "ok": errors == 0,
        "valid": errors == 0,
        "issues": issues,
        "error_count": errors,
        "warning_count": sum(1 for issue in issues if issue["level"] == "warning"),
        "checked": sum(len(item.get("points") or []) for item in built.get("series") or []),
    }


def metrics_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Compute descriptive metrics for the loaded series."""
    names = ("model",)
    data = _payload(payload, args, names)
    data.update(kwargs)
    model = data.get("model", data.get("chart", data.get("series", payload)))
    if isinstance(model, Mapping) and "series" in model:
        built = model
    else:
        built = build_charttip({"series": model})

    total = 0
    empty = 0
    per_series = []
    all_values: list[float] = []
    for position, item in enumerate(built.get("series") or []):
        values: list[float] = []
        count = len(item.get("points") or [])
        for point in item.get("points") or []:
            _, y = _point_xy(point)
            y = _to_float(y)
            total += 1
            if y is None:
                empty += 1
            else:
                values.append(y)
                all_values.append(y)
        entry = {
            "id": item.get("id"),
            "points": count,
            "empty": count - len(values),
            "min": min(values) if values else None,
            "max": max(values) if values else None,
            "mean": (sum(values) / len(values)) if values else None,
            "sum": sum(values) if values else None,
            "index": position,
        }
        per_series.append(entry)

    return {
        "ok": True,
        "series": per_series,
        "points": total,
        "empty": empty,
        "empty_ratio": (empty / total) if total else 0.0,
        "min": min(all_values) if all_values else None,
        "max": max(all_values) if all_values else None,
        "mean": (sum(all_values) / len(all_values)) if all_values else None,
        "series_count": len(per_series),
    }


def audit_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Audit the whole tooltip pipeline and summarise findings."""
    names = ("model",)
    data = _payload(payload, args, names)
    data.update(kwargs)
    model = data.get("model", data.get("chart", data.get("series", payload)))
    if isinstance(model, Mapping) and "series" in model:
        built = model
    else:
        built = build_charttip({"series": model})

    validation = validate_charttip({"model": built})
    stats = metrics_charttip({"model": built})
    series = built.get("series") or []

    findings: list[str] = []
    if not series:
        findings.append("no series")
    if stats["empty"]:
        findings.append(f"{stats['empty']} empty values are rendered as placeholders")
    if validation["error_count"]:
        findings.append(f"{validation['error_count']} validation errors")
    first = series[0]["points"] if series else []
    cursor = data.get("cursor", 0)
    preview = render_charttip({"model": built, "cursor": cursor})
    findings_text = "; ".join(findings) if findings else "tooltip pipeline looks healthy"

    return {
        "ok": validation["ok"],
        "findings": findings,
        "summary": findings_text,
        "validation": validation,
        "metrics": stats,
        "preview": preview,
        "series_count": len(series),
        "point_count": stats["points"],
        "first_point": first[0] if first else None,
    }


def fallback_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Produce a safe tooltip result when rendering fails.

    Tries the normal pipeline first; on any exception or empty data returns
    a placeholder tooltip so the UI never shows a broken/blank state.
    """
    names = ("model",)
    data = _payload(payload, args, names)
    data.update(kwargs)
    model = data.get("model", data.get("chart", data.get("series", payload)))
    placeholder = data.get("placeholder", data.get("empty_text", PLACEHOLDER))
    if _is_empty(placeholder):
        placeholder = PLACEHOLDER

    try:
        rendered = render_charttip({"model": model, "cursor": data.get("cursor", 0)})
    except Exception as exc:  # pragma: no cover - defensive by design
        return {
            "ok": False,
            "fallback": True,
            "text": placeholder,
            "html": html.escape(placeholder),
            "rows": [],
            "error": str(exc),
            "reason": "exception",
        }

    if not rendered.get("ok") or not rendered.get("rows"):
        return {
            "ok": False,
            "fallback": True,
            "text": placeholder,
            "html": html.escape(placeholder),
            "rows": [],
            "error": rendered.get("reason", "no rows"),
            "reason": "empty",
        }

    return {
        "ok": True,
        "fallback": False,
        "text": rendered["text"],
        "html": rendered["html"],
        "rows": rendered["rows"],
        "error": None,
        "reason": "rendered",
    }


def determinism_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Check that the pipeline is deterministic and fingerprint the output.

    Runs the build/render pipeline twice (or on two supplied samples) and
    compares canonical JSON serialisations.
    """
    names = ("model",)
    data = _payload(payload, args, names)
    data.update(kwargs)

    def canon(value: Any) -> str:
        return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)

    first_input = data.get("first", data.get("model", data.get("chart", data.get("series", payload))))
    second_input = data.get("second", first_input)
    cursor = data.get("cursor", 0)

    first = build_charttip({"series": first_input})
    second = build_charttip({"series": second_input})
    first_render = render_charttip({"model": first, "cursor": cursor})
    second_render = render_charttip({"model": second, "cursor": cursor})

    first_text = canon(first)
    second_text = canon(second)
    stable = first_text == second_text

    fingerprint = hashlib.sha256(first_text.encode("utf-8")).hexdigest()
    render_fingerprint = hashlib.sha256(canon(first_render).encode("utf-8")).hexdigest()

    return {
        "ok": True,
        "deterministic": stable,
        "stable": stable,
        "hash": fingerprint,
        "render_hash": render_fingerprint,
        "digest": fingerprint,
        "runs": 2,
        "difference": None if stable else "outputs differ",
        "sample": first_render.get("text"),
    }


def replay_charttip(payload: Any = None, *args: Any, **kwargs: Any) -> dict:
    """Replay a sequence of tooltip events in order.

    Each event is a mapping with ``type`` (``hover``/``move``/``leave``/
    ``press``/``release``/``tap``), optional ``x``/``y`` and an optional
    ``chart`` id.  Hover events are nearest-point matched and broadcast to
    the linked charts; the returned ``frames`` show what the tooltip showed
    after each event, and ``final`` shows the settled state.
    """
    names = ("events",)
    data = _payload(payload, args, names)
    data.update(kwargs)
    events = _as_list(data.get("events", data.get("sequence")))

    model = data.get("model", data.get("chart", data.get("series")))
    if isinstance(model, Mapping) and "series" in model:
        built = model
    else:
        built = build_charttip({"series": data.get("series", model)})

    charts = _as_list(data.get("charts"))
    source = data.get("source")
    hold_ms = _to_float(data.get("hold_ms", 500)) or 500

    tooltip: dict | None = None
    press = None
    frames: list[dict] = []
    for step, event in enumerate(events):
        if not isinstance(event, Mapping):
            continue
        kind = str(event.get("type", event.get("kind", "hover"))).lower()
        frame = {"step": step, "type": kind}
        if kind in ("hover", "move", "over", "pointermove"):
            cursor = {"x": event.get("x", event.get("time")), "y": event.get("y")}
            tooltip = render_charttip({"model": built, "cursor": cursor})
            link = cht_link_broadcast(
                {"event": {"chart": source, "type": kind, "x": event.get("x"), "y": event.get("y")},
                 "charts": charts,
                 "source": source}
            )
            frame["tooltip"] = tooltip.get("text")
            frame["targets"] = link["targets"]
        elif kind in ("leave", "out", "pointerleave", "mouseout"):
            tooltip = None
            link = cht_link_broadcast({"event": {"chart": source, "type": kind}, "charts": charts, "source": source})
            frame["tooltip"] = None
            frame["targets"] = link["targets"]
        elif kind in ("press", "down", "touchstart", "pointerdown"):
            press = event.get("t", event.get("time", 0))
            tooltip = render_charttip({"model": built, "cursor": {"x": event.get("x"), "y": event.get("y")}})
            frame["tooltip"] = tooltip.get("text")
        elif kind in ("release", "up", "touchend", "pointerup"):
            held = cht_touch_hold(
                {
                    "press": press,
                    "release": event.get("t", event.get("time", 0)),
                    "position": event.get("position"),
                    "moves": [event.get("move")] if event.get("move") else [],
                    "hold_ms": hold_ms,
                }
            )
            press = None
            if not held["visible"]:
                tooltip = None
            frame["tooltip"] = tooltip.get("text") if tooltip else None
            frame["held"] = held["held"]
            frame["state"] = held["state"]
        else:
            frame["tooltip"] = tooltip.get("text") if tooltip else None
        frame["visible"] = bool(tooltip and tooltip.get("ok"))
        frames.append(frame)

    visible = sum(1 for frame in frames if frame["visible"])
    return {
        "ok": True,
        "frames": frames,
        "count": len(frames),
        "visible_frames": visible,
        "events": len(events),
        "final": frames[-1] if frames else None,
        "tooltip": frames[-1]["tooltip"] if frames else None,
    }
