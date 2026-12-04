"""Vara MCP Server package."""
# Product version of record is server.json (the MCP registry manifest,
# reported by the live server at initialize). Keep this constant in sync
# with it — audit 2026-12-04, finding V2-08, found 1.0.0 here while the
# live server and manifest reported 1.30.0. The vendored core
# (vendor/vara/vara.py VERSION) is a separate scope and keeps its own.
__version__ = "1.30.0"
