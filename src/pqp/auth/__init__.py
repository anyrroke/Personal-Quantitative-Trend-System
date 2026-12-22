"""Phase 9 authentication (WP9-3): users, argon2id passwords, opaque access / refresh tokens
(SHA-256 digests stored), refresh rotation with reuse detection, logout revocation, login rate
limiting and an append-only auth audit log. Permissions: research:read / research:run only -
there is no trading permission. Depends only on the standard library, argon2-cffi and bcrypt.
"""
