# CI box settings

Keeps the throwaway files of CI jobs in memory while memory is free, so a CI machine writes less to its drive, and lets
the machine drop its CI state by itself after a power cut. One pod per listed machine applies the settings and checks
them again every ten minutes.

It changes the machine itself: kernel values, the mount options of `/`, a containerd setting and two systemd units. It
needs k3s with containerd 2, systemd, Debian or Ubuntu, and `/` on ext4. List only machines that run nothing but CI,
because a power cut can lose an hour of unsaved files.

```bash
helm upgrade --install ci-box-settings oci://ghcr.io/the-cloud-clockwork/charts/ci-box-settings \
  --version <version> --namespace kube-system -f values.yaml
```

Every machine is listed as `enabled: false` first and turned on in a change of its own, while it is empty.
`examples/ci-pool.yaml` is a tested values file to start from. The settings, the steps for one machine and how to put
one back are in the
[CI box settings reference](https://the-cloud-clockwork.github.io/agentihooks/docs/reference/ci-box-settings.html).

A change of any file under `files/` restarts the pods on every listed machine, and a change of
`files/50-volatile.toml` restarts the k3s agent there.
