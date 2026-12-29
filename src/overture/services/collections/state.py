"""Whether each media server's copy of a collection is up to date with Overture.

Nothing flags a collection as unsynced: :func:`choices` says what its copy on a
server is to be, a sync records on the copy what the server took, and
:func:`copy_standing` compares the two. A default changed for a whole group or for
every collection so counts at once, on exactly the copies it changes.
"""

lazy import json
lazy from dataclasses import dataclass

lazy from overture.collection_rules.formats import InvalidFormatError
lazy from overture.db.models.media_collection import CollectionCopy, MediaCollection
lazy from overture.domain import CopyState
lazy from overture.services.collection_policy.effective import CollectionPolicy
lazy from overture.services.collections.display import filtering, shown
lazy from overture.services.collections.rules import managed_rule
lazy from overture.utils.hashing import sha256_digest
lazy from overture.utils.types import JsonValue

#: The choices a server only shows, by the name a reason gives each. A server
#: that keeps no copy lacks none of them.
_SHOWN = frozendict(
    {
        "title": "title",
        "summary": "summary",
        "sort_title": "sort title",
        "order": "order",
        "mode": "collection mode",
        "filtering": "collection filtering",
        "visibility": "visibility",
        "home_order": "Home order",
        "member_label": "member label",
    }
)
#: The choices that decide which titles a copy holds, and whether there is one.
_HOLDS = frozendict(
    {
        "criteria": "criteria",
        "sync_mode": "sync mode",
        "minimum": "minimum",
        "season": "season",
        "deselected": "collection set",
    }
)
#: The choices sent after a copy's members and details, each with its step.
STEP_CHOICES = frozendict({"home_order": "Home order", "member_label": "Member label"})


def choices(
    row: MediaCollection,
    policy: CollectionPolicy,
    copy: CollectionCopy,
    *,
    plex: bool,
) -> dict[str, JsonValue]:
    """Everything chosen in Overture that decides what *copy* is on its server.

    *plex* says a Plex server keeps it, which takes choices others do not.

    Raises:
        InvalidFormatError: A template cannot be filled in.
    """
    rule = managed_rule(row)
    smart = rule.smart and plex
    text = shown(row, policy)
    wanted: dict[str, JsonValue] = {
        "title": row.title,
        "summary": text.summary or "",
        "sort_title": text.sort_title or "",
        "order": policy.order_type,
        "criteria": criteria_digest(copy, limit=rule.item_limit, smart=smart),
        "sync_mode": policy.sync_mode,
        "minimum": [policy.minimum_items, policy.delete_below_minimum],
        "season": [
            policy.active_start_mmdd,
            policy.active_end_mmdd,
            policy.delete_when_inactive,
        ],
        "deselected": row.deselected,
    }
    if plex:
        wanted |= {
            "mode": policy.collection_mode,
            "filtering": filtering(policy, smart=smart),
            "visibility": [
                policy.visible_home,
                policy.visible_shared,
                policy.visible_library,
            ],
            "home_order": policy.home_order,
            "member_label": policy.member_label or "",
        }
    return wanted


def criteria_digest(copy: CollectionCopy, *, limit: int | None, smart: bool) -> str:
    """Name what a copy's libraries select, which can be thousands of titles."""
    selects = {
        "libraries": {part.library_id: part.criteria for part in copy.libraries},
        "limit": limit,
        "smart": smart,
    }
    return sha256_digest(json.dumps(selects, sort_keys=True).encode())


@dataclass(slots=True, frozen=True)
class CopyStanding:
    """How a server's copy compares with Overture's choices."""

    state: CopyState
    #: Why the server is behind, or why Overture cannot tell, as a sentence.
    reason: str | None = None


def copy_standing(
    row: MediaCollection,
    policy: CollectionPolicy,
    copy: CollectionCopy,
    *,
    plex: bool,
) -> CopyStanding:
    """Compare what *copy*'s server last confirmed with what Overture wants there.

    A collection Overture does not manage is what its server has.
    """
    if row.rule is None:
        return CopyStanding(CopyState.SYNCED)
    if copy.problem is not None:
        return CopyStanding(CopyState.BEHIND, f"Its last sync failed: {copy.problem}")
    try:
        wanted = choices(row, policy, copy, plex=plex)
    except InvalidFormatError as exc:
        return CopyStanding(CopyState.BEHIND, f"Its next sync will fail: {exc}")
    if (applied := copy.applied) is None:
        return CopyStanding(
            CopyState.BEHIND,
            "Not on the server until its next sync"
            if copy.server_item_id is None
            else "Its last changes have not reached the server",
        )
    names = {**_SHOWN, **_HOLDS} if copy.server_item_id is not None else _HOLDS
    changed = [
        label
        for name, label in names.items()
        if name in wanted and name in applied and applied[name] != wanted[name]
    ]
    if row.awaits_members(copy):
        changed.append("members")
    if changed:
        return CopyStanding(
            CopyState.BEHIND, f"Changed since its last sync: {', '.join(changed)}"
        )
    if any(name in wanted and name not in applied for name in names):
        return CopyStanding(CopyState.UNCONFIRMED, "Not confirmed until its next sync")
    return CopyStanding(CopyState.SYNCED)
