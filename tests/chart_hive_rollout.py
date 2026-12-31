import importlib.util
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

SPEC = importlib.util.spec_from_file_location(
    "rollout", Path(__file__).resolve().parents[1] / "scripts/hive/rollout.py"
)
assert SPEC is not None and SPEC.loader is not None
ROLLOUT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ROLLOUT)

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm"


def render(*settings: str, chart: Path = CHART) -> list[dict]:
    command = [
        "helm",
        "template",
        "proof",
        str(chart),
        "--namespace",
        "hive",
        "--set",
        "hiveOnly=true",
        "--set",
        "workers.rollout.enabled=true",
        "--set",
        "workers.replicas=1",
        "--set",
        "workers.credentialSecret.name=member",
        "--set",
        "workers.credentialSecret.key=credential",
    ]
    for setting in settings:
        command.extend(["--set", setting])
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def test_every_roll_acquires_before_sync_and_releases_after_serving() -> None:
    objects = render()
    jobs = [item for item in objects if item["kind"] == "Job"]
    assert {item["metadata"]["annotations"]["argocd.argoproj.io/hook"] for item in jobs} == {
        "Sync",
        "PostSync",
        "SyncFail",
    }
    abandon = next(item for item in jobs if item["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "SyncFail")
    assert "abandon" in abandon["spec"]["template"]["spec"]["containers"][0]["command"]
    acquire = next(item for item in jobs if item["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync")
    acquire_command = acquire["spec"]["template"]["spec"]["containers"][0]["command"]
    assert acquire_command[acquire_command.index("--cool-off-seconds") + 1] == "1800"
    release = next(item for item in jobs if item["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PostSync")
    assert "--cool-off-seconds" not in release["spec"]["template"]["spec"]["containers"][0]["command"]
    assert "--cool-off-seconds" not in abandon["spec"]["template"]["spec"]["containers"][0]["command"]
    release_command = release["spec"]["template"]["spec"]["containers"][0]["command"]
    assert release_command[release_command.index("--start-probe-seconds") + 1] == "120"
    assert "--start-probe-seconds" not in acquire_command
    assert "--start-probe-seconds" not in abandon["spec"]["template"]["spec"]["containers"][0]["command"]
    for job in jobs:
        assert job["spec"]["ttlSecondsAfterFinished"] == 3600
        assert job["spec"]["activeDeadlineSeconds"] > ROLLOUT.ACQUIRE_SECONDS > ROLLOUT.LEASE_SECONDS
        pod = job["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is True
        command = pod["containers"][0]["command"]
        assert "scripts.hive.rollout" in command
        assert command[command.index("--namespace") + 1] == "default"
        assert command[command.index("--name") + 1] == "agentihooks-hive-rollout"
        assert command[command.index("--owner") + 1] == "hive/proof"
    worker = next(item for item in objects if item["kind"] == "Deployment")
    pod = worker["spec"]["template"]["spec"]
    assert pod["terminationGracePeriodSeconds"] == 1230
    assert "ready" in pod["containers"][0]["readinessProbe"]["exec"]["command"]
    assert pod["automountServiceAccountToken"] is False
    permissions = [item for item in objects if item["kind"] in ("Role", "RoleBinding", "ServiceAccount")]
    assert permissions
    assert all(int(item["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) < -1 for item in permissions)


def test_no_sync_deletes_the_account_or_the_rights_of_a_running_hook_job() -> None:
    objects = render(
        "workers.hives[0].name=second",
        "workers.hives[0].credentialSecret.name=second",
        "workers.hives[0].credentialSecret.key=credential",
    )
    permissions = [item for item in objects if item["kind"] in ("Role", "RoleBinding", "ServiceAccount")]
    assert sorted(item["kind"] for item in permissions) == [
        "Role",
        "Role",
        "RoleBinding",
        "RoleBinding",
        "ServiceAccount",
    ]
    for item in permissions:
        assert set(item["metadata"]["annotations"]) == {"argocd.argoproj.io/sync-wave"}
    jobs = {
        item["metadata"]["name"].rsplit("-", 1)[1]: item
        for item in objects
        if item["kind"] == "Job" and "-rollout-" in item["metadata"]["name"]
    }
    acquire = jobs["acquire"]["metadata"]["annotations"]
    assert acquire["argocd.argoproj.io/hook"] == "Sync"
    wave = int(acquire["argocd.argoproj.io/sync-wave"])
    assert max(int(item["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]) for item in permissions) < wave < 0
    others = [item for item in objects if item["kind"] != "Job" and item not in permissions]
    waves = [(item["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "0") for item in others]
    assert wave < min(int(value) for value in waves)
    environments = {name: job["spec"]["template"]["spec"]["containers"][0].get("env") for name, job in jobs.items()}
    pod_name = [{"name": "POD_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}}]
    wait = [{"name": "SERVING_WAIT_SECONDS", "value": "2100"}]
    assert environments == {"acquire": pod_name, "release": pod_name + wait, "abandon": None}


def test_hives_in_one_release_have_distinct_sync_waves():
    objects = render(
        "workers.hives[0].name=second",
        "workers.hives[0].credentialSecret.name=second",
        "workers.hives[0].credentialSecret.key=credential",
    )
    workers = [item for item in objects if item["kind"] == "Deployment"]
    assert len(workers) == 2
    waves = [item["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] for item in workers]
    assert len(set(waves)) == 2
    release = next(
        item
        for item in objects
        if item["kind"] == "Job" and item["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PostSync"
    )
    command = release["spec"]["template"]["spec"]["containers"][0]["command"]
    assert set(command[command.index("--deployment") + 1].split(",")) == {item["metadata"]["name"] for item in workers}


def test_disabled_rollouts_do_not_require_a_new_worker_image():
    objects = render("workers.rollout.enabled=false")
    assert not [item for item in objects if item["kind"] == "Job"]
    worker = next(item for item in objects if item["kind"] == "Deployment")
    container = worker["spec"]["template"]["spec"]["containers"][0]
    assert "readinessProbe" not in container
    assert worker["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] == 3630
    assert "--wait 3600" in container["lifecycle"]["preStop"]["exec"]["command"][-1]
    assert not any(item["name"] == "HIVE_READY_FILE" for item in container["env"])
    assert yaml.safe_load((CHART / "values.yaml").read_text())["workers"]["rollout"]["enabled"] is False


def test_storage_preparation_is_not_suppressed_by_native_rollout_hooks():
    objects = render("workers.node=node-one", "hiveStorage.default.homes=/homes")
    preparation = next(
        item for item in objects if item["kind"] == "Job" and item["metadata"]["name"].endswith("-storage")
    )
    annotations = preparation["metadata"]["annotations"]
    assert annotations["argocd.argoproj.io/hook"] == "PreSync"
    assert int(annotations["argocd.argoproj.io/sync-wave"]) < -1
    assert annotations["argocd.argoproj.io/hook-delete-policy"] == "BeforeHookCreation,HookSucceeded"


def test_a_drain_that_consumes_the_rollout_budget_is_refused() -> None:
    assert ROLLOUT.LEASE_SECONDS > 1500 + 600
    try:
        render("workers.rollout.drainSeconds=1800")
    except subprocess.CalledProcessError as error:
        assert "workers.rollout.drainSeconds must be between 0 and 1500" in error.stderr
    else:
        raise AssertionError("an hour long drain must not render")


def test_a_start_probe_outside_its_range_is_refused() -> None:
    for seconds in ("1201", "-1"):
        try:
            render(f"workers.rollout.startProbeSeconds={seconds}")
        except subprocess.CalledProcessError as error:
            assert "workers.rollout.startProbeSeconds must be between 0 and 1200" in error.stderr
        else:
            raise AssertionError(f"a {seconds} second start probe must not render")
    release = next(
        item
        for item in render("workers.rollout.startProbeSeconds=1200")
        if item["kind"] == "Job" and item["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PostSync"
    )
    command = release["spec"]["template"]["spec"]["containers"][0]["command"]
    assert command[command.index("--start-probe-seconds") + 1] == "1200"
    assert release["spec"]["activeDeadlineSeconds"] > 4 * 1200


def test_the_release_stamp_annotates_only_leased_hive_pods():
    image = "ghcr.io/the-cloud-clockwork/agentihooks-hive-worker:2.17.471"
    unstamped = next(item for item in render() if item["kind"] == "Deployment")
    assert "agentihooks.io/release" not in unstamped["spec"]["template"]["metadata"]["annotations"]
    stamped = next(item for item in render(f"workers.rollout.release={image}") if item["kind"] == "Deployment")
    assert stamped["spec"]["template"]["metadata"]["annotations"]["agentihooks.io/release"] == image
    unleased = next(
        item
        for item in render(f"workers.rollout.release={image}", "workers.rollout.enabled=false")
        if item["kind"] == "Deployment"
    )
    assert "agentihooks.io/release" not in unleased["spec"]["template"]["metadata"]["annotations"]


def test_a_release_tag_worker_is_not_rolled_by_a_release_image_digest():
    for tag in ("release", "dev", "2.17.486", "v2.17.486"):
        worker = next(item for item in render(f"workers.image.tag={tag}") if item["kind"] == "Deployment")
        assert "agentihooks.io/release" not in worker["spec"]["template"]["metadata"]["annotations"]


def render_released(app_version: str, *settings: str) -> list[dict]:
    """Render a copy of the chart whose appVersion is the one the chart release package stamps."""
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / CHART.name
        shutil.copytree(CHART, copy, copy_function=shutil.copyfile)
        meta = yaml.safe_load((copy / "Chart.yaml").read_text())
        meta["appVersion"] = app_version
        (copy / "Chart.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
        return render(*settings, chart=copy)


def hook_images(objects: list[dict]) -> set[str]:
    """Name the image every rollout hook Job runs."""
    return {
        item["spec"]["template"]["spec"]["containers"][0]["image"]
        for item in objects
        if item["kind"] == "Job" and item["metadata"]["name"].endswith(("-acquire", "-release"))
    }


def test_a_released_chart_runs_its_hooks_on_the_hive_worker_of_its_own_version() -> None:
    repository = "ghcr.io/the-cloud-clockwork/agentihooks-hive-worker"
    for tag in ("release", "dev", "2.17.400"):
        objects = render_released("2.17.467", f"workers.image.tag={tag}")
        assert hook_images(objects) == {f"{repository}:2.17.467"}
        worker = next(item for item in objects if item["kind"] == "Deployment")
        assert worker["spec"]["template"]["spec"]["containers"][0]["image"] == f"{repository}:{tag}"
    assert hook_images(render_released("dev", "workers.image.tag=release")) == {f"{repository}:release"}
    assert hook_images(render("workers.image.tag=release")) == {f"{repository}:release"}


def test_a_chart_whose_app_version_is_neither_a_release_nor_dev_is_refused() -> None:
    try:
        render_released("v2.17.467")
    except subprocess.CalledProcessError as error:
        assert "appVersion must be a release version" in error.stderr
    else:
        raise AssertionError("a malformed appVersion must not fall back to the floating worker tag")


def test_a_dev_hive_chart_runs_its_own_image_over_the_release_tag_and_a_release_chart_refuses_it() -> None:
    digest = "dev@sha256:" + "a" * 64
    image = f"ghcr.io/the-cloud-clockwork/agentihooks-hive-worker:{digest}"
    settings = ("workers.image.tag=release", f"workers.devImage={digest}")
    objects = render(*settings)
    worker = next(item for item in objects if item["kind"] == "Deployment")
    assert worker["spec"]["template"]["spec"]["containers"][0]["image"] == image
    assert hook_images(objects) == {image}
    assert release_stamps(objects) == [None]
    try:
        render_released("2.17.467", *settings)
    except subprocess.CalledProcessError as error:
        assert "workers.devImage belongs to a dev hive chart" in error.stderr
    else:
        raise AssertionError("a release chart must not run a dev hive image")


def release_stamps(objects: list[dict]) -> list[str | None]:
    """Name the release stamp on every worker hive pod template."""
    return [
        item["spec"]["template"]["metadata"]["annotations"].get("agentihooks.io/release")
        for item in objects
        if item["kind"] == "Deployment"
    ]


def test_each_released_chart_restamps_a_leased_release_tag_hive_with_its_own_version() -> None:
    second = (
        "workers.hives[0].name=second",
        "workers.hives[0].credentialSecret.name=second",
        "workers.hives[0].credentialSecret.key=credential",
    )
    assert release_stamps(render_released("2.17.467", "workers.image.tag=release")) == ["2.17.467"]
    assert release_stamps(render_released("2.17.468", "workers.image.tag=release", *second)) == ["2.17.468"] * 2
    explicit = render_released("2.17.467", "workers.image.tag=release", "workers.rollout.release=by-hand")
    assert release_stamps(explicit) == ["by-hand"]
    for settings in (
        ("workers.image.tag=2.17.400",),
        ("workers.image.tag=dev",),
        ("workers.image.tag=release", "workers.rollout.enabled=false"),
    ):
        assert release_stamps(render_released("2.17.467", *settings)) == [None]
    assert release_stamps(render_released("dev", "workers.image.tag=release")) == [None]


def test_the_acquire_hook_names_its_release_and_pod_so_it_can_keep_a_current_worker() -> None:
    def hooks(objects: list[dict]) -> dict[str, dict]:
        return {
            item["metadata"]["name"].rsplit("-", 1)[-1]: item["spec"]["template"]["spec"]["containers"][0]
            for item in objects
            if item["kind"] == "Job"
        }

    released = hooks(render_released("2.17.467", "workers.image.tag=release"))
    command = released["acquire"]["command"]
    assert command[command.index("--release") + 1] == "2.17.467"
    assert {"name": "POD_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}} in released["acquire"]["env"]
    assert all("--release" not in released[action]["command"] for action in ("release", "abandon"))
    assert all("--release" not in container["command"] for container in hooks(render()).values())
    same = hooks(render_released("2.17.467", "workers.image.tag=release", "workers.rollout.release=2.17.467"))
    assert "--release" in same["acquire"]["command"]
    override = hooks(render_released("2.17.467", "workers.image.tag=release", "workers.rollout.release=by-hand"))
    assert "--release" not in override["acquire"]["command"]
    objects = render()
    role = next(
        item
        for item in objects
        if item["kind"] == "Role" and any("events" in rule["resources"] for rule in item["rules"])
    )
    granted = {(resource, tuple(rule["verbs"])) for rule in role["rules"] for resource in rule["resources"]}
    assert granted == {
        ("deployments", ("get", "update")),
        ("replicasets", ("get", "list", "update")),
        ("pods", ("get", "list")),
        ("events", ("create",)),
    }
    deployments = next(rule for rule in role["rules"] if "deployments" in rule["resources"])
    assert deployments["resourceNames"] == [
        item["metadata"]["name"] for item in objects if item["kind"] == "Deployment"
    ]


def test_worker_sandbox_profiles_preserve_shared_security() -> None:
    objects = render(
        "hiveOnly=false",
        "workers.sandboxProfiles.seccomp=ci-lab-worker.json",
        "workers.sandboxProfiles.apparmor=ci-lab-worker",
    )
    hives = 0
    for item in objects:
        if item["kind"] != "Deployment":
            continue
        pod = item["spec"]["template"]["spec"]
        security = pod["securityContext"]
        if item["metadata"]["labels"].get("app.kubernetes.io/component") == "worker-hive":
            hives += 1
            assert security["seccompProfile"] == {"type": "Localhost", "localhostProfile": "ci-lab-worker.json"}
            assert security["appArmorProfile"] == {"type": "Localhost", "localhostProfile": "ci-lab-worker"}
            assert security["runAsUser"] == 10001
            assert security["runAsNonRoot"] is True
            assert pod["automountServiceAccountToken"] is False
            assert pod["containers"][0]["securityContext"]["capabilities"]["drop"] == ["ALL"]
            assert pod["containers"][0]["securityContext"]["allowPrivilegeEscalation"] is False
        else:
            assert security["seccompProfile"] == {"type": "RuntimeDefault"}
            assert "appArmorProfile" not in security
    assert hives == 1


def test_default_worker_sandbox_security_is_unchanged() -> None:
    for item in render():
        if item["kind"] == "Deployment":
            security = item["spec"]["template"]["spec"]["securityContext"]
            assert security["seccompProfile"] == {"type": "RuntimeDefault"}
            assert "appArmorProfile" not in security


def test_worker_sandbox_profiles_require_a_pair() -> None:
    for name in ("seccomp", "apparmor"):
        try:
            render(f"workers.sandboxProfiles.{name}=profile")
        except subprocess.CalledProcessError as error:
            assert "is required with" in error.stderr
        else:
            raise AssertionError("a native worker sandbox requires both profiles")


def test_a_sync_window_shorter_than_the_rollout_without_overrun_is_refused() -> None:
    try:
        render("workers.rollout.syncWindow.schedule=0 */3 * * *", "workers.rollout.syncWindow.duration=10m")
    except subprocess.CalledProcessError as error:
        assert (
            "workers.rollout.syncWindow.duration 10m is shorter than the 2220 second rollout "
            "(drainSeconds plus the 600 second progress deadline plus the 120 second start probe plus 300) "
            "plus the 1800 second cool off; "
            "set syncWindow.overrun or a longer window"
        ) in error.stderr
    else:
        raise AssertionError("a ten minute window without overrun must not render")
    try:
        render("workers.rollout.syncWindow.schedule=0 */3 * * *", "workers.rollout.syncWindow.duration=1h6m59s")
    except subprocess.CalledProcessError as error:
        assert "duration 1h6m59s is shorter than the 2220 second rollout" in error.stderr
        assert "plus the 1800 second cool off" in error.stderr
    else:
        raise AssertionError("a window with room for the rollout but not its cool off must not render")
    try:
        render("workers.rollout.syncWindow.schedule=0 */3 * * *", "workers.rollout.syncWindow.duration=ten")
    except subprocess.CalledProcessError as error:
        assert "workers.rollout.syncWindow.duration must be a duration such as 1h or 45m" in error.stderr
    else:
        raise AssertionError("an unreadable window duration must not render")
    try:
        render("workers.rollout.syncWindow.schedule=0 */3 * * *")
    except subprocess.CalledProcessError as error:
        assert "workers.rollout.syncWindow.duration must be a duration such as 1h or 45m" in error.stderr
    else:
        raise AssertionError("a window with no duration must not render")


def test_the_acquire_hook_carries_a_fitting_sync_window_and_overrun_carries_none() -> None:
    def hooks(*settings: str) -> dict[str, list[str]]:
        return {
            item["metadata"]["name"].rsplit("-", 1)[-1]: item["spec"]["template"]["spec"]["containers"][0]["command"]
            for item in render(*settings)
            if item["kind"] == "Job"
        }

    window = ("workers.rollout.syncWindow.schedule=0 */3 * * *", "workers.rollout.syncWindow.duration=1h7m")
    fitting = hooks(*window, "workers.rollout.syncWindow.timeZone=Europe/Madrid")
    acquire = fitting["acquire"]
    assert acquire[acquire.index("--sync-window-schedule") :] == [
        "--sync-window-schedule",
        "0 */3 * * *",
        "--sync-window-seconds",
        "4020",
        "--sync-window-time-zone",
        "Europe/Madrid",
        "--rollout-seconds",
        "2220",
    ]
    assert all("--sync-window-schedule" not in fitting[action] for action in ("release", "abandon"))
    shorter = hooks(*window, "workers.rollout.drainSeconds=600")["acquire"]
    assert shorter[shorter.index("--rollout-seconds") + 1] == "1620"
    assert shorter[shorter.index("--sync-window-time-zone") + 1] == "UTC"
    overrun = hooks(
        "workers.rollout.syncWindow.schedule=0 */3 * * *",
        "workers.rollout.syncWindow.duration=10m",
        "workers.rollout.syncWindow.overrun=true",
    )
    assert all("--sync-window-schedule" not in command for command in overrun.values())
    assert all("--sync-window-schedule" not in command for command in hooks().values())


def test_a_closed_window_fails_the_acquire_job_on_its_first_pod_and_other_failures_still_retry() -> None:
    jobs = {
        item["metadata"]["name"].rsplit("-", 1)[-1]: item["spec"]
        for item in render(
            "workers.rollout.syncWindow.schedule=0 */3 * * *", "workers.rollout.syncWindow.duration=2h10m"
        )
        if item["kind"] == "Job"
    }
    for action, code in {"acquire": ROLLOUT.WINDOW_CLOSED_EXIT, "release": ROLLOUT.NEVER_SERVED_EXIT}.items():
        assert jobs[action]["podFailurePolicy"] == {
            "rules": [
                {
                    "action": "FailJob",
                    "onExitCodes": {
                        "containerName": jobs[action]["template"]["spec"]["containers"][0]["name"],
                        "operator": "In",
                        "values": [code],
                    },
                }
            ]
        }
        assert code not in (0, 1, 2)
    assert {name: job["backoffLimit"] for name, job in jobs.items()} == {"acquire": 3, "release": 3, "abandon": 3}
    assert {job["template"]["spec"]["restartPolicy"] for job in jobs.values()} == {"Never"}
    assert "podFailurePolicy" not in jobs["abandon"]


def test_every_hive_hook_job_replaces_its_last_run_by_name() -> None:
    jobs = [
        item["metadata"]
        for item in render("workers.node=node-one", "hiveStorage.default.homes=/homes")
        if item["kind"] == "Job"
    ]
    assert len(jobs) == 4
    for metadata in jobs:
        assert metadata["name"]
        assert "generateName" not in metadata
        assert metadata["annotations"]["argocd.argoproj.io/hook-delete-policy"] == "BeforeHookCreation,HookSucceeded"


PLACEMENT = {
    "nodeSelector": {"anton.io/workload": "swarm"},
    "affinity": {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [
                    {"matchExpressions": [{"key": "anton.io/workload", "operator": "In", "values": ["swarm"]}]}
                ]
            }
        },
        "podAntiAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": [
                {
                    "labelSelector": {"matchLabels": {"app.kubernetes.io/component": "worker-hive"}},
                    "topologyKey": "kubernetes.io/hostname",
                }
            ]
        },
    },
    "tolerations": [{"key": "anton.io/workload", "operator": "Equal", "value": "swarm", "effect": "NoSchedule"}],
}


def placed_render(*settings: str) -> list[dict]:
    placement = [
        arg for key, value in PLACEMENT.items() for arg in ("--set-json", f"workers.{key}={json.dumps(value)}")
    ]
    command = ["helm", "template", "proof", str(CHART), "--namespace", "hive", *placement]
    for setting in ("workers.rollout.enabled=true", "workers.credentialSecret.name=member", *settings):
        command.extend(["--set", setting])
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def node_placement(item: dict) -> dict:
    pod = item["spec"]["template"]["spec"]
    return {key: pod.get(key) for key in ("nodeSelector", "affinity", "tolerations")}


def test_every_hive_job_lands_on_its_hive_worker_node() -> None:
    hive = ("workers.replicas=1", "workers.node=worker-001", "workers.credentialSecret.key=credential")
    listed = (
        "workers.replicas=0",
        "workers.hives[0].name=first",
        "workers.hives[0].node=worker-001",
        "workers.hives[0].credentialSecret.name=first",
        "workers.hives[0].credentialSecret.key=credential",
    )
    paths = {
        "hive only": (("hiveOnly=true", *hive), "storage"),
        "full install": (("hiveOnly=false", *hive), "storage"),
        "listed hive": (("hiveOnly=true", "workers.credentialSecret.key=credential", *listed), "storage-first"),
    }
    selector = {**PLACEMENT["nodeSelector"], "kubernetes.io/hostname": "worker-001"}
    for path, (settings, storage) in paths.items():
        objects = placed_render("hiveStorage.default.homes=/homes", *settings)
        worker = next(item for item in objects if "-worker-hive" in item["metadata"]["name"])
        assert node_placement(worker) == {**PLACEMENT, "nodeSelector": selector}, path
        jobs = {
            item["metadata"]["name"].removeprefix("proof-agentihooks-swarm-"): item
            for item in objects
            if item["kind"] == "Job"
        }
        assert set(jobs) == {"rollout-acquire", "rollout-release", "rollout-abandon", storage}, path
        expected = {**node_placement(worker), "affinity": {"nodeAffinity": PLACEMENT["affinity"]["nodeAffinity"]}}
        for name, job in jobs.items():
            assert node_placement(job) == expected, (path, name)
            assert "priorityClassName" not in job["spec"]["template"]["spec"], (path, name)
    for job in (item for item in render() if item["kind"] == "Job"):
        assert node_placement(job) == {"nodeSelector": None, "affinity": None, "tolerations": None}


NODE = ("workers.node=node-one", "hiveStorage.default.homes=/homes", "hiveStorage.default.tmp=/tmps")
WINDOW = ("workers.rollout.syncWindow.schedule=0 */3 * * *", "workers.rollout.syncWindow.duration=2h")


def refused(reason: str, *settings: str) -> None:
    try:
        render(*settings)
    except subprocess.CalledProcessError as error:
        assert reason in error.stderr, error.stderr
    else:
        raise AssertionError(f"{settings} must not render")


def one(objects: list[dict], kind: str, name: str = "-worker-hive") -> dict:
    [found] = [item for item in objects if item["kind"] == kind and item["metadata"]["name"].endswith(name)]
    return found


def commands(objects: list[dict]) -> dict[str, list[str]]:
    return {
        action: one(objects, "Job", f"-{action}")["spec"]["template"]["spec"]["containers"][0]["command"]
        for action in ("acquire", "release", "abandon")
    }


def test_a_hive_that_names_one_member_renders_todays_deployment_and_hooks() -> None:
    objects = render(*NODE, *WINDOW)
    assert render(*NODE, *WINDOW, "workers.members=1") == objects
    assert [item["kind"] for item in objects if item["metadata"]["name"].endswith("-worker-hive")] == ["Deployment"]
    worker = one(objects, "Deployment")["spec"]["template"]["spec"]["containers"][0]
    assert "HIVE_MEMBERS" not in [item["name"] for item in worker["env"]]
    assert all("subPathExpr" not in mount for mount in worker["volumeMounts"])
    hooks = commands(objects)
    assert "--lease-seconds" not in hooks["acquire"]
    assert hooks["acquire"][hooks["acquire"].index("--rollout-seconds") + 1] == "2220"
    assert {
        item["spec"]["activeDeadlineSeconds"]
        for item in objects
        if item["kind"] == "Job" and "-rollout-" in item["metadata"]["name"]
    } == {5500}


def test_two_members_hold_the_lease_and_the_hooks_long_enough_for_both_pods() -> None:
    objects = render(*NODE, *WINDOW, "workers.members=2")
    hooks = commands(objects)
    lease = int(hooks["acquire"][hooks["acquire"].index("--lease-seconds") + 1])
    grace = one(objects, "StatefulSet")["spec"]["template"]["spec"]["terminationGracePeriodSeconds"]
    assert lease == 5400 > 2 * (grace + 600) + 120
    wait = lease + ROLLOUT.ACQUIRE_SECONDS - ROLLOUT.LEASE_SECONDS
    for action in hooks:
        assert one(objects, "Job", f"-{action}")["spec"]["activeDeadlineSeconds"] == 7300 > wait == 7200
        workers = hooks[action][hooks[action].index("--deployment") + 1]
        assert workers == "statefulsets/proof-agentihooks-swarm-worker-hive"
    assert "--lease-seconds" not in hooks["release"] + hooks["abandon"]
    assert hooks["acquire"][hooks["acquire"].index("--rollout-seconds") + 1] == "4440"
    refused(
        "duration 1h43m is shorter than the 4440 second rollout",
        *NODE,
        WINDOW[0],
        "workers.rollout.syncWindow.duration=1h43m",
        "workers.members=2",
    )
    refused(
        "a rollout of 2 pods takes up to 5410 seconds, longer than its 5400 second lease",
        *NODE,
        "workers.members=2",
        "workers.rollout.startProbeSeconds=605",
    )


def test_the_release_hook_waits_out_the_drain_of_every_pod_within_its_own_deadline() -> None:
    def waited(*settings: str) -> int:
        objects = render(*NODE, *settings)
        container = one(objects, "Job", "-release")["spec"]["template"]["spec"]["containers"][0]
        release = container["command"]
        wait = int(next(item["value"] for item in container["env"] if item["name"] == "SERVING_WAIT_SECONDS"))
        probe = int(release[release.index("--start-probe-seconds") + 1])
        workers = [item for item in objects if item["metadata"]["name"].endswith("-worker-hive")]
        grace = max(
            item["spec"]["template"]["spec"]["terminationGracePeriodSeconds"]
            for item in workers
            if item["kind"] in ("Deployment", "StatefulSet")
        )
        assert wait >= grace + 600
        assert one(objects, "Job", "-release")["spec"]["activeDeadlineSeconds"] > wait + probe
        acquire = one(objects, "Job", "-acquire")["spec"]["template"]["spec"]["containers"][0]["command"]
        held = acquire[acquire.index("--lease-seconds") + 1] if "--lease-seconds" in acquire else ROLLOUT.LEASE_SECONDS
        assert wait + probe <= int(held)
        return wait

    assert waited() == 2100
    assert waited("workers.rollout.drainSeconds=1500", "workers.rollout.startProbeSeconds=1200") == 2400
    assert waited("workers.members=2") == 4200


def test_the_rollout_hooks_may_read_only_the_workers_the_release_renders() -> None:
    def rules(*settings: str) -> list[tuple[str, list[str] | None, list[str]]]:
        role = next(
            item
            for item in render(*NODE, *settings)
            if item["kind"] == "Role" and any("events" in rule["resources"] for rule in item["rules"])
        )
        return [(rule["resources"][0], rule.get("resourceNames"), rule["verbs"]) for rule in role["rules"]]

    name = ["proof-agentihooks-swarm-worker-hive"]
    deployment = [("deployments", name, ["get", "update"]), ("replicasets", None, ["get", "list", "update"])]
    members = [("statefulsets", name, ["get"])]
    rest = [("pods", None, ["get", "list"]), ("events", None, ["create"])]
    assert rules() == deployment + rest
    assert rules("workers.members=2") == members + rest
    assert (
        rules("workers.members=2", "workers.firstMember=1", "workers.keepDeployment=true")
        == deployment + members + rest
    )


def test_the_move_to_two_members_keeps_the_deployment_untouched_until_pod_one_serves() -> None:
    before = render(*NODE)
    beside = render(*NODE, "workers.members=2", "workers.firstMember=1", "workers.keepDeployment=true")
    assert one(beside, "Deployment") == one(before, "Deployment")
    alone = render(*NODE, "workers.members=2", "workers.firstMember=1")
    both = render(*NODE, "workers.members=2")
    assert not [item for item in alone + both if item["kind"] == "Deployment"]
    spec = {name: one(objects, "StatefulSet")["spec"] for name, objects in (("beside", beside), ("alone", alone))}
    assert spec["beside"] == spec["alone"]
    assert (spec["alone"]["replicas"], spec["alone"]["ordinals"]) == (1, {"start": 1})
    after = one(both, "StatefulSet")["spec"]
    assert (after["replicas"], after["ordinals"]) == (2, {"start": 0})
    assert after["template"] == spec["alone"]["template"]
    assert commands(beside)["release"][commands(beside)["release"].index("--deployment") + 1] == (
        "proof-agentihooks-swarm-worker-hive,statefulsets/proof-agentihooks-swarm-worker-hive"
    )
    refused("workers.keepDeployment needs workers.firstMember 1", "workers.members=2", "workers.keepDeployment=true")
    refused("workers.firstMember must be 0 or 1", "workers.members=2", "workers.firstMember=2")
    for members in ("0", "3"):
        refused("workers.members must be 1 or 2", f"workers.members={members}")


def test_the_hooks_watch_exactly_the_workers_a_release_of_mixed_hives_renders() -> None:
    entry = (
        "workers.hives[0].name=second",
        "workers.hives[0].credentialSecret.name=second",
        "workers.hives[0].credentialSecret.key=credential",
    )
    moving = ("workers.members=2", "workers.firstMember=1", "workers.keepDeployment=true")
    for settings, kinds in (
        (("workers.hives[0].members=2",), ["Deployment", "StatefulSet"]),
        ((*moving, "workers.hives[0].members=1"), ["Deployment", "StatefulSet", "Deployment"]),
        ((*moving, "workers.hives[0].keepDeployment=false"), ["Deployment", "StatefulSet", "StatefulSet"]),
    ):
        objects = render(*NODE, *entry, *settings)
        workers = [
            (item["kind"], item["metadata"]["name"])
            for item in objects
            if item["kind"] in ("Deployment", "StatefulSet") and "-worker-hive" in item["metadata"]["name"]
        ]
        assert sorted(kind for kind, _ in workers) == sorted(kinds)
        named = {name if kind == "Deployment" else f"statefulsets/{name}" for kind, name in workers}
        for command in commands(objects).values():
            assert set(command[command.index("--deployment") + 1].split(",")) == named


def test_only_hive_pods_take_the_fixed_host_entries() -> None:
    def entry(key: str, address: str) -> tuple[str, str]:
        return f"{key}.hostAliases[0].ip={address}", f"{key}.hostAliases[0].hostnames[0]=messages.example.test"

    def expected(address: str) -> list[dict]:
        return [{"ip": address, "hostnames": ["messages.example.test"]}]

    hives = tuple(
        f"workers.hives[{index}].{setting}"
        for index, name in enumerate(("inherits", "own"))
        for setting in (f"name={name}", f"credentialSecret.name={name}", "credentialSecret.key=credential")
    )
    for members in ("1", "2"):
        settings = (*NODE, *hives, f"workers.members={members}")
        plain = render(*settings)
        assert "hostAliases" not in json.dumps(plain)
        objects = render(*settings, *entry("workers", "192.0.2.7"), *entry("workers.hives[1]", "192.0.2.8"))
        taken = {
            item["metadata"]["name"].removeprefix("proof-agentihooks-swarm-"): item["spec"]["template"]["spec"].pop(
                "hostAliases"
            )
            for item in objects
            if item["kind"] in ("Deployment", "StatefulSet") and "-worker-hive" in item["metadata"]["name"]
        }
        assert taken == {
            "worker-hive": expected("192.0.2.7"),
            "worker-hive-inherits": expected("192.0.2.7"),
            "worker-hive-own": expected("192.0.2.8"),
        }
        assert objects == plain


def test_only_hive_pods_ask_dotted_names_whole_first() -> None:
    hives = tuple(
        f"workers.hives[{index}].{setting}"
        for index, name in enumerate(("inherits", "other"))
        for setting in (f"name={name}", f"credentialSecret.name={name}", "credentialSecret.key=credential")
    )
    for members in ("1", "2"):
        objects = render(*NODE, *hives, f"workers.members={members}")
        taken = {}
        for item in objects:
            if item["kind"] not in ("Deployment", "StatefulSet", "Job"):
                continue
            pod = item["spec"]["template"]["spec"]
            name = item["metadata"]["name"]
            if item["kind"] in ("Deployment", "StatefulSet") and "-worker-hive" in name:
                taken[name.removeprefix("proof-agentihooks-swarm-")] = pod["dnsConfig"]
                assert pod.get("dnsPolicy", "ClusterFirst") == "ClusterFirst"
            else:
                assert "dnsConfig" not in pod
        assert taken == {
            name: {"options": [{"name": "ndots", "value": "1"}]}
            for name in ("worker-hive", "worker-hive-inherits", "worker-hive-other")
        }


if __name__ == "__main__":
    test_every_roll_acquires_before_sync_and_releases_after_serving()
    test_hives_in_one_release_have_distinct_sync_waves()
    test_a_drain_that_consumes_the_rollout_budget_is_refused()
    test_a_start_probe_outside_its_range_is_refused()
    test_disabled_rollouts_do_not_require_a_new_worker_image()
    test_storage_preparation_is_not_suppressed_by_native_rollout_hooks()
    test_the_release_stamp_annotates_only_leased_hive_pods()
    test_a_release_tag_worker_is_not_rolled_by_a_release_image_digest()
    test_a_released_chart_runs_its_hooks_on_the_hive_worker_of_its_own_version()
    test_a_chart_whose_app_version_is_neither_a_release_nor_dev_is_refused()
    test_a_dev_hive_chart_runs_its_own_image_over_the_release_tag_and_a_release_chart_refuses_it()
    test_each_released_chart_restamps_a_leased_release_tag_hive_with_its_own_version()
    test_the_acquire_hook_names_its_release_and_pod_so_it_can_keep_a_current_worker()
    test_worker_sandbox_profiles_preserve_shared_security()
    test_default_worker_sandbox_security_is_unchanged()
    test_worker_sandbox_profiles_require_a_pair()
    test_a_sync_window_shorter_than_the_rollout_without_overrun_is_refused()
    test_the_acquire_hook_carries_a_fitting_sync_window_and_overrun_carries_none()
    test_a_closed_window_fails_the_acquire_job_on_its_first_pod_and_other_failures_still_retry()
    test_every_hive_hook_job_replaces_its_last_run_by_name()
    test_no_sync_deletes_the_account_or_the_rights_of_a_running_hook_job()
    test_every_hive_job_lands_on_its_hive_worker_node()
    test_a_hive_that_names_one_member_renders_todays_deployment_and_hooks()
    test_two_members_hold_the_lease_and_the_hooks_long_enough_for_both_pods()
    test_the_release_hook_waits_out_the_drain_of_every_pod_within_its_own_deadline()
    test_the_rollout_hooks_may_read_only_the_workers_the_release_renders()
    test_the_move_to_two_members_keeps_the_deployment_untouched_until_pod_one_serves()
    test_the_hooks_watch_exactly_the_workers_a_release_of_mixed_hives_renders()
    test_only_hive_pods_take_the_fixed_host_entries()
    test_only_hive_pods_ask_dotted_names_whole_first()
    print("Shared rollout hooks, sequential hive waves, readiness and bounded drain: passed")
