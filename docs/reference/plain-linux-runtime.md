# Linux launches and command lookup

AgentiHooks uses the same Linux launch path on WSL and other Linux hosts.
Agents open in herdr; the native fallback uses an installed Linux terminal and
requires a display. `agentihooks run-in-terminal` uses the same host choice.

Hook and script startup remove mounted Windows drive folders from `PATH` before
command lookup. Child environment builders apply the same filter. Herdr retains
Linux display and audio settings, and omits the interoperation variables. Agent
launchers export the filtered path after loading their environment sources.
Native Windows target installation and command wrappers keep their Windows behavior.

The hive unit carries a search path of its own, never a copy of the one of the
session that writes it: the folder of the `agentihooks` program, `~/.local/bin`,
`~/.cargo/bin` and the system folders, then each folder of the writer's path
where alone a program the service starts is found, such as a version manager's
`node` folder. A folder below a rendered profile home or below `/mnt` is never
searched nor written. An installed hive unit renews
itself: when an install moves the checkout, the hive service runs `hive install`
on the new code before its one restart, so a unit written by older code is
replaced and an equal one is left alone. A unit written before a release with
this step is replaced at the second install that moves the checkout, because the
first one still ends the old code. `agentihooks hive install` followed by a
restart of the hive user service does the same at once.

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
