def main() -> None:
    # ruleid: feature-hive-rollout-clear-off-cluster
    api = Kubernetes()
    clear(api, "default", "shared", "first")


def main() -> None:
    # ok: feature-hive-rollout-clear-off-cluster
    api = Kubernetes(local=True) if args.action == "clear" and not os.environ.get("KUBERNETES_SERVICE_HOST") else Kubernetes()
    clear(api, "default", "shared", "first")
