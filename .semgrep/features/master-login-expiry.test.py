def missing_notice(environ: dict[str, str], expired: bool) -> None:
    # ruleid: feature-master-login-expiry-alert
    if expired:
        raise LoginError(EXPIRED)


def notices_expiry(environ: dict[str, str], expired: bool) -> None:
    # ok: feature-master-login-expiry-alert
    if expired:
        login_expiry.notify(environ)
        raise LoginError(EXPIRED)
