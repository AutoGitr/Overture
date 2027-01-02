"""The metadata values titles hold, such as genres and people."""

lazy from collections.abc import Collection, Iterable, Mapping

lazy from sqlmodel import col, delete, exists, insert, select
lazy from sqlmodel.ext.asyncio.session import AsyncSession

lazy from overture.db.models.term import MediaItemTerm, Term
lazy from overture.db.session import id_in
lazy from overture.domain import TermKind
lazy from overture.utils.present import present


def differing(
    held: Mapping[TermKind, list[str]], values: Mapping[TermKind, Iterable[str]]
) -> dict[TermKind, list[str]]:
    """Return those of *values* a title holding *held* does not have exactly so."""
    wanted = {
        kind: list(dict.fromkeys(name for name in names if name))
        for kind, names in values.items()
    }
    return {
        kind: names for kind, names in wanted.items() if held.get(kind, []) != names
    }


class TermRepository:
    """Give titles their values and read them back by title."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def assign(
        self, item_id: int, values: Mapping[TermKind, Iterable[str]]
    ) -> frozenset[TermKind]:
        """Give a stored title exactly these values of each kind named.

        Kinds not named stay. Returns the kinds that changed.
        """
        return (await self.assign_many({item_id: values})).get(item_id, frozenset())

    async def assign_many(
        self, values: Mapping[int, Mapping[TermKind, Iterable[str]]]
    ) -> dict[int, frozenset[TermKind]]:
        """Give at most a chunk of stored titles their values; return what changed."""
        held = await self.held(
            values, {kind for kinds in values.values() for kind in kinds}
        )
        stale = {
            item_id: changes
            for item_id, wanted in values.items()
            if (changes := differing(held.get(item_id, {}), wanted))
        }
        if stale:
            await self._replace(
                {
                    (item_id, kind): names
                    for item_id, changes in stale.items()
                    for kind, names in changes.items()
                }
            )
        return {item_id: frozenset(changes) for item_id, changes in stale.items()}

    async def held(
        self, item_ids: Collection[int], kinds: Collection[TermKind] | None = None
    ) -> dict[int, dict[TermKind, list[str]]]:
        """Return the values each title holds, by kind, in order.

        Args:
            item_ids: The titles to read; one that holds nothing is left out.
            kinds: The kinds to read; None reads them all.
        """
        query = (
            select(col(MediaItemTerm.media_item_id), col(MediaItemTerm.kind), Term.name)
            .join(Term, col(Term.id) == col(MediaItemTerm.term_id))
            .where(id_in(MediaItemTerm.media_item_id, item_ids))
            .order_by(
                col(MediaItemTerm.media_item_id),
                col(MediaItemTerm.kind),
                col(MediaItemTerm.position),
            )
        )
        if kinds is not None:
            query = query.where(col(MediaItemTerm.kind).in_(kinds))
        held: dict[int, dict[TermKind, list[str]]] = {}
        for item_id, kind, name in (await self.session.exec(query)).all():
            held.setdefault(item_id, {}).setdefault(kind, []).append(name)
        return held

    async def _replace(self, stale: Mapping[tuple[int, TermKind], list[str]]) -> None:
        """Rewrite these titles' values of these kinds, keyed by position."""
        ids = await self._term_ids(
            {(kind, name) for (_, kind), names in stale.items() for name in names}
        )
        by_kind: dict[TermKind, list[int]] = {}
        for item_id, kind in stale:
            by_kind.setdefault(kind, []).append(item_id)
        for kind, item_ids in by_kind.items():
            await self.session.exec(
                delete(MediaItemTerm)
                .where(
                    col(MediaItemTerm.kind) == kind,
                    col(MediaItemTerm.media_item_id).in_(item_ids),
                )
                .execution_options(synchronize_session=False)
            )
        links = [
            {
                "media_item_id": item_id,
                "kind": kind,
                "position": position,
                "term_id": ids[kind, name],
            }
            for (item_id, kind), names in stale.items()
            for position, name in enumerate(names)
        ]
        if links:
            await self.session.exec(insert(MediaItemTerm), params=links)

    async def _term_ids(
        self, wanted: Collection[tuple[TermKind, str]]
    ) -> dict[tuple[TermKind, str], int]:
        """Return the IDs of the terms *wanted* names, adding those not stored yet."""
        found = await self._stored_ids(wanted)
        missing = set(wanted) - found.keys()
        if missing:
            await self.session.exec(
                insert(Term),
                params=[{"kind": kind, "name": name} for kind, name in missing],
            )
            found |= await self._stored_ids(missing)
        return found

    async def _stored_ids(
        self, wanted: Collection[tuple[TermKind, str]]
    ) -> dict[tuple[TermKind, str], int]:
        names: dict[TermKind, list[str]] = {}
        for kind, name in wanted:
            names.setdefault(kind, []).append(name)
        found: dict[tuple[TermKind, str], int] = {}
        for kind, kind_names in names.items():
            rows = await self.session.exec(
                select(Term.id, Term.name).where(
                    col(Term.kind) == kind, id_in(Term.name, kind_names)
                )
            )
            found |= {
                (kind, name): present(term_id, "A stored term's ID")
                for term_id, name in rows.all()
            }
        return found

    async def prune(self) -> int:
        """Delete the terms no title holds any more; return how many."""
        result = await self.session.exec(
            delete(Term).where(
                ~exists().where(col(MediaItemTerm.term_id) == col(Term.id))
            )
        )
        return result.rowcount or 0
