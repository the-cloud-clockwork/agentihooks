# ruleid: feature-global-profile-chain-complete
def _install_global_inner(args: object) -> None:
    profile_dirs = _resolve_profile_chain(args.profile)


# ok: feature-global-profile-chain-complete
def _install_global_inner(args: object) -> None:
    profile_dirs = _resolve_complete_profile_chain(args.profile)


# ok: feature-global-profile-chain-complete
def other_caller(profile: str) -> None:
    profile_dirs = _resolve_profile_chain(profile)
