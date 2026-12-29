"""The verify command: what it checks, and its report."""

lazy import argparse
lazy import asyncio
lazy import sys
lazy from pathlib import Path

lazy from scripts.verify import __doc__ as verify_doc
lazy from scripts.verify.checks import servers, verify_overture
lazy from scripts.verify.common import api_key
lazy from scripts.verify.report import report
lazy from scripts.verify.writes import WriteCheck, compare_writes


async def run(args: argparse.Namespace) -> int:
    """Verify Overture and the servers the arguments name, returning the exit status."""
    verify = not args.insecure
    key = api_key()
    given = servers(args, verify=verify)
    direct = {server.server: server for server, _, _ in given}
    try:
        cases = await verify_overture(args.url, key, direct, verify=verify)
        if args.write:
            checks: list[WriteCheck] = []
            for server, url, secret in given:
                print(f"Writing to {server.server}...", flush=True)
                check = WriteCheck(server, url, secret, verify=verify)
                cases.extend(await check.run())
                checks.append(check)
            cases.append(compare_writes(checks))
    finally:
        for server in direct.values():
            await server.client.aclose()
    text = report(cases)
    if args.report:
        args.report.write_text(text)
        print(f"Wrote {args.report}")
    else:
        print(text)
    return 1 if any(case.problem for case in cases) else 0


def main() -> None:
    """Verify Overture against the real media servers the arguments name."""
    parser = argparse.ArgumentParser(description=verify_doc)
    parser.add_argument("url", help="Overture's address, such as http://localhost:5885")
    parser.add_argument("--report", type=Path, help="Write the Markdown report here")
    parser.add_argument("--plex", help="Plex's address; PLEX_TOKEN holds its token")
    parser.add_argument(
        "--jellyfin", help="Jellyfin's address; JELLYFIN_API_KEY holds its key"
    )
    parser.add_argument("--emby", help="Emby's address; EMBY_API_KEY holds its key")
    parser.add_argument(
        "--insecure", action="store_true", help="Skip TLS certificate verification"
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help=(
            'Also make, change and delete temporary "zz Overture verify" '
            "collections on each media server given"
        ),
    )
    sys.exit(asyncio.run(run(parser.parse_args())))
