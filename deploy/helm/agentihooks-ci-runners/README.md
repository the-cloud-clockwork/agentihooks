# CI runner set

One release is one set of throwaway GitHub Actions runners, on GitHub's own runner chart, with what that chart leaves to
you:

- a network rule: jobs reach the cluster DNS and ports 80 and 443 of the public internet, nothing in your network, and
  nothing reaches them;
- a hook that ends a job before its first step when it belongs to a pull request whose code is not in the repository;
- a quota for the namespace.

```bash
helm upgrade --install ci-small oci://ghcr.io/the-cloud-clockwork/charts/ci-runners \
  --version <version> --namespace ci-runners --create-namespace -f values.yaml
```

It needs the runner controller, `gha-runner-scale-set-controller`, in the version named in `Chart.yaml`.
`examples/small.yaml` is a tested values file to start from. The values, several sets in one namespace and the limits of
the hook are in the
[CI runner sets reference](https://the-cloud-clockwork.github.io/agentihooks/docs/reference/ci-runners.html).

GitHub's chart is committed under `charts/` and checked against `deps.sha256` before each publication. To raise it,
change the version in `Chart.yaml`, replace the archive and write the new checksum:

```bash
helm pull oci://ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set --version <version> --destination charts
sha256sum charts/gha-runner-scale-set-<version>.tgz > deps.sha256
```
