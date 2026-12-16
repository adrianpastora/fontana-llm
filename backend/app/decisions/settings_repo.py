"""Per-user decision settings (chain, shadow sampling, approval thresholds)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import bindparam
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:  # router_core imports this module
    from app.decisions.router_core import ChainEntry

_NUMERIC = (
    "shadow_rate", "shadow_maintenance_rate", "shadow_max_share",
    "approve_min_rank_corr", "approve_min_agreement", "max_agreement_drop",
    "paid_calibration_cap_usd",
)
_INTS = ("shadow_target", "shadow_daily_cap", "approve_min_n")


@dataclass
class DecisionSettings:
    chain: list["ChainEntry"] = field(default_factory=list)
    shadow_rate: float = 0.10
    shadow_target: int = 500
    shadow_maintenance_rate: float = 0.01
    shadow_max_share: float = 0.5
    shadow_daily_cap: int = 1000
    approve_min_n: int = 200
    approve_min_rank_corr: float = 0.8
    approve_min_agreement: float = 0.85
    max_agreement_drop: float = 0.03
    paid_calibration_cap_usd: float = 0.0
    updated_at: dt.datetime | None = None


_SCALARS = [f.name for f in fields(DecisionSettings) if f.name not in ("chain", "updated_at")]


class MalformedChain(ValueError):
    """The stored chain JSON is not a list of {model, providers} objects (answered 422)."""


def _chain_from_json(raw: Any) -> list["ChainEntry"]:
    from app.decisions.router_core import ChainEntry
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise MalformedChain("cadena de decisión mal formada en los ajustes: no es una lista")
    out = []
    for i, e in enumerate(raw):
        providers = e.get("providers") if isinstance(e, dict) else None
        if (not isinstance(e, dict) or not isinstance(e.get("model"), str)
                or not (providers is None or (isinstance(providers, list)
                                              and all(isinstance(p, str) for p in providers)))):
            raise MalformedChain(f"cadena de decisión mal formada en los ajustes: entrada {i}")
        out.append(ChainEntry(e["model"], providers))
    return out


def _chain_to_json(chain: list) -> list[dict]:
    out = []
    for e in chain:
        if isinstance(e, dict):
            out.append({"model": e["model"], "providers": e.get("providers")})
        else:
            out.append({"model": e.model, "providers": e.providers})
    return out


class SettingsRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, user_id: int) -> DecisionSettings:
        cols = ", ".join(["chain", *_SCALARS, "updated_at"])
        row = (await self.session.execute(
            text(f"SELECT {cols} FROM decision_settings WHERE user_id = :u"), {"u": user_id},
        )).mappings().first()
        if row is None:
            return DecisionSettings()
        data: dict[str, Any] = {"chain": _chain_from_json(row["chain"]), "updated_at": row["updated_at"]}
        for name in _SCALARS:
            data[name] = int(row[name]) if name in _INTS else float(row[name])
        return DecisionSettings(**data)

    async def put(self, user_id: int, **changes: Any) -> DecisionSettings:
        unknown = set(changes) - set(_SCALARS) - {"chain"}
        if unknown:
            raise ValueError(f"ajustes desconocidos: {', '.join(sorted(unknown))}")
        params: dict[str, Any] = {"u": user_id}
        names: list[str] = []
        for k, v in changes.items():
            names.append(k)
            params[k] = _chain_to_json(v) if k == "chain" else v
        cols = ", ".join(["user_id", *names])
        vals = ", ".join([":u", *(f":{n}" for n in names)])
        sets = ", ".join([*(f"{n} = EXCLUDED.{n}" for n in names), "updated_at = now()"])
        stmt = text(
            f"INSERT INTO decision_settings ({cols}) VALUES ({vals}) "
            f"ON CONFLICT (user_id) DO UPDATE SET {sets}"
        )
        if "chain" in names:
            stmt = stmt.bindparams(bindparam("chain", type_=JSONB))
        await self.session.execute(stmt, params)
        return await self.get(user_id)
