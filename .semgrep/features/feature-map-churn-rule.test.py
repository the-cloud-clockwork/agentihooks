def validate(root: object, map_path: object, base: object = None) -> None:
    # ruleid: feature-map-churn-rule
    if base is not None:
        _against_base(base, ids, retired)


def validate(root: object, map_path: object, base: object = None) -> None:
    # ok: feature-map-churn-rule
    if base is not None:
        _against_base(base, ids, retired)
        _serialization_churn(map_path, base)
