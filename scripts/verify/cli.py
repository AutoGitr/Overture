"""The verify command: what it checks, and its report."""

lazy import argparse
lazy import asyncio
lazy import shutil
lazy import sys
lazy from pathlib import Path
lazy from typing import Any

lazy from overture.media_servers.base import BaseMediaServerProvider
lazy from overture.media_servers.registry import ProviderRegistry
lazy from scripts.verify import __doc__ as verify_doc
lazy from scripts.verify import first_run
lazy from scripts.verify.checks import servers, verify_overture
lazy from scripts.verify.common import Case, api_key
lazy from scripts.verify.containers import SERVERS, Containers
lazy from scripts.verify.flow import Direct, FlowCheck
lazy from scripts.verify.instance import Instance, OwnOverture
lazy from scripts.verify.media import write_media
lazy from scripts.verify.media_browser import MediaBrowserServer
lazy from scripts.verify.plex import PlexServer
lazy from scripts.verify.report import report
lazy from scripts.verify.writes import WriteCheck, compare_writes, write_provider

#: Where a run against containers works, and leaves its report and logs.
_FOLDER = Path(__file__).resolve().parents[2] / ".verify"


def _finish(cases: list[Case], destination: Path | None) -> int:
    """Write the report, returning the exit status."""
    text = report(cases)
    problems = [case for case in cases if case.problem]
    if destination:
        destination.write_text(text)
        for case in problems:
            print(f"{case.server}: {case.check}: {case.label}: {case.problem}")
        print(f"{len(cases)} checks, {len(problems)} problems; wrote {destination}")
    else:
        print(text)
    return 1 if problems else 0


async def check_addresses(args: argparse.Namespace) -> int:
    """Read an Overture and the servers the arguments name."""
    verify = not args.insecure
    direct = {server.server: server for server in servers(args, verify=verify)}
    try:
        cases = await verify_overture(args.url, api_key(), direct, verify=verify)
    finally:
        for server in direct.values():
            await server.client.aclose()
    return _finish(cases, args.report)


async def check_containers(args: argparse.Namespace) -> int:
    """Check an Overture of this checkout against new servers in containers."""
    names: tuple[str, ...] = tuple(args.servers)
    results = _FOLDER / "-".join(names)
    shutil.rmtree(results, ignore_errors=True)
    work = results / "work"
    (work / "tools").mkdir(parents=True)
    (work / "overture").mkdir()
    containers = Containers(work, names)
    try:
        try:
            print("Starting the servers...", flush=True)
            containers.up()
            containers.copy_tools(work / "tools")
            # Themes need Deno beside FFmpeg, which the stand-in for yt-dlp
            # never runs.
            (work / "tools/deno").symlink_to("/bin/true")
            write_media(work / "tools/ffmpeg", work / "media", work / "media/.clips")
            cases = await _check_servers(containers, work)
            return _finish(cases, results / "report.md")
        finally:
            containers.write_logs(results)
    finally:
        # Whatever failed, nothing of the run stays.
        containers.down()
        if (log := work / "overture/overture.log").exists():
            log.rename(results / "overture.log")
        shutil.rmtree(work)


async def _check_servers(containers: Containers, work: Path) -> list[Case]:
    """Set the servers up, and run every check against them."""
    secrets: dict[str, str] = {}
    for name in containers.names:
        print(f"Setting up {name}...", flush=True)
        url = containers.url(name)
        secrets[name] = (
            await first_run.plex(url)
            if name == "plex"
            else await first_run.media_browser(name, url)
        )
    given = {name: (containers.url(name), secret) for name, secret in secrets.items()}
    direct: dict[str, Direct] = {
        name: PlexServer(url, secret)
        if name == "plex"
        else MediaBrowserServer(name, url, secret)
        for name, (url, secret) in given.items()
    }
    cases: list[Case] = []
    writes: list[WriteCheck] = []
    for name, (url, secret) in given.items():
        print(f"Writing to {name}...", flush=True)
        check = WriteCheck(direct[name], url, secret, verify=True)
        cases.extend(await check.run())
        writes.append(check)
    cases.append(compare_writes(writes))

    instance = Instance(work / "overture", work / "tools")
    overture = OwnOverture(instance.url)
    registries: list[ProviderRegistry] = []
    try:
        instance.start(given, work / "media")
        await instance.ready()
        providers: dict[str, tuple[Direct, BaseMediaServerProvider[Any]]] = {}
        for name, (url, secret) in given.items():
            registry, provider = write_provider(name, url, secret, verify=True)
            registries.append(registry)
            providers[name] = (direct[name], provider)
        print("Using Overture...", flush=True)
        flow = FlowCheck(overture, providers, work / "media")
        cases.extend(await flow.run())
        if len(containers.names) > 1:
            for name in containers.names:
                print(f"Stopping {name} during a sync...", flush=True)

                async def start(name: str = name) -> None:
                    containers.start(name)
                    await first_run.signed_in(direct[name].client)

                cases.extend(
                    await flow.outage(
                        name, lambda name=name: containers.stop(name), start
                    )
                )
        cases.extend(await verify_overture(instance.url, "", direct))
    finally:
        await overture.client.aclose()
        for registry in registries:
            await registry.close()
        for server in direct.values():
            await server.client.aclose()
        instance.stop()
    return cases


def main() -> None:
    """Verify Overture against real media servers."""
    parser = argparse.ArgumentParser(description=verify_doc)
    commands = parser.add_subparsers(required=True)
    containers = commands.add_parser(
        "containers", help="Check this checkout against new servers in containers"
    )
    containers.add_argument(
        "servers",
        nargs="+",
        choices=SERVERS,
        help="The servers, the lead first; with several, each is also stopped in turn",
    )
    containers.set_defaults(run=check_containers)
    address = commands.add_parser(
        "address", help="Check a running Overture and its servers, reading only"
    )
    address.add_argument("url", help="Its address, such as http://localhost:5885")
    address.add_argument("--report", type=Path, help="Write the Markdown report here")
    address.add_argument("--plex", help="Plex's address; PLEX_TOKEN holds its token")
    address.add_argument(
        "--jellyfin", help="Jellyfin's address; JELLYFIN_API_KEY holds its key"
    )
    address.add_argument("--emby", help="Emby's address; EMBY_API_KEY holds its key")
    address.add_argument(
        "--insecure", action="store_true", help="Skip TLS certificate verification"
    )
    address.set_defaults(run=check_addresses)
    args = parser.parse_args()
    sys.exit(asyncio.run(args.run(args)))
