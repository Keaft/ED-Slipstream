"""Importing this package registers every feature's journal handlers.

To add a feature: create a module here, decorate functions with @on("EventName"),
and add it to the import list below.
"""
from . import carrier, colony, commander, ledger, missions, ships, survey  # noqa: F401
