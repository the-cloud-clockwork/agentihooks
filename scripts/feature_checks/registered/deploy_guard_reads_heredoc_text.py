from hooks.context import kubectl_mutation_guard as guard

NOTES = (
    "cat >> progress.md <<'NOTE'\nHelm template was checked. The later rollback is only a note.\nNOTE\n",
    'cat >> progress.md <<"NOTE"\nhelm upgrade release chart\nNOTE\n',
    "cat >> progress.md <<-'NOTE'\n\thelm install release chart\n\tNOTE\n",
    "cat >> progress.md <<'NOTE'\nhelm rollback release\nNOTE\n",
    "echo Helm template was checked before rollback",
    "printf '%s' 'helm upgrade release chart'",
    "# helm upgrade release chart\nprintf done",
    "helm template chart --notes rollback",
    "helm --namespace sandbox template chart --notes install",
)
FORMS = (
    "{deploy}",
    "bash -c '{deploy}'",
    "ssh build-host {deploy}",
    "docker exec app {deploy}",
    "kubectl exec pod -- {deploy}",
    "bash <<'RUN'\n{deploy}\nRUN\n",
    "ssh build-host <<'RUN'\n{deploy}\nRUN\n",
    "ssh build-host bash -s <<'RUN'\n{deploy}\nRUN\n",
    "cat <<'RUN' | bash\n{deploy}\nRUN\n",
    "cat >> progress.md <<NOTE\n$({deploy})\nNOTE\n",
    "printf ready | {deploy}",
    "printf ready; {deploy}",
    "printf ready && {deploy}",
)


def _holds() -> bool:
    return all(guard.check_kubectl_mutation_command(note) is None for note in NOTES) and all(
        "helm-deploy" in (guard.check_kubectl_mutation_command(form.format(deploy=deploy)) or "")
        for verb in ("upgrade", "install", "rollback")
        for deploy in (f"helm --namespace sandbox --kube-context lab {verb} release chart",)
        for form in FORMS
    )


check = _holds
