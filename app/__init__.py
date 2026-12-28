"""ComputerCraft Ender Factory server.

The server owns the ledger: which (channel, password) mailboxes exist, how much of
what item each one holds, and who is allowed to touch them right now. Computers are
dumb executors: they ask, they move items, they report.
"""

__version__ = "0.1.0"
