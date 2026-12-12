def read_once(api, namespace, pod_name):
    # ruleid: feature-hive-rollout-hook-own-image-waits
    return image_id(api.request("GET", core_path(namespace, "pods", pod_name)) or {}, "rollout")


def keep(api, namespace, pod):
    # ruleid: feature-hive-rollout-hook-own-image-waits
    image = image_id(pod, "rollout")
    return image


def own_image(api, namespace, attempts=30):
    for attempt in range(attempts):
        # ok: feature-hive-rollout-hook-own-image-waits
        image = image_id(api.request("GET", core_path(namespace, "pods", "hook")) or {}, "rollout")
        if image:
            return image
    return ""


def runs_release(pods, image):
    # ok: feature-hive-rollout-hook-own-image-waits
    return all(image_id(pod, "worker-hive") == image for pod in pods)
