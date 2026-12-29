"""Check what only a real media server can show about Overture.

"Checking against real media servers" in
docs/overture/developer/contributing.md says how to run it and what it checks.

``containers`` starts new servers in containers, uses Overture as people do and
reads the servers back. ``address`` checks a running Overture against the
servers it already has. It only reads: a request that could change something is
refused before it is sent, and a media server is only sent GET requests.
"""
