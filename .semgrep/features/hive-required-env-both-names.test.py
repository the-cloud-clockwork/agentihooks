# ruleid: feature-hive-required-env-both-names
def missing(report):
    return [name for name, state in report.items() if state != "set"]


# ok: feature-hive-required-env-both-names
def missing(report):
    unreported = [name for name in required_names(member=False) if name not in report]
    return unreported + [name for name, state in report.items() if state != "set"]


# ruleid: feature-hive-required-env-both-names
def _required_report(hive_id, found):
    report = found.get("required")
    missing = [name for name, state in report.items() if state != "set"]
    return bool(missing)


# ok: feature-hive-required-env-both-names
def _required_report(hive_id, found):
    report = found.get("required")
    missing = config.missing(report)
    return bool(missing)


# ruleid: feature-hive-required-env-both-names
def _required_report(hive_id, found):
    report = found.get("required")
    missing = config.missing(report)
    missing = [name for name in missing if name in report]
    return bool(missing)


# ruleid: feature-hive-required-env-both-names
def _required_report(hive_id, found):
    report = found.get("required")
    missing = [name for name in config.missing(report) if name in report]
    return bool(missing)
