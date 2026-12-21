"""Datove modely a (de)serializacia mesiacov pre cache na disku.

Bez zavislosti na Home Assistante, aby sa dali testovat samostatne.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass
class MagnaPoint:
    """Odberné miesto.

    `eic` je atribút `data-value` z portálu -- posiela sa v požiadavke, ale je
    to len poradie v rozbaľovačke a pri zmene účtu sa posunie. Na identitu
    (unique_id, statistic_id) slúži `code`, čo je EIC kód z labelu.
    """

    label: str
    kind: str
    eic: str
    code: str


@dataclass
class MagnaMonth:
    """Jeden mesiac jedného odberného miesta."""

    month: date
    total: float | None = None
    cost: float | None = None
    cost_label: str | None = None
    bands: dict[str, float] = field(default_factory=dict)
    daily: dict[str, dict[date, float]] = field(default_factory=dict)

    @property
    def has_data(self) -> bool:
        return bool(self.total)


def month_to_dict(month: MagnaMonth) -> dict[str, Any]:
    """MagnaMonth -> JSON-bezpecny slovnik."""
    return {
        "month": month.month.isoformat(),
        "total": month.total,
        "cost": month.cost,
        "cost_label": month.cost_label,
        "bands": dict(month.bands),
        "daily": {
            name: {day.isoformat(): value for day, value in days.items()}
            for name, days in month.daily.items()
        },
    }


def month_from_dict(raw: dict[str, Any]) -> MagnaMonth:
    """Opak `month_to_dict`; vyhodi KeyError/ValueError/TypeError pri poskodenych datach."""
    return MagnaMonth(
        month=date.fromisoformat(raw["month"]),
        total=raw.get("total"),
        cost=raw.get("cost"),
        cost_label=raw.get("cost_label"),
        bands=dict(raw.get("bands") or {}),
        daily={
            name: {date.fromisoformat(day): value for day, value in days.items()}
            for name, days in (raw.get("daily") or {}).items()
        },
    )


def point_to_dict(point: MagnaPoint) -> dict[str, str]:
    return {
        "label": point.label,
        "kind": point.kind,
        "eic": point.eic,
        "code": point.code,
    }


def point_from_dict(raw: dict[str, Any]) -> MagnaPoint:
    return MagnaPoint(
        label=raw["label"], kind=raw["kind"], eic=raw["eic"], code=raw["code"]
    )
