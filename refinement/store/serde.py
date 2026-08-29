"""(De)serialization helpers shared by store backends."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from refinement.engine.model import AppliedPatch, Json, PatchKind


def patch_to_dict(p: AppliedPatch) -> dict[str, Json]:
    return {
        "seq": p.seq,
        "kind": p.kind,
        "ops": p.ops,
        "inverse_ops": p.inverse_ops,
        "rationale": p.rationale,
        "source_message_id": p.source_message_id,
        "created_at": p.created_at.isoformat(),
    }


def patch_from_dict(d: dict[str, Json]) -> AppliedPatch:
    return AppliedPatch(
        seq=int(d["seq"]),
        kind=cast(PatchKind, d["kind"]),
        ops=cast(list[dict[str, Json]], d["ops"]),
        inverse_ops=cast(list[dict[str, Json]], d["inverse_ops"]),
        rationale=cast(str, d["rationale"]),
        source_message_id=cast(str | None, d["source_message_id"]),
        created_at=datetime.fromisoformat(cast(str, d["created_at"])),
    )
