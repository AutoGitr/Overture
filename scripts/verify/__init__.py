"""Check what only a real media server can show about Overture.

Run it on a synced Overture; "Checking Overture against real media servers" in
docs/overture/developer/contributing.md says how and what it checks. Overture
is asked through its own API, so every result comes from the code users run,
and each media server is asked directly, so the two are compared.

It changes nothing unless ``--write`` is given: any Overture request that could
change something is refused before it is sent, and a media server is only sent
GET requests.
"""
