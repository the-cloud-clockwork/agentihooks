class Unsafe:
    # ruleid: feature-queue-requeue-assertion-evidence
    def _infrastructure_log(text: str) -> bool:
        return bool(INFRASTRUCTURE.search(text))


class Safe:
    # ok: feature-queue-requeue-assertion-evidence
    def _infrastructure_log(text: str) -> bool:
        if ASSERTION.search(text):
            return False
        return bool(INFRASTRUCTURE.search(text))
