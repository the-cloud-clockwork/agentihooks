# Linux launches and command lookup

AgentiHooks uses the same Linux launch path on WSL and other Linux hosts.
Agents open in herdr; the native fallback uses an installed Linux terminal and
requires a display. `agentihooks run-in-terminal` uses the same host choice.

Hook and script startup remove mounted Windows drive folders from `PATH` before
command lookup. Child environment builders apply the same filter. Herdr retains
Linux display and audio settings, and omits the interoperation variables. Agent
launchers export the filtered path after loading their environment sources.
Native Windows target installation and command wrappers keep their Windows behavior.

Service unit generation filters the executable search path before discovering
tools. The hive unit and native children receive the same Linux path even when
the installing shell inherited drive folders. After installation, regenerate
the hive unit with `agentihooks hive install` and restart the hive user service
so its process inherits the new unit environment.

Installed workstation acceptance traces children of the running hive service
for one minute: every child has a Linux search path and the trace records no
cancelled drive request. A manually started process does not replace this check.

Master sign in discovers Linux Chrome profiles on Linux. When Chrome is absent,
the native login prints its authorization link in the pane and accepts the code
there. Automatic authorization can consume a state-matched code through the
Linux clipboard tools `wl-paste` or `xclip`; a submitted code goes directly to
the native login input. Login tests use synthetic processes and profiles and
never attempt a workstation login slot.

Voice playback uses `ffplay` on Linux and `afplay` on macOS. Copilot browser
selection set to `auto` keeps Copilot's platform default on every Linux host.

The `plain-linux-runtime` fresh check starts a synthetic agent through the
launcher and verifies its actual child path and omitted interoperation variables.
The repository bridge regression covers hooks, scripts and packaged profiles;
its native Windows exceptions are named explicitly. Operator bundle skills are
outside this change and retain their existing behavior.

The shared PATH helpers ship in the existing `profiles` Python package. Hooks and runtime callers use that module without requiring a repository root on the import path. Script package startup keeps the small filter inline so protected sparse checkouts need no extra file; regression tests require the same PATH results. All four package image contexts are checked against declared Python modules and package sources.
