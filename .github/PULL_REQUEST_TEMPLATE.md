## Summary

Describe the change and the problem it solves.

## Related issues

List the issues this pull request addresses. Use a closing keyword such as `Closes` followed by the issue number to close an issue on merge.

## How to verify

Describe how a reviewer can confirm that the change works.

## Checklist

- [ ] `make lint` passes
- [ ] `make test` passes
- [ ] `make check-style` passes
- [ ] Tests cover the change
- [ ] Documentation is updated for any user facing or configuration change
- [ ] The agent stays read-only against Kubernetes and does not read Secrets
- [ ] Commit messages follow Conventional Commits
