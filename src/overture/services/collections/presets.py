"""OvertureDB's presets, and collections exported as portable files.

An OvertureDB preset and an export share one format. Each collection and set
in one is filled in for this install's libraries, so what it creates is ordinary.
"""

lazy import logging
lazy from collections.abc import Iterable
lazy from datetime import datetime

lazy from pydantic import ValidationError

lazy from overture.collection_rules.fields import FIELDS, dimension_needs_tmdb
lazy from overture.domain import (
    CollectionPosterStyle,
    FilterField,
    Integration,
    MediaType,
    PresetCategory,
)
lazy from overture.schemas.collection_additions import PresetGallery, PresetListing
lazy from overture.schemas.collection_presets import (
    CollectionPresetFile,
    PortableCollection,
    PortableGroup,
    PortableSet,
    PresetArt,
    PresetExport,
    PresetExportRequest,
    PresetImage,
    PresetMetadata,
    PresetPoster,
    PresetRefusal,
)
lazy from overture.schemas.collections import (
    CollectionContentPolicy,
    CollectionDetail,
    CollectionIdentity,
)
lazy from overture.schemas.criteria import FilterGroup
lazy from overture.services.catalog.presets import fetch_presets
lazy from overture.services.collections.access import CollectionAccess
lazy from overture.services.collections.groups import CollectionGroups
lazy from overture.services.collections.preset_items import PresetFiller
lazy from overture.services.collections.reader import CollectionReader
lazy from overture.services.collections.sources import (
    SOURCES,
    SourceResolver,
)
lazy from overture.utils.errors import InvalidRequestError, OvertureError, UpstreamError

logger = logging.getLogger(__name__)


class _RefusedError(OvertureError):
    """Why a collection or group cannot be exported."""


def _require_portable(criteria: Iterable[FilterGroup]) -> None:
    for group in criteria:
        for condition in group.field_conditions():
            if not FIELDS[condition.field].portable:
                raise _RefusedError(
                    f"It tests {FIELDS[condition.field].label.lower()}, "
                    "which only this install has"
                )


def _tests_labels(criteria: Iterable[FilterGroup]) -> bool:
    return any(
        condition.field is FilterField.LABEL
        for group in criteria
        for condition in group.field_conditions()
    )


def needed_integrations(file: CollectionPresetFile) -> list[Integration]:
    """The integrations the file's collections and sets read their titles from."""
    needs = {
        need
        for _, criteria in file.criteria()
        for need in (
            *(
                SOURCES[each.source.type].integration
                for each in criteria.source_conditions()
            ),
            *(_field_integration(each.field) for each in criteria.field_conditions()),
        )
    }
    for group in file.groups:
        if group.generator is None:
            continue
        if dimension_needs_tmdb(group.generator.dimension):
            needs.add(Integration.TMDB)
    return sorted(need for need in needs if need is not None)


def _field_integration(field: FilterField) -> Integration | None:
    return Integration.TMDB if FIELDS[field].tmdb else None


def _art(detail: CollectionDetail, warnings: list[str]) -> PresetArt | None:
    """The collection's art links; uploaded and generated art stays behind."""
    poster, background = detail.assets.poster, detail.assets.background
    if (poster.selected and poster.url is None) or (
        background.selected and background.url is None
    ):
        warnings.append(
            f"{detail.title}: uploaded and generated art stays on this install"
        )
    art = PresetArt(
        poster=PresetPoster(
            url=poster.url,
            style=poster.poster_style or CollectionPosterStyle.INDIVIDUAL,
        )
        if poster.url
        else None,
        background=PresetImage(url=background.url) if background.url else None,
    )
    return art if art.poster or art.background else None


class CollectionPresets:
    """List OvertureDB's presets and export portable collection files."""

    def __init__(
        self,
        *,
        access: CollectionAccess,
        sources: SourceResolver,
        reader: CollectionReader,
        groups: CollectionGroups,
    ) -> None:
        self._access = access
        self._sources = sources
        self._reader = reader
        self._groups = groups

    # The gallery

    async def published(self) -> dict[str, CollectionPresetFile]:
        """Return OvertureDB's presets by ID, without those this version cannot read.

        Raises:
            UpstreamError: When OvertureDB's presets cannot be read.
        """
        _, presets = await self._fetch()
        return {metadata.id: file for metadata, file in presets}

    async def gallery(self) -> PresetGallery:
        """Return OvertureDB's presets, each filled in for this install's libraries.

        They come by category, in the order categories are declared, then by
        title.
        """
        try:
            generated_at, presets = await self._fetch()
        except UpstreamError as exc:
            return PresetGallery(error=str(exc))
        categories = list(PresetCategory)
        filler = await self._filler()
        presets.sort(
            key=lambda preset: (
                categories.index(preset[0].category),
                preset[0].title.casefold(),
            )
        )
        return PresetGallery(
            generated_at=generated_at,
            presets=[
                PresetListing(
                    id=metadata.id,
                    preset=metadata,
                    items=filler.items(file, preset_id=metadata.id),
                    setup=self._setup(file),
                )
                for metadata, file in presets
            ],
        )

    async def read_file(self, file: CollectionPresetFile) -> PresetListing:
        """Return a file read from disk as the gallery lists a preset.

        OvertureDB does not follow it, even one exported to become a preset.
        """
        return PresetListing(
            id="file",
            preset=file.preset,
            items=(await self._filler()).items(file),
            setup=self._setup(file),
        )

    async def _filler(self) -> PresetFiller:
        return PresetFiller(await self._access.libraries.listed(), self._access.servers)

    @staticmethod
    async def _fetch() -> tuple[
        datetime, list[tuple[PresetMetadata, CollectionPresetFile]]
    ]:
        """Read when OvertureDB made its presets, and each that describes itself."""
        header, values = await fetch_presets()
        presets: list[tuple[PresetMetadata, CollectionPresetFile]] = []
        for value in values:
            try:
                file = CollectionPresetFile.model_validate(value)
            except ValidationError as exc:
                logger.warning(
                    "Left out an OvertureDB preset this version cannot read: %s",
                    exc.errors()[0]["msg"],
                )
                continue
            if file.preset is not None:
                presets.append((file.preset, file))
        return datetime.fromisoformat(header["generated_at"]), presets

    def _setup(self, file: CollectionPresetFile) -> list[str]:
        """What to set up for the integrations the file needs."""
        return [
            setup
            for need in needed_integrations(file)
            if (setup := self._sources.setup(need)) is not None
        ]

    # Exporting

    async def export(self, body: PresetExportRequest) -> PresetExport:
        """Return the chosen collections and groups as a portable file.

        A group brings its set and the collections it holds that its set does
        not make. What another install could not add is left out with why, and
        the file holds only what each collection is.
        """
        refused: list[PresetRefusal] = []
        warnings: list[str] = []
        known = {name.casefold(): name for name in await self._groups.names()}
        groups: list[PortableGroup] = []
        for requested in body.groups or []:
            name = known.get(requested.strip().casefold())
            if name is None:
                refused.append(PresetRefusal(title=requested, reason="No such group"))
                continue
            try:
                groups.append(await self._export_group(name))
            except _RefusedError as exc:
                refused.append(PresetRefusal(title=name, reason=str(exc)))
        chosen = set(body.collection_ids or [])
        names = {group.name.casefold() for group in groups}
        collections: list[PortableCollection] = []
        for row in await self._reader.listed():
            in_group = (
                row.collection_group is not None
                and row.collection_group.casefold() in names
                and row.generated_value is None
            )
            if row.id not in chosen and not in_group:
                continue
            if row.generated_value is not None:
                refused.append(
                    PresetRefusal(
                        title=row.title,
                        reason="Its group's set makes it; export the group",
                    )
                )
                continue
            try:
                detail = await self._reader.get(row.id)
                collections.append(await self._export_collection(detail, warnings))
            except _RefusedError as exc:
                refused.append(PresetRefusal(title=row.title, reason=str(exc)))
        if not groups and not collections:
            return PresetExport(refused=refused, warnings=warnings)
        try:
            file = CollectionPresetFile(
                preset=body.preset, groups=groups, collections=collections
            )
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return PresetExport(
            text=file.model_dump_json(indent=2, exclude_none=True) + "\n",
            count=len(groups) + len(collections),
            refused=refused,
            warnings=warnings,
        )

    async def _media_types(self, library_ids: Iterable[str]) -> dict[str, MediaType]:
        try:
            return await self._access.libraries.library_types(library_ids)
        except InvalidRequestError as exc:
            raise _RefusedError("It uses a library that is gone") from exc

    async def _export_group(self, name: str) -> PortableGroup:
        policy = await self._groups.policy(name)
        portable_set: PortableSet | None = None
        if (generator := policy.generator) is not None:
            _require_portable(
                [
                    generator.criteria,
                    *(
                        criteria
                        for value in generator.custom_values
                        for criteria in value.criteria.values()
                    ),
                ]
            )
            types = await self._media_types(generator.library_ids)
            portable_set = PortableSet(
                **generator.model_dump(exclude={"library_ids"}),
                media_types=sorted(set(types.values())),
            )
        return PortableGroup(
            **policy.model_dump(include=set(CollectionContentPolicy.model_fields)),
            name=name,
            generator=portable_set,
        )

    async def _export_collection(
        self, detail: CollectionDetail, warnings: list[str]
    ) -> PortableCollection:
        rule = detail.rule
        if rule is None:
            raise _RefusedError("Overture does not manage it")
        types = await self._media_types(
            library.library_id for library in rule.libraries
        )
        criteria: dict[MediaType, FilterGroup] = {}
        for library in rule.libraries:
            media_type = types[library.library_id]
            if criteria.setdefault(media_type, library.criteria) != library.criteria:
                raise _RefusedError(
                    f"Its {media_type.value} libraries select different titles"
                )
        _require_portable(criteria.values())
        if _tests_labels(criteria.values()):
            warnings.append(f"{detail.title}: tests labels another install may lack")
        return PortableCollection(
            **detail.model_dump(include=set(CollectionIdentity.model_fields)),
            **rule.model_dump(include=set(CollectionContentPolicy.model_fields)),
            smart=rule.smart,
            limit=rule.limit,
            criteria=criteria,
            art=_art(detail, warnings),
        )
