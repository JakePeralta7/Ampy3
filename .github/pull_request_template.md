## Summary

<!-- What does this change and why? Link issues/decisions if any. -->

## Checklist

- [ ] Documentation updated in this change (README/AGENTS/docs), or doc updates are not needed because:
- [ ] CHANGELOG.md: entry added under [Unreleased], or no entry needed because:
- [ ] Breaking changes considered: none, or they are described above with migration notes
- [ ] Generated artifacts regenerated and committed with their sources (indexes, generated docs, lockfiles), or no generated artifacts are affected because:
- [ ] Checks are green: this repo's AGENTS.md Commands/Verification checks were run (tests, lint, typecheck as applicable)
- [ ] ADR 0023 tests: any new test names the behaviour/failure mode it protects (`Protects:`), has no snapshot-only/mock-call-only assertions, and any quarantine entry has an owner+expiry (see `docs/development/suite-health.md`)
