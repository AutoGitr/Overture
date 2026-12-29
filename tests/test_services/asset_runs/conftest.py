"""Assets runs over the test database, with no server and nothing to download."""

lazy import pytest

lazy from overture.config import Settings
lazy from overture.db.session import Database
lazy from overture.services.art.matcher import ArtMatcher
lazy from overture.services.asset_runs.run import AssetRuns
lazy from tests.helpers.asset_run_helpers import art_matcher, make_asset_runs


@pytest.fixture
def matcher(app_config: Settings, database: Database) -> ArtMatcher:
    return art_matcher(app_config=app_config, database=database)


@pytest.fixture
def runs(app_config: Settings, database: Database, matcher: ArtMatcher) -> AssetRuns:
    return make_asset_runs(
        art_matcher=matcher, app_config=app_config, database=database
    )
