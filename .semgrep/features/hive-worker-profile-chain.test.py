def _install_global_inner(args: object) -> None:
    # ruleid: feature-global-profile-chain-complete
    profile_dirs = _resolve_profile_chain(args.profile)


def _install_global_inner(args: object) -> None:
    # ok: feature-global-profile-chain-complete
    profile_dirs = _resolve_complete_profile_chain(args.profile)


def other_caller(profile: str) -> None:
    # ok: feature-global-profile-chain-complete
    profile_dirs = _resolve_profile_chain(profile)
