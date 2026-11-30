# Releasing

A release publishes the container image, the Helm chart, and a GitHub Release. The [release workflow](../.github/workflows/release.yml) runs when a tag of the form `vMAJOR.MINOR.PATCH` is pushed, for example `v0.2.0`.

## Prepare the release

The tag must match three versions in the repository, or the workflow stops before it publishes anything:

- `version` in [pyproject.toml](../pyproject.toml)
- `version` and `appVersion` in [Chart.yaml](../deploy/helm/kube-triage-agent/Chart.yaml)

Set all three to the new version, run `uv lock` to update the version in `uv.lock`, and merge the change into `main`. Check that a tag matches the versions with:

```sh
sh scripts/check_release.sh v0.2.0
```

## Publish the release

Tag the commit on `main` and push the tag:

```sh
git switch main
git pull
git tag v0.2.0
git push origin v0.2.0
```

The workflow then runs these jobs in order:

1. The checks of the CI workflow, and the version check above.
2. Builds the image for `linux/amd64` and `linux/arm64` with provenance and SBOM attestations, and pushes it to `ghcr.io/danlix2000/kube-triage-agent` with the tags `0.2.0`, `0.2`, and `latest`.
3. Packages the chart and pushes it to `oci://ghcr.io/danlix2000/charts/kube-triage-agent` with the version `0.2.0`.
4. Creates the GitHub Release `v0.2.0` with notes generated from the merged pull requests, and attaches the chart archive.

## Package visibility

The GitHub Container Registry creates the `kube-triage-agent` and `charts/kube-triage-agent` packages on the first release, and a new package is private. Make both packages public in their package settings on GitHub, so that clusters can pull the image and users can install the chart without credentials.
