# Security policy

## Reporting a vulnerability

Please report suspected security vulnerabilities privately through GitHub's
**Report a vulnerability** / Security Advisories flow for
[JakePeralta7/Ampy3](https://github.com/JakePeralta7/Ampy3/security/advisories/new).
Do not open a public issue containing exploit details, tokens, credentials,
database dumps or other sensitive data.

Include the affected version or commit, a concise reproduction, impact and any
suggested mitigation. The maintainer will acknowledge the report, investigate
privately and coordinate disclosure after a fix is available.

## Scope and deployment posture

- Ampy3 is a single-owner, self-hosted application. By default
  `require_auth=false`; enable Plex SSO or optional OIDC before exposing an
  instance to an untrusted network, and keep `/metrics` restricted at the
  reverse proxy or network ACL.
- Only bootstrap/deployment values come from the environment; runtime settings
  and secrets are UI-owned and stored encrypted at rest in the PostgreSQL
  `config` table. `SECRET_KEY` environment variables are ignored. Never commit
  `.env`, tokens, keys, database passwords or YouTube Music auth material.
- Container images run as the non-root `appuser`; CI runs dependency audit and
  full-history secret scanning.
- Supported security fixes target the latest released version on `main`.
