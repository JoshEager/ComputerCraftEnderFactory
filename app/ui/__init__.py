"""The Flask admin UI: a read-only window on the ledger, signed in with the API key.

The UI owns no database and no key: it proxies the factory server's GET /api/ endpoints
with the key the person at the browser typed in.
"""
