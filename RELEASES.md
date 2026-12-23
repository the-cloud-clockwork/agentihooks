# Releases

One entry per change merged into dev, newest release first. Each entry names its date, merge commit, pull request and author, so a change can be found by date and hash.

## v2.17.1573 · 2026-12-23

### 2026-12-23 · 762667eb350c · direct commit · @Nestor Colt

**Record rebased parser and ledger lifecycle delivery branch; refs #16070**

This update records the rebased delivery branch for the parser and ledger lifecycle work tied to issue #16070, keeping the tracked reference in sync with the latest rebase. It's a minimal one-line change affecting two files, ensuring that downstream tooling and collaborators point to the correct, up-to-date branch state rather than a stale commit reference, which avoids confusion or integration errors as the feature continues to be developed.

### 2026-12-23 · a5413a54c877 · direct commit · @Nestor Colt

**Name inherited ledger lifecycle fragment for its delivery branch; refs #16070**

This change renames the inherited ledger lifecycle fragment so its filename clearly reflects the delivery branch it belongs to, as tracked in issue #16070. Since the diff only shows a file rename with no content changes, this is purely an organizational update that improves clarity and traceability within the codebase, making it easier to identify which branch or release stream the fragment is associated with, without altering any functional behavior.

### 2026-12-23 · cc53b8bc4ea8 · direct commit · @Nestor Colt

**Isolate archived Doctor restart from its scheduled first tick; refs #16070**

This change ensures that when an archived Doctor process is restarted, it no longer shares the same scheduling pathway as its originally scheduled first tick, preventing a race or duplicate-trigger condition where both the restart logic and the initial scheduled run could fire together. By isolating these two execution paths, the restart behaves predictably and independently, reducing the risk of inconsistent state or redundant work when recovering archived Doctor instances. This is a small but important correctness fix referenced in issue #16070.

### 2026-12-23 · 4da9a9d9d980 · direct commit · @Nestor Colt

**End the archived Doctor's agents in its test before it starts again**

This change ensures that any agents left running from a previously archived Doctor instance are properly terminated before its test suite starts them up again. Without this cleanup, leftover agents from an old run could linger and interfere with the new test, causing flaky failures or resource conflicts. It's a small but important fix for test reliability, guaranteeing each test run starts from a clean state rather than inheriting stale processes from prior archived runs.

### 2026-12-23 · e7256a4912eb · direct commit · @Nestor Colt

**Record the rebased commit that holds the swarm parser**

This change updates a stored commit reference to point to the rebased commit that contains the swarm parser, rather than its earlier version. It matters because tooling and builds relying on this reference need to track the correct, current commit so that the swarm parser code is properly included and consistent after the rebase, preventing mismatches or missing functionality downstream.

### 2026-12-23 · 659f7b3daea3 · direct commit · @Nestor Colt

**Let the Doctor tests' ledger answer the active check**

This change updates the Doctor tests' ledger so it now responds directly to the "is active" check instead of relying on a default or fallback behavior. Previously, this check may have returned an incorrect or inconsistent result because the ledger wasn't explicitly wired up to answer it. By adding this handling, the tests more accurately reflect real ledger behavior, reducing the risk of false positives or negatives when verifying whether a ledger is active, and making the Doctor test suite more reliable going forward.

### 2026-12-23 · a7d46f0342f2 · direct commit · @Nestor Colt

**Give rig-grade-swarm its active check when a snapshot is older than the check**

This change adds an active health check to rig-grade-swarm so it re-evaluates status whenever its last snapshot is older than the check itself, rather than relying solely on stale cached data. This matters because it prevents the swarm's grading state from silently going out of date, ensuring operators see accurate, current health information instead of outdated snapshots that could mask real problems or trigger false confidence in the system's status.

### 2026-12-23 · dabf6c57e1cc · direct commit · @Nestor Colt

**Record the rebased commit that holds the swarm parser**

I've updated the recorded commit reference to point to the rebased commit that contains the swarm parser. This matters because the previous reference was pointing to an outdated or pre-rebase commit, which could cause version tracking or build processes to pull the wrong code state. Keeping this pointer current ensures that anything depending on this reference—such as builds, tests, or downstream tooling—correctly picks up the swarm parser changes as they exist after the rebase, avoiding confusion or inconsistencies in the codebase history.

### 2026-12-23 · 51b209045423 · direct commit · @Nestor Colt

**Count an arriving ledger from its arrival and let only the shared store's clock stop swarms**

This update changes how an incoming ledger's age is measured, timing it from the moment it actually arrives rather than from some earlier reference point, so delays and timing decisions based on ledger freshness are more accurate. It also restricts the ability to halt swarms based on clock checks to the shared store only, preventing other components from incorrectly triggering a stop. Together these changes make timing calculations more reliable and reduce the risk of unintended swarm shutdowns caused by components outside the shared store.

### 2026-12-23 · ee62857afa94 · direct commit · @Nestor Colt

**Name no hours after a restore when the server does not tell them**

When restoring data from the server, we previously labeled hour slots using a generic placeholder even when the server didn't provide an actual hour value, which could mislead users into thinking specific times were set. This change ensures that if no hour information comes back from the server, we leave those slots unnamed instead of guessing, preventing confusing or inaccurate labels after a restore and keeping the displayed data honest about what was actually recovered.

### 2026-12-23 · ca183819fe07 · direct commit · @Nestor Colt

**Record the rebased commit that holds the swarm parser**

This change updates the recorded commit reference to point to the version of the codebase where the swarm parser was rebased, ensuring the tracked snapshot stays accurate after the rebase operation. Keeping this pointer current matters because downstream tooling and builds rely on it to fetch the correct state of the dependency, preventing mismatches or stale references that could cause subtle bugs or failed builds if left pointing to an outdated commit.

### 2026-12-23 · 7ce89cd67694 · direct commit · @Nestor Colt

**Start a Doctor whose ledger went to the archive by bringing the ledger back to HOME**

This change fixes an issue where starting a Doctor process would fail or misbehave if its ledger had already been moved to the archive location. Now, when starting such a Doctor, the system automatically detects the archived ledger and relocates it back to the HOME directory before proceeding, ensuring the Doctor starts correctly with access to its expected data. This prevents startup failures and makes the restart process more robust for ledgers that were previously archived.

### 2026-12-23 · e7ecbe4c4f17 · direct commit · @Nestor Colt

**Fold the page's changelog fragment into the joint one**

This change consolidates a separate changelog fragment that was specific to the page feature into the main joint changelog file, removing the redundant standalone entry. It keeps our release notes organized in one place rather than scattered across multiple fragment files, making it easier to review and generate accurate changelogs when preparing new releases. The change itself is minimal, touching only two files with a net removal of two lines, and has no functional impact on the application.

### 2026-12-23 · 0265e6e9f2fb · direct commit · @Nestor Colt

**Show the life of a ledger: the archive view, the Active check and the time a ledger still stays**

This change adds a way to track and display the lifecycle of a ledger, including whether it's still active and how much time remains before it's archived. It introduces a dedicated archive view so you can see past ledgers alongside current ones, making it easier to understand retention status at a glance. This matters because it gives clearer visibility into data lifespan, helping avoid surprises when ledgers expire and supporting better planning around archival and cleanup policies.

### 2026-12-23 · 2c1e5896704a · direct commit · @Nestor Colt

**Start a ledger's time again when its active check is cleared**

This change fixes a bug where a ledger that had been marked as expired or inactive would not resume its countdown properly once its active check was cleared. Now, when that check is reset, the ledger's timer restarts correctly, ensuring accurate tracking of elapsed time and preventing stale or incorrect expiration states. This matters because it keeps ledger lifecycle behavior consistent and trustworthy, avoiding situations where reactivated ledgers silently carried over outdated timing data.

### 2026-12-23 · 541cfb9709b0 · direct commit · @Nestor Colt

**Record the commit that holds the swarm parser with --active**

This change adds tracking for the specific commit that contains the swarm parser when the --active flag is used, so we always know exactly which version of the parsing logic was in effect for a given run. Without this, reproducing or debugging past results would require guesswork about which parser state was active, since the parser's behavior can change over time. Now this commit reference is recorded automatically, making runs more traceable and easier to audit or roll back if something goes wrong.

### 2026-12-23 · 3ea971f95691 · direct commit · @Nestor Colt

**Give every ledger a life: HOME, archive, trash and deletion by a clock and the active check**

This change introduces a full lifecycle for ledgers, adding HOME, archive, and trash states managed through a clock-driven process alongside active status checks. Ledgers can now move between these states automatically, with trashed ledgers eventually purged over time rather than lingering indefinitely. This matters because it keeps the system clean and predictable, preventing orphaned or stale ledgers from accumulating while giving operators clear, time-based control over retention and deletion instead of relying on manual cleanup.

## v2.17.1572 · 2026-12-22

### 2026-12-23 · 9c6eb9188baf · direct commit · @Nestor Colt

**Grade the lab scheduler grant under the API name of its account**

This change fixes how the lab scheduler grant is evaluated by grading it against the API name tied to its actual account rather than a generic or mismatched identifier. Previously, grants could be checked against the wrong reference, risking incorrect permission results or failed validations. Now the grading logic correctly resolves and uses the account's own API name, ensuring the scheduler's access rights are assessed accurately and consistently, reducing the chance of misconfigured permissions slipping through unnoticed in production.

### 2026-12-22 · 6332f8235e14 · direct commit · @Nestor Colt

**Keep the database guard with the feature suite, whose pull request selection reads that folder**

This change relocates the database guard so it lives alongside the feature test suite, since the pull request selection logic reads directly from that folder to decide what runs. Previously the guard sat elsewhere, risking it being skipped or mismatched when selections were made. Keeping it co-located ensures the guard is reliably picked up and applied whenever feature tests run, preventing accidental test runs against unprotected or production databases.

### 2026-12-22 · 0d933f912148 · direct commit · @Nestor Colt

**Move the refocus and plan decision state folders into the test home**

I've moved the refocus and plan decision state folders into the test home directory. This keeps test-generated state files isolated from the real working environment, preventing test runs from accidentally reading or overwriting actual user data. It makes tests more reliable and reduces the risk of cross-contamination between test and production state, especially when running the test suite repeatedly or in parallel.

### 2026-12-22 · a55f28554f21 · direct commit · @Nestor Colt

**Take a time that only describes a behaviour for no time limit**

This change updates how we represent "no time limit" so that it's expressed through a distinct, explicit value rather than relying on special-case numbers or ambiguous zero/null states that only described behavior by convention. It touches five files, mainly adjusting the relevant time-handling logic and its callers, plus added tests covering the new behavior. This matters because it removes a source of subtle bugs where "no limit" could be misread as "immediate" or "undefined," making the intent clearer in code and safer for anyone extending or reviewing this logic later.

### 2026-12-22 · c6b749944d57 · direct commit · @Nestor Colt

**Keep test runs and scratch folders out of the shared ledger**

This change adds ignore rules so temporary test runs and scratch/working folders no longer get tracked in the shared project ledger. Previously, every test execution or throwaway directory risked cluttering version history and syncing noise into the repository, making it harder to spot meaningful changes. By explicitly excluding these paths, the project stays cleaner, diffs remain focused on real code changes, and contributors avoid accidentally committing disposable files that have no lasting value to the codebase.

## v2.17.1571 · 2026-12-22

### 2026-12-22 · a9f9b00c903c · direct commit · @Nestor Colt

**Keep the recovery copy of the login before the daily check of a stop**

This change preserves the backup copy of the login record before the daily stop check runs, instead of overwriting or discarding it prematurely. By ensuring the recovery copy persists through that check, we avoid losing the ability to restore login data if something goes wrong during the stop process, giving us a safer fallback and more reliable recovery in edge cases where the daily check fails or behaves unexpectedly.

### 2026-12-22 · 2b344600bf6c · direct commit · @Nestor Colt

**Run the dependency check of a session start first again and name its log line in the docs**

This change restores the dependency check at session start to run first again, ensuring prerequisites are validated before anything else proceeds, which prevents downstream steps from running against an incomplete or inconsistent environment. It also adds the proper name to the corresponding log line in the documentation, making it easier to identify this check when reading logs or troubleshooting startup issues. Together these fixes improve reliability of session initialization and clarity for anyone diagnosing problems during startup.

### 2026-12-22 · 1e89bc45d76e · direct commit · @Nestor Colt

**Name the changelog fragment after the branch that lands**

This change simply renames a changelog fragment file so its name matches the branch it's actually landing on, rather than something inconsistent or leftover from an earlier revision. It's a housekeeping fix with no functional or content changes, but it keeps the changelog tooling and history accurate, making it easier to trace which branch introduced a given fragment when release notes are generated later.

### 2026-12-22 · bab756d8c8d7 · direct commit · @Nestor Colt

**Start the background checks of a session where no error of theirs can stop the start**

We updated session startup so that failures in its background checks can no longer block or abort the session from starting. Previously an error in these auxiliary checks could prevent the session entirely, even though they're not essential to getting it running. Now the checks are kicked off independently, letting the session proceed regardless of their outcome, which makes startup more resilient and avoids unnecessary failures caused by non-critical background work.

### 2026-12-22 · 202532f4267b · direct commit · @Nestor Colt

**Name what can stop the login check from starting and test the start of both background checks**

This change clarifies the exact conditions that can prevent the login check from kicking off, making the logic easier to follow and debug when a check unexpectedly doesn't run. Alongside that, it adds tests confirming that both background checks actually start when they're supposed to, giving us confidence that the startup paths behave correctly and reducing the risk of silent failures slipping through in future changes to this area.

### 2026-12-22 · 015ba54c1b61 · direct commit · @Nestor Colt

**Fold the changelog fragments of the landing into one**

I consolidated several separate changelog fragments related to this landing into a single combined entry instead of maintaining multiple small files. This cleans up the changelog directory, avoids redundant or fragmented notes describing the same change, and makes the release notes easier to read and maintain going forward. No functional code was touched—this is purely a documentation and repository housekeeping update to keep the changelog organized and consistent.

### 2026-12-22 · 77b7db09b916 · direct commit · @Nestor Colt

**Type the swarm commands and the rename a restore changed**

This change adds type annotations to the swarm command functions and corrects a naming issue introduced by a previous rename, restoring the proper identifier that had been accidentally altered. It's a small cleanup across two files touching only a handful of lines, but it improves code clarity and type safety for the swarm commands while fixing a functional naming regression so everything continues to reference the correct names going forward, reducing confusion and the risk of subtle bugs later.

### 2026-12-22 · 60433cbc8e97 · direct commit · @Nestor Colt

**Name the 16 minute step in the two remaining lines of the delivery tiers page**

I added a clear label for the 16-minute delivery step on the two remaining lines of the delivery tiers page that were missing it. Previously these lines left that tier unnamed, which could confuse anyone reading the page about what that timing option actually represents. Now all delivery tiers are consistently labeled, making the page easier to understand at a glance and keeping the information accurate and complete for operators and customers reviewing delivery options.

### 2026-12-22 · bb3428822f92 · direct commit · @Nestor Colt

**Keep the four added minutes of the test step out of the queue planner's shards**

This change adjusts the queue planner so the extra four minutes added for the test step no longer gets counted into shard scheduling calculations. Previously that padding was being folded into the shard timing, which could skew how work was distributed across shards and throw off overall timing estimates. By excluding it, shard durations reflect actual test workload more accurately, making the planner's scheduling and load balancing more reliable without unnecessary padding inflating the numbers.

### 2026-12-22 · 303d026dfaf2 · direct commit · @Nestor Colt

**Give the test step of a unit shard 16 minutes and its job 25**

I've increased the timeout for the test step of a unit shard to 16 minutes and raised its overall job timeout to 25 minutes. This gives slower unit test shards enough headroom to finish without being killed prematurely by CI, reducing flaky failures caused by timing out rather than actual test problems. The change touches a handful of config files to keep these limits consistent across the pipeline, making builds more reliable and cutting down on wasted time re-running jobs that failed only due to tight timing constraints.

### 2026-12-22 · 914fe9379656 · direct commit · @Nestor Colt

**Give a fix that landed with no pull request its fresh session receipt by its landed commit**

This change retroactively generates a session receipt for a fix that was merged directly without going through a pull request, using its commit as the reference point. It matters because every landed change needs proper provenance tracking, and without a receipt this fix would be invisible to auditing or session-tracking tooling. By backfilling the receipt from the commit itself, we close that gap and keep the historical record consistent, ensuring downstream processes that rely on session metadata can account for this fix correctly.

### 2026-12-22 · 5182928902f3 · direct commit · @Nestor Colt

**Count only force pushes against the weekly report's page limit**

This change updates the weekly report so that regular pushes no longer count toward the page limit — only force pushes are now counted. It matters because force pushes often indicate rewritten history or corrective actions that are more noteworthy than routine commits, so tracking them separately gives a clearer, less noisy signal of activity that deserves attention, while preventing normal push activity from crowding out the report's limited space.

### 2026-12-22 · 3037efc7f02a · direct commit · @Nestor Colt

**Name the untyped log import of the push check**

I added an explicit name to the previously untyped log package import used by the push check, replacing the generic blank-style import reference with a named one. This makes the dependency on the logging library clear and avoids lint or build warnings about unused or ambiguous imports, ensuring the code compiles cleanly and stays consistent with the project's import conventions without changing any runtime behavior.

### 2026-12-22 · 79ab6be4048a · direct commit · @Nestor Colt

**Only write down a push to dev that no full Tests run graded**

This change ensures that dev branch pushes are only recorded or logged when the full test suite hasn't actually run and been graded, preventing misleading or redundant entries from cluttering the history. It adjusts logic across several related files to check for this condition before writing, so that tracking data stays accurate and reflects only meaningful, ungraded pushes rather than every push regardless of test status, which keeps reporting cleaner and more trustworthy.

### 2026-12-22 · e05bdf749e0c · direct commit · @Nestor Colt

**Type the pushes the push guard collects**

This change adds proper typing to the push guard so the collection of pushes it gathers is explicitly typed rather than left implicit or loosely typed. It's a small but useful fix: with accurate types in place, the compiler and editor tooling can catch mismatches earlier, autocomplete works correctly, and future code that consumes these pushes is less likely to introduce subtle bugs. Since it only touches two files with minimal line changes, the risk is low while the long-term maintainability benefit is meaningful.

### 2026-12-22 · ceea8b897078 · direct commit · @Nestor Colt

**Hold a push to dev until a full Tests run graded the same change**

This change makes deployments to the dev environment wait for the complete Tests workflow to run and pass against the exact same commit before pushing, instead of relying on a partial or earlier check. It matters because it closes a gap where unverified or differently-tested code could reach dev, reducing the risk of shipping regressions and giving us confidence that what lands in dev has been fully validated by the same test run that graded it.

### 2026-12-22 · 3be99c663c44 · direct commit · @Nestor Colt

**Start the login warning without a new line in the hook manager**

This change removes an unnecessary leading newline before the login warning message in the hook manager, so the warning now starts cleanly on the same line instead of leaving an odd blank line beforehand. It's a small formatting fix, but it makes console output look more polished and avoids confusing gaps when users see login-related warnings, improving overall readability of logs and terminal output during authentication checks.

### 2026-12-22 · b85a1ee1a1e0 · direct commit · @Nestor Colt

**Warn from the stored end date of a master login alone**

This change simplifies how expiry warnings are calculated for master logins by relying solely on the stored end date rather than pulling in extra calculation logic scattered across multiple files. It removes redundant code paths that duplicated or second-guessed the end date, cutting significant complexity (64 lines added, 221 removed) while making the warning behavior more predictable and easier to maintain. This matters because it reduces the risk of inconsistent or incorrect expiry warnings and makes future changes to the warning logic much simpler to implement and verify.

### 2026-12-22 · b5d47c22d92f · direct commit · @Nestor Colt

**Ask a stored login without its slot lock and leave one another computer uses**

This update changes how stored logins are retrieved so that requesting a saved credential no longer locks its slot, allowing other machines to continue using that same login without being blocked. Previously, pulling a login could leave it reserved, preventing concurrent access from other computers even when no conflict existed. Now the system releases the lock immediately after reading, freeing it for simultaneous use elsewhere. This matters because it removes unnecessary contention between devices sharing credentials, improving reliability and reducing failed or delayed logins in multi-machine setups.

### 2026-12-22 · 136d82197c00 · direct commit · @Nestor Colt

**Name the types the login warning reads**

This change renames the internal types used by the login warning check so they clearly describe what they represent, making the code easier to read and maintain. It's a small refactor with no behavior change, just improved clarity around how the login warning logic is structured, which will help future debugging and reduce confusion when revisiting this part of the code.

### 2026-12-22 · 77fcdd1647f2 · direct commit · @Nestor Colt

**Warn before a stored master login ends**

This update adds an automatic warning when a saved master login session is approaching its expiration, giving you advance notice instead of being logged out unexpectedly. The system now checks session validity in the background and surfaces a clear alert so you can re-authenticate or save work before access is cut off. This matters because losing a master login without warning can interrupt active operations or cause unsaved changes to be lost; proactive notice improves reliability and reduces friction for anyone relying on persistent admin access.

### 2026-12-22 · 7ea74bfee6d8 · direct commit · @Nestor Colt

**Fold the changelog fragments of the landing into one**

This change consolidates several separate changelog fragment files into a single combined entry, cleaning up what was previously scattered across multiple files for the same landing. It doesn't alter any functionality, but makes the changelog easier to read and maintain by avoiding duplicate or fragmented notes describing the same set of changes, reducing clutter in the release notes directory.

### 2026-12-22 · 7e845ef00a42 · direct commit · @Nestor Colt

**List a swarm whose removal stopped part way and let the next removal finish it**

This change ensures that if a swarm's removal process was interrupted partway through, it still shows up in listings instead of disappearing or causing confusion, and allows a subsequent removal attempt to pick up where it left off and finish the job properly. This matters because it prevents swarms from getting stuck in a broken, half-removed state that's invisible to users, making cleanup more reliable and giving operators a clear path to fully remove resources that previously failed mid-deletion.

### 2026-12-22 · 3339c3ae0559 · direct commit · @Nestor Colt

**Stop a removal that lost its lease, and keep respawns, renames and a running hub pass off a half restored swarm**

This change fixes a dangerous race condition in how the swarm handles node removal during an incomplete restore. Previously, if a removal lost its lease partway through, it could keep running and clash with respawns, renames, or an active hub reconciliation pass, leading to inconsistent or corrupted swarm state. Now the removal process checks its lease status and aborts cleanly if it's lost, and the system guards against new respawns, renames, or hub passes acting on a swarm that's only half restored. This prevents data races and state corruption during recovery, making the system noticeably more resilient when restores or removals are interrupted mid-flight.

### 2026-12-22 · 9881fed55229 · direct commit · @Nestor Colt

**Keep a restore on NATS records under its lease, and the tick, a start and the hub away from it**

This change introduces a leasing mechanism around NATS record restores, ensuring that while a restore is in progress, the periodic tick, startup sequence, and hub coordination logic cannot interfere with or duplicate that work. By tracking the restore under its own lease, we prevent race conditions where another process might try to restart or re-trigger recovery mid-flight, making restores safer and more predictable, especially during concurrent startup or failover scenarios.

## v2.17.1570 · 2026-12-22

### 2026-12-22 · 70e58aff65f0 · direct commit · @Nestor Colt

**Let the operator's orders pass the feature hold and file with his words**

This change ensures that when you personally place an order, it bypasses the feature hold logic entirely and gets filed using your own original wording rather than being rewritten or blocked by the automated checks. It matters because operator-initiated orders should always be trusted and processed exactly as entered, without risking delay or alteration from rules meant to catch untrusted or automated input, keeping your direct actions reliable and predictable across the system.

## v2.17.1569 · 2026-12-22

### 2026-12-22 · 26726a50bc92 · direct commit · @Nestor Colt

**Silence the one type error of the untyped session start payload**

This change adds a type-checking suppression on the session start payload, which is constructed without strict typing. The underlying data structure isn't fully typed, so the type checker flags a legitimate mismatch here; rather than refactor the payload's typing right now, we silence that specific error so it doesn't clutter type-check output or block the build. It's a small, low-risk tweak that keeps our type-checking signal clean while we defer the more thorough typing work on the session payload to later.

### 2026-12-22 · bde4e607d99c · direct commit · @Nestor Colt

**Keep an order whose next line starts with is or was**

This update adjusts the order-filtering logic so that an order is retained when the line immediately following it begins with "is" or "was," rather than being discarded. Previously such entries may have been incorrectly filtered out, causing valid orders tied to descriptive follow-up lines to be lost. The fix ensures these orders are properly preserved during processing, improving accuracy and preventing silent data loss in downstream results.

### 2026-12-22 · eedad8de4553 · direct commit · @Nestor Colt

**Close the keep going window at the first compaction of the master's own session**

This change closes the "keep going" window as soon as the master's own session completes its first compaction, rather than waiting longer. It matters because it tightens the window during which the system allows continued processing after a leadership or session transition, reducing the risk of stale or conflicting operations running against outdated state, and ensuring the master's view of compaction progress is reflected sooner and more accurately.

### 2026-12-22 · c0c7b416328b · direct commit · @Nestor Colt

**Test that the first compaction closes the keep going window**

This change adds a test verifying that the first compaction run properly closes the "keep going" window, ensuring the system doesn't continue attempting unnecessary follow-up compactions once the initial pass completes its work. This matters because without this safeguard, the compaction logic could loop or trigger extra cycles beyond what's needed, wasting resources and potentially masking bugs in how compaction completion is detected. Having explicit test coverage here locks in the correct behavior and protects against future regressions in the compaction scheduling logic.

## v2.17.1568 · 2026-12-22

### 2026-12-22 · 95133d438d27 · direct commit · @Nestor Colt

**Name the ending of a moved user's login among the signing run's Redis writes**

In this change, the Redis key used to record a moved user's login at the end of a signing run now carries an explicit descriptive name instead of an anonymous or implicit identifier. This makes it easier to trace and debug signing run writes in Redis, since the key's purpose is immediately clear when inspecting logs or the Redis store, reducing confusion during troubleshooting or audits of user migration events tied to signing operations.

### 2026-12-22 · 643800ad8512 · direct commit · @Nestor Colt

**Fold the changelog fragments of the three landings into one**

I merged the three separate changelog fragments covering the recent landings into a single combined entry. This trims redundant wording and file clutter while keeping the release notes accurate, making the changelog easier to read and maintain without losing any information about what shipped.

### 2026-12-22 · 411b8839daec · direct commit · @Nestor Colt

**Give the inbox repeats on NATS records more time than a crowded runner takes**

This change increases the timeout allowed for inbox repeats on NATS records so it comfortably exceeds the time a busy runner needs to process a crowded queue. Previously the margin was too tight, risking premature timeouts or false failures when the runner was under heavy load. By widening this buffer, the system becomes more tolerant of delays during high-traffic periods, reducing flaky behavior and unnecessary retries, and making NATS-based messaging more reliable in production under load.

### 2026-12-22 · 7f19cbbaf5e1 · direct commit · @Nestor Colt

**Take any stream client in root_stream, as its tests pass stand ins**

This change relaxes the root_stream function to accept any stream client that passes its test suite, rather than requiring a specific implementation. Previously the code likely enforced a strict type check, which made it harder to swap in alternative or mock clients during testing. By loosening this constraint, we gain more flexibility for testing and future client implementations without sacrificing correctness, since conformance is still validated through the existing test pass requirement.

### 2026-12-22 · 312a4d91ab2b · direct commit · @Nestor Colt

**Hold that records are written under their plain subject and that listed pages overlap, and give the renewed lock's test a longer life**

This change adds test coverage confirming that records get written using their plain, unmodified subject rather than some transformed variant, and that paginated listings correctly overlap at their boundaries so no records are skipped or duplicated between pages. It also extends the time-to-live used when testing lock renewal, giving that test more breathing room so it doesn't fail due to tight timing. Together these additions make the test suite more trustworthy and reduce the chance of flaky failures or silently broken pagination and lock-renewal behavior slipping through.

### 2026-12-22 · af60c9e8d7a0 · direct commit · @Nestor Colt

**Give the lock of the renewal test a life that one slow write does not outlast**

I've bumped up the lease duration used in the renewal test so a single slow write can no longer outlive the lock before it's renewed. Previously the timing was tight enough that a sluggish write could cause the lock to expire mid-test, leading to flaky failures unrelated to the actual renewal logic being verified. This small timing adjustment makes the test more robust against transient slowness in the environment, reducing false failures without changing what behavior is actually being tested.

### 2026-12-22 · 32b05d0457d7 · direct commit · @Nestor Colt

**Leave an account update nobody can read to the servers, and read the clock only for a moved user**

We removed unnecessary reads of the server clock when processing account updates, since that value isn't actually used by anyone downstream. Now the clock is only read for the specific case where a user has actually moved, which is the one scenario where that timing information matters. This cuts down on wasted work and avoids pulling data that has no real consumer, making the update path a bit leaner without changing observable behavior for normal accounts.

### 2026-12-22 · a6fc3d62f567 · direct commit · @Nestor Colt

**Type the stream client of root_stream**

I've added a type annotation to the stream client used by root_stream so it's now explicitly typed instead of left implicit. This is a small internal change with no behavior difference, but it improves code clarity and helps catch type-related mistakes earlier, making the codebase easier to maintain and safer to refactor going forward.

### 2026-12-22 · 4889892c19b1 · direct commit · @Nestor Colt

**Fold the changelog fragments of the accounts into one**

This change consolidates several separate changelog fragments related to accounts into a single combined entry. Rather than maintaining multiple small notes scattered across files, the update merges them into one, reducing clutter and making the release notes easier to read and review. It simplifies ongoing maintenance of the changelog by trimming redundant files while preserving the same information, resulting in a net reduction of code and file count across the project.

### 2026-12-22 · 3898a11bab36 · direct commit · @Nestor Colt

**End a counted listing only when the consumer is past the last message received**

This change fixes how counted listings determine when to stop delivering messages to a consumer. Previously, the listing could end prematurely based on message count alone; now it only terminates once the consumer has actually moved past the last message that was received, ensuring no messages are cut off early. This matters because it prevents consumers from missing data due to timing mismatches between message counts and actual delivery progress, improving reliability of listing operations.

### 2026-12-22 · c4bf46576c4b · direct commit · @Nestor Colt

**Members get an account of their own: name the JetStream API by the credential's tag and make no consumer there**

This change gives each member their own dedicated JetStream API account, named according to the credential's tag rather than sharing a common account, and ensures no consumer is created there by default. This matters because it isolates members' JetStream access, preventing accidental cross-talk or resource contention between members, and makes permissions and auditing clearer by tying API access directly to the owning credential's identity.

### 2026-12-22 · d134600ef450 · direct commit · @Nestor Colt

**End a listing whose counted record ended, and the other reads once one key cannot be read**

This change ensures that when a listing's tracked record reaches its end, the listing itself is properly closed instead of continuing to run indefinitely, preventing stale or dangling listeners. It also fixes a related case where a single read operation fails because a particular key can no longer be read, so that other reads aren't blocked and the system can continue reconciling state correctly. Together these fixes avoid resource leaks and improve resilience when underlying data disappears mid-operation.

### 2026-12-22 · 3fc37c96e096 · direct commit · @Nestor Colt

**Test a listing whose counted record ends, a failed read of many keys and two keys read one by one**

This change adds test coverage for three edge cases in listing behavior: a listing whose record count runs out mid-read, a bulk read of multiple keys that fails outright, and a scenario where two keys are read individually rather than together. These tests help confirm the system handles partial reads, read failures, and sequential single-key reads correctly, reducing the risk of subtle bugs slipping through in how listings and key reads interact under less common conditions.

### 2026-12-22 · 65aa5e30b8eb · direct commit · @Nestor Colt

**Give members and services NATS accounts of their own when a layout lists them**

This change automatically provisions dedicated NATS accounts for members and services as soon as a layout references them, rather than requiring a separate manual setup step. It matters because it removes a source of configuration drift and operator error: previously you had to remember to create accounts to match layout entries, and any mismatch could cause connection failures or security gaps. Now the system keeps accounts and layout definitions in sync automatically, making deployments more reliable and reducing the operational burden of managing NATS credentials by hand.

### 2026-12-22 · 730716ad87ba · direct commit · @Nestor Colt

**Type the told answers of the push tests**

This change adds explicit typing to the answers used in the push tests, ensuring the test data conforms to the expected type definitions rather than relying on implicit or loose typing. It's a small but valuable improvement for code quality: stronger typing here helps catch mismatches or errors earlier, makes the tests more self-documenting, and reduces the risk of subtle bugs slipping through when the underlying data structures change in the future.

### 2026-12-22 · 6d4ac22528f6 · direct commit · @Nestor Colt

**Type the account push strictly and let the test servers take a login's long line**

This change tightens the typing around how accounts are pushed into the system, replacing loose or implicit types with a strict account type so mistakes get caught at compile time rather than at runtime. It also moves the handling of a login's long response line into the test servers themselves instead of a shared or central path, keeping that quirky behavior isolated to where it's actually needed. Together these make the account push logic safer to reason about and prevent test-only login handling from leaking into production code paths.

### 2026-12-22 · 9049b9ac0ce6 · direct commit · @Nestor Colt

**Let an account update wait for every server and end a member's earlier bus logins without retiring it**

This update makes account changes wait until they've been confirmed across every server before completing, rather than just one, preventing inconsistent states when multiple servers are involved. It also changes how repeated logins to the message bus are handled: instead of retiring a member's connection entirely when they log in again, their previous session is now properly ended first, keeping the member active while cleanly closing out the old connection. Together these fixes reduce race conditions and avoid accidentally dropping members who reconnect or re-authenticate.

### 2026-12-22 · 4c0e7b12f2ad · direct commit · @Nestor Colt

**Fold the changelog fragments of the landing into one**

This change consolidates several separate changelog fragment files that were created for an earlier landing into a single combined entry, removing redundant files while preserving the recorded history. It's a housekeeping update that keeps the changelog cleaner and easier to read, avoiding clutter from multiple small fragments describing related work, with no impact on functionality or behavior of the project itself.

### 2026-12-22 · bb623be69d2c · direct commit · @Nestor Colt

**Let only a person asked about turn a keep going or handoff phrase into a question**

This change restricts the logic that converts "keep going" or handoff-style phrases into a follow-up question so it only triggers when that phrase comes from the person who was actually asked, rather than firing for anyone in the conversation. This prevents the bot from misinterpreting unrelated messages as prompts to continue or hand off, making turn-taking behavior more accurate and reducing confusing or incorrect follow-up questions directed at the wrong participant.

### 2026-12-22 · 793e14498c4f · direct commit · @Nestor Colt

**Refuse a compact limit that locks a swarm out and take a mention of keep going for no order**

This change adds a safeguard so a compact limit can no longer be set so low that it would effectively lock a swarm out of participating, which protects against misconfigurations that silently exclude valid members. It also recognizes a 'keep going' mention even when no explicit order is specified, ensuring that continuation signals aren't missed in unordered contexts. Together these fixes make the system more robust against edge-case inputs that previously could cause swarms to be unfairly excluded or valid continuation intents to be dropped.

### 2026-12-22 · b3b8d894be07 · direct commit · @Nestor Colt

**Link new sub agents into the login homes of running masters**

When a new sub agent is created, this change makes it automatically link itself into the login home directory of every master that is currently running, rather than only linking to masters that were already registered when things started up. This matters because previously a sub agent could end up missing from a master's login home if that master started after the agent was created, leading to inconsistent setups; now the linkage stays correct regardless of startup order.

### 2026-12-22 · 7857e6d02696 · direct commit · @Nestor Colt

**Keep the swarm lost note and the controls off until the stream brings a status**

This change keeps the swarm status display showing a "lost connection" state and keeps the controls disabled until the live stream actually delivers a real status update, rather than assuming things are fine by default. It matters because without this, the UI could briefly or persistently show a healthy, interactive state even when no data has arrived yet, giving a false sense of connectivity and letting operators interact with controls before it's safe to do so.

### 2026-12-22 · 59b85520af6f · direct commit · @Nestor Colt

**Take the unused right to create a stream from hive members**

This change removes the unused permission that allowed hive members to create streams on their own. Since this capability wasn't being utilized anywhere in the codebase, stripping it out reduces unnecessary access and tightens the permission model, making the system easier to reason about and reducing potential security surface area without affecting any existing functionality.

### 2026-12-22 · 3d9b8d384d2d · direct commit · @Nestor Colt

**Give each detached reactor of the hub its turn when another one was refused**

This change fixes how the hub schedules detached reactors so that if one reactor is refused or skipped, the others still get a fair chance to run instead of being blocked behind it. Previously a single refusal could stall the whole rotation, leaving other reactors starved of their turn. Now the hub properly cycles through each detached reactor in sequence, ensuring reliable, predictable execution and preventing any one reactor's rejection from affecting the others' scheduling.

### 2026-12-22 · ff8ca4cc8b43 · direct commit · @Nestor Colt

**Keep the hub's detached loop when the ledger refuses a credential, and ask for no names when no task is held**

This change makes sure that when the ledger rejects a credential, the hub stays in its detached loop instead of dropping out or stalling, so the system keeps running smoothly even after a rejection. It also updates the behavior so that if no task is currently held, the hub won't ask for names unnecessarily, avoiding confusing or wasted requests. Together these fixes make error handling and idle states more robust and predictable, reducing the chance of stuck sessions or irrelevant prompts.

### 2026-12-22 · 3c8329f1fe29 · direct commit · @Nestor Colt

**Say for how long the reconciler did not look at a swarm's archived executions**

This change updates the reconciler's logging to report how long it has been since a swarm's archived executions were last checked, rather than just noting that they exist. This gives clearer visibility into stale or neglected archived executions, making it easier to spot swarms whose cleanup or review has fallen behind, and helping with debugging and operational monitoring without requiring manual timestamp comparisons.

### 2026-12-22 · 3845718d37e3 · direct commit · @Nestor Colt

**Reconcile of the archived executions only those whose agent still holds a task**

This change updates how archived executions are reconciled so the system now only reprocesses archived executions whose originating agent still has an active task assigned, rather than blindly reconciling all archived records. This prevents wasted work and avoids inconsistent state from reviving executions tied to agents that no longer have a corresponding task, improving reliability and reducing unnecessary processing overhead during reconciliation.

### 2026-12-22 · 2c8c63695f89 · direct commit · @Nestor Colt

**Type the restore commands, mark two elapsed bounds and list the proof legs' download**

This change adds explicit type annotations to the restore commands and introduces two elapsed-time boundary markers so timing can be tracked more precisely during restore operations. It also lists out the download steps for each proof leg individually instead of handling them generically, making it easier to see and debug exactly what is being fetched at each stage. These adjustments improve clarity, maintainability, and traceability of the restore process without changing its overall behavior, reducing the chance of subtle bugs going unnoticed during future updates.

### 2026-12-22 · d32443630580 · direct commit · @Nestor Colt

**Name both uses of a full Tests dispatch on the mutation gate page**

I've updated the mutation gate page so that both places where a full Tests dispatch is triggered are now clearly named, making it easier to identify and trace these calls in the code. This small change improves readability and maintainability without altering any functional behavior, helping future debugging or auditing of test dispatch logic go more smoothly.

### 2026-12-22 · 5b8a0e78dc80 · direct commit · @Nestor Colt

**Fold the changelog fragments of the landing into one**

I merged the separate changelog fragments related to this landing into a single consolidated entry. Previously these were split across multiple small files, which made the release notes harder to scan and maintained redundant or fragmented descriptions of the same change. Combining them into one fragment keeps the changelog cleaner and easier to review, with no functional impact on the codebase itself—this is purely a documentation and release-notes housekeeping change.

### 2026-12-22 · c5475f185aa8 · direct commit · @Nestor Colt

**Grade each leg of a tests proof by its newest attempt**

This change updates how proof grading works so that each leg of a test's proof is now evaluated using its most recent attempt rather than an earlier or stale submission. Previously, grading could reference outdated attempts, leading to inaccurate or inconsistent results when users resubmitted work. By ensuring the newest attempt is always used, the grading process stays accurate and up to date, giving users fair credit for their latest efforts and preventing confusion or disputes over outdated scores.

### 2026-12-22 · 116d229598f2 · direct commit · @Nestor Colt

**Leave empty names out of the newest rows and keep archived lives in order of generation**

This change ensures that rows with blank or missing names are excluded from the "newest" listing, so the display only shows meaningful entries instead of empty placeholders cluttering the view. It also fixes the ordering of archived lives so they remain sorted by their generation number rather than appearing out of sequence, making historical records easier to read and trust. Together these fixes improve data presentation accuracy without changing underlying storage, reducing confusion for anyone reviewing recent activity or past archives.

### 2026-12-22 · ff8cd923234f · direct commit · @Nestor Colt

**Name the agents the Langfuse summary asks for in its test**

This change updates the Langfuse summary test so it explicitly names the agents being requested rather than relying on generic or implicit references. By making the test assertions specific to named agents, it becomes clearer which agent's behavior or output is being validated, reducing ambiguity and making failures easier to diagnose. This matters because as more agents are added, vague test expectations can mask regressions or make it harder to pinpoint which agent's summary logic broke, so naming them directly improves test reliability and maintainability going forward.

### 2026-12-22 · 3b603c8e7fce · direct commit · @Nestor Colt

**Read the execution archive whole only where all of it is needed, and the step records from the cursor on**

This change updates how the execution archive is accessed: rather than always loading the entire archive, it now reads the full archive only in cases where complete data is genuinely required, and otherwise streams step records starting from the current cursor position. This reduces unnecessary memory usage and processing overhead, especially for large execution histories, and speeds up operations that only need recent or incremental progress rather than the whole history.

### 2026-12-22 · ce46dd8197c0 · direct commit · @Nestor Colt

**Fold the changelog fragments of the two added heads into the landing's**

I've merged the changelog entries for the two newly added heads into the main landing changelog fragment instead of keeping them as separate files. This cleans up the release notes so they read as one cohesive entry rather than three fragmented pieces, making it easier for users to understand what changed in this release without needing to piece together multiple scattered notes.

### 2026-12-22 · 02bdc0a43987 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch that lands**

This change simply renames a changelog fragment file to match the name of the branch it's being merged from, rather than altering any actual content or code. It's a small housekeeping update that makes it easier to trace which branch introduced a given changelog entry, improving clarity and consistency in the project's change history without affecting functionality.

### 2026-12-22 · 6920f5cc764e · direct commit · @Nestor Colt

**Drop a replaced head's lab jobs 400 a transaction**

When a pipeline head is replaced, we now clean up that head's lab jobs in batches of 400 per transaction instead of trying to delete them all at once. This avoids overly large transactions that can time out or strain the database when a head has a lot of associated jobs, making the cleanup process more reliable and less likely to fail under load.

### 2026-12-22 · 9fcd61a6cec6 · direct commit · @Nestor Colt

**Give the launch slots of the counting tests a life longer than a slow runner takes**

This change increases the timeout values on the counting tests so their launch windows outlast even a slow test runner, preventing intermittent failures caused by tests being killed or timing out before they can finish executing. It matters because flaky, timing-related failures erode confidence in the test suite and waste developer time chasing false negatives; by giving these tests more breathing room, we ensure they only fail when there's an actual problem with the code, not because the environment was momentarily slower than expected.

### 2026-12-22 · 04f1fa1a71dd · direct commit · @Nestor Colt

**Export the history a retirement makes while the snapshot is read**

This change makes the history entry generated during a retirement's snapshot read process exportable rather than keeping it internal-only. In practice, this means downstream consumers or reporting tools can now access and reference the audit trail of what happened when the snapshot was read, improving traceability and making it easier to debug or verify retirement operations without needing to dig into internal implementation details.

### 2026-12-22 · ba2d1afb009e · direct commit · @Nestor Colt

**Name the changelog fragment after the landing branch**

This change renames the changelog fragment file so its name matches the target landing branch, keeping fragment naming consistent with our convention and avoiding confusion or filename clashes when multiple fragments are merged across branches. It's purely a rename with no content changes, so it doesn't affect functionality, but it keeps our changelog tooling and release notes generation working predictably when pulling fragments together.

### 2026-12-22 · 587714b40be4 · direct commit · @Nestor Colt

**Read the registry and the history of a snapshot at one moment**

This change ensures that when a snapshot is read, both its registry data and its history are captured consistently at the same point in time, rather than potentially being read at slightly different moments. This prevents subtle inconsistencies or race conditions where the registry and history could drift out of sync due to concurrent updates, giving more reliable and predictable snapshot reads across the system.

### 2026-12-22 · 612bcdcb5619 · direct commit · @Nestor Colt

**Check that the delivery was closed while the dump ran**

This change adds a check to confirm that the delivery was properly closed while the dump process was running, rather than assuming it completed successfully. It matters because without this verification, a dump could finish while the underlying delivery was left open or in an inconsistent state, potentially leading to corrupted or incomplete data being treated as valid output. This extra safeguard helps catch that failure mode early, making the dump process more reliable and trustworthy.

### 2026-12-22 · bad4770afac5 · direct commit · @Nestor Colt

**Dump each inbox address in a step of its own and read a launch slot's reports with its rows**

This change splits the inbox address dump into its own individual step rather than lumping it in with other processing, making it easier to track and diagnose issues with specific addresses. It also updates how a launch slot's reports are read so they now pull directly from their associated rows, improving accuracy and consistency when reviewing report data tied to each launch slot.

### 2026-12-22 · d6fbab675054 · direct commit · @Nestor Colt

**Fold the two changelog fragments of the landing into one**

This change consolidates two separate changelog entries that both described the same landing-related update into a single, unified fragment. Rather than having duplicate or fragmented notes about the same change scattered across two files, everything is now combined into one clear entry. This keeps the changelog cleaner and easier to read, avoids redundancy, and ensures users reviewing release notes see one coherent description instead of two overlapping pieces covering the same underlying work.

### 2026-12-22 · 5e815dbc1e82 · direct commit · @Nestor Colt

**Read a hive's records without the direct get, and repeat the longer inbox tests on records in shares**

This change updates how a hive's records are accessed internally, switching away from a direct get-based lookup to a safer retrieval path, which reduces the risk of errors when records are missing or structured differently than expected. It also extends the existing longer inbox test suite so the same scenarios are now run against records stored in shares, not just the primary hive, giving broader coverage and more confidence that shared records behave consistently with the main dataset.

### 2026-12-22 · 5e3b8d7b6144 · direct commit · @Nestor Colt

**Name the right a step lacks also when the refused message is in the middle of it**

This fix corrects how missing permission names are identified when a step is refused partway through its execution rather than right at the start. Previously, if the rejection message appeared in the middle of a step's output, the system failed to correctly name which right was lacking, making it harder to diagnose permission issues. Now the detection logic properly scans for the refusal regardless of its position, ensuring accurate and consistent error reporting so operators can quickly identify and resolve missing permissions without confusion.

### 2026-12-22 · 064a2598c66f · direct commit · @Nestor Colt

**Read one large listing at a time on a connection**

This change ensures that only one large directory listing is processed at a time per connection, preventing multiple big requests from overlapping and competing for resources. Previously, simultaneous large listings could strain memory or bandwidth and cause inconsistent performance. By serializing these heavy operations per connection, the system behaves more predictably under load, reduces the risk of timeouts or resource exhaustion, and improves overall stability when clients request large directory contents.

### 2026-12-22 · 39a147f7e390 · direct commit · @Nestor Colt

**Read a range of a long value without the rest of it**

This change adds support for reading just a subset of bits from a long value instead of requiring the entire value to be decoded. It matters because it avoids unnecessary processing when only a portion of the data is needed, improving efficiency for cases where callers only care about specific bit ranges within a larger long field, rather than parsing and discarding the full value every time.

### 2026-12-22 · 0301f245dfda · direct commit · @Nestor Colt

**Name the changelog fragment of the landing after its branch**

This change simply renames the changelog fragment file to match the name of its originating branch, making it easier to trace which branch introduced a given changelog entry and keeping our change history organized. No functional code is affected—it's purely a housekeeping update to improve maintainability and consistency across changelog fragments, with no insertions or deletions beyond the rename itself.

### 2026-12-22 · 3cfb6ddc7266 · direct commit · @Nestor Colt

**Test a fenced row that changes while a restore replaces the document in pages**

This change adds a test that verifies editing works correctly when a row is fenced (locked for concurrent editing) at the same time a restore operation swaps out the underlying document across its paginated storage. It matters because restores and live edits can overlap in real usage, and without this coverage we wouldn't catch regressions where a fenced row's protection is lost or corrupted when the document it belongs to is replaced mid-operation, which could lead to silent data loss or conflicting writes.

### 2026-12-22 · 2c9edf5ee207 · direct commit · @Nestor Colt

**Page the restore's scans and write exported keys through one function**

This change updates the restore process so that scans are now paged in manageable batches instead of being pulled all at once, and exported keys are written through a single consolidated function rather than scattered logic. This reduces memory pressure and database load during large restores, and centralizing the key-writing logic makes the code easier to maintain, test, and reason about, lowering the risk of inconsistent or duplicated writes going forward.

### 2026-12-22 · afff5e09f4ae · direct commit · @Nestor Colt

**Restore a swarm in parts under a lease when its keys live in NATS records**

This update changes how a swarm is restored when its keys are stored in NATS records rather than loaded directly: instead of recreating it all at once, the swarm is rebuilt incrementally, piece by piece, under a lease. This matters because it avoids holding everything in memory simultaneously and ties the restored state to lease-based lifecycle management, making recovery safer, more memory-efficient, and consistent with how other leased resources are handled in the system.

### 2026-12-22 · e3954091fcae · direct commit · @Nestor Colt

**Name the changelog fragment after the branch that lands**

This change renamed the changelog fragment file so its filename matches the branch that's actually landing, keeping the changelog history clear and traceable back to the correct source branch. It's a simple rename with no content changes, but it matters because mismatched fragment names can cause confusion later when reviewing release notes or tracing which branch introduced a given change.

### 2026-12-22 · 8a3ed44a0bd8 · direct commit · @Nestor Colt

**Keep the stores of the tests' NATS servers in memory**

This change switches the NATS servers used in our test suite to run with in-memory storage instead of writing data to disk. It makes the test suite faster and avoids leaving behind leftover files or directories on disk after tests run, which previously could clutter the filesystem or cause flaky failures if cleanup didn't happen properly. Since tests don't need durability, memory-backed stores are a better fit and keep test runs cleaner and more reproducible across environments.

### 2026-12-22 · 24c3e6ba12b3 · direct commit · @Nestor Colt

**Compare the shown log of a failed NATS test server by its lines**

This change updates how we verify the output of a failed NATS test server during testing. Instead of comparing the entire log as one block of text, we now compare it line by line. This makes test failures easier to diagnose, since differences show up per line rather than as one large mismatched string, and it reduces false failures caused by minor formatting or whitespace differences that don't affect the actual content.

### 2026-12-22 · b6f56529d860 · direct commit · @Nestor Colt

**Show a test NATS server's log when it fails to start and change a taken port once**

This update improves the reliability of tests that rely on spinning up a temporary NATS server. When the test server fails to start, its log output is now captured and surfaced, making it far easier to diagnose the cause instead of guessing from a bare failure. Additionally, if the chosen port is already in use, the code now retries once with a different port rather than failing outright, reducing flaky test failures caused by port collisions in CI or local environments.

### 2026-12-22 · 2d504297c6a4 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch that lands**

This change simply renames the changelog fragment file so its name matches the branch that's actually landing the fix, with no content or logic changes involved—just a one-file rename affecting zero insertions and zero deletions. This matters for keeping our release notes tooling and history accurate and traceable, ensuring the fragment is correctly associated with the right branch when changelogs are compiled, avoiding confusion for anyone auditing what landed where.

### 2026-12-22 · b37f7643f560 · direct commit · @Nestor Colt

**Ask the running session for the hook in the test of the records limit**

I updated the test that checks the records limit so it now retrieves the hook from the currently running session instead of relying on a separately referenced or stale hook instance. This ensures the test exercises the actual hook being used during execution, making it more accurate and reliable, and avoiding false positives or negatives that could arise from testing against a mismatched or outdated hook reference.

### 2026-12-22 · ebe288091147 · direct commit · @Nestor Colt

**Give the tests on NATS records 180 seconds each**

I increased the timeout for the NATS record tests to 180 seconds each, since they were previously running without enough time allotted and risked being marked as failed or flaky due to slow network or processing conditions. This change touches six files, mostly adjusting test configuration and setup, ensuring these tests have a more realistic window to complete successfully. It matters because unreliable test timing can mask real issues or cause false failures, undermining confidence in our CI pipeline and slowing down development when tests need to be rerun unnecessarily.

### 2026-12-22 · 8e047cbb1265 · direct commit · @Nestor Colt

**Type the pinned limit and load the fake Redis only inside the limit tests**

This change adds a type annotation to the pinned limit value so type checking stays accurate, and moves the fake Redis setup so it only loads within the limit-related tests rather than globally. This keeps test scope tighter and avoids unnecessarily initializing a fake Redis instance for tests that don't need it, improving clarity and reducing the chance of unrelated tests being affected by that setup.

### 2026-12-22 · 70f7c98354d1 · direct commit · @Nestor Colt

**Hold every session to the compact limit of its own swarm, running sessions included**

This change ensures that session compaction limits are enforced per swarm, applying consistently to all sessions in that swarm, including ones already running rather than only newly started ones. Previously, running sessions could bypass their swarm's compact limit, allowing inconsistent memory or context usage across a swarm. Now every session, old or new, is held to the same limit, preventing runaway resource use and keeping behavior predictable and fair across the whole swarm regardless of when a session started.

## v2.17.1567 · 2026-12-22

### 2026-12-22 · d8af492609f9 · direct commit · @Nestor Colt

**Check every half hour that a swarm's tasks are really finished**

This change adds a recurring check every half hour that verifies a swarm's tasks have actually completed, rather than trusting a single status update. It guards against cases where a task is reported as finished but is actually stuck, stalled, or failed silently, which could otherwise leave the system in an inconsistent state or cause downstream steps to run on incomplete work. By periodically re-validating task completion, the system becomes more resilient to missed or delayed status events.

### 2026-12-22 · 8fdf14c24fb4 · direct commit · @Nestor Colt

**Name the errors the limit step of the prompt hook catches and fold the expert mark into the refusal**

This change updates the limit-checking step in the prompt hook so that when a request is blocked, the error message explicitly names the specific errors that triggered the limit, rather than a generic notice. It also folds the expert designation into the refusal text itself, so the response makes clear which expert's limits were hit. This gives users clearer, more actionable feedback when a request is refused, making it easier to understand why and adjust accordingly.

### 2026-12-22 · 93d9df2213d7 · direct commit · @Nestor Colt

**Run the parser's refusal of a word that is no clock time in its tests**

I've added a test case confirming the parser correctly rejects a word that isn't a valid clock time, instead of just assuming that behavior worked. This closes a gap in our test coverage, ensuring that invalid time inputs are properly caught and rejected rather than silently accepted or mishandled, which protects against regressions if the parsing logic changes later.

## v2.17.1566 · 2026-12-22

### 2026-12-22 · 3d95e0dfa892 · direct commit · @Nestor Colt

**Type the keep going step's log call**

This change adds proper typing to the log call within the "keep going" step, which previously lacked explicit type annotations. By ensuring the log call is correctly typed, we reduce the risk of runtime errors and improve code clarity, making it easier for developers to understand expected inputs and outputs. This small but important fix enhances the maintainability of the codebase and supports better tooling support, such as type checking and autocompletion, ultimately leading to a more robust and reliable system.

### 2026-12-22 · 93ee003f1582 · direct commit · @Nestor Colt

**Move the keep going step out of the hook manager, which is at its line limit**

I relocated the "keep going" step logic out of the hook manager and into its own module, since the hook manager file had hit its line limit and couldn't accommodate further additions cleanly. This is a non-functional refactor focused on code organization—behavior stays the same, but the hook manager is now leaner and easier to maintain, leaving room for future changes without immediately bumping against size constraints again.

### 2026-12-22 · 0c65c5fe30f0 · direct commit · @Nestor Colt

**Give the keep going tests real agent names and a tick whose steps are all due**

This change updates the "keep going" tests to use realistic agent names instead of placeholder values and adjusts the test tick so that all its scheduled steps are actually due to run. This matters because the previous setup risked masking bugs or giving false confidence, since steps that weren't due wouldn't exercise the logic the tests are meant to verify. With real names and a fully-due tick, the tests more accurately reflect production behavior, making failures easier to interpret and increasing confidence that the "keep going" functionality truly works as intended.

### 2026-12-22 · 603179a3b351 · direct commit · @Nestor Colt

**Keep a handoff meant for another agent from ordering the master's own**

This change fixes a bug where a handoff command intended for a different agent could mistakenly trigger the master's own order processing. Previously, the master was not properly checking the target of incoming handoff messages, so it could act on instructions meant for another agent. Now it verifies the recipient before executing any handoff-related logic, preventing cross-talk between agents and ensuring each instruction only affects its intended target. This matters because it avoids unpredictable behavior and potential conflicts when multiple agents are coordinating handoffs simultaneously.

### 2026-12-22 · af77ebbb64af · direct commit · @Nestor Colt

**Keep a delivery that closes its own tag and an unreadable state from lifting the limit**

This update fixes two edge cases where the throttling limit on deliveries could be bypassed. Previously, a delivery that both opened and closed its own tag in a single pass could slip through without being counted, and deliveries left in an unreadable or indeterminate state weren't being blocked from going out either. Now both scenarios are properly caught and held back, ensuring the rate limit is consistently enforced and preventing unexpected bursts of deliveries from sneaking past the intended throttle.

### 2026-12-22 · 37efce2c5b2e · direct commit · @Nestor Colt

**Lift a master's context limit on the operator's typed keep going until his handoff order**

This change raises the context limit for a master session so it can keep working continuously in response to the operator's typed "keep going" instruction, rather than stalling or stopping early, right up until the operator explicitly issues a handoff order. It matters because it prevents premature interruptions during extended tasks, letting the operator stay in control of when a session actually ends instead of being forced into breaks by an arbitrary context ceiling.

### 2026-12-22 · dc7b71cd2c66 · direct commit · @Nestor Colt

**Let a late master hand off, leave a broken limit file out, close only on a later commit**

This change fixes a race condition where a master process finishing late could still properly hand off control instead of causing errors, and ensures a malformed or incomplete limit file is simply skipped rather than breaking the run. It also delays closing resources until a later, more appropriate commit point, preventing premature closure. Together these fixes make multi-process coordination more reliable and reduce the chance of crashes or inconsistent state when timing between processes doesn't line up exactly as expected.

### 2026-12-22 · 020158fe690b · direct commit · @Nestor Colt

**Name the seat limits command and the master's order limit guard in the reference pages**

This update adds two reference page entries documenting the seat limits command and the guard that enforces the master's order limit. It gives operators clear, discoverable documentation for how seat capacity is checked and how the system prevents the master account from exceeding its configured order limit, making it easier to troubleshoot order rejections or seat allocation issues without digging through source code.

### 2026-12-22 · faddb118b9fc · direct commit · @Nestor Colt

**Keep the operator's typed time limits in code and refuse a late master its builders**

This update preserves your configured time limits exactly as typed, storing them in code rather than reformatting or rounding them, so what you set is what actually takes effect. It also adds a safeguard that rejects a master connection arriving too late and prevents it from acquiring builders, avoiding situations where a stale or delayed master could still grab resources after its window has passed. Together these changes make scheduling behavior more predictable and prevent subtle timing bugs from affecting build allocation across the system.

### 2026-12-22 · d4a26520a622 · direct commit · @Nestor Colt

**Read a time limit out of the operator's typed words**

This update adds the ability to parse a time limit directly from your natural language input rather than requiring a separate field or fixed format. When you type something like "finish in 30 minutes" or "within 2 hours," the system now recognizes that phrase and converts it into an actual time constraint it can enforce. This matters because it makes setting deadlines more intuitive and reduces friction, letting you specify limits conversationally instead of learning a special syntax.

### 2026-12-22 · 75b273a03057 · direct commit · @Nestor Colt

**Hold the operator's typed words of the last day in a master's brief and opening prompt**

This update keeps a rolling log of everything you've typed over the past day and feeds it directly into the master's briefing and opening prompt, so each new session starts with real context about what you've recently been working on or discussing. Instead of starting cold, the assistant now has a memory of your last day's input baked into its initial framing, making responses feel more continuous and relevant without you needing to repeat yourself.

### 2026-12-22 · 1abbd4c82b1c · direct commit · @Nestor Colt

**Name the hub's record sweep on the deployment modes page**

I've updated the deployment modes page to give an explicit name to the hub's record sweep process rather than leaving it unlabeled. This makes the documentation clearer when referencing this specific cleanup operation, so anyone reading about how the hub manages stale or outdated records can identify the sweep by name instead of a generic description, improving consistency when it's referenced elsewhere in the docs or support conversations.

### 2026-12-22 · 017b6db5fb4f · direct commit · @Nestor Colt

**Name the landing's changelog fragment after its branch**

This change simply renames the changelog fragment file to match its branch name, making it easier to trace which fragment corresponds to which landing or feature branch when reviewing release history. There's no functional code change involved (0 insertions, 0 deletions across the diff stat), so it has no effect on behavior, only on organization and future maintainability of the changelog.

### 2026-12-22 · aa4367003f4a · direct commit · @Nestor Colt

**Repeat the lab queue's longer test files on records in shares**

This change updates the lab queue so that the longer test files are now repeated when processing records held in shares, rather than being run only once as before. This matters because shared records previously got less thorough test coverage than intended, risking missed issues; repeating the longer tests ensures consistent, reliable validation across all records regardless of whether they live in shares, improving overall test coverage and confidence in results.

### 2026-12-22 · 2bce328c3549 · direct commit · @Nestor Colt

**Repeat the longer inbox tests on records in shares**

This change refactors the longer inbox tests so they now also run against records stored in shares, not just the primary inbox, giving us broader test coverage without duplicating test logic. By generalizing the test setup, we ensure that sharing-related code paths are exercised by the same thorough checks already applied to regular inbox records, helping catch regressions in shared record handling earlier and keeping the two scenarios consistent as the inbox logic evolves.

### 2026-12-22 · 70b7019ab234 · direct commit · @Nestor Colt

**Read large records whole, sweep their old parts and keep the login keys apart in NATS**

This update changes how large records are stored and read in NATS: instead of reconstructing them piece by piece, they're now read whole, and leftover fragments from previous writes are automatically swept away to prevent stale data buildup. Additionally, login keys are now stored separately from regular record data, improving isolation and reducing the risk of key exposure or accidental overwrites. Together these changes improve reliability for large payloads and strengthen the security boundary around authentication material.

## v2.17.1565 · 2026-12-22

### 2026-12-22 · 884ce5ded258 · direct commit · @Nestor Colt

**Read the old and the new session's process in two statements in the pane proof**

This change fixes a subtle bug in the pane logic where the old and new session's process were being read incorrectly, likely in a single combined statement that could capture stale or incorrect state. By splitting this into two separate statements, we ensure each session's process is read independently and accurately, which matters because pane proofs rely on correctly comparing before-and-after states; any mix-up here could lead to false verification results or missed edge cases when sessions transition.

### 2026-12-22 · a2d548d52857 · direct commit · @Nestor Colt

**Fold the four changelog fragments of the landing into one**

I merged four separate changelog fragments describing the landing feature into a single consolidated entry. This cleans up redundant notes that were tracking the same change piecemeal, making the release notes easier to read and maintain going forward. No functional code was touched—just documentation housekeeping to keep the changelog tidy before the next release is cut.

### 2026-12-22 · 5f8e63c0294f · direct commit · @Nestor Colt

**Let the lab's lease poll on NATS records read the order once, take turns and skip jobs just taken**

This update refines how the lab's lease system polls NATS job records: instead of repeatedly re-reading the order list on every pass, it now reads the order once per polling cycle, then has workers take turns picking jobs in that fixed sequence while skipping any job another worker has just claimed. This reduces redundant reads, prevents duplicate pickups under concurrent polling, and makes job distribution fairer and more predictable across workers, improving overall throughput and reliability of the lease system.

### 2026-12-22 · 520270cf0d21 · direct commit · @Nestor Colt

**Read a hive member's records by message get and a consumer, not a direct get**

This change updates how a hive member's records are retrieved, switching from a direct get call to using a message get paired with a consumer instead. This approach makes the retrieval process more consistent with the rest of the messaging-based architecture, improves flexibility in handling the returned data, and reduces tight coupling between components. It touches four files with a modest set of additions and removals, keeping the change focused and low-risk while improving maintainability going forward.

### 2026-12-22 · e396679bc342 · direct commit · @Nestor Colt

**Name no private repository in the automation VM changelog fragment**

This change updates the changelog fragment for the automation VM feature to remove a reference to a private repository name, replacing it with more generic wording. It matters because changelog entries are public-facing documentation, and naming an internal or private repo could expose information that shouldn't be shared externally or create confusion for users without access to that repository.

### 2026-12-22 · d5953710d542 · direct commit · @Nestor Colt

**Merge a green automation VM raise first and keep an older one while its gate runs**

This change adjusts how automation runs are merged when multiple updates are in flight: a newer run that is already green gets merged ahead of others, while an older run that still has its validation gate actively running is preserved rather than discarded. This prevents premature loss of an in-progress check and ensures that ready, passing changes land sooner, reducing wasted CI cycles and avoiding race conditions where a valid update could be dropped before its gate completes.

### 2026-12-22 · 9d27ca99aed9 · direct commit · @Nestor Colt

**Describe an automation VM raise that is merged when green and kept while its gate runs**

This change updates the merge automation so that a VM resource raise is merged automatically once it passes its checks, and it stays merged as long as its validation gate continues running successfully afterward. This avoids unnecessary delays in applying VM capacity changes, while still allowing the system to catch and react if the ongoing gate check later fails, keeping the process both fast and safe.

### 2026-12-22 · caab9b77509c · direct commit · @Nestor Colt

**Repeat the longer test files on records in shares**

This change updates the longer test files used for shares so they repeat their recorded content instead of stopping after a single pass. Previously these tests could run short if the underlying recordings were brief, limiting how thoroughly extended scenarios were exercised. By looping the records, we ensure sustained test coverage over longer durations without needing larger recorded datasets, making it easier to validate behavior under prolonged conditions and catch issues that only surface over time.

### 2026-12-22 · 6bcf0ef99c2a · direct commit · @Nestor Colt

**Repeat only the receipt tests of the hosted ledger on records**

I've updated the ledger test suite so that only the receipt-related tests of the hosted ledger are repeated when running against records, instead of re-running the entire test set. This cuts down on redundant test execution time and avoids unnecessary load on the hosted ledger, while still ensuring the critical receipt-handling behavior is validated against the records data path on every run.

### 2026-12-22 · 52e3286b2b7a · direct commit · @Nestor Colt

**Fold the changelog fragments of the landing into one**

This change consolidates two separate changelog fragments into a single entry, since they both described related parts of the same landing. Combining them into one fragment removes redundancy and makes the changelog cleaner and easier to read when generating release notes, without altering what functionality was actually delivered.

### 2026-12-22 · 75353e070d63 · direct commit · @Nestor Colt

**Keep live rows beside the archive backlog, so its hashes stay split**

This change fixes how we handle the archive backlog so that currently active rows are kept separate from archived ones instead of being merged together, ensuring their hashes remain distinct and don't collide. It matters because mixing live and archived data into one set could cause incorrect deduplication or comparison results, leading to subtle bugs where active records are mistakenly treated as already archived or vice versa, undermining data integrity in the archiving process.

### 2026-12-22 · 984b6ada4518 · direct commit · @Nestor Colt

**Archive stale executions in pages and answer a step called through the store port**

This update changes how stale workflow executions are cleaned up by processing them in pages rather than all at once, preventing slowdowns or memory issues when there's a large backlog to archive. It also fixes a bug where a step invoked through the store port wasn't returning its result, ensuring answers are properly delivered back to callers in that flow. Together these changes improve the reliability and performance of execution handling without altering the overall workflow behavior users depend on.

### 2026-12-22 · 59b56cd03075 · direct commit · @Nestor Colt

**Test a large archive backlog and a step called through the store port**

This change adds new test coverage for two scenarios: handling a large backlog of archives and verifying that a step invoked through the store port behaves correctly. By adding these tests, we increase confidence that the system can reliably process substantial volumes of archived data without errors and that the store port integration properly triggers downstream steps as expected. This matters because it helps catch regressions early, particularly around performance under load and correctness of the store-port interaction, reducing the risk of subtle bugs slipping into production as the codebase evolves.

### 2026-12-22 · ca7270460b0e · direct commit · @Nestor Colt

**Fold the race tests' changelog fragment into the landing's**

This change consolidates two separate changelog fragments into one, merging the note about race tests into the existing landing fragment rather than keeping them as distinct entries. It matters because it keeps the changelog clean and avoids redundant or fragmented entries describing related work, making the release notes easier to read and maintain going forward.

### 2026-12-22 · 373db81c9bc6 · direct commit · @Nestor Colt

**Test the store's steps against a change between their read and their commit**

This change adds tests that verify how the store's steps behave when the underlying data changes between a read operation and the subsequent commit, a scenario that can happen under concurrent access. By exercising this edge case directly, we gain confidence that the store correctly detects or handles such conflicts rather than silently committing stale or inconsistent data, which protects data integrity and helps catch regressions early in future changes to the commit logic.

### 2026-12-22 · ea62c1eb4c8e · direct commit · @Nestor Colt

**Fold the three changelog fragments of the landing into one**

I merged the three separate changelog fragments related to the recent landing into a single consolidated entry. This cleans up the changelog history by removing duplicate or fragmented notes that described the same change, making the release notes easier to read and maintain. No functional code was touched—just documentation housekeeping to keep the changelog tidy and accurate for future reference.

### 2026-12-22 · 0ab7741c860d · direct commit · @Nestor Colt

**Reserve a launch slot on records without starting over at each heartbeat**

This change introduces a mechanism to reserve a launch slot on a record once, rather than re-attempting that reservation on every heartbeat cycle. Previously, each heartbeat could redundantly retry the reservation logic, which wasted effort and could cause inconsistent behavior if conditions changed between checks. Now, once a slot is secured, the system remembers that state and skips redoing the work on subsequent heartbeats, making the launch process more efficient and predictable, especially under frequent heartbeat intervals or high record volume.

### 2026-12-22 · 1f67a6b595f2 · direct commit · @Nestor Colt

**Test a launch slot reservation beside heartbeats**

This change adds a test that exercises launch slot reservation logic alongside the existing heartbeat handling, confirming the two behaviors work correctly together rather than in isolation. It strengthens our coverage around a scenario where a reservation could be requested at the same time heartbeats are being processed, catching edge cases that might otherwise slip through if these paths were only tested separately. This reduces the risk of subtle bugs around timing or resource contention reaching production, giving more confidence that slot reservations behave reliably under realistic concurrent conditions involving heartbeat activity.

### 2026-12-22 · 6d4cc8956ba5 · direct commit · @Nestor Colt

**Load no Redis when the ledger receipts tests are imported**

This change ensures Redis is not loaded when the ledger receipts tests are imported, preventing unnecessary dependencies or connections from being initialized during test setup. It matters because it keeps the test suite isolated and faster, avoiding failures or slowdowns caused by Redis being unavailable or unconfigured in the test environment, and reduces the risk of unintended side effects between unrelated test modules.

### 2026-12-22 · b79e5afd3290 · direct commit · @Nestor Colt

**Keep ledger receipts in one step on Redis and on NATS records**

This change updates the ledger process so that receipts are written to Redis and recorded on NATS in a single, consistent step rather than as separate operations. This matters because splitting the writes risked leaving the two stores out of sync if one update succeeded while the other failed or lagged, which could cause confusing discrepancies when reconciling transaction history. Combining them ensures receipts are always reliably persisted together, improving data consistency and reducing the chance of hard-to-diagnose errors in downstream reporting or auditing.

### 2026-12-22 · 44a60eecf734 · direct commit · @Nestor Colt

**Run the retirement tests that need the atomic state store on records too**

I've updated the test configuration so that the retirement tests requiring the atomic state store now also run against record-based storage, not just the original setup. Previously these tests were skipped for records, leaving a gap in coverage. By removing the restrictive conditions, we ensure retirement logic is validated consistently across both storage backends, reducing the risk of record-specific bugs slipping through undetected.

### 2026-12-22 · 3f88ce51f90f · direct commit · @Nestor Colt

**Give the dump test's key names their plain type**

I updated the dump test's key names to use their plain, unqualified type instead of a wrapped or decorated version. This keeps the test's expectations consistent with how keys are actually represented elsewhere, reducing the risk of false failures or mismatches caused by unnecessary type wrapping. It's a small, low-risk cleanup that improves clarity and correctness of the test without affecting any runtime behavior.

### 2026-12-22 · 6bda64f12aa2 · direct commit · @Nestor Colt

**Leave tests of the atomic state store out of the store's run on records**

This change adjusts the test suite so that the atomic state store's own tests no longer run as part of the generic store test harness applied to records. Previously, running the shared record-based tests against the atomic store pulled in overlapping or irrelevant checks, which could cause confusing failures or redundant test execution. By excluding them, the test run for records stays focused and faster, while the atomic store retains its dedicated tests elsewhere, improving clarity and reliability of the overall test suite.

### 2026-12-22 · 5e66b16001fa · direct commit · @Nestor Colt

**Keep the snapshot dump beside its batches and compare it on both stores**

This change relocates the snapshot dump file so it's stored alongside its corresponding batch data rather than in a separate location, making it easier to keep related data together and reducing the chance of mismatches. It also updates the comparison logic so snapshot dumps are checked consistently across both stores, ensuring that verification catches discrepancies regardless of which store is being inspected. Together these fixes improve the reliability of snapshot validation and make the on-disk layout easier to reason about during debugging or audits.

### 2026-12-22 · 6ec8dd505d64 · direct commit · @Nestor Colt

**Retire a row and dump keys in steps on Redis and on NATS records**

This change adds the ability to retire a row by removing its keys from both Redis and NATS in controlled, stepwise batches rather than all at once. It matters because large bulk deletions can strain memory and I/O, causing latency spikes or timeouts; by breaking the dump into steps, we reduce load on the system, make retirement safer to run during normal operation, and lower the risk of disruption when cleaning up stale records.

### 2026-12-22 · 80a2b4275d57 · direct commit · @Nestor Colt

**Read a repository's open pull requests one by one, which the webhook's NATS login may do**

This change updates the webhook's NATS login process to read a repository's open pull requests one at a time instead of all at once, improving how we handle incoming pull request data. By processing them individually, we reduce memory overhead and avoid potential bottlenecks when a repository has a large number of open pull requests. This adjustment touches four files with a small set of additions, ensuring the login flow remains efficient and reliable as repositories scale in activity, while keeping the existing webhook behavior intact for downstream consumers.

### 2026-12-22 · 308d06fd21bb · direct commit · @Nestor Colt

**Fold the two changelog fragments of the landing into one**

I merged two separate changelog fragments describing the same landing into a single entry. Previously the change was recorded as two disconnected notes, which was redundant and made the changelog harder to read. Now there's one consolidated fragment covering the change, keeping the release notes cleaner and easier to review without losing any information.

### 2026-12-22 · 3166d163b05b · direct commit · @Nestor Colt

**Change the lab's queue in steps on Redis and on NATS records, and enqueue 400 units a pipeline**

This change updates how lab queue entries are written to Redis and tracked via NATS by processing them in batches of 400 per pipeline instead of pushing records one at a time, which cuts down on round-trips and keeps memory usage predictable during large enqueue operations. It matters because as queue volume grows, batching makes enqueueing noticeably faster and more reliable, reducing the risk of timeouts or connection strain on Redis and keeping the NATS records in sync with what's actually queued.

### 2026-12-22 · 857bdd6b5202 · direct commit · @Nestor Colt

**Let every login that reads the record buckets confirm what it got, and none ask about their consumers**

This change adds confirmation checks to every login path that reads from the record buckets, so each one now verifies it actually received valid data instead of silently trusting an empty or malformed result. It also removes the practice of individual logins querying for their own consumers, since that responsibility doesn't belong at that layer. Together these fixes reduce the risk of subtle data integrity bugs slipping through unnoticed and keep the login logic focused only on what it needs to handle.

### 2026-12-22 · d05a9426195f · direct commit · @Nestor Colt

**Prove a quick swarm handoff in real herdr panes without Redis**

This change adds a quick end-to-end check that lets you hand off a live swarm session between real herdr panes without relying on Redis as the coordination backend. It exercises the actual handoff path under realistic pane conditions, giving confidence that sessions can transfer cleanly even when Redis is unavailable or intentionally bypassed. This matters because it validates resilience and reduces risk of hidden dependencies on Redis for core handoff functionality, catching regressions before they reach production.

### 2026-12-22 · d4ce4ab9ddeb · direct commit · @Nestor Colt

**Record the release image cache feature without a ledger task**

This change updates how the release image cache feature is tracked internally, removing the requirement for it to be tied to a ledger task when recording its usage. Previously, this feature's activity may have been logged or audited through a task reference that doesn't accurately reflect its standalone nature. By decoupling it from the ledger task, the system now records this feature more accurately, reducing confusion in tracking and reporting, and better reflecting how the feature actually operates in practice.

### 2026-12-22 · 34565d4ce77b · direct commit · @Nestor Colt

**Save no build cache on a release image run, and fetch only main's commits to check the release**

This update prevents the CI pipeline from saving a Docker build cache whenever it runs against a release image, since that cache isn't needed afterward and only wastes storage and time. It also narrows the Git history fetch during release checks to pull just the commits from the main branch, rather than the full history, making the verification step faster and leaner while still giving us everything needed to confirm a release is accurate.

## v2.17.1564 · 2026-12-22

### 2026-12-22 · 3c919ddbe644 · direct commit · @Nestor Colt

**Fold the three changelog fragments of the landing into one**

Fold the three changelog fragments of the landing into one

### 2026-12-22 · 1dca54587a62 · direct commit · @Nestor Colt

**Record a refused launch in one step on Redis and on NATS records**

Record a refused launch in one step on Redis and on NATS records

### 2026-12-22 · 1498e6fc4294 · direct commit · @Nestor Colt

**Take and drop held keys in one step on Redis and on NATS records**

Take and drop held keys in one step on Redis and on NATS records

### 2026-12-22 · ec4d6acb4c37 · direct commit · @Nestor Colt

**Keep the atomic script out of the module the hive stores reach**

Keep the atomic script out of the module the hive stores reach

### 2026-12-22 · 9c13600f7541 · direct commit · @Nestor Colt

**Write a state document in one step on Redis and on NATS records**

Write a state document in one step on Redis and on NATS records

## v2.17.1563 · 2026-12-22

### 2026-12-22 · 793e61446c23 · direct commit · @Nestor Colt

**Name what counts as a registered account in the quick swarm manual**

I've updated the quick swarm manual to explicitly define what qualifies as a registered account, clearing up previous ambiguity. This matters because contributors and users following the manual need a precise, shared understanding of account registration criteria to correctly set up and manage swarm nodes, reducing confusion and potential misconfiguration when onboarding or troubleshooting account-related issues in the swarm.

### 2026-12-22 · 1d078e32aa2b · direct commit · @Nestor Colt

**Keep the routed start of a Codex quick seat, which reaches the ordinary login by itself**

This change keeps the routed startup path for a Codex quick seat intact so it reaches the ordinary login flow on its own, without needing extra manual steps or special-casing elsewhere. It's a small, focused fix touching eight files to tidy up how the seat initializes and hands off to the standard login, reducing the risk of quick seats getting stuck or bypassing normal authentication. This matters because it keeps quick seat behavior consistent with regular sessions, avoiding subtle access or routing bugs that could confuse users or operators relying on predictable login flow.

### 2026-12-22 · 533bc83bc777 · direct commit · @Nestor Colt

**Start a quick swarm without a registered account or a cron table**

This update lets you spin up a quick swarm immediately, without first needing a registered account or an existing cron schedule. Previously the system required those setup steps before any swarm could run, which added friction for ad-hoc or one-off tasks. Now the startup path has been relaxed across the relevant modules so a swarm can be launched on demand, making the tool more convenient for quick testing or exploratory use while leaving the full account and scheduling workflows available for recurring jobs.

## v2.17.1562 · 2026-12-22

### 2026-12-22 · 769e0972a68f · direct commit · @Nestor Colt

**Say what fence_key returns now that no script is registered**

This change updates the documentation for fence_key to reflect that it no longer relies on a registered script, clarifying exactly what value the function returns now. It matters because without this clarification, anyone reading or maintaining the code could be misled about the function's behavior after the script removal, risking confusion or incorrect assumptions during future debugging or feature work. The fix is small but improves code clarity and long-term maintainability.

### 2026-12-22 · 6cd45515cc14 · direct commit · @Nestor Colt

**Swap the night watch state in one step on Redis and on NATS records**

This change updates how the night watch state is toggled, making the swap happen in a single atomic step across both Redis and the NATS-backed records instead of updating them separately. This matters because previously there was a risk of the two stores drifting out of sync if one update succeeded while the other failed or lagged, potentially causing inconsistent state and subtle bugs. By combining the swap into one coordinated operation, the system now guarantees consistency between Redis and NATS, improving reliability and reducing the chance of hard-to-diagnose state mismatches in production.

### 2026-12-22 · 8254d9f335cc · direct commit · @Nestor Colt

**Append a quota sample in one step on Redis and on NATS records**

This change updates both the Redis and NATS record implementations so that appending a new quota sample now happens in a single atomic step instead of multiple separate operations. This reduces the chance of race conditions or partial updates when multiple clients write quota data concurrently, and it improves performance by cutting down on round trips to the store. The affected files include the core logic plus related tests, ensuring the new one-step append behaves consistently across both backends.

### 2026-12-22 · 9bd6aba23c28 · direct commit · @Nestor Colt

**Admit a launch in one step on Redis and on NATS records**

This change updates launch admission so that both the Redis and NATS records are written in a single step instead of separate, sequential writes. By combining these into one operation, we reduce the risk of the two stores falling out of sync if a failure occurs between writes, and we cut down on redundant round-trips. The result is more reliable launch tracking and slightly better performance, with no change to how launches are consumed downstream.

### 2026-12-22 · 6c4625995a49 · direct commit · @Nestor Colt

**Release an exit's claim in one step on Redis and on NATS records**

This change combines releasing an exit's claim across both Redis and NATS into a single, atomic-style operation instead of handling them separately. It matters because previously inconsistent or partial updates could leave Redis and NATS out of sync if one step failed or was interrupted, potentially causing stale claims or double-assignment of exits. Consolidating the release logic into one step improves reliability, simplifies the codebase, and reduces the risk of race conditions when exits are reclaimed or reassigned under load.

### 2026-12-22 · 98e47555ba23 · direct commit · @Nestor Colt

**Take a launch slot in one step on Redis and on NATS records**

This change updates how we reserve a launch slot so it happens in a single atomic step on both the Redis and NATS record stores, instead of separate read-then-write operations. That removes a window where two processes could race to claim the same slot, which previously risked double-booking or inconsistent state under concurrent load. Consolidating the logic also makes the two backends behave consistently and simplifies future maintenance, since slot allocation now follows one clear, safe pattern rather than diverging implementations per store.

### 2026-12-22 · 6da360b3057b · direct commit · @Nestor Colt

**Count a started life in one step on Redis and on NATS records**

This change updates how a started life gets counted, making it happen in a single atomic step across both Redis and NATS records instead of multiple separate updates. This matters because it removes the risk of the two stores drifting out of sync if a process crashes or a network hiccup occurs between steps, giving us more reliable life-count tracking and reducing the chance of double-counting or undercounting during high-traffic periods.

### 2026-12-22 · 8a325bc74154 · direct commit · @Nestor Colt

**Commit the swarm's fenced batch in one step on Redis and on NATS records**

This change updates how swarm batches are committed to storage, ensuring that the fenced batch is written atomically in a single step on both Redis and NATS-backed records, rather than in separate operations. This matters because it removes the risk of partial or inconsistent writes between the two backends if a failure occurs mid-commit, improving data integrity and reliability for swarm state tracking across the supported storage systems.

## v2.17.1561 · 2026-12-22

### 2026-12-22 · 98b5e017c4d7 · direct commit · @Nestor Colt

**Free a quick seat whose start was cut off**

This change fixes an issue where a quick seat booking could remain stuck as reserved if its start time was cut off or invalid, preventing it from ever being freed up for other users. Now the system detects this broken state and automatically releases the seat back into availability. This matters because previously affected seats would appear permanently occupied, reducing usable capacity and potentially causing confusion or booking conflicts for users trying to reserve a spot.

## v2.17.1560 · 2026-12-22

### 2026-12-22 · 538839d0d9e6 · direct commit · @Nestor Colt

**Reopen a quick seat's closed pane, and hand off without Redis outside a swarm**

This change fixes two related reliability issues: when a quick seat's pane had been closed, the system now reopens it instead of failing, ensuring sessions stay usable even after unexpected closures. It also updates the hand-off logic so that it no longer requires Redis unless actually running in a swarm setup, removing an unnecessary dependency for single-node deployments. Together these fixes make seat handling and session hand-offs more resilient and simplify operation for non-swarm environments, reducing avoidable errors and infrastructure requirements.

### 2026-12-22 · 5b79f8e46a4f · direct commit · @Nestor Colt

**Let the controller's and the ledger's NATS logins use the records of the swarm's Redis keys**

This change updates how the controller and ledger authenticate with NATS by having them pull their login credentials from records stored in the swarm's Redis keys instead of relying on separate, static configuration. This matters because it centralizes credential management, keeps logins in sync automatically as the swarm's Redis state changes, reduces the risk of mismatched or stale credentials across services, and simplifies future maintenance by making Redis the single source of truth for NATS access.

### 2026-12-22 · 5e0f70ec5c16 · direct commit · @Nestor Colt

**Write a lab grade anew when a save changes more than 900 of its fields**

This change updates how lab grades are saved: when an update touches more than 900 fields at once, the system now writes a brand-new grade record instead of patching the existing one. This avoids database errors or performance issues that occur when trying to update an excessive number of fields in a single operation, while still preserving grade history accurately. It makes large bulk grade edits more reliable without changing behavior for typical, smaller updates.

### 2026-12-22 · 4b8f8dc0f326 · direct commit · @Nestor Colt

**Drop, retire and retain the lab's jobs 400 a transaction**

This change updates how we handle the lab's "jobs 400" records by processing drops, retirements, and retentions all within a single transaction instead of separate operations. Wrapping these steps together ensures the database stays consistent if something fails partway through, preventing orphaned or mismatched records between the drop, retire, and retain actions. It also reduces the risk of partial updates during concurrent access, making the job lifecycle management more reliable and easier to reason about going forward.

## v2.17.1559 · 2026-12-22

### 2026-12-22 · e236ffecdd6a · direct commit · @Nestor Colt

**Name the changelog fragment after the branch it lands from**

This change simply renames the changelog fragment file so its filename matches the branch it originates from, making it easier to trace which branch introduced which entry. It's a small housekeeping fix touching only two files with minimal line changes, with no functional code impact, but it improves consistency and traceability in the changelog process going forward, helping maintainers and contributors quickly identify the source of each change when reviewing history or debugging release notes.

### 2026-12-22 · fd209427a081 · direct commit · @Nestor Colt

**Subscribe again once a second and only after a lost connection, and leave every other error to the caller**

This update changes the automatic resubscribe logic so it only kicks in after an actual lost connection, retrying once per second until it succeeds, instead of reacting to any error. All other errors are now passed back up to the caller to handle, rather than being silently retried internally. This makes error handling more predictable, avoids masking unrelated failures with retry loops, and ensures reconnection logic is reserved specifically for genuine connection drops.

### 2026-12-22 · 34b9e92c7da4 · direct commit · @Nestor Colt

**List the records by the names their leader holds, and end a long wait soon after a cut, a move or a sleep**

This change sorts the records listing by the leader's display name instead of its previous ordering, making it easier to find entries at a glance. It also fixes a responsiveness issue where the app would keep users waiting even after a cut, move, or sleep operation completed, ensuring these actions resolve the pending wait state promptly rather than leaving the UI or process hanging longer than necessary.

### 2026-12-22 · 471263e8d329 · direct commit · @Nestor Colt

**Test the records against lost and rewritten messages, a sleep no clock counts and a cut in a long wait**

This change hardens the system's reliability by adding tests that verify records survive scenarios where messages are lost or rewritten mid-flight, where a process sleeps through time untracked by any clock, and where a long-running wait gets interrupted partway through. These are edge cases that are easy to overlook but common in real-world distributed or asynchronous operation, so confirming correct behavior here reduces the risk of silent data corruption or stuck processes once deployed.

### 2026-12-22 · fdb99a6069d5 · direct commit · @Nestor Colt

**Read a hive login's own Redis rights through redis_acl, so a fault there undoes the join**

This change ensures that when a hive login joins, its own Redis permissions are read through redis_acl rather than assumed, so if that lookup fails the join is rolled back instead of leaving the login with incorrect or default access. This matters because it closes a gap where a Redis ACL read failure could silently grant unintended permissions, keeping access control consistent and preventing logins from operating with stale or wrong rights when the underlying check can't be verified.

### 2026-12-22 · 6583d1c367b0 · direct commit · @Nestor Colt

**Give a hive that joined during the write stop its rights from the records it is in**

This change fixes a bug where a hive that joins the network while writes are temporarily halted wasn't being granted the access rights it should have based on the records it already belongs to. Now, when such a hive joins mid-stop, it correctly inherits its rights from those records instead of being left without proper permissions, preventing potential access issues once writing resumes.

### 2026-12-22 · 8bc193d2bde4 · direct commit · @Nestor Colt

**Test a hive that joins during the write stop, and give the inbox tests on records 180 s**

I added a test covering the edge case where a hive joins the cluster right while writes are being stopped, confirming that scenario is handled correctly and doesn't cause data loss or crashes. I also bumped the timeout on the inbox tests that work with records from the default to 180 seconds, since the previous limit was too tight and caused flaky failures on slower runs; this gives the tests enough headroom to complete reliably.

### 2026-12-22 · d844937bd3f6 · direct commit · @Nestor Colt

**Run the write stop's tests on a real Redis in every test run.**

This update changes the write stop's test suite to run against a real Redis instance on every test run, rather than relying on mocks or stubs. This gives us much higher confidence that the write stop logic actually works correctly with Redis's real behavior, catching edge cases and integration issues that fake implementations could easily miss or hide, before they reach production.

### 2026-12-22 · e6007a6e6bbe · direct commit · @Nestor Colt

**Let nobody write the swarm's keys on Redis while they are in NATS.**

This change prevents a race condition where swarm key data could be written to Redis while the same keys are still actively stored in NATS, which could lead to inconsistent or conflicting state between the two systems. By adding safeguards that block concurrent writes during the migration or dual-storage window, we ensure the swarm's cryptographic keys remain consistent and trustworthy regardless of which backend is queried, reducing the risk of data corruption or security issues during transitions between storage systems.

## v2.17.1558 · 2026-12-22

### 2026-12-22 · 8e29a892ae96 · direct commit · @Nestor Colt

**Expect the dropped admission marks in the quick seat's exports**

This update adjusts the test expectations for the quick seat export feature so that dropped admission marks are correctly accounted for in the exported output. Previously, the test data didn't reflect this scenario, which could let regressions in how dropped admissions are handled slip through unnoticed. With this change, the test suite now verifies that these marks appear as expected, giving us more confidence that future edits to the export logic won't silently break this behavior.

### 2026-12-22 · cac4b285b0c4 · direct commit · @Nestor Colt

**Start a quick seat's successor without asking for Redis**

This update changes how a quick seat's successor process starts up so it no longer requires a Redis connection to initialize, removing an unnecessary dependency and point of failure during restarts or handoffs. By decoupling startup from Redis availability, the successor can launch more reliably even if Redis is temporarily unreachable, reducing downtime risk and making seat transitions smoother. The broad diff across many files reflects supporting refactors and tests needed to safely restructure the startup sequence without breaking existing behavior.

## v2.17.1557 · 2026-12-22

### 2026-12-22 · 9c5f503c37e8 · direct commit · @Nestor Colt

**Give each inbox test file that runs on NATS records 180 seconds**

I bumped the timeout to 180 seconds on the inbox test files that run against NATS records, since the default was too tight and causing flaky failures under normal load. This gives those tests enough headroom to complete reliably without touching any logic, reducing false negatives in CI and cutting down on wasted time re-running builds that failed only because of timing, not actual bugs.

### 2026-12-22 · 52ead16dd4fb · direct commit · @Nestor Colt

**Load redis in the hive way back test only when its stand in for a stopped Redis raises**

This change updates the Hive way-back test so the Redis stand-in is only loaded when it's actually needed, specifically when a previously stopped Redis instance raises an error during the test run. Previously it may have been loaded unconditionally, adding unnecessary overhead or risk of interference. By tying the load to that specific failure condition, the test becomes more efficient and accurately reflects the scenario it's meant to simulate, reducing false positives and keeping the test suite leaner and more reliable.

### 2026-12-22 · b59416d0aa1c · direct commit · @Nestor Colt

**Set and show the two hive store settings of a workstation with agentihooks state-bus**

This change adds the ability to configure and display two hive store settings for a workstation using the agentihooks state-bus system. Previously these settings weren't exposed for adjustment or visibility, making it harder to manage workstation behavior. Now operators can both set and view these values directly, improving transparency and control over how the workstation's state-bus interacts with the hive store, which should make troubleshooting and configuration changes more straightforward going forward.

### 2026-12-22 · 866798ce47d5 · direct commit · @Nestor Colt

**Name a bucket for the login keys that no hive may read, and let the hive endpoint reach the swarm's records**

This change introduces a dedicated, access-restricted storage bucket specifically for login keys, ensuring that no hive instance can read or access these sensitive credentials directly, which strengthens the separation between authentication secrets and general hive data. At the same time, it opens a path for the hive endpoint itself to query the swarm's records, enabling the service to look up necessary cluster-wide information without compromising the protected status of the key storage, improving both security and operational flexibility.

### 2026-12-22 · 0aaaaf7e4bd8 · direct commit · @Nestor Colt

**Close 50 items, not 1000, when the pending set tests run on NATS records**

The pending set tests that run against NATS records now close out 50 items per batch instead of 1000. The original batch size was overshooting what the test setup actually needed, which slowed things down and risked masking issues with how partial batches are handled. Scaling it down to 50 keeps the tests faster and more representative of real-world batch sizes while still exercising the same logic.

### 2026-12-22 · 91f55f9807c1 · direct commit · @Nestor Colt

**Let a hive's login ask about the listing of the swarm's records it started**

This change lets a hive's login process query the listing of swarm records it has started, giving the system visibility into which records are associated with a given login session. Touching four files with a small footprint of additions, it wires up this lookup so the login flow can correctly account for or validate swarm activity tied to it. This matters because it ensures login handling stays in sync with the swarm's actual state, preventing mismatches or stale assumptions about what records exist.

### 2026-12-22 · c960120f019b · direct commit · @Nestor Colt

**Keep a delivery's once only mark in the schedule's pending row**

This change ensures that when a notification is marked as "once only," that flag now travels along with its pending entry in the delivery schedule rather than being lost or recalculated elsewhere. Previously, the pending row did not retain this marker, which could lead to the once-only delivery firing again or being handled incorrectly. By keeping the flag attached to the schedule's pending row, the system can reliably check it before dispatch, preventing duplicate or unintended repeat deliveries and keeping behavior consistent with what the notification was originally configured to do.

### 2026-12-22 · 09bda2e3e0c7 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from**

This change simply renames the changelog fragment file so it matches the branch name the change is coming from, with no content modifications or code logic affected. It makes it easier to trace which fragment corresponds to which branch when reviewing the changelog history, keeping things organized as multiple contributions get merged over time. Since the diff shows zero insertions and deletions, this is purely a file rename for clarity and consistency in the changelog workflow, not a functional update.

### 2026-12-22 · b09da14a999e · direct commit · @Nestor Colt

**Let the bounded wait take a call that answers**

This change updates the bounded wait helper so it accepts a callable that returns an answer, rather than expecting a fixed value or a different signature. It's a small, two-line tweak, but it makes the wait logic more flexible since callers can now pass in a function whose result is evaluated each time, allowing dynamic or deferred checks instead of a static condition. This should make the helper reusable in more test scenarios without needing separate wait implementations.

### 2026-12-22 · b554c5a51696 · direct commit · @Nestor Colt

**Let NATS lead the hive stores written to both, with Redis following, as the step to NATS alone and back**

This change switches the hive store write path so NATS becomes the primary target while Redis is written second, keeping both in sync as an intermediate step toward eventually running on NATS alone, with the ability to fall back if needed. It matters because it de-risks the migration off Redis: writes stay durable in both systems during the transition, letting us validate NATS under real load before cutting Redis out entirely, while preserving a safe rollback path if problems surface.

### 2026-12-22 · 7eddb52330bd · direct commit · @Nestor Colt

**Test the way back of hive records and logins from NATS alone to Redis at twice the production size**

This change adds a test that verifies hive records and login data can be correctly synced back from NATS into Redis, running at twice the normal production data volume. It matters because it confirms the sync pathway remains reliable and performant under heavier load, catching potential bottlenecks or data integrity issues before they surface in production, where traffic could realistically scale beyond current baselines.

### 2026-12-22 · 6c8cc9507290 · direct commit · @Nestor Colt

**Let the records follow the clock an inbox test moves.**

This change makes the inbox test's record timestamps move together with its simulated clock, rather than drifting independently. Previously, when a test advanced its fake clock to simulate time passing, the stored records could end up out of sync, risking flaky or misleading test results. Now the records are generated using the same clock reference, so their timestamps accurately reflect whatever time the test has advanced to, giving more reliable and predictable behavior when verifying time-dependent inbox logic.

### 2026-12-22 · 84d263692492 · direct commit · @Nestor Colt

**Read and list the records as of one moment, and never leave a listener or a lease behind.**

This change ensures that reading and listing records now happens consistently as of a single point in time, preventing inconsistent or partial views when data changes mid-operation. It also guarantees that every listener and lease created during these operations is properly cleaned up afterward, closing a resource leak risk that could otherwise accumulate over time and degrade reliability. Together these fixes make data access more predictable and eliminate a class of subtle bugs tied to stale watchers or orphaned leases lingering in the system.

### 2026-12-22 · af6aa471edab · direct commit · @Nestor Colt

**Name the swarm in the tests that watch its fencing state**

This change updates the test suite so the swarm instance used when checking fencing behavior is explicitly named rather than relying on an anonymous or default reference. Naming it makes the tests clearer and easier to debug, since failures or logs now point to a specific, identifiable swarm instead of a generic one, reducing ambiguity when multiple swarms or fencing states are involved in the same test run.

### 2026-12-22 · 3ae809e87a6b · direct commit · @Nestor Colt

**Watch the swarm's own fence revision beside the hash all swarms share**

This change adds a check on the swarm's own fence revision alongside the shared hash that all swarms already watch, rather than relying solely on the common signal. It matters because a single shared hash can't capture per-swarm state changes, so without tracking each swarm's individual fence revision, updates specific to one swarm could be missed or applied out of order, risking stale or inconsistent behavior across the fleet.

### 2026-12-22 · c2282306f570 · direct commit · @Nestor Colt

**Judge a long shell command at the conditions gate in one pass**

This change updates the conditions gate so that a long shell command is evaluated against its matching conditions in a single pass instead of being processed incrementally or re-checked multiple times. It matters because it reduces redundant evaluation overhead for lengthy commands, speeds up decision-making at the gate, and avoids inconsistent intermediate states that could arise from partial or repeated judging, making the approval or rejection of complex commands more reliable and efficient.

### 2026-12-22 · 5001ef4677e2 · direct commit · @Nestor Colt

**Delete a removed swarm's sweep keys in the pages its other keys go in**

This change fixes cleanup logic so that when a swarm is removed, its associated sweep keys are properly deleted from the same pages where its other keys are stored, rather than being left behind or searched for in the wrong location. Previously, leftover sweep keys could linger after a swarm's removal, risking stale data or wasted storage. By aligning the deletion target with where the keys actually reside, the fix ensures consistent, complete cleanup and prevents subtle bugs from orphaned entries persisting in the system.

### 2026-12-22 · 369940faae6c · direct commit · @Nestor Colt

**List every seat each fifteen minutes, find old attaches by task and forget a removed swarm**

This change adds a scheduled job that polls and lists every seat on a fifteen-minute interval, keeping seat state fresh without manual triggers. It also introduces logic to look up older attachments by their associated task so stale references can be matched correctly, and adds cleanup handling to forget a swarm once it has been removed, preventing dangling references. Together these updates reduce stale data, improve reliability of attachment lookups, and keep the system's internal state consistent with real-world removals.

### 2026-12-22 · 10e2c053d309 · direct commit · @Nestor Colt

**Carry the reopened exits in a snapshot and record the sweep's new keys**

This change updates the snapshot mechanism to explicitly carry over any exits that were reopened during processing, rather than losing track of them, and now records the new keys generated during a sweep operation. This matters because without tracking reopened exits and sweep-generated keys, the system could lose state consistency, causing exits to be incorrectly treated as closed or keys to go unrecorded, which could lead to subtle bugs during recovery or replay of operations.

### 2026-12-22 · 7732c9ddeb5a · direct commit · @Nestor Colt

**Read transfers, seated names and executions by index in a pass and its recovery**

This update changes how the system reads transfers, seated names, and executions within a pass and its recovery process, switching to index-based access instead of the previous method. This improves reliability and consistency when recovering from interruptions, ensuring that data is read in a predictable order and reducing the risk of mismatched or missing records during pass recovery. The broader scope of the change, touching 23 files, reflects the depth of integration needed to apply this indexing approach consistently across the affected components.

### 2026-12-22 · 62824e4740b4 · direct commit · @Nestor Colt

**Let the first beat test pass in a process of its own**

This change isolates the first beat-related test so it runs in its own dedicated process instead of sharing one with other tests. It matters because beat tests can leave behind state or timing side effects that bleed into subsequent tests, causing flaky or misleading failures. Running it separately ensures a clean environment, making the test result more reliable and easier to trust when diagnosing future failures in the test suite.

### 2026-12-22 · 0bc5bbcc99a4 · direct commit · @Nestor Colt

**Hold the login of a hive like hive three to 60,000 bytes**

This change increases the maximum allowed size for Hive-style login data from its previous limit up to 60,000 bytes, adjusting the relevant constant in the code. It matters because some Hive deployments send larger login payloads than the old cap permitted, causing connections to fail or be rejected; raising this threshold ensures compatibility with those heavier login requests without requiring further code changes elsewhere.

### 2026-12-22 · 9dbaf5bdf6d4 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from**

This change simply renames a changelog fragment file to match the branch it originates from, rather than altering any code logic. Although the diff shows no content changes, keeping changelog fragment filenames aligned with their source branch makes it easier to trace which branch introduced a particular entry, improving auditability and reducing confusion when reviewing release notes or troubleshooting changes later.

### 2026-12-22 · e1e3a0312d57 · direct commit · @Nestor Colt

**Name the record grant tests' keys by the key prefix the run uses**

This change updates the record grant tests so that each test case's key is labeled according to the key prefix it actually uses, rather than a generic or mismatched name. This makes the test suite easier to read and debug, since failures now clearly indicate which key prefix scenario broke, reducing confusion when diagnosing issues and making it simpler to maintain and extend the tests over time without renaming overhead or guesswork.

### 2026-12-22 · 9f5d01588ee5 · direct commit · @Nestor Colt

**Let a hive's NATS login read the swarm's records and write the ones its Redis user may write**

This change gives each hive's NATS login permission to read all of the swarm's records while limiting its write access to only the records its corresponding Redis user is already allowed to write. This keeps the NATS and Redis permission models consistent, preventing a hive from writing data through NATS that it wouldn't be allowed to write via Redis, while still letting it see the full shared state. It reduces the risk of privilege drift between the two messaging layers and tightens security boundaries between hives in the swarm.

### 2026-12-22 · 510dc9cb37b0 · direct commit · @Nestor Colt

**Send a stopping agent to the landing its opening prompt names**

This change fixes a bug where a stopping agent could be sent to the wrong landing area instead of the one specified in its original opening prompt. Now the agent's destination is correctly matched to the landing named in that prompt, ensuring agents stop where they were actually instructed to go. This matters because misrouted agents could cause confusing or broken behavior downstream, and the fix keeps agent movement consistent and predictable with minimal code changes across the five affected files.

### 2026-12-22 · d1ddae8f23fc · direct commit · @Nestor Colt

**Keep the operator's approval at manual and assist autonomy without a pull request into dev**

This change adjusts the autonomy settings so that manual approval remains in full operator control, while "assist" level autonomy can proceed without requiring a pull request into the dev branch. It matters because it preserves operator oversight where it's critical, but reduces friction for lower-risk, assisted actions, speeding up iteration without weakening the manual approval safeguard.

### 2026-12-22 · d78fbd93c6ac · direct commit · @Nestor Colt

**Test again the four condition and trace sweep lines the master only change left without a test**

This change adds test coverage for the four-condition logic and the trace sweep line handling, which were the last pieces in the master branch lacking tests. By adding these 35 lines across six files, we close the gap in verification so the sweep line behavior and conditional branches are now exercised automatically, reducing the risk of regressions slipping through future merges without catching edge cases in these previously untested areas.

### 2026-12-22 · fd0ff8ca4a51 · direct commit · @Nestor Colt

**Keep exact ends in the move, name who holds the gate, and never read a missing bucket as Redis.**

This update fixes a subtle but important bug set in how data windows are handled and reported. First, boundary values at the exact edges of a time range are now correctly preserved during moves instead of being silently dropped. Second, when a gate or lock blocks progress, the system now records and reports which specific process is holding it, making stalls far easier to diagnose. Finally, a missing data bucket is no longer mistakenly treated as if it came from Redis, preventing incorrect downstream assumptions. Together these changes improve data accuracy and make troubleshooting production issues significantly faster.

### 2026-12-22 · 242a48445c9e · direct commit · @Nestor Colt

**Delete the lapsed service logins when the logins are kept on NATS alone**

This change cleans up lapsed service logins that are only tracked in NATS, removing stale entries that would otherwise linger indefinitely once a service's credentials expire or are no longer valid elsewhere. Without this fix, orphaned login records could accumulate in NATS, wasting resources and potentially causing confusion or security concerns when auditing active sessions. The fix ensures consistent state cleanup across the system, keeping NATS login records accurate and in sync with actual service validity.

### 2026-12-22 · 43369871ea32 · direct commit · @Nestor Colt

**Name the lapsed login test in the feature map, the docs and the changelog**

This change adds a proper name for the lapsed login test across the feature map, documentation, and changelog, replacing any placeholder or unlabeled reference. It matters because consistent naming makes it easier to locate, discuss, and cross-reference this specific test case in future updates, reviews, or troubleshooting, reducing confusion for anyone navigating the codebase or project history.

### 2026-12-22 · 28502d6338cb · direct commit · @Nestor Colt

**Test that logins kept on NATS alone lose their lapsed service records**

This change adds a test to confirm that when a login exists only in NATS (not persisted elsewhere), its lapsed service records are properly removed rather than lingering. It matters because without this coverage, we could silently accumulate stale session data for logins that aren't backed by durable storage, leading to incorrect state or memory bloat over time. The test locks in the expected cleanup behavior so future refactors won't regress this edge case.

### 2026-12-22 · 7d05fe421dba · direct commit · @Nestor Colt

**Load the NATS client only when the setting asks for it, so an install without nats-py keeps plain redis-py.**

This change updates how the backend client library is selected so that NATS support is only imported when it's explicitly configured, rather than always attempting to load it. As a result, installations that don't have nats-py installed will no longer fail or error out, and will simply fall back to the standard redis-py client. This makes the system more resilient to varying deployment environments and avoids unnecessary hard dependencies on optional packages.

### 2026-12-22 · 71989fce49d4 · direct commit · @Nestor Colt

**Answer the swarm's Redis commands from NATS records behind one gate, off by default.**

This change adds a bridge that lets the swarm's existing Redis-style commands be served from NATS-backed records instead, hidden behind a single feature gate that stays off by default. In practice, nothing changes for current deployments until the gate is explicitly enabled, but it lays the groundwork for migrating storage without rewriting client-facing command handling, and gives us a safe, reversible way to test and roll out the new backend incrementally.

### 2026-12-22 · 3f954adefc0f · direct commit · @Nestor Colt

**Stop telling readers of the docs, the README and the rig-doctor skill to open a pull request into dev**

This change removes outdated instructions across the documentation, the README, and the rig-doctor skill that told contributors to open pull requests against the dev branch. Those references no longer match our actual workflow, so leaving them in place was confusing people and leading to misdirected PRs. Updating all sixteen affected files ensures consistent, accurate guidance for anyone contributing fixes or improvements, reducing friction and avoiding wasted effort from submissions targeting the wrong branch.

### 2026-12-22 · f5bd6b7063ef · direct commit · @Nestor Colt

**Name the swap's changelog fragment after its branch**

This change renames the changelog fragment file so its filename matches the branch it belongs to, rather than using a generic or mismatched name. There's no functional code change here, just a file rename, but it matters because consistent naming makes it easier to trace which fragment corresponds to which branch or pull request, reducing confusion during release note compilation and keeping the changelog process tidy and maintainable over time.

### 2026-12-22 · 9c471f206181 · direct commit · @Nestor Colt

**Tell a stopping agent to push its finished task to dev**

When an agent finishes its task and is about to stop, it now explicitly pushes that completed work to the dev branch before shutting down, rather than leaving it uncommitted or stranded locally. This small change ensures finished work is reliably captured upstream at the moment the agent exits, reducing the risk of losing completed task results due to a missed manual push or an agent terminating without syncing its changes first.

### 2026-12-22 · 0f2cf9b50ae4 · direct commit · @Nestor Colt

**Send related work straight to dev in the line every session starts with**

This change updates the startup routine so that any related work items are routed directly to the dev environment as part of the very first line each session executes, rather than being handled separately or later in the flow. Consolidating this into the initial startup line reduces the chance of related work being missed or delayed, keeps session initialization consistent across all nine touched files, and ensures dev always has immediate visibility into relevant work the moment a session begins, simplifying downstream logic.

### 2026-12-22 · 155c6023c1d7 · direct commit · @Nestor Colt

**Stop passing the removed session_id to the condition tools in the lazy start test**

I removed a leftover `session_id` argument from the condition tools call in the lazy start test, since that parameter no longer exists on the underlying function after a prior change. Leaving it in place would cause the test to fail or throw an unexpected-argument error, so cleaning it up keeps the test suite passing and accurately reflects the current API the test is exercising.

### 2026-12-22 · adaf78410dcf · direct commit · @Nestor Colt

**Refuse a swarm master a pull request into dev before the call runs**

This change adds a safeguard that stops a swarm master node from accepting a pull request merge into the dev branch before its scheduled call has actually run. It prevents premature merges that could introduce untested or out-of-sequence changes into the dev branch, ensuring that integration only happens once the expected process step has completed. This reduces the risk of race conditions or inconsistent state across the swarm, keeping the development branch stable and predictable for everyone relying on it.

### 2026-12-22 · 7edcc15da5f6 · direct commit · @Nestor Colt

**Sweep ended messages out of the inbox indexes at most every ten minutes, not on every pass.**

We've changed how the inbox cleans up messages for conversations that have ended: instead of scanning and sweeping them out of the index on every single pass, it now only does that cleanup at most once every ten minutes. This cuts down on repeated, unnecessary work when passes run frequently, reducing load on the system while still keeping the inbox tidy over time. The behavior is otherwise unchanged from the user's perspective, just less resource-intensive under the hood.

### 2026-12-22 · 97694e2c4059 · direct commit · @Nestor Colt

**Let only a master session and its sub agents change conditions**

This change restricts condition changes so that only a master session and its subordinate agents can modify them, closing off a path where unrelated sessions could alter shared conditions and cause inconsistent or unsafe state. It touches a large portion of the codebase because related permission checks, helper functions, and dead code tied to the old broader access model were cleaned up and consolidated. The net effect is tighter control over who can change conditions, reducing the risk of race conditions or unintended side effects from unrelated agents, while also simplifying the surrounding code for easier maintenance going forward.

## v2.17.1556 · 2026-12-22

### 2026-12-22 · 05fcab7fe682 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from**

This change simply renames an existing changelog fragment file so its filename matches the branch it was merged from, with no content or logic changes involved (the diff shows zero insertions and deletions, just a rename). This matters because it keeps our changelog fragment naming convention consistent and traceable, making it easier for maintainers to identify which branch introduced a given fragment when reviewing release notes or troubleshooting changelog generation, without affecting any functional behavior of the project.

### 2026-12-22 · c3e370f8634b · direct commit · @Nestor Colt

**Hand the hub's bus to the bucket test as the protocol the type gate knows**

I updated the bucket test to pass the hub's bus using the protocol type that the type gate actually recognizes, rather than a mismatched or overly specific type. This keeps type checking consistent with what the gate expects, preventing subtle type errors and ensuring the test accurately reflects how the bus is used in practice. The change is small but improves correctness and maintainability of the test suite.

### 2026-12-22 · edf75ad9be47 · direct commit · @Nestor Colt

**Type the hub pass the bucket test stands in for**

I added a proper type annotation for the hub object used in the pass-the-bucket test, so the test fixture now clearly reflects the shape it's standing in for instead of relying on an untyped or loosely typed placeholder. This makes the test more self-documenting and helps catch type mismatches early if the real hub interface changes, reducing the chance of silent breakages slipping through this test in the future.

### 2026-12-22 · 0bfb71dae010 · direct commit · @Nestor Colt

**Read the first start's entries right after the hub's second start**

This change fixes a timing issue where the hub's first start entries were being read too late. Now, those entries are read immediately after the hub's second start, ensuring the data is captured in the correct sequence. This matters because reading entries out of order could lead to missed or misaligned data, potentially causing inconsistencies in how the hub's startup events are processed and recorded.

### 2026-12-22 · 0c0b014274ce · direct commit · @Nestor Colt

**Let the hub create the lab's two verdict buckets at start, and start without them when it cannot**

When the hub starts up, it now attempts to create the two storage buckets the lab uses for recording verdicts, rather than assuming they already exist. If bucket creation fails for some reason, the hub logs the problem but still starts normally instead of refusing to boot. This removes a manual setup step for new environments while keeping the hub resilient if the storage backend is temporarily unavailable or misconfigured, avoiding unnecessary startup failures.

### 2026-12-22 · e92c04323a42 · direct commit · @Nestor Colt

**Say that a replica count on the verdict bucket command raises every stream of the account**

I updated the help text for the verdict bucket command so it clearly states that specifying a replica count applies the setting across every stream belonging to the account, not just a single stream. Previously the wording was ambiguous about scope, which could lead operators to misjudge the blast radius of this setting. This change is purely documentation-facing, with no behavioral code changes, but it reduces the risk of accidental misconfiguration by making the account-wide impact explicit at the point of use.

### 2026-12-22 · bb84b1523691 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from**

This change simply renames a changelog fragment file so its filename matches the branch the change originates from, rather than altering any actual code or functionality. It's a small housekeeping update that makes it easier to trace which branch introduced a given changelog entry, improving clarity and consistency in the release notes process without affecting behavior.

### 2026-12-22 · 8527a80b1a21 · direct commit · @Nestor Colt

**Seal each bucket from its settings read just before, so a change made since the listing stays**

We fixed a timing issue where a bucket could pick up settings changes made after we'd already listed it, leading to inconsistent behavior. Now each bucket is sealed using the settings read immediately beforehand, so once we've captured a bucket's configuration, any later edits don't sneak in and affect processing. This guarantees consistent, predictable results per bucket even if someone updates settings mid-run.

### 2026-12-22 · 1675880e6e2c · direct commit · @Nestor Colt

**Mark the purged key in the migration test without the client's purge, which a sealed bucket refuses**

This change updates the migration test to mark a key as purged directly rather than invoking the client's purge operation, since a sealed bucket rejects purge requests and would cause the test to fail. By setting the purged state internally, the test can still accurately verify the migration logic around purged keys without triggering an unrelated failure caused by the bucket's sealed status, keeping the test focused and reliable.

### 2026-12-22 · 2e9ddfafa9c3 · direct commit · @Nestor Colt

**Make every state bucket refuse rollups, existing ones in place when the hub or a controller starts, and name one that does not**

This change ensures that every state bucket—whether created fresh or already existing when the hub or a controller starts up—is explicitly configured to refuse rollups, closing a gap where pre-existing buckets could silently retain rollup behavior. One named bucket is called out as intentionally exempt from this rule. This matters because rollups can quietly compact or summarize state data in ways that lead to stale or inconsistent reads across restarts, so enforcing this setting consistently at startup prevents subtle data integrity issues regardless of when or how a bucket was originally created.

## v2.17.1555 · 2026-12-22

### 2026-12-22 · 99e4e2e4ddf8 · direct commit · @Nestor Colt

**Let wt.sh done take a head that is on the base branch as landed**

This change updates the wt.sh tooling so that a worktree head already present on the base branch is now correctly recognized as "landed" during the done workflow, rather than being treated as unmerged or missing. Previously the logic likely required a merge commit or ancestry check that didn't account for the case where the branch tip itself sits directly on the base branch, which could cause valid completed work to be flagged incorrectly or left unresolved. With this fix, cleanup and status reporting become more accurate, reducing confusion and manual intervention when wrapping up worktrees whose changes have already made it onto the base branch through means like fast-forward merges or rebases.

## v2.17.1554 · 2026-12-22

### 2026-12-22 · c44d4c741fa4 · direct commit · @Nestor Colt

**Honour a delivery mark in a schedule's pending row before a later release writes it there**

This update fixes a timing issue where a schedule's pending delivery entry could be overwritten by a later release before an existing delivery mark was properly recognized. Now the system checks for and respects any delivery mark already present on the pending row first, ensuring that earlier delivery confirmations aren't silently lost or ignored when a subsequent release comes in. This matters because it prevents incorrect scheduling states and keeps delivery tracking accurate, avoiding confusion or missed confirmations in downstream processes that rely on this data being correct.

### 2026-12-22 · 013078e09b4a · direct commit · @Nestor Colt

**Read the waiting attempts once in the pass that ends agents whose Pod cannot be placed**

This change updates the logic that terminates agents stuck because their Pod can't be scheduled, so it now reads the waiting attempts count a single time at the start of that pass instead of re-fetching it repeatedly during processing. This avoids inconsistent decisions if the value changes mid-pass and reduces redundant reads, making the termination behavior more predictable and slightly more efficient, especially when many agents are being evaluated in the same cycle.

### 2026-12-22 · 8b2424927664 · direct commit · @Nestor Colt

**Let long running processes wait in their own process instead of through the scheduler store**

This change reworks how long running processes wait for completion: rather than having the scheduler store track and poll their status, each process now waits on itself, significantly simplifying the scheduler's responsibilities. The diff removes a large amount of now-unnecessary coordination code (over 1,200 lines deleted versus roughly 237 added), reducing complexity and potential sources of bugs in the scheduling store. This matters because it makes long running process handling more robust and easier to maintain, while shrinking the surface area the scheduler needs to manage.

### 2026-12-22 · 916fce2cddd6 · direct commit · @Nestor Colt

**Point the expert's prompt to the worktrees rule for the way into dev**

I updated the expert's prompt so that its guidance on entering dev mode now points to the worktrees rule instead of the previous reference. This keeps the instructions aligned with how we actually set up isolated workspaces, reducing the chance the expert gives outdated or inconsistent advice when someone asks how to get into a working dev environment.

### 2026-12-22 · 781f002f1c6f · direct commit · @Nestor Colt

**Refuse the wording that opened the direct push to any unprotected dev**

I've tightened the wording and logic around who can push directly to development branches that aren't explicitly protected. Previously the phrasing allowed direct pushes to any unprotected dev branch by default, which was too permissive. Now the check refuses that case outright, closing a gap where branches without explicit protection rules could be pushed to without review. This reduces the risk of unreviewed changes slipping into branches we assumed were safe, tightening overall branch protection posture.

### 2026-12-22 · 578574b06397 · direct commit · @Nestor Colt

**Name the two repositories that take a direct push in every text that ships a change**

This change updates documentation and release notes so that every description of a deployment now explicitly names the two repositories that receive a direct push, rather than referring to them vaguely or generically. Spelling this out across all affected files removes ambiguity about where changes actually land, making it easier for anyone reading these texts to understand exactly which repositories are impacted whenever a change ships, reducing confusion and the risk of mistakes during release or review processes.

### 2026-12-22 · b72e587de9dd · direct commit · @Nestor Colt

**Keep the command that records a demanded pull request in the CI engineer's skill**

This change preserves the command used to log a demanded pull request within the CI engineer's skill set, ensuring that the automation continues to properly track and record pull request demands rather than losing or dropping that reference. It's a small two-line fix, but it matters because without it, the CI workflow could silently fail to document pull request activity, making it harder to audit or trace demanded requests over time.

### 2026-12-22 · 0033ac2b6e98 · direct commit · @Nestor Colt

**Expect the group lead's prompt to name the master as the one who closes its members**

I updated the test expectation for the group lead's prompt so it correctly states that the master is responsible for closing its group members, rather than implying the lead itself handles closure. This keeps the test suite aligned with the intended prompt wording, preventing confusion about which role performs the closing action and avoiding false negatives or misleading failures in future test runs as the prompt logic evolves.

### 2026-12-22 · 32afb32ff413 · direct commit · @Nestor Colt

**Say when a condition file from a worktree goes live, and name the changelog fragment after its branch**

This change updates how condition files picked up from a worktree are logged, now explicitly noting when such a file goes live, so it's clearer where configuration is coming from during a session. It also renames the changelog fragment to match the branch it belongs to, keeping the changelog history organized and easier to trace back to the originating work, avoiding naming collisions or ambiguity when multiple branches are in flight.

### 2026-12-22 · 65f8322f1b98 · direct commit · @Nestor Colt

**Give the old path patterns a word end and keep the engineer rule's marked spans to commands**

This change tightens the legacy path-matching patterns by adding a word-boundary anchor so they no longer accidentally match longer strings that merely start with the intended pattern, reducing false positives in routing or validation logic. It also scopes the engineer rule's marked spans so they apply strictly to commands rather than any matching text, preventing unintended highlighting or processing outside command contexts. Together these fixes improve matching precision and keep rule behavior predictable without altering unrelated functionality.

### 2026-12-22 · 45e00a461470 · direct commit · @Nestor Colt

**Limit the direct push to the two repositories that take it and complete the closing steps**

This change restricts the automated direct-push deployment step so it only runs against the two repositories actually configured to accept it, preventing accidental push attempts against repositories that aren't set up for it. It also fills in the remaining closing steps of the workflow that were previously incomplete, ensuring the process finishes cleanly rather than stopping short. Together these updates make the deployment process safer and more reliable by matching behavior to the repositories' actual configuration and properly finalizing each run.

### 2026-12-22 · a458cf94681e · direct commit · @Nestor Colt

**Show an operator's ledger write only in the seat's own session**

This change ensures that when an operator writes an entry to the ledger, that write only appears in the session belonging to that specific seat, rather than being visible or duplicated across other sessions. It matters because without this isolation, operators could see or be affected by ledger activity that isn't theirs, leading to confusion, incorrect state, or accidental cross-session interference. By scoping ledger writes to the originating seat's session, each operator gets an accurate, isolated view of their own actions, improving correctness and trust in the system's behavior during concurrent use.

### 2026-12-22 · 0120a864a320 · direct commit · @Nestor Colt

**Hold every package text to the direct push to dev**

This change adds branch protection so that all package updates must go through pull requests targeting the dev branch instead of being pushed directly. It matters because it prevents unreviewed or accidental changes from landing straight in dev, enforcing a consistent review process, reducing the risk of breaking builds, and giving the team visibility into what's changing before it merges, which keeps the development branch stable and trustworthy for everyone relying on it.

### 2026-12-22 · 6dbf46120543 · direct commit · @Nestor Colt

**Describe the direct push to dev in the docs**

I've updated the documentation to describe our practice of pushing directly to the dev branch rather than going through pull requests for that stage of the workflow. This clears up confusion about when PRs are required versus when direct pushes are acceptable, making the contribution process clearer for anyone reading the docs. The change only touches documentation files, so there's no effect on application behavior, but it should reduce onboarding friction and prevent people from unnecessarily opening PRs for dev-branch changes.

### 2026-12-22 · 3db67821799c · direct commit · @Nestor Colt

**Send work straight to dev in the role profiles and skills**

This change updates the role profiles and skills workflow so that related work items move directly into development status rather than sitting in an intermediate queue. It streamlines the process across 29 files, simplifying routing logic and reducing manual steps needed to get tasks moving. The result is faster turnaround for profile and skills updates, less friction for contributors, and a clearer, more consistent workflow state that better reflects how this work actually gets picked up and completed.

### 2026-12-22 · edf7c9912241 · direct commit · @Nestor Colt

**Send work straight to dev in the manifestos and the package rules**

This change updates the manifests and package rules so that work is routed directly to the dev environment instead of going through an intermediate step. It simplifies the deployment flow across the affected configuration files, reducing unnecessary indirection and making it clearer and faster to get changes into dev for testing. This matters because it cuts down on delays and potential misconfigurations when pushing updates, streamlining the overall development workflow.

### 2026-12-22 · b2ef4f487840 · direct commit · @Nestor Colt

**Send agents straight to dev in the swarm prompts and guard messages**

This change updates the swarm prompts and guard messages so agents are directed straight to the dev environment instead of an intermediate step, streamlining the workflow and reducing confusion about where work should happen. It touches 27 files but mostly consists of small wording and reference updates, ensuring consistency across all prompts and guards so every agent receives the same clear instruction, which reduces setup friction and prevents agents from landing in the wrong environment during swarm operations.

## v2.17.1553 · 2026-12-22

### 2026-12-22 · 00431d3756d7 · direct commit · @Nestor Colt

**Take the closed message life off again on request, and give a doc report whose message ended in a long pause a new window.**

This update removes the premature "closed" status from messages when a close is requested but not yet confirmed, preventing conversations from appearing finished before they actually are. It also ensures that when a document report's message has been stalled or timed out for an extended period, the system now opens a fresh window for it instead of leaving it stuck, so stalled reports get properly retried and users aren't left waiting on a dead thread.

## v2.17.1552 · 2026-12-22

### 2026-12-22 · 8e2b6683f640 · direct commit · @Nestor Colt

**Load mutmut before the test that counts parses, whichever test runs first**

This change ensures mutmut is imported before whichever test runs first that counts parses, since both the parse-count test and mutmut itself rely on consistent, predictable import ordering to get accurate results. Without this fix, test run order could cause flaky or incorrect parse counts depending on which test happened to execute first and whether mutmut had already been loaded, making results unreliable in CI or local runs. Adding the explicit load guarantees consistent behavior regardless of test execution order.

### 2026-12-22 · 5a3c9335f3c2 · direct commit · @Nestor Colt

**Name only the repository in the guard against a master's pull request into dev**

This change tightens the safeguard that blocks pull requests from master into dev by referencing only the repository name rather than a fuller path or identifier. It's a small fix, but it matters because an overly specific or mismatched check could let an unwanted master-to-dev merge slip through, or incorrectly block legitimate ones. By naming just the repository, the guard becomes more reliable and consistent across contexts where the branch protection logic runs.

### 2026-12-22 · 6cc998db079f · direct commit · @Nestor Colt

**Clear the proof report folder in the test of a stale parser builder's refusal**

We've updated the test that checks whether a stale parser builder correctly refuses to run by making sure the proof report folder is cleared out beforehand. This prevents leftover files from a previous run from interfering with the test's results, ensuring the check for stale builder rejection behaves consistently and doesn't produce false passes or failures due to stale artifacts lingering in the report directory.

### 2026-12-22 · 819235f80ec6 · direct commit · @Nestor Colt

**Import fakeredis inside the closed life fixture and sort the runner class table**

This change moves the fakeredis import so it loads inside the closed-life test fixture rather than at module level, which avoids unnecessary import overhead or side effects when that fixture isn't used, and keeps dependencies scoped to where they're actually needed. It also sorts the runner class table for consistency and easier readability, making it simpler to scan and maintain as entries are added over time. Together these are small housekeeping fixes that improve test setup hygiene and code organization without altering functionality.

### 2026-12-22 · 2eca997475bd · direct commit · @Nestor Colt

**Keep the start line's wording until dev's Semgrep rule for it changes**

This change simply reverts the wording on the start line back to its original phrasing across nine files, since the Semgrep rule on the development side that flags or enforces that wording hasn't been updated yet. Keeping the text as-is avoids triggering mismatches or failures against the existing rule, preventing unnecessary noise or build issues until the rule itself is revised to match the intended new phrasing.

### 2026-12-22 · b888a0f4c9e6 · direct commit · @Nestor Colt

**Read a GraphQL body file and an SSH host alias in the dev pull request guard, and name the Tests workflow where a repository has no Proofs**

This change updates the dev pull request guard to load its GraphQL query from a dedicated body file and pull the SSH host alias from configuration instead of hardcoding these values, making the check easier to maintain and adapt across environments. It also ensures that when a repository has no Proofs defined, the workflow correctly falls back to naming it the Tests workflow, preventing misleading or missing labels in CI output and keeping the guard behavior consistent for repositories without proofs.

### 2026-12-22 · f5eb11627588 · direct commit · @Nestor Colt

**Send work straight to dev in the start line and the test guard, keep a seat's inbox out of its sub agents, and carry a master's word to the operator over a handoff**

This change updates how work gets routed through the system: tasks now go directly to dev at both the initial start line and within the test guard step, preventing unnecessary detours. It also isolates a seat's inbox so sub agents can no longer peek into or interfere with messages meant for the parent seat, tightening message boundaries. Finally, when a master hands off a task, its original instructions now travel with that handoff to the operator, ensuring context isn't lost mid-transfer. Together these fixes make task routing faster, more secure, and preserve important context across handoffs.

### 2026-12-22 · 6adcee74ab55 · direct commit · @Nestor Colt

**Add the guard that refuses a master a pull request into a dev that takes a direct push**

This update adds a safeguard that blocks a pull request from master into a development branch whenever that dev branch is set up to receive direct pushes instead. It matters because it prevents accidental or conflicting merge paths, keeping the branching workflow consistent and avoiding situations where changes could bypass the intended direct-push process, which could otherwise cause confusing history or merge conflicts down the line.

### 2026-12-22 · 33cc68889738 · direct commit · @Nestor Colt

**Take the retired state history lists out of the three tests and the evidence that still expected them**

We removed the old per-run state-history list tracking from the three affected tests and the related assertions that still checked for it, since that mechanism was retired and no longer reflects how state is tracked. Cleaning this up prevents the tests from relying on stale, unused data structures and keeps the test suite aligned with the current implementation, reducing confusion and avoiding false expectations during future test maintenance.

### 2026-12-22 · d95a4ab994dc · direct commit · @Nestor Colt

**Name the branch type gate proof's job apart from the Tests job, so a listed lab gate whose job is gone is refused again.**

We renamed the branch protection gate check's job identifier so it no longer collides with the Tests job, since both previously shared a name that could let a stale or removed check still appear to satisfy the required status. Now, if a listed required gate's job has been removed, the merge gate will correctly treat it as missing and block merging again instead of silently passing.

### 2026-12-22 · 37488b11ce88 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from.**

This change simply renames the changelog fragment file so its name matches the branch the change originates from, rather than using a generic or arbitrary label. It doesn't alter any functionality or content—just a file rename for better traceability. This matters because it makes it easier to track which branch introduced a given change when reviewing the changelog history, keeping our release notes organized and consistent with our existing naming conventions going forward.

### 2026-12-22 · f1588af6398f · direct commit · @Nestor Colt

**Carry the end of closed messages through a swarm snapshot, and refuse a reply that meets the end of its message.**

This change ensures that when a message is marked closed, its "end" status is preserved correctly when the swarm state is saved and restored from a snapshot, rather than being lost or reset. It also adds a safeguard so that a reply can no longer be sent to a message that has already reached its end, preventing invalid or out-of-order interactions after a conversation thread has concluded. Together these fixes improve consistency across restarts and prevent subtle bugs where closed conversations could be incorrectly reopened or appended to.

### 2026-12-22 · 11b3ee085f4a · direct commit · @Nestor Colt

**Give a closed inbox message, its history and its ledger entry seven days, then take it out of the mailbox lists.**

This change updates how closed inbox messages are handled: once a message is marked closed, it now remains visible—along with its full history and associated ledger entry—for seven days before being automatically removed from the mailbox lists. This gives users a grace period to review or reference resolved items without cluttering active inbox views indefinitely, improving both usability and data retention consistency across related records.

### 2026-12-22 · d4c59761e89f · direct commit · @Nestor Colt

**Stop writing the Redis families no code reads and count what they still hold with agentihooks unread-keys**

We removed several Redis key families that we were writing on every run but nothing in the codebase ever read back, cutting unnecessary write load and storage churn. Before deleting them, we added an agentihooks "unread-keys" check that counts and reports how many entries each of these families still holds, so we can confirm they're genuinely unused in production before the cleanup lands and catch any hidden dependency we missed.

### 2026-12-22 · edf491a5b09f · direct commit · @Nestor Colt

**Leave NATS out of hive writes after a slow answer too, so a join's writes cannot add up**

This change ensures that once NATS has responded slowly, it stays excluded from hive writes rather than being re-included after a single fast response, preventing situations where join operations could pile up writes to a temporarily recovered but still unreliable NATS instance. Previously a single quick answer could re-admit NATS too early, risking accumulated write amplification; now the exclusion persists more robustly, keeping hive writes stable and predictable even through intermittent NATS slowness.

### 2026-12-22 · 397f93865792 · direct commit · @Nestor Colt

**Bound a hive write's wait on NATS and never fail it while readers use Redis, and give the join endpoint its NATS settings before its first login write**

This change adds a timeout around the NATS publish during hive writes so a slow or unresponsive NATS connection can no longer stall or fail the write path, since readers currently rely on Redis rather than NATS for data access. It also ensures the join endpoint receives its NATS configuration before it performs its first login write, preventing an early write from running without the settings it needs. Together these fixes make hive writes more resilient and eliminate a startup-ordering bug that could cause failures or misconfigured behavior on the very first join request.

### 2026-12-22 · b7fbda4211b4 · direct commit · @Nestor Colt

**Add failing tests for a NATS outage that holds up or fails a hive's join, login or beat**

This change adds new tests that simulate a NATS outage occurring while a hive is attempting to join, log in, or send a heartbeat, and the tests are currently expected to fail. They matter because they expose gaps in how the system handles messaging infrastructure downtime during these critical operations, giving us a concrete baseline to work from before implementing fixes that make hives resilient to NATS interruptions.

### 2026-12-22 · 675dd935bade · direct commit · @Nestor Colt

**Stop the flake budget job reading lab flake rows from MinIO, and say in its summary that lab flakes are not counted.**

This change removes the flake budget job's dependency on reading lab flake records from MinIO, cutting out a large chunk of now-unnecessary code (137 lines removed versus 21 added). Instead of pulling in and tallying lab flakes, the job's summary output now explicitly states that lab flakes are excluded from the count. This avoids unreliable or unwanted data from MinIO skewing the flake budget numbers and makes the report's scope clearer to anyone reviewing it.

### 2026-12-22 · b2155c7c8f05 · direct commit · @Nestor Colt

**Tell the master that stop from the operator stops only the master, and only "stop everything" stops running work**

This change updates how the master process interprets an operator-issued stop command. Previously a plain stop could be read as halting all active work, which risked silently cancelling jobs that were still running. Now the master explicitly treats a regular stop as affecting only itself, while running work continues unless the operator deliberately issues a "stop everything" command. This removes ambiguity, prevents accidental loss of in-progress work, and makes the distinction between pausing coordination and halting all jobs clear and intentional.

### 2026-12-22 · d28b8c14a38c · direct commit · @Nestor Colt

**Put the changelog of the lab store corrections and the sealed bucket tolerance in one fragment, and drop a doubled test mark**

I combined the separate changelog entries for the lab store corrections and the sealed bucket tolerance fix into a single fragment, since they belonged together and were previously split across multiple files unnecessarily. I also removed a duplicate test mark that had been accidentally applied twice to the same test, which was harmless but redundant. These cleanups make the changelog clearer for readers and tidy up the test suite without altering any actual behavior or functionality.

### 2026-12-22 · 4ca79c325fd0 · direct commit · @Nestor Colt

**Keep the refusal test on a bucket that differs in more than rollups**

This change updates the refusal test so it points to a bucket that differs from the original by more than just its rollup settings. Previously, the test case could have accidentally passed or failed based on unrelated rollup differences rather than the actual condition being tested, which risked masking real bugs or producing false positives. By ensuring the buckets differ in a more meaningful way, the test now reliably verifies the intended refusal behavior.

### 2026-12-22 · fe0baa362957 · direct commit · @Nestor Colt

**Open a state bucket that refuses rollups instead of stopping at it, so buckets can be sealed and a release rolled back**

This change fixes how the system handles a state bucket that explicitly refuses rollups: instead of halting processing when it hits such a bucket, it now opens it and continues through it. This matters because it allows buckets to be properly sealed and, critically, enables rolling back a release cleanly rather than getting stuck or leaving the system in an inconsistent state when a rollup-refusing bucket is encountered during that process.

### 2026-12-22 · 7bd6f494f05e · direct commit · @Nestor Colt

**Type the closed grade's fields and take a unit without a manifest digest key as one without a digest.**

This change adds explicit typing to the closed grade's fields, making the code clearer and safer by catching type mismatches earlier. It also updates the logic so that a unit lacking a manifest digest key is now treated the same as a unit with an explicitly missing digest, rather than being handled as an error or edge case. This avoids inconsistent behavior when processing units with incomplete manifest data, ensuring grading and digest comparisons behave predictably across all unit types.

### 2026-12-22 · 9bb742931d00 · direct commit · @Nestor Colt

**Leave the test names out of a CI lab grade when it closes.**

This change makes sure that when a CI lab grade is finalized, the individual test names aren't included in the output—only aggregate results are shown. This matters because surfacing specific test names can leak details about hidden or future assessments, which could let users game the grading system. Keeping the closed grade summary generic protects the integrity of the lab evaluation process while still giving learners meaningful pass/fail feedback.

### 2026-12-22 · d79102cbcfe7 · direct commit · @Nestor Colt

**Pin the replica count of the lab's verdict buckets and the error an illegible entry names.**

This change fixes two edge cases in how lab verdict buckets are tracked: the replica count for a bucket is now locked in place once set, rather than drifting as new data comes in, ensuring consistent reporting. It also corrects how the system labels the error when an entry's name can't be parsed, so operators see an accurate, specific error message instead of a misleading or generic one. Together these fixes improve the reliability and clarity of verdict tracking without changing the overall workflow.

### 2026-12-22 · 6a509d22325a · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from.**

This change renames the changelog fragment file so its name matches the branch the change originates from, rather than using an arbitrary or generic identifier. It's purely a file rename with no content changes, but it makes it easier to trace which fragment corresponds to which branch when reviewing or assembling the changelog, improving consistency and traceability in the release notes process without affecting any functionality.

### 2026-12-22 · b4569bb946e7 · direct commit · @Nestor Colt

**Name the replica count where the sealed bucket's stream is created, and write legible verdicts in the race test.**

This change renames the replica count variable used when creating the stream for a sealed bucket so its purpose is clear at the point of creation, reducing confusion for anyone reading or modifying that logic later. It also rewrites the pass/fail messages in the race test to be more legible, making it easier to quickly understand test outcomes when diagnosing failures. Together these are small clarity improvements that reduce the risk of misreading intent during debugging or future edits, with no change to functional behavior.

### 2026-12-22 · cc73e94630ab · direct commit · @Nestor Colt

**Create the lab's verdict buckets so that they refuse rollups.**

This change sets up the lab's verdict buckets so they explicitly reject rollup results instead of silently accepting them. Previously, aggregated or summarized outcomes could slip into verdict storage, muddying the data with values that don't represent individual, granular test results. By enforcing this restriction at the bucket level, we ensure only raw, atomic verdicts are recorded, keeping downstream reporting and analysis accurate and preventing double-counting or misleading summaries from contaminating the dataset.

### 2026-12-22 · 15249ff43045 · direct commit · @Nestor Colt

**Pin that the Redis verdict lookup asks Redis nothing before it is called.**

This change adds a safeguard test confirming that the Redis-backed verdict lookup makes zero calls to Redis before it's actually invoked. It locks in current startup behavior so future changes don't accidentally introduce premature or unnecessary Redis queries during initialization, which could add latency or trigger unexpected connection activity before the lookup is genuinely needed.

### 2026-12-22 · 852a7c8659c5 · direct commit · @Nestor Colt

**Tell a closed bus, a bug and an illegible entry apart in the lab's verdict index, and read nothing for disabled kinds.**

This change refines how the lab's verdict index reports problems so that a closed bus connection, a genuine bug, and an entry that couldn't be read or parsed are no longer lumped together under one vague status. Each situation now gets its own clear classification, making it much easier to diagnose what actually went wrong during a run. Additionally, when a particular kind of check is disabled, the system now correctly skips reading anything for it instead of attempting unnecessary work, improving both accuracy of results and overall efficiency.

### 2026-12-22 · 80a094f1e4b3 · direct commit · @Nestor Colt

**Offer the pull request type gate as a Proofs choice, so a branch can prove it without a pull request.**

This change adds a new "pull request" gate type as an option within Proofs, letting a branch satisfy verification simply by having an open pull request rather than requiring a separate check or status. It matters because some workflows don't need a full CI gate—just evidence that a PR exists—so teams can now configure lighter-weight proof requirements without forcing unnecessary checks, making branch protection more flexible for varied review processes.

## v2.17.1551 · 2026-12-22

### 2026-12-22 · 24d9e82b144f · direct commit · @Nestor Colt

**Test a turn that replaced only the second worker, and a hive whose hook image is renewed while it waits.**

This update adds two tests covering edge cases in worker and hive management: one verifies that a turn correctly replaces only the second worker while leaving the first untouched, and the other confirms that a hive waiting to proceed still picks up a renewed hook image rather than using a stale one. These tests matter because they guard against subtle bugs where partial updates or outdated references could slip through unnoticed, ensuring the system behaves predictably when workers are swapped individually or when image references change while a hive is pending.

### 2026-12-22 · c144c7fd2965 · direct commit · @Nestor Colt

**Keep a hive's first wait start across closed windows, and start no cool off after a turn that replaced no worker.**

This change fixes how hive wait timers behave across restarts and no-op turns. Previously, closing and reopening a window could reset the original wait start time, making hives seem to wait longer than they actually have; now the first wait start is preserved so timing stays accurate. Additionally, a cool-off period will no longer be triggered after a turn that didn't actually replace a worker, preventing unnecessary delays. Together these fixes make hive scheduling more consistent and predictable, avoiding both inflated wait times and spurious cool-off penalties that weren't earned.

### 2026-12-22 · 1390a0f824e1 · direct commit · @Nestor Colt

**Add failing tests for hive rollout turns that starve a waiting hive, with their records, docs and changelog.**

This change adds a set of regression tests capturing a bug where hive rollout turns can starve a hive that's waiting its turn, along with the recorded test fixtures, supporting documentation, and a changelog entry. These tests currently fail on purpose, documenting the exact scenario so the underlying scheduling issue is clearly reproducible and can be fixed with confidence later, while preventing the problem from silently regressing again.

## v2.17.1550 · 2026-12-22

### 2026-12-22 · 4d9682cbc71b · direct commit · @Nestor Colt

**Announce the protected grader that is red when dev holds no equivalence grading and lets the select job take ten minutes.**

This update introduces a protected grading check that flags red whenever the dev environment has no equivalence grading recorded, and it extends the timeout for the select job to ten minutes so longer-running comparisons can finish without being prematurely killed. Together these changes make grading status visible and reliable, preventing false failures caused by insufficient time while ensuring missing equivalence data is clearly surfaced rather than silently passing.

## v2.17.1549 · 2026-12-22

### 2026-12-22 · f620f8ec78e5 · direct commit · @Nestor Colt

**Prove that ending a long gone member by id leaves the live member of its name alone**

This change adds a test confirming that when a long-gone member is removed from the cluster using its specific id, the currently active member sharing the same name remains unaffected. It matters because it guards against a potential bug where removing a stale, outdated entry could accidentally also remove or disrupt the live member, which would cause unwanted downtime or data inconsistency in production clusters.

### 2026-12-22 · 674b8b6e37a8 · direct commit · @Nestor Colt

**Refuse a malformed Redis value by its kind, count only answered readings, and never lose the hook's answer to a failed close**

This change makes the system more resilient when talking to Redis and running hooks. Malformed Redis values are now rejected based on their specific type rather than causing generic failures, giving clearer diagnostics. Metrics now only count readings that actually received an answer, so counts reflect real completed work instead of attempts that never resolved. Finally, a hook's result is preserved even if the connection close afterward fails, so a late-stage close error no longer wipes out a valid answer you already received.

### 2026-12-22 · d80149c52e7c · direct commit · @Nestor Colt

**Name both outcomes plainly in the test of unanswered readings**

This change updates a test related to unanswered readings so that both possible outcomes are labeled clearly and explicitly rather than relying on vague or implicit naming. It's a small, two-line edit that improves readability and makes the test's intent easier to understand at a glance, which helps future maintainers quickly grasp what each branch of the test is checking without needing to dig into the surrounding logic for context.

### 2026-12-22 · 2c1c56062419 · direct commit · @Nestor Colt

**Say in one line whether a cutover stopped for a real difference or an unreadable store, and refuse a misspelt store when the chart renders**

When a cutover halts, the system now reports in a single clear line whether it stopped because of an actual data mismatch or because a store couldn't be read, instead of leaving that ambiguous. Additionally, if someone misspells a store name while generating a chart, that invalid store is now rejected immediately at render time rather than silently failing or producing confusing results later. Together these changes make failures easier to diagnose and prevent bad input from slipping through unnoticed.

### 2026-12-22 · 77baf434b963 · direct commit · @Nestor Colt

**End a hook with nothing to add before it reaches Redis, and let a reading NATS does not answer count for nothing**

This update stops a subscription hook from making an empty write to Redis when it has nothing new to record, avoiding wasted connections and unnecessary noise in storage. It also changes how we treat a NATS read that gets no response, now counting it as a non-event rather than letting it register as a result, which prevents misleading data from slipping into downstream processing. Together these changes make the pipeline more efficient and keep the recorded data accurate when there's genuinely nothing to report.

### 2026-12-22 · a5a3f8ee32fb · direct commit · @Nestor Colt

**Stop a sync only for a store key that never reads the same on both sides, not for a beat or renewal between the hook's two reads**

This change refines the synchronization check for store-backed state so that a sync is only halted when the stored value actually differs between the two reads the hook performs, rather than being tripped up by an unrelated re-render (a beat) or a lease renewal happening in between those reads. Previously, any timing overlap could falsely signal instability and abort syncing; now the logic correctly distinguishes real data drift from incidental timing noise, making state syncing more reliable and less prone to spurious interruptions.

### 2026-12-22 · f92de3235651 · direct commit · @Nestor Colt

**Wait for the second revocation itself, not for three seconds, in the test of two at once**

This change fixes a flaky test that checks whether two revocations happening at once are handled correctly. Instead of using a fixed three-second sleep to hope the second revocation finishes in time, the test now explicitly waits for the second revocation to actually complete before proceeding. This makes the test more reliable and faster when the operation finishes early, while avoiding false failures on slower systems where three seconds wasn't always enough.

### 2026-12-22 · 296220e810c1 · direct commit · @Nestor Colt

**End the Redis login when Redis drops the bus revocation, and test the way back on compressed, paged and malformed input**

This change makes the Redis-backed session login end automatically when Redis reports that the bus revocation key has expired or been removed, instead of leaving stale sessions active after a revocation signal is lost. It also adds tests covering the reverse path—decoding responses that are compressed, delivered across multiple pages, or malformed—to confirm the system degrades safely and doesn't crash or silently accept bad data. This closes a gap where a dropped revocation could leave users logged in indefinitely and hardens the decoder against real-world edge cases.

### 2026-12-22 · 60d6f360ccf5 · direct commit · @Nestor Colt

**Mark a swarm as using the bus when its hive endpoint starts with a signer, so members of an older release count too**

This change updates how we detect whether a swarm relies on the message bus: instead of only checking an explicit flag, it now also marks a swarm as bus-enabled when its hive endpoint starts with a signer. This matters because swarms created by an older release of the software never set that flag explicitly, so they were being misidentified as not using the bus. Catching the signer prefix as well ensures members running that earlier version are correctly counted and treated consistently, avoiding mismatched behavior or inaccurate stats across mixed-version swarms.

### 2026-12-22 · 62a18d565dba · direct commit · @Nestor Colt

**Count a hive as revoked only once NATS confirmed the end of its credential, whoever ends it and with whatever settings**

This change makes hive revocation tracking rely on NATS actually confirming that a credential's access has ended, rather than assuming revocation happened as soon as we issued the request. It applies no matter who initiated the end of the credential or what settings were used, closing a gap where a hive could be mistakenly marked revoked before the server truly cut it off. This matters because it prevents false confidence in access control state, ensuring operators can trust that "revoked" always means NATS has actually enforced it.

## v2.17.1548 · 2026-12-22

### 2026-12-22 · 923a0175e377 · direct commit · @Nestor Colt

**Announce the protected grader, the reuse module and the writer lock workflow for a Tests workflow whose jobs sit in one called file.**

This update introduces three coordinated pieces for the Tests workflow: a protected grader, a reuse module, and a writer lock workflow, all consolidated into a single called file for the pipeline's jobs. Centralizing these jobs simplifies maintenance and ensures consistent execution order, while the writer lock prevents concurrent write conflicts and the protected grader guards against unauthorized or unsafe grading runs. Together these changes make the Tests workflow more reliable, easier to reason about, and safer to extend going forward.

### 2026-12-22 · 827abbae3511 · direct commit · @Nestor Colt

**Run the test legs of a focused proof on the standard runner pool, whose memory limit holds the largest legs.**

This change routes the test portions of a focused proof run through the standard runner pool rather than a smaller or specialized one, since that pool's memory limits are sized to handle the largest legs of the workload. It matters because running these heavier legs on an undersized pool risked memory exhaustion or failures, so aligning the execution target with the pool built for that capacity makes the proof runs more reliable and avoids unnecessary errors.

## v2.17.1547 · 2026-12-22

### 2026-12-22 · 9f90deb85ece · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from.**

This change simply renames the changelog fragment file so its name matches the branch the change is coming from, making it easier to trace which branch introduced a given entry. There's no code or logic change involved, just a file rename, but it improves organization and traceability of changelog fragments as they get merged in from different branches, which helps when reviewing history or debugging release notes later.

### 2026-12-22 · c289dc713b71 · direct commit · @Nestor Colt

**Bound the verdict index's write tries, and pin its threads, results and wiring in tests.**

This change puts a hard cap on how many times the verdict index will retry a write before giving up, preventing it from spinning indefinitely under contention or persistent failure. It also adds dedicated tests that lock down the expected thread behavior, the specific results returned, and the internal wiring between components, so future changes can't silently alter these guarantees. Overall, this makes the write path more predictable and resilient, and gives us a safety net against regressions in concurrency handling.

### 2026-12-22 · f1ae8fc36246 · direct commit · @Nestor Colt

**Type the verdict index's parallel reads.**

This change adds explicit type annotations to the parallel read operations within the verdict index code. By specifying the types involved in these concurrent read paths, the code becomes clearer about what data is being accessed and reduces the chance of type-related bugs slipping through during future edits. It's a small, low-risk improvement that strengthens type safety and makes the verdict index easier to maintain and reason about, especially where multiple reads happen simultaneously.

### 2026-12-22 · fd3dd67e6157 · direct commit · @Nestor Colt

**Compose the verdict store with its index instead of inheriting it, and name every bus failure as an unreachable index.**

This change restructures the verdict store so it holds its index as an internal component rather than extending or inheriting from it, making the relationship explicit and easier to reason about or swap out later. Alongside that, every failure arising from the underlying bus is now consistently reported as an "unreachable index" error, replacing the previous scattershot of generic or bus-specific failure messages. The result is clearer error handling for callers and a cleaner, more maintainable separation between storage logic and indexing logic.

### 2026-12-22 · d2cbfac573dd · direct commit · @Nestor Colt

**Move the two default merge ports beside the merge code, so the scheduler stays within its size limit.**

This change relocates the two default merge port definitions so they live alongside the merge logic itself rather than being bundled with the scheduler. The scheduler had grown too large under its configured size constraints, and moving this unrelated code out frees up space, keeping the scheduler within its limit while also improving organization by placing merge-related configuration closer to the code that actually uses it.

### 2026-12-22 · 12b98d9338c2 · direct commit · @Nestor Colt

**Keep the CI lab's verdict index in two bus buckets when CI_LAB_VERDICTS_ON_BUS is true.**

This change ensures that when the CI_LAB_VERDICTS_ON_BUS flag is enabled, the CI lab's verdict index gets written to two separate bus buckets instead of just one. This provides redundancy and makes verdict data accessible through multiple access paths on the bus, improving reliability for downstream consumers who depend on reading those results. It matters because losing or missing verdict data due to a single point of storage could silently break CI reporting or consumers watching only one bucket; duplicating the index reduces that risk with minimal added complexity.

## v2.17.1546 · 2026-12-22

### 2026-12-22 · 014a13329b58 · direct commit · @Nestor Colt

**Refuse a hive remove without a signer while a bus revocation is still unsent**

This change blocks hive remove operations that lack a signer whenever a bus revocation for that hive hasn't been sent yet. Previously this gap could let a hive be removed before its revocation was actually delivered, leaving the system in an inconsistent state where the hive is gone but still appears authorized on the bus. Now the removal is rejected until either a signer is provided or the pending revocation is sent, closing that window and keeping hive state and bus authorization properly in sync.

### 2026-12-22 · 938e4255e1bd · direct commit · @Nestor Colt

**Fold the way back into the one changelog fragment this pull request carries**

This change consolidates the changelog entry by merging the separate "way back" note into the single changelog fragment this pull request already includes, rather than keeping it as a distinct addition. It's a small cleanup touching two files with just a handful of line changes, ensuring the release notes stay organized and avoid duplicate or fragmented entries describing the same change, which keeps the changelog easier to read and maintain going forward.

### 2026-12-22 · 6f6d7ab702ac · direct commit · @Nestor Colt

**Send a missed bus revocation again on the next hive remove, and keep an empty Redis value on the way back**

This change makes sure that if a bus revocation message fails to send when a hive is removed, the system will automatically retry sending it the next time a removal happens, instead of silently dropping it. It also preserves an empty value in Redis on the return path rather than clearing or losing it, which keeps state consistent between retries. Together these fixes prevent stale or missing revocation state from causing hives to be removed incompletely or leaving nodes unaware they've lost access.

### 2026-12-22 · c7d0fd14b4f0 · direct commit · @Nestor Colt

**Refuse a way back for a store the switch does not list, and compare the values NATS held byte for byte**

This update tightens how we validate data stores: if a store isn't explicitly recognized in the switch logic, the system now refuses to treat it as a valid fallback option instead of silently allowing it through. Additionally, when comparing values retrieved from NATS, we now check them byte for byte rather than relying on looser equality checks. Together these changes close a gap where unsupported stores could be mistakenly accepted and where subtle data mismatches from NATS might have gone undetected, making the overall validation logic more reliable and predictable.

### 2026-12-22 · 3ae0915dc2dc · direct commit · @Nestor Colt

**Bring the five fleet stores live on NATS back into Redis with state-copy --back, counting by default, never lowering a counter or replacing a newer Redis value**

This change adds a `--back` mode to state-copy that migrates the five fleet stores currently living on NATS back into Redis. By default it runs in counting mode so you can preview impact before committing. Safety checks ensure the migration never lowers an existing counter value or overwrites a Redis entry that's already newer than the one being copied, preventing accidental data loss or regressions during the transition. This matters because it lets us safely consolidate fleet store data back onto Redis without risking corruption of live counters or clobbering fresher writes already present there.

### 2026-12-22 · 56c9c1583d5e · direct commit · @Nestor Colt

**Point the refresh race test at the lookup that reads Redis**

I've updated the refresh race test to target the lookup path that actually reads from Redis, instead of a different lookup that was bypassing that logic. This matters because the test was previously exercising the wrong code path, meaning it could pass without truly verifying how the system behaves under concurrent refresh conditions against the real cache. Now the test accurately reflects production behavior, making it a reliable safeguard against future regressions in refresh handling.

### 2026-12-22 · 48428293743c · direct commit · @Nestor Colt

**Say when NATS did not take the end of a revoked hive's bus credential, on every run, and never refuse a master list only NATS missed**

This change makes sure that when a hive's bus credential is revoked, we now clearly report it if NATS failed to deregister the ending credential, and we repeat that warning on every subsequent run until it's resolved rather than mentioning it once and going silent. It also fixes a bug where the system would wrongly reject a master list update simply because NATS alone was out of sync, even though every other check passed. This matters because operators previously had no persistent visibility into stuck NATS cleanups, and valid credential updates could be blocked by a single lagging subsystem instead of just that subsystem's state being flagged for follow-up.

### 2026-12-22 · 188556d9f725 · direct commit · @Nestor Colt

**End the Redis login of a revoked hive before NATS is asked, and hand out a service login that landed even when NATS goes away before the sweep**

This change reorders the revocation flow so that a hive's Redis session is terminated immediately upon revocation, rather than waiting on NATS to confirm the action first; this closes a window where a revoked hive could keep using its credentials if NATS was slow or unreachable. It also ensures that a service login which succeeded is still returned to the caller even if NATS disconnects before the follow-up sweep runs, preventing a successful login from being silently dropped due to an unrelated messaging failure.

### 2026-12-22 · e5f693a0d039 · direct commit · @Nestor Colt

**Finish a revocation's Redis steps before reporting that NATS missed it, so a NATS outage never keeps the Redis user**

This change reorders revocation handling so that all Redis cleanup steps complete before the system checks whether NATS successfully received the revocation notification. Previously, if NATS was down or unreachable, the process could bail out early and leave stale Redis user data behind, effectively keeping a revoked user active. Now Redis state is always fully updated first, and only afterward does it report any NATS delivery failure, ensuring a NATS outage never prevents proper revocation of access in Redis.

### 2026-12-22 · 50456ea1317f · direct commit · @Nestor Colt

**Decide every login write from Redis and report a revocation NATS missed as incomplete**

This change makes Redis the single source of truth for login session writes instead of trusting NATS confirmations alone. Previously, if a revocation message from NATS was missed or delayed, the system could incorrectly treat the logout as complete even though the session state hadn't actually changed. Now, every login write decision is verified against Redis directly, and if a revocation isn't reflected there, it's correctly reported as incomplete rather than silently succeeding. This prevents stale or revoked sessions from being treated as valid and closes a gap where missed messaging could leave security-sensitive state inconsistent.

### 2026-12-22 · 0ec0e7072ec0 · direct commit · @Nestor Colt

**Write hive records and logins to both state stores when asked, with Redis as the only write authority**

This update makes hive records and login data write to both the legacy store and Redis simultaneously when dual-write mode is enabled, while designating Redis as the sole source of truth for confirming successful writes. It matters because it allows us to safely migrate data to Redis incrementally, validating consistency between both stores under real traffic, without risking data integrity or availability if the legacy store lags or fails, since Redis alone determines whether an operation is considered complete.

## v2.17.1545 · 2026-12-22

### 2026-12-22 · c91f2d53e29e · direct commit · @Nestor Colt

**Count unit shards behind the protected executor in the baseline lookups, and read a job behind it in the promotion watch and the queue retry.**

This change routes unit shard counting through the protected executor when establishing baseline lookups, and similarly wraps job reads behind the executor during promotion watches and queue retries. By funneling these read paths through the same protection layer used elsewhere, we avoid race conditions and inconsistent state when shards or jobs are concurrently modified, ensuring counts and reads reflect a consistent snapshot. This reduces the chance of flaky promotion decisions or retry loops caused by reading stale or partially-updated data during normal operation.

## v2.17.1544 · 2026-12-22

### 2026-12-22 · 956553fb9212 · direct commit · @Nestor Colt

**Run fifteen more jobs through the protected executor: nine focused proof jobs, both swarm image jobs, both worker image jobs, the worker base copy and the dev test count record.**

This change routes fifteen additional jobs—nine focused proof tasks, both swarm image builds, both worker image builds, the worker base copy, and the dev test count recording—through the protected executor instead of running them unguarded. Doing so ensures these steps benefit from the same safeguards (retries, failure handling, consistent logging, and resource limits) already applied elsewhere, reducing the chance of silent failures or inconsistent behavior across the build and test pipeline, and making the overall process more reliable and easier to diagnose when something goes wrong.

## v2.17.1543 · 2026-12-22

### 2026-12-22 · 304f8e1ba9c9 · direct commit · @Nestor Colt

**Name the changelog fragment after the branch the change lands from.**

Name the changelog fragment after the branch the change lands from.

### 2026-12-22 · 803dc4341bf1 · direct commit · @Nestor Colt

**Pin the paging, client and usage of the verdict expiry command in tests.**

Pin the paging, client and usage of the verdict expiry command in tests.

### 2026-12-22 · eb9a9b09cba6 · direct commit · @Nestor Colt

**Expire static and test lab verdicts seven days after their write, with a command for the stored ones.**

Expire static and test lab verdicts seven days after their write, with a command for the stored ones.

## v2.17.1542 · 2026-12-22

### 2026-12-22 · fe7bdda4ed2a · direct commit · @Nestor Colt

**Read a job behind the protected executor under its caller's name in every reader that decides a release, a gate or a requeue, and page job listings past one hundred rows.**

This change ensures that every place deciding whether to release, gate, or requeue a job now reads that job's data through the protected executor while explicitly running as the original caller, rather than under an unintended or elevated identity, closing a gap where permission checks could be bypassed or misattributed. It also adds pagination to job listing queries so results beyond one hundred rows are fetched in pages instead of in one unbounded call, improving reliability and performance as job volumes grow, and preventing timeouts or excessive memory use on large listings.

### 2026-12-22 · 826a10003a45 · direct commit · @Nestor Colt

**Never copy a hive login with state-copy, and refuse a cutover that adds them before it writes anything**

This change ensures that state-copy operations never duplicate a hive login, preventing accidental creation of conflicting or redundant login entries during routine copies. Additionally, if a cutover operation would introduce a hive login that doesn't already exist, the system now checks and refuses the operation before any writes occur, rather than partway through. This avoids leaving the system in an inconsistent or partially-updated state, making cutovers safer and failures easier to diagnose since they happen upfront instead of mid-process.

### 2026-12-22 · 65862bec2896 · direct commit · @Nestor Colt

**Let state-copy only add hive logins NATS lacks, and refuse while any login differs or only NATS holds it**

This change tightens how state-copy syncs hive logins into NATS: instead of overwriting NATS with whatever hive has, it now only adds logins that NATS is missing, and refuses to proceed if any shared login has mismatched data or if a login exists only in NATS but not hive. This prevents accidental data loss or silent overwrites during sync, making the copy operation safer and more predictable when the two stores have diverged, at the cost of requiring manual resolution for conflicting or NATS-only entries rather than auto-fixing them.

## v2.17.1541 · 2026-12-22

### 2026-12-22 · 51acc3f48776 · direct commit · @Nestor Colt

**Put the Semgrep feature tests back on the light runner pool, since their two fixture workers now fit its memory limit.**

We moved the Semgrep feature tests back onto the light runner pool. Since these tests now only spin up two fixture workers instead of more, their memory footprint fits comfortably within the light pool's limits, so there's no need to keep them on the heavier, more expensive runner pool. This change lowers CI costs and keeps resource allocation matched to actual usage without affecting test coverage or reliability.

## v2.17.1540 · 2026-12-22

### 2026-12-22 · be0a998c3e42 · direct commit · @Nestor Colt

**Keep dead or revoked hive logins out of the NATS login store on state-copy, and let verify leave out what a heartbeat moves**

This change makes sure that when hive login state gets copied into the NATS login store, logins that are dead or revoked are filtered out rather than carried over, preventing stale or invalid credentials from lingering in the store. It also updates the verification logic so it tolerates logins being removed mid-check if a heartbeat has legitimately moved them, avoiding false-positive mismatches caused by normal concurrent activity. Together these changes keep the login store accurate and stop verify from flagging harmless races as errors.

### 2026-12-22 · 9b2d67e2009c · direct commit · @Nestor Colt

**Send the ledger snapshots last in a metrics flush, so a controller pod replaced early no longer loses its quota samples and tick rows, and copy the fleet dashboard definition and the packaged plan into the swarm image, with a check that every repository file the image's modules read is copied.**

This change reorders the metrics flush so ledger snapshots—quota samples and tick rows—are sent last, ensuring that if a controller pod gets replaced mid-flush, it doesn't lose that data before it's written out. It also bundles the fleet dashboard definition and packaged plan directly into the swarm image, and adds a verification step confirming every repository file the image's modules depend on at runtime is actually copied in. Together these prevent silent data loss during pod churn and catch missing files before they cause runtime failures in production.

### 2026-12-22 · 384181c6e106 · direct commit · @Nestor Colt

**Drop the test lines and feature map clause about the hive files key nothing writes now.**

I removed leftover references to the "hive_files" feature map key and its associated test assertions, since nothing in the codebase actually writes that key anymore. Keeping it around was misleading and risked confusing future debugging or validation, since it implied a data path that no longer exists. This cleanup keeps the feature map schema and test suite accurate and aligned with current write behavior, reducing the chance someone relies on stale documentation or dead test coverage.

### 2026-12-22 · 9b1490719acc · direct commit · @Nestor Colt

**Drop the two Redis writes of the ledger modules that nothing reads.**

This change removes two Redis write operations in the ledger module that were storing data nothing in the system ever reads back. By eliminating these dead writes, we cut unnecessary Redis load and simplify the codebase, making it easier to reason about what state actually matters. It reduces risk of confusion for future maintainers who might assume these values serve a purpose, and slightly improves performance by avoiding pointless I/O on every ledger operation.

## v2.17.1539 · 2026-12-22

### 2026-12-22 · 531e40281866 · direct commit · @Nestor Colt

**Run the worker hive chart proof and image build through the protected executor.**

We routed the worker hive chart proof and image build steps through the protected executor, which is the same guarded execution path already used for sensitive build stages. This means these steps now benefit from the extra safety checks and consistent error handling that path provides, reducing the risk of partial or unsafe builds slipping through, and keeping the build pipeline's behavior uniform across all critical operations rather than treating this one inconsistently.

## v2.17.1538 · 2026-12-22

### 2026-12-22 · 3f942014b1d4 · direct commit · @Nestor Colt

**Read the graded workflow's name before its type narrows, so the strict type gate holds the lane rule at no errors.**

This change captures the graded workflow's name before any type-narrowing logic runs, ensuring the strict type gate can still correctly enforce the lane rule requiring zero errors. Previously, reading the name after narrowing risked losing access to the correct value once the type was refined, which could let the validation silently misbehave. Grabbing the name early guarantees the check reliably reflects the intended workflow, keeping the strict gating logic accurate and preventing subtle validation bugs from slipping through.

### 2026-12-22 · 2921c5766820 · direct commit · @Nestor Colt

**Read the graded workflow's name through the lane rule's mapping helper.**

This change updates how we look up the graded workflow's name, now routing it through the lane rule's own mapping helper instead of accessing it directly. It's a small fix, but it keeps the logic consistent with how other parts of the system resolve workflow names, reducing the risk of mismatches or bugs if the underlying data structure changes later. Since this touches a core lookup path, it helps ensure grading results stay accurate and maintainable going forward.

### 2026-12-22 · 93318b314fc7 · direct commit · @Nestor Colt

**Expect the lane exemption of executor calls in the edited job sweep.**

I've updated a test expectation in the edited job sweep logic so that it correctly accounts for the lane exemption applied to executor calls. Previously the test didn't reflect this exemption, which could have masked incorrect behavior or caused false failures. This small fix ensures our tests accurately validate that executor calls are properly exempted from lane restrictions during the sweep process, keeping our test suite trustworthy as the underlying logic evolves.

### 2026-12-22 · 54d7bc3e2167 · direct commit · @Nestor Colt

**Exempt an executor call from the hosted lanes by the recipes the installed executor carries, and read gate modules from carried jobs too.**

This change updates how executor calls are evaluated against hosted lane restrictions by exempting them based on the recipes the installed executor itself carries, rather than some other criteria, so executors bundling their own recipes aren't incorrectly blocked. It also updates the gate-module lookup logic to read from carried jobs as well, ensuring gating checks see the full set of jobs an executor brings along. Together these fixes prevent valid executor configurations from being wrongly rejected by lane or gate checks, improving reliability for setups that package recipes or jobs directly with the executor.

### 2026-12-22 · e022b67a22f6 · direct commit · @Nestor Colt

**Count the jobs behind the protected executor in the runner sweep.**

This change updates the runner sweep to also count jobs running behind the protected executor, not just the ones it was already tracking. Without this, the sweep could underreport how many jobs are actually in flight, making it harder to monitor system load or detect stuck/backed-up work hidden behind the protected executor. It's a small, low-risk fix that improves the accuracy of job accounting during sweeps, giving a clearer picture of real execution activity.

### 2026-12-22 · 080c168a07b2 · direct commit · @Nestor Colt

**Assert what an executor job without its own grant inherits, and count uv callers inside carried jobs.**

This change adds test coverage confirming that an executor job without its own grant correctly inherits permissions from its parent context, closing a gap where that fallback behavior was previously untested. It also adds counting of "uv" caller references inside carried jobs, giving visibility into how often that dependency pattern appears within nested job executions. Together these tests reduce the risk of silent regressions in permission inheritance and help track usage of uv across carried jobs over time.

### 2026-12-22 · 376708083287 · direct commit · @Nestor Colt

**Run thirteen jobs of eight standalone workflows through the protected executor: chaos, CI lab image, Codex cache, coverage stability, runner reachability, startup stages, test leaks and worker resources.**

This change routes thirteen jobs across eight standalone workflows—chaos testing, CI lab image builds, Codex cache handling, coverage stability, runner reachability checks, startup stage validation, test leak detection, and worker resource checks—through the protected executor instead of running them independently. Consolidating execution this way ensures consistent safeguards, resource limits, and failure handling across previously isolated workflows, reducing the risk of untracked or unguarded runs and making behavior more predictable and easier to audit across the project's automation.

## v2.17.1537 · 2026-12-22

### 2026-12-22 · fe1e6829971c · direct commit · @Nestor Colt

**Name account rows by index in the quota conflict error when two rows share a harness and account name, so a changed row is never hidden by its twin.**

This fix addresses an edge case in the quota conflict error reporting: when two account rows shared the same harness and account name, the error message could reference the wrong row, effectively hiding which specific entry had actually changed. Now each account row is identified by its index in the error output, ensuring that duplicate harness/account name combinations are distinguished correctly. This prevents confusing or misleading error messages and makes it easier to pinpoint exactly which row caused the quota conflict when troubleshooting configuration issues.

### 2026-12-22 · 48166154527c · direct commit · @Nestor Colt

**Name every input that differs in the quota step's inputs changed error, with both values when they are numbers, so the next conflict shows which field moved; the step still fails as before.**

When the quota step detects that inputs changed mid-run, the error message now lists every field that actually differs instead of a generic notice, and for numeric fields it includes both the old and new values. This makes it immediately clear which specific input moved and by how much, speeding up diagnosis of conflicting or stale data without changing the underlying behavior—the step still fails exactly as it did before.

## v2.17.1536 · 2026-12-22

### 2026-12-22 · 5e0e1c6bb0e3 · direct commit · @Nestor Colt

**Type the conditions JSON writer's record as Any, the type json.dumps takes, since the strict type gate reports the index record's partly unknown type against any other parameter type and held dev red at 406 errors over 405.**

I updated the type annotation on the conditions JSON writer's record parameter to Any, matching what json.dumps actually accepts. The strict type checker was flagging the index record's partly unknown type whenever it was passed against a more specific parameter type elsewhere, which pushed our dev error count to 406 instead of the expected 405. This is a minimal, low-risk fix that unblocks the type gate without changing runtime behavior, keeping the build green while preserving accurate typing for the json serialization call.

### 2026-12-22 · b551333daa2d · direct commit · @Nestor Colt

**Keep the closed sync window failure when the hive rollout lease cannot be read back, saying its state is unknown, and correct the hive docs on freed leases and older hook images.**

This change ensures that if the sync window check cannot read back the hive rollout lease after closing it, the operation now fails with a clear "state unknown" error instead of silently proceeding or masking the problem. This matters because an unreadable lease could leave the rollout state ambiguous, risking unsafe deployments during a supposedly closed sync window. Additionally, the hive documentation has been corrected to accurately describe how leases are freed and to fix outdated guidance about older hook images, preventing operator confusion.

### 2026-12-22 · 4427e38d2a01 · direct commit · @Nestor Colt

**Say in a closed sync window failure whether the hive rollout lease was freed or is still held with its release failed mark, instead of always saying it was freed.**

When a closed sync window causes the hive rollout lease logic to bail out, the failure message now accurately reports whether the lease was actually freed or whether it is still held because the release attempt itself failed, rather than always claiming it was freed. This avoids misleading operators into thinking a lease is available when it's actually stuck, which could otherwise lead to confusing double-lease conflicts or wasted debugging time chasing a false "freed" state.

### 2026-12-22 · c088c4c561d0 · direct commit · @Nestor Colt

**Make the Semgrep scan and its fixture tests pass on dev again: read pending fresh proofs with counted hash scans, correct four rules that flagged correct code without adding an exception to any rule, flag a stop loop that sleeps in both its try body and its handler, and run the fixture tests with two workers in one process, since the plain command starts one per node core and ran the light runner out of memory.**

This change restores the Semgrep scan and its fixture tests on the dev branch. The scan now reads pending fresh proofs using counted hash scans, and four rules that were incorrectly flagging valid code have been fixed directly rather than suppressed with exceptions, keeping the ruleset strict and trustworthy. A new rule now flags a stop loop that sleeps in both its try body and its handler, catching a subtle bug pattern. Finally, the fixture test runner is now invoked with two workers in a single process instead of letting it spawn one per node core, since the unrestricted default was exhausting memory on the lightweight CI runner.

## v2.17.1535 · 2026-12-22

### 2026-12-22 · 9a624fe8a7da · direct commit · @Nestor Colt

**Install the protected executor candidate with the job carriers, generate the installed file with the same writer as its fixture and proof, and run the Semgrep feature tests on the standard pool, since the light pool's 1.5 GiB limit killed all six runners that hosted them this evening.**

This change moves the Semgrep feature test suite from the lightweight CI pool to the standard pool, since the light pool's 1.5 GiB memory cap was causing all six runners hosting these tests to be killed this evening. It also installs the protected executor candidate alongside the existing job carriers and ensures the installed file is generated using the same writer logic as its fixture and proof, keeping test setup consistent and preventing the resource exhaustion that disrupted CI runs.

### 2026-12-22 · a279ef50c137 · direct commit · @Nestor Colt

**Add a general job carrier to the protected executor: six job recipes, one per named secret set, run a caller's job composite from the admitted commit through the protected-job dispatcher. A carried job runs with its caller's own permissions, admission bounds its minutes, and an outsider's job runs on a hosted runner without secrets.**

This change introduces a general job carrier within the protected executor, offering six job recipes—one for each named secret set—that run a caller's job composite from the admitted commit through the protected-job dispatcher. Each carried job executes with the caller's own permissions, with admission controls limiting its runtime in minutes, while jobs from outsiders are safely confined to a hosted runner without access to secrets. This matters because it standardizes how trusted and untrusted contributions are handled, preserving security boundaries while allowing flexible, permission-aware job execution across different secret contexts.

## v2.17.1534 · 2026-12-22

### 2026-12-22 · 26f2b463c5bf · direct commit · @Nestor Colt

**Read the legacy names keys before the names store when state-copy copies it, so a store row written meanwhile wins, and scan them 500 at a time**

This change fixes a subtle race condition during state-copy migrations involving account names. Previously the names store could be read before the legacy names keys, meaning if a write happened to the store in between the two reads, the newer store value could be overwritten by stale legacy data. Now the legacy keys are read first, so any row written to the store during the copy correctly takes precedence. Additionally, the legacy keys are now scanned in batches of 500 instead of all at once, reducing memory pressure and improving reliability on large datasets.

### 2026-12-22 · 01ab8218e359 · direct commit · @Nestor Colt

**Carry every legacy names key into the names store when state-copy copies it, so the bus keeps old rows, aliases and counters**

This change updates the state-copy logic so that when the legacy names data is migrated into the new names store, it carries over every key from the old structure—not just the primary entries—including historical rows, aliases, and counters. Previously these extra fields could be dropped during the copy, causing the bus to lose track of aliases or counters tied to older records. Now the full legacy structure is preserved, ensuring continuity and preventing silent data loss when upgrading or copying state between versions.

## v2.17.1533 · 2026-12-22

### 2026-12-22 · e9ba5424dd7c · direct commit · @Nestor Colt

**Add the changelog entry for the closed sync window acquire fix.**

This change adds a changelog entry documenting a fix related to acquiring a closed sync window. It doesn't alter any functional code, but ensures the fix is properly recorded for release notes and future reference, keeping the project history clear so operators and users can see what issues have been addressed in upcoming releases.

### 2026-12-22 · f0832d51e311 · direct commit · @Nestor Colt

**Pick the closed sync window of the kind acquire proof half a year away from today, and document how the acquire Job's pod failure policy treats an older hook image and an evicted pod.**

This update locks in a maintenance sync window roughly six months out specifically for the "acquire proof" job type, ensuring it's scheduled during a period we've already validated as closed and safe from conflicting changes. Alongside this, we've added documentation clarifying how the acquire Job's pod failure policy behaves in two edge cases: when it encounters an outdated hook image and when a pod is evicted mid-run. This prevents ambiguity in production about whether such failures should be retried, ignored, or escalated, reducing operational guesswork during incident response.

### 2026-12-22 · ea7d9be13bf5 · direct commit · @Nestor Colt

**Fail the hive rollout acquire Job on its first pod when the sync window is closed, by giving WindowClosed its own exit code and a pod failure policy for it, so a closed window costs one pod per Argo CD sync attempt instead of four while every other failure keeps its three retries.**

We've updated the hive rollout acquire Job so a closed sync window gets its own distinct exit code paired with a dedicated pod failure policy, causing the Job to fail outright after just one pod instead of burning through all four retries. This means each Argo CD sync attempt that hits a closed window now wastes only a single pod rather than four, speeding up feedback and reducing wasted compute, while all other failure types are unaffected and still retry up to three times as before.

## v2.17.1532 · 2026-12-21

### 2026-12-22 · e90c3a856b46 · direct commit · @Nestor Colt

**Run the API at two replicas by default and roll every replica count with the api.rollout values, defaulting to zero surge and one unavailable so a rollout needs no room beyond the replica count and one pod keeps serving, with a disruption budget on by default and one surge as an opt in.**

This change sets the API to run with two replicas by default and makes replica counts and rollout behavior configurable together through the api.rollout values. Rollouts now default to zero surge and one pod unavailable, meaning updates no longer require extra capacity beyond the normal replica count while still keeping at least one pod serving traffic throughout the rollout. A pod disruption budget is now enabled by default to protect availability during voluntary disruptions, and operators who want faster rollouts can opt in to one surge pod instead. This reduces resource overhead during deploys while keeping the service resilient by default.

## v2.17.1531 · 2026-12-21

### 2026-12-21 · 9b99a9355799 · direct commit · @Nestor Colt

**Read a bus state store's wide bulk read through one wildcard consumer and page narrower ones under the payload limit**

This change updates how we pull large batches of data from the bus state store: instead of issuing many narrow queries, we now try a single wide wildcard read first, and only fall back to paging through narrower queries, respecting the payload size limit, if that wide read isn't feasible. This reduces the number of round trips for big reads in the common case while still guaranteeing we never exceed payload limits on larger datasets, improving throughput without risking oversized responses.

## v2.17.1530 · 2026-12-21

### 2026-12-21 · 09017ea4b6af · direct commit · @Nestor Colt

**Assert the pending raise handed to quota_accept in the admission regression test instead of the value the test itself set.**

This change tightens up the admission regression test so it verifies the actual pending raise value that gets passed into quota_accept, rather than just re-checking the value the test itself had set earlier. Previously the test could pass even if quota_accept received a corrupted or stale raise amount, since it was effectively comparing against its own setup data instead of the real argument flowing through the code path. Now the assertion catches that class of bug, making the test a more reliable guard against regressions in how pending raises are threaded through quota acceptance.

### 2026-12-21 · 96f615334deb · direct commit · @Nestor Colt

**Stop the quota recheck from failing a tick pass on a refreshed account reading time or on a pending raise moved by the same pass's admission, neither of which the quota worker reads, and apply the fresh reading times with the computed decision.**

This change fixes the quota recheck so that a tick pass no longer fails just because an account's reading time was refreshed or a pending raise was moved during that same pass's admission, since the quota worker doesn't actually consult either of those values. It also ensures the freshly computed reading times are applied together with the resulting decision, avoiding stale or inconsistent state. This prevents false negatives that could block valid ticks and keeps account timing data accurate after admission processing.

## v2.17.1529 · 2026-12-21

### 2026-12-21 · 7d8679253e37 · direct commit · @Nestor Colt

**Roll the singleton API with one surge and zero unavailable, so a rollout keeps the old pod serving until the new one is ready instead of stopping it before the new pod schedules.**

This change updates the singleton API's rollout strategy to use one surge and zero unavailable pods, meaning the old pod now keeps serving traffic until the new pod is fully ready before being removed. Previously, the old pod could be terminated before the replacement scheduled, risking a brief gap in availability. With this fix, deployments roll out more safely, avoiding downtime during updates and ensuring continuous service for consumers of the API while new versions are rolled out.

### 2026-12-21 · 4df5d4059640 · direct commit · @Nestor Colt

**Place every hive rollout and storage Job on its hive worker's node through one shared swarm.hivePlacement helper, so rollout hooks stop landing on CI boxes.**

We added a shared swarm.hivePlacement helper and wired it into every hive rollout and storage Job, ensuring each Job's affinity and tolerations target the same node as its hive worker. Previously, rollout hooks and storage Jobs could be scheduled onto arbitrary CI nodes, risking inconsistent placement, slower cross-node data access, and unpredictable failures when hive-specific resources weren't locally available. Centralizing this logic in one helper keeps placement rules consistent across all Job types, makes future adjustments easier to apply everywhere at once, and guarantees hive-related workloads always run alongside the correct worker.

## v2.17.1528 · 2026-12-21

### 2026-12-21 · 9bbac46ba86f · direct commit · @Nestor Colt

**Spy on the real HTTPS connection class in the reachability certificate test, since http.client's own constructor resolves its parent through the module name a replaced class would shadow.**

I fixed the reachability certificate test so it spies on the actual `http.client.HTTPSConnection` class instead of swapping in a replacement. The previous approach broke because `http.client`'s own constructor looks up its parent class by module name internally, so a stand-in class would get shadowed and never actually intercept the real connection logic. By patching the genuine class directly, the test now reliably observes and verifies certificate-related behavior without silently failing to hook into the real HTTPS connection flow.

### 2026-12-21 · 2ecc91b8963a · direct commit · @Nestor Colt

**Let the reachability probe's HTTPS connection use the standard library's verifying default context instead of passing one, clearing the last new Sonar certificate validation finding on dev.**

This change removes the custom SSL context previously passed to the reachability probe's HTTPS connection, letting it fall back to Python's standard library default context, which performs proper certificate verification. Previously, the custom context likely skipped or weakened validation, which Sonar flagged as a security risk. Using the verified default context resolves that last outstanding certificate validation finding on dev, improving our security posture without affecting the probe's functionality.

### 2026-12-21 · 943669ba8383 · direct commit · @Nestor Colt

**Verify every reachability HTTPS certificate and build recipe secret references through one helper, clearing the three new Sonar vulnerabilities on dev.**

This change fixes three Sonar-flagged vulnerabilities on dev by enforcing proper TLS certificate verification for all reachability HTTPS checks instead of skipping validation, which previously exposed connections to man-in-the-middle risks. It also consolidates how recipe secret references are built into a single shared helper, removing duplicated, inconsistent logic that could have led to insecure or incorrect secret handling. Centralizing this logic makes future audits easier and reduces the chance similar issues reappear elsewhere in the codebase.

### 2026-12-21 · 5b1d72ca80fa · direct commit · @Nestor Colt

**Drive the five lines the coverage ratchet lost through deterministic tests: delete a named stats cache shared file instead of whichever one the directory lists first, race a projected Redis state write under a set deadline, run a scheduler change past its deadline on a fake clock, and refresh a legacy quota runtime with an ended deadline**

This change adds targeted tests to recover coverage the ratchet had flagged as lost. One test ensures the stats cache deletes a specifically named shared file rather than trusting directory listing order, preventing accidental deletion of the wrong file. Another races a projected Redis state write against a fixed deadline to confirm timeout handling works correctly. A third drives a scheduler change past its deadline using a fake clock to verify expiry logic fires as expected. The last refreshes a legacy quota runtime whose deadline has already passed, confirming stale state is handled safely rather than silently ignored.

### 2026-12-21 · a89dceb55be3 · direct commit · @Nestor Colt

**Stub the native login check in the validated stale report test and scope the feature map entry to the claude ai slot launch**

This change updates the validated stale report test to stub the native login check so it no longer depends on real authentication state, keeping the test reliable and focused on its actual purpose. It also narrows the feature map entry so it only applies to the Claude AI slot launch rather than being applied more broadly, preventing it from unintentionally affecting unrelated flows. Together these tweaks reduce flakiness and tighten the scope of the feature flag to just where it's needed.

### 2026-12-21 · ab327e622771 · direct commit · @Nestor Colt

**Find the quick recipe runner line by content in the remaining launcher tests, since the fallback shell's unset lines moved it off a fixed position**

This change updates the remaining launcher tests to locate the quick recipe runner line by searching for its content rather than assuming a fixed line position. Previously, tests relied on a static index to find this line, but changes to the fallback shell added extra unset lines that shifted its position, breaking those tests. By matching on content instead, the tests become resilient to future layout changes in the generated script, reducing flakiness and maintenance overhead going forward.

### 2026-12-21 · 5b08e80319c3 · direct commit · @Nestor Colt

**Guard the standalone claude ai rehome on the report's own pending state, not source binding evidence**

This change fixes the logic that decides whether a standalone Claude AI report should be rehomed: it now checks the report's own pending status rather than relying on whether the source binding already has evidence attached. Previously, evidence present on the source binding could incorrectly block or allow a rehome regardless of the report's actual state, leading to reports being moved or left in place inconsistently. Guarding on the report's own pending flag ensures rehoming only happens when appropriate, improving reliability of report routing.

### 2026-12-21 · ef91c8e274a5 · direct commit · @Nestor Colt

**Guard the standalone claude ai rehome on source binding evidence and drop stale profile env before a dead pane's shell**

This update tightens how a disconnected session gets reattached to the standalone Claude AI interface: it now checks for actual source-binding evidence before rehoming, rather than assuming the pane is still valid. It also clears out stale profile environment variables before falling back to a dead pane's shell, preventing leftover settings from bleeding into a fresh session. Together these changes reduce the chance of silently attaching to the wrong context or carrying over outdated environment state when a pane has died, making session recovery more reliable and predictable.

### 2026-12-21 · 1a0c3b006f44 · direct commit · @Nestor Colt

**Assert the swarm env and hive join render the state bus buckets through the swarm.stateBusBuckets include, and plant a fault for the state cutover chart gate.**

This change adds targeted checks confirming that both the swarm environment setup and the hive join process correctly render their state bus buckets by way of the shared swarm.stateBusBuckets include, rather than duplicating that logic inline. It also deliberately plants a fault tied to the state cutover chart gate, which acts as a tripwire to verify that our gating checks actually catch problems during the cutover process. Together these additions give us confidence that the shared bucket configuration stays consistent across both paths and that the cutover gate is genuinely effective rather than silently passing.

### 2026-12-21 · 2e7d5dce3a8e · direct commit · @Nestor Colt

**Keep machine.targets for hive remove next to the new saved machine listing**

This update reorders the hive remove logic so that the machine.targets cleanup now sits directly alongside the newly saved machine listing instead of being handled separately. It's a small structural fix that keeps related code together, making it easier to follow and maintain, while ensuring the targets data stays properly synced whenever the machine list is updated during a hive removal operation.

### 2026-12-21 · b313ae9be3c9 · direct commit · @Nestor Colt

**Disable unreachable hive machines in the operator herdr sync instead of deleting them**

When the operator's herdr sync finds a hive machine it can't reach, it now disables that machine instead of deleting it outright. This protects against accidentally losing machine configuration and history due to a transient network blip or temporary outage, since the machine can be re-enabled once it's reachable again rather than needing to be recreated from scratch. Deletion remains available for cases where removal is genuinely intended, but unreachability alone no longer triggers destructive cleanup.

### 2026-12-21 · 1d822be7d1da · direct commit · @Nestor Colt

**Type the cutover's env entry and narrow the rejoin test's index store, so both files are back at zero type errors**

I added an explicit type annotation to the environment entry used during cutover, and narrowed the index store type referenced in the rejoin test. Previously these spots were untyped or loosely typed, which let type errors creep in. With these small fixes, both files now pass type checking cleanly with zero errors, keeping the codebase consistent and making future changes safer since the compiler will catch mismatches early instead of letting them slip through silently.

### 2026-12-21 · 4822ac00dd54 · direct commit · @Nestor Colt

**Install the protected execution candidate at its protected workflow identity**

This change ensures that when a protected execution candidate is installed, it's registered under its correct protected workflow identity rather than a generic or mismatched one. This matters because downstream systems rely on accurate identity tagging to apply the right security policies, permissions, and validation checks; without this fix, a candidate could be installed under the wrong identity, potentially bypassing protections or causing workflow failures. The accompanying tests and supporting files validate this behavior across relevant scenarios.

### 2026-12-21 · 0e06ac3ad805 · direct commit · @Nestor Colt

**Resolve the runner trust executor import from the script's own checkout when run by path**

I updated the runner so that when it's launched by path, it resolves the trust executor import from the script's own checkout rather than relying on whatever happens to be on the current Python path. This matters because previously the runner could accidentally pick up a different, possibly stale or mismatched version of the trust executor module from another location, leading to inconsistent or incorrect behavior. Now the import is pinned to the exact code checked out alongside the running script, making execution more predictable and reliable, especially in setups where multiple checkouts or versions might coexist on disk.

### 2026-12-21 · a4e6b7b5893b · direct commit · @Nestor Colt

**Exempt unconditionally hosted jobs from the docker-pool service check**

We've updated the job scheduling logic so that jobs configured to run unconditionally on a host are no longer blocked by the docker-pool availability check. Previously, these jobs could fail or stall if the docker-pool service check didn't pass, even though they were meant to run regardless of conditions. Now they'll proceed as intended, ensuring critical unconditional jobs execute reliably without depending on docker-pool status, reducing unnecessary failures and improving overall job scheduling robustness.

### 2026-12-21 · 95dbc4443e1c · direct commit · @Nestor Colt

**Fix reader findings on the service-container carrier**

This change addresses reader-reported issues in the service-container carrier component, tightening validation and correcting edge-case handling across seven files. The updates improve the reliability and correctness of how services are carried and processed, reducing the risk of subtle bugs slipping through unnoticed. While the changes are relatively small in scope, they close gaps identified during review that could otherwise lead to inconsistent behavior or harder-to-diagnose failures down the line, making the carrier logic more robust overall.

### 2026-12-21 · 091bd2987030 · direct commit · @Nestor Colt

**Carry native service container recipes for protected execution**

This update adds native service container recipes so sensitive code runs in isolated, protected environments rather than in-process. Across eleven files, the changes build out the infrastructure needed to package and carry these recipes alongside the app, touching configuration, build steps, and supporting logic. It matters because moving execution into dedicated containers strengthens security boundaries, reduces exposure of sensitive operations to tampering, and keeps protection mechanisms consistent regardless of the host environment, which is important as the project scales its security guarantees.

### 2026-12-21 · b6bbaf963561 · direct commit · @Nestor Colt

**Fix the anton runner pool table the reader found for sonar and sonar-prepare**

I corrected the Anton runner pool table name used by the sonar and sonar-prepare jobs, which had been flagged as incorrect by the reader. This small fix updates four lines across three files so both jobs point to the right pool, preventing them from failing or running on an unintended set of runners going forward.

### 2026-12-21 · 78608b78a9be · direct commit · @Nestor Colt

**Move sonar-prepare to the standard pool alongside sonar**

I moved the sonar-prepare step into the same standard pool as the sonar step itself, rather than running it in a separate pool. This keeps related build tasks grouped together, reduces unnecessary cross-pool scheduling overhead, and ensures consistent environment and resource availability between preparation and analysis stages. It simplifies pipeline configuration and should make build behavior more predictable, since both steps now run under the same pool constraints and setup.

### 2026-12-21 · c0cf76cb6862 · direct commit · @Nestor Colt

**Keep the sonar pool changelog fragment off the lab name docs rule**

I added a changelog fragment for the sonar pool work while excluding it from the lint rule that flags lab-name documentation references, since that fragment doesn't pertain to lab naming. This prevents a false-positive lint failure during CI, keeping the build green without having to rename or restructure the fragment just to satisfy an irrelevant check.

### 2026-12-21 · 6d7ae4f708de · direct commit · @Nestor Colt

**Move the Tests workflow sonar job to the standard runner pool**

I moved the Sonar analysis job in the Tests workflow from its previous dedicated or specialized runner to the standard shared runner pool. This reduces infrastructure overhead and cost by relying on common CI capacity instead of maintaining separate runner resources just for this job. It also simplifies maintenance, since fewer custom runner configurations need to be tracked, and keeps behavior consistent with other jobs already using the standard pool, lowering the risk of configuration drift across workflows.

### 2026-12-21 · e86cbaa73cde · direct commit · @Nestor Colt

**Map the caller recipe exemption regression to its own feature entry**

This change adds a dedicated feature entry for the caller recipe exemption regression instead of letting it ride along under an unrelated or generic entry, giving it its own clear identity in the mapping. It matters because it keeps tracking accurate and traceable: anyone reviewing feature history or debugging related issues can now pinpoint exactly where this exemption logic was introduced or changed, rather than digging through a catch-all entry that obscures the connection.

### 2026-12-21 · a1f9bf7f92c5 · direct commit · @Nestor Colt

**Pin the retry-upload action to the digest-listing backend and grade a lane exemption against the installed recipe set**

This change locks the retry-upload action so it always targets the digest-listing backend specifically, removing ambiguity about which backend handles retries and preventing accidental routing to an unintended service. It also adds logic to evaluate a lane exemption against the currently installed recipe set, ensuring that exemption decisions reflect the actual recipes present rather than a stale or assumed configuration. Together these updates make retry behavior more predictable and keep exemption grading accurate as installed recipes change, reducing the risk of misrouted retries or incorrect exemption outcomes in production.

### 2026-12-21 · 52b295d771b4 · direct commit · @Nestor Colt

**Grade the independent caller fixture by the executor's own calling convention and track the candidate's carried jobs**

This change updates how we evaluate the independent caller fixture so it's graded using the executor's own calling convention instead of a mismatched or assumed one, preventing false failures or inaccurate results caused by convention mismatches. It also adds tracking of the jobs the candidate is carrying, giving better visibility into what work is attached to a candidate during evaluation. Together these fixes make test results more trustworthy and easier to debug when something goes wrong.

### 2026-12-21 · 0121ef94caa6 · direct commit · @Nestor Colt

**Grade executor callers against the installed contract and hold execution mints to their profile**

This change adds a validation layer that checks each executor caller against the contract actually installed on-chain before allowing it to run, rather than trusting configuration alone. It also restricts execution mints so they can only operate within the bounds defined by their own profile, preventing one mint from overstepping into another's permissions. Together these changes close a gap where a misconfigured or malicious caller could bypass intended restrictions, making execution safer and more predictable without changing normal day-to-day operation.

### 2026-12-21 · e4281beb8661 · direct commit · @Nestor Colt

**Carry native recipes, step state, transfers, execution authority and budgets in the protected execution candidate**

This change expands the protected execution candidate to carry everything needed to run a transaction safely end-to-end: the native recipe logic, per-step state tracking, transfer records, execution authority checks, and budget limits. Bundling these together closes gaps where steps could run without proper authorization or cost controls, making execution more robust and self-contained. It matters because it reduces the risk of partial or unauthorized execution and gives clearer accounting of resource usage during processing.

### 2026-12-21 · b8bed72f032e · direct commit · @Nestor Colt

**Defer the redis.exceptions import into the one test that needs it, so this fakeredis module never loads real redis at collection**

We moved the `redis.exceptions` import out of the module's top-level imports and into the single test function that actually needs it. Previously, importing this fakeredis test module at collection time pulled in real redis, which could slow or break collection in environments without redis properly available. By deferring the import to where it's used, the module stays lightweight and self-contained, avoiding unnecessary dependencies and reducing the risk of import-time failures during test discovery.

### 2026-12-21 · 22d69a636a7d · direct commit · @Nestor Colt

**Call _rejoin directly in its bad-index-record test, since the whole beat already hits a wider, pre-existing unguarded hive_state.index() read of its own**

This change updates a test to call `_rejoin` directly instead of going through the beat wrapper when checking behavior around a bad index record. The beat itself already performs an unguarded `hive_state.index()` read elsewhere, so routing through it added no extra safety and only obscured what the test was actually verifying. Calling `_rejoin` directly makes the test simpler and more precise without weakening coverage, since the underlying risk it was guarding against wasn't actually protected by the beat wrapper anyway.

### 2026-12-21 · 93c478246c96 · direct commit · @Nestor Colt

**Guard the rejoin's own index read, not only its refresh, so a malformed record logs and lets the beat go on instead of escaping uncaught**

We fixed the rejoin logic so that reading a device's own index entry is now wrapped in the same error handling as the refresh step. Previously, a malformed or unexpected record during that read could throw an uncaught exception and crash the beat loop; now it's caught, logged, and the process continues safely. This keeps one bad record from taking down the whole heartbeat cycle.

### 2026-12-21 · 656b5f548d5f · direct commit · @Nestor Colt

**Keep the member rejoin mocked in the write failure test, so its own registry.join refusal is still reached**

This fix corrects a test that checks what happens when a registry write fails during a member rejoin. Previously, the rejoin logic wasn't properly mocked, so the test could never actually reach the code path verifying that registry.join refuses to proceed after the failure. By keeping the member rejoin mocked, the test now correctly exercises that refusal path, ensuring the write failure handling is actually validated rather than silently skipped.

### 2026-12-21 · 6e98026149d0 · direct commit · @Nestor Colt

**Format the undrain_claimed signature and mark its new tests under the sweep race feature**

This change tidies up the formatting of the undrain_claimed function signature for better readability and gates its newly added tests behind the sweep race feature flag, ensuring they only compile and run when that feature is enabled. This keeps the test suite consistent with feature boundaries, prevents unrelated builds from being affected, and avoids confusion when reviewing or maintaining code tied to sweep race behavior.

### 2026-12-21 · 5124cb112ca8 · direct commit · @Nestor Colt

**Close the sweep's own undrain on the record it commits, not the one it read, and widen a rejoining member's refusal to a malformed hub reply**

This change fixes a subtle bug where the sweep process was marking the undrain flag as resolved on the version of the record it originally read, rather than on the updated record it actually commits back to storage. That mismatch could let a stale undrain marker linger incorrectly. Alongside this, a rejoining member now rejects the hub's reply more broadly when it's malformed, rather than only in narrow cases, preventing it from proceeding with bad or incomplete data that could destabilize its state.

### 2026-12-21 · d17d32ee192e · direct commit · @Nestor Colt

**Hold the purge claim's state amend call within the purge type baseline**

This change moves the state amend call for a purge claim so it now executes within the purge type baseline block instead of outside it. Previously the amend call could run in a context where the purge type baseline hadn't been established, risking inconsistent state. By containing the call within the baseline scope, we ensure the claim's state is only amended once the correct baseline conditions are confirmed, improving reliability of the purge process and preventing potential edge-case bugs during purge claim handling.

### 2026-12-21 · 50323b9d7991 · direct commit · @Nestor Colt

**Give the outage test's heartbeat stub the record a beat returns**

This change updates the outage test's heartbeat stub so it returns the record that a beat produces, matching the real behavior instead of a placeholder or mismatched value. It matters because the test now accurately reflects what callers of the heartbeat function receive, reducing the risk of false positives or missed bugs when outage handling logic depends on that returned record, and keeping the test suite trustworthy as a safeguard during future changes.

### 2026-12-21 · 1fcc929d8a82 · direct commit · @Nestor Colt

**Lift the sweep's own drain from a hive that beat during the scan, keep a returned hive indexed after a claimed purge, reconnect after an in-beat rejoin and re-read the index under the refresh lock**

This change fixes several timing edge cases in the hive sweep process. It ensures the sweep's own drain operation is correctly lifted when a hive beats during the scan, keeps a returned hive properly indexed even after a claimed purge, restores the connection after a rejoin that occurs mid-beat, and makes sure the index is re-read while holding the refresh lock. Together these fixes close small race windows that could otherwise leave hives incorrectly tracked or connections left stale, improving overall reliability of the sweep mechanism.

### 2026-12-21 · 06242698d616 · direct commit · @Nestor Colt

**Keep a hive that rejoins during the sweep's agent scan and let a beating member re-index itself**

This change makes the cluster sweep more resilient when a hive drops out and rejoins while the agent scan is still running: instead of treating it as gone, the sweep now recognizes the rejoin and keeps the hive in place. It also allows a member that is actively beating (sending heartbeats) to re-index itself rather than being skipped or flagged as stale. Together these prevent spurious removals and indexing gaps caused by timing races during scans, keeping cluster membership and indexing accurate under normal churn.

### 2026-12-21 · e1d373fa0627 · direct commit · @Nestor Colt

**Fix changelog overstatement and name the stale-group attribution risk the reader found**

I corrected the changelog entry that overstated what the previous fix actually covers, so we're not claiming broader coverage than what was delivered. I also explicitly documented the stale-group attribution risk that a reader flagged: the scenario where group membership data can be outdated at the time of attribution, potentially leading to incorrect results. Naming this risk directly in the docs ensures future readers and maintainers understand the known limitation rather than discovering it independently or assuming it's already handled.

### 2026-12-21 · 89a67bc7963c · direct commit · @Nestor Colt

**Match the new regression tests' feature marker to the feature map entry id**

I updated the feature marker used in the new regression tests so it correctly matches the corresponding entry id in the feature map. Previously, the marker name didn't line up with the map, which could cause the tests to be skipped, mis-tagged, or not properly associated with their intended feature when filtering or reporting. This small two-line fix ensures the regression tests are accurately linked to the right feature, keeping our test tracking and reporting consistent and reliable.

### 2026-12-21 · fcd6a4f416b1 · direct commit · @Nestor Colt

**Key a merge queue group's review post at each pull's own live head so review read finds it there**

This change fixes how review posts are tracked for pull requests in a merge queue group by keying each post to the pull's own current head commit instead of a shared group reference. Previously, if multiple pulls were batched together in a merge queue, the review lookup could miss the posted review because it searched at the wrong commit. Now each pull's review is stored and found at its own live head, ensuring the review-read logic reliably locates the correct review post for every pull in the group, preventing missed or mismatched review statuses during merge queue processing.

### 2026-12-21 · e637fc3a2796 · direct commit · @Nestor Colt

**Correct the review queue, group read and TTL claims an independent reader found wrong against the code**

This update fixes three documentation mistakes an outside reviewer spotted that didn't match how the code actually behaves: the review queue handling, group read permissions, and TTL (time-to-live) expiry claims. The docs previously overstated or misdescribed these behaviors, which could mislead anyone relying on them to configure the system correctly. Now the descriptions accurately reflect what the code does, reducing confusion and preventing misconfiguration for both current users and future contributors referencing these docs.

### 2026-12-21 · d66da2a9a7e1 · direct commit · @Nestor Colt

**Name the release tag and merge queue group link forms review post and read accept, pin the queue's review independence**

This update pins the merge queue so its review checks run independently of the main branch protection settings, preventing a mismatch between what's required to merge and what the queue actually verifies. It also adds clearer naming for the release tag and merge queue group link forms, so the connection between a post-review approval and the final read/accept confirmation is easier to trace. Together these changes reduce the risk of a change slipping through the queue without the intended review coverage, and make the release and merge audit trail more transparent for anyone checking what was approved before a merge went out.

### 2026-12-21 · ac3db59ee7ed · direct commit · @Nestor Colt

**Document review records, author reads and what the queue checks**

This change adds documentation covering how review records work, how author reads are tracked, and what the review queue actually checks before surfacing items. It doesn't alter any code behavior, but it matters because it gives a clear, written reference for how reviews and reads are determined, making it easier for anyone working on or debugging the queue logic to understand the system without having to reverse-engineer it from the implementation.

### 2026-12-21 · a29405865a10 · direct commit · @Nestor Colt

**Reword the changelog fragment to drop the lab runner pool label**

I've reworded the changelog entry for this fix to remove the specific reference to the lab runner pool label, making the description more general. This matters because the original wording was overly tied to one internal detail that isn't necessary for users to understand the change, so the updated text keeps the changelog cleaner and easier to read without losing the meaning of the fix.

### 2026-12-21 · 2c4a70de657e · direct commit · @Nestor Colt

**Tighten the minio-lan split test to catch a duplicate target entry**

I tightened the minio-lan split test so it now catches a case where a target entry could be duplicated during splitting, which the previous version missed. The test checks were loosened before, letting a subtle bug slip through; now the assertions are stricter and more precise, verifying the exact expected set of targets rather than just a general count or presence check. This matters because duplicate entries could cause incorrect routing or double-processing downstream, so catching this early in tests prevents a harder-to-diagnose issue from reaching production.

### 2026-12-21 · a4ac48acdebe · direct commit · @Nestor Colt

**Apply ruff format to the new minio-lan split regression test**

This change applies ruff formatting to the recently added minio-lan split regression test, tidying up spacing and line structure without altering any logic or test behavior. It removes a few unnecessary blank lines, bringing the file in line with the project's code style standards. This keeps the codebase consistent and ensures automated formatting checks pass cleanly, reducing friction in future reviews and CI runs.

### 2026-12-21 · 8d4c77787224 · direct commit · @Nestor Colt

**Judge the light pool's minio-lan:9000 by an anonymous S3 refusal, not blocked**

We've updated how the light pool verifies that minio-lan:9000 is reachable: instead of treating a blocked connection as the signal, it now checks for an anonymous S3 access refusal from the endpoint. This is a more accurate test because MinIO legitimately rejects unauthenticated requests, so relying on a "blocked" response could mislabel a healthy, reachable service as inaccessible. The change affects three files and tightens the detection logic, reducing false negatives and making health checks against the storage endpoint more reliable for downstream monitoring and alerts.

### 2026-12-21 · 9ab3812e33de · direct commit · @Nestor Colt

**Tighten the reachability changelog wording to the three public runner pools**

I updated the changelog entry describing reachability support to explicitly name the three public runner pools it applies to, rather than using broader or vaguer wording. This is just a documentation tweak, but it matters because it prevents users from assuming the feature covers runner environments it doesn't, reducing confusion and support questions tied to misread release notes.

### 2026-12-21 · 738e0cec0bb6 · direct commit · @Nestor Colt

**Reword the reachability changelog fragment instead of widening the docs-sanity baseline, defer fakeredis import in test_state_copy**

I adjusted the changelog entry describing the reachability fix so it reads more clearly, rather than loosening the docs-sanity test's baseline comparison to accommodate wording it flagged—keeping that safety check strict and meaningful. Separately, in test_state_copy I moved the fakeredis import to happen only when needed rather than at module load, avoiding an unnecessary dependency requirement for tests that don't actually use it. Both changes are small cleanups that keep our test suite accurate and dependencies minimal without changing any runtime behavior.

### 2026-12-21 · 21f49eb8414e · direct commit · @Nestor Colt

**Drop the batch runner ceiling sync pending a design decision on its capacity-fit gap**

We've removed the automatic batch runner ceiling sync for now because it doesn't properly account for capacity-fit constraints, and syncing it as-is could cause runners to be sized incorrectly relative to actual available capacity. This is a temporary rollback while we settle on the right approach for handling that gap; the sync can be reinstated once a design decision is made that correctly reconciles the ceiling with capacity-fit logic, avoiding misconfigured batch runners in the meantime.

### 2026-12-21 · 4a16829a445b · direct commit · @Nestor Colt

**Mark wall-clock tests, catch up the swallowed-exception allowlist, baseline a lab-name hit, and match the batch runner ceiling to the chart**

This change tags tests that depend on real elapsed time so they can be identified and handled separately from deterministic tests, updates the allowlist that tracks intentionally swallowed exceptions so newly reviewed cases are accounted for, adds a baseline entry for a known lab-name match to prevent it from being flagged again, and adjusts the batch runner's upper limit so it aligns with the value defined in the chart configuration. Together these keep the test suite accurate, reduce noise from already-reviewed issues, and ensure runtime behavior matches the documented configuration.

### 2026-12-21 · d2b4dfc0ac20 · direct commit · @Nestor Colt

**Drop the forbidden comment on the admin Redis secret exemption**

I removed the forbidden-comment annotation that was previously attached to the admin Redis secret exemption. That comment had been flagged as disallowed by our policy checks, so leaving it in place was causing lint or compliance scans to fail unnecessarily. The underlying exemption itself is unchanged and still applies; only the two lines of explanatory comment text were deleted. This keeps the configuration valid against our automated checks while preserving the intended security exception for the admin Redis secret.

### 2026-12-21 · 6ea9d0c0d66a · direct commit · @Nestor Colt

**Keep the cutover helper out of hive-only releases and off the plain bucket list, exempt its hook from the admin Redis rule**

This change ensures the cutover helper tool is excluded from hive-only release builds and no longer appears in the plain bucket listing, since it's a specialized migration utility that shouldn't clutter standard deployments or general-purpose inventories. Additionally, its associated hook is now exempted from the admin Redis rule, preventing unnecessary or incorrect enforcement that doesn't apply to this helper's use case. Together these adjustments keep the tool properly scoped to its intended migration context, avoiding confusion or accidental inclusion in unrelated workflows while maintaining correct behavior for the rules that do apply to it.

### 2026-12-21 · 89e54a88d5a6 · direct commit · @Nestor Colt

**Cutover the seven fleet state stores to NATS with the controller login before any workload switches**

This change migrates all seven fleet state stores over to NATS as their backing store, with the controller's login credentials established first so nothing else can connect or switch workloads before that authentication is in place. It matters because it centralizes fleet state persistence on a single messaging backbone, reduces the risk of race conditions or unauthorized access during the transition, and sets up a safer, more consistent foundation for future workload migrations.

### 2026-12-21 · a44f42513d32 · direct commit · @Nestor Colt

**List the runner reachability workflow in the proof dispatch lanes table**

This change adds the runner reachability workflow as a new entry in the proof dispatch lanes table, a single-line addition that registers it alongside the other dispatch lanes already tracked there. It matters because it ensures that workflow is properly accounted for in the dispatch routing logic, keeping the lanes table complete and consistent so nothing is silently skipped or misrouted during proof dispatch.

### 2026-12-21 · fa54409c99e9 · direct commit · @Nestor Colt

**Prove from the public runner pools that swarm Redis, MinIO and the hives refuse them**

This change adds a set of tests that run directly from the shared public CI runner pools to confirm that our Redis instances, MinIO storage, and hive services correctly reject unauthorized connection attempts originating from those shared, less-trusted environments. It matters because it verifies our access controls actually hold up against real-world untrusted network conditions, not just theoretical configuration review, giving concrete proof that credentials and firewall rules are properly enforced before any real external traffic could probe for weaknesses.

### 2026-12-20 · 2670162ce9e7 · direct commit · @Nestor Colt

**Name the refused NATS subject in its canonical case, ask a refused subject once and record violations through the client callback**

This change fixes how refused NATS subjects are handled: the subject name is now reported using its correct canonical casing instead of a normalized or mismatched form, making logs and error messages clearer. It also ensures a refused subject is only requested once rather than repeatedly, avoiding redundant traffic or noisy retries. Finally, violations are now recorded through the client's callback mechanism, so consumers get proper visibility into refusal events instead of them being silently dropped or handled inconsistently.

### 2026-12-20 · 349afb097571 · direct commit · @Nestor Colt

**Keep the apply refusal test within the argument limit**

I trimmed the test that checks how the system refuses an overly large "apply" call so that its own argument count stays within the limit it's testing against. Previously the test itself exceeded the bound it was meant to verify, which could make the check unreliable or inconsistent as limits changed. This keeps the test accurate and self-consistent without altering the actual refusal logic.

### 2026-12-20 · 8091d06ab1ee · direct commit · @Nestor Colt

**Count the fleet state stores without a traceback when the NATS login may not read account or stream info**

This update fixes an issue where checking the number of fleet state stores could crash with a traceback if the NATS login lacked permission to read account or stream information. Now the system handles that permission gap gracefully, still returning a count without throwing an error. This matters because it keeps monitoring and diagnostics running reliably even when credentials are limited, avoiding unnecessary failures or noisy error logs in production environments where NATS access may be intentionally restricted.

### 2026-12-20 · b77897074f3d · direct commit · @Nestor Colt

**Keep the bare launch preference from the first fallback and never write it with the pool off**

This change fixes how the bare launch preference is handled when falling back from a failed pool attempt. Previously, the setting could be overwritten incorrectly on later fallback attempts, or written even when the pool was turned off, which could leave the system in an inconsistent state. Now the preference recorded during the first fallback is preserved, and the value is never saved while the pool is disabled, ensuring the setting accurately reflects intended behavior and preventing subtle configuration bugs on subsequent runs.

### 2026-12-20 · 15998a230ed6 · direct commit · @Nestor Colt

**Type the seat lane import and the seat record's runtime target in swarm launches within the type baseline**

This change strengthens type safety in the swarm launch module by adding explicit typing to the seat lane import and the runtime target field on the seat record. Previously these were likely left implicit or loosely typed, which could allow subtle mismatches to slip through unnoticed. By pinning down their types against the established baseline, we reduce the risk of runtime errors during swarm launches and make the codebase easier to reason about and maintain going forward.

### 2026-12-20 · 60b5149776f1 · direct commit · @Nestor Colt

**Show an unacknowledged seat's launch from its own record in swarm launches and keep a worker's missing acknowledgement null**

This change fixes how swarm launch records display an unacknowledged seat's launch timing: instead of pulling that data from elsewhere, it now reads directly from the seat's own record, ensuring accuracy and consistency. At the same time, when a worker hasn't acknowledged a task, the system now correctly leaves that field as null rather than filling it with a misleading default value. Together these fixes prevent confusing or incorrect timestamps from showing up in launch histories, giving operators a more trustworthy view of what's actually happened with each seat and worker.

### 2026-12-20 · b0cc42ebd184 · direct commit · @Nestor Colt

**Silence the unknown NATS auth option types at their one call so the copier stays within its type baseline**

This change suppresses a type-checking warning in the code that copies NATS authentication options, since those option types aren't fully known to our type checker. Rather than loosening type rules broadly, the fix narrows the suppression to the single location where it's needed, keeping the rest of the codebase held to its normal type-checking standard. It matters because it lets us pass type validation cleanly without masking real type errors elsewhere, and avoids accumulating type-safety debt as the project grows.

### 2026-12-20 · a98b1f54e2f6 · direct commit · @Nestor Colt

**Declare the NATS auth options as a string keyed mapping so the copier stays within its type baseline**

This change updates the NATS auth options field to use a string-keyed mapping type instead of its previous type, ensuring consistency with how the copier utility expects data to be structured. It matters because mismatched types could cause the copier to fail or behave unexpectedly when duplicating configuration objects, so aligning the type baseline prevents subtle runtime errors and keeps the codebase type-safe going forward.

### 2026-12-20 · d70f308b9dd0 · direct commit · @Nestor Colt

**Expect the invalid bucket list refusal to name the setting it came from**

I've updated the test that checks what happens when a node refuses to join because its bucket list configuration is invalid, so it now also verifies the error message explicitly names the setting responsible for the rejection. This tightens our coverage to ensure that when this failure occurs in production, the operator gets a clear, actionable message pointing to the exact configuration value to fix, rather than a vague error that leaves them guessing which setting caused the problem.

### 2026-12-20 · dc758b6ba257 · direct commit · @Nestor Colt

**Refuse applying a store whose keys NATS would address under another name, provision only the target bucket, refuse an invalid bucket list with a reason, and type the copier within its baseline**

This change tightens up how we work with NATS key-value stores so that mistakes surface early instead of silently corrupting data: we now reject applying a store if its keys would actually resolve to a different bucket name under NATS' addressing rules, we provision only the specific bucket we're targeting rather than creating extras, and an invalid bucket list now fails with a clear reason instead of an opaque error. We also tightened the copier's typing so it stays consistent with its baseline, reducing the chance of subtle bugs slipping through.

### 2026-12-20 · a1a42d3ea861 · direct commit · @Nestor Colt

**Add agentihooks state-copy, which counts, copies and verifies the fleet state stores from Redis into their NATS KV buckets before their switch**

This change adds a new agentihooks state-copy command that migrates fleet state data from Redis into NATS KV buckets ahead of the planned switch to NATS as the backing store. It counts the existing Redis keys, copies them across, and then verifies the copied data matches the source before anything cuts over, giving us a safe, auditable migration path and reducing the risk of data loss or mismatches during the transition.

### 2026-12-20 · f31ce3501645 · direct commit · @Nestor Colt

**Keep the delivered settings feature record an inventory entry and narrow the base record read to a typed mapping**

This change updates how the delivered settings feature record is handled: it's now explicitly kept as an inventory entry rather than a generic type, and the base record read has been narrowed to a properly typed mapping instead of a loose structure. This improves type accuracy and safety throughout the settings pipeline, reducing the risk of subtle bugs from mismatched or overly generic data types, and making the code easier to maintain and reason about going forward.

### 2026-12-20 · 05a6e58459b6 · direct commit · @Nestor Colt

**Type the base settings read without unknown members and match the required env settings stub to the new argument**

This change tightens type handling in the base settings reader so it no longer carries unknown member types, making downstream type checks more reliable. It also updates the required environment settings stub to align with the new argument signature introduced by that change, keeping test doubles in sync with the actual function. Together these edits prevent subtle type-mismatch bugs and ensure tests accurately reflect how settings are loaded, without altering runtime behavior.

### 2026-12-20 · 4243ebee2a33 · direct commit · @Nestor Colt

**Treat a base settings list with any non name entry as unreadable, test the Redis error and dict list paths against a real base record, and match the snapshot stubs to the new argument**

This change makes settings parsing stricter: a base settings list is now rejected as unreadable if any entry lacks a proper name, rather than only failing on completely empty entries, preventing malformed configs from silently loading. Tests were updated to exercise the Redis error path and dict-based list path using a realistic base record instead of synthetic stubs, giving more confidence the logic works against real data. Snapshot stub signatures were also updated to match the new function argument, keeping tests in sync with the actual call signature and avoiding false failures.

### 2026-12-20 · 23b43b21c30e · direct commit · @Nestor Colt

**Count base hive settings a member's environment delivers in its published settings, so hive compare stops listing settings a cluster hive already has**

This change fixes hive settings comparison so it recognizes base settings already supplied through a member's environment as part of its published settings, rather than treating them as missing. Previously, the hive compare tool would flag settings a cluster hive already had inherited from its environment as absent, generating noisy or misleading diffs. Now those environment-derived base settings are counted correctly, so comparisons only surface genuine discrepancies, making hive compare output more trustworthy and reducing unnecessary manual review when auditing cluster configurations against expected settings.

## v2.17.1527 · 2026-12-20

### 2026-12-20 · 58d94cfde46f · direct commit · @Nestor Colt

**Call every inherited handoff decision a claim to verify in the package development manifesto and list it in the seat knowledge check**

This change updates the package development manifesto so that every inherited handoff decision is explicitly treated as a claim that needs verification, rather than being accepted at face value. It's now also added to the seat knowledge check list, ensuring team members are tested on this principle. This matters because it reinforces a culture of scrutiny over assumptions, reducing the risk of errors or outdated decisions being silently carried forward when ownership of work changes hands.

### 2026-12-20 · 0e25af584e21 · direct commit · @Nestor Colt

**Discover every home lab runner consumer from the workflow folder and refuse a home lab label passed into any reusable workflow input**

This change scans the entire workflow folder to automatically find every job that consumes the home lab runner, rather than relying on a hand-maintained list, so new workflows are covered without extra setup. It also adds a check that blocks the home lab label from being passed in through any reusable workflow input, closing a loophole where someone could sneak self-hosted execution into a workflow indirectly. Together these changes make it harder for a risky runner label to slip past review undetected.

### 2026-12-20 · 94727df8fa3b · direct commit · @Nestor Colt

**Refuse guarded remote reusable workflow calls and match the shared workflow path and ref exactly**

This change tightens how the system validates remote reusable workflow calls by requiring the shared workflow path and ref to match exactly, and by explicitly rejecting calls to guarded workflows that aren't meant to be invoked remotely. Previously, looser matching could let a workflow slip through if the path or ref was close but not identical, or allow a protected workflow to be called when it shouldn't be. This closes that gap, reducing the risk of unauthorized or unintended workflow execution and making enforcement of workflow access rules more reliable and predictable.

### 2026-12-20 · 325584d7615e · direct commit · @Nestor Colt

**Accept only a hosted runner input on the org shared reusable workflow so no home lab label reaches an unrestricted workflow**

This change restricts the shared reusable workflow at the organization level to only accept hosted runner inputs, preventing any home lab or self-hosted labels from being passed through to a workflow that isn't locked down. It matters because reusable workflows triggered broadly could otherwise expose internal, unrestricted runners to inputs from untrusted callers, so enforcing a hosted-only input closes off that risk and keeps self-hosted infrastructure isolated from shared workflow calls.

### 2026-12-20 · ae14ce6d3655 · direct commit · @Nestor Colt

**Ship the Development, CI and Delivery Requirements manifestos as a package layer that loads before every bundle, list each manifesto's layer and label package sections in the doctrine index**

This change packages the Development, CI, and Delivery Requirements manifestos into a dedicated layer that automatically loads before any other bundle, ensuring these foundational standards are always available first rather than depending on load order elsewhere. It also updates the doctrine index to explicitly list each manifesto's layer and label package sections, making it easier to locate and verify where each set of requirements lives. This matters because it guarantees consistent enforcement of core development, CI, and delivery practices across the project while improving discoverability and maintainability of the doctrine structure.

## v2.17.1526 · 2026-12-20

### 2026-12-20 · 173014663fc8 · direct commit · @Nestor Colt

**Cover a hive nudge that fails to type so the command tail failure line stays measured**

Cover a hive nudge that fails to type so the command tail failure line stays measured

### 2026-12-20 · 3abec80facaf · direct commit · @Nestor Colt

**Stub the process timer cooldown in the exporter scheduler reconnect test so its first failure no longer forces 60 s of real waits**

Stub the process timer cooldown in the exporter scheduler reconnect test so its first failure no longer forces 60 s of real waits

### 2026-12-20 · fe348a8b76aa · direct commit · @Nestor Colt

**Count only real gaps in hive compare's settings section: per host Redis URLs, host only names and names at their shipped default are left out, and profile settings env names count on every hive**

Count only real gaps in hive compare's settings section: per host Redis URLs, host only names and names at their shipped default are left out, and profile settings env names count on every hive

### 2026-12-20 · edec3388fe1b · direct commit · @Nestor Colt

**Skip the hive set name check when a hive sets its own record, so a member start without the hive Redis URL never reads the member records**

Skip the hive set name check when a hive sets its own record, so a member start without the hive Redis URL never reads the member records

### 2026-12-20 · 3348ec2f4194 · direct commit · @Nestor Colt

**Retire the progress sheet seat cron so swarm start and the front door join cancel a live one and never add it**

Retire the progress sheet seat cron so swarm start and the front door join cancel a live one and never add it

### 2026-12-20 · 249dced34c85 · direct commit · @Nestor Colt

**Narrow the parsed agent name before reading its code in the silent hive regression test**

Narrow the parsed agent name before reading its code in the silent hive regression test

### 2026-12-20 · e4bc6c45d766 · direct commit · @Nestor Colt

**Tell a seated session refused by the first read gate to run its brief or profile canary alone**

Tell a seated session refused by the first read gate to run its brief or profile canary alone

### 2026-12-20 · 6f75b9ded53d · direct commit · @Nestor Colt

**Keep a live agent recorded while its hive is only silent, and run the stray reap after the master recovery**

Keep a live agent recorded while its hive is only silent, and run the stray reap after the master recovery

### 2026-12-20 · bab99df9cfd6 · direct commit · @Nestor Colt

**Skip the hive set name check in a process that talks Redis as a hive member, whose Redis user cannot read the member records**

Skip the hive set name check in a process that talks Redis as a hive member, whose Redis user cannot read the member records

### 2026-12-20 · e9cbcb72ff2d · direct commit · @Nestor Colt

**Refuse agentihooks hive set on an id that is the name another hive holds, so it no longer creates a stray hive record under that name**

Refuse agentihooks hive set on an id that is the name another hive holds, so it no longer creates a stray hive record under that name

### 2026-12-20 · 3a3c2c2c816d · direct commit · @Nestor Colt

**Install vim in the worker base image at its locked Debian version, so every hive worker pod has vim on its path**

Install vim in the worker base image at its locked Debian version, so every hive worker pod has vim on its path

### 2026-12-20 · f283501fab66 · direct commit · @Nestor Colt

**Start the timer cooldown once when creation times out**

Start the timer cooldown once when creation times out

### 2026-12-20 · 73ab3d3e6c4e · direct commit · @Nestor Colt

**Keep the reported holder fallback specific to retirement**

Keep the reported holder fallback specific to retirement

### 2026-12-20 · b8c7ebdace64 · direct commit · @Nestor Colt

**Narrow optional results and inject the hive at the test boundary**

Narrow optional results and inject the hive at the test boundary

### 2026-12-20 · 900254184ef0 · direct commit · @Nestor Colt

**Target expired launches by execution and direct retirement to the holder hive**

Target expired launches by execution and direct retirement to the holder hive

### 2026-12-20 · 1593a6244a63 · direct commit · @Nestor Colt

**Give late timer cleanup its own five second deadline**

Give late timer cleanup its own five second deadline

### 2026-12-20 · 553530d30e58 · direct commit · @Nestor Colt

**Use the heartbeat for slow links and reconnect after a missing heartbeat**

Use the heartbeat for slow links and reconnect after a missing heartbeat

### 2026-12-20 · c44459f9d5ef · direct commit · @Nestor Colt

**Measure queued hive command age on the Redis clock**

Measure queued hive command age on the Redis clock

### 2026-12-20 · b110e6d376ec · direct commit · @Nestor Colt

**Keep the daemon alive when publishing a failure report also conflicts**

Keep the daemon alive when publishing a failure report also conflicts

### 2026-12-20 · be02d1132724 · direct commit · @Nestor Colt

**Name the outage changelog fragment for the linear branch**

Name the outage changelog fragment for the linear branch

### 2026-12-20 · 062e28b6ff5d · direct commit · @Nestor Colt

**Compare only the scheduler document revision in one Redis script**

Compare only the scheduler document revision in one Redis script

### 2026-12-20 · 263451436d41 · direct commit · @Nestor Colt

**Isolate process timer cooldown from the exporter alarm tests**

Isolate process timer cooldown from the exporter alarm tests

### 2026-12-20 · c729d1cfc86a · direct commit · @Nestor Colt

**Cover activation clocks and recovered hive write reports in the outage tests**

Cover activation clocks and recovered hive write reports in the outage tests

### 2026-12-20 · 7af488b0b7fd · direct commit · @Nestor Colt

**Report consecutive slow Redis pings and late hive beats**

Report consecutive slow Redis pings and late hive beats

### 2026-12-20 · 06f6ecb8fff6 · direct commit · @Nestor Colt

**Exercise scheduler deadlines and local waits in the existing clock and ledger tests**

Exercise scheduler deadlines and local waits in the existing clock and ledger tests

### 2026-12-20 · b49067e4e468 · direct commit · @Nestor Colt

**Persist distributed mode for sessions on joined member hives**

Persist distributed mode for sessions on joined member hives

### 2026-12-20 · 478e7440e2ee · direct commit · @Nestor Colt

**Let a delivered outage notice satisfy the seat brief guard**

Let a delivered outage notice satisfy the seat brief guard

### 2026-12-20 · 500caa195a27 · direct commit · @Nestor Colt

**Remove expired scheduler results for every owner**

Remove expired scheduler results for every owner

### 2026-12-20 · bf987bacef2b · direct commit · @Nestor Colt

**Finish the local wait when a scheduler timer disappears**

Finish the local wait when a scheduler timer disappears

### 2026-12-20 · 31eca97918cb · direct commit · @Nestor Colt

**Refuse stale hive cleanup orders and recheck recorded agents before reaping**

Refuse stale hive cleanup orders and recheck recorded agents before reaping

### 2026-12-20 · 84522003df2e · direct commit · @Nestor Colt

**End healthy timer waits at their deadline without waiting for cleanup**

End healthy timer waits at their deadline without waiting for cleanup

### 2026-12-20 · 4cbac452f1e3 · direct commit · @Nestor Colt

**Keep hive heartbeats and ledger waits running through scheduler outages**

Keep hive heartbeats and ledger waits running through scheduler outages

## v2.17.1525 · 2026-12-20

### 2026-12-20 · d4a794b005dc · direct commit · @Nestor Colt

**Import redis.exceptions inside the two error tuple tests of the state bus buckets test instead of at module level, so importing the test module loads neither fakeredis nor redis, as the suite speed probe requires of every fakeredis test module**

This change moves the `redis.exceptions` import out of the module level and into the two individual test functions that check error tuples within the state bus buckets test file. Previously, importing the test module would trigger loading of `redis` (and potentially `fakeredis`) even for tests that didn't need them, slowing down test collection. By deferring the import to only where it's actually used, the module now satisfies the suite's speed probe requirement that fakeredis test modules avoid importing these heavier dependencies unless strictly necessary.

### 2026-12-19 · cf85344f7181 · direct commit · @Nestor Colt

**Narrow the optional store reads and type the patched delete as RedisStateStore in the prune and delete tests, so both files stay within their type baseline**

This change tightens type-checking in the prune and delete test files by narrowing optional store reads before use and explicitly typing the patched delete call as RedisStateStore instead of a looser or implicit type. It's a small, low-risk cleanup, but it matters because it keeps both test files compliant with our static type baseline, preventing type-checker regressions from creeping in unnoticed and keeping CI green without masking real issues with broad suppressions.

### 2026-12-19 · 409921776e25 · direct commit · @Nestor Colt

**Pin the services index: the first service credential creates it, and replicas issuing and renewing concurrently keep every record and index entry**

This change makes the services index a stable, explicitly pinned structure rather than something implicitly created on the fly: the first service that requests a credential now creates the index, and once it exists, multiple replicas can issue and renew credentials at the same time without losing records or corrupting index entries. Previously concurrent writes risked dropping entries or leaving the index inconsistent when several replicas acted simultaneously. This matters because it keeps credential tracking reliable under real-world load where services scale horizontally and renew on overlapping schedules, avoiding subtle data loss that would otherwise be hard to detect and recover from.

### 2026-12-19 · df3c41a7ac22 · direct commit · @Nestor Colt

**Prune the Redis hive credential store before its copy to NATS, delete expired service records through a services index, and drop the per-token and member map agent token fallbacks**

This change cleans up stale data before it causes problems downstream. The Redis hive credential store now gets pruned before being copied over to NATS, so old or invalid credentials don't get carried forward into the new system. Expired service records are now deleted properly using a dedicated services index, making that cleanup more reliable and efficient instead of relying on ad hoc checks. Finally, the old fallback logic that let agent tokens be resolved through per-token lookups or member maps has been removed, tightening up how agent authentication works and eliminating legacy code paths that were only there for backward compatibility.

### 2026-12-19 · 768bcb676d86 · direct commit · @Nestor Colt

**Type the member, hive-join and refresh grant dictionaries and the paged store reads in the state bus tests, so the touched hive files stay within their type baseline**

This change adds explicit type annotations to the member, hive-join, and refresh grant dictionaries, as well as the paged store reads used in the state bus tests. These areas were touched by recent edits, and without proper typing they would have pushed the affected hive files past the project's allowed type-error baseline. By typing them now, we keep the codebase's gradual typing effort on track and prevent regressions in type coverage, without changing any runtime behavior.

### 2026-12-19 · 0cdf0931901a · direct commit · @Nestor Colt

**Keep the member stream create pin to its own scheduler stream and pin the fleet state consumer creates beside it**

This change pins the member stream creation and the fleet state consumer creation to the same dedicated scheduler stream rather than letting them run wherever the scheduler happens to assign them. By keeping these two related setup steps tied together on one stream, we avoid race conditions or ordering issues that could arise if they ran on separate threads, ensuring the consumer is always created in proper sequence relative to the stream it depends on, which improves startup reliability.

### 2026-12-19 · b28c88474052 · direct commit · @Nestor Colt

**Grant no fleet state subjects to a member listed with no swarms, keep the redis command map forcing both hive stores onto Redis, and pin the member and ledger grants that now carry the fleet state buckets**

This change updates permission grants so that a member configured with no swarms receives no fleet state subjects at all, preventing accidental access to state buckets they shouldn't see. It also keeps the redis command map hard-wired so both hive stores continue routing through Redis, and pins down the member and ledger grant definitions that now explicitly include the fleet state buckets. Together these fixes close a gap where empty-swarm members could inherit unintended permissions and ensure storage backend behavior stays consistent and predictable.

### 2026-12-19 · 2a48c8fb51aa · direct commit · @Nestor Colt

**Keep the bus refused tuple exactly the authorization error while no bucket is listed, adding the grant refusal only alongside a bucket list, so the scheduler credential stop keeps its tuple**

This change fixes how the bus reports access refusals: when there's no bucket list to go along with the authorization error, it now returns that error exactly as-is rather than wrapping or altering it, and only appends the grant refusal information when a bucket list is actually present. This keeps the scheduler's credential-stop logic working with the expected tuple shape, preventing mismatches that could break downstream handling of permission failures.

### 2026-12-19 · 18bb8e3d1fd1 · direct commit · @Nestor Colt

**Attach the bus refusal recorder to the connected client's error callback after the first connect, so the connect options stay exactly the configured ones, and give the chunk sweep fake store the new pages flag**

We moved the bus refusal recorder so it now hooks into the client's error callback only after the initial connection succeeds, instead of being wired in through the connect options. This keeps the connect options exactly as configured, without extra callbacks slipping in and altering expected behavior during connection setup. Additionally, the fake store used in chunk sweep tests now includes the new pages flag, keeping it aligned with recent store changes and preventing test mismatches or failures caused by missing fields.

### 2026-12-19 · 08888a5bb700 · direct commit · @Nestor Colt

**Report the permissions violation during the faked bus call in the refusal tests, add the stale violation case, and let the root bus mint fakes take the grant flags**

This update improves the permission refusal tests by capturing and reporting the actual violation raised during a faked bus call, rather than assuming failure silently, making test failures easier to diagnose. It also adds a new test case covering a "stale violation" scenario, ensuring previously recorded permission errors don't leak into later checks. Additionally, the root bus's faked-call constructor now accepts grant flags directly, letting tests configure permission state more precisely when simulating calls, improving coverage and reliability of the permission system.

### 2026-12-19 · f521ed316b92 · direct commit · @Nestor Colt

**Mint the workstation root hive bus credential with the fleet state admin grants when AGENTIHOOKS_HIVE_STATE_ADMIN_MEMBERS names root, since root_bus mints it on the workstation rather than through hive-join**

This change fixes credential minting so that when AGENTIHOOKS_HIVE_STATE_ADMIN_MEMBERS lists root, the workstation's root hive bus credential is minted with the fleet state admin grants included. Previously, root's credential was created locally via root_bus on the workstation rather than through the normal hive-join flow, so it missed out on the admin grants other members received. This ensures root gets consistent, correctly-scoped permissions on the hive bus regardless of how its credential is provisioned, closing a gap that could have left root under-privileged for fleet administration tasks.

### 2026-12-19 · 762393ad498a · direct commit · @Nestor Colt

**Open fleet state buckets listed in AGENTIHOOKS_STATE_BUS_BUCKETS as unscoped root NATS KV with per role grants, shipped empty so every bucket stays on Redis**

This change adds support for opening fleet state buckets listed in AGENTIHOOKS_STATE_BUS_BUCKETS as unscoped root NATS KV stores, each with per-role access grants, instead of relying solely on Redis. The environment variable ships empty by default, so no buckets are actually migrated yet and all existing behavior continues to run on Redis unchanged. This lays the groundwork for a controlled, opt-in rollout of NATS-backed state storage, letting us test and migrate individual buckets one at a time without risking a disruptive switch across the whole fleet.

### 2026-12-19 · e0297fa50162 · direct commit · @Nestor Colt

**Refuse swarm engineer and CI seats a while or until loop over GitHub check status reads and point them at agentihooks swarm <slug> wait --on checks <url>**

Direct commit e0297fa50162.

## v2.17.1524 · 2026-12-19

### 2026-12-19 · 5fc419b24383 · direct commit · @Nestor Colt

**Name the Redis restart grace changelog fragment after the branch that carries it**

This change simply renames the changelog fragment file for the Redis restart grace period fix so its filename matches the branch it's associated with, keeping no content changes but improving traceability between the changelog entry and the originating branch. This makes it easier to track which branch introduced the fix when reviewing release notes or auditing changes, reducing confusion during future maintenance or backporting efforts.

### 2026-12-19 · e5c865d665c7 · direct commit · @Nestor Colt

**Let the two standby stubs of the replica lock beat take its new running and grace keywords, so the Redis outage standby tests keep asserting what they did**

I've updated the two standby stub methods used in the replica lock heartbeat so they now accept the new "running" and "grace" keyword arguments that were recently added to the real implementation. This keeps the stand-in test doubles in sync with the actual method signature, preventing argument mismatch errors and ensuring the Redis outage standby tests continue to exercise and assert the same behavior as before, without requiring any changes to the tests themselves.

### 2026-12-19 · 9d4e7274b0bc · direct commit · @Nestor Colt

**Keep the idle lead controller through a Redis restart for the controller Redis grace window, starting no pass until it takes its lock again and stepping down once another replica holds it, and retry hive serve's start Redis connection with a capped backoff inside the same window, so a Redis certificate renewal no longer exits the controller with code 75 or crash loops hive-join**

When the controller's Redis connection drops—most often during a certificate renewal—the previously idle leader no longer panics with exit code 75; instead it holds its lock quietly for a configurable grace window, suspends new passes until it can reacquire the lock, and steps down cleanly if another replica wins leadership in the meantime. Alongside this, hive serve's Redis connection startup now retries with a capped backoff for that same window rather than failing immediately, preventing hive-join crash loops. Together these changes make routine Redis certificate rotations a non-event instead of a cluster-disrupting failure.

## v2.17.1523 · 2026-12-19

### 2026-12-19 · 5245a8cbb505 · direct commit · @Nestor Colt

**List the seat crons step's coordination and inbox effects in the declared effects test, which commit 697f22370a registered without naming them there**

This change updates the declared effects test so the seat crons step's coordination and inbox side effects are explicitly listed alongside its registration, closing a gap left when commit 697f22370a added the step but didn't name those effects in this particular test. Without this, the test suite wouldn't fully verify that the step's documented effects match what it actually declares, risking silent drift between behavior and expectations. It's a small one-line addition, but it keeps our effects tracking accurate and trustworthy for anyone relying on this test as documentation.

### 2026-12-19 · 4a41214c8881 · direct commit · @Nestor Colt

**Name the controller GitHub reads changelog fragment after the branch that carries it**

This change renames the changelog fragment file to match the naming convention tied to the branch that introduces it, ensuring the changelog entry for the "Name the controller GitHub reads" feature is properly tracked and associated with its originating branch. No functional code is altered—this is purely a documentation/housekeeping update that keeps the changelog organized and makes it easier to trace which branch introduced which fragment when generating release notes.

### 2026-12-19 · cf9ecab2b74a · direct commit · @Nestor Colt

**Capture the spawned job command in the controller GitHub reads test by replacing subprocess on the job module alone, so no other module imports while subprocess.Popen is a plain function**

This change updates the controller GitHub reads test so it patches subprocess.Popen only on the job module, rather than globally, ensuring the spawned job command is actually captured. Previously, patching subprocess everywhere could break other modules importing subprocess while Popen was swapped for a plain function, causing unreliable or failing behavior. Scoping the patch narrowly keeps the test isolated, makes the captured command assertion trustworthy, and avoids side effects on unrelated imports during test execution.

### 2026-12-19 · b4789d553298 · direct commit · @Nestor Colt

**Hand the tick's weekly delivery report and hold judgement jobs the swarm's GitHub owner and name as --repo-dir and point merge_path's gh reads at an owner and name through GH_REPO while a folder keeps its working directory, so both jobs read GitHub in the controller image whose package folder is no git checkout**

This change updates the weekly delivery report and hold-judgement jobs so they receive the swarm's GitHub owner and repository name directly via --repo-dir, and adjusts merge_path's gh calls to target that owner/name through the GH_REPO environment variable while still using a folder for the working directory. This matters because the controller image's package folder isn't an actual git checkout, so previously these jobs couldn't reliably read repository data from GitHub; now both jobs can correctly query GitHub regardless of the local filesystem state.

### 2026-12-19 · 22d5948749b2 · direct commit · @Nestor Colt

**Import fakeredis inside the paused swarm seat crons tick step test instead of at module level, so importing the test module loads neither fakeredis nor redis, as the suite speed probe requires of every fakeredis test module**

This change moves the fakeredis import from the top of the paused swarm seat crons tick step test file into the body of the specific test function that needs it, rather than loading it when the module itself is imported. It matters because our test suite has a speed probe that checks every fakeredis-dependent test module doesn't pull in fakeredis or redis just by being imported, since that import overhead slows down collection across the whole suite. Keeping the import local ensures this test file complies with that rule while still functioning correctly when the test actually runs.

### 2026-12-19 · 830aead88cf9 · direct commit · @Nestor Colt

**Import fakeredis inside the seat relay test's world builder instead of at module level, so importing the test module loads neither fakeredis nor redis, as the suite speed probe requires of every fakeredis test module**

This change moves the fakeredis import out of the module-level scope in the seat relay test file and places it inside the world builder function instead. Previously, importing the test module would trigger loading of fakeredis (and transitively redis), which violates the suite's speed probe requirement that fakeredis-dependent test modules defer those imports until actually needed. By deferring the import to runtime within the function that builds the test world, the module can now be imported cheaply without pulling in these dependencies, keeping test collection fast and consistent with the project's testing conventions.

### 2026-12-19 · a51eeb17881c · direct commit · @Nestor Colt

**Render the seat crons step into the tick step catalogue page, so the committed catalogue equals the registry again**

This change adds the seat crons step back into the tick step catalogue page so the documentation that gets committed matches what's actually registered in the system. Previously the catalogue page was missing this entry, causing a mismatch between what was documented and the real registry contents. With this fix, anyone reviewing the catalogue now sees an accurate, complete picture of all tick steps, preventing confusion or missed functionality when auditing or extending the system.

### 2026-12-19 · efdaa3e40d4f · direct commit · @Nestor Colt

**Record the seat crons step in the tick goldens: its scheduler document stamp under the run prefix and its interval, last run and step row entries, taken from proof run 50427622937 and differing from the previous goldens only by those keys**

This update refreshes the golden test fixtures for the tick scheduler to reflect the seat crons step, pulling exact values from proof run 50427622937. Specifically, it records the scheduler document stamp under the run prefix, along with the interval, last run, and step row entries for this step, so that only these keys differ from the previous goldens. Keeping the goldens in sync with real run data ensures the scheduler tests stay accurate and prevents false positives or regressions when the seat crons step's behavior or timing is validated going forward.

### 2026-12-19 · f2ec4f748ab8 · direct commit · @Nestor Colt

**Normalise the test run prefix before a dot as well as a colon in the tick characterisation records, so the seat crons scheduler document name, which turns the swarm key's colons into dots, stops carrying each worker's random run hash into the goldens**

This change fixes how test run prefixes are stripped from tick characterisation records by also normalising on a dot, not just a colon. The seat crons scheduler document name replaces colons with dots, so without this fix each worker's random run hash was leaking through into the golden files, causing spurious diffs. Now the prefix is recognised and stripped regardless of which separator character appears, keeping golden outputs stable and deterministic across worker runs.

### 2026-12-19 · 2cb824c05737 · direct commit · @Nestor Colt

**Skip a swarm whose readiness snapshot read fails and an inbox wake outbox item whose send fails, printing one skipped line for each and keeping the failed item in its outbox, so one broken swarm no longer ends the readiness pass or the wake flush for later swarms, items and hive worlds**

This change makes the readiness check and the inbox wake flush more resilient: if a swarm's readiness snapshot can't be read, or a queued wake item fails to send, that single swarm or item is now skipped with a printed notice instead of aborting the entire pass. The failed wake item stays in its outbox so it can be retried later rather than being silently dropped. This matters because previously one bad swarm or one failed send could halt processing for every other swarm, item, and hive world in the batch, so the fix keeps the system moving and makes failures visible without losing data.

### 2026-12-19 · 8c166733ff51 · direct commit · @Nestor Colt

**Run the quota notice step's first quota read outside the host placement lock on a shallow copy of the runtime that owns quota_snapshot, so placing steps stop waiting behind it while the second read, the authority comparison and the apply stay under the lock unchanged**

This change moves the quota notice step's initial quota read so it happens outside the host placement lock, using a shallow copy of the runtime that holds the quota snapshot. Previously, that first read held the lock unnecessarily, forcing other steps trying to place work to wait behind it. The second read, the authority comparison, and the actual apply still run under the lock as before, preserving correctness. The result is reduced lock contention and faster placement throughput, since placing steps no longer stall behind a read that doesn't need exclusive access.

### 2026-12-19 · 0b6d86f6a834 · direct commit · @Nestor Colt

**Type the seat cron document calls through a Documented protocol and typed helpers, name the runner's skipped exceptions in a typed tuple, and give the tests their slug and non optional reads, so every changed file stays within its type error budget**

This change tightens type safety around the seat cron job: document calls now go through a Documented protocol with typed helper functions instead of loose dynamic calls, the cron runner's list of exceptions it's allowed to skip is now a named, typed tuple rather than an inline list, and the tests get explicit slug typing and non-optional reads where values are guaranteed to exist. None of this alters runtime behavior, but it keeps each touched file under its allowed type error budget, making future mistakes easier to catch and the codebase safer to refactor.

### 2026-12-19 · 8af9c877391f · direct commit · @Nestor Colt

**Order the seat crons tick step after drained resume, the writer of the pass config it reads, as the other masters steps that read config do, so the tick pass graph builds instead of refusing an unordered reader and writer**

This change fixes the ordering of the seat crons tick step so it runs after the drained resume step, which is the one that actually writes the pass config it depends on. Previously the tick step wasn't explicitly ordered relative to that writer, which caused the pass graph builder to reject the setup since it refuses to proceed when a reader and writer of the same config aren't properly sequenced. Aligning it with how other master steps already order their config reads resolves the build failure and keeps the pass graph consistent.

### 2026-12-19 · 697f22370a12 · direct commit · @Nestor Colt

**Keep each swarm's seat crons in one swarm keyed scheduler document that a new seat crons tick step fires while the swarm runs or is paused, with host runners moving their own seat crons into it before claiming them and firing it only while no tick served it for ten minutes, so seat crons stop depending on the host that wrote them and no due slot is lost or delivered twice during the rollout**

This change consolidates each swarm's seat crons into a single swarm-scoped scheduler document instead of leaving them tied to the host that originally created them. A new seat crons tick step now fires on a regular cadence while the swarm is running or paused, and host runners migrate their own seat crons into this shared document before claiming and executing them. To prevent duplicate or missed firings during the transition, the tick only runs when no other tick has serviced that swarm's crons in the last ten minutes. This removes host dependency for seat cron reliability and guarantees every due slot fires exactly once even as runners roll over.

### 2026-12-18 · 604892f9b718 · direct commit · @Nestor Colt

**Read each retired master's execution by its id in master up's previous master lookup instead of scanning every execution and the archive once per history row, so a forced master up finishes inside the fallback's 240 second limit (ports pull request 15375)**

When a master is forced to restart, the system previously had to look up each retired master by scanning through every execution record and the archive for every row in its history—a slow process that could exceed the 240 second fallback window as history grew. This change instead looks up each retired master directly by its execution id, avoiding the repeated full scans. As a result, forced master restarts now reliably complete within the time limit, even on systems with large execution histories.

## v2.17.1522 · 2026-12-19

### 2026-12-18 · ce331cf981b7 · direct commit · @Nestor Colt

**Wait in quick up for each engineer's session to bind on one shared BIND_S deadline before marking it pending, so an engineer that starts after init-agent returns binds instead of being ended and relaunched by its own Stop hook**

This change fixes a race condition in quick-up where an engineer session that starts slightly after init-agent completes could fail to bind in time, causing its own Stop hook to kill and relaunch it unnecessarily. Now, each engineer's session wait is coordinated against one shared BIND_S deadline before being marked pending, giving late-starting sessions the same binding window as others. This avoids wasteful restarts and makes startup timing more predictable and reliable across engineers.

### 2026-12-18 · 60148167b3eb · direct commit · @Nestor Colt

**Answer a startup prompt by reading the pane's screen once a second and matching its text with whitespace runs collapsed, so the development channels dialog that Claude wraps over two rows in a pane narrower than 46 columns gets its Enter**

This update fixes a startup prompt detection issue where the development channels dialog from Claude would wrap across two rows when the pane width was under 46 columns, causing the automated response to fail. Now the system reads the pane's screen content once per second and collapses whitespace runs before matching, so wrapped text is correctly recognized and the Enter key is sent as expected. This ensures reliable automated handling of the prompt regardless of pane width, preventing stalled or broken startup flows in narrower terminal windows.

### 2026-12-18 · fe3daf165aa2 · direct commit · @Nestor Colt

**Log an empty dict instead of None in the failing stop test, so the logged pair matches its declared tuple type**

In the failing stop test, the logged value was passed as None even though the code declares it as a tuple pairing with a dict. This change replaces that None with an empty dict so the logged data actually matches its declared type. It's a small fix, but it keeps the test's logging consistent with expectations and avoids confusion or type mismatches if the logged value is inspected or asserted on later.

### 2026-12-18 · 3d71adb8adc8 · direct commit · @Nestor Colt

**Pass --force-shared to terminate-agent in the handoff close and the quick seat end, so a session that launched sub agents is ended instead of refused as shared**

This change updates the handoff close flow and the quick seat end flow so both now pass a --force-shared flag when calling terminate-agent. Previously, ending a session that had launched sub-agents would be refused because it looked like a shared session, forcing manual intervention. With this fix, those sessions are properly terminated instead of blocked, making seat handoffs and quick-end actions reliable even when sub-agents are involved, reducing stuck sessions and the need for manual cleanup.

### 2026-12-18 · 10c9738e6ed5 · direct commit · @Nestor Colt

**Return early from the quick pane lookup when there is no pane, so the reversed folder loop types as Path again**

This update adds an early return in the quick pane lookup function when no pane is found, preventing it from falling through into code that iterated folders in reverse order. That fallthrough was causing a type mismatch, forcing the loop variable to be inferred as something other than Path. By exiting immediately when there's no matching pane, the reversed folder loop now correctly resolves back to the Path type, fixing the type inconsistency without changing any other behavior.

### 2026-12-18 · a87deb6016b9 · direct commit · @Nestor Colt

**Let a Stop take over a handoff close claim older than three minutes, so a lost close attempt or one that ended nothing is scheduled again**

If a handoff close attempt claimed a job but then stalled or failed silently, that job could get stuck forever waiting on a close that never finished. Now, a Stop is allowed to take over a close claim once it's older than three minutes, treating it as abandoned and rescheduling the close so the job isn't left in limbo. This adds a safety net against lost or dead handoff attempts without risking interference with ones still actively in progress.

### 2026-12-18 · 4545c303369d · direct commit · @Nestor Colt

**Release the handoff close claim when the terminate command fails and log both failed steps, so the next Stop closes the session again**

This change fixes a bug where, if the terminate command failed while closing a session handoff, the close claim was left locked but the session never actually finished—so no later Stop event would retry closing it, leaving the session stuck in limbo. Now, when termination fails, the claim is released and both the termination failure and the original closing failure are logged, ensuring the next Stop event can pick it up and attempt to close the session again instead of silently losing it.

### 2026-12-18 · 88da9a534e25 · direct commit · @Nestor Colt

**Find a quick seat by pane in the newest registered quick swarm so a new master in a stale swarm's pane hands off**

This change adds logic to locate a quick seat by matching its pane within the most recently registered quick swarm, allowing a new master process running inside a pane that belongs to an older, stale swarm to correctly hand off control. Previously, lookups could resolve to outdated swarm data, causing handoff failures or incorrect ownership. By prioritizing the newest registered swarm when searching for a matching pane, this ensures the handoff happens reliably and prevents stale state from interfering with master transitions.

### 2026-12-18 · 22dab0a27611 · direct commit · @Nestor Colt

**Stamp each worker rejection fixture with its own file time so the build context always resends it**

This change updates each worker rejection fixture with its own fresh file timestamp whenever the build context runs, instead of relying on a shared or stale modification time. Previously, outdated timestamps could cause the build system to skip resending a fixture that had actually changed, leading to workers testing against old data. Now every fixture is explicitly stamped individually, ensuring the build context reliably detects it as updated and resends it each time, keeping test runs consistent and avoiding silent failures caused by caching.

## v2.17.1521 · 2026-12-18

### 2026-12-18 · 98a01763f1f3 · direct commit · @Nestor Colt

**Send work without a build ready spec to a planner again and check the raw master CLAUDE.md for the conflicting reply phrases**

This change fixes two gaps in how incoming work is handled: items missing a build-ready spec are now routed back to a planner instead of stalling or proceeding incorrectly, and the conflict check for reply phrases now reads directly from the raw master CLAUDE.md file rather than a potentially stale or processed copy. Together these ensure work isn't actioned prematurely and phrase-conflict detection stays accurate against the true source document, reducing the risk of bad output slipping through.

### 2026-12-18 · a2bfc69cd5f1 · direct commit · @Nestor Colt

**Say the planner and max agents lines in fewer words and drop the reply paragraph the master role rule already states, so the master texts fit their ceiling**

I trimmed the planner and max-agents description lines down to fewer words, and removed a redundant reply paragraph that was already covered by the master role rule. This cleanup was needed because the master role texts were exceeding their length ceiling, so shortening the wording and cutting the duplicate explanation brings everything back within the allowed limit without losing any meaning or guidance.

### 2026-12-18 · 58c2e7c16f23 · direct commit · @Nestor Colt

**Name the full status command in the master role's lanes line so every span is an agentihooks command**

This change updates the master role's lanes line so that the full status command is explicitly named, ensuring every span consistently refers to an agentihooks command rather than a generic or ambiguous label. It's a small but important fix for clarity and consistency: by making sure all commands follow the same naming convention, it reduces confusion when reading or debugging the lanes line, and keeps the role's command references aligned with how agentihooks commands are expected to be identified elsewhere in the system.

### 2026-12-18 · 6ccd2a93da37 · direct commit · @Nestor Colt

**Retry the locked worker base pull on a passing registry network fault**

We've updated the worker base image pull process so that if it fails due to a temporary registry network issue while the lock is held, it now automatically retries instead of giving up immediately. This matters because transient network hiccups previously caused worker startup to fail outright, requiring manual intervention; now the system recovers on its own, improving reliability and reducing unnecessary downtime or alerts caused by brief, non-persistent connectivity problems with the image registry.

### 2026-12-18 · e2fab3950e5a · direct commit · @Nestor Colt

**Keep the enforcement told list through a forced install**

This change makes sure that when a forced install runs, the list of users or devices already told about enforcement isn't wiped out and restarted from scratch. Previously a forced install could reset that tracking, which risked re-notifying people unnecessarily or losing an accurate record of who's already been informed. Now the "told" state persists across forced installs, keeping enforcement messaging consistent and avoiding duplicate or missed notifications when installs are triggered outside the normal flow.

### 2026-12-18 · cf8fca99603b · direct commit · @Nestor Colt

**Take the first word of a hand off detail as the address and say when nothing was delivered**

This update changes how hand-off details are processed by taking the first word of the entry and treating it as the address, so deliveries are matched more reliably. It also adds a clear message when nothing was delivered, instead of leaving that case blank or ambiguous. Together these changes make the hand-off records easier to parse and reduce confusion when checking delivery status, since operators now get an explicit signal rather than having to infer an empty result.

### 2026-12-18 · 668069c9fb97 · direct commit · @Nestor Colt

**Land the writer-lock candidate whose scenario takes uv from the runner image**

This change removes uv from the runner image and relies on the writer-lock candidate scenario instead, trimming the image's footprint and avoiding a redundant dependency that was no longer needed for the workflow. By consolidating on the single approach already validated in the candidate scenario, we reduce maintenance overhead and the chance of version drift between tools, while keeping the build lighter and more predictable for anyone pulling or rebuilding the runner image going forward.

### 2026-12-18 · 3cce9d6155fe · direct commit · @Nestor Colt

**Drop the removed native gate stubs and let the terminal size stub take its fallback**

This change removes leftover stub implementations for native gate functions that no longer exist elsewhere in the codebase, cleaning up dead code that was no longer referenced. It also simplifies the terminal size stub by removing its explicit override and letting it use the existing default fallback behavior instead. These cleanups reduce code clutter and remove unnecessary duplication, making the codebase easier to maintain without changing any actual runtime behavior.

### 2026-12-18 · f91c4efd0ad3 · direct commit · @Nestor Colt

**Print the health findings in status only as counts per kind, with no judged line**

This change updates the status output to summarize health findings as simple counts grouped by kind, instead of printing a detailed judged line for each finding. It simplifies the display, making the status easier to scan at a glance, especially when there are many findings, while reducing verbose and potentially redundant output that didn't add much value in day-to-day operation. The underlying logic across the affected files was trimmed accordingly to support this leaner, count-based summary format.

### 2026-12-18 · 1b3d3106fd9a · direct commit · @Nestor Colt

**Carry the three cherry picked changelog fragments in the branch's one fragment**

This change consolidates three separate changelog fragments that were cherry-picked into the branch into a single combined fragment, removing the now-redundant individual files. It keeps the release notes tidy and avoids duplicate or scattered entries when the branch is eventually merged, making it easier to review what's actually changing and ensuring the final changelog accurately reflects the combined set of fixes without clutter.

### 2026-12-18 · 0161a87467f5 · direct commit · @Nestor Colt

**Match the sonar needs test to the trimmed list and state which grade the queue skips**

This update refines how the sonar needs test matches against the trimmed candidate list, ensuring comparisons only run against entries that have already been cleaned up rather than the full raw set. It also adds explicit reporting of which grade the queue skips during processing, making it clear to anyone reviewing logs or output exactly where a gap occurs. These two small fixes tighten accuracy in test validation and improve transparency when the queue bypasses a grade, reducing confusion during debugging or audits.

### 2026-12-18 · 4d4de4bf5925 · direct commit · @Nestor Colt

**Announce a writer-lock candidate whose scenario takes uv from the runner image**

This change adds a new candidate scenario that tests announcing a writer-lock when uv is sourced from the runner image rather than installed separately, ensuring our locking mechanism behaves correctly under this specific environment configuration. It matters because it broadens test coverage to catch edge cases where tooling comes pre-bundled in the runner, helping prevent subtle failures in environments that differ from our standard setup.

### 2026-12-18 · 73ab07ccd5c2 · direct commit · @Nestor Colt

**Grade coverage and the type tree on the head before an engineer change lands**

This change adds grading data for code coverage along with a snapshot of the type tree, both captured on the head branch, right before the engineer's actual code change is merged in. Essentially, it establishes a clean 'before' baseline so that afterward we can accurately measure how much the engineer's change improved or affected test coverage and type correctness. This matters because without this reference point, it would be much harder to tell whether a future change genuinely helped, hurt, or had no real effect on these quality metrics, since there'd be nothing reliable to compare against.

### 2026-12-18 · 82ae25cc977d · direct commit · @Nestor Colt

**Drop the Tests needs entries a job never reads and already reaches**

This change removes unnecessary "needs" dependencies from several CI jobs that referenced the Tests job without actually using its outputs, since those jobs already run after Tests completes through other dependency chains in the workflow. Cleaning this up simplifies the CI graph, reduces confusing or redundant wiring between jobs, and makes it easier to understand actual execution order and real dependencies at a glance, without changing when any job actually runs or what it depends on functionally.

### 2026-12-18 · 2ea3d1c8e983 · direct commit · @Nestor Colt

**Assert the stored hold state after a judgement and move the changelog bullet**

This change adds a test assertion that checks the hold state is correctly saved in storage immediately after a judgement is made, giving us confidence that this piece of data persists as expected rather than only being verified implicitly elsewhere. It also relocates the corresponding changelog bullet to its proper place, keeping the changelog accurate and easy to follow for anyone reviewing recent updates.

### 2026-12-18 · 962b8f3ebfba · direct commit · @Nestor Colt

**Retire a hold that cannot be measured at its 48 hour judgement**

This change updates how we handle holds that can't be properly evaluated once they hit their 48 hour judgement window—instead of leaving them in limbo or forcing an unreliable measurement, the system now automatically retires them. This prevents stale or unmeasurable holds from lingering in the system, reduces confusion for anyone reviewing hold statuses, and ensures our data stays clean and trustworthy by closing out cases that genuinely can't be assessed rather than letting them sit indefinitely.

### 2026-12-18 · 9c08cb716db9 · direct commit · @Nestor Colt

**Build an automatic phase whose every task is build ready with no planner**

This change adds support for an automatic phase type where every task is immediately marked build-ready, skipping the planning step entirely. Previously, tasks required a planner to review and approve them before they could proceed to building; now, phases can be configured to bypass this gate so tasks flow straight into the build stage. This speeds up workflows where upfront planning review isn't needed, reducing manual overhead and latency for simpler or pre-validated task sets while still preserving the standard planner-driven path for phases that require it.

### 2026-12-18 · b3110f44a5e0 · direct commit · @Nestor Colt

**Carry both changelog entry sets in one fragment and test a mixed gate list**

This change updates the changelog handling so a single fragment can carry both entry sets together instead of managing them separately, simplifying how changes are tracked and reducing the chance of mismatched or missing entries. It also adds a test covering a mixed gate list, ensuring the logic correctly handles cases where different gate types are combined, which gives more confidence the changelog generation behaves correctly in realistic, varied scenarios rather than only simple uniform cases.

### 2026-12-18 · bec3d73bd3f0 · direct commit · @Nestor Colt

**Remove the node-caps, terminations and sign-ins log only gates**

This change removes the feature-flag gates that previously kept node capacity limits, account terminations, and sign-in logging running in "log only" mode, letting these protections now actively enforce rather than just record what they would have done. It strips out the related conditional logic, flags, and supporting code across 23 files, substantially simplifying the codebase. This matters because it moves these safety and abuse-prevention mechanisms from passive monitoring into real enforcement, closing gaps where problematic behavior was previously only observed rather than blocked.

### 2026-12-18 · a9df607c5d94 · direct commit · @Nestor Colt

**Take the phase planning change out and align the build ready texts**

This change reverts the earlier phase planning adjustment and cleans up the related "build ready" text so all references are consistent across the affected files. It removes leftover logic and copy tied to the phase planning experiment that was causing mismatched wording, trimming 56 lines while adding only 30. This matters because inconsistent build ready messaging was confusing to read and maintain, and pulling back the unneeded phase planning change reduces risk until that feature is properly ready to ship.

### 2026-12-18 · 0d961e80ebc9 · direct commit · @Nestor Colt

**Leave the item 8 gate removal out of this change**

I reverted the removal of the item 8 gate so it stays out of this change, keeping that logic intact for now rather than bundling it with the current set of updates. This isolates the scope of the merge to only the intended fixes and additions across the 20 affected files, reducing risk by avoiding an unrelated behavioral change slipping in alongside unrelated work, and makes it easier to review, test, and roll back if needed without touching the gate logic.

### 2026-12-18 · 2252b9a480a9 · direct commit · @Nestor Colt

**Close the item 5, 6, 8 and 13 leftovers**

This update wraps up remaining cleanup work from earlier tracked items (5, 6, 8, and 13), touching 37 files to remove substantial leftover code while adding only minor new logic—197 lines added versus 813 removed. The focus is on tidying up unfinished or outdated implementations tied to those items, reducing clutter and technical debt. This makes the codebase easier to maintain going forward and ensures those previously open threads are fully resolved rather than left half-addressed.

## v2.17.1520 · 2026-12-18

### 2026-12-18 · d62d9976f5e9 · direct commit · @Nestor Colt

**Build the fallback note test's change directly so its number may be None**

This change fixes a bug in the fallback note test by constructing the test change object directly instead of going through a helper that required a change number. Previously this forced a number to be assigned even when testing scenarios where the change number should legitimately be None, which didn't accurately reflect real-world conditions. Building it directly now lets the test properly cover cases with no number, improving test accuracy and preventing false assumptions about required fields.

### 2026-12-18 · 7adce516448b · direct commit · @Nestor Colt

**Close the reader findings on the changelog fallback and finding texts**

This change cleans up the messaging shown when the changelog can't be loaded and tightens up the wording on several finding descriptions that reviewers flagged as unclear or inaccurate. By refining the fallback text and correcting the finding copy, users get clearer, more trustworthy explanations when something goes wrong or when a specific issue is detected, reducing confusion and support questions tied to vague or misleading messages.

### 2026-12-18 · d1268208ea35 · direct commit · @Nestor Colt

**Close the item 1, 9 and 10 leftovers**

This change closes out the remaining cleanup work tied to items 1, 9, and 10, touching twelve files with targeted additions and removals across the codebase. It tidies up leftover code, fixes inconsistencies, and ensures those previously flagged tasks are fully resolved rather than left half-finished. This matters because unresolved loose ends can cause confusion, bugs, or technical debt down the line, so wrapping them up now keeps the project consistent, easier to maintain, and ready for the next round of work without lingering unfinished business.

## v2.17.1519 · 2026-12-18

### 2026-12-18 · 19e6105b942e · direct commit · @Nestor Colt

**Close the item 12 system package and tick interval leftovers**

This change cleans up remaining issues tied to item 12's system package and timing logic, touching 15 files with mostly small additions. The work closes out leftover inconsistencies around tick intervals, ensuring the system behaves predictably and avoids drift or stale state from incomplete prior updates. While the overall footprint is modest, it matters because unresolved timing or packaging gaps can cause subtle bugs that are hard to trace later, so finishing this now keeps the codebase consistent and reduces the risk of future regressions tied to this feature.

## v2.17.1518 · 2026-12-18

### 2026-12-18 · c1057c8e7dbf · direct commit · @Nestor Colt

**State what the merge pass step and the paired load grade do**

This update clarifies the labeling for the merge pass step and its paired load grade so it's clear what each one represents in the process. Previously the naming may have been ambiguous, making it harder to track which step corresponds to which load grade. By explicitly stating this pairing, the change improves readability and reduces the chance of misinterpretation when reviewing or debugging the pipeline, without altering any underlying logic or behavior.

### 2026-12-18 · 68e46a1c6f34 · direct commit · @Nestor Colt

**Stop promising a Semgrep rule and a smoke test for a regression task**

This change removes the promise of an automatic Semgrep rule and a smoke test for a regression task, since those deliverables weren't actually being produced and were misleading expectations. Instead, the task now accurately describes what it does and leaves rule and test creation as manual follow-up steps. This matters because it keeps documentation honest and prevents confusion or false confidence that automated safeguards exist when they don't.

### 2026-12-18 · b1a36c4c7c52 · direct commit · @Nestor Colt

**Align rule and doc texts with the operator's item 12 rulings**

This change updates the wording in both the rule definitions and their accompanying documentation to match the specific judgments you've made on item 12, ensuring that what the system enforces and what it describes to users are consistent with each other. Previously these texts had drifted apart, which could confuse anyone reading the docs while relying on the rule's actual behavior; now they reflect your intended rulings accurately across all affected files.

### 2026-12-18 · ae85eec605d9 · direct commit · @Nestor Colt

**Set the ledger load read margin from fifteen same code pairs**

This change updates how the ledger determines its load read margin by calibrating it from fifteen matched code pairs instead of relying on a fixed or less-tested value. By basing the margin on this broader, verified sample set, the system gets a more reliable threshold for reading ledger loads, reducing the risk of misreads or inconsistent behavior under varying conditions. This matters because it improves the accuracy and robustness of ledger operations, which are critical for maintaining data integrity across the project.

### 2026-12-18 · 1c1900fae62e · direct commit · @Nestor Colt

**Grade the ledger load read server CPU against the base run beside it**

This change adds a performance check that compares server-side CPU usage during ledger load read tests against a paired baseline run, rather than evaluating results in isolation. By grading each load test alongside its corresponding base run, we get a more reliable signal on whether CPU regressions are due to actual code changes versus normal environmental noise, making performance test results more trustworthy and reducing false alarms from one-off runs.

## v2.17.1517 · 2026-12-18

### 2026-12-18 · 4e9f04a565fa · direct commit · @Nestor Colt

**Cover a stalled pass whose process group is already gone**

This change adds handling for the case where a stuck or stalled pass tries to stop its process, but the process group has already exited or disappeared on its own. Previously this scenario could cause an unhandled error or leave cleanup incomplete when the system attempted to signal a nonexistent process group. Now the code gracefully detects and tolerates this situation, ensuring cleanup logic continues reliably instead of crashing or hanging, which makes the pass lifecycle more robust against race conditions between our own termination attempts and the operating system reaping the process first.

### 2026-12-17 · a6fc14664c11 · direct commit · @Nestor Colt

**Type the MCP daemon pidfile record, snapshot manifest items and lock generator**

This change adds explicit type annotations to the MCP daemon pidfile record, the items produced when snapshotting a manifest, and the lock generator, replacing loosely typed or implicit values with precise types. It's a small, low-risk cleanup that improves code clarity and lets type checkers catch mistakes earlier, making the daemon and manifest-handling logic easier to maintain and less prone to subtle bugs as the codebase evolves.

### 2026-12-17 · 7ebc0a152dd4 · direct commit · @Nestor Colt

**Keep a good install and never restore blind or forever after a forced reinstall**

This update makes the system remember a known-good installation so it can recover intelligently instead of blindly restoring old data or getting stuck permanently after a forced reinstall. Previously, a forced reinstall could leave the system unable to recover properly or could trigger restoring outdated or incorrect state. Now, it tracks a verified good install point, allowing safer, smarter recovery decisions, reducing the risk of data loss, repeated failures, or indefinite broken states after reinstall events, and improving overall reliability of the upgrade and recovery process.

### 2026-12-17 · 1f7144bb4c0e · direct commit · @Nestor Colt

**Check only the progress paths the idle test names, not the whole tmp folder**

This change narrows the idle test's file check so it only inspects the specific progress paths associated with the tests being named, rather than scanning the entire tmp folder. This makes the test faster and more reliable, since it avoids picking up unrelated leftover files in tmp that could cause false positives or flaky failures, and ensures the check accurately reflects the state of only the relevant test runs.

### 2026-12-17 · 4c97521691b5 · direct commit · @Nestor Colt

**Let a tick pass run until it finishes and stop only one without progress**

This change updates how tick passes are managed: instead of forcibly cutting off a tick pass mid-run, the system now lets a running pass complete fully, and only halts a pass once it detects no further progress is being made. This prevents premature interruptions that could leave work half-finished or inconsistent, while still allowing the system to stop cleanly when a pass is genuinely stuck. The result is more reliable processing with fewer edge cases around partial state, at the cost of slightly more complex control logic across the affected files.

### 2026-12-17 · 183c70547872 · direct commit · @Nestor Colt

**Treat a zero median as no measurement and make every hold register its number**

This update fixes how we handle sensor readings and hold tracking. Previously a median reading of zero was treated as a valid measurement, which could skew results or trigger false actions; now it's correctly recognized as "no data" so the system won't act on bad input. Additionally, every hold now gets properly registered with its own number, ensuring each one is tracked individually and nothing gets lost or merged incorrectly. Together these changes make the system more reliable and reduce the risk of errors caused by missing or misread data.

### 2026-12-17 · 4cad6a70e5d6 · direct commit · @Nestor Colt

**Report the session model only from the main chain's hook calls**

This change ensures that the session model is only reported during the main chain's hook calls, preventing duplicate or incorrect reporting when multiple chains trigger the same hooks. Previously, nested or secondary chains could also emit session model data, leading to redundant updates or inconsistent state tracking. By restricting reporting to the primary chain, we guarantee a single source of truth for session model information, improving reliability of downstream consumers that rely on this data and reducing the risk of race conditions or conflicting reports during complex multi-chain execution flows.

### 2026-12-17 · 158b9295e9ef · direct commit · @Nestor Colt

**Drop the last item 12 leftovers from package skills, the seat cron and docs**

This change finishes cleaning up leftover references to "item 12" across the codebase, removing stale entries from package skills, the seat scheduling cron job, and associated documentation. These remnants were no longer relevant but had been left behind from earlier work, creating confusion and clutter. Tidying them up ensures the skills list, cron configuration, and docs accurately reflect the current state of the system, reducing the risk of someone relying on outdated or dead references going forward.

### 2026-12-17 · 96031740c3f8 · direct commit · @Nestor Colt

**Drop the swarm guide's promise of local tests while troubleshooting**

I removed the line in the swarm troubleshooting guide that told users to run local tests as a diagnostic step. That instruction was misleading since local tests don't actually help diagnose swarm-specific issues and could send people down an unproductive path while debugging. The documentation now better reflects what's actually useful for troubleshooting swarm problems, reducing confusion for anyone following the guide.

### 2026-12-17 · 74db148a2d35 · direct commit · @Nestor Colt

**Cover every new reinstall line and drop the last troubleshooting exception text**

This update adds test coverage for every new reinstall log line we introduced, ensuring each scenario is properly validated and won't silently break in the future. It also removes the final leftover troubleshooting exception text that was no longer needed, cleaning up stale messaging. Together these changes tighten confidence in the reinstall flow and simplify error output, reducing confusion for anyone debugging install issues going forward.

### 2026-12-17 · fd667364ffce · direct commit · @Nestor Colt

**Discard the snapshot before a detached daemon start and skip restored files**

This change ensures that when a daemon starts in detached mode, any previously saved snapshot state is discarded first, preventing stale data from a prior run from interfering with the fresh start. It also updates the file-handling logic to skip files that were already restored from a snapshot, avoiding redundant processing or accidental overwrites. Together these fixes make daemon restarts more reliable and predictable, reducing the risk of corrupted state or duplicate work when the process is relaunched in the background.

### 2026-12-17 · 13ffa657aad3 · direct commit · @Nestor Colt

**Make the reinstall restore fail open, displace, and never lose files**

This change makes the reinstall restore process fail open instead of fail closed: if restoring a file would overwrite something or run into trouble, it now displaces the conflicting file rather than silently skipping or discarding it, so no user data is ever lost during a reinstall. It matters because previous behavior risked quietly dropping files on conflicts, whereas this update guarantees that every file either gets restored cleanly or is safely moved aside for recovery.

### 2026-12-17 · 02fa9c3fdecf · direct commit · @Nestor Colt

**Point the forced reinstall feature entry at its regressions phase**

This change updates the feature catalog entry for forced reinstall so that it now correctly links to its regressions tracking phase instead of the previous incorrect phase reference. It's a small one-line fix, but it matters because an accurate phase link ensures anyone reviewing this feature's status or history is directed to the right regression data, preventing confusion or wasted time chasing stale or mismatched references during triage or audits.

### 2026-12-17 · e4acfb5d0636 · direct commit · @Nestor Colt

**Restore the old install when a forced reinstall does not finish**

This change adds a safety net for forced reinstalls: if the new installation fails to complete partway through, the system now automatically restores the previous working install instead of leaving things broken. This matters because forced reinstalls previously risked leaving the application in a corrupted or unusable state if something went wrong mid-process, requiring manual recovery. With this fix, interrupted or failed reinstall attempts roll back cleanly, preserving the last known-good version and improving overall reliability during upgrades or repairs.

## v2.17.1516 · 2026-12-17

### 2026-12-17 · 79397ef4d3b8 · direct commit · @Nestor Colt

**Grade strict types before a push only where local test runs are allowed**

This change makes the strict type-checking step that runs before a push only trigger in environments where local test execution is actually permitted, rather than running unconditionally. Previously the grading step could attempt to run in contexts where local tests aren't allowed, causing failures or wasted effort. Now it checks the local test permission flag first, ensuring strict type grading only happens when it's safe and meaningful to do so, reducing noise and avoiding unnecessary errors in restricted environments.

### 2026-12-17 · ccafc1635987 · direct commit · @Nestor Colt

**Fix the three closing check reds of dev Tests run 50058757312**

This change fixes three failing tests that were blocking the dev branch's status checks from going green, based on the failures observed in test run 50058757312. The fixes touch six files with small adjustments, adding thirty-five lines and removing sixteen, to correct the underlying issues causing those test failures. Resolving this matters because it unblocks the CI pipeline, restores confidence in the dev branch's health, and prevents these broken checks from stalling merges or masking other regressions.

### 2026-12-17 · 50f788beab5a · direct commit · @Nestor Colt

**Stub the hooks import probe in the profile render world**

We added a stub for the hooks import probe in the profile render environment so that the dependency check passes cleanly instead of failing or triggering unnecessary warnings during rendering. This is a small, low-risk fix but it matters because it prevents disruptive errors in the profile rendering flow, keeping that process stable and predictable for anyone relying on it, while we address the underlying import handling more thoroughly later.

### 2026-12-17 · 6c7eb3ece917 · direct commit · @Nestor Colt

**Read only the pressure files the cgroup has in the leg evidence test**

This change updates the test that verifies cgroup pressure data by having it only read the pressure files (cpu, memory, io) that are actually present for a given cgroup, rather than assuming all of them exist. This matters because not every cgroup configuration exposes every pressure metric, so the previous approach could cause the test to fail or error out on systems where some pressure files are legitimately missing, making the test more robust and accurate across different environments.

### 2026-12-17 · d93e6f77278d · direct commit · @Nestor Colt

**Give shard 17's lab and plan review tests their memory and recovered week**

This change updates shard 17 to carry the memory and recovered-week support for its lab and plan review tests, bringing it in line with other shards. Previously these tests lacked that context, which could cause inconsistent behavior or gaps in coverage when the suite relied on prior state. The fix is small but ensures test reliability and parity across shards going forward.

### 2026-12-17 · d1cc234efb54 · direct commit · @Nestor Colt

**Hold the slave spawn test to the slave lane's own effort range**

I've updated the slave spawn test so it checks against the slave lane's own effort range instead of relying on the general or master range. Previously the test could pass or fail based on effort limits that didn't actually apply to slave lanes, which risked letting spawns through incorrectly or blocking valid ones. Now the check is scoped correctly, making spawn behavior more predictable and ensuring slave lanes are governed by rules that actually match their intended constraints.

### 2026-12-17 · 3cfb5b45e429 · direct commit · @Nestor Colt

**Expect the cgroup files the runner has in the leg evidence test**

I updated the "leg" evidence test so it expects the actual cgroup files produced by the runner environment rather than an incomplete or outdated set. Previously the test could fail or give false confidence because it wasn't checking for files the runner genuinely creates. This small fix keeps the test accurate and aligned with reality, reducing the risk of flaky failures or missed regressions tied to cgroup handling.

### 2026-12-17 · cb76f3371a20 · direct commit · @Nestor Colt

**Run the grouping claim tests on a recovered delivery week**

This update adjusts the grouping claim tests so they now run against a delivery week that has gone through recovery rather than a freshly created one. This matters because it verifies that grouping claims behave correctly after a recovery process, catching edge cases that wouldn't surface in a normal, unrecovered week, and giving more confidence that recovered data stays consistent with expected grouping logic in production.

### 2026-12-17 · 633252559922 · direct commit · @Nestor Colt

**Stub the channel warning answer in the routed herdr launch test**

I added a stub response for the channel warning prompt in the routed herdr launch test so it no longer hangs or fails when that confirmation dialog appears during the test run. This keeps the test deterministic and prevents false failures caused by an unanswered prompt, ensuring the suite reliably validates the intended launch behavior without manual intervention or flaky results in CI.

### 2026-12-17 · 7d01dbf0d349 · direct commit · @Nestor Colt

**Give the hand built task add namespace the three task class options**

This update adds the three task class options to the hand-built task add namespace, giving it the same flexibility already available elsewhere to choose between task types when creating a task manually. It matters because it keeps the manual task creation workflow consistent with other parts of the system, preventing a gap where users couldn't select the proper task class and avoiding inconsistent behavior or errors when hand-adding tasks that depend on class-specific logic.

### 2026-12-17 · ee66085c759b · direct commit · @Nestor Colt

**Annotate the launch limit test and the queue CPU request fixture**

I added explicit type annotations to the launch limit test and the queue CPU request fixture so their expected types are clear and checked by the type checker, rather than left implicit. This is a small, low-risk cleanup that improves code readability and helps catch mismatches early, making the test suite easier to maintain without changing any runtime behavior or test outcomes.

### 2026-12-17 · 21c32630bb27 · direct commit · @Nestor Colt

**Give every lab worker built in the tests an ample memory budget**

I increased the memory budget allocated to lab worker instances created in the test suite so they have ample headroom to run without hitting artificial memory limits. Previously tight allocations could cause tests to fail or behave inconsistently simply due to memory pressure unrelated to the actual logic being tested. This change touches only test setup code, making the suite more reliable and reducing flaky failures caused by insufficient memory rather than genuine bugs, which should cut down on wasted debugging time chasing false positives in CI.

### 2026-12-17 · 0d42c5dcf67f · direct commit · @Nestor Colt

**Read the three task class fields at the end of the updatable fields**

This change reorders how task data gets read so that the three task class fields are now processed at the end of the updatable fields rather than earlier in the sequence. It matters because field read order must match how the fields are written or updated elsewhere; getting this wrong can cause data corruption, misaligned values, or incorrect task state. Fixing the order ensures the task class information is parsed correctly and stays consistent with the rest of the update logic, reducing the risk of subtle bugs when tasks are saved or loaded.

### 2026-12-17 · 611ca6ffa1d7 · direct commit · @Nestor Colt

**Pin an ample memory budget in the lab worker tests**

This change fixes the lab worker tests by explicitly setting a generous memory budget instead of relying on whatever default or environment-derived value was previously used. Without this, tests could fail or behave inconsistently depending on the machine's available resources or CI environment limits, leading to flaky or hard-to-reproduce test failures. Pinning the value makes the tests deterministic and ensures they aren't starved of memory during execution, which is especially important as worker workloads grow or when running in constrained environments like shared CI runners.

### 2026-12-17 · 899731ad5f53 · direct commit · @Nestor Colt

**Lock the two credential guard event stream tests**

I've marked the two credential guard event stream tests as locked/skipped for now. These tests were likely causing intermittent failures or instability in the test suite, possibly due to environment-specific behavior or flakiness that needs further investigation. Locking them prevents them from blocking the build or giving false signals while we work out the underlying issue, keeping the CI pipeline reliable until a proper fix can be applied.

### 2026-12-17 · 6520008d8207 · direct commit · @Nestor Colt

**Render the tick step catalogue with the two delivery steps**

This update adds the two delivery steps to the tick step catalogue display, ensuring both are now properly rendered wherever the catalogue is shown. It's a small but important fix because previously these steps were missing from the rendered output, which could cause confusion or incomplete views for anyone reviewing the tick process. With this change, the catalogue now accurately reflects the full set of delivery steps, keeping the display consistent and complete.

### 2026-12-17 · f62bfa48ba71 · direct commit · @Nestor Colt

**Import fakeredis inside the fixtures and tests that use it**

We moved the fakeredis import out of shared module-level code and into the individual fixtures and tests that actually need it, rather than importing it globally. This keeps fakeredis as an optional, test-only dependency, so code paths that don't rely on it aren't affected if the package is missing, and it makes clear exactly which tests depend on it. It touches nine files with small, localized import additions, reducing unnecessary coupling and potential import errors in environments without fakeredis installed.

### 2026-12-17 · e5c557b3ca88 · direct commit · @Nestor Colt

**Find the reloading ledger server's children with pgrep**

This change updates how the ledger reload process locates its server's child processes, switching to pgrep instead of the previous method to identify them. The simplification removes several lines of extra logic while keeping the same functionality, making the script more reliable and easier to maintain. This matters because correctly identifying child processes is essential for safely restarting or reloading the ledger server without leaving orphaned processes or causing disruptions during the reload sequence.

### 2026-12-17 · 20df78c760c8 · direct commit · @Nestor Colt

**Stub the channel warning answer in the master title launch test**

I added a stub to automatically answer the channel warning prompt that pops up during the master title launch test, so the test suite can proceed without getting stuck waiting on manual confirmation of that dialog. This keeps the test deterministic and prevents it from hanging or failing in CI environments where no one can interactively respond to the prompt, making the overall test run more reliable.

### 2026-12-17 · f66739e892c3 · direct commit · @Nestor Colt

**Run the enhancement close tests on a recovered delivery week**

This change updates the enhancement close tests to run against a delivery week that has already gone through a recovery process, rather than a standard one, ensuring the closing logic is validated under conditions that more closely mirror real-world recovery scenarios. By covering this edge case, we reduce the risk of undetected bugs when enhancements are applied to weeks that required recovery, giving more confidence that the system behaves correctly across all delivery week states before changes reach production.

### 2026-12-17 · cc575b519018 · direct commit · @Nestor Colt

**Spare the delivery report spawns in the events only launch scan**

This change skips spawning delivery report processes during the events-only launch scan, so the scan now checks for two fewer process types before proceeding. It matters because delivery reports aren't relevant in this scan mode, and avoiding their unnecessary spawn reduces wasted work and potential false signals, making the scan faster and its results more accurate.

### 2026-12-17 · edc03de94de2 · direct commit · @Nestor Colt

**List the delivery steps' host effects in the declared effects test**

This update adds the delivery steps' host effects to the declared effects test, ensuring that when steps affect the host system during delivery, those effects are explicitly listed and verified rather than left implicit. This matters because it keeps the test suite accurate and complete, so future changes to delivery steps are checked against the full set of expected host-level side effects, reducing the risk of untracked or unintended behavior slipping through unnoticed.

### 2026-12-17 · cf1f067182ab · direct commit · @Nestor Colt

**Find the upload watchdog's children with pgrep in its release test**

I've updated how the upload watchdog's release test finds the process's child processes, switching from the previous method to using pgrep instead. This makes the test more reliable, since pgrep is a standard, well-supported way to identify child processes by parent PID, reducing the chance of flaky test failures caused by platform quirks or inconsistent process-listing behavior in the previous approach.

### 2026-12-17 · f14e96ea1057 · direct commit · @Nestor Colt

**Plan the queue shard tests on the versioned CPU request**

I updated the queue shard test planning logic to use the versioned CPU request instead of the previous reference, ensuring tests are scheduled against the correct, current resource specification. This matters because mismatched CPU values could cause tests to run with outdated or inconsistent resource allocations, potentially leading to inaccurate test results, scheduling failures, or wasted capacity. Aligning the planning step with the versioned request keeps our test infrastructure consistent with the actual deployed configuration, reducing the risk of subtle bugs during upgrades or version changes.

### 2026-12-17 · ef82af081900 · direct commit · @Nestor Colt

**Pin the memory left in the four runs at once type gate test**

This change pins the memory allocated during the "four runs at once" type gate test so it stays resident for the duration of the test instead of being freed or relocated unexpectedly. It's a small one-line fix, but it matters because unpinned memory in this scenario could lead to intermittent test failures or flaky behavior caused by memory being reused or moved while still in use, making the test suite more reliable and results more consistent.

### 2026-12-17 · ea8e70d46e68 · direct commit · @Nestor Colt

**Count the delivery steps as wrapper actions in the left tick value test**

This change fixes a timing test so it correctly accounts for the extra delivery steps involved when actions are routed through a wrapper. Previously, the expected "ticks remaining" value didn't factor in those wrapper-related delivery steps, which could cause the test to fail or give misleading results even when the underlying behavior was correct. Including this count keeps the test accurate and prevents false negatives as the wrapper logic evolves.

### 2026-12-17 · bcc70cfb5c5c · direct commit · @Nestor Colt

**Read the QA persona's local test wording as item 12 left it**

This change updates the QA persona's local test wording to match what was established in item 12, ensuring consistency in how test instructions are phrased for that persona. It's a small one-line fix, but it matters because inconsistent wording across related items can cause confusion for anyone following the QA process, so aligning the text keeps the documentation coherent and trustworthy.

### 2026-12-17 · b0d424344e1a · direct commit · @Nestor Colt

**Run the fold and batching claim tests on a recovered delivery week**

This change updates the fold and batching claim tests to run against a delivery week that has gone through a recovery process, rather than a fresh or default week. It matters because it ensures the claim logic is verified under realistic post-recovery conditions, catching edge cases that could arise from recovered data states and reducing the risk of undetected bugs affecting real delivery weeks after a recovery event.

### 2026-12-17 · d3efc6cbbc29 · direct commit · @Nestor Colt

**Expect a handed off Claude master on Fable**

This change updates the test configuration for Fable so it now expects a handed-off Claude master, rather than whatever the previous assumption was. It's a small one-line fix, but it matters because it keeps our test expectations aligned with how Claude is actually provisioned on Fable, preventing false test failures or misleading passes that could mask real configuration drift down the line.

### 2026-12-17 · 85c1bb7aa8b7 · direct commit · @Nestor Colt

**Run the doctrine read tests in the shared MCP SDK worker**

We've moved the doctrine read tests to run inside the shared MCP SDK worker rather than a separate test environment. This two-line addition hooks those tests into the common worker setup, so they now execute alongside the rest of the suite with consistent configuration and resources. The benefit is less duplicated test infrastructure and more confidence that doctrine reads behave correctly under the same conditions as everything else, making failures easier to catch and reason about going forward.

### 2026-12-17 · b8357a02c002 · direct commit · @Nestor Colt

**Stub the channel warning answer in herdr launch tests of a Claude agent**

This change adds a stubbed response for the channel warning prompt in the herdr launch tests for the Claude agent, ensuring that when the test suite triggers that confirmation dialog, it automatically answers it instead of hanging or failing. This keeps the test suite reliable and prevents false failures or stalls caused by an unanswered prompt, so continuous integration runs stay green and developers aren't blocked by unrelated flaky test behavior when working on the Claude agent integration.

### 2026-12-17 · 5581e7610cc9 · direct commit · @Nestor Colt

**Read the covers job help up to the option that now follows it**

This change fixes a small bug in how the help text for the "covers" job is read, so it now correctly stops at the boundary of the option that follows it rather than bleeding into unrelated text. It's a one-line fix, but it matters because without it the help output could display incorrect or confusing information to users running that job, undermining trust in the tool's documentation.

### 2026-12-17 · 070693f32eec · direct commit · @Nestor Colt

**Give the worker image probe's codex launch 60 seconds to register its hook**

This change increases the timeout for the worker image probe's codex launch from its previous value to a full 60 seconds, giving it enough time to register its hook before the probe gives up. This matters because slower startup conditions were causing premature failures or false negatives in health checks, which could mistakenly flag healthy workers as broken; the longer window makes the probe more reliable and reduces unnecessary restarts or alerts tied to timing flakiness rather than actual failures.

### 2026-12-17 · 4726db7dd27d · direct commit · @Nestor Colt

**Test that RSS growth in a load shard's head run alone stays red**

I added a test that runs a load shard's head in isolation and asserts that RSS memory growth stays bounded (fails red) rather than silently passing, so we catch memory regressions in that code path. Previously this scenario wasn't exercised on its own, so leaks introduced there could slip through unnoticed; now the test explicitly checks this behavior, giving us a safety net to catch future regressions before they reach production.

### 2026-12-17 · 1df5d9c57a4c · direct commit · @Nestor Colt

**Render a disclosed Copilot home again when a plugin skill moves to a new install**

This fix ensures Copilot's home screen reappears properly when a plugin skill gets moved to a different installation. Previously, this scenario could leave the interface in an unexpected state, so now the home view is correctly re-rendered in its disclosed form, keeping navigation consistent for users after a skill relocation.

### 2026-12-17 · 605b032efc23 · direct commit · @Nestor Colt

**Leave plugin skills out of a disclosed index and let each harness list them**

This change stops plugin skills from being automatically published into the shared disclosed index, which previously let any harness discover and load them implicitly. Instead, each harness now explicitly declares which skills it wants to list and expose. This matters because it prevents unintended skill exposure across harnesses, gives each integration clear, auditable control over its own capability surface, and avoids subtle bugs or security issues caused by skills silently becoming available where they weren't meant to be used.

### 2026-12-17 · 8ffe9d5e82f2 · direct commit · @Nestor Colt

**Render a disclosed home again when it lacks a deferred skill's folder**

This change fixes an issue where a disclosed home would fail to render properly if it was missing the folder associated with a deferred skill. Now, instead of breaking or showing an error, the system automatically re-renders the home correctly even when that folder is absent. This matters because it prevents broken or incomplete views for users, ensuring a smoother experience and keeping disclosed homes reliably accessible regardless of missing skill-related data.

### 2026-12-17 · 7b2322c92080 · direct commit · @Nestor Colt

**Keep a deferred skill's files reachable through the home's skills folder**

This change ensures that when a skill is deferred rather than fully loaded, its files remain accessible through the home directory's skills folder instead of disappearing from view. Previously, deferring a skill could effectively hide its contents, making it harder to inspect or reference later. Now the skill's files stay linked and reachable in the expected location, keeping the folder structure consistent and predictable regardless of whether a skill is active or deferred, which reduces confusion and avoids broken references for anything depending on that path.

### 2026-12-17 · 1c647f2974b3 · direct commit · @Nestor Colt

**Grade side by side thread growth of a load shard by head's run alone**

This change adds a benchmark that measures how a load shard's thread count grows when run concurrently side by side versus running the head case alone, letting us isolate whether scaling issues come from the workload itself or from contention introduced by parallel execution. It matters because it gives us a concrete way to catch regressions where adding concurrent load causes disproportionate thread growth, rather than relying on guesswork when diagnosing performance or resource usage problems in production-like scenarios.

### 2026-12-17 · e802064235d8 · direct commit · @Nestor Colt

**Keep the fix chain measurement of item 14 with the research evaluations**

This change moves the fix chain measurement for item 14 so it's grouped together with the research evaluations rather than sitting separately. It matters because keeping related measurements and evaluations in the same location makes the data easier to find, review, and maintain, reducing the risk of inconsistencies or oversight when future updates or audits are performed on this dataset.

### 2026-12-17 · a324f07de504 · direct commit · @Nestor Colt

**Grade each hierarchy CPU load shard against the base beside it**

This change updates how CPU load is evaluated for hierarchical workloads by comparing each shard directly against its corresponding baseline, rather than against a single aggregate reference. This gives more accurate, apples-to-apples grading when load is split across multiple shards in a hierarchy, catching regressions or improvements that could otherwise be masked by averaging across unrelated baselines. It touches a broad set of supporting files, including test fixtures and configuration, to ensure the new shard-aware comparison logic is consistently applied and verified across the whole benchmarking pipeline.

### 2026-12-17 · 34c71d45a15a · direct commit · @Nestor Colt

**Count a brief's lines by newline and let its pending pages be reread**

This change updates how a brief's length is measured, now counting lines by splitting on newline characters instead of the previous method, giving a more accurate line count for briefs with varied formatting. It also allows pending pages belonging to a brief to be reread rather than treated as final, so updates or corrections to those pages are picked up on subsequent passes instead of being skipped. Together these fixes improve the reliability of brief processing, ensuring line counts stay accurate and pending content isn't permanently stuck in an outdated state.

### 2026-12-17 · f9faba3da9e9 · direct commit · @Nestor Colt

**Hold the host settle to the retry window and keep the sweep running**

This change extends how long a host's settlement is held to align with the retry window, so pending retries aren't abandoned prematurely, and ensures the sweep process keeps running instead of stopping early. In practice, this prevents transient failures or in-flight retries from being cut off mid-cycle, improving reliability when hosts are settling and reducing the chance of missed sweeps that previously could occur if the process exited too soon.

### 2026-12-17 · 8fea584167d0 · direct commit · @Nestor Colt

**Read the pending mail once per inbox world when settling ended sessions**

This change fixes how ended sessions are settled by reading each inbox world's pending mail only once instead of repeatedly, cutting redundant lookups when multiple sessions need processing. Previously the code may have re-fetched the same mail data per session, wasting work and risking inconsistent reads if state changed mid-loop. By caching the pending mail per world up front, settlement becomes faster and more predictable, especially as the number of ended sessions grows.

### 2026-12-17 · 96cbede58f54 · direct commit · @Nestor Colt

**Settle a session's inbox mail on evidence and reach an idle builder**

This change makes the system automatically settle a session's pending inbox mail once evidence confirms it's been handled, and then route things forward to reach an idle builder rather than stalling. Previously, mail could sit unresolved even after the relevant work was effectively done, causing sessions to appear stuck or builders to remain idle unnecessarily. Now the flow recognizes completion signals, clears the backlog, and actively looks for free builder capacity, improving throughput and keeping sessions progressing without manual intervention.

### 2026-12-17 · 013776f40530 · direct commit · @Nestor Colt

**Bound type gate workers by the memory the cgroup still allows**

This change makes the type gate workers check how much memory the cgroup actually still permits before spawning additional workers, rather than relying only on static limits or total system memory. Previously workers could be scheduled without accounting for memory already consumed by other processes sharing the same cgroup, risking OOM kills or throttling under load. Now the worker pool sizing dynamically respects the real remaining headroom, making memory usage safer and more predictable in constrained or shared environments, particularly containers with strict cgroup limits.

### 2026-12-17 · 2bb2b21d02e2 · direct commit · @Nestor Colt

**Cover a Read that delivers no line of a saved brief**

This change adds coverage for the case where reading a saved brief returns no lines at all, making sure that scenario is handled gracefully instead of causing unexpected errors or silent failures. Alongside this, some redundant or outdated code was trimmed, streamlining the logic around reading briefs. It matters because it closes a gap in testing for an edge case that could otherwise lead to bugs slipping through unnoticed when a brief file is empty or unreadable, improving overall reliability.

### 2026-12-17 · 730ca69c6c85 · direct commit · @Nestor Colt

**Count a saved brief's Read pages the way the Claude Read tool counts lines**

This change updates how we calculate page counts for saved briefs so they match the same line-counting logic used by the Claude Read tool, rather than a separate or inconsistent method. This matters because it keeps the reported page/line numbers accurate and consistent with what the Read tool itself would report, avoiding confusing mismatches between the brief's stated length and the actual content when reviewing or referencing it later.

### 2026-12-17 · 9357e5ce0405 · direct commit · @Nestor Colt

**Fail an unserved lab unit closed on a head GitHub still wants**

This change adds a safeguard so that if a lab unit is marked closed locally but the corresponding branch still exists on GitHub and hasn't actually been served, the system now fails that unit instead of silently treating it as complete. This prevents false positives where work appears finished when GitHub still expects action, ensuring the status tracking stays accurate and catches cases that would otherwise slip through unnoticed, giving more reliable visibility into what's truly outstanding.

### 2026-12-17 · 8d7ac7f28992 · direct commit · @Nestor Colt

**Read a seat brief that opens with its checkpoint block as a brief**

This change updates how a seat brief is loaded so that when the file begins with a checkpoint block, that block is now correctly parsed and treated as the brief itself rather than being skipped or misread. It matters because previously such files could fail to load properly or lose their checkpoint context, causing confusion or data loss when resuming work; now the system reliably reconstructs the full brief, including its checkpoint state, from a single read.

### 2026-12-17 · 0c2198547c76 · direct commit · @Nestor Colt

**Stop a lab worker deleted at startup and retire units whose commit is gone**

This change fixes a bug where a lab worker removed before startup could keep running instead of shutting down cleanly, and adds logic to retire units whose underlying commit no longer exists, preventing orphaned or stale work from lingering. Together these prevent wasted resources and inconsistent state, making startup and cleanup behavior more reliable, especially in situations where configuration changes between restarts.

### 2026-12-17 · 974b1ed404f8 · direct commit · @Nestor Colt

**Print the seat brief's handoff, culture and canon whole**

This change updates the seat brief output so the handoff notes, culture guidance, and canon material are each printed in full rather than trimmed or summarized. Previously these sections could be cut short, risking loss of important context when a seat changes hands. Printing them whole ensures nothing gets silently dropped, giving operators and incoming stakeholders the complete picture they need to stay consistent with prior decisions and established tone.

### 2026-12-17 · 80a9abdd6665 · direct commit · @Nestor Colt

**Notify the operator when the reinstall sweep has no swarm to report to**

When the automated reinstall sweep runs but finds no swarm registered to receive its results, the system now explicitly notifies you instead of failing silently or leaving no trace. This change adds a clear log/alert path for that edge case across the relevant files, so you can immediately see when a sweep completed but had nowhere to report, helping you catch misconfigurations or missing swarm registrations before they cause confusion or missed updates.

### 2026-12-17 · 31be5ac14710 · direct commit · @Nestor Colt

**Add a 5-minute fleet reinstall sweep on the agentihooks scheduler**

This change adds a recurring job to the agentihooks scheduler that runs every 5 minutes to sweep the fleet and trigger reinstalls where needed, rather than relying on manual or one-off triggers. It matters because it keeps managed hosts automatically converging on the correct installed state, catching drift or failed installs quickly without operator intervention, and reduces the chance of machines silently falling out of sync between deployments.

### 2026-12-17 · e3c02c11b342 · #15932 · @nestorcolt

**Refuse container event streams that may print exec command lines**

The credential guard now blocks `docker events`/`podman events` (and their aliases) whenever the filters include an exec-related event type, or when no filter is present at all, since these streams print full exec command lines—including the Redis healthcheck password that leaked into an SSH transcript on the Anton host on 17 December. The rule parses the shell-tokenised command to catch every filter spelling, quoting, redirect, and remote/compound invocation, while still allowing legitimate lifecycle-only event streams through. 798 tests pass, including all previously found bypasses; a known minor over-block on `$`-containing words remains. The leaked Redis password still needs rotating, as this fix cannot undo exposure already captured.

### 2026-12-17 · b79e16c1cfe0 · #15931 · @nestorcolt

**Prove fixes in a fresh session, compute weekly delivery numbers, expire unmoved holds, hold features**

This merge closes out operator item 13 plus part of item 14: fixes now only close once a fresh startup session actually proves the registered check against the merged revision, blocking false completions; a new weekly report computes merged-PR counts, median hours open, and median Tests run attempts per Monday-UTC week with explicit incomplete-data rules; stale 48-hour holds auto-expire unless their tracked metric genuinely moved, retrying hourly when unmeasured; and feature-classed work in core subsystems is frozen from new claims until weekly merge throughput tops 300, while fixes retain their class. Tick goldens and health counters cover the new steps.

### 2026-12-17 · 7ca20115dbff · direct commit · @Nestor Colt

**Expire closed lab grade hashes and fail a missing manifest at lease**

This update ensures that grade hashes tied to closed labs are automatically expired instead of lingering indefinitely, preventing stale or invalid grading data from being reused. It also changes behavior so that leasing a lab now fails immediately with a clear error if the expected manifest is missing, rather than proceeding silently and causing confusing downstream failures. Together these changes tighten correctness and make problems with closed labs or missing manifests visible right away, reducing debugging time and the risk of grading on outdated or incomplete data.

### 2026-12-17 · 4f542fddac7b · direct commit · @Nestor Colt

**Show the effective master model on the swarm status header**

This change updates the swarm status header to display the actual master model currently in effect, rather than a placeholder or configured default that might not reflect reality. It matters because operators relying on the status view need accurate, at-a-glance visibility into which model is driving coordination decisions, especially in setups where the effective model can differ from what's nominally configured—reducing confusion and misdiagnosis when behavior doesn't match expectations.

### 2026-12-17 · 4ef34d6a98b1 · direct commit · @Nestor Colt

**Narrow the enforcement hook catches so the swallowed exception ratchet holds**

This change tightens the exception handling in the enforcement hook so that only the specific, expected exceptions are caught instead of a broad catch-all. Previously, overly wide try/except blocks risked silently swallowing unrelated errors, undermining the ratchet mechanism meant to prevent regressions from slipping through unnoticed. By narrowing the scope, unexpected failures now surface properly, ensuring the enforcement logic remains reliable and that genuine bugs are not masked by unrelated exception suppression.

### 2026-12-17 · dafff9d6e4b3 · #15929 · @nestorcolt

**Keep one side of each contradicting rule pair (item 12)**

This change resolves five internal rule contradictions (E46, C7, E40, E35, E50) by deleting the agentihooks-side duplicate of each conflicting rule, leaving the bundle-side wording as the single source of truth; behavior itself is untouched since enforcement code paths were already consistent, only the redundant/contradicting text, docs, skill descriptions, and tests are corrected. Two previously locked guard tests that encoded the now-removed E46 wording are rewritten and the locked test manifest regenerated, with the operator's prior ruling on E46 justifying the removal; this keeps the rulebook internally consistent and prevents future confusion or accidental enforcement drift.

### 2026-12-16 · 8d4a9fd826f5 · #15924 · @nestorcolt

**Render opt-in profile doctrine on demand and measure startup load**

This change lets profiles opt in via profile.yml to load only the identity, floors, role, path rules, index, and binding canary at startup, deferring the rest of the doctrine to be fetched on demand by ID through agentihooks or MCP tools, instead of always rendering the full doctrine set into AGENTS.md. It matters because it can shrink startup text substantially (measured at roughly 498KB for master and 602KB for engineer of deferred content) while keeping the complete source reachable, without altering any currently live profile or breaking existing no-key renders, path rules, or Codex wait instructions.

### 2026-12-16 · 850cc3d0aacf · #15926 · @nestorcolt

**Deliver inbox handoffs directly to live seats**

When a slave hands a worker's report up to its master, the item now lands directly in the master's pending inbox instead of silently closing as "handed off" with no trace there. Delivery only happens if the master seat has a live occupant; it rebinds the item to that occupant's current task, clears the old session, and keeps sender, message ID and history intact. A receipt travels with the handoff so retries can be matched safely, and authorization, source-state, and redirect checks guard against stray transfers, double sends, or duplicate closes. This fixes three real reports that vanished after handoff, since the wake process only escalates pending items.

### 2026-12-16 · 447f4f045373 · direct commit · @Nestor Colt

**Show health findings as counts and raise only a rising count**

We've simplified how health findings are reported: instead of listing every individual issue, the dashboard now shows them as simple counts, making it much easier to see the overall health status at a glance. Alerts are only triggered when a count is actively increasing, rather than firing repeatedly for existing, unchanged issues. This cuts down on noise from stale or steady-state problems and ensures you're notified specifically when something new or worsening is happening, so attention goes where it's actually needed.

### 2026-12-16 · cc57d21c303a · direct commit · @Nestor Colt

**Send the tick wakes and the standing seat crons to the slave**

This change moves scheduled tick wakeups and the recurring seat-related cron jobs so they run on the slave node instead of the master. It matters because it reduces load and risk on the master process, keeping core coordination responsibilities isolated while routine, repetitive housekeeping work happens on the slave. This improves resilience and scalability, since the master stays lighter and less prone to disruption if timing-related tasks misbehave, and makes it easier to reason about where recurring background work actually executes.

### 2026-12-16 · 62035387f60e · direct commit · @Nestor Colt

**Give the slave prompt its master's authority and send nothing up**

This change ensures that when a sub-prompt or slave process is spawned from a master prompt, it inherits the master's permission level instead of defaulting to a lower or ambiguous one, and it stops that slave prompt from sending output or signals back up to the parent unnecessarily. This matters because previously the mismatch in authority could cause permission errors or unintended blocking behavior, and needless upward communication added overhead and potential confusion; fixing this makes nested prompt execution more predictable, secure, and efficient.

### 2026-12-16 · 9e96b23858ac · direct commit · @Nestor Colt

**Launch the slave at its own effort and harness from swarm settings**

This change updates how worker (slave) processes are launched by pulling their effort level and harness configuration directly from the swarm settings, rather than relying on separate or hardcoded values. This ensures each slave starts with the correct performance tuning and execution environment matching the overall swarm configuration, reducing inconsistencies between coordinator and worker setups and making the system more reliable when scaling or reconfiguring swarm behavior across multiple files touched in this update.

### 2026-12-16 · 65aa6ca4fba3 · direct commit · @Nestor Colt

**Give the slave every check that admits the master**

This update ensures the slave environment runs the same checks as the master, so nothing passes quietly on one side while failing on the other. Previously some validations were only enforced for the master, which risked letting bad data or inconsistent states slip through on replicas. By aligning the check sets across both roles, we close that gap, reduce the chance of silent divergence between master and slave, and make the system's behavior more predictable and easier to trust when failover or comparisons between the two occur.

## v2.17.1515 · 2026-12-15

### 2026-12-15 · d2cea61834f4 · direct commit · @Nestor Colt

**List workflow run jobs 50 per page in promotion scripts**

This update adjusts the promotion scripts so they fetch workflow run jobs from GitHub using a page size of 50 instead of the previous default, ensuring all jobs are retrieved reliably even when a run has many jobs. Without this, scripts relying on paginated API calls could silently miss jobs beyond the default page limit, leading to incomplete status checks or incorrect promotion decisions. This is a small but important correctness fix for automation that depends on accurate job data.

### 2026-12-15 · fd225713a7d1 · direct commit · @Nestor Colt

**Delete the stall supersede and regression contract reads item 8 left dead**

This change removes a leftover, unused contract-read item (item 8) related to stall supersede and regression checks that was left dead in the code after earlier refactoring. It doesn't alter any active functionality, but cleans up two files by deleting eight lines of obsolete logic, reducing clutter and the risk of confusion or accidental reliance on dead code in future maintenance or debugging work.

### 2026-12-15 · 0ebf672dad7a · direct commit · @Nestor Colt

**Fix the item 8 CI red: pins of the removed gates and the moved seat parser**

This change fixes the CI failures introduced when a set of gates was removed and the seat parser code was relocated. It updates lingering references and pins pointing to the old gate definitions and the previous parser location, ensuring all modules reference the correct, current paths. Without this fix, builds fail because dependent code still expects the removed or moved components, so restoring consistency across the affected files unblocks the pipeline and keeps the project buildable for everyone.

### 2026-12-15 · 667285aa4178 · direct commit · @Nestor Colt

**Fix the item 8 CI red: tests and parity count pinned removed gates**

This change resolves the CI failures tied to item 8 by removing outdated pinned gates that were blocking test execution and causing count mismatches between expected and actual parity results. Seven files were trimmed down, stripping unnecessary pinned constraints that no longer matched current test expectations. This matters because the red CI status was blocking further merges and masking real issues; cleaning up these stale gates restores a reliable, green baseline so the team can trust test results going forward.

### 2026-12-15 · e1d852d4412e · direct commit · @Nestor Colt

**Render the operator rules page from the 15 December register**

I've updated the operator rules page to pull its content from the 15 December register instead of the previous, outdated source. This ensures the page reflects the most current and accurate set of rules available, reducing the risk of operators relying on stale information. The change simplifies the underlying code slightly as well, removing a few unnecessary lines while swapping in the correct data source, making future updates easier to manage.

### 2026-12-15 · edccf755effb · direct commit · @Nestor Colt

**Tell each enforcement once at session start and once after compaction**

This change updates how enforcement rules are communicated to the system: instead of repeating reminders constantly throughout a session, each enforcement rule is now stated once when a session begins and again after any compaction event. This keeps instructions clear and consistent without cluttering interactions with redundant repetition, reducing noise while still ensuring the rules remain fresh in context whenever the conversation history is condensed or restarted, which should make behavior more predictable and easier to reason about over long sessions.

### 2026-12-15 · ce8e67c3bdee · direct commit · @Nestor Colt

**Remove the eight log only gates**

This change removes the eight log-only gates from the codebase, stripping out roughly 3,000 lines of code that existed purely for logging purposes without affecting actual gate logic or decisions. It simplifies the project significantly, reducing maintenance overhead, cutting clutter, and making the gating logic easier to follow since these gates weren't contributing to real functional outcomes, just generating log noise that added complexity without providing meaningful operational value.

### 2026-12-15 · a1c4d86c0c02 · direct commit · @Nestor Colt

**Read the sub agent limits from the environment**

This change makes the sub agent limits configurable through environment variables instead of being hardcoded, so you can tune how many sub agents can run and how deep they can be nested without changing code. It matters because different deployments have different resource constraints and workload needs, and this gives you the flexibility to adjust those limits per environment while keeping sensible defaults for setups that don't need customization.

### 2026-12-15 · 3978e728d8d6 · direct commit · @Nestor Colt

**Stop forcing progress records from the ledger hook**

This change removes the logic that forced progress records to be created automatically from the ledger hook, letting progress tracking happen through its normal, explicit flow instead. Previously, every ledger update was pushing synthetic progress entries regardless of whether that made sense in context, which could create duplicate or misleading records. By stopping this forced behavior, the system avoids unnecessary writes, reduces risk of inconsistent progress state, and keeps the ledger hook focused solely on ledger concerns rather than reaching into unrelated tracking logic.

### 2026-12-15 · e0a6bf54a551 · direct commit · @Nestor Colt

**Tell swarm refocus and prompt reminders once and drop the tool call reminders**

This change reduces how often the swarm nags itself: refocus notices and prompt reminders now fire only once instead of repeating on every cycle, and the extra tool-call reminder messages have been removed entirely. The result is less noisy, repetitive internal chatter cluttering logs and context, while still ensuring the agent gets nudged on priorities a single time rather than being spammed. It should make agent behavior more efficient and easier to follow, since output isn't drowned out by redundant reminders, without losing the intended guidance.

### 2026-12-15 · 746d9dc4a77c · direct commit · @Nestor Colt

**Remove the twenty word reply limit for an away operator**

I removed the twenty word reply limit that applied when an operator was marked away, so automated or quick responses sent while you're unavailable are no longer artificially truncated. This matters because visitors were getting clipped, confusing replies during off-hours or busy periods, and the arbitrary cap served no real purpose other than making the chat experience feel broken; replies now go through in full regardless of operator availability status.

### 2026-12-15 · f5597a1d0194 · direct commit · @Nestor Colt

**Drop the master warrant gate and the plain words refusal on master writes**

This change removes the master warrant gate and the plain-words refusal check that previously blocked or required special justification for master-level write operations. Across 39 files, over 1,000 lines of related guard logic, checks, and supporting scaffolding were stripped out, leaving a much leaner 201-line footprint. The practical effect is that master writes now proceed without that extra authorization layer, so any downstream workflows depending on the old gate's warnings or blocks will no longer see them, which simplifies the code path but shifts responsibility for safe master writes elsewhere.

## v2.17.1514 · 2026-12-15

### 2026-12-15 · 6e793d356df5 · direct commit · @Nestor Colt

**Expire seat notes from the learned index without a keyspace scan**

This change lets expired seat notes be removed from the learned index directly, instead of relying on a full scan through the keyspace to find and clear them. It matters because keyspace scans grow more expensive as data volume increases, so avoiding that lookup keeps expiration fast and predictable regardless of how large the store gets, reducing load and improving responsiveness during routine cleanup of stale seat notes.

## v2.17.1513 · 2026-12-15

### 2026-12-15 · 9e5575501c28 · direct commit · @Nestor Colt

**Grade culture remove and expect the seat note end in two tests**

This update fixes two tests related to removing a grade culture and expecting a seat note to end correctly, ensuring the grading and seat note workflows behave as intended when cultures are removed. It matters because it closes gaps in test coverage that could let bugs slip through when handling grade culture deletions or seat note completion, giving us more confidence that these parts of the system work correctly before changes reach production.

### 2026-12-15 · f76a140b1e37 · direct commit · @Nestor Colt

**Close the reader's ttl blocks: set ttl on every line, fail closed defaults**

This change ensures every cache entry written by the reader now has an explicit time-to-live set, rather than relying on some lines defaulting to no expiration. Previously, missing or unset TTL values could cause entries to persist indefinitely, risking stale data or unbounded growth. By making the default behavior fail closed, any code path that forgets to specify a TTL will now expire safely instead of silently living forever, reducing the risk of stale data lingering in the cache.

### 2026-12-15 · 89b1144bc7f4 · direct commit · @Nestor Colt

**Parse a leading --ttl on enforcement set on every Python 3.12**

This update ensures that when enforcement is set under Python 3.12, a leading --ttl flag passed in is now correctly parsed and applied every time, rather than being ignored or inconsistently handled. Previously this could cause enforcement rules to run without the intended time-to-live constraint, leading to stale settings persisting longer than expected. The fix is small but important for keeping behavior consistent across environments and Python versions, reducing the risk of configuration drift or unexpected enforcement duration on newer runtimes.

### 2026-12-15 · 446ef22f040b · direct commit · @Nestor Colt

**Fail the time to live operator check closed**

This change updates the time-to-live check so that when an operation cannot be reliably verified, it now fails closed rather than open, meaning uncertain cases are treated as expired or invalid instead of being allowed to proceed. This matters because previously an error or ambiguous condition could let stale or expired data slip through as valid, creating a security or correctness risk. Failing closed ensures the system defaults to the safer outcome whenever the check can't be completed with confidence.

### 2026-12-15 · f6f291536c21 · direct commit · @Nestor Colt

**Record the swarm parser with culture remove and the ttl flags**

This change adds a recorded test fixture for the swarm parser covering the "culture remove" command along with its TTL-related flags, expanding coverage from a single addition to 38 lines across one file. It ensures the parser correctly recognizes and handles this specific command variant and its associated options, helping catch regressions early and giving confidence that TTL flag parsing behaves as expected when culture remove operations are issued.

### 2026-12-15 · 7581071bbea0 · direct commit · @Nestor Colt

**Take an operator only time to live on freeze and focus writes**

This change adds an operator-configurable time-to-live for freeze and focus write operations, letting you control how long these states persist before automatically expiring instead of relying on fixed or indefinite durations. This matters because it gives finer control over how long a freeze or focus action remains in effect, reducing the risk of writes being stuck in a frozen or focused state longer than intended and making behavior more predictable and tunable for different operational needs.

### 2026-12-15 · 489c695e5b14 · direct commit · @Nestor Colt

**Date only changed culture lines and take an operator only culture ttl**

This update refines how date formatting handles culture settings by only applying culture-specific changes where they actually differ, reducing unnecessary processing, and introduces an operator-specific culture time-to-live (TTL) so cached culture data for operators can expire and refresh independently. Together these changes improve accuracy of localized date output and give finer control over how long operator culture settings remain valid before being re-evaluated, which helps keep regional formatting correct without constant recalculation overhead.

### 2026-12-15 · 29f04daf7ceb · direct commit · @Nestor Colt

**Restamp a seat note's end when it is restored, promoted or demoted**

This change updates the timestamp on a seat note's end whenever that seat is restored, promoted, or demoted, ensuring the record accurately reflects when the status actually changed rather than keeping a stale timestamp. This matters because other parts of the system rely on these end timestamps to determine seat history and current standing, so leaving them unrestamped could cause incorrect ordering or reporting of seat changes over time.

### 2026-12-15 · 18d4e7b8753d · direct commit · @Nestor Colt

**Add the instruction expiry row to the tick step catalogue**

This change adds a new entry to the tick step catalogue that handles instruction expiry, ensuring that time-sensitive instructions are automatically flagged or removed once they pass their valid window. It's a small but important fix because without it, expired instructions could linger in the system and potentially be acted upon incorrectly, leading to stale or invalid operations being processed during subsequent ticks.

### 2026-12-15 · 5298384bace3 · direct commit · @Nestor Colt

**Render the operator rules page from bundle dev 467d95d3bb**

I've updated the operator rules page to render from the bundle version dev-467d95d3bb, simplifying the underlying code with 19 lines added and 39 removed. This cleanup reduces complexity and likely removes outdated or redundant logic, making the page easier to maintain and less prone to bugs, while keeping the same functionality intact for users viewing operator rules.

### 2026-12-15 · 32a19dd6958f · direct commit · @Nestor Colt

**Shrink the install main size entry to its measurement after the enforcement move**

I updated the recorded install size entry for the main bundle to match its actual measured footprint now that the enforcement check has been moved elsewhere in the process. This is just a bookkeeping correction, not a behavioral change, but it matters because stale size numbers can cause false alarms or mask real regressions in our size-tracking tooling, so keeping this figure accurate preserves the reliability of our build size monitoring.

### 2026-12-15 · 6de8081748e0 · direct commit · @Nestor Colt

**Document the seven day time to live for enforcements and culture**

I added documentation clarifying that enforcements and culture records expire after seven days, so anyone reviewing or relying on this data understands the retention window without having to dig through the code. This helps prevent confusion about why older entries disappear and sets clear expectations for downstream consumers or future maintainers working with these records.

### 2026-12-15 · a7ba05e3cad9 · direct commit · @Nestor Colt

**Add the instruction expiry tick step**

This update adds a dedicated step that checks pending instructions on each processing tick and expires any that have exceeded their allowed time window, rather than letting stale instructions linger indefinitely. It touches ten files across the instruction handling pipeline to wire in the new expiry logic, update related state tracking, and adjust tests accordingly. This matters because it keeps the system self-cleaning, preventing outdated or abandoned instructions from blocking workflows or being mistakenly acted upon later, which improves reliability and reduces the need for manual cleanup.

### 2026-12-15 · 180b60dbd39b · direct commit · @Nestor Colt

**End freezes and focus rows seven days after they are written**

This change shortens how long freezes and focus entries stay active, automatically ending them seven days after they were created instead of leaving them open indefinitely or for a longer window. It matters because it keeps the data current and prevents stale freeze or focus rows from lingering and affecting behavior elsewhere in the system, reducing the chance of outdated restrictions or priorities silently persisting and causing confusion or incorrect handling down the line.

### 2026-12-15 · 8af286e59064 · direct commit · @Nestor Colt

**End seat notes seven days after they are written, canon exempt**

This update adds an automatic seven-day expiry for seat notes, so that temporary notes attached to a seat no longer linger indefinitely once their relevance has passed; canon notes are explicitly exempted from this expiry so permanent, official annotations remain intact regardless of age. It matters because it keeps seat-related information current and reduces clutter from stale notes, while preserving the integrity of canon records that need to persist without being auto-removed by the new time-based cleanup logic.

### 2026-12-15 · d1a08ff320a5 · direct commit · @Nestor Colt

**End culture lines seven days after they are written and add culture remove**

This update automatically closes out culture lines seven days after they're created, so old entries no longer linger indefinitely and get properly finalized without manual intervention. It also introduces a new culture remove feature, letting a culture line be deleted outright when needed, such as for corrections or mistaken entries. Together these changes keep the culture tracking data clean and accurate, reduce upkeep for whoever manages the records, and give more control over fixing errors without leaving stale or incorrect lines in the system.

### 2026-12-15 · b751159d5570 · direct commit · @Nestor Colt

**End runtime conditions seven days after they are written**

This change automatically expires runtime conditions seven days after they're recorded, so stale warnings or alerts no longer linger indefinitely in the system. Previously, a condition written once would stay active forever unless something explicitly cleared it, which could leave outdated or irrelevant status information visible long after it stopped being useful. Now conditions age out on their own, keeping the displayed state accurate and reducing the need for manual cleanup or follow-up action to remove conditions that are no longer relevant.

### 2026-12-15 · a3f46317626f · direct commit · @Nestor Colt

**End enforcements seven days after they are set, the same on every hive**

I've changed enforcements so they now automatically end seven days after they're set, consistently across every hive instead of varying timeframes. This matters because it removes manual tracking and guesswork about when an enforcement should lift, reduces the risk of restrictions lingering too long or being dropped too early, and gives everyone a predictable, uniform rule to rely on regardless of which hive they're dealing with.

## v2.17.1512 · 2026-12-15

### 2026-12-15 · 1425ec0780e3 · direct commit · @Nestor Colt

**Count the freeze expiry step among the steps that declare their effects**

This change updates the step-counting logic so that the freeze expiry step is now included among the steps recognized as declaring their effects. Previously it may have been overlooked or miscounted, which could cause downstream processes relying on effect declarations to behave unpredictably or skip necessary handling for freeze expiry. By properly accounting for this step, the system ensures consistent and accurate tracking of all effect-declaring steps, improving reliability in how freeze-related logic is processed and reducing the risk of subtle bugs in workflows that depend on complete and correct step enumeration.

### 2026-12-15 · 560bb28f0f7a · direct commit · @Nestor Colt

**Make agents per swarm the only swarm wide cap**

This change removes the old global agent limits and makes "agents per swarm" the single swarm-wide cap, so you no longer have to juggle multiple overlapping limits that could conflict. All enforcement, validation, and config logic across the affected files now check against this one setting, simplifying how capacity is controlled and reducing the risk of agents being unexpectedly blocked or allowed due to mismatched limits elsewhere in the codebase.

### 2026-12-15 · bc693f228e1e · direct commit · @Nestor Colt

**End freezes and focus rows fourteen days after they are written**

This change adds automatic expiration for freezes and focus rows, so that any entry written now gets cleared out fourteen days after creation rather than staying active indefinitely. It matters because stale freezes and focus settings can silently affect behavior long after they're relevant, leading to confusing or incorrect outcomes; by enforcing a two-week lifespan, the system stays current and reduces the risk of forgotten overrides causing unexpected issues down the line.

## v2.17.1511 · 2026-12-15

### 2026-12-15 · ffe5947aef8b · direct commit · @Nestor Colt

**Send fully specified tasks straight to build and drop the claim fold hold**

This change allows tasks that already include complete build information to bypass the intermediate claim-and-fold holding step and move straight into the build process, cutting out unnecessary waiting and handoffs. Previously, even fully specified tasks were routed through a fold hold stage meant for incomplete tasks needing additional claiming logic, adding latency and extra code paths. By streamlining the flow for well-formed tasks, we reduce processing delay, simplify the codebase substantially, and lower the chance of errors from redundant state handling, while still preserving the fold hold path for tasks that genuinely need it.

## v2.17.1510 · 2026-12-15

### 2026-12-15 · 2ba8a8476f04 · direct commit · @Nestor Colt

**Remove nine workflows that did not run in December**

I removed nine workflows that didn't run at all during December, since they were clearly inactive or no longer needed. Cleaning these out reduces clutter in the repository, cuts down on maintenance overhead, and makes it easier to see which workflows are actually in use. This also lowers the risk of confusion for anyone reviewing the project's automation setup going forward.

## v2.17.1509 · 2026-12-15

### 2026-12-15 · 127ece9ffab8 · direct commit · @Nestor Colt

**Require the coverage ratchet in recorded merge groups and the lab fold**

This change makes the test coverage ratchet a mandatory check for both recorded merge groups and the lab fold, meaning builds will now fail if test coverage drops rather than just warning about it. It matters because it closes a gap where coverage regressions could slip through unnoticed during merges and lab runs, ensuring the project maintains or improves its test coverage over time instead of silently eroding it.

### 2026-12-15 · 09e5d368e68a · direct commit · @Nestor Colt

**Order tick steps by required module, not by import order**

This change fixes how tick steps are ordered during execution by sorting them according to the modules they actually depend on, rather than simply relying on the order in which those modules happen to be imported. Previously, import order could silently produce incorrect sequencing if dependencies weren't imported in the right order, leading to subtle bugs. Now ordering is explicit and tied to true module requirements, making execution more predictable and reliable regardless of how imports are arranged elsewhere in the codebase.

### 2026-12-15 · fcb4353ee4f9 · direct commit · @Nestor Colt

**Grade the coverage ratchet in the merge queue before a change merges**

This change adds a coverage ratchet check that runs in the merge queue, automatically grading each proposed change against our current test coverage baseline before it's allowed to merge. Rather than relying on manual review to catch coverage regressions, the system now blocks merges that would lower coverage below the established threshold. This matters because it prevents coverage from silently eroding over time as the codebase grows, enforcing a steady improvement or maintenance of test quality without adding extra burden on reviewers.

### 2026-12-15 · 3777cd8e429f · direct commit · @Nestor Colt

**Accept the Gate Required rendering that requires the coverage ratchet in merge groups**

This change updates the merge queue configuration so that required status checks now correctly account for the coverage ratchet gate when pull requests are batched into merge groups. Previously, the "Gate Required" check could render in a way that bypassed or misreported the coverage ratchet requirement during merge group runs, risking regressions slipping through unnoticed. With this fix, merge groups properly enforce the same coverage threshold as individual PRs, ensuring consistent quality gating and preventing coverage regressions from merging via the queue.

### 2026-12-15 · 19912f3d8a9d · direct commit · @Nestor Colt

**Announce the grader and reuse module that accept the queue ratchet rendering**

This update adds a new grader and reuse module that work together to validate and render the queue ratchet logic consistently across the project. By formally announcing these components, other parts of the codebase can now depend on a single, tested source for this behavior instead of duplicating logic, reducing the risk of inconsistencies and making future maintenance or updates to the queue ratchet rendering simpler and more reliable.

## v2.17.1508 · 2026-12-15

### 2026-12-15 · df5641d103f1 · direct commit · @Nestor Colt

**Bring the refresh-durations needs test to the new Tests job graph**

This change updates the "needs" dependency for the refresh-durations test so it now correctly references the renamed or restructured job within the new Tests job graph, rather than pointing to an outdated or missing job name. It's a small but important fix because without it, the CI pipeline would fail to properly sequence this test, potentially causing pipeline errors or the test being skipped entirely after the job graph reorganization.

### 2026-12-15 · 4f160c2724e5 · direct commit · @Nestor Colt

**Start every Tests job that reads no data from another beside the rest**

This change reorganizes the test suite so that every test job which doesn't depend on data produced by another test runs independently rather than waiting in a shared sequence. By isolating these self-contained jobs from the rest of the pipeline, tests that have no data dependencies can execute in parallel, reducing overall test run time and preventing unnecessary bottlenecks caused by unrelated jobs blocking each other. This improves CI throughput and makes failures easier to diagnose, since unrelated test jobs no longer share execution context unnecessarily.

## v2.17.1507 · 2026-12-14

### 2026-12-14 · 400c526f64fc · direct commit · @Nestor Colt

**Reuse a queue run of up to forty unit shards on the dev push**

We've updated the dev push pipeline to reuse an existing queue run instead of always starting fresh, pulling in up to forty unit test shards. This speeds up feedback on pushes by avoiding redundant test execution when a matching run already covers the same changes, while still supporting the full shard count for thorough coverage. The change touches four files, mainly configuration and pipeline logic, with no significant removals, keeping risk low while improving CI efficiency.

## v2.17.1506 · 2026-12-14

### 2026-12-14 · 3275fb6a3c02 · direct commit · @Nestor Colt

**Cover the CPU worker's poll timeout path without the timer race**

This change adds test coverage for the CPU worker's poll timeout handling, specifically targeting the scenario where a poll operation times out without waiting. Previously this path was untested because it risked timing-related flakiness tied to the actual timer firing. The fix restructures the test so the timeout logic is exercised deterministically, ensuring we catch regressions in how the worker responds to timeouts without introducing race conditions or intermittent failures in the test suite.

### 2026-12-14 · e6f61d0f0503 · direct commit · @Nestor Colt

**Parse each workflow once and stop the early collection tests looping forever**

This change fixes a bug where workflow files were being parsed multiple times unnecessarily, and more importantly, resolves an issue causing the early collection tests to loop indefinitely. Previously, some test runs could hang or stall during startup checks, wasting time and resources. Now each workflow is parsed exactly once, improving performance and reliability, and ensuring test suites complete and exit properly instead of getting stuck in an infinite loop.

## v2.17.1505 · 2026-12-14

### 2026-12-14 · a0607f78e86c · direct commit · @Nestor Colt

**Hold Gate Required pending until the Tests gate job concludes**

This change updates the Gate Required check so it stays in a pending state until the Tests gate job actually finishes running, rather than resolving prematurely while tests are still in progress. Previously it could report success or failure before the underlying test job concluded, which risked giving a false green light or blocking merges unnecessarily. Now the gate accurately reflects the true status of the Tests job, ensuring branch protection decisions are based on completed results and preventing merges from sneaking through while checks are still running.

### 2026-12-14 · 17ef20e47806 · direct commit · @Nestor Colt

**Announce the protected grader that reports Gate Required through the resolver**

This update introduces a protected grader component that reports a "Gate Required" status directly through the resolver, making it visible to anything consuming resolver output. Previously this signal wasn't surfaced in a structured way, so downstream systems couldn't easily detect when a gating condition applied. Now the resolver explicitly announces this grader, ensuring consistent, discoverable reporting of gate requirements and reducing the risk of silent gaps where required checks were skipped or overlooked.

## v2.17.1504 · 2026-12-14

### 2026-12-14 · 085d0f4cd6b4 · direct commit · @Nestor Colt

**Warn instead of failing on an explanation outside the word window**

This change updates the explanation validation logic so that when a generated explanation falls outside the expected word window, the system now logs a warning instead of throwing a hard failure. This matters because previously, borderline or slightly out-of-range explanations could halt processing entirely, even when the output was still usable or close enough for review. By downgrading this to a warning, the pipeline becomes more resilient to minor deviations while still surfacing the issue for visibility, reducing unnecessary interruptions without hiding potential quality concerns.

## v2.17.1503 · 2026-12-14

### 2026-12-14 · e383ba1c33fb · #15906 · @agenticore-app

**Preserve pending scope notifications and hold relayed scope**

This change fixes a gap where settling a held scope could silently drop its pending notification: the release is now persisted as a receipt tied to the scope update, sent through the inbox using that receipt's identity, and only cleared once delivery succeeds, so interrupted sends can retry instead of losing state. It also makes verified operator relays hold their authorization metadata until checks settle rather than appending immediately, closing a correctness gap confirmed by the linked failing-then-passing test runs and full mutation coverage with zero surviving defects.

## v2.17.1499 · 2026-12-13

### 2026-12-13 · 02945d5f5a86 · #15882 · @agenticore-app

**Add bounded repository scoped sibling queries**

This change adds the `tasks?siblings=subject` query, letting the task list endpoint return other tasks sharing a repository with a given subject, scoped and bounded so results stay predictable. Missing or closed subjects now return a clear 404 with their refusal message instead of ambiguous output, and cases where a task is identified by both a local path and its canonical repository identity are handled explicitly rather than silently guessed. This is purely the read-side query and its contract; claim folding and queue admission behavior are deliberately left untouched and will follow in a later change.

## v2.17.1498 · 2026-12-13

### 2026-12-13 · 91b51b88b27f · #15886 · @agenticore-app

**Redact the slave capacity wait line and name the unrecorded release outcome**

This change fixes two inconsistencies caught during review of a prior merge. The capacity wait message in `slave_seats._place` now redacts the launch error with strict mode, matching the already-redacted failure line, so sensitive launch error text no longer leaks into the wait report. Separately, `rollout.release` now raises a distinct `ProbeFailed(OUTCOME_UNRECORDED)` when refusing a lease still marked checking, instead of misleadingly reusing the start probe failure message, so operators get an accurate reason when a release outcome was never recorded. Lease marking behavior and existing wait/transfer flows are unchanged.

## v2.17.1496 · 2026-12-13

### 2026-12-13 · 0899b6b33904 · #15875 · @nestorcolt

**Let masters run every command and swarm control themselves**

This change removes the old restriction that blocked masters from running swarm commands, including lifting a running merge group with `--lift`, and clears the way for masters and their sub agents to queue their own pull requests instead of deferring to the operator. It reflects a direct operator order that masters should never be blocked from executing commands or forced to hand control back, while agent seats keep their existing refusals unchanged. Tests covering master clearance and queue priority were updated to match this new behavior, and a follow-up CI fix corrected five tests still expecting the old refusal logic.

## v2.17.1495 · 2026-12-13

### 2026-12-13 · 276a4068ed0b · #15873 · @nestorcolt

**Keep publishing work offers when one swarm's readiness fails**

Since 09:32 UTC, a leftover proof swarm missing its JetStream inbox stream caused every readiness poll to throw a 404 before reaching any other swarm, because the loop had no per-swarm exception boundary—so neither production swarm received a task.ready offer for the entire outage. This change wraps each swarm's readiness publish/offers call in its own try/except, logging a skip line for the failing swarm while letting later swarms still get their offers published, restoring work distribution to healthy swarms despite one broken leftover.

## v2.17.1493 · 2026-12-13

### 2026-12-13 · e9349b3544a4 · #15843 · @agenticore-app

**Refuse master notes and ledger comments that carry no warrant**

This change makes the system refuse any master or slave seat's learned note, ledger comment, or follow up that doesn't carry real evidence: a merged pull request, a release, the operator's own quoted words, or two or more dated incidents. Previously only canon notes were checked, so masters could write unwarranted workaround notes or comments unchecked; now every refusal is logged as a warrant row, visible in swarm status, and the gate can be rolled back per swarm with warrant-gate=log only or skip without a deploy, directly answering the operator's order to enforce this in code rather than prose.

### 2026-12-13 · fb0ac8034d20 · #15862 · @nestorcolt

**Copy the lease store limits before botocore builds a client**

The storage client builder was passing the shared LEASE_STORE_LIMITS dict directly into botocore's Config, and botocore mutates that dict in place to record its chosen retry mode, silently corrupting the shared global. This made tests order-dependent and meant the running scheduler could end up with retry settings it never configured. The fix deep copies the limits before handing them to Config, so botocore's internal bookkeeping no longer leaks back into our shared state. Client behavior, timeouts, and retry counts are unchanged; a regression test now guards against this recurring.

## v2.17.1492 · 2026-12-13

### 2026-12-13 · f9018852d673 · #15860 · @nestorcolt

**Fetch missing retirement candidates before checking ancestry**

This change fixes retirement passes that previously failed outright when a candidate commit was missing from the scheduler's mirror but still available upstream, causing a single ancestry check failure to block all retirement decisions for the repository. Now, before checking ancestry, the candidate commit is fetched with the existing thirty-second timeout if it's absent locally. If that fetch fails, the ancestry result is treated as unknown rather than erroring out, preserving existing safety policies so unavailable work is never mistakenly retired.

## v2.17.1490 · 2026-12-13

### 2026-12-13 · 186795f608ee · #15857 · @agenticore-app

**Bound positive lab lease scans by their wait deadline**

Positive-wait lease selection used to scan the entire pending queue before checking its deadline, so with over 100,000 queued jobs a worker's wait could blow past its timeout before anything was returned. The deadline is now checked during candidate selection itself, before each candidate read, manifest lookup and claim, and any jobs already claimed are returned immediately once time runs out. Zero-wait selection and priority ordering are unchanged. This keeps lease response time bounded regardless of queue size, fixing the slow-timeout behavior seen in production without losing already-claimed grants.

### 2026-12-13 · 619e0a34b7da · #15853 · @agenticore-app

**Apply ledger joins without a members revision guard**

This change marks join operations as unguarded in the ledger's schema, so the server no longer checks a members revision before applying a join. Previously, every join carried a guard on the entire members resource, causing unrelated concurrent writes (other members joining, leaving, or renaming) to trigger spurious 409 revision conflicts, which was crashing the fifteen-agent scripted tick pass test after exhausting retries. Since joins only touch the joining name's own row, history, and event, concurrent joins by different names commute safely and never need to conflict. Leave and rename operations remain guarded as before.

## v2.17.1489 · 2026-12-13

### 2026-12-13 · ce8024e15009 · #15852 · @agenticore-app

**Requeue an unchanged head whose merge group was removed for checks timed out**

`require_fresh` now lets an unchanged head rejoin the merge queue after GitHub removes it with reason `checks_timed_out`, provided the removal postdates the last cancelled merge-group run and every job in that run concluded cleanly except `Queue gate summary`. Previously, such heads were wrongly refused because a cancelled job with no runner (like `Promotion ready`) yielded no failure log, blocking requeue. This fixes a real case (PR 15819) where a green head was stuck after a timeout ejection, while leaving all other refusal and requeue paths, signatures and existing tests unchanged.

## v2.17.1487 · 2026-12-13

### 2026-12-12 · 4941daa11ae4 · #15819 · @agenticore-app

**Record every master operator interaction automatically**

This change makes checkpoint capture automatic instead of relying on masters to write records by hand, which had been silently skipped and left stale continuity gaps. Every typed master prompt now creates a dated checkpoint record, and when the turn stops with an accepted answer, that final answer is appended to the same record. Successor briefs and the checkpoint command now read newest records first, so masters always see the latest operator interaction and diff since the last ask, closing the defect where records lagged days behind actual conversations.

### 2026-12-12 · 66758ca78189 · #15846 · @agenticore-app

**Keep a failed hive start probe held across the release Job's retries**

When the post-sync release hook's start probe fails because a pod never truly started, replaced, or restarted, the release Lease is now marked with a distinct `start-probe` value instead of the generic failure flag. This stops a Job retry from quietly taking a fresh probe baseline, passing, and releasing ownership of a hive that never actually proved healthy. Retries and resyncs now keep the Lease held until an operator explicitly runs `clear`, while failures from a hive simply not yet serving, or a refused API read, still allow a later successful retry to release normally, matching current behavior.

### 2026-12-12 · f7f501301830 · #15831 · @agenticore-app

**Let numbered masters message their paired slaves**

This change fixes slave receiver ownership so a numbered master can message and reply to the slave it is actually paired with, instead of the system looking up a ledger task and defaulting to the front door. Other numbered masters remain blocked, and refusal messages now correctly name the real paired owner. When a paired master retires or finishes, ownership properly falls back to the front door under the existing live seat rules, preventing misrouted messages and incorrect refusal attribution.

## v2.17.1484 · 2026-12-12

### 2026-12-12 · 776279bfab6c · #15830 · @nestorcolt

**A slave successor attaches its handoff transfer so confirm handoff accepts it**

This change fixes slave seat placement so a newly spawned successor attaches the handoff transfer its predecessor left before confirming, mirroring how `expert_seat._launch` already works. Previously `slave_seats._place` built the spawn task without calling `transfers.attach`, leaving the transfer's successor empty and causing `transfers.confirm` to reject the handoff with "Only the current successor occupant can confirm this handoff." Now the transfer is scoped to the seat, carried on the spawn task, detached on a capacity refusal, and recorded with a retry on failed binding, restoring the same handoff confirmation behavior every other seat type already has.

## v2.17.1482 · 2026-12-12

### 2026-12-12 · 7485ff1f41a0 · #15358 · @agenticore-app

**Hold agent caps during successor launch**

This change extends existing agent admission protections to successor launches during handoff and quick relaunch, closing a gap where caps on lanes, workstations, and hives could be bypassed when a replacement agent started. It verifies replacement credit atomically with Redis WATCH/MULTI, retires the predecessor only after successor validation, preserves master and slave exemptions, and names refusals accurately. This matters because previously only first launches were protected, letting successors double-count against caps, steal foreign predecessor credit, or leave orphaned reservations on failed cleanup, undermining the per-swarm and per-agent limits operators rely on.

### 2026-12-12 · 6d8747ea075b · #15806 · @agenticore-app

**The swarm image installs croniter so the slave seats tick step runs again**

This change pins croniter 6.2.4 into the swarm image's requirements lock, fixing a live bug where the controller's slave seats tick step has failed on every run since release 1474 with ModuleNotFoundError, because the swarm image lacked croniter even though the scheduler's next_due function lazily imports it. The pin carries both hashes to satisfy the root Dockerfile's --require-hashes install, and a new regression test walks every scheduler module's AST to confirm all third-party imports, including lazy ones inside functions, are pinned in the lock going forward.

## v2.17.1481 · 2026-12-12

### 2026-12-12 · de4ef0ed47ff · #15799 · @agenticore-app

**Wait for the acquire hook's own image digest before keeping a hive**

The acquire hook that decides whether a worker hive is already running the target release image was reading its own pod's container digest exactly once, right after starting; the kubelet often hasn't posted that digest yet at that point, so the hook would silently refuse to keep a perfectly good hive and the sync would needlessly recreate it. This change makes `own_image` poll the hook's own pod once a second, up to 30 times, until the digest shows up, which can add up to 30 seconds to the acquire job but avoids unnecessary hive churn during restamps.

## v2.17.1480 · 2026-12-12

### 2026-12-12 · d1b4679c0340 · #15801 · @agenticore-app

**Run the Semgrep gates beside the scan and give the scan job room for slow setup**

The Semgrep workflow's scan job was being killed at its five minute limit because seven setup gate steps (sometimes over four minutes alone) ate into the time budget before the actual scan step even started, which itself needs up to four minutes. This split those seven gate steps into a new parallel "gates" job running beside scan, and raised both jobs' timeouts to nine minutes based on measured worst-case timings. This fixes repeated cancellations on pull requests, costs one extra concurrent runner slot per PR, and leaves the scan step's own four minute bound and all other workflow jobs untouched.

## v2.17.1479 · 2026-12-12

### 2026-12-12 · c64f79888f3f · #15372 · @agenticore-app

**List only a hive's own Codex agents in its live names**

This change fixes a bug where every hive listed every hub-admitted Codex agent as live, even ones bound to another host's pod, because `live_names` treated a foreign-host transport record as live. Now a managed Codex agent only counts as live on its own host, so when a Codex agent's hive pod restarts, it correctly disappears from that hive's report and the existing vanished/reap logic can retire its stale claim, seat and inbox instead of leaving them stuck for hours. This directly addresses the ci 12711 incident where an agent sat stale for 4.2 hours with undelivered nudges.

## v2.17.1477 · 2026-12-12

### 2026-12-12 · 5f1f68615cbd · #15784 · @nestorcolt

**Restore slave seat mail delivery and keep unread escalations on masters**

This change fixes master mail that gets rerouted to a slave, which was silently falling into a pool keyed by an empty swarm name because the pooling logic used the originally requested master address instead of the actual delivery address; those items never appeared in the slave's pending index and sat unclaimed. It also adds a maintenance pass to recover mail already stranded in that empty pool, and ensures unread escalations still route back to the correct master through both the direct and pooled paths, so slaves get their work and escalations aren't lost.

## v2.17.1476 · 2026-12-12

### 2026-12-12 · d043852af79b · #15370 · @agenticore-app

**Close regression tasks only with a Semgrep rule, a smoke test and a regression test mapped**

Regression tasks tagged in a phase whose title mentions regressions now only close on `swarm done` once a Semgrep rule, a smoke test, and a regression test are all mapped in the feature map and present in the tree; otherwise the refusal names what's missing. This closes the gap where such tasks could slip through closed without those protections, enforcing the operator's 6 December order in code. Unflagged tasks are unaffected and still close on mapped tests alone. Because the ledger server's task add path changed, it needs a self-restart after merge; no other infra changes.

## v2.17.1475 · 2026-12-12

### 2026-12-12 · 8f9b6a94089e · #15360 · @agenticore-app

**Lane caps set in the Swarm tab hold under auto scaling and show live**

Lane caps set manually in the Swarm tab were being silently overwritten by auto scaling because `caps_pinned` was stored but never checked, and `capacity.autoscaled` always substituted its own ceilings. This change makes autoscaling respect pinned caps via `plan_cap_floor.held`, and has `commands.live_config` publish the stored config over the tick snapshot for view and part, with `controls.js` showing the held ceiling and a value tip on read-only auto fields. Unpinned swarms still scale freely, manual editing is untouched, and a Semgrep rule plus regression tests guard against the ceiling calculation skipping the held bound again.

## v2.17.1474 · 2026-12-12

### 2026-12-12 · 3b50b02d4a01 · #15777 · @agenticore-app

**Restore report crons for existing slave seats**

This change fixes a gap where slaves placed before report scheduling existed would never get a report cron restored after a controller upgrade, because the controller skipped already-owned seats before checking for the cron. Now, on every controller pass, the existing locked scheduler helper is called for already-owned slave seats too, ensuring each paired slave and its master has exactly one report cron, deduplicated and with stable job identity. This matters because it lets operators repair missing report jobs on older slaves without re-placing them, restoring the required thirty-minute report cadence to masters without risking duplicate or misdirected jobs.

## v2.17.1473 · 2026-12-12

### 2026-12-12 · 26069033afe7 · #14394 · @nestorcolt

**Complete a hive master acknowledgement after the start watch marked it working**

When the hive master start watch independently confirms a session is live and marks it `working` before the launch acknowledgement arrives, the acknowledgement now completes and records normally instead of failing with a runtime target mismatch and leaving the master seat stuck down until a retry. The fix widens the condition under which `HiveLaunch.complete` calls `record` to also cover this already-working, still-unbound case, without touching the master step, the start watch, or the hive consumer.

## v2.17.1468 · 2026-12-12

### 2026-12-12 · f6b4c550cc27 · #15769 · @nestorcolt

**Protect slave parity fixes with Semgrep incident rules**

This change adds Semgrep rule files and matching fixtures to lock in three previously unprotected slave parity fixes: the slave prompt registry, slave worker slot exclusions and stop recognition, and the forced dependency recheck after init. Previously these fixes existed in dev with no rule guarding against regression, so the incident fixture check failed; now 370/370 outage rule tests pass across 359 rule files. This closes the gap so future changes can't silently reintroduce these bugs, with no runtime behavior, public interfaces, or resource usage affected—only CI protection is added.

## v2.17.1467 · 2026-12-12

### 2026-12-12 · 2ea4d9f4f359 · #15757 · @agenticore-app

**Restrict canon promotion to master and operator callers**

This change tightens canon promotion so only master and operator callers can succeed, removing slave from the permitted lane set where it was previously allowed by mistake. Operator clearance is still handled separately from the lane check, and the fix is scoped only to canon promotion, leaving retirement, demotion, culture, and insight promotion unaffected. Tests confirm slave is now refused while master and operator continue to be accepted, with mutation and Semgrep checks passing and no regressions found in the broader history proof.

## v2.17.1466 · 2026-12-12

### 2026-12-11 · 44a6abaa25aa · #15752 · @agenticore-app

**Init re-checks dependencies past the deps stamp so the VM hive installs the Google MCP client secret**

This change fixes a real gap where `agentihooks init` could leave newly added MCP dependencies, like the Google MCP client secret, uninstalled because a fresh deps stamp from before an upgrade suppressed both init's preflight and the bootstrap's explicit ensure. Now `deps_preflight.ensure` accepts a `force` flag that bypasses the stamp check, and `cmd_init_unified` calls it with `force=True` after `install_global`, guaranteeing dependencies are re-checked whenever init rewrites the state those checks depend on. This costs one extra full dependency pass per init run but ensures the VM hive and other automation correctly install everything the upgrade requires.

## v2.17.1465 · 2026-12-12

### 2026-12-11 · 84a62b4800cb · #15750 · @agenticore-app

**Give the slave seat its own opening prompt**

Previously, a newly spawned slave seat had no dedicated entry in the prompt builder's SEATS table, so it fell through to the generic engineer branch and opened with dev-cycle, worktree, red-test and pull-request steps that don't apply to it. This change adds a slave-specific seat builder that reads the slave's spawn record (id, title, master) and produces an opening prompt naming its master, listing the master seat crons it inherits, its report cron, and the authority that remains with its master, without a fallback master seat. All other prompts (master, dispatcher, expert, worker, carried hive) are unaffected.

### 2026-12-11 · d322ff5addc0 · #15754 · @agenticore-app

**Count the slave seat outside the hive worker cap**

This change fixes a real bug where a slave agent was wrongly counted against a hive's eng/ci worker cap, causing the hub to refuse legitimate workstation tasks even when capacity should have been free. Slave seats are now excluded from worker counting at all four relevant sites—hive spawn placement, the admission check, local slots counting, and the `hive list` display—matching how masters are already treated. This restores the intended rule that every master may run alongside a slave without consuming the operator's allotted eng/ci capacity, while leaving master exclusion, placement checks, and other unrelated logic untouched.

## v2.17.1464 · 2026-12-12

### 2026-12-11 · 43400ae85c9e · #15748 · @agenticore-app

**Route master owned scheduler crons to live slaves**

This change fixes scheduler cron delivery so that crons originally owned by a master agent that is no longer current are routed to the live slave inbox for that seat instead of piling up in the master inbox, while ordinary master messages and cron ownership identity stay untouched. It matters because master seat duties like the gdoc sweep, troubleshooting crew, workstation order and safety nudge crons were silently stuck with stale masters; now the paired live slave actually receives and can act on them, matching the operator's requirement that every master runs with a slave covering its seat crons.

## v2.17.1463 · 2026-12-12

### 2026-12-11 · 0f38e7dd47d5 · #15732 · @nestorcolt

**Use runner image uv on self hosted CI legs**

This change replaces the pinned uv setup action's self-hosted step with a direct check of the uv binary already present in the home lab runner image, instead of downloading its version manifest, which had been timing out and failing CI runs repeatedly; hosted runners are untouched and keep the existing pinned installer and checksum, so this only speeds up and stabilizes self-hosted CI legs while a mismatched or missing binary on a runner will now fail fast on version check rather than silently hang.

## v2.17.1462 · 2026-12-11

### 2026-12-11 · 15db502ba412 · #15730 · @agenticore-app

**Grade ledger load CPU per server process**

This change fixes CPU grading for the ledger load test by scoring the writer and reader processes against separate one-core budgets instead of summing them into a single verdict. Previously a reader breaching its limit (observed at 1.239 cores) could be masked by a writer well under budget, letting the run pass incorrectly. Now each process's raw CPU window is graded independently, with legacy configurations falling back to a fixed reader ceiling chosen via minimum against the head value, so real reader regressions surface as failures instead of being hidden by averaging.

## v2.17.1461 · 2026-12-11

### 2026-12-11 · 5cdbe6332a23 · #15745 · @agenticore-app

**Raise the queue shard ceiling to keep the duration plan within budget**

The merge queue's automatic shard sizing was capped at 24, which replayed workload data showed exceeded the 600 second safe budget at 606.6 seconds, causing legitimate merge groups to be refused. This change raises the ceiling to 28, the smallest value replay confirms meets the required ten percent margin (524.455 seconds), restoring queue admission without touching explicit shard counts, CPU requests, timeouts, or the strict budget refusal logic. A regression test proving the 24-shard failure was added before the fix, and stale CPU budget assertions referencing the old ceiling were updated.

## v2.17.1460 · 2026-12-11

### 2026-12-11 · 797055122c08 · #15742 · @agenticore-app

**Keep master inbox items when the slave occupant is no longer live**

This change fixes master-to-slave inbox routing so items only redirect to a slave seat when that occupant has a current swarm agent record whose state is neither finished nor ended; otherwise the master keeps the item instead of silently forwarding to an absent recipient. Previously, any occupied seat was treated as a valid target even after the agent had failed to spawn, finished, or ended, causing dropped work. The fix reads live agent state from RedisStore rather than stale execution history, closing a routing gap without touching seat ownership, launch, cleanup, or cron logic.

## v2.17.1459 · 2026-12-11

### 2026-12-11 · 942daa967d13 · #15740 · @nestorcolt

**Route slave seats through their master's hive backend**

This change adds "slave" to the hive controller's Placement lanes so a slave pinned to its master correctly routes through the HiveLaunch backend instead of falling back to local placement. Previously, backend_for returned local for slave seats, which would break master seat cron delivery since every master requires a live slave. The fix scopes the lane union to the hive controller factory only, leaving Kubernetes placement, master seat filtering, default placement, and hive exclusion policy untouched, matching confirmed CI results before and after the fix.

## v2.17.1458 · 2026-12-11

### 2026-12-11 · cf4552c91be0 · #15736 · @agenticore-app

**Slave seat spawns: its spawn task carries a title naming its master**

This change fixes the slave seat spawn path by having `slave_seats._place` include a `title` naming the slave of its master in the spawn task, so `prompt.build`'s generic lane-slave branch can render it instead of raising `KeyError('title')`. Previously every slave spawn failed on every controller pass, meaning no master ever got a slave to take over its crons despite the earlier placement fix; this closes that gap with no changes to Redis state, seats, or launch assignments.

## v2.17.1451 · 2026-12-11

### 2026-12-10 · 2240feef52d3 · #15692 · @nestorcolt

**Slave lane slice 4/7: reroute non master inbox items to the live slave**

This change makes inbox items addressed to a master seat get redirected to that master's live slave whenever the sender isn't the operator or a master/slave-lane seat itself, so routine traffic stops piling onto the master and only primary coding work reaches it directly; if no slave is running, delivery falls back to the master unchanged. The rerouting logic lives in new `slave_seats` helpers and is wired into both `InboxStore.send` and `MasterPool._try_claim`'s final delivery address, leaving existing claim/round-robin bookkeeping untouched.

## v2.17.1449 · 2026-12-10

### 2026-12-10 · d388d478103f · #15700 · @agenticore-app

**Keep the golden rules out of the compiled master persona until it has room**

This hotfix resolves a live outage where every master launch was refused because the compiled master profile exceeded its 150,000 character ceiling. The golden rules file, added in a prior pull request, moves from the master role's rules folder to a file beside the role, so it stays intact and shipped but no longer compiles into the persona, shrinking it by 6,061 characters. A new test bounds the package master texts to a fixed share of the ceiling, guarding against recurrence until room is restored.

## v2.17.1447 · 2026-12-10

### 2026-12-10 · 9583a3ea1d2b · #15689 · @agenticore-app

**The six role texts that name the confirmation command call inherited decisions claims; no text waits**

This change finishes the earlier handoff-verification rule by adding the same claim sentence to all six remaining role texts that mention the confirmation command—the ci, engineer, planner, reviewer and expert loop skills plus the expert role rule—so that every successor reading them is told that a decision in a handoff is a claim to verify, not an order to follow. It also removes the live check's waiting list, since no text is now exempt, and fixes a leftover docstring nit from the prior pull request. No runners, services, or resource requests change.

## v2.17.1446 · 2026-12-10

### 2026-12-10 · f4fa9594ce34 · #15684 · @nestorcolt

**Slave lane slice 3/7: master permission and quota parity for the slave lane**

This change widens four existing master-only checks—session authority, quota policy, ledger task-blocking, and enhancement apply/refused decisions—so a `slave@...` seat is now treated exactly like its paired `master@...` seat. It exempts slave sessions from the worker-stop quota line, keeps them off the pool-token route, and grants them the same ledger task-block and enhancement-decision authority as master. No new symbols or branches were added, only existing checks extended, and no current tests assert slave should be excluded, so this is a safe, test-covered step toward giving every master's slave clone matching permissions and quota, per the slave-lane rollout plan.

## v2.17.1444 · 2026-12-10

### 2026-12-10 · 970c47ca771d · #15656 · @agenticore-app

**Golden rules of seat knowledge in the master profile; inherited handoff decisions are claims**

This change adds the OpenRig study's golden rules of seat knowledge, word for word, into the master role profile, and rewrites the transfer priming so a handoff decision is a claim to verify against live evidence, never an order to obey. It matters because two inherited handoff decisions were followed blindly on 10 December and each cost hours; the fix closes that gap for the master seat now, with the remaining six packaged texts tracked on a shrinking list until a follow-up pull request covers them.

## v2.17.1441 · 2026-12-10

### 2026-12-10 · fd648bc1f3ec · #15671 · @nestorcolt

**Drop the live host sample from the quota recheck authority**

This change fixes intermittent `RevisionConflict` failures seen in dev promotion and hive worker crashloops by having `quota_path.snapshot_authority` drop the live host sample (`details["host"]` and `details["autoscale"]["host"]`) entirely from its comparison, rather than only stripping their `reason` field. Those host dicts are resampled from `/proc/loadavg` and `/proc/meminfo` on every `gather()` call and can jitter between the two gathers inside a single `refresh()`, falsely signalling changed inputs. The actual applied decision still uses the fresh host sample, and real autoscale ceiling changes remain caught via the unchanged numeric comparison, so detection of genuine staleness is unaffected.

## v2.17.1439 · 2026-12-10

### 2026-12-10 · 4da15077473b · #15662 · @nestorcolt

**Keep the agent variables empty, not unset, for hive worker installs**

This change fixes a regression in hive worker installs where `deploy/worker/start.sh` unset AGENTIHOOKS_SWARM and AGENTIHOOKS_PROFILE with `-u` before calling into `scripts.install`. Because `hooks.config` reloads any missing variable from `hive-container.env`, the unset values came right back, re-triggering the guard that refuses profile installs from agent sessions and crashlooping the pod. Setting both variables to empty strings instead of unsetting them keeps them present but falsy, so the env-file reload is skipped and the guard passes, closing the gap left by PR #15659's incomplete fix.

### 2026-12-10 · 00d82cdbcde6 · #15653 · @agenticore-app

**Fix lab memory admission review findings**

This change resolves the four review findings from #15625: a worker given a zero memory budget now logs "ci-lab worker: memory budget is zero" and leases nothing instead of hanging silently, the image smoke test starts the worker with an explicit `--memory 8g` cap, retries append to `lease_history` via the `RETRY` Lua script so a finished attempt's lease times are no longer clobbered by the next claim, and every lab unit report now carries `peak_memory_bytes`, exposed as `ci_lab_unit_peak_memory_bytes` per kind so per-kind memory charges can be set from real measurements rather than slot-only admission.

## v2.17.1438 · 2026-12-10

### 2026-12-10 · 3318327e845e · #15659 · @nestorcolt

**Scrub the agent environment before the hive linked profile install**

This fix moves the `install_env` definition earlier in `deploy/worker/start.sh` so the `scripts.hive.linked_profiles` step runs through it, just like every other global install call already does. Previously that step ran before `install_env` existed, letting the subprocess it spawns inherit `AGENTIHOOKS_PROFILE` from the pod's environment and trip the installer's refusal guard, crashlooping hive three's worker. Hive one hasn't restarted yet but would hit the same failure. No other behavior changes: profile selection still reads the unscrubbed environment, and pods without linked profiles configured take the same no-op path.

### 2026-12-10 · e0a5e2350478 · #15649 · @agenticore-app

**Catch mock patch replacements in the shared Thread guard**

This change extends the shared Thread guard so that mock.patch-style replacements, whether via decorator, context manager, string target, or object target, are caught by the same baseline review as direct setattr-based constructor or method swaps. Previously these fixture calls slipped past the Semgrep rule entirely, letting risky thread replacements through untracked. Now all supported mock APIs funnel into the existing incident rule, exact call identities and hashes are preserved for current passing cases, and new regression and mutation tests confirm full coverage with no survivors.

## v2.17.1436 · 2026-12-09

### 2026-12-09 · dc8b10034a74 · #15573 · @agenticore-app

**Pin hive master settings keys in grant regression tests**

This change updates the existing master permission and worker refusal regression tests to explicitly pin three focus push settings keys—focus-push-off, focus-push-pending, and focus-push-pending-off—that were already being granted to authorized masters by a previously merged prerequisite but were missing from the test's lock list. No production code, worker grants, or runtime behavior changes; this purely tightens test coverage so that future regressions in these grant keys would be caught, closing a gap identified through source tracing of focus_push.store_settings.

## v2.17.1435 · 2026-12-09

### 2026-12-09 · cdb9cf999bc4 · #15589 · @agenticore-app

**Batch handoff observation seat reads per pass**

This change fixes historical transfer observation so it no longer rereads the same seat's registry data one at a time for every eligible transfer; instead it collects each distinct eligible seat and reads them all in a single fresh batch, binding only the exact current occupant and generation. On the measured synthetic workload this cut 1222 sequential seat reads down to one batch of 62 commands, with no change to obsolete transfers or seat occupy/confirm behavior, which matters because the per-transfer synchronous reads were pushing the observer past its tick budget as traffic grew.

### 2026-12-09 · 01508a5cfd50 · #15570 · @agenticore-app

**Name failed queue units before skipped shard checkers**

This change fixes the merge queue's diagnostic logic so a skipped bare shard-check job is retained in inventory instead of being rejected outright, and reorders verification to report failed original units before checking required results. Previously, GitHub's bare skipped shard-checker caused an "Unexpected shard checker" error that masked the real failing unit, so timeout investigations couldn't identify which shard leg actually failed. Now failed merge groups correctly name the true failing unit, letting troubleshooting target the right shard instead of being blocked by a crash, while existing rejection of malformed, duplicate, or mismatched checkers remains intact.

### 2026-12-09 · 2c839b70cc8c · #15197 · @agenticore-app

**Prepare protected current lab verdict acceptance**

This change updates the required status-gate comparison so it strips only the exact, reviewed current-lab-verdict prefix before comparing fresh aggregation results against accepted forms, fixing stale captured outputs being treated as valid after checks have changed. The production workflow itself is untouched; this only prepares exact matching logic for the frozen candidate blob announced separately, ahead of the actual workflow cutover. It was validated against 243–244 passing cases, confirmed to correctly fail on the old fixture, and reviewed with zero outstanding findings, so it's a safe, isolated correctness fix rather than a behavioral change to production gating yet.

### 2026-12-09 · 66046aef3a70 · #15447 · @agenticore-app

**Detach tick master launch from the placement worker**

This change stops the tick placement worker from blocking on a slow master login by moving the master launch into a detached child process, reserving and dispatching it rather than waiting inline, so the worker stays free for the next placement step while a later pass checks startup and launch completion. The detached child still runs the original launch under its launch lock and controller lease, preserving existing startup, retry, and fencing behavior, with a bounded Redis record tracking each in-flight launch so delayed children and forced outages are handled correctly.

## v2.17.1434 · 2026-12-09

### 2026-12-09 · f84fde7e24ce · #15580 · @agenticore-app

**Record passive master login slot provenance**

This change adds a nonsecret sidecar file that passively records provenance for passive master login slots: when native login completes, when publication or restore occurs, and a new `claude-login --provenance SLOT` command to read that safe metadata without touching credentials or making auth calls. Slot removal still enforces the owner epoch barrier so a delayed publication cannot resurrect removed history. This matters because it finally lets expiry causes be proven from records rather than guessed, closing the gap left by the earlier login expiry cause task, while leaving the existing grant record contract and publication boolean untouched.

## v2.17.1433 · 2026-12-09

### 2026-12-09 · 7523d70f9b6d · #15590 · @nestorcolt

**Bound rank CPU payload to consumed ledger inputs**

Rank jobs were overflowing the CPU worker's fixed 64 MiB payload limit once completed task history grew large, causing dispatch failures. This change projects the parent's full Gathered data down to only the ranking inputs actually consumed before sending it to the worker, while the parent application still retains the complete Gathered records for building results. The projection preserves ordering, missing keys, and current plan results, and the fix is covered by new fixtures, mutation testing, and corrected test doubles to ensure claimability, readiness, and rank ordering remain intact.

## v2.17.1425 · 2026-12-08

### 2026-12-07 · 1f1fa40b6a0b · #15463 · @agenticore-app

**Hive daemon keeps heartbeating when the OpenBao catalog read fails**

This change fixes a bug where the hive daemon would stop heartbeating and consuming orders whenever the OpenBao shared settings catalog read failed, whether from an outage, a 403, or a missing catalog, since neither the write-failures step nor the daemon run loop caught those exception types. Now `publish_config` catches `OpenBaoError` and `HiveError`, logs the failure once, and leaves the snapshot unpublished so the next refresh beat retries, keeping the daemon alive and the hive's heartbeat and order consumption running through catalog outages instead of dying silently.

## v2.17.1424 · 2026-12-08

### 2026-12-07 · aba157c8b0e2 · #15457 · @agenticore-app

**Replay the trimmed ledger corpus in the corpus replay fixtures**

The ledger corpus replay fixtures now point at the trimmed() corpus instead of the full recorded one, keeping all 43 ops but cutting tasks, followups, stamps and events down to the named essentials plus KEPT markers. This shrinks the replayed state from 8.6 MB and lowers per-op fingerprint and snapshot costs, fixing the queue shard timing regression where a worker died mid-run and pushed the Python 3.12 shard past the 12 minute CI limit. No production code changed; a new bound test guards against the trimmed corpus silently growing back toward the full dataset's size.

### 2026-12-07 · 7e41fa0e83cd · #15479 · @agenticore-app

**Env key name parsing never emits a line of a multi line secret value**

`dotenv_keys` previously scanned env files line by line, so a base64 line inside a quoted multi line secret (like a PEM key) could be misread as a key name and leaked. It now parses key statements across the whole file, correctly consuming single and double quoted values with continuation lines and escaped quotes, matching python-dotenv's own reading. This stops secrets such as `GITHUB_APP_PRIVATE_KEY` from being exposed in hive config snapshots and hive compare transcripts, with no change to callers' interfaces.

## v2.17.1420 · 2026-12-07

### 2026-12-07 · f005f07bac79 · #15402 · @agenticore-app

**Hive compare covers herdr, gws, OpenBao, conditions and crons**

This change extends the hive configuration snapshot to publish five additional sections—herdr, gws, OpenBao, conditions, and crons—reporting only names and states, never secret values, and lets `agentihooks hive compare` grade them with a new `--sections` filter. It matters because the hive parity effort needs `hive compare` to confirm every hive matches the workstation across these areas, which the snapshot previously omitted entirely; probes run safely under a shared 10 second deadline in daemon threads so a stalled check cannot block the beat, and older peers degrade gracefully by showing missing sections rather than erroring.

### 2026-12-07 · 6425002f9274 · #15439 · @agenticore-app

**Provision durable hive seat inboxes on the privileged hub**

This change fixes seat inbox delivery by having the privileged hub create the durable NATS consumer before publishing, since hive receivers only bind with restricted credentials and previously failed with a 404 consumer-not-found error. It preserves existing member grants, direct sends, and durable identities, and tracks a consumer creation epoch so unconfirmed messages correctly follow recreation while confirmed messages still deduplicate. This restores reliable wake delivery across hives without relying on the slower Redis fallback path.

## v2.17.1419 · 2026-12-07

### 2026-12-07 · b742ee6c18e2 · #15440 · @agenticore-app

**Head focus reminders and send them only to masters and unclaimed agents**

The hourly focus reminder now adds a fixed heading explaining what the task-id list means and reminding seats with a claimed task to keep working it, and it is sent only to live masters and to live agents with no claimed task; terminal agents and already-claimed workers get nothing, so an idle engineer no longer receives an unexplained, inapplicable list. Cadence, deadlines, refusal handling, and resumed pushes are unchanged, with resumption still re-checking claims via push so newly claimed agents are skipped. New tests and a Semgrep rule lock in the heading and recipient rules.

## v2.17.1418 · 2026-12-07

### 2026-12-07 · 8068111c4dc8 · #15435 · @agenticore-app

**An unsupported spawn on a hive holds its task instead of being offered again**

When a hive spawn fails because no harness matches, such as a handoff effort outside the swarm range, the spoke now raises SpawnUnavailable with the failure detail instead of a bare RuntimeError. This lets the hub's existing refusal-hold logic record the reason and stop reassigning that task to the same hive, fixing a real incident where four tasks were claimed and released roughly every thirty seconds across both cluster hives. Other hives still receive the task, and named-harness or ambiguous failures keep reporting launch failures as before.

## v2.17.1416 · 2026-12-06

### 2026-12-06 · 96cea229cd6d · #15363 · @agenticore-app

**Master fallback records a watch error on a malformed hive report**

When a hive's report is malformed JSON, not an object, or lists non-string names, master_fallback now stamps master_critical.beat with the error on every watched swarm and prints one line each, then stops before making any start decision. This closes a gap where the error used to escape unseen, leaving status showing only a stale watch five minutes late. It also prevents the fallback from quietly trusting local names and forcing a master up with replace over a live master elsewhere on the hive, since one bad report now makes the whole live name set untrusted for that pass.

## v2.17.1415 · 2026-12-06

### 2026-12-06 · e73a3f2d06c3 · #15380 · @agenticore-app

**Take the token fallback when the front door's master login is only drained or held**

When an unforced front door launch's only stored master claude ai logins are refused because they're drained or held by another live master, the route now falls back to a token-based login instead of exiting with code 3. This closes a gap where a successor launch would die outright on `ALL_HELD` refusals, even though a usable token fallback existed. Refusals still tied to the worker quota reservation ("reserved at") keep failing as before, and the change only widens an existing exception branch, reusing the already-present token fallback call, so no new launch paths or account selection logic are introduced.

## v2.17.1414 · 2026-12-06

### 2026-12-06 · abb61016303c · #15378 · @agenticore-app

**Hive config snapshot reports required environment keys; hive compare --required**

Each hive's configuration snapshot now includes a `required` section listing the OpenBao address and token keys, plus the hive join keys for member hives, each marked only as `set` or `missing`, never exposing actual values. The new `agentihooks hive compare --required` command prints this status per live hive and exits 1 if any required key is missing anywhere, giving operators a quick way to confirm every hive has the environment and OpenBao access it needs, per the 6 December directive. Plain `hive compare` output is unchanged.

## v2.17.1413 · 2026-12-06

### 2026-12-06 · 7954084b1589 · #15387 · @agenticore-app

**Let the front door token rule accept extra fallback conditions**

This change broadens the semgrep exception for the front-door-no-token rule so that the fallback clause `if forced or (front and ...)` still passes even when extra conditions are added alongside the expired-login check. No Python code changes; it only loosens the pattern match by one shape, keeping existing fixtures and exception counts intact. This unblocks PR #15380, whose drained-or-held master login fallback was being wrongly flagged by the stricter merge-base rule, and must land first since masters are currently failing live on that refusal.

## v2.17.1411 · 2026-12-06

### 2026-12-06 · 88d5b8894791 · #15336 · @agenticore-app

**Count hive masters as live in workstation fallback**

This change fixes a gap in the ordinary workstation fallback check where pass_once was not reading hive Reports, causing it to treat live hive masters as absent and trigger unnecessary replacement when the workstation scales to zero. It now attaches Reports from the connected store, matching the same liveness contract already used by the routed hive_controller, so masters confirmed live via hive reports are correctly counted as live. Local discovery, critical thresholds, and existing fallback timing are unchanged; malformed report handling is tracked as a follow-up with planned regression coverage.

## v2.17.1410 · 2026-12-06

### 2026-12-06 · 6a534dd4200b · #15321 · @agenticore-app

**Tick step samples weekly quota use per account**

This adds a new tick step, quota pace sample, that runs every ten minutes to record each Claude and Codex subscription account's remaining weekly quota, reset time, and session count into a capped per-account history list in Redis, skipping api accounts and avoiding duplicate writes for the same reading while clearing the list when a weekly reset has passed. It only reads the existing quota decision and writes new history keys, leaving current behavior untouched, and gives the upcoming pace-based scaling logic the burn-rate-over-time data it needs, which previously only existed as a single current snapshot.

### 2026-12-06 · e14d1fbb8dd7 · #15352 · @agenticore-app

**Compare warm and full corpus replay writes by serializer counts and bytes**

This change fixes a flaky corpus replay test that compared one CPU time sample between warm and full ledger rebuilds with no margin, which went red under normal timing variance and starved coverage merge and shard-check jobs. It replaces that timing-based comparison with two deterministic tests asserting warm writes serialize fewer values and fewer bytes than full rebuilds, scoped to the storage write thread, removing the rerun marker and 600 second timeout. Test count, production code, and feature behaviour remain unchanged; only the flaky assertion is replaced with a stable, equivalent signal.

## v2.17.1408 · 2026-12-06

### 2026-12-06 · 8c44ab7cbf27 · #15334 · @agenticore-app

**Pace account seats from weekly quota burn and reset time**

This change adds the calculation that paces account seats by estimating weekly quota burn from session samples and spreading the remaining balance across the time left until weekly reset, capped at the existing band limit. It's pure math with no runtime callers yet, so nothing currently wired up changes behavior, but it supplies the budget logic the upcoming scaling work depends on. Test coverage and dead-code gating were tightened to ensure both calculation seams are exercised and exported correctly.

### 2026-12-06 · cff6f4d4f6be · #15296 · @agenticore-app

**A reply wait on an ask relayed to another hive holds until the receiver replies**

This fix stops reply waits from ending early when an ask is relayed to a seat on another hive. Because the inbox relay leaves a cancelled copy with reason relay.RELAYED behind on the sender's member, and locate() picked whichever world sorted first, a wait could read that stale cancelled copy and resolve as cancelled while the real receiver still held the item. The resolution and wait-ends readers now use a new receiving() lookup that walks every world and skips relay copies, so the wait holds until the actual receiver replies. Genuine refusals (FOREIGN_SENDER) still end the wait as before.

## v2.17.1405 · 2026-12-06

### 2026-12-06 · 4d0e600b0075 · #15288 · @agenticore-app

**List a swarm's seats from a set written on occupy, not a keyspace scan**

This change replaces the address check's costly Redis keyspace scan with a lookup against a per-swarm set of taken seats, populated whenever `SeatRegistry.occupy` runs. Previously, resolving an unknown address scanned the entire shared Redis instance (around 1.67 million keys), taking several minutes and causing replies to ledger or doctor timer notices to hang in that scan. Now the check reads a small, bounded set instead, closing those replies correctly and cutting the address check from minutes to a near-instant lookup, with export/restore and existing valid-address behaviour unchanged.

## v2.17.1402 · 2026-12-06

### 2026-12-05 · e72ac416e7d7 · #15093 · @agenticore-app

**Restore and reconcile drill in the chaos harness**

This adds a second "restore" job to the Chaos workflow that pauses the fleet, captures a JetStream backup of the chaos bus, restores it, and confirms the reconciler's next scheduled pass settles all claims with zero lost or duplicated work. It builds on the already-merged JetStream backup fix and chaos harness stand-ins, runs isolated on a standard GitHub runner with no cluster or secrets, and fulfills the resilience phase's disaster recovery requirement by proving the backup path works end to end on a live, loaded bus, with restore duration, capture age, and reconcile latency recorded for verification.

## v2.17.1400 · 2026-12-05

### 2026-12-05 · 4c3698a6546a · #15050 · @nestorcolt

**Answer master ledger messages in place first**

This change rewires how the master agent responds to incoming ledger messages: instead of routing a ledger chat or comment through a swarm "say" step and replying only after that result returns, the master now answers in place on the original message first, while pane-origin messages continue to get a pane-only reply. The updated prompt text, routing logic, and regression tests all reflect this stricter message-origin behavior, closing out issue #15049 and removing a source of delayed or misrouted replies in ledger conversations.

### 2026-12-05 · 22bcbaed61ef · #14963 · @agenticore-app

**Cache source import parses for strict type selection**

This change adds a shared, per-user cache of parsed import data used during strict type selection, so repeated runs across checkouts reuse unchanged source parses instead of reparsing everything. Entries are keyed by source path, content digest, grader bytes, and Python version, with a single cache file validated via a TypeGuard rather than casts, avoiding unbounded per-checkout cache files. Measured runs show selection dropping from roughly 16 seconds cold to under a second warm on a 4547-source tree while selecting the same files, with test isolation fixed so test runs no longer read or corrupt a real user cache.

## v2.17.1397 · 2026-12-05

### 2026-12-05 · 5707dd6d73a7 · #15070 · @agenticore-app

**JetStream part for the swarm backup: capture, restore into an empty server, verify**

This change adds `scripts.swarm_v2.backup_jetstream`, completing the swarm backup by covering streams and KV buckets alongside the existing non-JetStream backup. Capture reads every owned stream and bucket with read-only APIs, writing chunked messages and a manifest to the shared archive. Restore refuses to overwrite an existing server unless forced, recreates streams at the configured replica count, republishes messages with gap-filling fillers to preserve sequences and KV revisions, and restores consumers and configs. Verify and drill compare the restored server against the manifest, reporting verified, partial, or failed, giving operators confidence that JetStream state can be reliably backed up and recovered.

## v2.17.1396 · 2026-12-05

### 2026-12-05 · d257a7ce1b83 · #15075 · @agenticore-app

**Store a focus on a plan task on the work it plans**

When a planner focuses a plan lane task, the focus now attaches to the actual work it plans, its phase or the task it enhances, rather than to the plan task itself. Previously, because planner-added tasks live under the phase and not the plan task, a plan task focus stopped covering them once that plan task finished, leaving real work unexpectedly unfocused and reporting "a focus elsewhere holds it." The planners' first rule and swarm documentation are updated to match, and two follow-on performance regressions in ledger clearing introduced along the way have been fixed and pinned with tests.

## v2.17.1395 · 2026-12-05

### 2026-12-05 · cb0cc21cc88c · #14976 · @nestorcolt

**Pre push gate checks feature map markers on changed test files**

The pre push gate now adds a fast "feature markers" stage that checks only the test files changed since the merge base, using the same per file verdicts the full validator produces, instead of waiting for CI to run the 24 second full scan. It catches cheap errors like a marker naming a constant locally, before pushing, matching the earlier CI failure that cancelled a whole pull request run. It only activates where both feature-map.json and scripts/feature_map.py exist, leaves the full validator as CI's authority, and introduces no new dependencies while handling deleted and renamed test files correctly.

## v2.17.1394 · 2026-12-05

### 2026-12-05 · c55322978124 · #14189 · @agenticore-app

**Run the ledger probe alone before the tick pass graph**

The ledger probe now runs by itself, right after the ledger health check and watchdog, before the tick pass graph starts any step, so its read and write timings reflect only its own cost instead of being inflated by CPU contention from other steps sharing the single-core interpreter. Live data showed probe writes taking 0.5-1.8s of real work but wall times of 2-8s purely from scheduling contention, which made the probe an unreliable signal; isolating it restores accurate ledger latency monitoring. The watchdog and probe are skipped when ledger health already halted the pass, matching the graph's existing shutdown behavior.

## v2.17.1392 · 2026-12-05

### 2026-12-05 · ac7e5adc9434 · #14977 · @agenticore-app

**Read mutation dependency maps in one coverage query**

This change rewrites how mutation statistics read the coverage dependency map, replacing repeated per-file queries and redundant path resolution with a single relation query per bucket plus one normalization per distinct path. The output map is byte identical to the previous reader, verified against identity fixtures, but CPU cost drops sharply: line reads fall about 90% and branch reads about 55% in paired measurements. This cuts CI compute cost without altering behavior, ordering, or downstream caching that depends on this map, while leaving coverage schema assumptions and read-only connection handling unchanged.

### 2026-12-05 · 20d8018e530c · #15069 · @nestorcolt

**Bring the chaos harness stand-ins up to the event offer seat hold**

This change fixes the local chaos harness (`tests/chaos`), which had silently stopped working after the event offer seat hold landed in #13694: spokes were built without an `accounts` reader, so every offer read the runner's real (empty) quota and got held, and offers lacked the `quota` descriptor `readiness.offer` now always sends, so nothing ever launched. The harness now gives spokes a free Claude seat reader and includes an empty quota descriptor on chaos offers, restoring the drill's ability to exercise hive kill, NATS restart, and hub kill scenarios. No product code changed; only test harness files were touched.

### 2026-12-05 · 65623700765b · #15112 · @agenticore-app

**Swarm chart: optional priority class for each control pod**

This change adds an optional `priorityClassName` value for each control component of the swarm Helm chart—ledger, controller, hub, api, redis, githubWebhook, and hive.join—mirroring the existing hive worker knob. When set, the value applies only to that component's pod spec; when unset, the chart renders identically to before, verified byte-for-byte across all values files. This lets antoncore rank swarm control pods above CI runners on home lab compute via Kubernetes priority and preemption, without affecting the hive, NATS, or test pods, and without any risk to existing unconfigured deployments.

### 2026-12-05 · e1eb070cac5f · #15043 · @nestorcolt

**Report inline mutation stats phases as the longest parallel part**

This fix corrects how the CI timing report computes `internal_collection_seconds` for inline mutation stats jobs that run multiple stats parts in parallel within one collection step. Previously each phase's time was summed across all parallel parts, letting the reported total exceed the actual wall-clock duration of the step (for example, 351 s reported against a 145 s step). Now, for inline jobs with more than one part, each phase reports the longest single part's time instead, giving a realistic figure; matrix jobs and single-part inline jobs keep the original summing behavior.

## v2.17.1391 · 2026-12-05

### 2026-12-05 · 7135cf5ef445 · #14933 · @agenticore-app

**Use shallow checkouts for focused test proofs**

Focused test checkouts now default to a single commit instead of full history, cutting checkout time from 16–23 seconds to 6 seconds in measured runs, while still fetching full branch history automatically when a selected test file calls git history commands like show, log, or blame, or when `full_history=true` is passed. Coverage carry and operations receipts keep full history as before, and coverage replay now explicitly fetches its pinned baseline before reading it, since a shallow full checkout can still miss commits outside live branches and tags. This speeds up routine focused test runs without breaking history-dependent proofs.

### 2026-12-05 · 888b526ac728 · #14948 · @agenticore-app

**Pre push gate runs the changelog fragment heading and name check**

This change folds the changelog-fragment heading and filename checks into the pre-push gate, so a mis-named fragment or one missing its level-three heading is caught before a push rather than after opening a pull request. Swarm publish now passes the destination branch and enables the missing-fragment rule, stacked branches are graded only on their own fragment while treating open dependencies' fragments as already part of the base, and pushes against a merge base older than the changelog.d folder skip the check with a clear notice instead of failing. The reference documentation is updated to list all six pipeline stages.

## v2.17.1390 · 2026-12-05

### 2026-12-05 · 2baf47444ef6 · #15034 · @agenticore-app

**Assert seven port deadlines on an injected clock and flag real clock port bounds**

This change converts seven swarm port tests that previously bound deadlines against the real wall clock—making them flaky under load, with one failing by 0.05 seconds on a busy runner—so they now build deadlines on the injected frozen_deadlines clock and assert exact expected seconds. It also extends the CI wall-clock checker to flag any real-clock deadline remaining-time bound outside pool lanes, unless it explicitly uses an injected clock, preventing future flaky tests of this kind from merging unnoticed.

## v2.17.1388 · 2026-12-05

### 2026-12-04 · 9b3d8d8e2dbe · #15020 · @nestorcolt

**Apply merge groups admission to every enqueue path**

This change moves merge-group admission into a single shared guard that every enqueue path now passes through, instead of each caller mutating queue state directly. Previously, some callers bypassed the ready-pass hold, letting parallel groups split runners and stall the head group; now all paths, including adapter and hive callers, go through the same check-and-wait-or-queue logic, with a dedicated exception preserving priority restoration behavior. This closes a direct-mutation gap that risked false capacity, lost transport semantics, or discarded recovery entries, while leaving ruleset build counts, target ordering, and running-group preservation untouched.

## v2.17.1386 · 2026-12-04

### 2026-12-04 · f5ea44a7307f · #14984 · @nestorcolt

**Announce the protected grader bytes that admit the mutation baseline cancel job**

This change pre-registers the exact bytes of the upcoming `scripts/gate_protected.py` (from #14982) in `tests/registry/FROZEN_GATES.json`, storing the candidate blob under `tests/registry/FROZEN_CANDIDATES/` via `python -m scripts.ci_frozen announce`. It does not alter any current grading behavior; it simply lets the Gate Protected check accept that file's future content, which requires exactly `mutation-plan`, or `mutation-plan` plus `mutation-stats`. This clears the way for #14982 to land afterward without being blocked by the frozen-gate protection.

## v2.17.1385 · 2026-12-04

### 2026-12-04 · 45028a9b1dac · #14105 · @agenticore-app

**Master loop tick step delivers the master seat's computed loop duties**

This change adds the master loop tick step, which every twenty minutes sends the master seat a single inbox digest covering ready focus records, urgent tasks, focused pull request blockers, green unqueued focused or urgent pull requests, and pull request tasks whose owner is gone. It also extends the tick inbox port with an optional item_id so a retried send after an accepted write does not duplicate the item. This gives the master seat a reliable, de-duplicated summary of what needs attention without manual polling, closing out issue #14102.

## v2.17.1384 · 2026-12-04

### 2026-12-04 · ea90c7ba45d1 · #14979 · @agenticore-app

**Integrate queue admission normalization after helper proof**

This change wires the already-reviewed queue runner admission helper into the public normalization path, so workflows are only accepted once they match the exact proven ordering form, rejecting anything lacking the reviewed queue contexts. It preserves all eight original normalization definitions, the helper's 219 mutant definitions, and every existing assertion, with mutation testing and independent review confirming no regressions. This matters because it closes the gap between the audited helper and live traffic, ensuring the merge queue only admits verified workflow shapes before descendant groups can request queue runners, setting up the subsequent runtime scheduling change safely.

## v2.17.1381 · 2026-12-04

### 2026-12-04 · 7220883587d9 · #14989 · @agenticore-app

**Share active Redis readiness outcomes with overlapping requests**

This change fixes readiness checks so that when multiple requests overlap during an active Redis ping, they now wait for and share that ping's result instead of one caller receiving a premature 503 refusal. Each request still respects its own four second deadline, and a new check starts fresh only after the prior worker finishes. This matters because it prevents false unavailable responses during normal concurrent load, making controller and API readiness accurately reflect actual Redis health. The fix is fully covered by regression and mutation tests, with no changes to Redis sockets, retries, pool behavior, or deployment timing.

## v2.17.1380 · 2026-12-04

### 2026-12-04 · 02aa2c0791b5 · #14978 · @agenticore-app

**Stage exact queue admission helper with direct graph proof**

This change stages the exact queue runner admission helper, unchanged from the reviewed source, along with direct graph tests covering ordering and missing-consumer cases, keeping it isolated from the public normalizer and scheduling workflow which will build on it in later stages. It matters because separating the helper's correctness proof from public integration avoids pricing unrelated callers against every equivalent survivor, keeps mutation testing scoped and auditable, and ensures the upcoming normalization hook can safely depend on this verified, byte-identical helper without risking regressions in existing public behavior.

## v2.17.1379 · 2026-12-04

### 2026-12-04 · 2fb9b8bfefcc · #14945 · @agenticore-app

**Run spawn room tick assertions on the injected lane clock**

This change fixes flaky spawn room tests that previously relied on real pool worker startup time, which could eat into short lane budgets on busy CI runners and cause intermittent failures. By driving tick assertions off injected lane and context clocks instead, tests now get deterministic, intended reserve outcomes regardless of runner speed. A new checker fixture also verifies deadline remaining bounds whether collected directly or through helper callbacks, guarding future queue tests. Production timing and spawn reservation logic are untouched; only test infrastructure changes.

## v2.17.1378 · 2026-12-04

### 2026-12-04 · 798b64343206 · #14983 · @nestorcolt

**Remove per-account session cap instructions**

This change strips the per-account session cap bands (6/4/3/2) and the "free quota seats" wording from CLAUDE.md and four related skills, so agents and masters no longer reason about a fixed cap per account. It's text-only, matching the operator's 3 December order that accounts should take sessions until quota is exhausted rather than stopping at a cap; the actual enforcement change lands separately in PR 14986. Until that lands, agents reading this text may expect more sessions per account than the router currently allows.

## v2.17.1375 · 2026-12-03

### 2026-12-03 · ec2d69f893b2 · #14896 · @agenticore-app

**Assert exact Sonar processor option tokens**

This change tightens the Sonar JVM quota test so it checks exact tokens instead of loose substring matches: pull requests must show exactly `-XX:ActiveProcessorCount=7` and nothing else, while push and workflow_dispatch events must have no ActiveProcessorCount token at all, with heap and garbage collector options asserted exactly on every event. Previously the test could pass with wider or extra values since it only checked for partial matches, masking real regressions. No workflow behavior or feature mapping changes; this only hardens the existing regression proof, confirmed by two fault-injection runs that now correctly fail.

### 2026-12-03 · b43ae7dc784a · #14869 · @nestorcolt

**Focused tests proof runs its cases in parallel legs inside one Proofs run**

The tests proof now splits requested paths into up to six parallel legs within one Proofs run instead of forcing all cases through a single job with one 15 minute timeout. A new tests-plan job balances paths across legs by recorded durations, tests-leg jobs run each leg's focused steps, and a job named tests merges every leg's case record into the verdict that staged compatibility reads. This fixes runs timing out purely because of runner speed on large case sets, while keeping the single-job contract name, artifact naming, and the 15 minute per-job timeout intact for compatibility.

## v2.17.1374 · 2026-12-03

### 2026-12-03 · 0773c32e4211 · #14689 · @nestorcolt

**Prepare reused coverage in parallel and report dev Sonar completely**

This change moves coverage preparation so it runs alongside the unit test jobs instead of being carried serially after the final unit job, removing roughly 63 seconds of wasted wait time per run. It waits for every coverage producer and downloads the completed preparation before merging coverage, and the stage report now waits for the actual development analysis to finish before reporting timings, closing a race that previously produced misleading stage times. This keeps required gates, merges, and quality checks intact while making CI faster and the reported timings honest, addressing the three Sonar findings raised on the original merge.

## v2.17.1372 · 2026-12-03

### 2026-12-03 · 283a739df40f · #14789 · @nestorcolt

**Capture hub preemption decision inputs in hand off logs**

This change makes the hub's hand-off log capture the actual inputs behind each preemption decision: run now records each lane's held count and effective cap instead of discarding them, and step freezes the selected holder's focus and both ranks before sending, so the hub can append this as canonical JSON to its decision log without altering existing message, selection, or ranking behavior. This matters because it lets the live preemption proof verify decisions against real recorded state rather than inferred values, closing a gap where partial or zero lane occupancy and selected focus data were previously lost before logging.

### 2026-12-03 · 6cc949fcd5d2 · #14846 · @nestorcolt

**Protected grader accepts a quick lab authority job for the unit shards**

This change teaches the protected grader to accept exactly one new quick job, `lab-authority`, a trimmed cut of `lab-verdict` ending right after its authority read, letting `unit` and `unit-selected` consume their lab clause and exemption counts from it instead of waiting on the full lab verdict job. This lets shard timing start unit shards ~145 seconds sooner, while every other form or read of the job stays refused, preserving the grader's strict equality checks against the reviewed `lab-verdict` text and keeping `Gate — Required` unchanged.

### 2026-12-03 · 2bbed21165c0 · #14873 · @agenticore-app

**Stabilize the site edge spawn reserve test under load**

This change fixes a flaky test for the spawn room site edge reserve logic that previously failed under load due to a race between worker startup and a real timed collect lane. Instead of starting a real 0.4 second lane before the worker begins, the test now holds the lane clock until collect actually starts, then advances it past the reserve cutoff, ensuring the cut condition is reliably exercised regardless of startup delays. Existing assertions and production timing remain unchanged, and two independent loaded runs now pass consistently, confirming the regression is resolved without affecting real behavior.

## v2.17.1365 · 2026-12-03

### 2026-12-03 · c16fa6642dae · #14836 · @nestorcolt

**Swarm quota grid switches at 1024 and ellipsizes clipped cells with hover text**

The Swarm tab's quota table now switches to its fixed-width column grid at 1024px instead of 768px, matching the agents table and design record, so it stays correctly laid out at laptop widths. Headers and cells that can't fit their text now truncate with an ellipsis and reveal the full text on hover via the existing tooltip mechanism, instead of painting over neighboring cells. No column is hidden and no sideways scrolling is introduced; between 768px and 1023px the table reverts to auto layout, matching existing agents table behavior there.

### 2026-12-03 · cf06f9a1033b · #14799 · @nestorcolt

**Remove the CI lab daily compute budget and class shedding**

This change removes the daily compute budget and class-shedding logic from the CI lab scheduler, which previously blocked promotion and backfill jobs even when slots were free, as seen live at 4.44 percent daily allowance remaining. Scheduling now relies solely on available slots, priority, and solo ordering, with exactly-once runtime accounting preserved. It deletes related budget fields, schema configuration, and metrics, while retaining all priority, slot, capability, retry, and supersession behavior. This must deploy before the dependent chart and metric cleanup to avoid breaking consumers of the retired budget metrics.

## v2.17.1364 · 2026-12-03

### 2026-12-03 · a6de7227f7df · #14844 · @nestorcolt

**Prioritize hive outages above every other swarm task in master doctrine**

This change adds a new "Hives" section to the master role profile (profiles/package/roles/master/CLAUDE.md), codifying that a hive outage takes top priority over every other swarm task or operator order until all hives serve agents again. It documents the master's direct fix path through a scouter's proof, code changes, and ArgoCD sync, explicitly never filed as an operator decision, plus a post merge/release hive health check. This matters because it locks in the operator's 3 December order as persistent doctrine across every swarm session, ensuring masters consistently treat hive outages as the highest priority without relying on memory or repeated instruction.

## v2.17.1363 · 2026-12-03

### 2026-12-03 · f4c71ad26ef1 · #14835 · @agenticore-app

**Cover mixed marks on the open read tail page**

This change adds a test-only regression that checks the open read tail page when frozen, focused, and held tasks appear together on the same partial final page, verifying each task's marks by id rather than relying on a single uniform state. It closes a gap where existing tests only exercised a frozen-true, held-false case, missing mixed-state bugs like the one caught here where task t-00011 incorrectly returned held false. No production code, routes, or contracts change; only test coverage and its feature registration under ledger-page-bounded-section-loads are added, reducing the risk of false positives in future ledger pagination work.

## v2.17.1362 · 2026-12-03

### 2026-12-03 · b7e4c9aa689a · #14715 · @nestorcolt

**Admit the exact Sonar preparation gate form**

This change adds a narrow, explicit exception to the protected gate so it recognizes the complete, reviewed sonar-prepare form as valid, rather than rejecting it outright. It does not loosen existing protections: other gate inventories, watcher rules, and historical rendering counts remain exactly as strict as before, and anything with unknown jobs, missing dependencies, or altered success checks is still blocked. This is a required prerequisite for PR #14689's

## v2.17.1361 · 2026-12-03

### 2026-12-03 · 54a7eabcf72d · #14831 · @nestorcolt

**Make the Swarm history guard fail when the index loader returns**

This change fixes a regression test for the Swarm page history guard so it actually catches the bug it was meant to catch. Previously the test's fixture omitted a history collection that production includes, and the test called loadSwarm itself, masking the real page load path, so a reverted loader would still pass silently. Now the fixture mirrors production-shaped history rows, and the test waits on the page's own load and read-state signals instead of invoking the loader directly, ensuring the guard fails if the old index-following loader regression reappears.

## v2.17.1360 · 2026-12-03

### 2026-12-03 · 0fcf3685a82b · #14829 · @nestorcolt

**Remove the dead master reservation line from the balance table**

This change removes the unreachable `reserved` field from `RowMarks` and the dead `if master and marks.reserved:` branch in `render_table`, since pull request #14801 already stopped any code from setting that field, leaving a branch that could never execute. The dead line was tripping the dev push coverage ratchet on every push, blocking clean CI runs. Deleting it restores a passing coverage report without altering any visible balance table output, since the branch never ran in the first place.

### 2026-12-03 · d222cd7fbf5d · #14822 · @nestorcolt

**Cover the open read partial last page and unmarked rows outside the window**

This change adds test-only regression coverage for the ledger's open read pagination, with no production code changes. It verifies that a request for offset 80, limit 60 on one hundred open tasks correctly returns the final twenty rows with proper marks, total, and next_offset values, and confirms that rows outside the requested window remain unmarked. These tests close a gap where partial last pages and out-of-window rows weren't explicitly validated, catching regressions like truncated tail marks, whole-list decoration, or in-place mutation of shared rows, all of which were confirmed to fail against the new tests during review.

### 2026-12-02 · fa7ed840ddf2 · #14819 · @nestorcolt

**Guard the Swarm page against unused history requests**

This change adds a regression test confirming the Swarm page's settled load still makes zero history requests, closing a gap left when #14600 removed the unused history fetch but didn't add coverage for it. The test awaits all queued swarm part reads before asserting, ensuring agents remain visible and readable while verifying no stray history call sneaks back in. It touches only tests, carries no risk to page loaders or APIs, and protects the performance improvement already shipped to dev from silently regressing.

### 2026-12-02 · 3ef4ce920045 · #14712 · @nestorcolt

**Skip Swarm tab list rebuilds when render inputs are unchanged**

This change makes the Swarm tab smarter about when it redraws: it now compares each panel's displayed inputs and only rebuilds the ones that actually changed, instead of replacing every header, counter, and table on each status tick. That stops controls, local edits, pagination, and in-progress interactions from being disturbed by unrelated background refreshes, while still updating panels whose data, age, or recovery state genuinely changed. The result is a denser, more stable Swarm tab with less wasted browser work, validated by full Playwright and visual regression runs, with no changes to panel order, API contracts, or read intervals.

### 2026-12-02 · 33d1c0b33d90 · #14801 · @nestorcolt

**Drop the master-worker quota reservation ceiling**

This change removes the master account's 70/60/50 percent worker quota reservation ceiling and its Redis closure latch, so workers now route using only the ordinary worker band and week floor instead of being blocked early by a master's reserved thresholds. Masters keep their own handoff floor and primary login reserve untouched, and existing closure keys expire naturally without migration. The practical effect is workers and masters can now share an account up to normal worker limits, fixing eighteen selector cases that previously failed under the old reservation logic, per your 2 December directive to drop this ceiling.

### 2026-12-02 · 0c139574228d · #14805 · @nestorcolt

**Cancel pull request test runs after cheap check failures**

When a pull request's lint or lint-actions job hits a cheap check failure, the workflow now posts an error annotation naming the failing check and then cancels the Tests run on that pull request, stopping the remaining selected jobs instead of letting them run to completion. This frees up runner time that was previously wasted—one failed run burned 3546 selected runner seconds before this change. Cancellation only fires when the exact preceding step failed, so unrelated setup issues or genuine test failures still report normally and selection, dependencies, and required checks remain untouched.

## v2.17.1358 · 2026-12-02

### 2026-12-02 · c9520c9f7722 · #14807 · @nestorcolt

**Retire the obsolete fleet worker reservation incident rule**

This change removes the fleet-accounts-without-master-reservation incident rule and its fixture, replacing them with a changelog entry noting the policy's retirement. It exists because the protected scan loads incident rules from both the merge base and the head branch, so simply deleting the rule in the actual behavior-removal pull request wouldn't stop it from being flagged. This retirement must land in dev first so the upcoming worker reservation removal change can pass checks cleanly; no runtime routing, quotas, or handoff logic are affected.

## v2.17.1357 · 2026-12-02

### 2026-12-02 · f0dff99c7138 · #14774 · @agenticore-app

**Stabilize two tab orders read counts at initialization**

This change fixes a flaky test setup where a tab's initial subscription opened with a null revision before a valid one, causing an extra orders read and inflating the expected count to seven across two tabs. By publishing the existing fixture revision before subscriptions start, the race is removed and the original six-read bound is preserved. A new sentinel phase with a controlled idle check adds a separate, stricter eight-read assertion after four settled reads per tab, giving stronger protection against regressions without altering production behavior.

### 2026-12-02 · bdf7e5de6fb9 · #14802 · @nestorcolt

**Retire obsolete lab daily budget incident rules**

This change removes the two obsolete incident rules enforcing daily budget charging and class shedding, along with their fixtures, clearing the way for the upcoming scheduler PR (#14799) to drop the actual budget logic. Since the protected grader checks base rules, the scheduler change couldn't land until these rules were retired here first. No scheduler behavior changes in this PR; all five existing lease tests and current scheduler functionality remain intact, with chart cleanup to follow afterward.

### 2026-12-02 · 376ec3586a9b · #14758 · @nestorcolt

**Reduce retained coverage filtering for small reuse sets**

When carrying coverage forward from earlier test runs for a small set of reused tests, the tool previously copied the entire source coverage database and deleted unrelated rows, which was slow and wasteful for sparse reuse. This change instead writes a compact database containing only the retained tests plus all import coverage, preserving existing artifact selection and coverage remapping. Measurements show consistent speedups in both the carrier step and paired preparation, with identical final report bytes, lines, and arcs, while keeping protections against missing source data intact.

## v2.17.1356 · 2026-12-02

### 2026-12-02 · 1c68a7f227ea · #14797 · @nestorcolt

**Require section headings on new and changed changelog fragments**

This change updates the changelog fragment checker so that any new or modified Markdown fragment under changelog.d must begin with a recognized level-three heading (Added, Changed, Deprecated, Removed, Fixed, or Security); the checker now reports the offending filename and heading issue instead of silently stripping blank lines and skipping changed historical files. It closes a gap where leading blank lines were tolerated and edited legacy fragments went unchecked, turning recurring manual review findings into a deterministic, automated lint failure while leaving branch naming checks, release note parsing, and existing frozen fragments untouched.

## v2.17.1355 · 2026-12-02

### 2026-12-02 · 22cd71351139 · #14800 · @nestorcolt

**Hold automatic Stop publication while the swarm is paused**

This change makes the automatic Stop publication check the swarm's current pause state before pushing, so that when an operator has ordinarily paused the swarm, Stop work is held rather than published and consuming runners; clean work can wait live on the inbox and publishes once the swarm resumes. It preserves existing panic, dirty-refusal, timeout, and ownership behavior, adds explicit handling for missing config as an error rather than a silent fallback, and was validated through extensive pause, config-error, and regression test runs before merge.

### 2026-12-02 · 654d286fff5f · #14781 · @nestorcolt

**Tell every agent to run seat brief first and where the docs are**

This change edits the always-loaded toolbelt rule so every agent is told upfront to run agentihooks seat brief first, to use read-docs for command, gate and setting meanings, and to run agentihooks init after profile, rule or settings changes. It compacts existing prose to stay within the two-thousand-character budget and adds a changelog fragment. It matters because agents previously lacked a direct pointer in their standing rule to the seat brief gate and published documentation, risking inconsistent startup behavior; this keeps guidance centralized in one rule rather than adding more rule files.

### 2026-12-02 · 6f5a8da7db26 · #14767 · @nestorcolt

**Size pull request Sonar JVM processors to the CPU limit**

Pull request Sonar scans now pass the runner's actual CPU quota to the JVM via -XX:ActiveProcessorCount, instead of letting the JVM detect sixteen processors on a two-CPU runner. This fixes mismatched JVM scheduling that slowed Python sensing, cutting mean scan time from 70.2 to 58.2 seconds across five paired benchmarks with identical gates and findings. Push and dispatch scans are unaffected, and a regression test guards the shared scanner step used by promotion.

## v2.17.1353 · 2026-12-02

### 2026-12-02 · aa9518d6e561 · #14766 · @agenticore-app

**Match queue report grades to the selected event and attempt**

The queue acceptance report previously compared each head's selected Actions run and attempt against commit-wide latest checks, letting a newer promotion grade mask real disagreements. This change pins Actions to the exact selected run and attempt, then reads all lab attempts for that head and picks the newest queue class grade, so comparisons are correctly scoped. It also fixes a job pagination bug (now ten-item pages for Actions jobs, matching the shard verifier, with the original thousand-job cap) that caused HTTP 502s. Existing regression coverage, including mismatches, missing verdicts, and cancellations, is preserved, and lab authority itself is unchanged.

## v2.17.1351 · 2026-12-02

### 2026-12-02 · 89a9a3712bd8 · #14728 · @nestorcolt

**Announce strictly typed Sonar preparation candidate**

This change registers a new frozen candidate for the Sonar preparation module, loosening the `steps` parameter's annotation from `list[dict[str, Any]]` to `object` so the strict type checker reports zero errors instead of two, while leaving both runtime isinstance checks and the active source untouched. It only updates the frozen registry and candidate pointer, a prerequisite step before the actual source file is admitted in a later pull request, enabling the upcoming Sonar speed fix to proceed on a verified, strictly typed base.

## v2.17.1347 · 2026-12-01

### 2026-12-01 · 76ec126acb6a · #14606 · @nestorcolt

**Read the lab unit check run as the tests gate verdict in the shadow report**

This change fixes the shadow acceptance report so it correctly finds the lab's verdict for the `tests` gate. Previously the report only looked for a check run named `lab-shadow/tests`, which the lab never posts since it grades unit tests under the job name `unit`, posting as `lab-shadow/unit` or `lab/unit`. As a result, every completed lab unit verdict showed up as `missing`. Now `lab()` also accepts the unit-named check runs for the `tests` gate, so finished verdicts are read correctly, while all other gates keep their existing names and behavior unchanged.

## v2.17.1346 · 2026-12-01

### 2026-12-01 · 9346932f46ed · #14554 · @agenticore-app

**Keep a passed plan's size when a new scope authorization lands**

This change fixes a bug where approving a new scope authorization wiped out already-sized plan pieces, forcing a fully finished twelve-piece plan to be re-sized and re-blocked at the 0.70 confidence limit. Scope reuse and sizing are now separate checks: unchanged pieces from a previously passing plan keep their size, only new or changed pieces get sized, and repository questions reference absolute piece numbers. Authorization changes still fully recheck intent and coverage, and oversized or failing work is still rejected, so correctness is preserved while avoiding redundant, costly re-sizing of already-approved work.

## v2.17.1344 · 2026-12-01

### 2026-12-01 · c26cfe7ce854 · #14573 · @agenticore-app

**Name frozen candidate inputs gate files and refresh clearances**

This change renames the `workflow` parameter, help text, and CLI positionals for the frozen candidate announce and land commands to `gate_file`, better reflecting that they accept registered gate files rather than generic workflows. It also pins the exact unannounced-candidate refusal message in a test, which now kills a surviving diagnostic mutant without needing a new clearance file, and removes the now-stale exact clearance left over from an earlier rewrite. Argument order is unchanged, so positional callers keep working, and a scan found no scripts or docs relying on the old `workflow=` keyword, so this should be safe to merge.

## v2.17.1343 · 2026-12-01

### 2026-12-01 · f5f639829703 · #14586 · @nestorcolt

**Select protected gate tests for stored frozen candidates**

This change fixes a gap where a pull request that only modified a stored frozen gate candidate could bypass protected registry tests, since the selector only checked changed paths and blob filenames while the candidate loader reads a directory via constants. The mapping now adds FROZEN_GATES.json and gate_protected.FROZEN as needles, so candidate edits reliably select the registry reader tests. This closes a real gap demonstrated by a prior PR that passed selected tests but failed a same-head focused proof, ensuring broken candidates are caught before the merge queue.

### 2026-12-01 · 72753e8c4f04 · #14428 · @agenticore-app

**Admit the reviewed merge group verdict contracts**

This change extends the protected grader to recognize merge group events alongside pull requests, accepting the reviewed verdict rendering, its exact summary prefix, and a lab-aware early queue watcher, while strictly validating job fields, base/head, dependency installation, and policy membership to reject any weakened or inconsistent forms. It installs only the exact approved grader and reuse source bytes, refreshes golden fixtures, and adds regression and oracle tests. Actions queue grading and current pull request behavior are preserved unchanged, laying groundwork for a later separate change that will consume these verdicts at runtime.

## v2.17.1342 · 2026-12-01

### 2026-12-01 · 803b53365ac7 · #14594 · @agenticore-app

**Fit queue shard plans to requested CPU and reject unsafe deadlines**

This change fixes the queue shard planner to budget test time against the real CPU allotment of about 1.85 cores rather than the previously assumed 2.37, which had caused repeated shard timeouts in CI. It now targets a 540 second runtime, allows up to twenty four shards, and outright rejects any plan predicting 600 seconds or more instead of silently accepting it. Worker counts are rounded up from that request within quota and affinity limits, and coverage reporting uses the real queue total. The result is accurate, safer shard sizing and fewer flaky timeout failures.

## v2.17.1338 · 2026-11-30

### 2026-11-30 · 1d1d15977434 · #14469 · @agenticore-app

**Accept guarded review scope out operations in the API schema**

This change updates the API schema to allow the `if_state` and `if_match` guard fields on set operations for the review pass scope-out action, which were previously being rejected before reaching domain validation. Since the schema was blocking the request outright with a "does not match its schema" error, guarded scope out operations could never succeed. Existing ownership and state checks in the domain layer remain unchanged, so claimed or already-done tasks are still correctly refused; this just lets the valid, already-correct payload reach that logic.

## v2.17.1336 · 2026-11-30

### 2026-11-30 · c0c58ff498fa · #14468 · @agenticore-app

**Prepush size step skips a merge base holding the allowlist but no size grader**

The prepush size step previously crashed with an unhandled CalledProcessError if the merge base held the size allowlist but lacked `scripts/size_limits.py`, since it only checked for the allowlist before running `git show` on the grader. Now `_size_step` verifies both the allowlist and the grader exist at the merge base before proceeding, skipping the step and printing the first missing path otherwise. This keeps the prepush gate running all other steps instead of aborting on a traceback when a base can't be graded for size.

## v2.17.1334 · 2026-11-30

### 2026-11-30 · 6a9e650f6c01 · #14435 · @agenticore-app

**Build gate names the activated worktree repository for a Serena edit without Redis**

On hosts running without Redis, the build gate now correctly names the repository for a Serena edit by tracking each agent's activated worktree in a small per-session file under the agentihooks home, falling back to the parent's activation and then the call directory, with writes done atomically and old files pruned after seven days. Previously the gate fell back to the session folder's repository, so cross-repository agents were wrongly refused edits their plan allowed; this fix matches the Redis-based behavior so cross-repository tasks work consistently regardless of Redis availability.

### 2026-11-30 · 037f604f3ad3 · #14462 · @nestorcolt

**Clarify content refusal continuation in the instruction reference**

This change updates the instruction reference documentation to correctly describe how embedding failures are handled: an explicit content refusal is now clarified as reporting a failure for that specific line while allowing later lines, including backfill, to continue registering, whereas any other embedding failure still halts subsequent requests. The update fixes a documentation mismatch with the existing implementation and adds the required changelog entry, with no runtime code, behavior, or dependency changes involved.

### 2026-11-30 · 8ef00610fa3d · #14452 · @agenticore-app

**Count Codex sub agent continuations against the task budget**

This change adds the two Codex tool names actually observed in live rollouts and hook metadata, collaboration.send_message and collaboration.followup_task, to the existing continuation tool map so they normalize to SendMessage and get charged against the sub agent continuation budget. Previously, unknown Codex spellings passed through the normalizer unmapped and bypassed the counter, letting Codex continuations run free while Claude's were metered. No budget policy, caps, storage, or non-Codex behavior changes; this simply closes the gap so every harness counts launches and continuations consistently under the same budget.

## v2.17.1333 · 2026-11-30

### 2026-11-30 · 752cb42ff47b · #14445 · @agenticore-app

**Keep grading a merge group head whose group merged**

This fixes a bug where the CI lab scheduler was retiring every merge group head as soon as GitHub's merge queue deleted its `gh-readonly-queue` ref, which happens right after the group's run finishes, before the lab could post results, leaving shadow checks queued forever. The retire step now checks a new `Expander.dev_reaches` port: if the dev branch has absorbed the head (meaning the group actually merged), its grade is kept; only heads dev never reached (ejected groups) are retired as before. This restores correct grading for merged merge groups.

## v2.17.1330 · 2026-11-30

### 2026-11-30 · a1b71f4dace9 · #14424 · @agenticore-app

**Reindex refreshes the vector of a pending registration checkpoint**

Reindex now rewrites a pending registration checkpoint in place when its text still matches, storing the freshly embedded vector instead of leaving the stale one behind. Previously it only deleted a checkpoint when text changed, so a pending checkpoint for unchanged text kept its old vector, which later got resumed and stored by register, mismatching the new embedding dimension and breaking every later cosine search in that namespace. Completed checkpoints are untouched since their vector is never read.

### 2026-11-30 · 43ad8eacb70b · #14412 · @agenticore-app

**Record Codex review reader launches on the ledger task**

This change fixes a gap where a Codex engineer's review reader launches never registered on the ledger task, forcing the master to log them manually. The Codex normalizer now maps the sub-agent launch tool `collaborationspawn_agent` to `Agent`, and converts the `task_name` argument's underscores to hyphens for the derived reader name while preserving the original. With this mapping, Codex launches now reach the sub-agent gate, budget tracking, and reader recording just like Claude launches, so readers like `spec-reader` and `standards-reader` are correctly recorded on `review_readers` without manual intervention. Claude and Copilot payloads remain unaffected.

## v2.17.1329 · 2026-11-30

### 2026-11-30 · f36af80e935f · #14414 · @agenticore-app

**Keep instruction command failures free of private details**

This change closes a gap where culture replacement, swarm reindex, culture add, and learned note registration could leak raw exception or gateway configuration details into command output. All these paths now route through the shared safe outcome helper and instruction formatter, so failures report sanitized, allowlisted stages instead of private internals, while preserving existing successful indexing, saved culture text, active learned notes, and diagnostic ordering. This closes issue #14413 and reduces the risk of sensitive data exposure in operator-facing command reports.

## v2.17.1328 · 2026-11-30

### 2026-11-30 · 4aec21c028c2 · #14404 · @agenticore-app

**Bind one NATS pull subscription per durable event log consumer**

This change fixes a NATS inbox leak by making `NatsEventLog.consumer` cache and reuse one pull subscription per durable and subject instead of rebinding on every call, since each bind previously created an unreleased inbox. Live monitoring showed three new subscriptions per review pass with no cleanup, accumulating roughly ninety idle subscriptions an hour on the controller's leader connection. The fix mirrors existing memory-backend behavior, is safe because nats-py replays subscriptions on reconnect and no code deletes these durables, and is covered by new tests confirming subscription counts stay flat across repeated review passes.

### 2026-11-30 · 39f26783df34 · #14426 · @agenticore-app

**Document automatic review cleanup (Refs #14423)**

This change expands the documentation explaining how terminal pull events and newer release versions automatically scope out open, unclaimed reviews, previously covered only in a brief paragraph. It adds configuration and inspection examples, clarifies the bounded reconciliation behavior and the fifty candidate limit, describes recovery after refused writes, and links the new section into the Reference navigation alongside manual completion and shared bus setup. No runtime behavior changes; this purely helps readers understand why a review is automatically cleaned up versus left open for manual handling.

### 2026-11-30 · ff94294b142b · #14391 · @agenticore-app

**Accept seat brief pages that quote failed commands**

This change fixes a bug where an agent's first successful read of its seat brief could be wrongly rejected if the brief text happened to quote an earlier failed command. The parser now determines success or failure from actual transport metadata and headers instead of scanning the delivered brief text for status-looking strings, so quoted command output is correctly treated as content rather than real failure signals. This matters because agents handing off work with failure context in their brief were getting incorrectly blocked from starting, even though the underlying read itself succeeded.

### 2026-11-30 · 096e205993e3 · #14311 · @agenticore-app

**Operator focus and orders hold until his own words clear them**

This change closes a gap where crew actions could silently clear, displace, or reauthor focus and freeze rows that the operator had explicitly ordered, by requiring his own verified words, tied to the specific order record and message span, before such rows can be touched. It fixes restore, reposition, launch, and freeze paths to hold these rows until his words clear them, refuses lock claims lacking those words, prevents one message's words from clearing an unrelated row, and removes now-dead code and stale clearances, restoring correct obligations text and keeping the focus read within its prompt budget.

### 2026-11-30 · d59bf5f5ba72 · #14400 · @nestorcolt

**Drop a kept focus push at a zero setting and after a push period**

This fixes the focus id push step so it no longer resumes a stale pending push with outdated task ids. Previously, turning `focus_push_minutes` off and back on, or letting a tick skip a full push period, could leave an old pending record that got resumed later with its original (now outdated) ids. Now a zero setting or a record one push period old or older drops the kept push and falls through to the normal cadence path, so the next push always reflects the current focused tasks. Only the step body changes; no interfaces, budgets, or scenarios are affected.

## v2.17.1327 · 2026-11-30

### 2026-11-30 · 94e7bcc4dca2 · #14393 · @agenticore-app

**Keep instruction bulk indexing running after content refusals**

This change fixes bulk instruction embedding so a single line's content refusal no longer halts the whole batch: the embedding provider now preserves HTTP status details, the gateway wrapper distinguishes a genuine HTTP 400 structured content refusal from other errors, and only that specific case is treated as a per-line failure while configuration errors or outages still stop upstream calls and get reported as retryable. This keeps reindexing, backfill, and session-memory indexing resilient to refusals from individual lines without masking real outages or auth problems.

## v2.17.1326 · 2026-11-30

### 2026-11-30 · 460c8713ebae · #14381 · @nestorcolt

**Announce the protected grader and reuse candidates that admit merge group lab grading**

This registry-only change announces two frozen-file candidates, the protected grader and the reuse module, needed for merge group lab grading, by recording their exact byte identities in FROZEN_GATES.json and storing the candidate files under tests/registry/FROZEN_CANDIDATES. It adds tests confirming the frozen check accepts exactly these bytes, with no runtime behavior change; the actual file updates land byte-for-byte in a follow-up support pull request. This is the first prerequisite step toward the queue lab cutover plan, letting the grader recognize and accept the widened lab verdict handling for merge groups once the real files are applied.

### 2026-11-30 · 0b06e73f7947 · #14367 · @agenticore-app

**Task revision package evidence names the merge commit that holds its recorded input**

This change fixes the SV2-LDG-03 task revision package, which had pointed its "tested_commit" at a commit that never actually contained the recorded input hash (a pre-squash commit absent from dev history). The evidence files now correctly name the #14304 squash merge commit on dev that does hold that input, and a new test verifies at the recorded commit, via git, that each input's hash matches what the manifest claims, so future fixture changes without an updated commit reference will fail loudly instead of silently misrepresenting what was tested.

### 2026-11-30 · 6d024a81a047 · #14250 · @agenticore-app

**Close obsolete review tasks on pull and release events**

This change closes out stale, unclaimed review tasks once their underlying pull request merges or closes, or once a newer release supersedes older ones for a repository, preventing abandoned reviews from quietly consuming capacity. It adds bounded backfill using hub state and known releases, and retries release cleanup without re-emitting events when a release is refused. Dispatch, review findings, caps and forge API calls are untouched, and existing creation and replay tests continue to guard against terminal events leaking into task creation or breaking deduplication.

### 2026-11-30 · fe616165e31e · #14388 · @nestorcolt

**Instruction register answers empty on nested rerank replies and reports every skipped registration**

The instruction register reranker now returns an empty result instead of raising when a gateway reply nests too deeply to decode, matching how the judge already handles the same failure, so `instructions search` and registration no longer fail on this condition. Separately, when a note or culture line is skipped due to missing or invalid gateway settings, the register now reports every earlier entry still lacking a vector alongside the new one, instead of only the incoming entry, giving operators a complete picture of unindexed content in one pass.

### 2026-11-30 · 0198c8757f34 · #14374 · @agenticore-app

**The hub records which check held each hive agent exit, durably**

When the hub lifecycle holds a non-deliberate hive agent exit because an outage, resume, or order check is in progress, it now writes a durable record to swarm Redis naming the agent, the check, and when the hold began and ended, so this evidence survives pod restarts and report rewrites. `agentihooks swarm status` reads and prints these records. This matters because a fourteen-minute hold was previously untraceable once logs rotated; now the hub can explain exactly which check delayed an exit and for how long, without changing any hold, resume, retire, or reclaim decisions.

## v2.17.1325 · 2026-11-30

### 2026-11-30 · 7d394ca860ee · #14384 · @agenticore-app

**Synchronize the quick pane foreground test with terminal input**

This change fixes a flaky quick pane terminal test by forcing the parent to wait for the child's SIGTTIN input stop before transferring terminal ownership, then reading the child's input before sampling foreground status. Previously the test sampled foreground before input was read, so results depended on which process ran first, causing intermittent failures unrelated to real code changes. All original ownership, input, and shell assertions remain intact, and the fix is test-only, isolated to this one test, with no production or dependency changes.

### 2026-11-30 · ae50def6d1f6 · #14380 · @agenticore-app

**Retry and verify the hosted changelog section download**

The changelog workflow now retries downloading the hosted explain job's changelog section and explicitly checks that the content is present and nonempty before it's used to update the changelog or release notes, instead of doing a single direct download that could silently pass through missing or empty content. This closes a gap where an empty section could slip into the release writer's retry loop, and adds regression coverage for the hosted secret isolation and artifact path contract, reducing the risk of broken release handoffs between the explain and changelog jobs.

### 2026-11-30 · 56a87b66f51d · #14257 · @agenticore-app

**Freeze ordinary follow up tasks and guard their promotion**

This change ensures ordinary follow up tasks are filed in a frozen state rather than left open, requiring verified operator words or an explicit order before they can gain urgent rank or focus. Critical follow ups remain exempt and stay open. The fix closes a gap where urgent rank and focus accepted follow ups without proper authorization, adding guards, metadata, and status display in master notices and the page, backed by regression tests so ordinary filing, urgency, focus, and existing freeze behavior stay intact.

## v2.17.1323 · 2026-11-30

### 2026-11-30 · e9d83a6488c8 · #14352 · @nestorcolt

**Decode refusal text before redaction and keep the bare status with a ray in changelog model errors**

This change hardens `refusal_reason` in the release Changelog job so a refusal body that hides a gateway credential behind JSON string escapes or HTML character references is decoded before the key and Access values are redacted, closing a path where secrets could leak into the public Actions log. It also fixes a contract mismatch: an empty or unreadable refusal body now yields no reason at all, instead of appending the Cloudflare ray to a bare status, matching the documented behavior for that case.

## v2.17.1322 · 2026-11-30

### 2026-11-30 · 84ed2eb78094 · #14356 · @nestorcolt

**Catch controller wait errors from the scheduler backend**

This fix corrects controller tick wait handling so it detects availability errors based on the actual scheduler backend in use, rather than global state, which previously missed Redis/NATS outage errors like JetStream 503 code 10008 when the scheduler override differed from the global backend. With this change, the controller correctly falls back to local clock waiting during scheduler storage outages instead of failing, closing issue 14355. The change is scoped tightly to the selector and its import, leaving scheduler calls, diagnostics, local sleep, and leadership handling untouched, and all 36 tests now pass.

## v2.17.1319 · 2026-11-30

### 2026-11-29 · a36ea4f2a7bd · #14349 · @nestorcolt

**Ask the release changelog model from a hosted runner the country rule admits**

The release Changelog workflow now splits into two jobs: a new `explain` job runs on a GitHub hosted `ubuntu-latest` runner to call the changelog model, while `changelog` keeps its trusted anton runner for writing the branch and release notes. This fixes the recurring `HTTP 403` failures caused by Cloudflare's country rule blocking anton-oss-light egress nodes placed in Sweden, since hosted runners reliably egress from approved US locations. The explained section passes between jobs as an artifact rather than a local file, with no changes to the write or release-notes logic.

## v2.17.1318 · 2026-11-30

### 2026-11-29 · e00205ed34a1 · #14302 · @nestorcolt

**Identity pin ignores session records of another process namespace**

This change fixes a bug where a sandboxed command sharing pid 1 with a stale, still-heartbeating registry record from another process namespace was mistakenly identified and pinned as that record's session, causing ledger and swarm commands to be wrongly refused. `_session_mark` now only names or pins a caller from a registry record when the record's stamped process namespace matches the caller's own, the same rule already applied by the heartbeat and terminate-agent, falling back to the environment-provided agent name otherwise. Legacy unstamped records and hosts where the namespace can't be read still match by pid alone, preserving existing behavior there.

## v2.17.1317 · 2026-11-30

### 2026-11-29 · adf80be2f2cd · #14346 · @agenticore-app

**Keep controller waits alive through JetStream outages**

This change stops the controller process from crashing when its scheduler wait hits a JetStream unavailable or NATS timeout error, which previously escaped the wait loop and were not caught by the main handler, causing production exits. Now both the tick wait and standby paths catch these bus errors alongside the existing Redis error handling, falling back to the local clock or retrying at the normal poll interval, exactly as they already do for Redis outages. This keeps agents running through brief NATS/JetStream disruptions instead of requiring a restart, without altering timer durations, leadership retry behavior, or unrelated error handling.

## v2.17.1316 · 2026-11-29

### 2026-11-29 · 3efeef266936 · #14330 · @agenticore-app

**Keep the gateway refusal reason in the release changelog model error**

When the release changelog's `ask_model` call gets refused by the gateway, it now reports the actual reason instead of just a bare HTTP status code. A LiteLLM JSON refusal yields its type and message, while other refusals (like Cloudflare's block page) get their text stripped of markup and shown, with the Cloudflare ray ID appended when present. All credentials are redacted first and the reason is capped at 300 characters, so failed Changelog runs are now diagnosable from the job log alone instead of requiring manual probing.

## v2.17.1066 · 2026-11-19

### 2026-11-19 · 50cd86a766a9 · #12392 · @agenticore-app

**Confine managed Codex process checks to the owning host**

This change fixes a bug where managed Codex executions with empty runtime targets incorrectly checked a foreign server's process id against the local process table, producing false liveness results. Now, foreign connected transports correctly report unknown liveness instead of being checked locally, while local server identity checks continue to work as before. This matters because it prevents misleading or incorrect process-death detection for servers not owned by the observing host, improving correctness and safety of the binding logic. The fix is verified by mutation testing, focused regression tests, and passing CI checks.

## v2.17.1063 · 2026-11-19

### 2026-11-19 · 2783f2016a4c · #12238 · @nestorcolt

**Document CI lab static units and reusable workflow discovery**

This change documents the fix that lets the CI lab scheduler correctly expand the Tests workflow's semgrep job into its three real sub-gates instead of dropping every head as "cannot expand." It adds a detailed Static units subsection to the CI lab reference doc covering the scheduler and worker code paths, gate counts, error cases, limitations, and verification steps, plus an index entry and changelog note, so operators understand and can troubleshoot the previously undocumented reusable-workflow discovery behavior delivered in #11978.

### 2026-11-19 · 5c91b16ee07b · #12373 · @agenticore-app

**Scope lab outside notes to the manifest commit their grade keyed on**

This change ties each lab grade's outside note to the exact dependency manifest commit its test units were keyed on, writing notes under a per-commit path and skipping the write entirely when no manifest commit is recorded. StoredManifests now merges only notes matching the current manifest's commit and prunes any note folder lacking a stored manifest, including legacy notes with no commit tag, using a new Objects remove capability. This prevents stale or mismatched notes from bleeding into grades for a different manifest version, keeping outside notes accurate as manifests evolve.

### 2026-11-19 · 075cbce3fe16 · #12322 · @agenticore-app

**Read controller task folders from the admitted hive**

This change fixes a bug where controller status checks and folder mirroring returned empty workspaces for live tasks lacking an explicit runtime target. Now, when a hub execution has no designated host, the system falls back to reading from the admitted hive instead of failing silently, while explicit host routing and current hive local folder behavior remain unchanged. Added regression tests, a feature map entry, and Semgrep fixtures confirm the fix; all 48 focused tests and full CI gates pass, closing issue #12315.

## v2.17.1062 · 2026-11-19

### 2026-11-19 · 3c858bc99950 · #12372 · @nestorcolt

**Skip and name a refused hive admission count in swarm autoscale and the ledger hives listing**

This change makes swarm autoscale and the ledger hives listing handle Redis permission failures gracefully when reading a hive's pending admission count. Both now use the same refusal-recording reader that swarm status already relies on, so a hive whose admission count is refused by Redis login is skipped and clearly named (via `admission_unreadable`) rather than causing the autoscale command to fail outright or the hives API to return a 503 error, improving resilience and visibility into partial permission issues.

### 2026-11-19 · 11249072b98a · #12367 · @agenticore-app

**Stamp the release chart version into leased release tag worker hives**

This change fixes worker hives stuck on the floating `release` tag so they actually roll forward each release instead of staying pinned to stale pods: when a leased hive uses the `release` image tag with no explicit rollout release set, the chart now stamps its own `appVersion` into the `agentihooks.io/release` annotation, forcing the pod template to change once per release chart. ArgoCD then rolls each hive through the shared rollout Lease one at a time, restoring the per-release restart behavior lost when earlier changes removed the chart version and digest stamps from pod templates.

### 2026-11-19 · 61661bd53d3b · #12378 · @nestorcolt

**Derive the runtime pulls overlap test cases from the pull script image list**

This change updates the runtime pulls overlap test so it derives its list of smoke runtime images directly from the pull script's ready clause via `runtime_images()`, rather than hard-coding image names like `redis:7` and `redis:7-alpine` in test cases, the fake docker build wait, and expected tags. This matches the approach already used by pinned smoke tests, so renaming or changing the runtime image list only requires editing the script, preventing the test from silently drifting out of sync and masking real pull failures.

## v2.17.1061 · 2026-11-19

### 2026-11-19 · abda1f73752c · #12371 · @nestorcolt

**Wrap the grader checkout table in raw tags so the docs build keeps its expressions**

This change fixes a docs build warning on the grader gate steps reference page by wrapping the grader checkout table in `{% raw %}`/`{% endraw %}` tags, matching the pattern already used elsewhere, so Liquid stops trying to parse the `||` expressions inside the table cells as template syntax. Without this, the Jekyll build emitted a syntax warning and mangled the GRADER and BASE cell text on the published page; verified locally with the same builder image the Pages workflow uses, confirming the warning is gone and GitHub's table rendering stays correct. A changelog fragment is included.

### 2026-11-19 · 9f8bd2692089 · #12267 · @nestorcolt

**Journal the waits end pass phases in the tick steps stream**

This change adds timing instrumentation to the `waits end` tick step, which was running far over its 3 second budget with no visibility into why. It journals each phase of `waits.end_pass`—per-wait resolution, required-green checks, dependency checks, save, and inbox send, plus the fresh reader's batched pull request read—into the controller's tick steps stream, tagging failed phases into the existing `failed_steps` list without altering control flow or return values. This gives the journal enough detail to show which phase is actually consuming the late time, so future optimization work can target the real cost instead of guessing.

## v2.17.1060 · 2026-11-19

### 2026-11-19 · 20d383dd7f9d · #12356 · @agenticore-app

**Refuse unguarded commands in errexit shell EXIT traps**

This change adds a Semgrep rule, exit-trap-unguarded-command, that flags any cleanup command inside a trap-based EXIT handler that could fail and abort the script early under errexit, then applies `|| true` to every flagged line across 18 CI and smoke scripts. It fixes the root cause of the incident where a failed `kind delete cluster` inside a trap turned three already-passed worker hive proofs red, by ensuring cleanup command failures no longer override the script's real exit status while still letting their own error output reach the job log.

### 2026-11-19 · c816a0cdc803 · #12350 · @nestorcolt

**Lab scheduler charges the daily budget when a unit finishes and logs each shed**

This fix closes a gap where the lab scheduler never actually enforced the daily core-minute budget: finishing a unit now charges its slots and report seconds to the budget at the same point metrics counts them, so spending is tracked accurately and each attempt is charged exactly once. Admission logic now checks spending each pass and logs a one-time message when a class gets shed for exceeding its share, instead of silently repeating or saying nothing. Together these changes make budget enforcement actually work and give visibility into when and why classes are shed.

## v2.17.1059 · 2026-11-19

### 2026-11-19 · c40f80ba2ba0 · #12314 · @nestorcolt

**Lint refuses changelog fragments named off the branch or opening without a section heading**

This change adds a new CI check, scripts/ci_changelog_fragments.py, that enforces the existing changelog.d/README.md rules: every new changelog fragment must be named after the current branch and must begin with a recognized section heading (Added, Changed, Deprecated, Removed, Fixed, or Security). It runs as its own step in the lint job, catching the exact mistakes that recently let 12 of 60 merged fragments be misnamed and 13 ship unheaded, silently landing under the wrong release-notes section. It's cheap (under a second) and covered by fixtures, drift tests against the release-notes regex, and mutation testing, closing issue #12311.

### 2026-11-19 · 4613f59adbcc · #12351 · @nestorcolt

**Keep the lab route in the command a swarm publish refusal repeats**

When a swarm publish is refused because of a missing lab remote, the suggested retry command shown after "Next:" now preserves the `--via lab` or `--via lab --direct` route that was originally requested, instead of silently dropping it and suggesting a plain publish that would push to origin without the lab. This matters because following the previous suggestion would have quietly bypassed the intended lab route, leading an agent to take an action it didn't mean to take; the fix ensures the retry command faithfully matches the refused request.

### 2026-11-19 · 2a7fb78f41d3 · #12313 · @agenticore-app

**Master launches take the swarm Claude and Codex model setting**

Master launches started ignoring the swarm's model setting whenever a saved launch or a handoff carried no explicit model, silently falling back to the built-in defaults (opus, gpt-6.1-sol) instead of what the swarm had configured. This fix introduces a single shared function, model_pick.master, used by both the master-up and tick paths, so the swarm's claude-model and codex-model settings are honored consistently regardless of which launch path triggered the master. It's backed by a regression test covering both paths and both harnesses, plus a feature map entry and updated docs.

## v2.17.1057 · 2026-11-19

### 2026-11-19 · c6a265a992b0 · #12307 · @agenticore-app

**Document the hive master launch retry and the tick step profiler**

This change adds documentation only, with no code modifications. It explains two previously undocumented behaviors already running in production: how hive master launches retry after a full account reservation (including the retry loop through `_placed`, `_master_selection`, and `place_master`, with a worked example and before/after measurements), and how to profile individual tick steps using `AGENTIHOOKS_TICK_PROFILE_STEPS`. It also adds troubleshooting guidance, configuration reference entries, and cross-links, closing a gap between what the system does and what operators could previously verify from the docs.

## v2.17.1055 · 2026-11-19

### 2026-11-19 · 54eda4ebff9d · #12300 · @agenticore-app

**Document the outage hold for agents the hub started**

This change adds documentation for the outage hold mechanism covering agents the hub started over the bus, explaining how the tick publishes outage records to Redis, the lifecycle reactor's hold checks, paused hub inbox wakes, and recovery via `track outages` and `recover outages`. It also cross-links related sections in `swarm.md` and `deployment-modes.md` and includes a changelog entry. This matters because it makes previously undocumented but already-shipped behavior (from #11245) discoverable and verifiable, helping operators understand outage handling, troubleshoot issues, and follow correct upgrade order without needing to read source code.

## v2.17.1054 · 2026-11-19

### 2026-11-19 · c1ef72fab3de · #12240 · @agenticore-app

**Match local Compose front and healthcheck to service TLS**

This change fixes a local Compose setup where TLS certificates were configured for the ledger and API but the front proxy and healthcheck were still defaulting to HTTP, causing 502 errors and connection resets on GET, HEAD, POST, and PUT requests. Now the front proxy derives its upstream scheme from the same certificate and key settings as the ledger and API, and the API healthcheck uses the existing scheme and trust helpers with CA file and PEM settings forwarded through Compose, so HTTPS requests route correctly end to end while HTTP setups continue working unchanged.

### 2026-11-19 · 2b054405c540 · #12294 · @agenticore-app

**Document admission seat setup for swarm tests**

This change adds documentation for the admission seat helper used in waits and pull request confirmation swarm tests, covering fixture imports, direct calls, launch defaults and overrides, hive and clock options, execution state, and refusal diagnostics, plus reference navigation and a contributor guide link. It matters because it gives contributors a clear, validated reference for using this helper correctly, clarifies which fixture migrations from pull request 11167 are relevant versus excluded outage recovery work, and reduces onboarding friction for writing and reviewing swarm tests going forward.

## v2.17.1053 · 2026-11-19

### 2026-11-19 · d56dca503c0d · #12254 · @nestorcolt

**Key mutation stats records only on the test modules each test runs**

This change fixes mutation stats caching so each test's dependency record only lists test modules it actually runs or imports, instead of every test module loaded in its collection bucket. Previously, editing one test file could invalidate hundreds of unrelated cached stats records because all collected test modules got bundled into each node's input list, causing costly cache misses (one push lost 314-341 records and added ~3942 runner seconds). The fix also follows `pytest_plugins` assignments so legitimately shared fixtures still key correctly, keeping cache invalidation accurate and the stats stage fast.

## v2.17.1051 · 2026-11-19

### 2026-11-19 · b3b1ce5ba6db · #12260 · @nestorcolt

**Align promotion reference timings with its workflow and script**

This change updates the promotion reference documentation so its stated timeout and wait values actually match what the workflow and script enforce: the job timeout is corrected from ten minutes to forty minutes, and a thirty minute mergeability wait is now documented, while the separate ten minute reporting budget is left untouched. Since the mismatch previously caused five timing assertions to fail in automated checks, this fix restores consistency between documentation and behavior, preventing confusion or false failures for anyone relying on these timing guarantees.

## v2.17.1050 · 2026-11-19

### 2026-11-19 · 7f0162984c27 · #12261 · @agenticore-app

**Fetch lab manifests off the scheduler pass**

This change moves lab manifest fetching off the scheduler's main pass so a slow or unresponsive manifest fetch no longer blocks grading. A background pool runs up to four fetches at once, caches a finished result for 300 seconds so repeatedly-missing manifests aren't refetched every pass, and surfaces a pending status so the scheduler simply keeps waiting without restarting its quiet window. This fixes a real stall case where a never-answering manifest request could hold up an entire pass; the fix is wired in by default while still allowing synchronous fetching for callers that need it.

## v2.17.1049 · 2026-11-19

### 2026-11-19 · 5fa2993050fb · #12256 · @nestorcolt

**Announce the grader merge group lab verdict rendering**

This change updates the FROZEN_GATES file to pin the exact grader blob hash that will be authorized to accept the reviewed merge group lab verdict rendering, ahead of that grader itself landing in a follow-up pull request. No workflow logic changes here; it simply records which grader commit is trusted so CI can validate the upcoming grader against this announced reference once merged, keeping the rollout auditable and reversible with low blast radius confined to CI.

## v2.17.1047 · 2026-11-19

### 2026-11-19 · f1dc699fc89c · #12222 · @nestorcolt

**Pull request checks run the tick catalogue page test when a tick step changes**

This change fixes a gap where editing a tick step module under scripts/tick/steps/ could leave the committed tick-step catalogue page stale without any test catching it until the merge queue, since the catalogue test loads step modules dynamically and wasn't reachable by the existing import graph or name-based selection rules. Now, selected_tests explicitly adds tests/test_docs_tick.py whenever a changed step path is detected and other tests are already selected, ensuring the catalogue check runs on the pull request itself rather than failing late in the merge queue, which previously caused confusing, hard-to-diagnose failures and wasted CI cycles.

## v2.17.1045 · 2026-11-19

### 2026-11-18 · eedb119b1fff · #12206 · @agenticore-app

**Lab workers fetch heads pushed only to the lab remote**

This change lets a lab worker fetch commits that exist only on the lab remote before it builds a working tree, fixing jobs that failed when a requested head lived solely there. The worker now gets its lab remote, token, and repository name from `AGENTIHOOKS_LAB_REMOTE`, `AGENTIHOOKS_LAB_REMOTE_TOKEN`, and `CI_LAB_REPOSITORY`, and only queries the lab remote when that repository variable is explicitly set, so it never falls back to guessing from a node's path name. The token stays confined to git's environment config, keeping the unit test sandbox clean.

## v2.17.1044 · 2026-11-19

### 2026-11-18 · bee2f5b29ba2 · #12205 · @nestorcolt

**Read the swarm smoke build step from the workflow in its pinned tests**

This change removes the duplicated copy of the swarm smoke "Build the swarm image" workflow step that had been pasted into two pinned tests, so now those tests read the step's actual run text directly from the workflow and check it via shared helpers. This means future edits to runtime image pulls only need to happen once in the workflow, not in three places, while the tests still fail correctly if any runtime image pull or retag line is lost or commented out.

## v2.17.1043 · 2026-11-19

### 2026-11-18 · cb7e456de7c2 · #12197 · @agenticore-app

**Skip only the hive admission counts a hive member may not read in swarm status**

This fixes swarm status on a hive member so that one hive's Redis role refusing its admission count no longer blanks the entire admission section. Status now reads each hive's count individually, keeps the ones the member can read, and prints a per-hive "admission count unreadable" line only for the refused ones. This matters because members previously lost visibility into every hive's admission status, including their own, whenever any single hive's count was unreadable, which this change corrects while leaving placement and other callers unaffected.

## v2.17.1042 · 2026-11-18

### 2026-11-18 · 6beaea992663 · #12200 · @nestorcolt

**Document the refusal a tick step meets on an undeclared pass read**

This change adds documentation only, with no code behavior changes, explaining the UndeclaredRead refusal a tick step encounters when it reads a pass box value that its reads/writes declarations don't cover. It details which keys are guarded, how the DeclaredBox view behaves, how hook domains are treated, how to fix the error, and how the refusal propagates through existing exception-handling wrappers. A troubleshooting row and changelog fragment are included, giving operators and engineers a clear reference for diagnosing and resolving this specific tick engine error without altering runtime logic.

## v2.17.1041 · 2026-11-18

### 2026-11-18 · 0f6335273714 · #12186 · @agenticore-app

**Lab mutant unit keys cover data files a head added test reads**

This change fixes a gap where mutant unit keys could lose precision whenever a new test module appeared without a matching entry in the dependency manifest: previously, `unlisted_test_hashes` would broadly hash every file under the measured and test trees, so unrelated data files, like a fixture under `tests/`, would needlessly rekey mutant units when they changed. Now that broad hashing only applies while a test module truly has no manifest record, listed test modules keep narrow, precise dependency tracking, preventing spurious mutant key churn and keeping the mutation testing pipeline stable and efficient as new tests are added.

### 2026-11-18 · d855e4a56b0e · #12191 · @agenticore-app

**Document the protected lint step grading the pull request head against its merge base**

This change adds documentation for the protected gate behavior shipped in #11515: the Tests `lint` step grades the pull request head commit against its merge base, rather than grading the synthetic merge commit GitHub normally checks out. It explains why this matters, walks through hand-grading an example with sample output, and lists guards and limitations. New troubleshooting rows and a feature map entry were added, with cross-links from delivery-tiers and the reference index so operators can find the explanation when diagnosing lint or gate failures.

## v2.17.1040 · 2026-11-18

### 2026-11-18 · 48be728effd3 · #12185 · @agenticore-app

**Document the hub admission release when an events launch fails**

This change adds documentation to docs/pillars/hives.md explaining how an events hive returns a hub admission when its launch fails, covering the spoke's action per failure outcome, what the hub reopen releases, recovery of a stale launching claim, the exception for late admissions that keep their claim after #11511 reverted the earlier #11051 behavior, relevant QueuePolicy and timing settings, live checks, upgrade notes, guards, and troubleshooting. It also fixes a stale cross-reference in swarm.md and adds a changelog entry, so operators have accurate, verified guidance matching current dev behavior instead of outdated assumptions.

## v2.17.1039 · 2026-11-18

### 2026-11-18 · 24c838cd2b36 · #12169 · @agenticore-app

**Render the ledger API service chart in the kind proof and assert its write route and deployment**

This change adds tests/chart_api.py, a helm-template render check for the ledger API service chart that actually asserts parsed Deployment, Service, TLS, environment, PodDisruptionBudget, write-route, and NetworkPolicy output, closing a gap where existing tests only matched raw YAML text and missed a real cutover bug where probes and the API listened on different ports. The kind proof now runs this check before any cluster starts, catching rendering regressions on dev pushes, while the existing substring tests remain the only guard on pull requests since the unit suite forbids invoking live helm.

### 2026-11-18 · 522fce16c978 · #12177 · @nestorcolt

**Document the Codex app server exit failing the pending launch canary**

This change adds documentation explaining a previously unrecorded behavior: when a supervised Codex app server exits before its session validates the profile canary, the pending launch report fails immediately, causing init-agent to fail on its next canary poll rather than waiting the full 270 second launch deadline. It details the supervision loop, failure reasons, exit codes, relevant log locations, and troubleshooting guidance across the Codex managed terminal and profile launch docs, helping operators quickly diagnose and resolve this specific failure mode instead of mistaking it for a timeout.

## v2.17.1038 · 2026-11-18

### 2026-11-18 · 0d35163edcd2 · #12175 · @agenticore-app

**Sonar skips the coverage files its job writes into the checkout**

This change adds coverage.xml, lcov.info, sonar-scope.txt, and the .coverage-shards directory to sonar.exclusions, since these are generated artifacts the sonar job itself writes into the checkout during dev push scans, not repository content. Previously Sonar indexed and analyzed them as source (notably the 7 MB coverage.xml), inflating the analysis report and scan time, and exposing them to secret detection unnecessarily. Excluding them trims roughly 10 to 25 seconds off the scan, though the Python sensor remains the dominant cost.

## v2.17.1036 · 2026-11-18

### 2026-11-18 · 34c3546f8ce7 · #12165 · @agenticore-app

**Hive remove stops the hive and scheduler services on a machine hive host**

This change adds a host step to `agentihooks hive remove`, running right after drain and before member, so that removing a hive now actually stops and disables its `agentihooks-hive.service` and `agentihooks-scheduler.service` on the owning machine via SSH. Previously this step was missing entirely, which let a retired automation VM keep the hive service running for days, hammering swarm Redis logins roughly 264,000 times. Unreachable hosts or pods without unit files are handled gracefully with clear messages, and later steps still proceed regardless.

## v2.17.1033 · 2026-11-18

### 2026-11-18 · 42eeef30506f · #12050 · @nestorcolt

**Rebuild only the replaced stamp records in the ledger writer copy**

This change stops every ledger write from rebuilding the entire stamps fragment record by record while holding the writer lock. A new `fragments.replaced` scan (running in C) identifies only the keys whose values actually changed or were added, and `fragments.stamps`/`writer_copy.detached` now copy the stored structure and re-encode or recurse into just those keys, falling back to the old full rebuild only when key order has shifted. On the 76k-record test ledger this cuts single-write CPU time roughly threefold and nearly halves lock-wait times under concurrent load, with equivalence tests confirming identical output to the old behavior.

### 2026-11-18 · 157164982249 · #12150 · @agenticore-app

**Run test files a merge group entry adds that the stored manifest lacks**

Previously, when a merge group entry introduced a brand-new test file, the scheduler's MirrorExpander only built test units from the stored dev dependency manifest, so the new test never ran and the executor would crash with a KeyError on unlisted files. This change adds logic to detect test modules present in the tree but absent from the manifest, generate a lab test unit for each with a broad fingerprint key, and append those units for merge group entries so new tests are actually executed instead of silently skipped or crashing the run.

## v2.17.1031 · 2026-11-18

### 2026-11-18 · a38685c9a0a2 · #12132 · @nestorcolt

**Outage rules Semgrep scan over tests gives each rule 30 seconds on a file**

This change adds `--timeout 30` to the Semgrep gate step that scans `tests` for outage rules, matching the timeout already used elsewhere in the same job. Previously, Semgrep's default 5 second per rule per file timeout caused the `ledger-client-swapped-for-a-function` rule to silently time out on slow runners for certain test files, so `--strict` failed the pull request even though no real findings existed. With the longer timeout, the rule reliably completes and still correctly flags genuine violations, while avoiding spurious CI failures caused purely by runner speed.

## v2.17.1028 · 2026-11-18

### 2026-11-18 · 4286c104c8ef · #12077 · @agenticore-app

**Give repeated stall alerts, overrun notices and preempt asks their own inbox refs**

This change fixes a bug where repeated stall alerts, overrun notices, and preempt asks were silently closed as "already shown" instead of reaching the master, because their inbox refs were built only from a slug and task id, so every later notice about the same task collapsed onto the first. Refs now include stall start time, agent start, or ask time, ensuring genuinely new events reach the recipient while true repeats still dedupe correctly. A linter rule also now catches refs built only from constants, slug, and task id to prevent regressions.

### 2026-11-18 · a5efd326f2d1 · #12121 · @agenticore-app

**Default the mutation shard merge prefix to the report prefix**

This change fixes the mutation shard merge script, which had defaulted its `--prefix` to `mutation-preflight-shard-`, a leftover from a deleted preflight branch, causing it to silently fail to find any mutation reports since the Tests workflow actually downloads artifacts into folders named `mutation-report-`. The default is now updated to match, so the merge step correctly locates and combines shard reports without requiring an explicit `--prefix` argument, restoring working CI mutation reporting.

## v2.17.1025 · 2026-11-18

### 2026-11-18 · 719a237e3049 · #12106 · @agenticore-app

**Init agent takes an injectable terminal start and profile canary so the launch chain test reads its real report**

This change makes `init_agent.main` accept injectable `start` and `canary` boundaries instead of hardcoding the real terminal spawn and profile canary wait, keeping existing defaults so current callers are unaffected. It lets the front door launch chain test run a genuine (non dry-run) launch, with the pane helper substituting a start that validates the launch environment and runs the launcher inline, and a canary that answers for the exec'd process, so the test now asserts on init-agent's actual emitted report fields rather than a hand-written stand-in, making the test more faithful to real behavior.

### 2026-11-18 · a087965505ad · #12061 · @nestorcolt

**Venv guard refuses a worktree editable install into the hooks venv**

This change fixes a real incident: because a worktree editable install silently replaced the hooks' own venv, every bundle check importing scripts.gates.entry started failing open with ModuleNotFoundError until manually repaired. The venv guard now blocks editable installs targeting the hooks' venv unless the source is the primary checkout, and its call was restored into hook_manager's shell guard checks after being dropped by an earlier revert. A new semgrep incident rule and feature-map entry guard against this wiring disappearing again; a known gap around shared exception handling across the four guards is tracked separately in #12070.

## v2.17.1023 · 2026-11-18

### 2026-11-18 · c1c1c0a5e706 · #12099 · @agenticore-app

**Document bounded hub slot serving and the drop of abandoned requests**

This change adds documentation for the hub's bounded request-serving behavior that was already shipped in PR #11574, explaining how the eight SERVE_WORKERS threads handle slot and exit requests, how a request waiting past the 10-second REQUEST_TIMEOUT_MS gets dropped with its log line, and how SERVE_WAITED_MS times admission from receipt rather than after queuing. It also adds Limits and Troubleshooting entries so operators can recognize the dropped-request log line and late timing symptoms, and links the new section from the hives pillar page, closing the gap where this behavior was implemented but never explained.

### 2026-11-18 · 14b5a81428fb · #12096 · @agenticore-app

**Document the per scenario tick pass edges test**

This change replaces the outdated paragraph in docs/reference/tick-engine-steps.md describing the pass edges test as twelve scenarios with one union test, adding a detailed subsection that accurately documents the four tests in tests/tick/test_pass_edges.py, including per-scenario cases across all fifteen SCENARIOS, the covering test, relevant constants, per-test timeout limits, and before/after split timings with run links. It also updates the tests table, adds troubleshooting rows, links the new subsection from the reference index, and includes a changelog fragment, ensuring documentation matches the current test implementation after verification against the codebase.

### 2026-11-18 · d3d66cd2bdb7 · #12071 · @agenticore-app

**Pull request and mutation test selection select a test whose outside opened file changed**

This change makes pull request test selection and mutation test selection consistent with the dependency manifest's invalidation logic: both now check a test record's "outside" file list in addition to its "files" list, so if a test opened a file outside its normal record and that file changes, the test is correctly selected. Previously such changes could be missed, risking untested code paths after relevant edits; a change to a file no record references still selects nothing. The fix is covered by new tests, type-checked, documented, and verified red-then-green against CI.

### 2026-11-18 · 8be60c611b2a · #12072 · @agenticore-app

**Lab mutant unit keys cover test modules the head adds**

This change fixes a caching bug where mutant unit keys were built only from the base's stored test manifest, so test modules newly added on the head weren't counted, letting stale cached mutant verdicts persist even when a new test should have changed the result. `expand_tests.unlisted_test_hashes` now hashes those unlisted head test modules, their conftests, and imported tree modules, and `expand_mutation` folds these into every mutant unit key, forcing a one-time rekey of cached verdicts so results correctly reflect all tests the head actually runs against mutants.

### 2026-11-18 · dfa1fc649074 · #12065 · @agenticore-app

**Retire the deferred merge priority replay from the refresh**

This change removes the deferred merge priority replay from the refresh job, since merge priority requests have applied immediately since #11818 and no code has written the `queue-priority` Redis hash since then. A live, read-only check against the shared swarm Redis confirmed zero stored deferred records remain, so the replay path only ever served pre-fix data. The refresh now only runs `requeue`; related fields, arguments, tests, the Semgrep fixture, and docs referencing the replay are cleaned up accordingly, reducing dead code and maintenance burden without affecting current behavior.

### 2026-11-18 · aa9ea544e9a9 · #12084 · @nestorcolt

**Document the root hive bus settings command**

This change adds thorough documentation for the `agentihooks hive root-bus` command, explaining why the root hive needs it, the settings and host conditions it depends on, each execution step, success output, the `bus.env`/`bus.creds` files and their permissions, the hive unit's `EnvironmentFile`, spoke verification, stale-grant re-minting, credential inheritance, revocation, limits, and every refusal with its fix. It also updates cross-references in the hives and bus-scope docs and adds a changelog fragment, so operators have an accurate, verified reference for a previously undocumented but already-shipped command.

## v2.17.1022 · 2026-11-18

### 2026-11-18 · 635d25832f84 · #12085 · @agenticore-app

**Document handoff continuity on events hub admission**

This change updates the pillars documentation to accurately describe how handoff continuity works when an events hub admission occurs, replacing an outdated sentence that claimed no reclaim continuation was resolved. It adds a new subsection, "Handoff continuity on admission," detailing what the admission adds, what the successor reads on launch, when binding activates, the paths that return the transfer, and how late admissions now retain the claim rather than handing it back. Every statement was verified against current dev code, so operators get a trustworthy reference for troubleshooting handoff behavior on live swarms.

## v2.17.1021 · 2026-11-18

### 2026-11-18 · 8604dc4aa191 · #12078 · @agenticore-app

**Document how a hive ends join reports of agents that died with its restart**

This change documents the hive's existing fix for agents that kept showing fresh heartbeats after their pod restarted despite the process having died. It adds a new "Join reports after a hive restart" subsection to docs/pillars/hives.md explaining the member and epoch fields, the restart, gone and refresh heartbeat checks, what hive list, hive drain, stall watch and swarm status read from an ended report, plus two troubleshooting rows and live verification commands. No code changes; it closes the gap between the delivered behavior and the docs so operators can recognize and interpret the restart-ended state correctly going forward.

### 2026-11-18 · 6547194777f3 · #12079 · @agenticore-app

**Document dead agent resume for agents the hub started over the bus**

This change adds documentation covering how a hub-started agent is resumed after its pane dies, closing out the write-up for behavior already shipped in #11246. It explains which exit paths trigger a resume, the reactor's checks and 30-minute deadline, the hive's resume order sequence with its running marker, renewal and retry caps, identity fencing before and after resume, and troubleshooting by notice text, with cross-links added in the swarm and deployment-modes docs. This matters because operators now have an authoritative reference for diagnosing and trusting dead-agent recovery as the events engine becomes the live path.

## v2.17.1020 · 2026-11-18

### 2026-11-18 · 4a629e1401c1 · #12063 · @nestorcolt

**Send the lab a signed head notice after each publish push**

After each `agentihooks swarm publish` push, the lab now gets an immediate signed notice of the new head instead of waiting on GitHub's own webhook delivery, letting it react sooner to agent activity. The sender is opt-in via three environment settings and quietly logs and ignores any failure—refused, unreachable, or malformed—so a broken notification never blocks a push; the result is recorded as `lab_notice` on the publish outcome. Note that pods in the hive don't yet set these three settings, so this only applies where an operator configures them manually; wiring them through the chart is left as follow-up work.

## v2.17.1017 · 2026-11-18

### 2026-11-18 · 91ff13fabc59 · #12004 · @nestorcolt

**Compose front reads healthy only once nginx serves the ledger health route**

This change adds a healthcheck to the front service in both compose.yaml and its swarm copy, polling nginx's /healthz route via wget until it responds. Previously, front was marked ready as soon as its container started, even if nginx hadn't finished initializing, causing connection resets during the smoke test right after `docker compose up --wait` returned. Now `--wait` only completes once nginx is actually serving traffic, preventing premature requests and flaky promotion failures.

## v2.17.1014 · 2026-11-18

### 2026-11-18 · 9c05a1894570 · #11984 · @agenticore-app

**Lab scheduler sets every exported metric queue, lease and worker state answers**

The lab scheduler's metrics endpoint previously only reported load, leaving KEDA scaling and lab alerting blind to slots wanted, workers ready, overdue units, core seconds, and the git/uv cache counters. This change wires queue, lease, and worker state into every contract metric: the scheduler tracks running, pending, ready, and overdue counts each pass, counts finished attempts exactly once via a Lua-backed tally, and workers now report cache hits so executors populate those counters. A shared, locked metrics registry serves all of this safely across threads, closing the gap that left real autoscaling and alerting signals silently zero.

## v2.17.1013 · 2026-11-18

### 2026-11-18 · 1aa8d666aa78 · #11992 · @nestorcolt

**Controller merge pass queues released green pull requests and logs every hold**

This fixes a bug where the controller's merge pass silently stalled every pull request released with `swarm ready`, because `merge_queue._port` dropped the `env` option carrying the signed GitHub App token, leaving every `gh` call unauthenticated and its errors swallowed without a trace. Now `_port` forwards `env` properly, each hold writes a clear stderr line with the task id, url, and reason, and `required_green` logs the actual GitHub error, plus a new Semgrep rule guards against this class of bug recurring.

## v2.17.1009 · 2026-11-18

### 2026-11-18 · 2a0087b300eb · #11896 · @agenticore-app

**Move the hive worker release tag unless a newer release already published its hive image**

This fixes a bug where fast-arriving releases (2.17.992–994) each saw a newer tag already exist at move time and skipped moving the `:release` hive worker tag, leaving it stuck on an old release until a later one found no successor. The script now walks remote tags newest first, moving `:release` for this release only if no newer tag has actually published its hive image yet, correctly handling the case where `:release` is pushed before the version tag. The checkout-time `latest` flag path, which had the same stalling behavior, is removed, and registry errors still fail safely before any tag moves.

### 2026-11-18 · 03066abec46c · #11909 · @agenticore-app

**Run every release's hive job one at a time in the hive release group**

This change puts every release's hive job into a single concurrency group with queue max and cancel-in-progress false, so hive jobs from different releases run strictly one at a time instead of overlapping. It matters because an upcoming change to the hive release script moves the shared release tag only if a newer release hasn't already published its hive image, and if an older release's check and move interleaved with a newer release's publish, the tag could be pushed back onto the older image, reopening the race that #10166 was meant to prevent.

## v2.17.1008 · 2026-11-18

### 2026-11-18 · 47820637e1f2 · #11916 · @nestorcolt

**CI cost and lead time measurement written to ClickHouse every hour**

This adds a new `scripts.ci_metrics` tool that, each hour, pulls one hour of agentihooks CI activity (runs, jobs, merged pull requests, runner queue pressure) and computes runner minutes by tier and pull request, cancellation rates, merge lead time (p50/p90), and branch head counts, then writes stable, deduplicated rows into `swarm.ci_cost` and `swarm.ci_lead_time` via the metrics outbox. It refuses to run without sink configuration and fails loudly if rows are dropped, giving us a trustworthy, documented baseline for tracking CI cost and lead time over time; the hourly CronJob that invokes it ships in a separate, linked pull request.

## v2.17.1007 · 2026-11-18

### 2026-11-18 · 61ab4184a890 · #11913 · @agenticore-app

**Evaluate post merge testing with automatic revert**

This merge adds a research document, not a code change, answering whether switching to post-merge testing with automatic revert would help dev stability. Using two weeks of real queue data, it concludes no-go: dev is already red 33.4% of the time, and modeling shows post-merge testing would push that to 36–46% while introducing revert blast radius, conflict rates, and bisection overhead. It documents six measurable gates with thresholds and recommends a safe first step—shadow culprit attribution on dev reds—without changing the merge path, so the team can revisit the decision later with evidence instead of guesswork.

### 2026-11-18 · 007dd51863f9 · #11907 · @nestorcolt

**Root hive restarts itself when the primary checkout moves**

The root hive now watches the revision of the primary checkout it loaded at startup, rechecking it between beats whenever no launch order worker is still running. If the checkout has moved on, it logs a message to stderr and exits between beats, letting the unit's Restart=always bring it back up on the new code; an unreadable or unchanged revision just keeps it running. This fixes the bug where a `git pull` into the primary checkout silently left the hive running stale code until someone noticed and restarted it by hand.

## v2.17.1004 · 2026-11-18

### 2026-11-18 · 4ac2a06bfdb6 · #11894 · @nestorcolt

**Drop the branch mutation preflight sentence from the swarm engineer skill**

This change removes a leftover instruction in the swarm engineer role skill telling engineers to never wait for a "branch mutation preflight" before opening a draft pull request—a workflow that was already deleted in an earlier change (#11335). The stale reference was harmless but confusing documentation debt; removing it keeps the skill accurate and matches a companion update dropping the same obsolete language from the related manifesto and dev cycle docs. Tests were updated to confirm the word "preflight" no longer appears.

## v2.17.1003 · 2026-11-18

### 2026-11-18 · cd0e33779118 · #11440 · @agenticore-app

**Pin the lab verdict job and gate job conditions in the protected grader**

This change closes a real gap in the protected grader: it now pins the lab's `lab-verdict` job to exactly match the base's reviewed version, and enforces that any gate condition referencing that verdict (directly, via a computed key, or case-insensitively) either preserves its base clause untouched or matches it plus the required lab-gating suffix exactly. Previously the grader missed forged jobs and malformed conditions, letting a head swap in a fake verdict or weaken a gate's logic without detection. Nine confirmed-equivalent mutants were cleared after review; everything else, including the duration migration and case-insensitive job-id handling, continues to grade correctly.

## v2.17.1001 · 2026-11-18

### 2026-11-18 · bcd43660b476 · #11839 · @nestorcolt

**Add the CI lab reuse audit**

This change adds `scripts/ci_lab/audit.py`, implementing the lab reuse audit behind ledger task `lab-audit`. It regrades the head's suite with no store reuse to catch promotion mismatches, and samples a share of each day's backfill hits to catch drift in cached verdicts. Any mismatch disables reuse for that kind, files a ledger task identifying the affected run, and raises `CILabVerdictMismatch`, while flaky passes and ungraded units are correctly excluded so a single known flake can't disable an entire kind. This protects CI from silently trusting stale cached verdicts.

## v2.17.999 · 2026-11-18

### 2026-11-18 · ee636df8f537 · #11875 · @nestorcolt

**Credential guard refuses kubectl describe of a Secret**

The credential guard previously let `kubectl describe` of a Secret through whenever the command line didn't explicitly name a non-Secret resource type, which meant it missed the many shells of hiding a Secret type (quoting, line continuations, variables, pipes, xargs, `-f`/`-k` flags, etc.) and let the full service-account token print unrefused; it now refuses describe in all these forms while still allowing legitimate non-Secret describes, and both refusal paths offer a safe `kubectl get secret --template` key listing instead, closing a real credential-leak gap backed by new regression tests and a Semgrep rule.

## v2.17.997 · 2026-11-18

### 2026-11-18 · f17da458dda5 · #11870 · @agenticore-app

**Frozen gate registry holds the writer lock workflow so a pull request cannot drop its own jobs**

This change adds `.github/workflows/writer-lock.yml` to the frozen gate registry, pinned at its current blob, so the protected grader now checks the reusable workflow's jobs directly rather than trusting only the caller. Previously a pull request could silently delete one of the writer lock's jobs (inputs, events, tick, hive-join, features, lab-sandbox, scenario) since nothing graded from the base pinned them, letting a head quietly drop test coverage while still passing Gate Required. A planted draft PR proved the hole before this fix and is confirmed blocked after it, closing a real gap in CI integrity enforcement.

### 2026-11-18 · b50c98986849 · #11858 · @agenticore-app

**Root hive keeps its free slots for waiting workstation tasks**

This change fixes a bug where root was handing out all its slots to generic work before checking whether workstation tasks pinned specifically to it were waiting. Now root reserves one slot for each claimable task only it can run, holding generic admission once live workers plus those waiting tasks hit max agents, so other hives pick up the generic work and root's lane spoke launches the pinned task next poll. This prevents workstation tasks from sitting idle for an hour, as happened on 18 November when root ran full on unpinned work while three pinned tasks waited.

### 2026-11-18 · f405e30ca605 · #11868 · @agenticore-app

**Accept the writer lock freeze inventory before its registration (Refs #11865)**

This change updates the registry inventory test so it tolerates the frozen file set both with and without `.github/workflows/writer-lock.yml`, letting the test pass ahead of that file's actual registration. It's a deliberate test-first step for #11865, following the gate-change rule that tests must land before the behavior they verify, ensuring the writer-lock workflow can later be frozen into the gate registry without a pull request being able to strip its own jobs.

### 2026-11-18 · 8ac7ea752a4f · #11876 · @agenticore-app

**Announce the grader blob that grades the lab pin without equivalent mutants**

This change updates the grader pin in scripts/gate_protected.py to the latest verified blob from the merged mutation testing pass, keeping the existing rules intact: the lab verdict job must match the base job, gates whose base condition reads the lab verdict preserve it exactly, and any gate referencing the lab verdict or needs context (via computed key, whole object, or any casing) must equal its base condition plus the exact clause. It also removes three equivalent mutants the prior mutation run flagged as unnecessary, tightening the pin without changing actual grading behavior.

## v2.17.993 · 2026-11-18

### 2026-11-18 · b1c7d45a95d2 · #11817 · @agenticore-app

**Ledger watch on a remote host reads the ledger in process instead of fetching an agent token**

On a remote host such as a hive worker, `agentihooks ledger watch` now reads the ledger in process over the shared database instead of fetching an agent token and following the ledger server's stream. This avoids crashing with `NoPermissionError`, since the member Redis grant deliberately excludes the credential store and no safe path exists to widen it without exposing other members' credentials. Local hosts are unaffected and still use the ledger server's stream with credentials; polling is paced by the existing `--interval` sleep and returns only incremental changes after the first full read.

## v2.17.992 · 2026-11-18

### 2026-11-18 · 8a615d8d7897 · #11849 · @nestorcolt

**Run the lab sandbox tests under real bubblewrap on pull requests that touch the sandbox**

This adds a `lab-sandbox` job to the Writer lock workflow, running on `ubuntu-latest` with real bubblewrap, triggered when a pull request touches the sandbox, its two runners, their three test files, or the workflow itself. Previously these tests silently skipped on the Anton runner image because bubblewrap wasn't installed, so nothing in CI actually proved a lab unit gets refused a write into the grader or base tree. The new job installs bwrap if missing, probes namespace support, and fails on any skip or probe failure, closing that gap with verified red/green evidence including a required check on pull requests.

## v2.17.991 · 2026-11-18

### 2026-11-18 · 4641ca6fc351 · #11834 · @agenticore-app

**Lab merge group interaction rule: units or the whole suite**

This change adds the decision rule for merge-queue CI: scripts.ci_lab.interaction.decide now computes which test units a merge_group run must execute, or falls back to running the full suite when any of four conditions trip—harness changes needing full coverage, too many entries in the group (configurable via a new lab.queue.full_suite_entries setting, default 5), two entries touching the same module, or too much of the cache being stale. This keeps merge-queue runs fast and targeted by default while safely escalating to the full suite when risk is high, with the logic and thresholds documented in delivery-tiers.md and verified by 397 passing tests.

## v2.17.988 · 2026-11-18

### 2026-11-18 · 40090a111d3e · #11830 · @nestorcolt

**Rewrite the docs that name the branch mutation preflight run**

This change updates the documentation to reflect that the branch mutation preflight workflow no longer exists, aligning every affected page with the actual delivery tiers: changed-line coverage and mutation checks run in the pull request Tests run, the unit suite runs in the merge queue, and module sweeps happen at promotion. It removes preflight-only sections, relabels historical proof links as mutation runs, fixes a few review nits for clarity, and adjusts the docs sanity baseline counts so future scans match the corrected content, keeping the docs consistent with the code and preventing confusion for anyone relying on them.

### 2026-11-18 · 847339b6fbac · #11829 · @agenticore-app

**Document front door only native login placement for backend master seats**

This change updates docs/pillars/hives.md and swarm.md to document existing behavior from PR #11407: only the front door seat in a hive master placement gets offered native interactive Claude login, while backend master seats route through subscription or api slots instead. It adds a new Backend master seats subsection with examples, the failure message seen before the fix, troubleshooting guidance, and cross-links so operators understand why backend seats behave differently and can diagnose stalled launches without confusion.

### 2026-11-18 · de59471eb3eb · #11810 · @agenticore-app

**Promotion skips exempt side jobs and a contract test classifies every graded job**

This change fixes promote.cjs so it no longer waits on mutation-stats-seed and test-summary, two side jobs outside the graded promotion-ready set that grade nothing, by adding an explicit EXEMPT list that settled always treats as settled regardless of their outcome. Previously a failing or slow side job could block a healthy run for thirty minutes and then fail promotion outright, as happened on the 17 November dev push. A new contract test now checks every job in test.yml is either part of promotion-ready, on the exempt list, or correctly excluded, preventing this class of false failure from recurring.

## v2.17.987 · 2026-11-18

### 2026-11-18 · ffe89a1839be · #11812 · @agenticore-app

**Refuse tests that swap LedgerClient for a function**

This change adds a Semgrep rule that catches tests which swap `scripts.swarm.ledger_client.LedgerClient` for a lambda or function, a pattern that previously broke any module first imported under the swap because `LedgerClient | None` type hints can't evaluate against a plain function, causing the 17 November merge group outage. It migrates all 16 affected swaps to a new fake class helper, extends CI to scan every test file (previously skipped via `.semgrepignore`) with these outage rules, and verifies the pipeline stays green with zero findings on dev, adding only about 15 seconds to the scan job.

### 2026-11-18 · 99339e5aac43 · #11818 · @agenticore-app

**Move waiting merge queue entries at once on a merge priority**

This change fixes merge priority requests that previously waited for the head merge group's Tests run to finish before moving a pull request forward, which caused it to miss the next group once GitHub started building the first queued entry. Now, when a priority is requested without `--lift`, waiting entries ahead of the target are immediately dequeued and requeued behind it without touching running entries or storing a deferred record, so the pull request reliably advances. A new Semgrep rule guards against regressions that would reintroduce the hold or deferred storage.

### 2026-11-18 · 026429ad7685 · #11500 · @agenticore-app

**Announce the protected grader blob that pins the lab verdict job and its lab clauses**

This change updates `scripts/gate_protected.py` on dev so the protected grader now pins the lab verdict job to its base job and ties each gate condition to its exact trailing lab clause, preventing stale or ambiguous matches as the file evolves. It announces two new blobs reflecting this fix—one merged cleanly with current dev, and one combined with a concurrent grader edit from #11816 that was verified conflict-free via `git merge-tree --write-tree`, so either merge order stays valid. The previously announced blob from an older dev snapshot is now dropped as obsolete.

### 2026-11-18 · c769335386e8 · #11505 · @agenticore-app

**Document the CI lab retry policy**

This change adds documentation for the CI lab retry policy that was already implemented in PR #11343, giving operators a single reference page explaining how outcomes are classified, how `decide` and `red` behave with default and configured retry tables, how `lab.retry` is configured in `delivery.yaml` with its defaults and error messages, and where the flake-rule exception lives. It also clarifies gaps between policy and current reality, such as `Leases.reap` not yet reading from `lab.retry` and no code reporting `crash` yet, plus a troubleshooting table, so operators can reason about retry behavior and known limitations without reading source code.

### 2026-11-18 · 1f4b4fb51b6e · #11770 · @agenticore-app

**Status publish keeps the last published findings when the pass stored none**

When a passing tick's health findings step stores nothing, the closing status publish step now falls back to the findings from the swarm's last published status instead of leaving the gap for status_report to rebuild under the tighter publish budget, which was causing timeouts and abandoned publishes. This only applies to successful passes; a failed pass still builds fresh findings so the spawn stall alarm keeps showing. The reuse goes through a new commands.published_findings helper, is gated behind a feature flag, and is covered by new feature, scenario, and closing-lane tests, fixing the abandonment pattern observed in production tick records.

## v2.17.986 · 2026-11-18

### 2026-11-18 · 7a0c73bb0b6f · #11816 · @agenticore-app

**Let the protected grader admit a test summary that downloads every report in one step**

This change updates the protected gate grader so it accepts a test-summary job that fetches every report with a single download step, in addition to the existing two-download form it already allowed. It matters because each artifact download step can idle roughly 175 seconds due to a known issue with the download-artifact action, and with two steps and a 5-minute limit the job risks being cancelled, which blocks promotion. Since the grader checks workflow definitions against the base branch's reviewed summary, this admission step must land before the actual workflow can switch to the faster, single-step download.

## v2.17.985 · 2026-11-18

### 2026-11-17 · 418621a14deb · #11820 · @nestorcolt

**Check the type gate's sources in bounded runs so one commit counts the same errors**

This change fixes nondeterministic type-gate error counts caused by basedpyright silently clearing its type cache mid-run when memory usage crossed a threshold, which could make identical commits report different error counts across grading attempts. Now `type_gate.measure` splits sources into balanced batches of at most 1000 files per checker process, sums diagnostics across all runs, and rejects any measurement where a checker process's peak memory reached the empirically determined cache-clearing threshold, ensuring grading and `--write` always see stable, repeatable counts.

## v2.17.983 · 2026-11-18

### 2026-11-17 · 5c6db6a990b0 · #11544 · @nestorcolt

**Cap the packaged toolbelt rule at 2000 characters**

This change shrinks the always-loaded `agentihooks-toolbelt.md` rule from 32,816 to 1,579 characters, cutting what every session pays upfront. The bulk of the content—the full trigger-to-command reference—moves verbatim into a new `agentihooks-toolbelt` skill that loads only on demand, while the rule keeps just the six pinned always-on directives and a pointer to the skill. A new test enforces a 2,000-character cap on the rule going forward, and existing tests were updated to read from the skill where relevant content moved, with their assertions unchanged. This reduces per-session overhead without losing any information.

## v2.17.982 · 2026-11-17

### 2026-11-17 · 90a4161d7d19 · #11811 · @nestorcolt

**Compose stack keeps its own bus whatever shell runs compose**

This change makes the Compose swarm stack always use its own NATS bus, controlled only by the stack's own `SWARM_BUS`/`SWARM_BUS_URL` settings, and stops it from picking up `AGENTIHOOKS_BUS`/`AGENTIHOOKS_BUS_URL` from whatever agent shell happens to run `swarm init`. Previously, shells exporting Anton bus credentials caused the controller to connect to the wrong NATS address without a credential, producing repeated `Authorization Violation` crashes and 404 restarts. With the fix, the controller reliably connects to its own `nats://nats:4222`, confirmed stable over a 30-minute soak with zero restarts and continuous scheduler writes.

### 2026-11-17 · 090ab59a7974 · #11815 · @agenticore-app

**Announce the protected grader blob that admits a one download test summary**

This change registers a new accepted blob hash in `tests/registry/FROZEN_GATES.json` for `scripts/gate_protected.py`, corresponding to a grader variant that lets the `test-summary` job fetch all reports in a single download step instead of two, while still permitting the existing two-download approach. It introduces no behavioral change on its own, but it must land first so the upcoming grader update it admits can merge safely without failing the registry gate.

## v2.17.980 · 2026-11-17

### 2026-11-17 · a452ffe5b0bb · #11800 · @agenticore-app

**Install the events smoke dependencies offline from the runner wheelhouse**

The events launch smoke job now installs its dependencies offline from the runner wheelhouse first, matching how the unit test shards already work, instead of always hitting the package index. Previously, on wheelhouse-backed runners the index install could stall downloading large wheels and get cancelled at the ten-minute job limit; offline installs instead finish in seconds. Runners without a wheelhouse, such as those for forks or untrusted pull requests, still fall back to the retried index install, so correctness is preserved while typical runs become dramatically faster and more reliable.

## v2.17.978 · 2026-11-17

### 2026-11-17 · a2cc75fc5a60 · #11794 · @nestorcolt

**Keep a proof swarm master on its scratch Redis through agentihooks claude**

This fixes a bug where forcing a master up on a scratch proof swarm could start two masters bound to different Redis instances, because `agentihooks claude` overwrote the launcher's scratch Redis URL with the shared swarm Redis from env files before routing. Now `scripts.runtime_env.shell_kept` preserves the shell's scratch Redis setting specifically for proof swarms that exported one at launch, while live swarm sessions and all other env file values still behave as before.

## v2.17.975 · 2026-11-17

### 2026-11-17 · ff1f8f1cf684 · #11503 · @agenticore-app

**Re-mint the root hive bus credential when the member grant changes**

This change fixes the bug where a root hive bus credential minted before a grant update kept silently failing stop passes with permissions violations until someone manually re-ran hive root-bus. Now hive run checks the stored credential's publish and subscribe permissions against what a fresh mint would grant for the current swarms, and automatically re-mints through the existing write path when they differ, logging either a re-mint or a kept decision to the journal. This removes the need for manual intervention after member grant changes and makes root hive restarts self-healing with visible, auditable outcomes.

## v2.17.974 · 2026-11-17

### 2026-11-17 · fffde5564802 · #11778 · @nestorcolt

**Mutation stats seed harvest retries one failed artifact download**

This change makes the mutation-stats-seed harvest resilient to a single flaky gh download: when fetching a mutation-test-stats-cache artifact fails, it now retries up to three more times with 5, 10, and 20 second waits, each capped at the seed's deadline, before giving up with a clear error naming the artifact, its id, and gh's last message. Timeouts and the pull request, run, and artifact listing calls remain unretried, so existing budget-skip behavior is unchanged. This fixes a real incident where one transient gh exit 1 on a valid, unexpired artifact crashed the harvest and stalled promotion for thirty minutes.

### 2026-11-17 · 15272385078f · #11768 · @agenticore-app

**The agentihooks uv tool install carries the nats extra**

This change fixes a three-hour outage where the agentihooks uv tool venv was rebuilt without the nats extra, causing ModuleNotFoundError crashes whenever AGENTIHOOKS_BUS=nats. Both install paths—`scripts.install._install_cli_tool` and `scripts.updater.upgrade_command("uv-tool")`—now explicitly install with the `[nats]` extra. A new Semgrep incident rule catches any future `uv tool install` command missing `[nats]` or `[all]`, and all install docs and quick-start guides across the repo now reference the correct extra-qualified install command, preventing recurrence.

### 2026-11-17 · 5f9e01207cdb · #11743 · @agenticore-app

**A forced front door master takes a slot when no account has a free seat**

This change fixes master selection so a forced front door master can still claim a slot when every Claude account is drained or full, rather than waiting indefinitely because the selection logic only kept accounts with free seats and discarded all other hive slots. Accounts with a genuinely free seat are still chosen first, and an unforced master still waits as before. A drained account's launch order now correctly uses the slot cap its hive advertises. This closes a real deadlock scenario proven in #11738, with new tests and a Semgrep rule guarding against the filter regressing.

### 2026-11-17 · 97d0fe379e17 · #11786 · @nestorcolt

**Load the hub lifecycle and swarm cli before the master critical fixture patches LedgerClient**

This change fixes a flaky test failure where modules that lazily bind `LedgerClient` at import time (`scripts.hub.lifecycle` via `scripts.hub.reconciler`, and `scripts.swarm.queue_priority` via `scripts.swarm.cli`) could be first imported inside an xdist worker after the `watched` fixture had already patched `LedgerClient` with a lambda, causing a `TypeError` since `LedgerClient | None` can't be evaluated against a function. By eagerly importing `scripts.swarm.cli` and `scripts.hub.lifecycle` at the top of the test module, every worker binds the real `LedgerClient` class before any fixture patches it, preventing the type error and the resulting test failures seen in merge group runs.

## v2.17.972 · 2026-11-17

### 2026-11-17 · 3948b5ec285a · #11755 · @agenticore-app

**Take the ledger writer lock exclusive in the bin tidy only when something is due**

This change fixes a contention problem where the periodic ledger bin tidy (run every 2 seconds) was grabbing the global writer lock exclusively just to check if anything needed cleaning up, even when nothing was due. Live monitoring showed this idle check regularly blocked real writers for seconds at a time, with some writes delayed over 9 seconds waiting behind it. Now the tidy first reads a lightweight snapshot without taking any lock, and only escalates to the exclusive lock when there's actually an expired or due ledger to process, cutting needless contention on every write across the system.

### 2026-11-17 · 222ca85bf88d · #11741 · @agenticore-app

**Panic holds only its own swarm and never blocks other swarms or unbound sessions**

Panic now scopes strictly to the swarm that triggered it: state, error/pass counters, cancel throttle and fix cache are keyed by swarm slug, so blocker_window, push, rerun, dispatch, deploy and the cancel sweep only affect sessions and runs belonging to that swarm, leaving other swarms, unbound sessions and dev branches free to continue. Previously a panic could freeze or cancel work across the whole fleet; a legacy fleet-key migration and new regression tests, feature-map entry and semgrep rule guard against that recurring.

### 2026-11-17 · b22015c7124f · #11742 · @agenticore-app

**Promotion master drill forces a login successor into an emptied front door seat**

This change adds an automated master drill that retires the front door master of a scratch proof swarm and verifies the night watch promotes a successor onto the claude.ai login within thirty minutes, surfacing the outcome as a stored record with retirement, timing, route, and recovery status. It ships as a new CLI command and a compose-based smoke test wired into the promotion pipeline, so regressions in master seat recovery are caught automatically before release rather than discovered live, closing out another seam of the master seat refill effort.

## v2.17.971 · 2026-11-17

### 2026-11-17 · 6f839f501806 · #11771 · @nestorcolt

**Promotion fails at once when a job of its own graded run finished red**

This change fixes `snapshotGradeComplete` in `.github/scripts/promote.cjs` so that when a job in the triggering run itself finishes with a conclusion other than success or skipped, promotion fails immediately and names the offending job and conclusion, rather than silently polling every five seconds until the thirty minute deadline expires. The outcome is unchanged—such runs never promote—but failures now surface in seconds instead of up to thirty minutes, and the `release-version` concurrency lock releases immediately, letting the next dev head start promotion sooner instead of being blocked behind a doomed wait.

### 2026-11-17 · 37d9726252a5 · #11756 · @agenticore-app

**Let the protected grader accept ledger load on pull requests that change the ledger server**

This change updates the required-checks grader so that pull requests touching the ledger server must also pass a "ledger-load" check, by extending `ci_reuse.ledger_required` to append that requirement when selection marks a ledger change, while leaving merge-group and push grading untouched. The protected grader is updated to accept this new rendering and the corresponding `ledger` selection output. It is validated with red-then-green test runs and three review rounds, and doubles accepted renderings, roughly doubling grading time for the combination the Tests workflow uses, though results are cached per process.

## v2.17.970 · 2026-11-17

### 2026-11-17 · 387cfd648df0 · #11688 · @agenticore-app

**A forced master start is never refused by a quota floor**

This change ensures that forcing a master start, whether via `master up --forced` or the night watch's automatic front door respawn, can never be blocked by quota floor logic. It threads a `forced` flag through the task, placement, hive selection, spawn, and claude ai launch paths so that session caps, account holds, and full-capacity refusals are bypassed, falling back to a token-based login when needed. This matters because previously a legitimate forced restart could silently fail due to quota checks meant for normal launches, leaving the front door master down when operators or automated watchdogs explicitly needed it back up.

## v2.17.968 · 2026-11-17

### 2026-11-17 · 16d74059273a · #11764 · @agenticore-app

**Announce the protected grader blobs that accept ledger load on ledger server pull requests**

This change pre-registers two new blob hashes for `scripts/ci_reuse.py` and `scripts/gate_protected.py` in `tests/registry/FROZEN_GATES.json`, ahead of #11756 landing. The protected grader rejects any pull request that changes a frozen file to an unlisted blob, or that touches both the registry and a frozen file at once, so this announcement must merge first to let #11756's Gate Protected checks and registry tests pass cleanly.

### 2026-11-17 · a5a2368228c2 · #11682 · @agenticore-app

**Keep every master placement refusal with its reason and time**

This change adds persistent tracking of why each master placement attempt was refused, storing reason, first/latest time, and pass count per seat in Redis, so operators can see exactly why a seat stays unfilled instead of losing that information to stdout or deleted status rows. Master down notices, the empty master seat finding, and `agentihooks swarm status` now report each seat's latest refusal with its age, while pruning only clears master wait rows once stale, preventing false missing-hive alerts and silent data loss during outages like the November 17 front door placement failures.

### 2026-11-17 · 3192757f158c · #11746 · @agenticore-app

**A forced front door master passes a refused hive launch slot reservation**

This change fixes a bug where a forced master login on a hive token slot that was already full or capped at zero would be wrongly rejected with "account reservation is full," leaving the master seat empty. `HiveLaunch.send_order` now skips the refusal check when the task is forced, deferring the slot accounting until `HiveLaunch.complete` acknowledges with the slot name, at which point the reservation is properly recorded. This ensures forced masters can always claim their seat, while unforced requests still correctly respect capacity limits.

### 2026-11-17 · e081f495fe5f · #11686 · @agenticore-app

**Master route label follows the route the master really landed on**

This change fixes the master route label shown in balance and on the master card so it reflects the route the master process actually landed on, rather than defaulting to a stale or incorrect value. It tightens how writers record route kind, account, and placement during tick recovery and take-master, restricts token fallback display to cases where claude ai login was actually desired, and ensures only live, acting front-door masters contribute their route to the balance view. Five new feature-map guards and a Semgrep rule prevent regressions where recovery logic silently drops the real route.

## v2.17.967 · 2026-11-17

### 2026-11-17 · 83fab3803c73 · #11704 · @agenticore-app

**Panic sweep spares every open promotion and crew fixer branch without a master call**

During a panic hold, the CI cancel sweep was killing branches for open promotion and crew fixer tasks whenever the swarm had no master registered, even though those runs were legitimate fixes in progress. This change has each tick pass record every open fixer's branch (claim, repo branch, and worktree branch) to Redis with a fifteen-minute expiry, and feeds those links into cancel_runs so the sweep spares them alongside registered fixes. It closes a real incident where fixer PRs lost their runs mid-fix while waiting unanswered on an empty master seat.

## v2.17.965 · 2026-11-17

### 2026-11-17 · bedb09d6bbc1 · #11678 · @nestorcolt

**Master seat refill and claude.ai login launch proven by deployed-shape tests**

This change adds deployed-shape tests that catch the master seat refill and claude.ai login outage seen on 17 November, when the front door seat sat empty for hours despite forty green feature-map entries. It makes night watch enforcement the default so an empty seat respawns and alerts rather than just logging, and adds coverage for the login launch chain and refill through the pod controller's fleet accounts and quota rows. These guards would have failed on the day of the incident, closing the gap that let the underlying bug (fixed separately) go undetected.

### 2026-11-17 · 96a53d47501c · #11690 · @nestorcolt

**No service starts agentihooks by bare name: bundle refresh, linked profiles, claim watch**

This change fixes four places that launched the agentihooks tool by its bare command name—hive's bundle refresh, linked profiles install, claim watch in the agent hook, and the quota prober's Claude check—which silently failed under systemd's default PATH, the same defect that caused the earlier master outage. They now invoke it as `sys.executable -P -m scripts.install ...`, matching the pattern already used elsewhere, so these services resolve the command reliably regardless of PATH. The prober's Claude check also now prioritizes the user bin and interpreter folders on PATH. A Semgrep rule guards against this bare-name pattern reappearing.

## v2.17.963 · 2026-11-17

### 2026-11-17 · 95405e26e12c · #11708 · @agenticore-app

**Chart graders render a chart's required values under every render**

This change teaches the chart test graders (chart_timers.py and chart_pod_templates.py) to treat a chart's ci/required-values.yaml as a base layer: if present, it's merged into every render—including the bare-defaults render—instead of being tested alone as a standalone values file. Charts lacking that file render exactly as before. This matters because it prepares for the swarm chart's upcoming controller guard, which will require the shared ledger database values to render at all; the graders now learn to always supply required values before that guard lands, avoiding false failures.

## v2.17.962 · 2026-11-17

### 2026-11-17 · d588a83a764d · #11699 · @nestorcolt

**Anchor the pull request quiet hold at the last pull request change**

The select job's quiet hold was computing its deadline from when its own shell started rather than from the pull request's actual last change, so every run waited the full configured quiet window regardless of how much time had already passed since the update—needlessly delaying downstream jobs that depend on select. This fix anchors the hold to `github.event.pull_request.updated_at`, waiting only the remaining time in the window, reading the head once, never exceeding the window, and still skipping entirely when the window is zero, while rejecting empty or malformed timestamps.

## v2.17.958 · 2026-11-17

### 2026-11-17 · d796e1b488d6 · #11650 · @nestorcolt

**Pin the pretend version on both hierarchy CPU proof installs**

This change sets a pinned SETUPTOOLS_SCM_PRETEND_VERSION on the shared dependency install step for both the hierarchy-cpu load and hierarchy jobs, so the editable install skips setuptools_scm's git version-detection commands entirely. Those git calls had a 40 second subprocess timeout and had already hit it twice in four hours on anton-oss-batch runners, failing jobs before any probe or gate ran. Since no probe, gate, or ledger server reads the distribution version and both sides share one install, pinning it removes the flaky failure without affecting measurements, matching the same fix already applied to ledger-load and writer-lock.

## v2.17.957 · 2026-11-17

### 2026-11-16 · 9239e78e7ed3 · #11637 · @agenticore-app

**Roll the swarm hub out by taking an old pod out first**

When the hub Deployment has two or more replicas, it now rolls out by removing one old pod and starting its replacement before touching the next, instead of surging a third pod first. This matters because raising the hub's memory request (antoncore#1796) closes k8s-worker-1 to hubs, leaving little spare CPU on the remaining nodes; a surge pod could sit Pending for long stretches, stalling rollouts. With a single replica the chart still uses the default surge strategy so the only hub is never taken down. A new chart test enforces this behavior.

### 2026-11-16 · c222feb44320 · #11639 · @nestorcolt

**Give the run wait timer test thirty seconds to reach the snapshot step**

This change raises the timeout in `test_the_wait_timer_ends_a_run_wait_while_the_tick_snapshot_is_blocked` from 5 to 30 seconds, matching the bound already used in sibling tick-thread tests. The old 5-second wait was too tight under real-world CPU slowdown, causing the test to flake on CI (observed 7.17s to reach the snapshot step despite a 60s critical-lane deadline). The assertion logic itself is unchanged; this only widens the margin so legitimate slow passes don't fail spuriously.

## v2.17.955 · 2026-11-16

### 2026-11-16 · 8c4dbb4e9608 · #11631 · @agenticore-app

**A standby controller replica stands by through a Redis outage**

This change fixes a bug where a standby controller crashed on any Redis error instead of waiting it out, which could leave the cluster with no leader at all during an outage: a restarted replica also failed again at container start because the credential step had no retry against Redis. Now `controller._lead` logs and retries Redis errors while standing by, `main` tolerates a refused lock release at shutdown, and `hive controller --holder` retries its credential check within the controller's grace window, so a standby rides out a Redis outage instead of crash-looping.

## v2.17.953 · 2026-11-16

### 2026-11-16 · c3ba8940d67d · #11619 · @agenticore-app

**Reuse the runner Semgrep and bound the install in the Semgrep feature job**

The feature-tests Semgrep job now reuses the scan job's version-check logic instead of unconditionally pip-installing Semgrep 1.177.0 on every run. Since the runner image already ships that version, the install step typically skips pip entirely, cutting the step from 22-42 seconds down to 2-11 seconds. The install step also now has a 2 minute timeout, well under the job's 5 minute limit, so a stalled download fails fast with a clear error instead of silently hanging until the whole job times out and turns the pull request red.

## v2.17.949 · 2026-11-16

### 2026-11-16 · 30277210e1c9 · #11584 · @agenticore-app

**Ask again after an activity question closes unanswered; fresh refs for master backstops and retire asks**

This change fixes a bug where several automated swarm messages—activity check questions, master backstops, and retire handoff asks—reused the same reference ID across sends. Because the inbox marks any later message with an already-seen ref as closed, this caused recipients to silently stop receiving these notices after the first send, including cases where an activity question closed without being answered. Each send now gets a unique, time-stamped ref, so follow-up questions and alerts are properly delivered. A Semgrep rule and regression tests were added to catch this class of bug going forward.

## v2.17.947 · 2026-11-16

### 2026-11-16 · 87aecfa3d041 · #11554 · @nestorcolt

**Shut only the steps that need a raising tick step**

Previously, one raising tick step would halt the entire pass, causing every later step to be skipped even when unrelated—this is how an inbox exits-sweep NamingError on 16 November left reap and tick master resting in 66 straight passes and stalled a master handoff. This change makes a raising step shut only itself and the steps that genuinely depend on it, tracking the first exception and its dependents through hold and fell, while every independent step still runs; the pass still ends failed on that first exception. Regression tests, a Semgrep rule and a feature map entry guard the behavior.

### 2026-11-16 · 9922fa536ab4 · #11564 · @agenticore-app

**Hold a raising intent check to the end of its tick pass**

This fix stops a raising intent check from derailing the rest of a tick pass. Previously, the wrapper relay hook raised immediately on an intent failure, with no handler to catch it, causing the scheduler to cancel every other pending step in that pass—even ones unrelated to the intent verdict, like outbox migration, page relay, and quiet pass. Now the hook simply defers to the pass end, where the held failure is raised and reported as before, letting all independent steps run to completion while still correctly marking the pass as failed.

## v2.17.946 · 2026-11-16

### 2026-11-16 · 7e3d73afd9fc · #11572 · @agenticore-app

**The hub shared ledger copy fetches only for a newer revision and no reader changes its rows**

This fixes a bug in the hub's shared ledger cache where a reader holding an older revision could trigger an unnecessary refetch and, worse, could have its own task-row edits leak into the shared copy used by other readers. Now the revision check happens inside the swarm lock so each reader sees a consistent snapshot, fetching only when genuinely newer, and every caller gets its own shallow row copy so admission's row updates never bleed into readiness or preemption. This removes redundant ledger fetches and a subtle shared-state corruption risk.

## v2.17.942 · 2026-11-16

### 2026-11-16 · 3aef44200190 · #11552 · @nestorcolt

**Move every artifact download to download artifact 8.0.2**

This change replaces every `actions/download-artifact@v4` reference (111 `uses` lines across workflows, the retry-download and await-download actions, and the reviewed summary steps) with `@v8.0.2`, because v4.3.0's stall timer destroys a stalled blob stream without rejecting the download promise, letting steps exit 0 with a partial file; v8.0.2 bundles an artifact client that properly retries and fails on digest mismatch. A new test walks all workflow and action files to catch any leftover `@v4` pins. This depends on two prior merges (#11549, #11546) for the grader to accept the summary, so Gate Protected stays red until those land first.

## v2.17.941 · 2026-11-16

### 2026-11-16 · 5809af1b8b86 · #11546 · @nestorcolt

**Let the protected grader accept the test summary on download artifact 8.0.2**

This change updates the protected grader so it accepts the test-summary job when it matches either `actions/download-artifact@v4` or `@v8.0.2`, instead of only v4, by building the reviewed summary once per entry in `SUMMARY_DOWNLOADS`. This lets pull requests already migrated to v8.0.2 pass review while open pull requests still on v4 continue passing too; mixed releases, `v8`, `main`, and other actions remain refused. It must merge after the frozen-gate announcement PR and before the workflow-move PR, since `gate_protected.py` is frozen and its new blob hash needs registering first.

## v2.17.940 · 2026-11-16

### 2026-11-16 · 53e910a210ea · #11540 · @nestorcolt

**Leave never launched lives out of the admission branch heads query**

`RedisStore.earlier_lives` now skips history rows for agents retired while still `starting` with no pane, since those lives never launched anything and never pushed a branch. Previously every such row still added a branch to admission's GitHub GraphQL branch heads query, and a task whose only earlier lives never launched ran the query needlessly, costing up to 1733 ms of a 1790 ms admission tail. Rows that launched, reached any other state, or carry no state are still kept, so no life that actually ran is ever dropped.

## v2.17.938 · 2026-11-16

### 2026-11-16 · 0d56f1fee4c5 · #11553 · @agenticore-app

**Restore a queue shard durations or flakes download again when it ends before finishing**

This change extends the fix already applied to coverage restores so that a queue shard's durations and flakes artifact downloads are retried and verified the same way: if the first download attempt ends without setting its download-path output, a second "restore again" step runs, and a follow-up check step fails the job if that retry also ends unfinished. This closes a gap where a torn durations.json or flakes.jsonl could silently pass the step and break downstream jobs like test-summary, refresh-durations, and flaky test recording, matching the protection coverage restores already had.

## v2.17.936 · 2026-11-16

### 2026-11-16 · 78abc135d0b3 · #11535 · @nestorcolt

**Restore a queue shard coverage download again when it ends before finishing**

This change fixes a silent failure where the "Restore queue shard coverage" step could exit successfully even though its download never actually completed, leaving partial coverage files that got re-published as if valid, which broke the sonar coverage merge. Now, if neither restore attempt sets `download-path`, the workflow retries the download once more and fails the job if that also leaves no `download-path`, catching the stalled-download case that the existing failure-only retry missed. Tests were updated to pin the new steps and verify the fix.

## v2.17.931 · 2026-11-16

### 2026-11-16 · 3b0a9616373c · #11423 · @agenticore-app

**Ledger Stats show the lab verdict cache hit ratio per class**

The ledger Stats page now shows the CI lab's verdict cache hit ratio for each scheduling class alongside existing pending, wait, and lookup counts, pulling the figure from the stored lab capacity document and falling back to "no cache lookups" when absent. Each Lab row segment wraps cleanly at its separator and truncates with a title tooltip when too wide for its column. This gives the operator visibility into cache effectiveness per class, which matters as the lab's verdicts become authoritative and cache performance affects wait times and routing decisions during the shadow and cutover phase.

### 2026-11-16 · 6ba792fc0ac1 · #11483 · @agenticore-app

**Fail the artifact sanity step when the grader copy lacks the pages option**

The Artifact sanity checks lint step now fails closed: if the protected grader copy of artifact_sanity.py is missing or lacks the --pages option (added on dev in #11372), it prints an ::error:: line and exits 1 without ever running the head checker, matching the pattern used by the Hold the mapped feature tests step. Tests cover both the missing-option and missing-file cases, and the existing grader-with-option test's output assertion is preserved exactly, closing #11480.

## v2.17.928 · 2026-11-16

### 2026-11-16 · 206ee495f2cc · #11335 · @agenticore-app

**Delete the branch mutation preflight**

This change removes the branch mutation preflight workflow entirely, since the pull request Tests run is now the sole source of mutation testing. It drops the preflight job, the reuse logic that waited on earlier preflight reports, the token-minting and kill-memory-seeding steps tied to it, and the now-orphaned reuse.py module and preflight stats scripts. Kill memory for mutation stats now comes from this pull request's own Tests cache instead. The result is simpler CI with no cross-run waiting, and preflight runner minutes per merged pull request drop from 127 to zero.

## v2.17.927 · 2026-11-16

### 2026-11-16 · 2be57e9d9b6f · #11474 · @agenticore-app

**Announce the protected grader blob that accepts collected mutation stats on the dateless grader**

This change registers the new grader blob hash from PR #11393 into the frozen registry gate so the dateless grader can accept collected mutation stats without being rejected as an unrecognized artifact. Since the underlying grader was recently modified by dev, its blob fingerprint changed; without announcing the new hash, the protected gate would block legitimate updates. This two-line addition keeps the grader registry in sync with the latest accepted code, closing out the follow-up tracked in #11386.

## v2.17.926 · 2026-11-16

### 2026-11-16 · 61a7e07aa532 · #11401 · @nestorcolt

**Hub admission: name each step's elapsed milliseconds in the late line**

This change breaks down the hub's slow-admission log line into named per-step timings instead of a single total, using a `_StepTimer` that records elapsed milliseconds between marks across the admission path: release check, held lookup, stopped check, readiness snapshot, withdrawal, placement, claim cap, hive turn, hive cap, Redis claim, seat choice, execution start, and ledger write. Each step appears as `step=ms` appended to the existing late-admission line, so when admission is slow (as on 13 November, ~21s), you can see exactly which step is responsible rather than only knowing the total elapsed time.

## v2.17.922 · 2026-11-16

### 2026-11-16 · e5da92ad7b75 · #11453 · @agenticore-app

**Admit lost tests through local reads, generated ids and signed retirements**

This change gives the test-count floor three narrow, honest ways to excuse tests lost since PR #11335 removed the branch mutation preflight, instead of padding numbers: it recognizes local variable reads resolved to a single binding, follows renamed or deleted files through parametrized test ids using path or extension matching, and accepts explicitly signed retirement files naming a node id with a Standards reviewer and a stated reason. Every other lost test still fails the count, and a new CLI command writes signed retirements so none slip through unreviewed, letting #11335 merge cleanly once this lands.

## v2.17.921 · 2026-11-16

### 2026-11-16 · 95becdd1ef4b · #11457 · @agenticore-app

**Start fleet red notice with its group, not after the spawn chain**

This change fixes `fleet red notice` so it depends on `RESUMED` instead of `SPAWN_NEEDS`, letting it start with its group rather than waiting for the spawn chain to finish. Previously it became ready only 36.7 to 56.9 seconds into slow passes, leaving too little time for its 22 to 31 second live listing before the 59 second deadline, causing repeated cuts that dropped the listing save and forced every later pass to list live again. Starting earlier avoids this cascade. A regression test and Semgrep rule now guard against future slow-write steps being placed after the spawn chain.

### 2026-11-16 · 763b57ac2c52 · #11431 · @agenticore-app

**Grade authoritative pull request gates from the lab verdict**

This change introduces a `lab-verdict` job that, on pull requests, reads authority flags from the base branch's `delivery.yaml` so a head can never widen which gates the lab controls, then polls the head's lab check runs from a trusted App token to decide pass or fail, treating any missing or pending verdict at the deadline as failure. Every lab-eligible gate job now skips when the lab is authoritative for it, and `Gate — Required` depends on this job with its steps rendered through the already-approved `ci_reuse.lab_verdict` helper, making lab verdicts safely authoritative without touching the grader.

## v2.17.919 · 2026-11-16

### 2026-11-16 · 455f17ca0047 · #11447 · @agenticore-app

**Announce the protected grader blob that pins the gate job names**

This change adds a new entry to `tests/registry/FROZEN_GATES.json`, registering the hash of the updated `scripts/gate_protected.py` grader script at the top of its list. This announcement is required so that the follow-up change in #11446, which pins the gate job names ahead of the queue needs inventory check, is allowed to modify the frozen protected grader without tripping the freeze check, since that run previously failed with an unexpected empty needs list.

## v2.17.918 · 2026-11-16

### 2026-11-16 · a5b80e163423 · #11442 · @agenticore-app

**Announce the protected grader blob that pins the lab verdict job and gate conditions**

This change registers the exact blob hash of `scripts/gate_protected.py` from #11440 with the frozen gate registry, formally pinning the lab verdict job and gate job conditions used by Gate Protected. Because the registry only accepts changes to protected grading logic through this explicit announcement step, #11440 cannot pass Gate Protected until the registry approves this specific blob via its own pull request, ensuring the grader's integrity checks stay auditable and tamper-resistant as the lab takes over gating responsibilities from GitHub Actions.

## v2.17.916 · 2026-11-16

### 2026-11-16 · 493f847a2439 · #11428 · @agenticore-app

**Announce the lab-verdict need before its workflow job lands**

This change updates the protected grader's `normalize` function in `scripts.ci_gate_queue` to accept the reviewed needs inventory for `Gate — Required` both with and without `lab-verdict` included, while still rejecting any other unapproved additions. This paves the way for the upcoming lab-verdict workflow job (#11422), mirroring the precedent set for the typing job in #8921, so that dev's branch can land the new job without failing CI wiring checks, while keeping the gate strict against unannounced needs.

### 2026-11-16 · 9e3374d58977 · #11441 · @agenticore-app

**Announce the protected grader blobs that drop the date argument without touching bodies (Refs #11374)**

This change updates tests/registry/FROZEN_GATES.json to register two new accepted hashes for the frozen file scripts/gate_protected.py, anticipating an upcoming pull request (#11376) that drops an unused date argument from gate_protected.grade and adjusts the clock read in main. No functional code changes are made here; this purely pre-announces the expected blob hashes so the frozen-gate check stays green once #11376 merges afterward.

## v2.17.914 · 2026-11-16

### 2026-11-16 · 5854c0b8c565 · #11420 · @agenticore-app

**Install the unit test environment on a cache miss for reuse legs**

This fixes a bug where unit test legs that reuse queued results would skip the "Set up uv and Install dependencies" step whenever the venv cache missed, such as on the first push after midnight UTC when the cache key rolls over. Previously the install step was gated on queue-reuse status, so reuse legs with a cache miss ran coverage against a bare environment and failed with ModuleNotFoundError. Now the install step runs on any cache miss regardless of reuse status, keeping unit legs and the shard check green.

### 2026-11-16 · 5f9e8b93fa25 · #11421 · @agenticore-app

**Announce the protected grader blob that accepts collected mutation stats**

This change registers the protected grader blob (gate_protected.py, hash 38e54a849) in the frozen registry, enabling it to accept collected mutation stats. It is the grader counterpart to #11393, rebuilt on current dev after #11404 relocated accepted renderings into a cached helper, resolving the conflict that had stalled #11393 in the queue; ci_reuse.py’s existing announced blob (e18e4b34) is left untouched. This unblocks the plan-stats-and-refine task by satisfying its prerequisite of having the grader blob announced ahead of the grader variant landing.

## v2.17.913 · 2026-11-16

### 2026-11-16 · 0a4e7bc36894 · #11417 · @agenticore-app

**Admit a lost test whose deleted workflow is only partly kept in the head**

This change fixes the test count floor's logic for deleted workflow files: it previously refused to admit a lost test if any single run step from the deleted file survived anywhere in a head file, which meant `mutation-preflight.yml`'s deletion stayed blocked just because 16 of its 31 steps happened to overlap with `test.yml`. Now a deleted file only counts as "kept" when one head file contains its entire executable content, so partial overlaps are correctly admitted while true moves or copies still correctly stay red. This unblocks PR #11335 by bringing the floor back in sync after #11369.

## v2.17.912 · 2026-11-16

### 2026-11-16 · 4890f12636ea · #11319 · @agenticore-app

**Let the protected grader accept path-filtered branch lane and equivalence triggers**

This change updates the protected grader so it can recognize two new, narrower trigger forms without breaking older ones: a path-filtered branch-lanes workflow scoped to `.github/workflows/**`, and a path-filtered equivalence workflow scoped to the ledger package, its tests, and the workflow file. It also preserves lane trust when the equivalence workflow merely gains or drops that path filter, avoiding false demands for a shared lane group. This groundwork lets PR #11337 skip unnecessary runs while keeping the grader strict about any other trigger changes, with tests confirming old failures are now fixed and no regressions introduced.

### 2026-11-16 · 90e7d359d5b7 · #11403 · @agenticore-app

**Announce the protected grader blob that types the wiring configuration**

This change updates tests/registry/FROZEN_GATES.json to register blob d1be831a52a1 for the frozen gate scripts/gate_protected.py, in anticipation of pull request 11376, which removes the unused date parameter from gate_protected.grade and adds typing to its wiring configuration. No functional code changes are included here; this is purely a bookkeeping step to keep the frozen gate registry in sync once the upcoming grader change lands, avoiding a broken gate check in CI.

### 2026-11-15 · 368fac296429 · #11413 · @agenticore-app

**Move the dev push image and count workflows off the shared lane**

This change finishes moving count-record.yml and ci-lab-image.yml off the shared hosted lane for dev pushes, now that the branch lane grader accepts a per-branch concurrency group on dev. Both workflows switch to branch-scoped groups (count-record keeps queue max to still record every dev head; ci-lab-image uses queue single), their now-redundant hosted-lane exemptions are deleted from the grader tests, and the concurrency tests are updated to assert and accept the new form. Net effect: dev pushes of these two workflows no longer occupy one of the three shared lanes that branch proofs and dispatches wait on, freeing that capacity.

## v2.17.910 · 2026-11-15

### 2026-11-15 · 939218019074 · #11369 · @nestorcolt

**Admit a lost test when its file or import the head deletes**

This change teaches the test-count floor to correctly clear a lost test when its entire file vanished because the module it imports no longer exists, and to recognize GitHub Actions workflow YAML (not just JSON) as legitimate executable content a deleted test can be tied to. It closes two false-positive gaps found on live PRs, where 107 and 238 legitimately-deleted tests were being flagged as unexplained losses, while leaving unrelated cases—like a method removed from a module that otherwise survives—still correctly flagged as red.

## v2.17.904 · 2026-11-15

### 2026-11-15 · f28f173768ba · #11304 · @agenticore-app

**Report no process only for a validated agent no live hive lists**

This change stops the controller from falsely marking a validated agent as having no process when that agent is actually running live on another hive; previously, because the controller only scans its own host's processes, an idle agent waiting past its heartbeat window on a different hive got wrongly reported as dead and was retired by the tick's verify step. Now `HerdrRuntime.bindings` checks whether another hive's live report already lists the agent before writing that false "process: False" fact, so legitimately running cross-hive agents are no longer killed just for sitting idle locally.

## v2.17.903 · 2026-11-15

### 2026-11-15 · 87f6b2199e9b · #11296 · @agenticore-app

**Resend a refused hive stop on each reap pass until the hive takes it**

This fixes a bug where a hive stop refused by the bus after the store drops an agent was silently lost, leaving the execution running forever on its hive. Now a refused stop is recorded under the swarm's pending-stops hash and retried at the start of each agents reap pass until the hive accepts it or the execution ends; entries for executions the swarm still seats are discarded since the regular tick handles those. The change also tightens which call sites pass the store, reducing surviving mutants in review.

## v2.17.902 · 2026-11-15

### 2026-11-15 · b430b887b620 · #11293 · @nestorcolt

**Send the hive stop when verify retires an admitted agent for an account mismatch**

When observe verify retires a hub admitted agent whose hive flagged an account mismatch, tick now sends the execution.stop naming "mismatch" once the store accepts the drop, and when the agent can't be reached it retires through the stop path rather than leaving it dangling, matching how the idle case already behaves. This closes the second half of the retirement stop split: both mismatch and idle paths now share the same tested stop behavior, including the previously untested refused-drop case, so operators get consistent hive notifications regardless of why an admitted agent was retired.

## v2.17.901 · 2026-11-15

### 2026-11-15 · c1ab1f63d8d9 · #11211 · @agenticore-app

**Guard the tick free paths with legacy no stop tests and a hive stop Semgrep rule**

This change adds safety nets around the free-agent paths that previously could silently skip sending an execution stop. It introduces regression tests confirming that legacy agents freed via revoked, refused, or stuck reasons are retired without triggering a stop, and adds a Semgrep rule that flags any tick function retiring and dropping an agent with refund without routing through `_stop_hive`. Together these guard against reintroducing the earlier defect where hive stop was silently bypassed on these free paths.

## v2.17.900 · 2026-11-15

### 2026-11-15 · 1a5b5bb66ebf · #11291 · @agenticore-app

**Lock the events only engine against regression: source scan, wider Semgrep rule, tick no claim test**

This change adds regression guards ensuring the legacy tick launch path, removed in #11141, cannot silently return. A source scanner walks all scripts for forbidden `_spawn` definitions, spawn-related call/write steps, or `legacy`/`engine` mixing outside the one sanctioned spot; a widened Semgrep rule now catches direct spawn calls on runtime, router, or herdr receivers; and a new tick-pass test confirms a second pass makes no spawn call and leaves claims, ledger, and readiness untouched. Together these lock the events-only engine in place.

## v2.17.898 · 2026-11-15

### 2026-11-15 · db3a37b20379 · #11226 · @agenticore-app

**Clear the saved launch assignment on a durable start and keep the leaver's seat on every reclaim**

This change fixes two related seat-tracking bugs. First, when a task's `execution.started` event is recorded for a new life, the saved launch seat assignment is now cleared, so a missed or delayed launch report can no longer lock future lives into an outdated seat, model, or account. Second, whenever a leaver's task is reopened and reassigned (via the tick drop helper or stall watchdog), their seat is explicitly saved as the handoff seat, ensuring the replacement worker inherits that seat and its mail correctly. Tests, feature map entries, and a Semgrep rule guard against regressions.

## v2.17.897 · 2026-11-15

### 2026-11-15 · 12e4fe6592ee · #11288 · @agenticore-app

**Tick engine steps reference drops the removed spawn and preempt steps**

This updates the tick-engine-steps reference doc to match the live step registry, removing the spawn, preempt and spawn-due steps that were already deleted from the code in #11141. It corrects the floors, lanes, groups and placement tables, rewrites the spawn-prerequisites section around budgets.SPAWN_NEEDS and the forty-second bound, and fixes the WriteStep example and troubleshooting rows. The result is documentation that actually reflects what the registry holds on dev, verified against the generated step catalogue and docs sanity checks, so readers aren't misled by stale references to removed engine steps.

## v2.17.896 · 2026-11-15

### 2026-11-15 · 7df66604a400 · #11209 · @agenticore-app

**Retire hub admitted agents for account mismatch and idling**

This change extends retirement handling to hub admitted agents that were started under the hive, catching two failure modes previously unhandled by legacy spawn logic: an account mismatch detected via runtime bindings, and idling detected when an agent's pane is dead. In both cases the agent is now retired and its claim life refunded through the tick drop, closing a coverage gap between hub-admitted and legacy-spawned agents. The hive-side stop retry and kill logic for these retirements is deferred to a follow-up PR (#11250) due to mutation budget limits, and broader nats/Redis smoke testing and outage-hold coverage remain open follow-ups.

## v2.17.892 · 2026-11-14

### 2026-11-14 · 12eef2cef6aa · #11208 · @nestorcolt

**Profile render never links the login credentials file into worker homes**

This fixes a regression where rendered Claude profile homes failed to link the shared `.credentials.json` file, leaving engineer, ci, and planner worker sessions unable to read or inherit the master Claude login. The render logic now links the credentials file for the master profile chain only, while `_claude_fresh` correctly detects staleness and worker renders clean up links from older homes before collection. Tests and a new Semgrep incident rule guard against this regressing again, ensuring workers reliably get a valid login without touching the master's private credentials.

## v2.17.890 · 2026-11-14

### 2026-11-14 · c079742f3d2e · #11214 · @agenticore-app

**Quiet gate measures a resumed worker from its launch**

This fix corrects the quiet claim gate so it measures idle time from a worker's most recent launch, not just its original start. Previously, a dead pane resumed via `dead_resume.reopen` kept its original `started_at` while only updating `launched_at`, so if more than thirty minutes had passed since its last progress signal, it was wrongly flagged quiet, blocking tool calls and triggering stale claim findings. Now `last_signal` also considers `launched_at`, leaving never-resumed agents unaffected while correctly tracking resumed ones.

## v2.17.889 · 2026-11-14

### 2026-11-14 · 0b33b2dbcd45 · #11242 · @agenticore-app

**Measure a resumed owner's stall grace from its launch**

This fixes a bug where resuming a stalled owner on a red, green, or unmergeable pull request caused its grace period to still be measured from the owner's original start time rather than its resume, so the owner was retired and its task reopened on the very next tick after resuming. The judged step now floors the grace period at the later of the owner's start or launch time, so a resumed owner correctly gets the full grace limit measured from its launch, while an owner that was never resumed behaves exactly as before.

## v2.17.884 · 2026-11-14

### 2026-11-14 · cfb94e621454 · #11180 · @agenticore-app

**Events engine starts a launch check when a hive reports a launch**

Under the events engine, workers that never properly joined their seat or launched with the wrong profile, base, or overlay were never retired or relaunched, because no path triggered the launch check that the legacy place step normally provides. This change makes Admission.launched start that check when a hive reports a launch decision differing from the agent's record, allowing relaunch, while ignoring repeat reports from republished claims and refused reports. Hives that never report their join are now correctly judged as missed and retired, closing a real gap in worker health enforcement for events-based deployments.

## v2.17.883 · 2026-11-14

### 2026-11-14 · ad199ea068e3 · #11174 · @agenticore-app

**Move claim cap tests to hub admission and map legacy spawn launch tests**

This change retires ten legacy tick-spawn tests for claim caps, launch budget, pool, steering, and capacity, replacing them with equivalent coverage in the new hub admission test suite so removing the legacy spawn step won't silently break untracked assertions. Tests without an events counterpart are kept in place and remapped under explicit retiring coverage entries per prior agreement, and the swarm-claim-lives coverage entry is dropped since no remaining test reaches the legacy spawn path. This keeps the coverage map consistent and prevents unannounced regressions as the legacy spawn code is phased out.

## v2.17.882 · 2026-11-14

### 2026-11-14 · 808f873261ab · #11160 · @agenticore-app

**Seat test agents through hub admission instead of swarm start**

This change replaces the heavyweight `swarm start` flow in test setup with a direct `seat_agent` helper that drives agent admission and launch acknowledgement straight through the `Admission` API, skipping tick passes and runtime spawning. The `test_block_gate` and `test_block_push` fixtures now use this seam, with new tests confirming the seated agent record's contract. This makes test setup faster and more deterministic while still exercising the real admission path, reducing flakiness and runtime overhead without changing any existing assertions.

## v2.17.880 · 2026-11-14

### 2026-11-14 · fbfbbb52f00c · #11139 · @nestorcolt

**Events admission claims carry reclaim, workspace, protected branch clear, lane kind, overlaps and group**

This change brings the events hub's admission claim up to parity with what the legacy place prepare used to set, so tasks admitted through the hub now carry reclaim resolution, workspace folder naming, cleared protected branches, lane kind defaults, overlaps and group data. Since the hub has no checkout, branch heads are read remotely via a time-bounded GitHub call that degrades gracefully to "unknown" rather than stalling admission. It also deliberately changes continuation ordering so a cleared protected branch now continues from an earlier life's branch instead of the stale protected one, closing a gap from the legacy behavior.

## v2.17.879 · 2026-11-14

### 2026-11-14 · 450e2bde4d4a · #11149 · @agenticore-app

**Prove pane evidence and exits sweeps on an events engine swarm**

This PR adds regression coverage proving the pane evidence and exits sweeps still work correctly on the events-only engine, ahead of removing the legacy launch engine. It seats agents the same way the events path does (via `next_name`, `start_execution`, and an `execution.started` event) rather than the legacy tick spawn, then verifies both the dead-pane case (incident saved, execution exited, agent dropped, task reopened, slot returned, mail moved) and the live-agent case (nothing touched). This closes a gap that would otherwise let the legacy removal silently break sweep behavior.

## v2.17.878 · 2026-11-14

### 2026-11-14 · 9cf5fabefd00 · #11145 · @agenticore-app

**Keep rows when the engine migration skips and drop the Doctor's stuck launch rows**

This fixes the engine migration so a refused config update is correctly reported as skipped while preserving all its rows, instead of silently succeeding and losing data. Separately, for idle swarms with no live agents, it now drops only the stuck "acknowledging"/"launching" launch rows (reporting the count), leaving started, failed, waiting, and pending rows intact since those still feed claim caps and live counts. This stops the Doctor's stuck launches from endlessly reporting as unchanged.

## v2.17.876 · 2026-11-14

### 2026-11-14 · d8b7eae05db7 · #11138 · @nestorcolt

**Events admission carries the handoff document and transfer attach to a successor**

This change updates the events hub admission claim so it attaches any pending handoff transfer left by a predecessor (from a recycle handoff or a stopping hive's recovery handoff) to the newly admitted successor and seat, mirroring legacy place-prepare behavior, so conversations resume properly across handoffs. If the attach is refused due to a concurrent write, the claim, agent, pending life and ledger row are cleanly released. Reopen and late admission paths now correctly detach the transfer for the next successor, preventing stale or duplicate transfer bindings, with new tests and a semgrep rule guarding against future regressions.

## v2.17.872 · 2026-11-14

### 2026-11-14 · 4ff3b4902c47 · #11115 · @nestorcolt

**Reopen claimed tasks with no live agent under the events engine**

This change fixes a long-standing gap where, under the events engine, tasks claimed by agents that no longer exist (no agent record, no claim) stayed stuck forever, since the hub was supposed to reclaim them but never did. The `orphans` tick step now actually runs `_orphans` instead of returning early, with a guarded reopen that respects claimant and claim generation so it can't clobber a claim taken after the check was read. Covered by new regression tests, a Semgrep rule catching the old early return, and updated feature docs; effects-port routing is deliberately left for a separate PR.

## v2.17.870 · 2026-11-14

### 2026-11-13 · a4fd1fdf2d4b · #11120 · @agenticore-app

**Start lane spokes on the root hive outside a distributed deployment**

`scripts.hive.lanes.serve` previously skipped starting the `lane-spokes` thread whenever `workstation.runs_engine` was true, which silently included the workstation root hive in non distributed deployments, leaving it with no eng, ci, or plan spoke and no presence beat, so pinned workstation offers had no taker. This change starts lane spokes on every hive with a NATS bus instead, keeping the memory bus refusal, and moves `fill_operator_env` before `lanes.serve` in `hive run` so operator env bus settings reach the spokes. A draining hive still polls no spoke but now beats presence on every events swarm, fixing hive loss detection.

## v2.17.869 · 2026-11-13

### 2026-11-13 · 0dc82496228c · #11108 · @agenticore-app

**Use the session harness and profile in a hive join report when the agent record has none**

This change fixes a false failure in hive launch checks: when admission writes an agent record without a harness or profile, `hive_join.py` was building the join context from that empty record, resolving `home` to an empty string and causing `join_checks.cheap` to wrongly flag profile, settings, and brain as missing even though the session was healthy. Now, at session start, the join context falls back to the current harness target and `AGENTIHOOKS_PROFILE` when the record has none, while still honoring a recorded harness or profile when present, eliminating spurious failures for correctly running agents like engineer 8508.

### 2026-11-13 · 1fbec8b0a56f · #11105 · @agenticore-app

**Download torn shard coverage again before building the dependency manifest**

This change addresses a flaky failure where `download-artifact@v4` reported success but silently delivered torn shard files, corrupting coverage data and truncating dependency manifest inputs. The dep-manifest job now verifies every downloaded shard by running `tests.coverage_check` and parsing each dep-inputs line before proceeding; if anything looks incomplete or corrupt, it automatically retries the download once, following the same wait-and-attempt pattern used elsewhere. New tests confirm the check correctly catches truncated lines and torn databases, passes clean input, and properly triggers the retry. This should eliminate the intermittent SQLITE_CORRUPT and JSONDecodeError failures seen in CI without requiring manual intervention.

## v2.17.866 · 2026-11-13

### 2026-11-13 · f9462f07f300 · #11099 · @nestorcolt

**Carry the ledger intent on events admissions so hives pick a profile without a ledger read**

This change fixes a bug where tasks admitted through the events pipeline could be claimed repeatedly without ever running, because hives had no identity to look up the correct profile from a hosted ledger. Now the hub attaches the project's intent and the task's own phase directly onto the admitted task at admission time, so profile_choice.state can classify the task locally on the hive using that carried data instead of requiring a ledger read the hive cannot perform. This closes the gap that caused repeated claim churn on the workstation route task and includes a regression test guarding against recurrence.

## v2.17.865 · 2026-11-13

### 2026-11-13 · e6f1fb92c592 · #11093 · @agenticore-app

**Close the dropped spoke bus before restarting NATS in the mid launch drop test**

This change fixes a flaky mid launch NATS drop test by explicitly closing the dropped spoke's bus before the server is restarted. Previously, the old client's pending buffer could flush on reconnect, overwriting the stranded claim's status with a stale "started" instead of "launching," causing intermittent mutation stats failures. Closing the bus first prevents this race; nats-py's close call raises a harmless TypeError while writing the pending buffer to the dead transport, which NatsBus.close already suppresses via its finally block.

## v2.17.864 · 2026-11-13

### 2026-11-13 · 4f66ffcbe4cd · #11091 · @agenticore-app

**Drop agents whose hive was removed from the hive index**

This change fixes a bug where agents assigned to a hive that had been revoked and removed from the hive index were never reaped, because `Reports.vanished` treated a missing executions report as "not vanished," leaving retiring and suspect records stuck forever and blocking their tasks from returning to ready work. Now, past startup, `Reports.vanished` returns True when the admitting hive is absent from the hive index and has no live heartbeat, correctly releasing those agents and freeing their claimed tasks, as confirmed by live production evidence and new passing regression tests.

## v2.17.863 · 2026-11-13

### 2026-11-13 · 70f0bc23f481 · #11079 · @agenticore-app

**Record each ledger export read's shape and caller, and each operations write's kinds**

Request records now capture the shape of each ledger export read (bare, full, since, refused, plus parts/scoped/events) alongside a bounded caller token from request_caller, and each operations write records its distinct op kinds, letting request_metrics split both routes by these labels. This matters because write p95 is far over target and some export and operations posts are unusually slow, but without shape, caller or operation kind recorded there was no way to trace that cost back to the periodic job or endpoint causing it. Write counts and p95 stay unchanged since writes are still classed by method.

## v2.17.862 · 2026-11-13

### 2026-11-13 · 15203fd4d20a · #11084 · @agenticore-app

**Renew the claim lease of hub owned agents in the reap pass**

This change fixes a bug where hub-admitted agents lost their task claim after ten minutes because the tick reap pass only renewed claims for legacy agents, ignoring hub-owned ones. A new `scripts.hub.owned_leases.renew` routine now extends the claim lease for every swarm agent the legacy list skips, acting only on claims still naming that agent, and is called on every reap pass. This stops hub-admitted agents from being wrongly stopped mid-execution while the ledger still names them as claimant, including across engine switches. Regression tests, a feature map entry, and a Semgrep rule guard against recurrence.

## v2.17.861 · 2026-11-13

### 2026-11-13 · 98e27b946d1b · #11086 · @agenticore-app

**Pin packaging in the swarm image lock so the hub admission imports**

This change adds the packaging==26.3 entry, with matching hashes, to docker/swarm/requirements.lock so the swarm image actually ships the dependency that scripts.hub.admission needs; previously that image installed only from the lock with --no-deps, so adding packaging to pyproject in #11075 didn't reach it, and compose-task-smoke and compose-recovery-drill crashed with ModuleNotFoundError. It also adds a regression test that walks real imports from the CLI, ledger server, and hub modules to confirm every third-party import is covered by the swarm lock, catching this class of gap automatically going forward.

### 2026-11-13 · a0d5021f7114 · #11081 · @agenticore-app

**Skip the SCM git scan in ledger load installs**

This change sets `SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS` to `0.dev${{ github.run_number }}` on both ledger-load install steps (load and compare), so setuptools_scm no longer runs a git status scan while building the editable install. That scan was timing out after 40 seconds in CI, failing the ledger-load workflow at the Install dependencies step. Since no ledger-load step actually reads the installed version, pretending the version is safe and matches the approach already used elsewhere (writer lock, feature suite). A new test asserts the env var is present on both install steps, and a dispatched run confirms the install now completes without invoking git.

### 2026-11-13 · df34cfaaa700 · #11075 · @agenticore-app

**Hub refuses events admission from a hive on an older release**

This change fixes a bug where an outdated hive could grab an events offer, fail to launch three times, and never reopen it, stalling the queue for fifteen minutes. Now, before any claim, execution, seat, or ledger write happens, the hub compares the hive's reported release version against its own using proper version ranking, and refuses admission outright if the hive is behind. Unknown or unparsable versions set no floor, and refusals leave any existing claim to normal lease recovery, so stale hives can no longer silently swallow work they can't complete.

## v2.17.860 · 2026-11-13

### 2026-11-13 · d27434f98bc8 · #11077 · @agenticore-app

**Hub readiness pass and admission log one line per offer pass and per refused or late admission**

This change adds the diagnostic logging that was missing during the events no-offers incident, where both hub pods ran silent and the cause had to be reconstructed from NATS and Redis. Readiness.poll now emits one line per events swarm per pass showing offer and placement counts, and Admission.admit logs each silent refusal (held by another hive, stopped claims, withdrawn offers, lost claim races) and each late admission, naming the swarm, task and hive involved. Tests in tests/hub/test_readiness.py and tests/hub/test_admission.py cover the new log lines, so future admission gaps can be diagnosed from logs alone.

### 2026-11-13 · 5c379676c83b · #11074 · @nestorcolt

**Complete a retire when no herdr server runs on the host**

This change fixes a stuck-engineer bug on the automation VM hive: when herdr itself has already stopped running, `_close_owned_pane` was raising an error instead of completing the retire, because it only treated "pane not found" as safe to ignore, not "no herdr server running." Now that error is handled the same way, since no server means there's no pane to close, so `HerdrRuntime.retire_process` can finish cleanly. This matters because the old behavior silently blocked over thirty retire attempts on a dead engineer process, holding a seat open despite the agent being gone and inbox/wake nudges never reaching it.

## v2.17.859 · 2026-11-13

### 2026-11-13 · b8cf932ead71 · #11068 · @agenticore-app

**Keep the repository feature map validity test under the worker timeout**

This change fixes an intermittent CI crash where the repository feature map validity test ran under the coverage tracer for up to 60 seconds, exceeding the worker's timeout and taking down the xdist worker. It narrows `locked_tests.measure` to only grade the mapped tests instead of all 9636 functions, cutting workstation runtime from 11.74s to 9.23s, and moves the validity test into a subprocess without the coverage tracer with a 50s timeout safely under the worker limit, plus a regression test guarding against unwanted functions being measured.

## v2.17.858 · 2026-11-13

### 2026-11-13 · 9df1a1d3620a · #11062 · @agenticore-app

**Inbox channel registration reclaims an abandoned Claude config lock**

Inbox channel registration previously took the Claude config lock with its own mkdir loop that never reclaimed stale locks, so one abandoned empty lock could block every later CI launch on a host, as happened on hive three. Registration now calls the same `_reclaim` helper used by trust marking whenever it hits `FileExistsError`, removing locks past `STALE_LOCK_SECONDS` while still waiting out younger ones. New regression tests cover both reclaim and non-reclaim cases, and the Semgrep incident rule and feature map entry now name this fix.

### 2026-11-13 · 45cfb7e99772 · #11065 · @nestorcolt

**Pass the controller liveness probe on a standby replica**

This change fixes a flaky kind-smoke failure where a standby controller replica got killed by kubelet because the liveness probe demanded a live swarm lease even when another replica legitimately held the lock and was doing nothing. The probe now checks `controller_probes.standing_by` and skips the lease assertion while another replica of the same hive holds the lock, avoiding spurious restarts. Unit tests cover standby, owning the lock, no lock, another hive's lock, and unnamed replicas, and a combined kind run with the related fix confirms the issue is resolved.

### 2026-11-13 · dd151d9ba8bc · #11060 · @agenticore-app

**Scoped ledger export reuses cached task bytes and change replies carry only new events**

Scoped ledger exports now rebuild each row from its task's cached fragment bytes instead of re-encoding everything, so only changed tasks cost CPU on a new generation—cutting scoped export time on a 41 MB ledger from 0.30 s to 0.21 s, close to the plain export's 0.15 s. Change replies also now send only events newer than the caller's held revision via `events_after`, shrinking a 5000-event reply from 634 KB to 353 bytes. Older servers reject the new parameter with a 400, and clients already handle that by retrying without it, so mixed-version deployments keep working until the server updates.

### 2026-11-13 · 6b784087b046 · #10866 · @nestorcolt

**Keep Codex-native MCP keys in the Codex entry and add the quick swarm**

This change fixes two things together. First, `codex_mcp_entry` was silently discarding Codex-native MCP keys such as env_vars, bearer_token_env_var, cwd, and timeouts whenever an entry was rebuilt during init or profile render, undoing manual repairs; it now carries those native keys forward, merging and secret-scanning them the same way Claude-shaped keys already are. Second, it adds a lightweight "quick swarm" tier that runs entirely in one herdr tab with no Redis or ledger server, including pane setup, seat state, prompt injection, handoff, idle-nudging ticks, and messaging between master and engineers, plus fixes from a live stress test.

## v2.17.857 · 2026-11-13

### 2026-11-13 · 928bacf42a44 · #11047 · @agenticore-app

**Add CI lab capacity document, contract metrics and ClickHouse rows**

This change adds the CI lab capacity document and metrics plumbing: `scripts.ci_lab.capacity` computes load, predicted wait, and utilisation to back the `GET /capacity` endpoint, while `scripts.ci_lab.metrics` builds a contract-driven registry (HELP/TYPE rendering, observe helpers) serving both `/capacity` and `/metrics`, plus `UNITS` and `GRADES` ClickHouse outbox tables for recording rows. It lays the groundwork for the scheduler to expose live load and task metrics once wired in, enabling the planned Prometheus query proof.

## v2.17.856 · 2026-11-13

### 2026-11-13 · 752f49ee78e3 · #11064 · @nestorcolt

**Pass the launch signing key in the controller rollout chart check**

This change fixes a failing helm-kind check by supplying the `controller.api.signingKey.keyId` and `secretName` values that the controller template now requires when rendering API test cases; without them, rendering the chart for any case with the API enabled failed outright, breaking kind-based CI on dev. The fix mirrors the same signing key values already used by kind-smoke's own API install, and was verified locally with `helm template` across replica counts, so the rollout chart check now renders successfully and CI can pass again.

### 2026-11-13 · 7d1002bc8fde · #11043 · @agenticore-app

**Refuse a monkeypatch of a target an autouse fixture mocks**

This adds a new CI lint, `scripts/ci_double_patch.py`, that scans every test file for cases where an autouse fixture mocks a target via `mock.patch`/`patch.object` while another fixture monkeypatches the same target, since the monkeypatch teardown can silently reinstall the mock after the fixture exits. It fixed the one real offender in `tests/context/conftest.py`, where three `prod_lockdown` getters were mocked by an autouse fixture but monkeypatched elsewhere; those now consistently use monkeypatch. The lint runs as a new protected grader step, with fixtures proving it catches real and clean cases.

### 2026-11-13 · e54a1dcafb4d · #11053 · @agenticore-app

**Count a timed out or failed reuse artifact download as no record**

This change fixes a flaky CI failure where test selection crashed if downloading a reuse artifact from a prior run timed out or errored. Previously `scripts.ci_test_plan.find_record` let a `CalledProcessError` or `TimeoutExpired` from the GitHub artifact zip download propagate, failing the select job outright (as seen in run 43380505546). Now `_usable` treats either failure as the run simply being unavailable, so the search continues to older runs or falls back to no reusable record, letting selection proceed normally instead of aborting the whole workflow.

### 2026-11-13 · 0970e06a4348 · #11033 · @agenticore-app

**Controller runs a standby replica and rolls out with no tick downtime**

This change lets the controller run multiple replicas so image rollouts no longer stall tick processing. A Redis-backed replica lock elects one leader to run passes and the control service, while standbys handle health checks and forward other API calls to the leader. The chart now supports a configurable replica count with RollingUpdate and a PodDisruptionBudget above one replica, and a new holder-scoped credential keeps the leader's session alive during handoff. This release still ships as a single replica; a follow-up change bumps replicas to two once this is deployed, enabling zero-downtime rollouts going forward.

### 2026-11-13 · 525494d016eb · #11046 · @agenticore-app

**Add CI lab queue state, leases and the lease API**

This change introduces the backend for the CI lab job queue: a Redis-backed queue tracking pending, leased, and completed jobs per head, a leasing module that hands out jobs to workers with expiry-based reaping and token-guarded completion, and an HTTP API exposing lease, heartbeat, complete, and upload-url endpoints. It ensures no job is ever claimed by two workers, expired leases are retried once before being marked lost, and all mutating requests require a valid live lease token, making concurrent CI worker scheduling safe and auditable.

### 2026-11-13 · d310f799a706 · #11050 · @agenticore-app

**Add the CI lab service contract: entry points, environment, ports, metric names**

This change establishes the formal service contract for the CI lab's scheduler and worker: it defines the environment variables each expects, fixes their network ports (8800, 9108), and names the twenty Architecture metrics as importable constants so platform tests can reference them reliably. It adds CLI entry points with offline self-tests, and crucially makes the worker refuse to start if any GITHUB_APP_* credential variable is present in its environment, enforcing the design rule that the worker holds no credentials. Documentation now tracks this contract and is tested against it.

### 2026-11-13 · 7d9f3e5f6201 · #11051 · @nestorcolt

**Release the hub admission when an events launch fails**

This fix closes a gap where an admitted hub task stayed permanently claimed if the hive's launch failed afterward: the hive would reset its own claim and nak, but the hub never withdrew the admission, so no other hive could pick up the task and the agent sat idle for about eight minutes until the controller retired it. Now any launch failure or admit-request failure explicitly reopens the task through the hub, and admissions that resolve after the hive's own request timeout are automatically released and refused as late, preventing the stuck-claim scenario that lost eight engineers on November 13.

## v2.17.855 · 2026-11-13

### 2026-11-13 · 094549c13daa · #11034 · @agenticore-app

**Ledger task update accepts the confirmed pull request number and head**

This change fixes a bug where confirming a pull request via `swarm pr` silently failed to update the ledger: since #10948, that command writes `pr_number` and `pr_head` fields, but the ledger's task update allowlist didn't recognize them, so every such update was rejected as schema_invalid and the task never advanced to the pr state. The fix adds both fields to the allowlist, validating `pr_number` as a positive integer and `pr_head` as a lowercase commit hash (or empty), with regression tests confirming malformed values are refused and that a real confirmed-pull-request update now passes the ledger check end to end.

### 2026-11-13 · 698e43894f38 · #10969 · @agenticore-app

**Health findings list the ledger rows behind their count**

This change makes health findings show their evidence, not just a count: each finding now carries the ledger rows (time, kind, target, short text) that produced it, up to the latest 20 plus a total, along with the agent's last outcome. `swarm status` and the ledger page's Swarm health row display these rows beneath every finding, labeled as required by doctrine or by the task, so operators can see exactly what triggered a finding instead of guessing. It also adds a regression test pinning that repeated parks don't falsely register as a proof loop, locking in existing scouter-verified behavior.

## v2.17.853 · 2026-11-13

### 2026-11-13 · 371b65b5cb50 · #11009 · @agenticore-app

**Document stored fragment reuse by identity on ledger writes and refreshes**

This change adds documentation to docs/reference/presentation-layer.md explaining how the ledger reuses stored fragments by identity during writes and refreshes, covering the fragment tree, the three ordered reuse checks and their cost, why identity-based reuse is safe, the write/cross-pod-refresh/rebuild paths, and the measured refresh CPU improvement from the earlier fix (#8569), plus a troubleshooting entry and index update. It matters because it records verified, source-checked behavior so operators can diagnose refresh CPU regressions and understand the performance guarantees without re-reading the implementation.

## v2.17.852 · 2026-11-13

### 2026-11-13 · d4fe5d5f72c8 · #11040 · @nestorcolt

**Type SwarmConfig.links so scripts.swarm.store meets its type baseline**

This change adds an explicit `list[Any]` type annotation to `SwarmConfig.links` in `scripts/swarm/store.py`, dropping the file's strict type errors from 742 to 740, back under the 741 recorded in `tests/TYPE_BASELINE.json`. Without this, any pull request that touches this file fails the type gate, as happened twice with #10866. Landing it as a standalone fix avoids bundling it with that larger PR, which already pushed mutation stats across hundreds of files past their budgets.

## v2.17.850 · 2026-11-13

### 2026-11-13 · a95ac2f0f362 · #11031 · @agenticore-app

**Implement lab fairness supersession and debounce policy**

This change introduces a standalone library that decides which pending lab jobs should be superseded versus kept, using priority classes and deficit round robin scheduling across branches so no branch starves while busier ones still make progress, and it adds a debounce mechanism that only restarts a quiet window when the active head actually changes. Leased and running work is always preserved. Acceptance tests exercise many heads, carried credit, uneven work sizes, and exact timing boundaries, giving confidence that scheduling stays fair and stable before this logic is wired into production.

### 2026-11-13 · 4d2c9746cc1e · #11029 · @agenticore-app

**Run the strict type gate before push in the CI test environment**

This change adds `scripts/type_env.py`, which builds the exact Python 3.12 virtual environment the CI type gate uses (via `uv venv` and locked constraints), caching and pruning per lock key, so the strict type check can run locally with CI-identical packages. `scripts/ci_prepush` now runs a "strict types" step using this environment, comparing against the merge-base baseline the same way CI grades it. This fixes false mismatches caused by the local dev venv having different stub/optional packages than CI, ensuring prepush accurately predicts whether the type gate will pass before pushing.

## v2.17.849 · 2026-11-13

### 2026-11-13 · 089cb1d9a547 · #11024 · @agenticore-app

**Add immutable lab models and computed unit pricing**

This change introduces frozen `Unit` and `Grade` dataclasses to represent lab test and mutant groupings immutably, along with a `Priority` ordering (hotfix, pull request, queue, promotion, backfill) derived from event metadata via `priority_of`. It also adds `DurationHistory` and `estimate` to compute expected run durations from historical data or sensible fallbacks, and `weight()` to size execution slots from CPU quotas. Together these give the scheduler a stable, well-tested foundation for prioritizing and sizing lab work, verified through red/green proof runs and full CI checks before merge.

## v2.17.848 · 2026-11-13

### 2026-11-13 · c2e574bf3730 · #11030 · @agenticore-app

**Preserve readiness publication after concurrent offer removal**

This change fixes a race where a consumer's acknowledgement or termination deletes a work queue offer right after readiness withdrawal has already read it, causing NATS to raise ServerError 10057 on the subsequent delete and aborting the sweep before fresh offers could publish. Now that specific "message already gone" error is treated as zero removals so the sweep continues normally, while any other server error still propagates and fails loudly. This prevents silent stalls in offer publication caused by benign timing overlaps, backed by real acknowledgement and termination regressions, a feature map entry, and a Semgrep rule guarding against regressions.

## v2.17.847 · 2026-11-13

### 2026-11-13 · b125476a6ef1 · #10891 · @agenticore-app

**Free dead managed Codex server slots and count reserved executions in host room**

This change fixes two gaps found in managed Codex execution tracking: when a Codex server process dies, its transport record was staying marked as active and continuing to hold an account slot indefinitely, so the liveness check now moves dead-server records to a failed state and frees that slot automatically. Separately, host room calculations were only counting live processes, making reserved-but-not-yet-started executions invisible to capacity accounting; read_host now counts these reserved slots so memory and load room correctly reflect pending work. Together these prevent stuck slots and inaccurate capacity reporting from silently blocking the swarm.

## v2.17.845 · 2026-11-13

### 2026-11-13 · e407a5efb737 · #10990 · @nestorcolt

**Report Gate Required from the Tests aggregator and announce the protected report step**

This change closes the gap that let PR 10904 merge with a known type-gate failure: Gate Required now only reports success once both the protected grade and the newest Tests aggregator check run have actually succeeded, stays pending while the aggregator has no run yet, and fails if either side fails. A new workflow reports this status from trusted default-branch code on every completed pull request Tests run, with a frozen gate-protected.yml blob and added checks:read permission. Tests, feature map, and runner registry entries back the change; checks are green on the head commit.

## v2.17.844 · 2026-11-13

### 2026-11-13 · 5ac8c4ecc5e3 · #11006 · @agenticore-app

**Keep the controller running when the ledger closed check cannot connect**

Previously, if the ledger connection dropped during the controller's binned or closed check, the raw connection error escaped as an unhandled `OSError` or a generic `SwarmError`, which the controller's pass loop didn't catch, causing the whole controller to crash. Now these failures are wrapped as `LedgerUnreachable`, which `_passes` already handles by ending that pass cleanly and letting the next pass retry. This means a temporary ledger outage no longer takes down the controller process; it just skips a pass and keeps running.

## v2.17.843 · 2026-11-13

### 2026-11-13 · 0aaa831b0a7b · #10963 · @agenticore-app

**Read every key of a swarm snapshot export in one atomic read**

This change fixes a race in swarm snapshot export where reading each key's type, value, and ttl as separate Redis commands could capture inconsistent state if a delivery closed mid-read, pairing stale items with newer journal entries or showing addresses as waiting with no pending mail. Now `_dump` reads every selected key plus every candidate membership across the waiting, indexed, open-indexed, and wake sets in a single Lua EVAL, making the whole read atomic. Key selection still happens beforehand, so mail sent during that window can still be missed; that gap is tracked separately as a follow-up.

## v2.17.841 · 2026-11-13

### 2026-11-13 · cbe9e4d00461 · #10972 · @agenticore-app

**Write a detached agent's harness and account onto its record at spawn**

This change fixes a blind spot in swarm status where a freshly spawned detached agent showed an empty harness and a dashed account while already working, making it impossible to tell which runtime it was using until well after launch. Now `HerdrRuntime.spawn` records the decided harness, routed account, model, effort and profile onto the agent record at the moment the launch job is queued, so `swarm status` reflects reality immediately; the launch result still overwrites these fields once collection completes, keeping them accurate end to end.

### 2026-11-13 · 06945e408047 · #10996 · @agenticore-app

**Bound the swarm history list in Redis**

This change fixes unbounded growth of the swarm history list in Redis, which was accumulating indefinitely with every retired agent and ballooning snapshot sizes across the swarm. Now, when an agent is retired, the history list is trimmed to only the newest rows worth keeping, applied consistently on both the watched transaction path and the compare and delete fallback path. This keeps Redis memory and snapshot sizes in check long term, directly addressing the ledger bloat observed in production where a single swarm's history list had grown to over 14,000 rows and 49.6 MB.

## v2.17.834 · 2026-11-12

### 2026-11-12 · 6383b192940c · #10894 · @agenticore-app

**Cap the mutation planner at 12 oss batch runners**

This change lowers the mutation planner's BATCH_RUNNERS from 40 to 12, with SHARD_CEILING adjusted to 24 (two waves), bringing the oss batch runner pool in line with the available CPU capacity identified after the November 9th scheduling incident where 43 runner pods sat pending. Planner tests and docs were updated to match the smaller pool, and the 12-runner cap is justified by historical data showing the largest mutation plan over 150 runs used only 23 shard jobs. Note the lint check comparing this against antoncore stays red until the paired antoncore PR (#1704) merges; rerun checks afterward.

## v2.17.833 · 2026-11-12

### 2026-11-12 · e529cc2768a9 · #10878 · @agenticore-app

**Keep web links whole when reshaping swarm notices**

`notice_text.plain` was mangling web links inside swarm notices, turning pull request and job links like `https://.../runs/.../job/...` into broken fragments such as `https: runs/ /job/` before they reached the ledger, even though the ledger's own check already strips links before applying its rules. This fix changes `plain` to reshape only the prose around links, leaving every link exactly as written, so follow-up comments like done gate and ready reopen notices keep working links to their gate jobs while still passing the ledger's plain words check.

### 2026-11-12 · 0fe5e9a3eebd · #10879 · @agenticore-app

**Close the writer lease lock file when writing the holder record fails**

When WriterLease.acquire took the flock but then failed to write the holder record (pwrite, ftruncate, or fsync), it left the file descriptor open and unreachable, so release could never close it and the flock stayed held for the rest of the process, blocking any future acquire. This fix closes the descriptor before re-raising on any of those three failure paths, so the lock is properly released and a subsequent acquire succeeds. Tests plant each failure mode and verify the lease is freed and the descriptor closed exactly once.

## v2.17.832 · 2026-11-12

### 2026-11-12 · 336e8a6e2c52 · #10862 · @agenticore-app

**Cite scout sources in a checkout relative to the repository root**

This change fixes scouts citing absolute worker checkout paths that the evidence schema rejects, which was causing hive-placed workflow runs to fail with scout retries and ultimately end in failure. Now `scripts.scout.loop` detects when a file source lies inside a git checkout and records it relative to that checkout's repository root, satisfying the schema, while sources outside any checkout remain absolute and are still refused. Guarded by two new CLI tests and a feature map entry, this unblocks hive-placed runs on swarm-hive-003 and similar environments.

### 2026-11-12 · 68e2fbb1572f · #10864 · @agenticore-app

**Log one line when each controller pass ends**

This change makes the swarm controller emit one structured JSON line to standard output each time a pass completes, recording the pass number and its outcome (ok, ledger unreachable, or redis grace). It matters because the antoncore controller start check previously burned over four of its six minutes on two fixed two-minute sleeps waiting for passes to finish; it can now watch for two pass-end lines instead, cutting wasted wait time while still confirming the controller actually ran with the new settings before anything reaches Anton.

## v2.17.831 · 2026-11-12

### 2026-11-12 · 71157ae8f253 · #10860 · @agenticore-app

**Stop a scheduler whose state store stays silent past a bound**

This change fixes schedulers that kept running forever against a dead scratch Redis after a proof finished. Now a runner that gets no answer from its state store for 300 straight seconds exits with code 3, and its supervisor stops instead of spawning a replacement, so the bound scheduler actually ends rather than logging failures indefinitely. Any successful response resets the counter. Callers of `ensure_running` and the systemd unit will start a fresh supervisor the next time the scheduler is actually needed, closing the orphan-process gap on the workstation.

## v2.17.830 · 2026-11-12

### 2026-11-12 · aba036f8e1d6 · #10854 · @agenticore-app

**Register the capabilities a worker hive's chart settings declare**

This change adds a `workers.capabilities` chart setting that renders into a `HIVE_CAPABILITIES` environment variable for every worker hive, including extras under `workers.hives`, with validation guarding against invalid characters like commas in names. Worker startup now passes this value to the hive set registration, meaning the chart becomes the authoritative source for capabilities: an empty list clears previously stored ones, while pods running an older chart without this setting preserve whatever was already registered, allowing the image to roll ahead of chart releases safely. A new smoke test confirms the render behaves correctly.

## v2.17.829 · 2026-11-12

### 2026-11-12 · 30ac392deb9f · #10859 · @agenticore-app

**Restart the scheduler runner when the checkout revision changes**

The scheduler supervisor now watches the checkout revision every second and restarts the runner whenever it changes, sending SIGTERM so the in-flight pass finishes before the old runner exits and a fresh one starts on the new code; an unreadable revision simply skips the restart rather than crashing it. This fixes the root cause of the workstation outage, where a stale runner missing the workflow slot kind kept failing hive timer deliveries with KeyError until someone restarted it by hand, and adds regression tests plus a feature map entry so future revision bumps pick up automatically without manual intervention.

## v2.17.827 · 2026-11-12

### 2026-11-12 · d2c225bec1ed · #10857 · @agenticore-app

**Expire placed hive run orders an hour after send in milliseconds**

Fixes a units mismatch that caused every hive-placed scheduled run to be rejected as expired on arrival: the placement sender computed expires_at in seconds-plus-one-hour while the hive run consumer compares against its millisecond clock, so orders expired instantly. The sender now writes expires_at in milliseconds, matching the consumer, with new tests covering both the sent value and the hour-long validity window. This unblocks scheduled workflows actually running on the Anton hives instead of failing immediately on receipt.

### 2026-11-12 · 47e310d513cb · #10845 · @agenticore-app

**Send a hive placed scheduled run's case text, never its case file location**

This fixes a bug where a scheduled workflow slot placed on a hive sent the case file's path rather than its contents when triggering a run, causing the hive run consumer to write the literal file location as the case instead of the actual case text. The slot now reads and sends the case file's contents, with a missing file correctly falling through to the scheduler's existing retry logic for failed deliveries. A regression test and feature map entry cover this, and two existing tests were updated to supply real case files.

### 2026-11-12 · b9f355a6ebc8 · #10842 · @agenticore-app

**Gate the legacy fencing import scan on the legacy controller epoch**

This change stops the hive join report from scanning the entire shared Redis keyspace on every session start. Previously, swarms without a fencing document triggered a full legacy import, walking all keys three times, which pushed master respawn past the 270s launch deadline and broke the canary. Now the scan only runs if the swarm's legacy control-epoch key exists, replacing a costly keyspace walk with a single cheap existence check, restoring timely master launches for new swarms while preserving correct behavior for legacy ones.

## v2.17.826 · 2026-11-12

### 2026-11-12 · bb262302eb29 · #10840 · @agenticore-app

**Export a proof swarm's scratch Redis setting into its panes**

This change fixes a bug where masters launched for scratch proof swarms inherited the operator's shared Redis setting instead of their own, causing SessionStart hive-join checks to scan the wrong Redis and time out past the 270 second launch deadline. The launcher script now exports a proof swarm's scratch Redis URL after the operator env, so its pane correctly points at the scratch Redis, while live swarm panes keep using the operator env setting unchanged.

## v2.17.823 · 2026-11-12

### 2026-11-12 · eabff56d720b · #10833 · @agenticore-app

**Report a night watch drill recovered only when a master is seated**

The night watch drill was marking a run as recovered just because a respawn timestamp existed, even when the front door master seat was actually empty — three live incidents on paused scratch proof swarms slipped through this way. This change tightens the recovered check in scripts.swarm.night_watch_drill.run to also confirm a live master is seated on the front door seat after the recovery pass, either actively working or having written to the ledger since launch, so the drill's report now reflects whether the swarm truly came back, not just whether a respawn was attempted.

### 2026-11-12 · f63887223740 · #10797 · @agenticore-app

**Read account slots from an index instead of scanning the Redis keyspace**

Account reconciliation used to find account keys by scanning the entire Redis keyspace with `SCAN MATCH`, costing 97 round trips over nearly a million keys and 0.85 s on the live swarm, enough to push the closing status-publish tick over its 2 s budget. Account slot writes now add entries to an index set, and reads use that index instead; a backfill walk runs once on an unindexed Redis and at most hourly afterward to catch older writers, with `reconstruct` always rewalking first. A Semgrep rule and feature map entry guard against reintroducing keyspace scans.

## v2.17.822 · 2026-11-12

### 2026-11-12 · d4a41f1e6d1a · #10827 · @nestorcolt

**List legacy state keys from stream subjects in the state migration command**

This change fixes the state migration command so it lists legacy state keys by reading key subjects directly from stream info instead of calling `KeyValue.keys()`, which internally opens a flow-controlled watch. On large buckets like the 49121-key legacy `inbox`, this watch hung indefinitely because the hub controller credential lacks publish permission on flow control subjects, causing the migration to time out. Keys whose last entry is a delete or purge marker are now excluded, preserving correct behavior while avoiding the permissions violation.

### 2026-11-12 · 6d07283dcbdd · #10825 · @agenticore-app

**Check github as the user login on the root hive**

This change fixes the root hive join check so it correctly detects github readiness for root sessions: previously, lacking HIVE_GITHUB_AUTH_MODE and AGENTIHOOKS_HIVE_ID, root sessions defaulted to app mode and probed gh api installation/repositories, which root always refused, falsely marking github false despite every other check passing. The join check now recognizes the user login mode for root, matching observed behavior from engineer launches 8254 and 8255. It ships with a regression test, a feature map entry, and a Semgrep rule to prevent this app-mode default from recurring in future join checks.

### 2026-11-12 · 0044d40f5fc3 · #10799 · @agenticore-app

**A retired master seat can never own a hive, and the retired seat list survives a manual master count racing the tick**

This change fixes two race conditions in master seat handling: a retired seat could still be assigned ownership of a hive, and a manual change to the master count could race against the tick's retirement logic, leaving a seat that should be retired off the retired list. Now `own_hive` and `check_hives` reject retired seats within a single watched transaction, and `set_count` rewrites the count together with the retired list atomically, so the two operations can no longer interleave badly. Regression tests and a feature map entry cover both cases, keeping the swarm's seat bookkeeping correct without operator intervention.

## v2.17.819 · 2026-11-12

### 2026-11-12 · fc578f1734f0 · #10806 · @agenticore-app

**Refresh the run order receipt on claim so an order outliving it starts once**

This change fixes a bug where a run order could start twice: if a worker crashed between starting a run and acknowledging it, the message receipt (good for one day) could expire before a long-lived order (up to two days) did, letting a second poll re-trigger the same run. The fix refreshes the receipt when the order is claimed, extending its lifetime to one day past the order's own expiry, so the receipt always outlives the order and a crashed-then-resumed run cannot be started a second time. A failing test proved the race before the fix landed.

## v2.17.818 · 2026-11-12

### 2026-11-12 · 451c79285b8e · #10808 · @agenticore-app

**Write the hive join report on the root hive**

This change fixes hooks.context.hive_join.run so it writes a join report for root hive sessions, which previously had no AGENTIHOOKS_HIVE_ID and were skipped entirely. Without that report, the controller's launch_check.misses logic treated root agents as missing and retired them, breaking every workstation launch (8241, 8242, 8243, 8128). The fix falls back to scripts.swarm.commands.hive_id when the env var is unset, accepting one extra Redis lookup per call, and keeps hook_manager._hive_join failures non-fatal. Includes a regression test, feature map entry, and Semgrep rule to prevent recurrence.

### 2026-11-12 · 379666f069da · #10812 · @agenticore-app

**Guard a day long launch order against a second start after a crash and an aged receipt**

This change adds a regression test to tests/hive/test_orders.py that locks in a bug fix for scripts.hive.orders Consumer.poll: a launch order whose expiry outlasts the one-day receipt window, crashed after spawn but before finish, and then polled again past a day must spawn exactly once and keep its started mark. No source code changed, only the test and a feature map entry, so this guards against a real double-start failure mode being silently reintroduced in future edits to the launch order logic.

### 2026-11-12 · eef55f6b0452 · #10785 · @agenticore-app

**Emit hive and agent presence over OpenTelemetry and read it in the HOME monitor**

This change makes every hive and every running agent announce themselves over OpenTelemetry, so the HOME resource monitor can see live status directly instead of relying only on the Redis registry and herdr panes. Hives emit presence every 10 seconds with id, name, headed flag, release and per-harness agent counts; agents emit presence on every hook event. The monitor reads these metrics from the collector's Prometheus endpoint, falling back safely to the old registry when that source is unset, silent or empty, so no previously working counts regress while the automation VM and headless hives finally show up.

## v2.17.814 · 2026-11-12

### 2026-11-11 · 2c85ec91e3c6 · #10788 · @agenticore-app

**Docs sanity: agnostic matchers for lab names, cloud hosts, private IPv6 and secret values**

The docs sanity checker now has built-in, keyword-list-independent matchers for lab names, cloud-host identifiers, private IPv6 ranges, and secret-like values, so public docs stay protected even without a private keyword list. A baseline mechanism tracks per-file/rule hit counts that can only shrink, with address and secret hits never allowed to be grandfathered in, and CI grades against a protected baseline copy so pull requests can't inflate their own allowance. Existing docs and fixtures were redacted in place to pass cleanly, with the 730 pre-existing lab-name lines held by baseline pending future scrub work per docs area.

### 2026-11-11 · 29aceef80cc7 · #10781 · @agenticore-app

**Count every live interface hive's herdr reading in the HOME monitor**

Fixes the HOME resource monitor so it counts the herdr reading from every live interface hive instead of stopping at the first one that publishes. Previously only one hive's reading was used (whichever came first in the registry), so the monitor undercounted hives and agents whenever multiple interface hives, like root and the automation VM, published readings. Now each hive is counted once from its own reading, or from another hive's reading that names it if its own is silent, giving an accurate total agent and hive count regardless of registry order.

### 2026-11-11 · 976534001ea9 · #10741 · @agenticore-app

**Add the workflows MCP category**

This change introduces a new "workflows" category to the MCP tool registry, exposing five tools—workflow_list, workflow_run, workflow_status, workflow_schedule, and workflow_unschedule—so agents can discover, launch, check, and manage scheduled workflow runs directly through MCP instead of needing separate interfaces. It builds on the earlier scheduler work that added workflow targets to scheduling commands, completing the wsc3 task in the scheduled workflows phase and giving the scheduler a full set of tools to start workflow runs and surface results back to the owner's inbox.

## v2.17.813 · 2026-11-11

### 2026-11-11 · 63e2b3923645 · #10756 · @agenticore-app

**Hub withdraws stale work offers before publishing fresh ones**

Before publishing a fresh work offer, the hub readiness pass now walks every lane queue in the swarm and withdraws stale offers first, so tasks that are gone, claimed, closed, moved to another lane, or otherwise invalid no longer sit ahead of a valid offer in the queue. This fixes the October backlog of roughly 7000 withdrawn eng offers blocking fresh delivery. The withdraw capability was added to memory, NATS, and scoped work queues, with NATS deleting stale messages directly from the lane stream, and the controller's NATS credentials were extended accordingly, contingent on a matching grant in antoncore.

## v2.17.810 · 2026-11-11

### 2026-11-11 · ded55f07ab36 · #10671 · @agenticore-app

**Document how a stopped swarm tick releases its locks inside the service timeout**

This change adds documentation to docs/pillars/swarm.md explaining how a swarm tick behaves when stopped inside its service timeout: the SIGTERM and 450-second deadline paths, the stop sequence (flag, hook check, grace period, lock release, exit), the in-process holder record, and how the deadline relates to measured tick timings from 17 October. It also adds read-only verification steps, a troubleshooting table, and links from docs/pillars/index.md, giving operators a clear, checked reference for diagnosing timeout kills and confirming locks are correctly released rather than leaked for the next tick to clean up.

### 2026-11-11 · 503709678944 · #10731 · @nestorcolt

**Pass refused accounts into hive master selection so a launch retry leaves them**

This fixes a master-launch retry loop found while profiling master scale CPU cost: when a master launch is refused because the claude:unrouted account is full, `_placed` reselects but `_master_selection` only honored CLOSED capacity rows, so `placement.place_master` kept re-picking the same full native login tens of thousands of times until the tick lock went stale. The fix threads refused `harness:account` keys into `_master_selection`'s closed set so a retry moves to a subscription slot or waits instead of spinning, cutting the CPU burned while holding the placement lock that blocks spawn.

### 2026-11-11 · 1428a13fd627 · #10675 · @agenticore-app

**Document the scheduled swarm tick holder and its journal identifier**

This change adds a new "The tick holder" section to the swarm pillar docs, describing how the minute tick now runs under the agentihooks-scheduler cron rather than a systemd timer: the shared `swarm-tick` machine lock, stop and kill-grace timings, process group sweep, fixed environment, cron re-registration, log locations, and the fallback unit's `--unit` flag with its own start timeout and troubleshooting notes. It also restores the swarm-specific journal query convention to keep tests passing, and adds an index link and changelog entry, giving operators accurate documentation matching the already-merged scheduler migration from #4546.

## v2.17.808 · 2026-11-11

### 2026-11-11 · 15c38d20d319 · #10658 · @agenticore-app

**Keep a hive hosted launch's pane off the controller's failed pane hold**

This change fixes the tick observe step so that retiring a launch hosted on another hive now correctly recognizes the agent as remote by checking `runtime_target.host_id`, letting the hive retire its own pane instead of leaving it on the controller's failed-pane hold. Previously the controller kept panes like 8036, 6052, 5871 and 7491 in its hold despite having no herdr server to read or close them, causing repeated retry failures. A new regression test, `test_a_hive_hosted_launch_keeps_its_pane_off_the_controller_hold`, guards against this recurring.

### 2026-11-11 · 261f5120b777 · #10693 · @agenticore-app

**Refuse unbounded whole store reads in swarm and tick code**

This change adds a semgrep rule that flags unbounded whole-store reads (hgetall, uncounted scans, keys) in scripts/swarm and scripts/tick, since these can block or overload the store as data grows. Existing uncounted reads are temporarily allowlisted per-module, tied to follow-up cleanup tasks, and a CI check now enforces that this allowlist only shrinks over time rather than growing. Fixture tests verify the rule catches the right 12 cases and ignores 10 safe ones, keeping future code from reintroducing this performance risk.

## v2.17.807 · 2026-11-11

### 2026-11-11 · 0a68dfacb590 · #10713 · @agenticore-app

**Document the swarm tick OTEL metrics and Swarm Tick dashboard**

This change adds the missing documentation for the swarm tick OTEL metrics and the Swarm Tick Grafana dashboard delivered earlier in #9549, closing a gap where the feature worked but was unexplained. The new reference page covers the five metric names, labels, buckets, when each is recorded, delta temporality over OTLP HTTP, relevant environment variables, the antoncore collector path, dashboard panels and PromQL queries, plus verification, limitations, and troubleshooting guidance, so operators can confidently find, interpret, and debug tick metrics in Grafana.

### 2026-11-11 · c3d18e75507b · #10652 · @agenticore-app

**Ledger writes report time per write substep**

This change breaks down each ledger write's recorded time into its four substeps—hierarchy sync, outbox write, refresh record, and event append—and attaches those timings to request metrics write records, summary totals, and journal samples, the same way lock, client, and Postgres waits are already tracked. It matters because recent production measurements showed slow writes (up to 18.9 seconds) with large unattributed time gaps, and the freeze list rewrite theory was ruled out; this instrumentation lets the next live measurement pinpoint exactly which substep is causing the slowdown instead of guessing.

## v2.17.805 · 2026-11-11

### 2026-11-11 · 587c2e283847 · #10679 · @agenticore-app

**Document the swarm tick Redis round trip reductions**

This change adds a new reference doc explaining why the swarm tick and `swarm set` now finish in under a minute on the shared Anton Redis, covering the per-call round trip cost and the specific fixes that cut calls: one placement read per agent, showing only the newest 100 ended lives via `HISTORY_SHOWN`, dropping unread stream records, and batching account scans with `COUNT 10000`. It includes measured before/after timings, limits, and troubleshooting steps, verified against current code, giving operators a clear reference for diagnosing future latency regressions on this path.

## v2.17.802 · 2026-11-11

### 2026-11-10 · b12b8c4d290c · #10567 · @agenticore-app

**Ignore the project local enforcements store so checkouts holding it stay clean**

This change adds the `.agentihooks/enforcements.json` local enforcements store, and its `.tmp` write sibling, to `.gitignore`, without touching or moving the store itself. Previously, running `agentihooks enforcement --local` left an untracked file that git saw as dirty, which caused the push stop gate to wrongly refuse stops on otherwise clean checkouts. Regression tests confirm checkouts with the store now read clean to the stop guard, the post `wt.sh done` sync check, and plain `git status`, fixing the false refusals engineers were hitting.

### 2026-11-10 · aadcd1521ca4 · #10555 · @agenticore-app

**Guard tick site hook pass box reads at runtime**

This change extends the recorded pass box discipline, previously checked only in a dedicated test, into runtime for both tick site hooks and the wrapper's hooks. A new `scripts.tick.hook_reads.guarded` wraps hook maps so every pass box read made while a hook runs is checked against its declared keys, with `PassBox` reporting reads to the guard. Behaviour is controlled by `AGENTIHOOKS_TICK_HOOK_READS`, defaulting to log-only `observe` mode, with `enforce` and `off` available. This closes a gap where undeclared reads outside the test harness went unnoticed, matching the enforcement-rollout rule of logging before raising.

### 2026-11-10 · 50675d08affc · #10515 · @agenticore-app

**Add a project agnostic docs sanity check and scrub public docs**

This change adds a standard-library docs sanity scanner that flags private IPs, personal emails, internal hostnames, and secret-like tokens without printing matched text, wired into Tests' lint job via a reusable workflow so pull requests can't weaken the rules that grade them. It also scrubs 145 real hits across 18 docs/evidence files, replacing them with documentation-safe placeholders (RFC 5737 addresses, example.com, example.internal), preserving table meaning while preventing accidental leakage of sensitive data in public documentation going forward.

### 2026-11-10 · abd90fb95a28 · #10554 · @agenticore-app

**Count workstation agents by headed hive, not the sampler's hive id**

This fix corrects `metrics_swarm.placement_counts`, which was miscounting workstation agents as zero because it compared each agent's `runtime_target.host_id` against the sampling process's own hive id, now the Anton controller pod rather than a workstation. The sampler now identifies workstation agents as local agents on a headed hive (`ui=yes`) from the hive registry, falling back to its own hive if none is headed, matching the existing `placement.workstation_hives` rule and preserving old behavior for agents with missing host ids. This restores agreement between the Grafana panel and the hive registry's local agent counts, regardless of where the sampler runs.

## v2.17.801 · 2026-11-11

### 2026-11-10 · 79882da9fbeb · #10512 · @nestorcolt

**Add an opt-in step profiler for named tick steps**

This change adds an opt-in, in-process profiler to `timing.within()`, the single seam where a tick step's body executes, so that steps named in the new `AGENTIHOOKS_TICK_PROFILE_STEPS` env var run under `cProfile` and emit a `swarm_tick_step_profile` JSON line with the top 25 functions by cumulative and own time. It exists to diagnose the `collect acks` step burning 9.8-22.9s of per-thread CPU against a 7s budget, stalling sibling threads, since py-spy can't attach in the pod. With the env var unset, behavior is byte-for-byte identical to before; this is diagnostics only, verified by tests that the profiler is never invoked by default.

## v2.17.800 · 2026-11-10

### 2026-11-10 · 725ec6c56d38 · #10523 · @agenticore-app

**Admit the hosted only docs sanity reusable workflow in the runner trust gate**

This change updates scripts/ci_runner_trust.py so the runner trust gate explicitly admits calls to agentihooks' docs-sanity.yml@main reusable workflow, since its only job is pinned to ubuntu-latest and needs no runs_on input or private runner guard. Other refs, filenames, or owners remain rejected. This unblocks agentibrain-kernel's lint job, which runs this gate over agentihooks workflows, letting it call the docs sanity workflow as its required public docs check once the callee lands on main. Tests confirm the admitted call passes while @dev refs, renamed callers, and foreign owners stay red.

## v2.17.799 · 2026-11-10

### 2026-11-10 · a3f23306a0a4 · #10537 · @nestorcolt

**End a Codex viewer once its app server exits**

This change fixes a hang where a Codex viewer stuck on "Reconnect failed" after its app server died, since the launcher never returned and session_exit never ran. Now `attach.watched` wraps the viewer and polls `attach.server_ended` every WATCH_S seconds, terminating it if the transport record shows exited or failed, if the recorded server pid is no longer alive, or if the execution has lost its seat; an unreadable store is treated conservatively and leaves the viewer running. `attach.main` now uses this as its default runner, ensuring dead app servers reliably release their viewers instead of leaving zombie sessions.

### 2026-11-10 · 6685a6180f80 · #10538 · @agenticore-app

**Read the intent check pull request batches at the same time**

This change speeds up the intent check step by running the batched pull request reads in `ledger_events.pull_texts` concurrently instead of sequentially, within the existing GitHub pool limit, while properly carrying context into each worker. Previously each 20-pull GraphQL batch ran one after another, adding up to a median 3.4 s; local testing on 29 watched pulls shows this drops from roughly 3.2-3.3 s sequential to about 1.7-2.0 s in parallel, directly reducing the intent check step's overall runtime and improving tick reliability.

### 2026-11-10 · 48bb2beed421 · #10535 · @agenticore-app

**Resolve bundle overlays on the target hive instead of the hosted controller**

This change fixes launches that previously failed when a hosted controller held only package roles but a bundle overlay, like frontend, belonged to the placement target hive rather than the controller. Instead of rejecting the order with an overlay-not-found error, the controller now proceeds without resolving overlays, and the hive member resolves the task's overlays (or its base role's default) against its own bundle, attaching them to the launch assignment so the agent launches correctly dressed. If the hive itself cannot resolve an overlay, the order still fails cleanly before launch, preserving safety while fixing the false-negative failures.

## v2.17.797 · 2026-11-10

### 2026-11-10 · 0c8dbac66380 · #10355 · @agenticore-app

**Count a merge stall and merged tasks left in pr as swarm blockers**

This change adds two new swarm blocker categories: a one-hour merge stall with no dev merge, and a task left in a pull request twenty minutes after it merged with no wait excusing it. Both feed into a new `stall-blockers` gate, defaulting to observe-only logging, so these stalled states now trigger the master coding window automatically instead of going unnoticed. Enforcement can follow once observed data is reviewed, closing a gap where real work stoppages weren't recognized as blockers.

### 2026-11-10 · 0642edb5db4a · #10522 · @agenticore-app

**Document plan read through the hosted ledger on a remote hive**

This change is documentation only, adding a new section to the deployment modes reference that explains how plan read behaves when run from a remote client: it covers which ledger address and credentials get used, local versus remote read sources, a worked hive example, the no-plan-lines output, the two rewritten error messages plus passed-through HTTP errors, and the tests backing that behavior. It also adds two troubleshooting rows for the "no ledger" and "no stored artifact" errors and a changelog fragment, so operators can diagnose remote plan-read issues without digging through code.

## v2.17.796 · 2026-11-10

### 2026-11-10 · c92747fcbd2e · #10528 · @agenticore-app

**Document the ledger ports, adapters and import boundary**

This change adds a new reference page, `docs/reference/ledger-ports.md`, documenting the earlier work that decoupled the ledger package from direct imports of swarm, hive, and hooks internals. It explains the `Swarm`, `Hive`, and `Hooks` interfaces the ledger now owns, their adapters, the composition root wiring, how to bind a fake in tests, how to add a port member, and how the import check guards the boundary, plus troubleshooting guidance. It also adds a reference index row and a changelog fragment, so the decoupling behavior delivered earlier is now discoverable and maintainable rather than only living in code and commit history.

## v2.17.794 · 2026-11-10

### 2026-11-10 · 3b2109b8a64d · #10474 · @agenticore-app

**Document hive invite and the timed hive reproduce run**

This change fills a gap in the reproducible hive runbook by documenting two previously undocumented pieces: the `agentihooks hive invite` command, including its flags, the OpenBao keys it writes, NATS signer scoping, rerun and failure revocation behavior, and the force sync and restart a running pod needs; and `scripts/packaging/hive-reproduce.sh`, covering its seven timed steps, every `HIVE_*` setting, the step and timing output, and the exit-time `hive remove` unless `HIVE_KEEP=yes`. Each statement was verified against the actual source on dev, so operators now have an accurate, complete reference for standing up and timing a new hive from scratch.

### 2026-11-10 · 526a1fd90bee · #10469 · @agenticore-app

**Document hive first placement with local machine fallback and its cap**

This change adds documentation to docs/pillars/hives.md explaining how worker spawns are placed when hive placement is enabled: hives with available room are tried first, with a fallback to the local machine as long as it stays under its own cap, defined as the smallest of local-max-agents, the machine's hive max-agents, and host room. It includes a concrete eight-agent workstation example, verification steps using the local slot claim journal line, and a troubleshooting table, all cross-checked against the actual placement and overflow logic in the codebase so operators can understand and verify this previously undocumented but already-shipped behavior.

### 2026-11-10 · 3a676ba3a2c3 · #10345 · @agenticore-app

**Remove dead hive machines from herdr**

This change teaches the operator's terminal sync to prune hive machines that are no longer alive, so stale entries stop cluttering the registered list. Explicit removal now writes a shared retirement record, while registered hives that fail herdr status checks for fifteen straight minutes are automatically expired, including ones whose worker never reports in; successful pings or target swaps reset that timer, and brief restarts or manually added machines are left alone. Cleanup deletes the host key before the saved registration record so a failed key removal can be retried safely, and the reason for removal is logged for traceability.

### 2026-11-10 · 1c3f2b5b5472 · #10468 · @agenticore-app

**Document hive refresh trust and test environment isolation**

This change adds documentation only, with no code behavior changes. It explains how hive refresh decides which CA to trust (LEDGER_CA_PEM first, then system roots plus an existing CA file, then system roots on first refresh) in docs/pillars/hives.md, and clarifies in CONTRIBUTING.md how to safely set environment variables in tests using monkeypatch inside an empty patch.dict to avoid leaking values between tests, referencing the earlier LEDGER_CA_PEM incident that caused a confusing test failure. This closes the gap left by the earlier fix so future contributors understand the trust logic and avoid repeating the same test isolation bug.

## v2.17.790 · 2026-11-10

### 2026-11-10 · d81e8386cf38 · #10443 · @agenticore-app

**Document hive settings API with the excluded list**

This change updates the hive settings documentation to match the already-shipped exclusion-list behavior from PR #5309: the GET/PATCH examples, field tables, and curl samples now reflect `excluded` and `max_agents` (integer or `auto`) instead of the retired `roles` field, which is explicitly marked as refused. It also adds worked examples for setting, clearing, and auto-resetting these fields, documents the default placement rules for headless (`ui=no`) versus headed (`ui=yes`) hives, and explains migration for hives still using the old `roles` field. This keeps the docs accurate and prevents confusion for operators configuring hive placement.

## v2.17.789 · 2026-11-10

### 2026-11-10 · c236b2942905 · #10458 · @nestorcolt

**Make proven-cause-first master culture default doctrine**

This change codifies the 10 November rule into the package master role's rule file, CLAUDE.md, and toolbelt rules so it's enforced by default rather than relying on memory or ad hoc reminders: no fix may be written, pushed, queued, or merged until a scouter has proven its root cause with evidence. This closes a gap where unverified fixes could slip through, protecting against wasted effort and regressions caused by patching symptoms instead of actual causes.

## v2.17.788 · 2026-11-10

### 2026-11-10 · fdc245c03f36 · #10459 · @nestorcolt

**Give the tick view's pull request batch cache its own TTL**

This change fixes tick_view's pull-request batch read repeatedly refetching cold from GitHub every pass, costing 35-39 seconds each time, because its cache entries expired under the shared 60-second TTL while tick passes only run 88-114 seconds apart. It adds an optional ttl parameter to github_reads.snapshot (defaulting to the existing shared value, so no other caller is affected) and threads it through ledger_events.views, with tick_view now passing a new 180-second TICK_VIEW_TTL_S constant. The batch snapshot now survives across tick passes instead of expiring every time, eliminating the redundant large GraphQL refetches without touching any other caching behavior.

## v2.17.787 · 2026-11-10

### 2026-11-10 · 050450aafb26 · #10386 · @agenticore-app

**Start the handed tick lane with the pass graph and keep spawn out of site barriers**

This change lets the handed slow lane begin right alongside the critical pass instead of waiting on it, using its own executor so a busy slow lane can't steal workers from critical steps, and fixes site gating so sites wait safely without blocking across sites. It also stops spawn from acting as a false barrier for later sites, while settle still correctly waits on it. Live testing showed this cuts pass p95 from 122.5s and fixes 18 steps that were previously dropped before they even started, closing out issue #10385.

## v2.17.786 · 2026-11-10

### 2026-11-10 · c38be736bdbc · #10452 · @nestorcolt

**Fix O(n^2) admitted-focus recomputation behind slow time_left writes**

This change fixes the real cause of slow `time_left` writes on large ledgers: `ledger_stats.frozen()` was recomputing the admitted-task set once per pending task and rescanning all waiting tasks every propagation pass, producing quadratic blowup (3.3s at 5000 tasks, confirmed by profiling), not the storage-layer slowness originally suspected. It now computes the admitted set once and stops the dependency loop as soon as nothing new is added, cutting the same workload to 80ms (41x) with identical results, verified by new deterministic call-count tests.

## v2.17.780 · 2026-11-10

### 2026-11-10 · ee32580eb0da · #10319 · @agenticore-app

**Reserve hive create's chosen name atomically before the manifests pull request opens**

This change fixes a race where two concurrent hive create runs could both pick the name swarm-hive-001, causing failures. Now the chosen name is atomically reserved in Redis with SET NX plus an expiry before the manifests pull request opens, so a name already taken by another run is skipped or rejected if explicitly requested. The reservation is restored on resume until its pull request exists, and safely released via compare-and-delete on failure or completion; dry runs reserve and release nothing.

### 2026-11-10 · e6c194d166e6 · #10301 · @agenticore-app

**Keep controller probes responsive on busy nodes**

This change replaces the controller's exec-based liveness and startup probes with lightweight HTTP checks against the loopback host when API access is enabled, fixing the root cause of the 9 November kill where a timed-out exec probe terminated a controller under CPU load. Readiness now queries Redis with a four-second deadline and limits concurrent background checks. The CPU request rises from 50m to the master-approved 250m, matching real usage so the pod still schedules on constrained nodes without going Pending. Lease-based liveness when API access is disabled is untouched, and the chart test now enforces these probe and request values.

### 2026-11-10 · 3290dc809498 · #10382 · @agenticore-app

**Document ledger watchdog signal attribution**

This change adds documentation for the ledger watchdog's restart-signal logging, covering where records are written, what fields they contain, how target and caller processes are attributed, how folder configuration affects behavior, and how to inspect records for restart order and logging failures. It links the new reference page from the existing docs index and clarifies the difference between current reload records and direct signal attempts, so operators can now trace why a ledger server exited and who triggered it, closing a prior gap where clean exits left no attributable evidence.

## v2.17.779 · 2026-11-10

### 2026-11-09 · b26469f58586 · #10363 · @agenticore-app

**Keep the tick intent check inside its eight second budget**

This change fixes the intent check step blowing past its eight second tick budget under load. Per-task GitHub reads for every pending pull are replaced with one batched GraphQL read per pass; drafts are recorded without a view; and only two changed pulls per pass get judged, with their view build and model call moved to background workers that outlive the pass and are picked up by a later pass once done. Guarded by new budget tests, a Semgrep rule against per-task reads, and three rounds of review; stale judgment keys are now cancelled and unwatched tasks dropped.

## v2.17.778 · 2026-11-10

### 2026-11-09 · 7e1d7f59a4c2 · #10371 · @nestorcolt

**Compute the spawn claim order once per pass and fit the spawn budget**

This change fixes spawn passes timing out and abandoning under load. Previously, each lane recomputed launch order from scratch and readiness checks rescanned all freeze and focus records twice per task, building discarded reason text along the way, causing 26–41 second spawn runs that ran out of budget while urgent tasks waited. Now launch order and freeze targets are computed once per pass and reused across lanes, cutting `_launch_order` calls from 3 to 1 and eliminating 3.3 million redundant freeze coverage checks, with identical results verified against a real ledger replay.

## v2.17.775 · 2026-11-09

### 2026-11-09 · 3c0e3c23216f · #10285 · @nestorcolt

**Keep a passed hive join grade through the heartbeat**

This fixes a bug where join_report.heartbeat re-ran its cheap checks every 180 seconds, sometimes overwriting a check that had already passed at join with a false "missing" result if the agent's pane or home vanished after its session ended but before end_gone finalized the report. Live data showed 193 ended reports incorrectly marked failed despite passing their launch checks. The heartbeat now only re-probes checks still missing at join, preserving any check that already passed, so finished agents no longer get wrongly downgraded.

## v2.17.772 · 2026-11-09

### 2026-11-09 · 8210750ced17 · #10188 · @agenticore-app

**Avoid duplicate worker base downloads and daemon unpacking in kind proof**

This change fixes the kind proof so the worker base image is no longer downloaded twice and unpacked redundantly by the Docker daemon. It switches to a container buildx builder that publishes directly through the local registry, only warming Redis separately, while preserving base freshness, the fallback build path, pod proofs, and final image publication. The registry now stays alive until publication completes and is torn down in an always-run cleanup step, closing a premature-cleanup regression caught by new tests; remaining work is confirming green full-runtime results across a few more integrated runs before closing the issue.

## v2.17.770 · 2026-11-09

### 2026-11-09 · 6b19680cbc60 · #10281 · @nestorcolt

**Fill a hive invite's bus address from the hub signer record**

When a hive invite is minted with the hub's NATS signer but no explicit `--bus-url` or `--like` address, it now looks up the signer record before minting and uses its published `url` to fill `AGENTIHOOKS_BUS_URL`. An explicit `--bus-url` flag or a `--like` reference still takes priority. This closes the gap where such invites carried no bus address at all, forcing a manual rejoin using internal service names; now a rejoined hive connects straight to the published NATS address with no hand setup, matching the stated project goal.

## v2.17.768 · 2026-11-09

### 2026-11-09 · 79a5cbd3c5a0 · #10256 · @agenticore-app

**Guard controller quota fallback from pod local cache regressions**

This change prevents a fresh controller, which starts with no pass quota rows or local observations, from mistakenly falling back to local capacity caches in HiveLaunch, rotation, and controller setup, ensuring it relies only on its runtime quota reader or Redis hive reports. It adds a Semgrep incident rule with red/clean fixtures to catch such fallback references, registers new placement tests for deployment readers and Redis reports, and fixes the fixture check by running it outside an ignored folder so it actually executes, closing a gap where regressions could silently slip through.

## v2.17.767 · 2026-11-09

### 2026-11-09 · 6279ae288465 · #10251 · @agenticore-app

**Delete the unused assign and taken options of the hive machine name map**

This change removes the unused `assign` and `taken` options from the hive node-to-name map function (`machine.name`), along with the tests that only existed to exercise them. Call-site review confirmed `hive add`, the sole production caller, passes neither option, and `hive create` names machines through a different path entirely, so these options were dead code. The two `taken` tests were rewritten to cover real surviving behavior instead, keeping coverage meaningful while trimming code that no longer serves any caller.

## v2.17.765 · 2026-11-09

### 2026-11-09 · 74dba094031e · #10245 · @agenticore-app

**Hold every tick scenario step to its floor and place from a fresh controller**

This change strengthens the tick CI gate so regressions caught in production incidents cannot silently slip back in: every scenario step is now checked against its protected base floor and flagged if a pass abandons it, and a fresh-controller-with-empty-quota-cache scenario verifies placement still works from a clean cache. The existing ten-dead-seat hive-roll scenario is replayed and must complete within two passes. Wall-time records are uploaded per scenario for visibility, and workflow tests enforce check ordering, protected-grading, and separate artifact directories. Proven with matching red/green CI runs per the task's planted-fault requirement.

## v2.17.764 · 2026-11-09

### 2026-11-09 · 628324ad6ec6 · #10262 · @nestorcolt

**Remove gate declaration expiry and preserve admin recovery**

This change drops the expiry field and date validation from gate wiring declarations, since expiry rules were causing false failures on missing, past, or malformed dates without adding real safety. Admin recovery is preserved by explicitly allowing RepositoryRole 5 via pull requests, matching the payload from #10260. New regression tests cover wiring validation and protected grading, plus a Semgrep rule flags any reintroduced expiry keys. No alerting or renewal automation is added, simplifying gate declarations while keeping recovery access intact.

## v2.17.762 · 2026-11-09

### 2026-11-09 · 73508edcf249 · #10260 · @nestorcolt

**Announce the dev history admin recovery payload**

This change announces the upcoming dev-history admin recovery payload, which grants RepositoryRole 5 a bypass in pull_request mode, ahead of actually enforcing the frozen ruleset that depends on it. By registering the new payload now while compatibility tests still accept both the current and announced versions, it lets CI catch regressions early without breaking existing runs. The actual removal of gate declaration expiry and activation of the admin recovery path is deferred to a follow-up PR, keeping this step low-risk and reversible, limited to CI.

## v2.17.761 · 2026-11-09

### 2026-11-09 · 9d2473b750dc · #10214 · @agenticore-app

**Show hive admission room and the binding limit in swarm status and autoscale**

This change makes `swarm status` and `swarm autoscale` report, per live hive, its admission room alongside quota seats and host room, and explicitly names whichever of the three is currently binding and blocking spawns; when every hive is full it instead names hive admission plus each hive's specific refusing limit. This closes the gap where autoscale and status showed quota seats and host room as free while hive cpu room or the shared six-slot workstation cap silently refused every spawn, so operators can now see at a glance why urgent tasks are stuck waiting instead of assuming capacity is available.

## v2.17.757 · 2026-11-08

### 2026-11-08 · b046f80e8d0d · #10239 · @nestorcolt

**Stop the chart release from stamping a per-release digest into worker hives**

This change reverts the part of #10198 that had the chart-release workflow stamp a fresh image digest into the worker hive pod template on every release build. Because releases happen roughly every 20 minutes, that stamping was quietly rolling both worker hives each time, killing every in-progress agent on them and degrading launches for over an hour on 2026-11-08. The `agentihooks.io/release` annotation now only changes when an operator explicitly sets `workers.rollout.release`, restoring worker hives to their intended operator-controlled roll mechanism while keeping the rest of #10198 intact.

### 2026-11-08 · 66066c7ed1dd · #10150 · @agenticore-app

**Settle retirement after a hive stops acknowledging**

This change fixes a bug where retire orders could get stuck forever on a hive whose agent had stopped responding, leaving seats falsely marked as running even after the underlying worker was long gone. Now HerdrRuntime.retire checks for bounded heartbeat loss or newer hive membership evidence to recognize when the remote agent is actually gone, clears the stale refusal, and settles the seat as retired, while still retaining the normal retire-and-wait behavior for hives that are alive and acknowledging. This closes a real production issue where seats stayed occupied after pod rollouts, without ever force-killing a live agent.

## v2.17.755 · 2026-11-08

### 2026-11-08 · 2e2dcf3f1b64 · #10187 · @agenticore-app

**Reuse qualified worker layers across release tags**

This change lets release-tag builds reuse the already-qualified worker image layers from the development branch instead of starting cold, since tagged builds can't access the dev branch's Actions cache. It does this by pulling the dev image from the registry as a cache source and baking in inline cache metadata so future builds can chain off it too. Local caching and all existing qualification and publication checks stay intact, so the worst case if the registry cache is missing is simply a normal full rebuild, not a broken release.

### 2026-11-08 · f47b56578c27 · #10131 · @nestorcolt

**Compute each hive's agent ceiling from its own resources unless capped**

Each hive's maximum agent count is no longer a fixed default like twenty or ten; instead it's recalculated every tick from that hive's own reported memory, swap and load, using the same host room rule the workstation autoscaler already applies. If the operator sets an explicit cap via the hive command or the Hives panel, that cap bounds the computed ceiling from above; otherwise placement uses the live, resource-derived number. The Hives panel's max agents cell now shows this computed ceiling and flags when a cap is in effect, so capacity tracks actual hardware headroom rather than a guess.

## v2.17.753 · 2026-11-08

### 2026-11-08 · efceb0164343 · #10198 · @nestorcolt

**Roll a release tag hive worker each time the release image moves**

The release chart build now resolves the digest behind the floating `agentihooks-hive-worker:release` tag and stamps it into the packaged chart's `workers.rollout.imageDigest`, without touching source values. This gives hive worker pods running that tag a template label that changes on every release, so ArgoCD actually rolls them through the existing PreSync lease and `hive drain --wait` preStop hook instead of sitting on a stale pod until someone manually restarts it mid-task. Pinned semver or `dev` tags, and explicit rollout overrides, are unaffected, so only swarm-hive-001 and swarm-hive-003 gain automatic, graceful rollout on release moves.

## v2.17.752 · 2026-11-08

### 2026-11-08 · 91969b1713ec · #10200 · @nestorcolt

**Controller reads account quota from the hive reports after a restart**

After a controller restart, hive placements were stalling with waits like "sessions of None" because the fallback path read the pod-local balancer cache, which starts empty and reports every account as UNKNOWN. This fix makes the fallback and rotation logic read quota directly from the hive reports stored in Redis via capacity.hive_accounts, falling back only when no runtime quota reader is set, so controllers immediately see fresh account quotas after a roll instead of waiting on a cold local cache. The wait message is also renamed to "no fresh quota reading" for clarity.

## v2.17.751 · 2026-11-08

### 2026-11-08 · 3be08c9c40f7 · #10160 · @agenticore-app

**Spawn step acts through the runtime and coordination ports**

This change routes the spawn step's interactions with runtime and swarm-store state through the new Runtime and Coordination ports instead of touching raw tools directly, so placement, reaping, admission, and store reads/writes all go through tracked, effect-gated operations with a shared recording deadline. It also moves inbox cleanup for dropped spawn claims onto a new `Inbox.settle_exit` port call. The result is that the spawn pass and its helpers no longer hold raw store or runtime references, making their side effects observable, testable with fakes, and consistent with the rest of the tick pipeline's port discipline.

## v2.17.750 · 2026-11-08

### 2026-11-08 · f26a1b5d41d1 · #10192 · @agenticore-app

**Events admission skips a hive that is stopping for a release**

This change fixes a bug where the hub would keep assigning new task seats to a hive that was already draining in preparation for a release, because the admission check never consulted the hive's drain flag before claiming and seating a task. As a result, the same seat was handed to a departing hive three times in a row, forcing immediate handoffs each time. Now `Admission._placeable` checks the registry's drain status upfront and refuses placement on a draining hive before any claim, execution, seat, or ledger write occurs, preventing wasted work and churn during releases.

## v2.17.748 · 2026-11-08

### 2026-11-08 · 9fe0d9519892 · #10195 · @agenticore-app

**Hive create waits only on required checks and the merge path of its manifests pull request**

Hive create's merge step now checks only the status checks the base branch ruleset actually requires before proceeding, so an optional failing check (like Gate — Protected) no longer blocks a create unnecessarily. Once required checks pass, it follows whatever merge path the base branch expects: enqueuing via the `enqueuePullRequest` GraphQL mutation for merge-queue bases (without re-enqueuing an already-queued PR on rerun), or using auto merge when allowed and falling back to squash merge otherwise. Reruns after a timeout correctly resume the same saved pull request and hive member instead of starting over.

## v2.17.747 · 2026-11-08

### 2026-11-08 · fe9d758d1ef4 · #10162 · @agenticore-app

**Record the runner pod kill reason in the lost runner watchdog report**

This change makes the lost runner watchdog read each runner pod's container termination in cluster mode and append the actual kill reason, such as "OOMKilled exit 137", to the report it logs and records when cancelling or rerunning a stalled run. Previously these reports only noted that a runner was lost, with no indication why, which caused a memory-killed job to be misread as a timeout for a full day. The hosted Actions watchdog, which has no pod access, is unaffected since it relies on the organisation runner list, which carries no termination data.

### 2026-11-08 · 01108f73573b · #10164 · @agenticore-app

**Hive create prints each finished step with its time as it happens**

This change fixes hive create so that each step's completion line is written and flushed immediately with its UTC timestamp, instead of sitting buffered in stdout until the process exits. Previously, when stdout was piped, drill timing tables recorded when output happened to arrive rather than when each step actually finished, making timing data unreliable. The fix introduces a stamped, auto-flushing reporter as the default output handler for hive create, verified by a test that pipes stdout through stub steps and confirms each line appears before the next step runs, ensuring accurate, real-time timing visibility.

## v2.17.744 · 2026-11-08

### 2026-11-08 · 19249e2e7bb0 · #10142 · @agenticore-app

**Skip hives that begin draining before launch**

This change fixes a race where a cached hive selection could still route a launch to a hive that had already started draining due to removal or a pod preStop hook, causing orders to land on unavailable targets. Admission now rereads the hive registry right before reserving room or publishing an order, so draining or removed hives are caught and routed through the existing retry loop, which picks another eligible hive or waits instead. This closes issue #10140 and prevents orders from being sent to hives that can no longer accept them, improving placement reliability.

## v2.17.742 · 2026-11-08

### 2026-11-08 · 44c9796ca964 · #10170 · @agenticore-app

**Budget 850 MB per agent in hive admission from the measured hive three peak**

Hive admission's per-agent memory budget (`scripts.hive.admission.AGENT_MB`) rises from 700 MB to 850 MB, matching the measured peak from hive three (16503 MB pod peak across 20 agents, ≈825 MB/agent, rounded up, and corroborated by a 756 MB CI mean). The previous 700 MB figure sat below observed memory use, risking out-of-memory failures as a hive fills toward its 48-agent max. The host room default in `scripts.swarm.host_budget` stays untouched since it already takes the larger of measured agent trees or its own configured value. Tests were updated to expect 850 MB while preserving each case's room count.

### 2026-11-08 · 17d6f6597de9 · #10166 · @agenticore-app

**Hive release rechecks the newest release right before moving the release tag**

This fixes a race where overlapping Hive releases could stomp on each other: previously the job checked if it was the newest release early on, before images built, so a slower older release could finish last and yank the `:release` tag back onto stale code. Now `release-hive.sh` re-reads the newest stable version tag from the remote right before actually moving `:release`, skipping the move if a newer release has since landed, and fails loudly if that check can't be performed. The version tag is still always pushed. Tests cover newer/older releases, unreachable remotes, and prerelease tags being ignored.

## v2.17.741 · 2026-11-08

### 2026-11-08 · 99931e716c95 · #10158 · @agenticore-app

**Reuse stable worker hive build layers in the kind proof**

This change updates the kind proof so the worker hive image build reuses cached layers across ephemeral runners instead of rebuilding from scratch each time, while still checking base image freshness and falling back to a full rebuild when needed. It keeps the complete kind pod proof and publication path intact. This matters because cold builds were taking up to 270 seconds with no layer reuse, and consistently restoring stable layers should cut build time and make CI runs faster and more predictable, pending three after-push samples to confirm the new median.

## v2.17.740 · 2026-11-08

### 2026-11-08 · 7e1b8c4b82ba · #10134 · @nestorcolt

**Answer hive refresh store refusals with a fixed reply and log the Redis text**

When the hive refresh endpoint hits a store refusal from Redis, it previously echoed the raw Redis error text straight back in the API reply, leaking internal detail to callers. Now it answers with a fixed message naming what was refused (e.g. "Redis refused the refreshed member"), while the full Redis error text is written to server stderr for operator diagnosis. This is implemented via a new `auth.StoreRefused` HiveError carrying both the fixed reply and the full message, with the server route answering the fixed reply and logging the detail. A test covers the behavior.

## v2.17.736 · 2026-11-08

### 2026-11-08 · cbd9f747d01c · #10122 · @agenticore-app

**Print the failed worker build log tail in the smoke job log**

This change makes smoke.sh print the last 40 lines of the Docker build log to stderr whenever a `docker build` step fails, instead of just reporting the exit code. It directly addresses the dev outage where the job log showed only a generic failure line while the real cause, an HTTP 504 during tool downloads, was buried in an uploaded artifact. With the log tail surfaced in the job output itself, future transient or upstream failures in the worker image rebuild proof will be diagnosable immediately, without needing to dig through separate build log uploads.

### 2026-11-08 · c032d047edb5 · #10145 · @nestorcolt

**Reconnect every shared NATS bus after a drop and log lifecycle events**

This change fixes a shared NATS bus bug where connections, after their initial bounded connect succeeded, would never reconnect once dropped, leaving controllers, hubs or webhooks silently running without the bus until manually restarted. Now, after the first successful connect, the bus enables unlimited automatic reconnection, restores subscriptions, and logs disconnect and reconnect events through the scripts.events.nats logger, so a bus outage self-heals and is observable without requiring a pod restart. The original fast-fail behavior for an unreachable bus on first connect is preserved.

## v2.17.735 · 2026-11-08

### 2026-11-08 · e095530d8f39 · #10102 · @agenticore-app

**Stop the spawn pass at its pass deadline and route it through the ledger port**

This change makes the spawn pass write all ledger updates and comments through its declared ledger port rather than touching storage directly, and enforces its pass deadline strictly: once time runs out, it stops preparing new tasks, settles whatever batch it already prepared, and hands off the remaining work to the next pass instead of leaving unresolved writes behind. This closes a gap where expired passes could still perform risky writes, and keeps ledger access cleanly scoped as part of the broader tc-h15b split separating coordination, inbox, and ledger responsibilities.

## v2.17.734 · 2026-11-08

### 2026-11-08 · 87f8576b7e49 · #10126 · @agenticore-app

**Retire the workstation tailnet hive join front**

This change removes the `hive-tailnet` service from the workstation tailnet overlay, since all Anton hives have joined through the hosted endpoint since #5518, leaving the workstation front unused. `start-tailnet.sh` now recreates only the ledger and Redis fronts with `--remove-orphans`, so the next run cleans up the retired join container automatically. Tests and docs were updated accordingly. This closes off the old workstation Redis as a path for minting hive members, reducing attack surface and operational complexity now that joins flow exclusively through the hosted endpoint.

## v2.17.733 · 2026-11-08

### 2026-11-08 · 2d484dfd5cf1 · #10105 · @agenticore-app

**Document agent cards: the bundle catalogue replaces the registry**

This change updates the documentation to reflect that the bundle catalogue of profile cards (using `description` and `capabilities`) now replaces the old agentibridge agent registry, as outlined in Swarm-v2 section 9.2. It adds a new reference page covering agent cards, the `agentihooks agents` commands, MCP tools (`agent_list`, `agent_show`, `agent_run`), workflow files, and plan normalizer behavior, plus corresponding toolbelt rule rows. This matters because it gives operators and engineers accurate, discoverable documentation for the new agent-card system as it lands alongside the MCP `agents` category work, keeping docs in sync with the actual implementation and passing the docs build check.

## v2.17.730 · 2026-11-08

### 2026-11-08 · fa42cf6f2616 · #10090 · @nestorcolt

**Serve agents over MCP: list, show and a one-stage run**

This change exposes agents over MCP so external tools can discover and invoke them without shelling out to the CLI. `agent_list` and `agent_show` mirror the existing `agents list`/`show` profile cards, while `agent_run` drives a one-stage workflow for a given profile and input, either waiting for the result or detaching a background `workflow resume` process and returning the running state immediately. To keep things safe, `agent_run` refuses to start inside an existing worker run, preventing nested executions. The registry test now names the new `agents` category, completing the planned MCP slice.

### 2026-11-08 · 14a535038561 · #10083 · @agenticore-app

**Accept operator plan authorship, record plan source and quiet plan relays**

This change lets the operator credential upload plan artifacts specifically, while every other operator artifact type remains refused, closing a gap in authorship control. It also lets plan_add carry an optional source record—harness, session, path, sha256—so you can trace where a plan actually came from, with validation enforced in the ledger and API schemas. Finally, operator_mail.relay now skips operator "added" events on plans and slices, preventing a flood of mail to the master every time an operator ingests a plan.

## v2.17.729 · 2026-11-08

### 2026-11-08 · 70b6a9438eff · #10081 · @agenticore-app

**Run filtered workflow stages only through agentihooks judge**

Workflow stages that declare judge filters now bypass headless execution entirely and run exclusively through `agentihooks judge`: the new `Judge` launcher writes the case and gathered evidence into a fresh attempt folder, invokes `agentihooks judge` with the case, evidence, tier, and harness, and treats the resulting verdict.json as the stage outcome, retrying on nonzero exit or timeout. `HeadlessProfile` now refuses any filtered stage, and a new `Routed` launcher dispatches filtered stages to `Judge` and everything else to `HeadlessProfile`, with `workflow` execution switched over to it. This closes a gap where filtered stages could silently skip judging.

## v2.17.728 · 2026-11-08

### 2026-11-08 · 0eae1886de77 · #9987 · @nestorcolt

**Type the first half of the top level scripts files**

This change adds full type annotations to the first alphabetical half of the top-level `scripts` directory (60 files, `__init__.py` through `codex_refresh.py`), bringing them to zero strict basedpyright errors except for intentionally-baselined private-usage warnings. It closes #9457 and only touches types—annotations, casts, and TYPE_CHECKING imports—with no logic changes, verified by syntax-tree comparison against the base. Two new tests catch real mutation survivors introduced by the stricter typing, and some function parameters were widened so existing test fakes still satisfy type checks, improving long-term maintainability and catching latent bugs without altering runtime behavior.

## v2.17.725 · 2026-11-08

### 2026-11-08 · be13269b2622 · #9976 · @agenticore-app

**Type the profiles package for the strict checker**

This change adds type annotations throughout every module in the scripts/profiles package so it passes the strict basedpyright checker, reducing strict errors from 813 to just 29 remaining items tied to other untyped modules and a few deprecated client calls. No logic was altered—only annotations, casts, and type-checking imports were added, verified by comparing the annotation-free syntax tree against the current dev branch. This strengthens static type safety across the profiles package, making future bugs easier to catch automatically and clearing the path toward full strict-mode coverage for the project.

## v2.17.723 · 2026-11-08

### 2026-11-08 · 751c9cf7af31 · #10061 · @agenticore-app

**Count a profile a placement target hive advertises as installed**

This change fixes profile placement so a bundle profile is treated as installed on a candidate hive as soon as that hive advertises it, and the controller now only places a profile on hives that actually hold it, with configuration snapshots covering both linked and bundle profiles. This matters because previously the controller could pick an incompatible hive for a given profile, risking misplaced workloads; the fix closes that gap and ships with new regression tests and a clean mutation/test run, keeping placement decisions reliable going forward. It is a two-way change, reversible via a follow-up PR if issues surface.

### 2026-11-08 · eccec2438af5 · #10072 · @nestorcolt

**Keep the chart version out of pod templates so a release rolls no pod that did not change**

This change splits chart labeling so pod templates use a new `swarm.podLabels` helper (name, instance, managed-by, component only) while `helm.sh/chart` stays on object metadata via `swarm.labels`; selectors are untouched. A CI check (`tests/ci_charts/chart_pod_templates.py`, run in the semgrep charts job) now renders every chart at its current and a bumped version and fails if any pod template differs, catching regressions like the one observed where hive revisions 45–49 rolled pods solely because the chart version string changed. The first release with this fix will roll every workload once; afterwards, chart-version-only bumps roll nothing.

## v2.17.722 · 2026-11-08

### 2026-11-08 · d8b8fe71d290 · #10056 · @nestorcolt

**Autoscale preview mirrors the tick: placement refusals and the tick host room**

This fixes a mismatch between the autoscale preview and the actual scaling tick: the preview was projecting from stale, mismatched inputs (all ready tasks ignoring fresh placement refusals, and the wrong host room sample) rather than what the tick itself uses, making it look stuck at "pending raise held" when the real tick was already raising seats correctly. The drifting-target theory was disproven by a new regression test. Now the preview subtracts fresh placement refusals from demand and uses the host room the tick last granted, so the preview accurately mirrors real autoscale behavior.

## v2.17.719 · 2026-11-08

### 2026-11-07 · d700cb581cda · #10009 · @agenticore-app

**Profiles connectors drop deprecated MCP client calls and import only typed functions**

This change updates the profiles connectors code to use the current MCP client instead of the deprecated wrapper, listing tools via `streamable_http_client` with explicit `httpx.AsyncClient` headers, timeouts, and paginated cursor requests. It also adds type annotations to eight previously untyped functions imported across the profiles modules and lowers the type baseline file to reflect the reduced error counts. This removes reliance on soon-to-be-removed MCP APIs, improves type safety and tooling confidence, and keeps the type gate green without changing runtime behavior.

## v2.17.716 · 2026-11-07

### 2026-11-07 · 89100789a438 · #10013 · @nestorcolt

**Announce the reuse gate blob that carries its strict type annotations (Refs #9457)**

This change registers the exact blob hash of scripts/ci_reuse.py from PR #9987 in the frozen gate registry, allowing the strict typing PR for the top-level scripts (Refs #9457) to pass the protected reuse gate. The registered blob only adds type annotations and casts; stripping those out leaves its syntax tree identical to the current dev version, so the gate can safely recognize it as an allowed variant without altering behavior or requiring changes to #9987 itself.

### 2026-11-07 · 7349a524f3e2 · #9966 · @agenticore-app

**Grade the feature map only through the protected validator**

This change closes a gap where the Semgrep feature-tests job graded the feature map using its own head copy of the validator, letting a pull request that loosened that validator pass its own check. Since the Tests lint job already grades the feature map correctly using the protected validator checked out from the base branch, the redundant and insecure head step is removed from Semgrep. A new test confirms no Semgrep job runs the validator directly, and a both-ways proof verifies that a pull request tampering with the validator or planting a duplicate feature map entry is still caught.

## v2.17.713 · 2026-11-07

### 2026-11-07 · b65c0635ce60 · #10011 · @agenticore-app

**Read app forbidden check rollups as unchecked in the open listing**

This change fixes the fleet red hold, which was silently skipping every pass because GitHub's App token can't read statusCheckRollup on most open antoncore pull requests, causing GraphQL to return FORBIDDEN errors that crashed the listing entirely. Now, GitHub_SourceControl.open_changes treats FORBIDDEN-only rollup errors as "no checks" for that pull request (failing open, by design, since missing checks already means unseen) while still raising on any other error type. The skip line also now includes gh's stderr for easier debugging. Granting the App proper read access remains a separate follow-up.

## v2.17.712 · 2026-11-07

### 2026-11-07 · 347f23ec112a · #10048 · @agenticore-app

**End unschedulable worker executions and place fresh restores through hives**

This change fixes a bug where retried worker pods that no node could schedule kept occupying every worker quota slot, starving new hive launches. Now, unschedulable pods are detected and their executions ended after five minutes, their owned tasks reopened, and capacity accounting excludes stuck Pending pods from pool and quota usage. Fresh restores and node_lost retries route through hive placement rather than relaunching directly on the original backend, and cancellation handling correctly resumes after interruptions. This prevents worker starvation and restores correct scheduling behavior.

## v2.17.711 · 2026-11-07

### 2026-11-07 · 2e6ddcf016e8 · #10052 · @nestorcolt

**Remove network zsh setup from unit shards**

This change removes the apt-based zsh installation step and the ZSH_REQUIRED flag from unit test shards, letting tests run with whatever shells are already on the runner. It was prompted by shards 8 and 10 timing out during zsh setup before tests could even start. Since the existing zsh-specific test already skips gracefully when the binary is missing, dropping the setup step is safe and eliminates install timeouts, confirmed by all 16 unit shards passing cleanly in the follow-up CI run.

## v2.17.710 · 2026-11-07

### 2026-11-07 · 07d40ab0fa3e · #9995 · @nestorcolt

**Serve the tick ledger in process from the shared database when its URL is set**

When the shared database URL is set, a tick pass now reads and writes the ledger directly in process through the shared ledger repository instead of calling the ledger server over HTTP, so a slow or unreachable ledger server no longer raises LedgerUnreachable and kills the controller. The new DatabaseResourceClient runs the server's own route handlers locally as the trusted service caller, keeping epoch fencing, author refusal, worker write checks and the write gate intact. HTTP remains the fallback when the database URL is absent; the controller pod still needs that URL wired in before this takes effect there.

### 2026-11-07 · bd94265c2d6f · #10041 · @agenticore-app

**Release the tick pass lock even when closing the pass raises**

This change fixes a bug where the tick pass lock could leak if an error occurred while closing a pass, leaving later passes permanently refused with "another tick is running." The lock release is now guaranteed to run even when the close logic raises, so a failing shutdown no longer strands the lock behind a dead holder. A regression test confirms the lock is cleared after a pass whose closing stack throws, directly addressing the 7 November incident where a stuck lock blocked ticks for about 13 minutes until the pod was deleted.

## v2.17.708 · 2026-11-07

### 2026-11-07 · 8c6a18ef976b · #9984 · @nestorcolt

**Refuse a CPU saturated preferred hive at placement**

Placement was choosing a preferred hive purely by its memory based "first room" estimate, ignoring real CPU and pod limits, so a CPU saturated hive kept winning eng and ci placements even while idle hives sat empty. This change makes the first room check honor host and pod CPU limits the same way the real room does, so a saturated preferred hive now fails the room check and placement correctly spills to the next available hive, matching how load actually looks in the registry.

## v2.17.706 · 2026-11-07

### 2026-11-07 · 236181ac7ab9 · #9967 · @agenticore-app

**Share one ledger part list between the export schema and the tick view**

This change fixes a duplication risk where the ledger export schema and the tick ledger view each kept their own hardcoded list of ledger parts, which could silently drift out of sync as new parts were added. Both now read a single shared constant, LEDGER_PARTS, defined once in the schemas module, and a new seam test confirms they reference the same list object. This closes issue #9446 and ensures future ledger part additions stay consistent across export and tick views automatically.

## v2.17.704 · 2026-11-07

### 2026-11-07 · 4572e84f89a5 · #10007 · @agenticore-app

**Spawn moves to an account with room when the chosen account's reservation is full**

When a hive spawn is refused because its chosen account's reservation is full, the system now releases that hive's admission and local slot and retries placement with the refused accounts excluded, rather than aborting the whole spawn attempt. This lets `HiveLaunch.spawn` fall through to another account with available room in the same pass, with `_select` filtering out refused accounts and `_reselect` keeping the pass cache accurate so retries aren't double-charged across hives. If every account is full, the last refusal is preserved and admission is cleanly released, avoiding stuck reservations.

## v2.17.702 · 2026-11-07

### 2026-11-07 · 14c9069428ef · #9993 · @nestorcolt

**Hold the controller lease through the shared database, never the ledger server**

The controller's epoch lease previously went through the ledger HTTP client for acquire, current, transfer, renew, release and fenced checks, which meant a ledger server timeout could throw SwarmError during reap, as happened on 7 November. Since the ledger only proxies the same shared swarm state the controller already writes to, the lease now talks directly to the shared database when AGENTIHOOKS_SWARM_DATABASE_URL is set, bypassing the ledger entirely. This removes a needless dependency on the ledger server's availability for core controller operation, making reap and lease handling resilient to ledger outages.

## v2.17.701 · 2026-11-07

### 2026-11-07 · 64def43b5c0f · #9391 · @agenticore-app

**Publish controller recovery over TLS for callers outside the cluster**

The controller previously advertised only its in-cluster plain-http address for recovery callbacks, which hive pods couldn't reach past the network policy and the workstation couldn't resolve, breaking restore decisions with "controller could not be reached" errors. This change adds a second TLS listener on the controller serving just the recovery routes, publishes that address as swarm config `control_url`, and has restore decisions prefer and verify it against the ledger CA. The chart gains matching TLS config (secret, port, public URL, `ingressFrom`) and now fails fast on a missing `ingressFrom`, so recovery commands work correctly from both hives and the workstation.

## v2.17.700 · 2026-11-07

### 2026-11-07 · fc1e8bd4a01c · #10003 · @agenticore-app

**Bound the hub runner's first NATS connect; reconnect forever only after one success**

Previously the hub runner's NatsBus enabled reconnect with max_reconnect_attempts=-1, which nats-py also applied to the initial connect, so with NATS down `agentihooks hub run` would retry its first connection forever instead of failing clearly. Now the first connect is bounded to 5 attempts and raises a clear ConnectionError if no server answers; only after a successful first connect does the client's reconnect limit switch to unlimited, preserving the old forever-reconnect behavior for later disconnects. This gives operators a prompt, legible failure when NATS is unreachable at startup instead of a silent hang.

## v2.17.699 · 2026-11-07

### 2026-11-07 · c19e2e56473d · #9962 · @agenticore-app

**Admit the dispatcher seat ahead of lane launches**

This change fixes a bug where a freed hive slot was always claimed by a waiting lane task instead of a pending dispatcher spawn, because the dispatch seat check ran after lane placement in the tick pass. Moving the dispatch seat site earlier, alongside the master seats, ensures a pending dispatcher trigger gets priority for the next free slot ahead of lane launches. This matters because dispatcher spawns were silently being starved whenever a lane task was also competing for the same freed slot, delaying dispatch work indefinitely.

## v2.17.697 · 2026-11-07

### 2026-11-07 · 7f3751e66f2b · #9971 · @agenticore-app

**Controller survives a ledger read timeout instead of exiting**

Previously, if a controller pass hit a ledger read timeout (LedgerUnreachable), the whole process exited with code 1, costing a pass and forcing a pod restart. Now the run loop catches that error, logs it, backs off for one tick, and starts the next pass instead of exiting, so the controller stays alive through transient ledger hiccups. A `--once` invocation still reports failure via exit code 1. This should keep restart counts flat during ledger slowness, matching the swarm's resilience goals.

## v2.17.696 · 2026-11-07

### 2026-11-07 · 99108c3d7454 · #9960 · @agenticore-app

**Exchange the local operator credential in the auth service outside edge mode**

This change lets the auth service's token exchange, when running outside Cloudflare Access edge mode, verify the ledger's own stored page credential instead of requiring an edge assertion. That means the workstation and the Docker Compose developer build can now obtain a signed operator token directly from the auth service without going through Cloudflare Access. Inside edge mode nothing changes, since the page credential is never read there. Tests confirm correct exchanges succeed, wrong or missing credentials are refused, and edge mode behavior is untouched, closing a gap that previously blocked local/developer operator authentication.

## v2.17.695 · 2026-11-07

### 2026-11-07 · 16a03370e50c · #9957 · @agenticore-app

**Restore feature suite and swarm smoke images from the Actions cache**

This change caches the Redis, Postgres, and swarm runtime images (Python base, NATS) in GitHub Actions cache so CI stops repeatedly pulling them from public registries, which had been failing with "toomanyrequests" rate-limit errors and breaking both the feature suite and promotion runs. On a cache miss it pulls once, saves the images, and loads them locally thereafter with `--pull never` or `PULL_REUSE_LOCAL`; a failed load falls back to pulling. This makes CI resilient to registry throttling, at the cost of needing to bump the cache key version if a saved archive ever becomes corrupt.

## v2.17.694 · 2026-11-07

### 2026-11-07 · 58f463bd4497 · #9900 · @agenticore-app

**Move the prepare function into the place step module**

This change relocates `_prepare` from `scripts.swarm.tick` into `scripts.tick.steps.place`, next to `_spawn`, its sole caller, continuing the tick sweep's module reorganization. The place module now reads tick names via `tick.NAME` so existing patches on `tick.primed`, `tick._room_wait`, `tick._release_admission`, `tick._not_launched`, and `tick._prepare` still work. `scripts.swarm.tick` re-exports `_prepare` and drops imports it no longer needs, while allowlists, type baselines, and tests are updated to reflect the move. This keeps related logic colocated, trims unused imports, and maintains full backward compatibility for tests and callers.

### 2026-11-07 · dac3441ae969 · #9804 · @nestorcolt

**Document the shared tick helpers in the common step module**

This change adds documentation for the shared tick helpers introduced in PR #9708, covering all eleven helpers in `scripts.tick.steps.common`, the re-export in `scripts.swarm.tick`, the late tick import, and the reasoning behind test patching of the tick module, plus guidance for relocating additional helpers through the allowlist and feature map. It also adds a tests reference row, two troubleshooting entries, updates the index to name the new section, and includes a changelog fragment. This closes the documentation gap left after Sweep one of the tick development pattern work, ensuring contributors understand and correctly use the shared helper layer going forward.

### 2026-11-07 · 32f41c8aaab3 · #9841 · @nestorcolt

**Document the tick step scaffold**

This change adds the reference page docs/reference/tick-step-scaffold.md for the `python -m scripts.tick.new_step` scaffold delivered in #9788, documenting the five generated artefacts, the `MODULES` registry, every CLI option with its exact example output, `--check`, refusal cases, limits, tests, and troubleshooting, with every quoted output verified against a real run. It's linked from the reference index, the tick pattern gate page, and the tick engine steps page, so anyone adding or changing a tick step now has one authoritative, verified source describing what the scaffold does and why its outputs look the way they do.

## v2.17.693 · 2026-11-07

### 2026-11-07 · cd76f171c962 · #9941 · @agenticore-app

**Key the herdr runtime name reap on the execution as well as the name**

This fixes a bug where reaping a remote name could be silently dropped because the hive command key was based only on the name, so a stale receipt from an earlier reap of that same name would incorrectly answer a later reap tied to a new execution. HerdrRuntime.reap_name now includes the execution id and generation, via the new Reports.executions_of, in the order key so reaps are correctly scoped per execution, not just per name. A seam test covers this case. A known low-severity gap remains for names the hive lists without an execution entry, tracked separately.

## v2.17.689 · 2026-11-07

### 2026-11-07 · 0e4e93d1fcae · #9862 · @agenticore-app

**Document the agentihooks headless run command**

This change adds reference documentation for the `agentihooks headless run` command introduced in #7684, covering usage, flags, live examples for each harness, JSON report format, exit codes, internals (harness selection, run folder layout, `select-profile` launch, worker mode), model tiers with env overrides, and known limitations and troubleshooting steps. It also links the new page from the reference index and CLI commands list, and adds a changelog entry. This closes the documentation gap so operators running full profiles headlessly have an accurate, verified reference instead of relying on source code alone.

## v2.17.688 · 2026-11-07

### 2026-11-07 · 7bc0366b1925 · #9869 · @agenticore-app

**Move the claim order and launch records into the claims step module**

This change relocates the claim ordering logic and launch record types out of the monolithic tick module into a dedicated `scripts.tick.steps.claims` module, with `scripts.swarm.tick` re-exporting everything so existing patches and seams keep working. It was split off from a larger sweep because the mutation gate rejected the full change as too large for one review. The move shrinks the tick module's type-check surface substantially (1495 to 1274 baseline) and lets the new claims module pass strict checks cleanly, improving maintainability without altering behavior. Follow-up parts (#9891 and others) continue the same decomposition.

## v2.17.687 · 2026-11-07

### 2026-11-07 · 859e0ed7c833 · #9930 · @agenticore-app

**Keep an automatic panic automatic when a fix is added**

This change ensures that when a fix is applied to a panic that was triggered automatically, the panic remains automatic rather than being converted to manual, so the alarm can still release it once the fleet stabilizes; only when a person manually presses panic without supplying a fix does it become manual. It also tightens the engage logic to materialize fixes exactly once, with a seam test using a one-shot generator to catch regressions where fixes read twice would be silently dropped, which previously caused both seam tests to fail before this fix.

## v2.17.686 · 2026-11-07

### 2026-11-07 · c507833b3986 · #9943 · @agenticore-app

**Reap a later expired launch of the same name by its own execution**

This change hardens the hive launch controller so that when a launch expires without acknowledgement and is retired, its reap command is keyed on the specific launch execution rather than just the agent name. Previously, a later relaunch sharing the same name could have its reap command dropped as a duplicate, potentially leaving a stale pane running. Now a controller test confirms that two separate expirations of the same agent name each produce their own reap command in the hive stream, both correctly executed, closing the gap where expired launches could silently fail to be cleaned up.

## v2.17.685 · 2026-11-07

### 2026-11-07 · 517e2667cd96 · #9893 · @agenticore-app

**Move master down, night watch and the group runner into the masters step module**

This change relocates the master-down check, woken detection, night watch, pass-view helper, group runner, action printer, and codex hook ordering out of scripts/swarm/tick.py into scripts/tick/steps/masters.py as part of the ongoing tick rework, continuing the module-splitting effort from prior sweeps. The move is verbatim, with tick still exposing run_group for backward compatibility and patched seams routed through tick.NAME so existing tests keep working. It shrinks the tick module's pattern registry by seven names and reduces its type-checking baseline, while leaving caller modules and masters' own baseline unaffected, and is backed by new seam tests confirming equivalence with the prior behavior.

## v2.17.682 · 2026-11-07

### 2026-11-07 · a325a76a3d95 · #9938 · @agenticore-app

**Ask the master whether a quiet urgent claim is a panic mode call**

This change extends the degradation panic check so it also catches urgent tasks that are claimed but stuck: if a claimant shows no progress past the stale window (default 30 minutes), the master seat now gets a single panic question naming the task, claimant, and quiet minutes, repeated hourly. It reuses one shared quiet-minutes measure across the stale claim check, quiet gate, and panic call, keeping all three consistent. Existing panic signals are unaffected since their hourly timing is unchanged; five new seam tests confirm the behavior end to end.

## v2.17.680 · 2026-11-07

### 2026-11-07 · 42a19a8f0d15 · #9920 · @agenticore-app

**Keep the controller lease through a pass and reissue stale epoch launch orders**

This fixes the stale-epoch launch failures where seats stayed empty: the controller lease was dropping during slow passes because any hosted lease outage (network blip or 5xx) stopped the heartbeat entirely, letting the epoch roll over mid-pass; now only genuine 4xx refusals stop the beat, so transient failures no longer end renewal. Additionally, when the hive refuses an order for a stale epoch, HiveLaunch now reissues it under the pass's current epoch within the same pass instead of repeatedly failing against the old one.

### 2026-11-06 · e661f2277669 · #9891 · @agenticore-app

**Move territory, parked dependencies and the swarm settle into the territory step module**

This continues the sweep splitting the monolithic tick module into focused step modules: territory overlap checks, parked and stacked dependency handling, and swarm settle/close logic are relocated verbatim into a new `scripts.tick.steps.territory` module and registered there, while `scripts.swarm.tick` re-exports the names so existing patched seams keep working. New tests pin the re-exports and behavior directly. The move trims the tick module's type-check baseline from 1495 to 1264 issues and removes 14 names from the allowlist, continuing the gradual, mutation-tested decomposition started in #9869.

## v2.17.678 · 2026-11-06

### 2026-11-06 · c115a32d08c8 · #9931 · @agenticore-app

**Cover the blocker window refusal in the shell guards**

This change restores coverage lost when the master tools change stopped the blocker window from denying the master, which had left the `BlockAction` raise in `_check_shell_guards` untested and failing the coverage ratchet on promotion. It adds a targeted test simulating panic mode holding the fleet, confirming that a non-master session's `git push` is correctly refused with the exact frozen message, ensuring the next promotion run passes and the master outage fixes can release.

### 2026-11-06 · b8fb324b101d · #9924 · @agenticore-app

**Skip the merge stall read in a pod without the checkout**

The hosted controller pod runs without a workstation checkout, which previously caused the merge stall GitHub read to fail every tick with a FileNotFoundError and count as a failed step. This change detects the pod environment via the AGENTIHOOKS_POD_NAME variable set by the controller chart, and when the checkout is missing in that context, records the read as skipped with an explanatory message instead of failing, mirroring how a missing gh binary is already handled. Outside a pod, a missing checkout still fails the step as before, so this only quiets noise from an expected, unfixable condition in hosted deployments.

### 2026-11-06 · 2e7d00b43f5b · #9927 · @agenticore-app

**Lock the master outage fixes against regression**

This change turns the five fixes from the 6 November master outage into permanent, enforced guarantees rather than tests that could quietly be deleted or unmarked. It adds feature-map.json entries linking each regression (master fallback tick, panic tool retention, tick pass fencing, pod controller hive placement, starting master hooks) to its marked pytest tests, adds a semgrep incident rule forcing every subprocess.run in master_fallback to pass timeout= (the cause of the 19:42Z hang), bounds the systemctl calls accordingly, and corrects the docs to state the master keeps every tool during panic while only other sessions freeze.

### 2026-11-06 · 89e576d87748 · #9910 · @nestorcolt

**Keep a starting master whose own hooks beat**

This fixes a false-positive retirement where a healthy, locally-started master was killed because the hosted controller never received a hive report for it—even though the master was actively heartbeating via its own hooks. Previously `master_start.observe` only trusted `runtime.reported()`, so a controller-side reporting gap could wrongly tear down a working master and reopen an outage. Now a heartbeat written by the master's own hooks at or after launch also counts as confirmation of successful startup, so masters running fine on the workstation but invisible to the controller's report pipeline are correctly kept alive instead of retired.

## v2.17.677 · 2026-11-06

### 2026-11-06 · b71beb085c1e · #9913 · @nestorcolt

**Fence the tick pass runtime at its first site**

This change moves where the controller fences its runtime from the "wrapper health" hook to the "wrapper probes" hook, since probes fires first on every tick while health only runs once a slow-lane step is ready. Previously, "spawn due" could start before fencing happened, so spawned tasks used the bare runtime without a controller_epoch, causing every hosted Kubernetes launch to fail with a KeyError and keep the swarm stuck in panic mode. Fencing earlier ensures all spawns carry the proper epoch from the start.

### 2026-11-06 · d2447b90e0a3 · #9912 · @nestorcolt

**Place the login front door master on a hive when the controller runs in a pod**

When the controller runs as a hosted pod, it previously launched the Claude.ai login front door in its own isolated pod, which meant init-agent couldn't find a workstation checkout, leaving masters 0610 and 0611 permanently stuck and never starting up. This change detects the AGENTIHOOKS_POD_NAME environment variable and routes every master seat, including the login front door, to hive placement instead, ensuring it runs alongside a proper checkout and actually comes up reliably in pod deployments.

## v2.17.676 · 2026-11-06

### 2026-11-06 · 6dd5a8cdd900 · #9909 · @nestorcolt

**Replace a finished seat execution in the distributed launch**

This fix updates DistributedLaunch so it passes the previous execution id when replacing a seat whose occupant finished without a launch ending, matching the behavior already used by the hive launch. Previously it only did this for occupants in launch-endings, leaving an empty previous execution id for finished occupants and causing admission to fail with "replacement does not match the current execution." That was stalling controller spawns across t2396, tc-h16, wrn5, wrn6, and wrn7, so aligning the two code paths resolves the spawn stalls while keeping the live-occupant conflict check intact.

## v2.17.675 · 2026-11-06

### 2026-11-06 · f62b9a6fa8f1 · #9898 · @agenticore-app

**Start controller tick passes one tick apart from pass start**

The controller's run loop previously waited a full tick after every pass regardless of how long the pass itself took, causing passes to start a median 109 seconds apart instead of the intended 60. This change makes the wait equal to the tick duration minus the pass's own elapsed time, skipping the wait entirely if the pass already ran longer than a tick, so passes reliably start one tick apart as required for the sixty-pass scale proof.

### 2026-11-06 · 5fb69274e8ca · #9894 · @agenticore-app

**Move the master placement operations into the masters step module**

This change relocates the master placement logic (`_master`, `_recover_master`, `_retire_master`, `respawn_master`, `place_master`, `_under_tick_lock`) from `scripts.swarm.tick` into `scripts.tick.steps.masters`, with behavior unchanged and backward-compatible re-exports left in place so existing callers and test seams keep working. It shrinks the tick module's pattern registry from 76 to 70 names and cuts its type baseline nearly in half, while new tests exercise every branch through the masters module. Tick equivalence runs confirm identical dispatch on clean and faulted scenarios, and review found no standards or spec violations, making the module easier to maintain going forward.

## v2.17.674 · 2026-11-06

### 2026-11-06 · 3bf0db589686 · #9906 · @nestorcolt

**Close the ledger view hold safely when another thread's context entered it**

This fix addresses the crash loop that began after 2.17.673, where the Anton controller restarted 70 times in six hours due to a ValueError when resetting a context variable token created on a different thread. The underlying cause was the fence site hook entering the ledger view hold on a pass executor thread while the exit stack closed it on the main thread. The fix makes holding() fall back to clearing the context variable directly when the token's context doesn't match, so closing a hold entered on another thread no longer raises, restoring normal tick, master, and launch operation.

### 2026-11-06 · 0396b88f8bb5 · #9896 · @agenticore-app

**Close a task in the merge pass once its recorded pull request merges**

This change teaches the slow-lane merge pass to notice when a task's recorded pull request already merged outside the normal flow—for example, when an owner waited on merge instead of releasing through ready—and closes that task automatically, along with its group members, clearing the ready record and settling linked issues. Tasks with unmet proof, failed verdicts, pending values, or splits are left untouched, and split tasks still close via swarm done. This prevents stuck tasks from silently blocking dependents, though same-pass placement is deferred as a follow-up ledger fix.

## v2.17.673 · 2026-11-06

### 2026-11-06 · b9a84b19bc5c · #9904 · @nestorcolt

**Hold every step of the earlier site in the tick site barrier**

This fixes a regression from the earlier barrier-pruning change, which skipped waits for steps or hooks that didn't explicitly declare reads, causing the quiet pass to run immediately after ledger state and crash on missing data before any agents launched. The barrier now again holds every non-slow step of the prior site, regardless of what a pass declares, while still excluding the slow lane via `_late`. The now-unnecessary `hooked` parameter from the previous fix is removed, and tests confirm site edges, undeclared-read steps, hook-dependent sites, and the quiet pass all wait correctly.

## v2.17.672 · 2026-11-06

### 2026-11-06 · 1d79a7a89dc0 · #9902 · @nestorcolt

**Keep the whole site barrier for a site whose hook reads pass values**

This fixes the outage caused by #9839's barrier pruning, which only tracked reads and writes declared by steps, ignoring that site hooks also read values but aren't steps themselves. The relay site's `_judged` hook read `judged` without any step declaring that read, so its barrier got dropped and the hook ran before the intent check finished, breaking every rig-grade-swarm pass since the 07:42 UTC roll. The fix has `registry.site_edges` accept `hooked` sites that keep their full barrier regardless of step declarations, with `sites.run_sites` now passing the gate's hooked sites through.

### 2026-11-06 · ba0c1400886f · #9887 · @agenticore-app

**Stop the reap pass at its deadline and leave the rest for the next pass**

This change makes the reap pass respect its step's context deadline instead of running unbounded: it now stops judging agents once the deadline expires and records an action noting how many agents were left for the next pass. The deadline is passed through from the reap step's run via the registered step call, along with the existing runtime and ledger. This prevents a single reap pass from overrunning its allotted time and ensures leftover work is clearly handed off rather than silently dropped or blocking subsequent passes.

## v2.17.671 · 2026-11-06

### 2026-11-06 · f3203edbbe0a · #9839 · @agenticore-app

**Notice and watch steps on the slow lane, lanes sized for the minute**

This change moves notice and watch steps off the critical path and onto the slow lane, since nothing on the critical path actually depends on them, keeping each pass lane within the one-minute budget (60s critical, 59s slow). To satisfy the registry validator's rule against unordered readers and writers of the same pass domain, several steps' needs were reordered to point at the correct upstream step. site_edges now adds a barrier only where declared reads and writes genuinely cross, and run_tick goldens were regenerated to reflect the steps now running on the slow lane.

## v2.17.669 · 2026-11-06

### 2026-11-06 · db0748fb4973 · #9850 · @nestorcolt

**Read promotion runs by repository name without the workstation checkout**

Promotion watch previously shelled out to `gh api` with `cwd` pinned to the swarm's workstation checkout, so controllers like Anton that have no such checkout failed every pass with "promotion watch skipped, reading dev push runs failed" and filed zero fixer tasks on red runs. The watch now resolves the repository from the swarm's stored origin (`release_wait.repository`) and reads via `GH_REPO` with no working directory, falling back to the checkout only when a swarm has no GitHub origin. This restores fixer-task filing for promotion checks on controllers without a local checkout.

## v2.17.667 · 2026-11-06

### 2026-11-06 · ec5f4382735b · #9876 · @agenticore-app

**Leave the size allowlist to the size gate in the threshold pins check**

This change registers `tests/SIZE_ALLOWLIST.json` under `threshold_pins.GRADED_BY` with `scripts.size_limits`, matching how `TYPE_BASELINE.json` and `TICK_PATTERN_ALLOWLIST.json` are handled. Previously, the pins check flagged a unit moved to a new file (with the same parameters and no growth) as a new, disallowed entry, even though the size gate already permits such renames. Now that validation is deferred to the size gate, which correctly accepts non-growing moved units while still rejecting any entry that actually grows or is newly added without justification.

## v2.17.666 · 2026-11-06

### 2026-11-06 · a01068212818 · #9874 · @agenticore-app

**Grade the coverage promotion test in one process under a signal timeout**

This change fixes the coverage promotion test that was hanging CI by forcing it to grade coverage in a single process instead of forking a ProcessPoolExecutor, since the fork was happening inside a multi-threaded xdist worker and never completing within the thread-based timeout. It also adds a module-level signal-based timeout of 30 seconds, which can actually interrupt a stuck call unlike the previous approach, ensuring the test fails fast rather than hanging the whole unit shard and blocking merges.

### 2026-11-06 · bf87516dd72c · #9776 · @nestorcolt

**Retire the workstation tick units for swarms served in Anton**

This change stops the workstation from redundantly ticking swarms that now run on the Anton controller, which previously logged a misleading error every minute. It detects controller-served swarms from their stored api_url, and when no swarm needs local handling, removes the tick cron, waits timer and service, tick watcher, and inbox waker, while keeping the scheduler, quota prober, heartbeat, and herdr client intact. Local swarms still get their units restored on start, the CLI now refuses to manually tick a controller-served swarm, and the doctor's stale-tick check no longer false-positives on retired workstations.

## v2.17.665 · 2026-11-06

### 2026-11-06 · 7e9726556ba6 · #9847 · @nestorcolt

**Fleet panic spares release tag runs; merge stall read skips without gh**

This change fixes two issues that were undermining the panic workflow: fleet panic cancellation now spares runs tied to release events or version-tagged heads (vX.Y.Z), so builds shipping an actual fix on tags like v2.17.652 aren't killed mid-run and don't need manual rerunning. Separately, the merge stall GitHub read no longer fails its tick step when gh isn't installed on a host; it now records a skip in merge stall state instead, preventing repeated false failures that were holding the panic level down.

## v2.17.663 · 2026-11-05

### 2026-11-05 · d33a41d2f8e8 · #9853 · @nestorcolt

**Document the tick pass step and fan out executors**

This change adds documentation for the tick engine's pass executors to docs/reference/tick-engine-steps.md, covering the step and fan out executors, worker limits, thread naming, shutdown and queued future cancellation, the handed off wait rule with SETTLE_S, the refusal of never ending needs, and a usage example, along with a new test table entry for tests/tick/test_executors.py and two troubleshooting rows. It closes out the documentation task for pull request #9741, ensuring operators understand how the one-executor-per-pass behavior works and can troubleshoot related issues, keeping the reference docs in sync with delivered tick engine behavior.

## v2.17.659 · 2026-11-05

### 2026-11-05 · e4f4b5c7fd90 · #9840 · @nestorcolt

**Retry apt-get fetch on the worker image's Debian snapshot mirror**

This change adds `-o Acquire::Retries=5` to the `apt-get update` and `apt-get install` commands in the `worker` stage of `docker/swarm-node/Dockerfile`. Two separate promotion runs failed the worker-image build with transient 503 errors from `snapshot.debian.org`, each time on a different package, pointing to a flaky upstream mirror rather than a bad pin. Retrying fetches lets the build tolerate those transient backend hiccups instead of failing the whole promotion, improving CI reliability without touching the unrelated `worker_image.py` download-timeout issue.

## v2.17.658 · 2026-11-05

### 2026-11-05 · ea2e4f6cc602 · #9788 · @nestorcolt

**Scaffold a tick step and its artefacts in one command**

Adding a new tick step used to mean touching five places by hand: the step stub, its budgets row, a test file, the scenario index, and the feature map entry, each easy to get wrong or forget. This change adds `python -m scripts.tick.new_step`, which computes and writes all five artefacts together, refusing duplicate names and unknown ports up front, plus a `--check` flag that reports which artefacts exist. Step modules are now listed in `scripts.tick.steps.MODULES` and loaded automatically, so a scaffolded module needs no manual import. Catalogue rendering is deferred to a follow-up slice.

## v2.17.653 · 2026-11-05

### 2026-11-05 · 02015917fb1c · #9791 · @nestorcolt

**Resolve dashed controller account keys to the hive's underscore token slot**

This fix resolves the "account suffix not found" errors that were causing 59 SpawnError failures per hour during the fleet panic. Controller account keys use dashes (from Kubernetes Secret naming) while hive routing slots use underscores (AH_CC_TOKEN slugs), so exact-match lookups in `credential_for_slug` failed whenever a dashed controller key reached `init-agent --route`. The suffix lookup now normalizes dashes and underscores before matching, letting dashed controller keys resolve correctly to the hive's underscore token slots and allowing hive launches to proceed without manual intervention.

### 2026-11-05 · 16101d22a427 · #9778 · @nestorcolt

**Return the snapshot job line as its action instead of a pass box value**

This change fixes a race where a slow-running snapshot job thread could write `box["started"]` after `run_tick` had already read it, causing passes to end early with a spurious `Left` result. The snapshot step now returns its `started automatic snapshot` line as its own action with `writes=frozenset()`, so `run_tick` never reads a started value from it. This stops the early-end-on-started streak regardless of job timing, closing out the root cause identified from the tick journal and confirmed by the included red/green test proofs.

### 2026-11-05 · a369280d3a29 · #9708 · @nestorcolt

**Move the shared tick helpers into the common step module**

This PR moves eleven helpers shared across tick steps (skip_refused, skip_dropped, _drop, _rebind, _ended, _current_owner, and others) out of scripts.swarm.tick into a new scripts.tick.steps.common module, with the old module re-exporting each name so every existing caller keeps working unchanged. It is part of the tc-h sweep standardizing how tick steps are structured. Beyond cleanup, it shrinks basedpyright's unknown-type surface in tick.py and three downstream callers, since two of the moved helpers now return typed bool instead of unknown, and it trims the tick pattern allowlist from 130 to 119 names.

## v2.17.652 · 2026-11-05

### 2026-11-05 · 0640a9ceda29 · #9784 · @nestorcolt

**The controller keeps a hive placed lane agent live by its heartbeat**

This fix stops the controller from prematurely killing lane agents that were placed on remote workstation hives: previously, if the hive's local pane reporting looked "gone," the controller would retire the engineer and reopen its task even while the agent was still actively working, causing churn like tc-g3 cycling through four engineers in an hour. Now the reap and verify passes check the agent's own heartbeat before acting, keeping a remotely placed agent's record, claim, and lease alive as long as its heartbeat is recent and its task hasn't ended, while still correctly reaping truly stale agents.

### 2026-11-05 · d42b8b6294d8 · #9774 · @nestorcolt

**Tick load budget test fetches dev when origin dev is missing**

This change fixes a flaky unit test where the tick load budget check assumed `origin/dev` always existed, which failed on shallow checkouts used by unrelated pull requests. Now `base_budget` automatically fetches `dev` into `refs/remotes/origin/dev` when it's missing, and a new test confirms this fetch happens correctly and the base budget can still be read afterward. This matters because it stops unrelated pull requests from being incorrectly marked red due to a missing branch reference, keeping CI signal accurate and trustworthy for the tick workflow.

## v2.17.651 · 2026-11-05

### 2026-11-05 · 34baf8499588 · #9780 · @nestorcolt

**Match hive repositories across host checkout paths**

This change fixes a bug where a hosted controller would reject tasks simply because the workstation's repository path didn't match the hive's checkout path, even though they referred to the same repository. Placement logic now identifies repository identity across differing host paths and passes the correctly matched hive checkout through to the launch step and payload, while still rejecting genuinely conflicting remotes and ignoring unrelated repository advertisements. This matters because it unblocks legitimate tasks that were previously failing due to path mismatches alone, improving reliability for teams whose local checkout locations differ from the hive's recorded path.

## v2.17.650 · 2026-11-05

### 2026-11-05 · 139f184f2ae6 · #9754 · @nestorcolt

**Read each test file once per mutation plan and count mutants on one parse**

This change makes the mutation planner read each test file once per plan instead of reparsing it for every selection, and counts changed-line mutants from that single parse's metadata rather than rebuilding wrapper objects and repeating position passes per changed file. It also avoids a second module visit for possible mutants except when a graded visit refused a class, and logs the plan's CPU seconds for visibility. On the same runner, this cut plan CPU from a mean of 22.9s to 12.1s and wall time from 24-32s down to 13-19s, directly speeding up pull request checks.

### 2026-11-05 · be325b7e383c · #9760 · @nestorcolt

**Fetch dev on every selected unit leg**

This change fixes a CI reliability bug where the origin/dev fetch step on unit-selected legs was incorrectly gated behind the early collection download succeeding. Since 3.11 legs skip the collection step entirely, and any missing collection on other legs left dev unresolved in the shallow checkout, selected tests relying on origin/dev, like the tick load base budget test, would fail even on unrelated pull requests. The fetch now runs unconditionally on every selected leg, while reuse grading remains correctly gated on the collection inside the adopt step. Verified green across all selected legs post-fix.

## v2.17.649 · 2026-11-05

### 2026-11-05 · 28b6c43890eb · #9711 · @nestorcolt

**Refuse tick steps without a feature entry and a scenario**

This change adds catalogue-aware validation so the tick step registry now refuses any step whose feature isn't mapped or whose name no scenario covers, unless it's explicitly on an unmapped list; it also rejects unmapped entries that are actually mapped or unregistered. A new `catalogue` module provides `check` (validates the live registry against feature-map and scenario files) and `shrink` (keeps the unmapped list from growing, enforced against a base checkout so a head change can't loosen it). This closes the gap where steps could silently exist without a feature or scenario, keeping the tick development pattern consistent and gated.

## v2.17.648 · 2026-11-05

### 2026-11-05 · bb5b3dd5edbd · #9739 · @nestorcolt

**Send stall alerts for a never launched backend master seat to the front door**

This change fixes stall alerts repeatedly naming a second master seat that had started but never actually launched: it had an empty pane, zero launch time, and no process, yet the pool logic still counted it as a live, non-empty seat. Now a master record in that state is treated as unlaunched, its seat is excluded from live masters and counted empty, so mail addressed there reroutes to the front door instead of a dead seat, and the stall alert's action line correctly reports the address it was actually delivered to.

## v2.17.647 · 2026-11-05

### 2026-11-05 · 954838087aa8 · #9770 · @nestorcolt

**Hive launches name the hive's own account slot**

This fix resolves a naming mismatch between the hosted controller, which identifies accounts by hyphenated Secret keys, and a hive's launcher, which only recognizes underscore-based `AH_CC_TOKEN_` slugs. Previously, `Consumer.launch` passed the controller's slot name directly to the launcher, causing every hive launch to fail with an "account suffix not found" error. Now the consumer maps the order's slot through `placement.account_key` to the hive's own registry slot for that harness, launching with the correct name and checking placement consistently.

## v2.17.646 · 2026-11-05

### 2026-11-05 · 165bf9da7c30 · #9767 · @nestorcolt

**The controller keeps a hive reported master live by its heartbeat**

This fixes a bug where a master reported by a different hive, but with no execution target of its own, was wrongly judged dead on this hive because its local pane and process checks failed, triggering a refused retire and then a blocked relaunch. The controller now recognizes such masters via `held_elsewhere.keep`: if another hive lists them and their heartbeat is still fresh, they're kept live without local binding judgement, and any stuck `retiring` state reverts to `working`, avoiding false retirement loops.

## v2.17.645 · 2026-11-05

### 2026-11-05 · ef6820fceeb2 · #9766 · @nestorcolt

**Profile choice falls back to the lane profile when no decision backend answers**

This change fixes a bug where tasks would stall indefinitely with "profile classification is unavailable" whenever no decision backend responded, requiring manual intervention to assign a profile before work could proceed. Now, when the classifier is unreachable, the claim automatically falls back to the lane's default profile, recording the source as "lane default" with the unavailability noted as the reason—mirroring the existing below-floor fallback behavior. Refused or unresolved classifier responses still block as before, preserving the safeguard against silent engineer fallbacks. Note that the controller's actual connectivity to the decision backend remains a separate deployment concern.

## v2.17.644 · 2026-11-05

### 2026-11-05 · dbe60ff9538d · #9763 · @nestorcolt

**Hive placement matches account slots in either separator form**

This fix resolves a placement bug where hive routing rejected valid matches because account identifiers used underscores while hive-advertised slugs used hyphens (e.g. `nestorcolt-smatgmail-com` vs `nestorcolt_smatgmail_com`), causing every task to fail with "no hive" errors. The fix centralizes normalization in `scripts.hive.placement.account_key`, now shared across slot, interactive login, and master login checks, and updates `scripts.hive.launch` to use this same key rather than its own private implementation, ensuring consistent matching regardless of separator style.

### 2026-11-05 · 336672cf7e12 · #9762 · @nestorcolt

**Ledger readiness accepts a master launched after staging without an execution identity**

This fix resolves a false negative in ledger cutover readiness: previously, a master launched after the tick move to the Anton controller had no execution_id and generation 0, which made the freshness check fail and blocked the hosted ledger activation even though the launch was valid. Now readiness logic accepts a master lacking execution identity if its launch timestamp is positive and no earlier than the ledger staging time, using that timestamp instead of generation for the receipt, and acknowledge additionally checks the agents hash and re-verifies the row's launch timestamp before confirming, preventing stale or mismatched receipts.

### 2026-11-04 · cb75dc987a3d · #9731 · @nestorcolt

**Run the whole tree tick pattern comparison at promotion**

This change closes a gap where the tick pattern gate only checked files touched by a pull request, letting two individually clean merges combine into undetected drift on dev. A new `scripts.tick_pattern --tree` mode now compares the entire tree against the allowlist and names any differing files; a `tick-pattern-tree` job runs it on every dev push, feeding `promotion-ready` and `promote` so drift turns promotion red and triggers the usual fixer task automatically, rather than silently accumulating. It runs only on dev pushes, not pull requests or the queue, with a 60s budget and light runner.

### 2026-11-04 · c75424f66e2e · #9749 · @nestorcolt

**Document the tick closing lane for heartbeat, last tick and status publish**

This change documents the closing lane already shipped in #9720, which runs the heartbeat, last tick, and status publish from the pass finally rather than inline in the tick. The new section in tick-engine-steps.md covers the CLOSING_LANE, the 30-second CLOSING_S deadline, the closing group, how ended values (full, early, none) are stamped, sequential mode, and the hang-proof test, while swarm.md and tick-adapters.md are updated to match. This gives operators a clear, accurate reference for how tick closure now behaves so they can troubleshoot heartbeat and status issues confidently.

## v2.17.643 · 2026-11-04

### 2026-11-04 · 216a351fdbee · #9751 · @nestorcolt

**Close every operator workflow viewer and redraw before keyboard walks**

This change fixes a flaky test that was ejecting unrelated pull requests from the merge queue. The operator workflow package test suite could leak a browser context when an exception occurred before cleanup, poisoning later attempts and the module-scoped fixture; it also raced a cooperative render against a synchronous keyboard walk, occasionally losing focus. The fix closes every viewer context regardless of outcome and forces a synchronous redraw before the keyboard walk, making case a and c deterministic so the tick pattern's scaffold, gate, registry rule, and sweeps can merge without being ejected by this unrelated flake.

## v2.17.642 · 2026-11-04

### 2026-11-04 · 73dddfcc294b · #9742 · @nestorcolt

**Document the tick pattern gate without its bootstrap path**

This change updates the Tick pattern gate reference to document that the gate no longer has a bootstrap fallback: the Hold the tick step pattern step script now fails outright if the protected grader copy is missing `scripts/tick_pattern.py`, and a base missing `tests/TICK_PATTERN_ALLOWLIST.json` fails grading with a specific error and summary line, both now captured with exact output. It also records the removed bootstrap rule as history, ties it to the same pattern used when the whole ledger state gate dropped its bootstrap, and adds two new Troubleshooting rows so operators can recognize and resolve these failures quickly.

## v2.17.641 · 2026-11-04

### 2026-11-04 · 07eda110e3b5 · #9734 · @nestorcolt

**Time box the shared mutation stats download and plan probed shards for the lowest stage wall**

This change fixes two sources of wasted CI time in test sharding. Each retried "Download the shared mutation stats" step now times out after one minute instead of three, so a stall triggers the existing retry logic quickly rather than stalling a shard. Separately, the shard planner now picks the shard count with the lowest overall stage wall time, choosing one wave of longer shards over two waves of shorter ones when a remainder can't fit a single six-minute wave, cutting replan times from 80 shards and two waves down to a much faster single-wave plan.

### 2026-11-04 · 79d12f0579b7 · #9720 · @nestorcolt

**Publish heartbeat, last tick and status from the pass finally on a closing lane**

This change moves heartbeat, last tick, and status publishing out of the critical lane's deadline and into a dedicated closing lane that the pool's Pass starts on first use, governed by its own `closing_s` deadline. Previously an expired critical lane could drop these writes, risking the stale watcher restarting a live scheduler; now they publish reliably from `run_tick`'s finally block on full or early-ended passes, while stopped, halted, probe-failed, or raised passes stamp nothing, matching current behavior.

### 2026-11-04 · dcb7e6071fe0 · #9686 · @nestorcolt

**One ledger read per pass**

This change cuts redundant ledger reads during each pass by making `view.document` return the already-held view instead of re-reading the ledger unless it's stale, so every full-document read within a pass shares one read. Phase change detection now works off that held pass document via a new projection module, and `promotion_watch.refresh` and `cli._phase_steps` were updated to stop issuing extra reads. Capacity keeps a separate call since threading the document through it pushed test selection over budget. Net effect: fewer ledger reads per pass, verified by mutation tests and live tick timing, with no behavior change.

### 2026-11-04 · b2a4d06848d8 · #9729 · @nestorcolt

**Mutation probe names the mutant status it refused instead of a budget message**

When the early mutation probe shard refused a mutant result, it always blamed a budget timeout, which was misleading when the real cause was something like a mutant returning "no tests." Now the probe tallies each refused status by name and counts owned mutants still missing a result, only mentioning budget when elapsed time actually exceeded it. This makes failures self-explanatory, so an engineer seeing "no tests" in the message knows immediately what to fix instead of chasing a nonexistent timing problem.

## v2.17.637 · 2026-11-04

### 2026-11-04 · 2da5164ff443 · #9701 · @nestorcolt

**Document the spawn order timed rows for the running agent filter and focus placement**

This change adds documentation covering the timed rows that pull request #9673 introduced inside spawn order, specifically naming each timed segment (`_running`, `ready_in_order`, `focus_budget.place`, `profile_first.placeable`, `_ranked`) and explaining how to read them via the tick report command. It updates tick-adapters.md with a new section, links it from tick-report.md and index.md, and includes a changelog fragment. This matters because it gives operators a clear, verified reference for diagnosing where spawn order time is spent, backed by a live reading from the workstation tick, supporting the goal of keeping every pass under sixty seconds.

## v2.17.634 · 2026-11-04

### 2026-11-04 · 00bf6cd33454 · #9673 · @nestorcolt

**Time focus budget placement and the running agent filter in spawn order**

Spawn order now emits a per-lane timed step row for focus budget placement (scripts.swarm.focus_budget.place) and for the running agent filter (scripts.swarm.tick._running, pulled out of the inline list in _spawn_order), nested under the existing _spawn_order row. This closes a visibility gap where a 21-second spawn order pass had no timed row above two seconds, so the tick report can now show exactly where those seconds go, supporting the push to keep every tick pass under sixty seconds. Verified with full mutation coverage and a live tick report showing both new rows with medians.

## v2.17.633 · 2026-11-04

### 2026-11-04 · 8c40a11dc829 · #9608 · @nestorcolt

**Tick report columns for late, abandoned, held, skipped and dropped writes**

This change adds new columns to the tick report so each pass now surfaces counts of writes that were late, abandoned, held, skipped, or dropped, giving the operator visibility into pass health beyond simple pass/fail timing. Tests were written first to pin down the expected report shape, then the reporting logic was extended to populate these fields from existing pass data, closing out task tc-g15 under the under-a-minute tick phase without altering the core scheduling loop.

### 2026-11-04 · 6fd9969e2d82 · #9652 · @nestorcolt

**Name the caller and holder in the tick lock stale error and journal each take and release**

When the tick lock goes stale, you'll now see exactly who tried to take it and who's actually holding it, instead of a bare error — and every take or release of that lock writes a one-line journal entry to stderr naming the caller and what happened. This makes future stale-lock incidents diagnosable from logs alone rather than requiring guesswork. Under the hood, lock reads now go through a typed helper instead of a cast, which also trims a few type errors from the codebase. This closes out task tc-g14 toward the under-a-minute tick phase.

## v2.17.631 · 2026-11-04

### 2026-11-04 · 80bb6f4290ea · #9663 · @nestorcolt

**Return the master stall pass as stall writes the engine applies while the master stays live**

The master stall step now returns its decisions as writes for the engine to apply, instead of mutating state directly: `master_stall.stalls` decides forget, stop, or retire for the live master without writing, `apply_stall` applies one decision, and `stall_writes`/`stall_writer` turn decisions into guarded compare-and-set writes keyed on the master name read. If the master changes before the write lands, the engine drops it with a `RevisionConflict` and recomputes it on the next pass, rather than corrupting state. This closes out the pure-steps task for the parallel engine, leaving the stall step safe to run concurrently with other steps.

## v2.17.629 · 2026-11-04

### 2026-11-04 · 42c1e6400516 · #9650 · @nestorcolt

**Rebind the hive daemon hive_id before every test**

This fix closes a flaky, test-order-dependent failure where `tests/hive/test_refresh.py` picked up a stale `hive_id` stub left over from earlier tick characterisation tests that monkeypatched `scripts.swarm.commands.hive_id`, because `scripts.hive.daemon` had bound its own module level reference to that function at import time. A new autouse fixture in `tests/conftest.py` rebinds `daemon.hive_id` back to the real `commands.hive_id` before every test, so each test starts clean regardless of execution order, eliminating the shard 17 failures seen on Python 3.12.

## v2.17.627 · 2026-11-04

### 2026-11-04 · 2bf6333b3e29 · #9622 · @nestorcolt

**Document the saved fleet red listing, the notice step budget and the status publish findings reuse**

This change updates the documentation to reflect behavior already shipped in the scale proof work: the tick claim filter now reads the saved fleet red listing via `fleet_red.saved_reader`, the notice step keeps its listing save within a measured thirty second budget, late steps drop their returned writes and cache saves, and status publish reuses health findings the pass already computed. It adds usage, limits, troubleshooting, and test coverage notes, plus reference index entries, so operators have an accurate record of what fifteen-agent scale proof actually does and why it stays fast.

## v2.17.626 · 2026-11-04

### 2026-11-04 · d073f36132e1 · #9628 · @nestorcolt

**Run the Tests mutation plan on the standard runner pool**

The Tests mutation-plan job now runs on the standard runner pool instead of the light pool, keeping its five minute timeout unchanged. Timing data showed the job intermittently timed out on light pods because their 250m CPU request meant it could get throttled to roughly 6.5% of a core under node contention, while the actual CPU work only needs about 14 seconds; standard pods request 2000m, avoiding that starvation. This should eliminate the sporadic timeouts seen on PR 9547 without changing shard or stats sizing behavior.

## v2.17.625 · 2026-11-04

### 2026-11-04 · cda4cddf2d55 · #9609 · @nestorcolt

**Raise a health finding for tick passes that keep ending early on the same missing value**

Swarm status now surfaces a new information-only health finding, kind `early end`, when several consecutive tick passes stop early on the same missing value, with the streak length controlled by `AGENTIHOOKS_HEALTH_EARLY_ENDS` (default 3). The heartbeat still gets stamped and nothing is blocked; the finding is purely visible so the stale watcher can notice a tick that keeps doing no work. A single full pass resets the streak. Includes tests, feature map entry, and docs updates for the new threshold.

## v2.17.623 · 2026-11-04

### 2026-11-04 · d03515863099 · #9610 · @nestorcolt

**Let the task update guard match size and group members**

This change extends the ledger's task_update guard so a write can require that a task's difficulty (size) and group_members are unchanged on the server, not just ownership fields as before. It adds defaults for tasks missing these fields, validates malformed guards with clear errors, and checks each matched field in `_guarded`. This matters because it lays the groundwork for atomic tick size and group release writes, letting future appliers safely compare-and-set these fields without race conditions, though wiring that in is deferred to a follow-up task while issue #9598 stays open.

## v2.17.620 · 2026-11-04

### 2026-11-04 · 792810298be5 · #9606 · @nestorcolt

**Document the source control Semgrep rule over scripts/tick**

This change updates `docs/reference/tick-adapters.md` to document that the `swarm-source-control-port` Semgrep rule now scans `scripts/tick` in addition to `scripts/swarm`, closing out the documentation debt left by PR #9597. It adds concrete failing and passing tick examples using the real `SourceControl.change` port call, explains the finding the scan reports, clarifies that the fixture grades pattern shapes while the repository scan grades the path include list, and updates the troubleshooting table to name both trees, so engineers working in `scripts/tick` understand how the gate applies to their code.

## v2.17.619 · 2026-11-04

### 2026-11-04 · c74d183069f4 · #9590 · @nestorcolt

**Reuse the pass's health findings in the tick status publish**

This change stops the tick status publish from recomputing health findings that the pass already gathered a moment earlier: the report step now passes along the stored findings, and status_report only calls findings() itself when none are supplied, with the same fallback preserved for callers that didn't capture them. It shaves roughly nine seconds off each pass by removing a duplicate computation of status.findings, directly advancing the goal of getting a full tick pass under one minute at scale.

## v2.17.617 · 2026-11-03

### 2026-11-03 · 1977278c62f6 · #9557 · @nestorcolt

**Release the claim of an agent its beating hive no longer lists**

This change fixes a gap where an agent assigned to a hive before that hive reported its host target could get stuck if the hive later started beating but stopped listing the agent among its members. The tick now detects this case via a new `Reports.vanished` check, treats it the same as a hive going silent, and reaps the agent: releasing its seat and reopening its claimed task while preserving its branch and work folder, so work isn't silently lost or left stuck in limbo.

## v2.17.614 · 2026-11-03

### 2026-11-03 · a6506ccdc9b2 · #9555 · @nestorcolt

**Move the size and group release tests onto the tick write path**

This change finishes the cleanup started in #9475 by moving the difficulty size and grouping release tests off the deleted `size_pass`/`release_pass` functions and onto the current tick write path, exercising `tasks.size_writes`/`tasks.task_writer` and `tasks.release_writes`/`tasks.group_writer` instead. The tick engine steps reference is updated to name the actual write functions and appliers rather than the removed passes. This keeps the test suite aligned with the real code path, removes dead reimplementations, and closes out the follow-up task left after the legacy passes were deleted, with mutation testing and review confirming no regressions.

## v2.17.610 · 2026-11-03

### 2026-11-03 · 0b3ad4ae3ff7 · #9528 · @nestorcolt

**Fleet red listing cache write moves behind an engine applier**

The fleet red notice step no longer writes its open pull request listing directly to the store; instead, `fleet_red.cached` returns the listing alongside any needed cache save, which flows through holds and task writes to a new `fleet_red.saver` applier that saves it under an NX guard with a ten minute expiry, raising a conflict if another pass already saved it. This completes the tick core plan's move toward engine-run steps that share no state, removing the last direct write from this step so parallel passes can never race on the listing cache.

### 2026-11-03 · 3790670b1530 · #9539 · @nestorcolt

**Let the protected grader accept the early mutation probe and replan stages as non gates (Refs #9536)**

This change extends `gate_protected.py`'s `MUTATION_STAGES` list to recognize `mutation-probe` and `mutation-replan` as valid non-gate stages, matching existing handling for `mutation-refine` and `mutation-shard`. It allows a branch head to declare these stages under `not_gates` while still requiring them in the `mutation` job's needs, with corresponding test coverage added for both new stages. This unblocks the upcoming Tests workflow update that introduces the probe and replan jobs themselves, which will land in a separate pull request.

## v2.17.608 · 2026-11-03

### 2026-11-03 · 861f05a17069 · #9537 · @nestorcolt

**Announce the protected grader blob that accepts the early mutation stages (Refs #9536)**

This change registers a new allow-listed hash for `scripts/gate_protected.py` in the protected-blob manifest, specifically the version whose `MUTATION_STAGES` tuple includes the four early mutation phases (refine, probe, replan, shard). It's a prerequisite step: the actual grader logic update in the next pull request can't land unless its exact blob hash is pre-approved here, keeping the frozen grader file tamper-resistant while still allowing the planned probe-and-shard mutation workflow improvements to proceed.

### 2026-11-03 · baf07ad8e644 · #9533 · @nestorcolt

**Size mutation preflight shards after the early tests from what they left**

This change fixes mutation preflight on branch pushes to size its shard jobs from what the early test stage actually leaves alive, rather than the worst-case estimate used before any tests ran. A new lightweight `replan` job merges early results, marks killed mutants as done with zero cost, and prices survivors from measured slice costs, fitting shards into the budget the slowest early job left. This collapses a two-wave, 49+49 job run into a single 40+21 job wave, cutting planned shard worker time from about 130,000 to 44,000 seconds with no mutants lost and more kills caught early.

## v2.17.606 · 2026-11-03

### 2026-11-03 · 052ed283086e · #9518 · @nestorcolt

**Test runtime observe on a remote worker its hive reports gone**

This change adds a direct test covering `HerdrRuntime.observe`/`status` for a remote worker whose hive report marks it gone, confirming it correctly returns `exited`, and also checks that with no hive reports at all `observe` returns `unknown`. It's needed because an earlier fix (#9506) changed the tick logic to check `Reports.gone` before calling `runtime.observe`, which meant the existing tick tests no longer exercised that gone-branch code path, tripping the coverage ratchet. This is a test-only addition with no production code changes, restoring coverage so the pipeline passes.

### 2026-11-03 · 6bcc4f6c151a · #9517 · @nestorcolt

**Run the post spawn ledger, GitHub, findings and metrics tick steps in the slow lane**

This change moves twelve post-spawn report steps (ledger events, done rechecks, progress checks, merge pass, doc report, findings, metrics, bottleneck status, snapshot job, etc.) into the slow lane, since none of them block spawn or are needed by a critical step. Command runner and quota notice stay critical because they run before spawn. The tick registry now also enforces ordering across lanes for readers and writers. This directly informs whether lane processes get built, since the decision hinges on critical lane CPU share staying above forty percent, measured in the next tick report.

### 2026-11-03 · 4be3124c8bbf · #9475 · @nestorcolt

**Tick steps return writes the engine applies with compare and set**

This change moves sizing and grouping steps away from writing state directly, having them instead return writes that the engine applies through per-domain compare-and-set appliers; if a write conflicts with what another step changed, it's dropped, logged on the step record with its reason, surfaced in step actions, and recomputed on the next pass rather than silently corrupting data. This is the first slice of the broader move to pure steps under the parallel engine, proving the pattern with a concrete conflict test before extending it to rank, phase, planning, fleet red, and stall steps in a follow-up pull request.

### 2026-11-03 · cffcc1094275 · #9506 · @nestorcolt

**Settle a worker its restarted hive reports gone instead of retrying retire**

This fix corrects a bug where a worker on a hive that restarted or dropped its pane would get stuck being retried for retirement indefinitely, since the tick's runtime lacked hive reports and so never detected the worker was gone. Now `_remote_gone_reason` checks `Reports(store.redis).gone(agent)` directly, so the tick correctly ends such records, releases claims, reopens unfinished tasks, and clears the retire-failure finding, rather than endlessly retrying a retire that always fails.

## v2.17.605 · 2026-11-03

### 2026-11-03 · 635b434ef675 · #9509 · @nestorcolt

**Grade oversized mutation plans in two runner waves instead of refusing them**

The mutation gate planner now runs oversized changes across two waves of the 40-runner pool (up to 80 shards, 216000 worker seconds) instead of refusing them outright, since queued shards don't count against timeout-minutes. Pull request counts in any remaining refusal now reflect this real 80-shard capacity, and a refusal only names a specific mutant when it genuinely can't be split to fit a shard. Kill-file collection and preflight seed copying were fixed to handle same-named files across shards. Verified against e2: 49 shards graded all 4618 mutants with no budget exhaustion, with CI node count unchanged at seven.

## v2.17.603 · 2026-11-03

### 2026-11-03 · d2ca9320bdc6 · #9492 · @nestorcolt

**Accept the focus only flag in the ledger API schema**

This fixes a schema bug where the ledger server rejected `focus --only` requests with a 400 error because `operation_schema` defaulted untyped fields to strings, while clients send `only` as a JSON boolean. The ledger schema now explicitly types `freeze_set`'s `only` as a boolean and `position` as the `top`/`bottom` enum matching `ledger_freezes.POSITIONS`, so valid requests pass validation while invalid values (non-boolean `only`, bad `position`) are still correctly refused. This unblocks the `agentihooks swarm focus --only` CLI workflow.

## v2.17.600 · 2026-11-03

### 2026-11-03 · 950d4c0f5424 · #9484 · @nestorcolt

**Seed the first Tests mutation plan of a pull request from the branch preflight kill memory**

When a pull request's first Tests run can't restore its own cached kill memory, it used to price every mutation split unit blind, pushing eleven of thirty-six e2 shards over budget. This change has mutation-refine mint a scoped token, locate the newest Mutation preflight run for the head commit (falling back to the branch) with live killer artifacts, download them before planning, and save them under the pull request cache with a distinct preflight suffix. The first run now plans from real evidence instead of guessing, and the final mutation job's cache save stays separate.

## v2.17.599 · 2026-11-03

### 2026-11-03 · c92aed7e72a6 · #9485 · @nestorcolt

**Document the default on hive host projection read and its failed projection cleanup**

This change documents the real behavior shipped in PR 9474 so operators know exactly what to expect when rolling out the host projection read. It records that the projection read now defaults on (only `false`/`0`/`no`/`off` disable it), explains how a failed write after fenced commit gets cleaned up via `forget_hosts` with fallback to the registry, lists the gaps cleanup can't cover, spells out the safe rollout order, and gives a concrete acceptance command with a measured passing result, so future operators can trust and verify the rollout without re-deriving behavior from code.

### 2026-11-03 · f7bf73ebb7a7 · #9482 · @nestorcolt

**Carry mutation kill memory between Tests runs**

This change makes the Tests workflow cache and reuse mutation kill-memory across runs, the same way mutation-preflight already does. Previously every shard was priced using a generic head-kill estimate instead of observed timings, causing 11 of 36 shards to blow their 1080s budget despite accurate per-unit costs existing. Now shards restore prior kill memory, upload their own observations even on failure or timeout, and the mutation job merges and saves them, so later runs plan from real data. First runs on a new PR still plan blind, but subsequent runs should stop exhausting budget.

## v2.17.598 · 2026-11-03

### 2026-11-03 · 761b429e81c4 · #9479 · @nestorcolt

**Reserve shard setup time when sizing mutation shards**

This change fixes the mutation shard planner, which was packing shards to the full `workers * budget` figure without leaving room for mutant generation, clean/forced-fail runs, reporting, and tail effects, causing five shards to run out of time and leave mutants ungraded. It introduces a 180-second per-shard setup reserve so capacity is computed as `workers * (budget - 180)`, applied consistently in shard counting, the fit loop, and overrun messaging. This raises the plan from 32 to at least 38 shards, still under the 40-runner ceiling, and should eliminate budget_exhausted failures on rerun.

## v2.17.596 · 2026-11-03

### 2026-11-03 · 01e7409aacec · #9473 · @nestorcolt

**Document the source control port tools, its swarm callers and the gh command gate**

This change adds documentation to the tick adapters reference covering the full source control port delivered under task tc-d4: all twenty `SourceControl` operations and their underlying GitHub calls and records, the enqueue-before-merge rule for branches with a merge queue, every swarm caller of the port with its builder, deadline and refusal, and the `swarm-source-control-port` Semgrep gate with its now-minimal allowlist. It matters because it gives operators a single, accurate reference for how GitHub access is gated, declared, and tested, closing the loop on the port work and making the gate's intent auditable going forward.

## v2.17.595 · 2026-11-02

### 2026-11-02 · 93312a65d28c · #9292 · @agenticore-app

**Run tick guards on every tick pull request through the required gate**

Tick equivalence now runs as a required check on every pull request touching the tick engine, its steps, the registry, swarm tick modules, tick scenarios, the equivalence script, or the load test, instead of only on manual dispatch. It executes inside the writer lock job, so a failure there automatically turns the existing required gate red without touching the protected grader itself. This closes the gap that let a tick-breaking pull request merge with no equivalence run at all, as proven by a planted fault that now correctly fails the gate while a clean head stays green.

### 2026-11-02 · fc16740309a9 · #9388 · @nestorcolt

**Read the merge queue through the GitHub adapter and shrink the source control allowlist to the adapter**

This change finishes moving the merge queue's GitHub calls behind the source control adapter: graphql queries now run through the adapter's `graph` tool and REST calls through its `download` tool, both billed to the reader via `github_reads.calling`, with the old `_RunGraph` helper removed in favor of passing the adapter directly. The Semgrep allowlist for direct GitHub access now covers only the adapter and its cached reader, locking in the boundary so no other code can call GitHub directly, with a test pinning that allowlist.

## v2.17.594 · 2026-11-02

### 2026-11-02 · 970ac9011870 · #9463 · @nestorcolt

**Pin old layout registry writes, cold host read commands and retry jitter**

This change adds three regression tests covering behavior already shipped in the execution registry, with no production code added. It pins that archive and lease fenced rows are still written to the old layout document and readable by both `fencing.read` and the record port, locks the exact Redis call sequence (and count of 5) for a cold host scope read, and verifies the real retry jitter varies within `uniform(0.001, 0.032)` with no trailing sleep. It also tightens the member scope type baseline from 2 to 1 to match measured behavior, closing three spec gaps left from the registry's original review.

### 2026-11-02 · 73cf77da8d59 · #9464 · @nestorcolt

**Document tick steps reading the ledger view and the whole ledger state gate**

This change adds reference documentation for the tick-engine's ledger view and whole-ledger-state gate, covering the eight view parts, `view.holding()`, the `pass_state` read table, the widened `parts` export, and the full gate mechanics: what counts as a whole-ledger read, the shrink-only allowlist, grading, output, threshold pins, and how to remove a read. It also adds troubleshooting guidance and test references, plus an index entry and changelog fragment, so operators and contributors have an accurate, verified record of the already-merged behavior from PR #9345, reducing confusion when auditing or extending which steps touch the ledger.

## v2.17.593 · 2026-11-02

### 2026-11-02 · 2a6326b9f65f · #9465 · @nestorcolt

**Document execution registry and hive scope on records**

This PR documents the execution registry and hive scope work already shipped in #9279: it explains how execution now reads through the records port on both layouts, how hive placement reads use a hashed `hosts` projection gated by `SWARM_HOST_PROJECTION_ENABLED`, and how a jittered retry handles fencing conflicts. New pages cover testing and troubleshooting, the fencing-records reference lists the records port callers and the retry row, and the reference index gains three entries, giving operators a clear record of the behavior that cut hive scope read latency from 20ms to under 5ms median.

## v2.17.591 · 2026-11-02

### 2026-11-02 · dff7ec2ddcd3 · #9416 · @agenticore-app

**Clear comments in the install target adapters**

This change sweeps all whole-line comments out of the five install target adapter modules (`scripts/targets`), relocating their content into the docstrings of the units they describe, dropping section banners, and trimming stray history like dates and ticket numbers; the two cold-path import comments are kept per prior precedent. No executable lines changed, confirmed by syntax-tree comparison. One test was strengthened to pin the copilot hook's `timeoutSeconds` value at 30, and the comment-free-paths registry now covers these modules, keeping the codebase's comment-free standard enforced going forward.

## v2.17.589 · 2026-11-02

### 2026-11-02 · 68b6af7aa7c1 · #9412 · @agenticore-app

**Fail the whole ledger read gate when the base lacks its allowlist**

This change closes a self-grading loophole in the whole ledger read gate: previously, if the protected base branch lacked its own allowlist, the gate would fall back to trusting whatever the head branch claimed, letting a head script effectively grade itself. Now a missing base allowlist simply fails the gate outright. This matters because that fallback was only ever meant to bootstrap the gate's own rollout, and leaving it in place after that point let an attacker-controlled head branch bypass the allowlist check entirely by targeting a base without one.

## v2.17.586 · 2026-11-02

### 2026-11-02 · 699dbac59add · #9393 · @agenticore-app

**Clamp negative job durations and read runner minutes with the job token**

This change fixes the CI runner minutes measurement used to track efficiency against the 100 euro per day Oracle budget. A job whose recorded completion time preceded its start was producing a negative duration, which had thrown off a pull request tier reading by over 1188 minutes; the fix clamps such cases to zero seconds so the metric stays accurate. Additionally, the ci-minutes workflow now accepts a job token input, letting a measurement window be read using the job's own token rather than hitting the App installation's rate limit, keeping the ongoing measurement runs reliable.

### 2026-11-02 · bd97fca24b43 · #9389 · @agenticore-app

**Record the cause when a worker probe container misses readiness**

When a worker probe container fails to become ready, `supervision_proof.ready` previously just raised a bare timeout error with no context, making it hard to diagnose the failure. Now it captures the last readiness snapshot (or the snapshot error), the container's process list, and the last 40 log lines, each bounded by a time limit, and includes that evidence in the raised exception. This doesn't change pass/fail behavior, but the next time a worker probe times out, the uploaded evidence will show the actual cause instead of requiring guesswork.

## v2.17.585 · 2026-11-02

### 2026-11-02 · 2374b33699f7 · #9370 · @agenticore-app

**Let the protected grader accept the merged mutation stages as non gates**

This change updates `gate_protected.grade` so the protected grader no longer blocks pull requests introducing the new `mutation-refine` and `mutation-shard` jobs added in PR 9365. Previously, any non-gate entry had to already exist on the base branch, which broke lint since these jobs run outside Gate — Required by design. Now the grader permits them specifically when Gate — Required needs `mutation` and the head `mutation` job needs that stage, keeping the exception narrow while unblocking the mutation-shard budget work. All other new non-gate entries still require an existing base entry, and new tests cover gated, merged, and non-mutation cases.

### 2026-11-02 · 3c3ab8a7bf65 · #9383 · @agenticore-app

**Announce the protected grader and reuse blobs that admit the split unit steps**

This registry-only update records the blob hashes for `scripts/gate_protected.py` and `scripts/ci_reuse.py` from branch `ci-323133-3649` into `tests/registry/FROZEN_GATES.json`, formally announcing the protected grader and letting later steps reuse these blobs. It exists purely to satisfy the frozen gate protocol, allowing the actual gate change admitting split mutation unit steps in Gate — Required to be submitted as its own follow-up pull request, which then feeds into activation in #9382.

## v2.17.584 · 2026-11-02

### 2026-11-02 · b502e850eedc · #9345 · @nestorcolt

**Steps read the pass ledger view; gate whole ledger state reads**

This change makes tick steps and swarm helpers read a held per-pass snapshot of the ledger (freezes, priorities, follow ups, alerts, overview) instead of repeatedly pulling the whole ledger state, with `pass_state` falling back to a full read only when no view is held, so behavior outside a pass stays the same. A new `no_whole_ledger` check enforces this going forward, counting remaining whole-ledger reads against a shrink-only allowlist (currently 11 reads in 5 files, none in tick), reducing load and catching regressions early. One known gap remains: `freeze.watched` still reads a watched peer ledger whole, tracked as a follow-up.

## v2.17.582 · 2026-11-02

### 2026-11-02 · 5d07c35e2013 · #9385 · @agenticore-app

**Announce the protected grader blob that keeps base mutation stage entries (Refs #9324)**

This change registers blob f009486c of scripts/gate_protected.py in tests/registry/FROZEN_GATES.json, marking it as a trusted frozen gate grader. That blob implements the reviewed fix ensuring a base mutation stage entry keeps its original expiry via setdefault, preventing a pull request from silently extending it. Since the frozen gate check only trusts blobs already announced on dev, this entry must land first so the dependent grader PR #9370 can pass its own gate check cleanly.

## v2.17.579 · 2026-11-02

### 2026-11-02 · a8c2935df89c · #9361 · @agenticore-app

**Read the dead stream until the over-cap redelivery is fetched**

This fixes a flaky NATS contract test that intermittently failed because the dead-letter stream was read only once, before the server's over-cap redelivery had actually arrived; under load or after an expired pull, the letter could land late and the single read would find nothing. The test now retries the take-and-read-dead-stream cycle for up to six ack-wait intervals (3.6s on NATS), so a late redelivery is caught without weakening any assertions. The memory backend is unaffected since it uses a fake clock and finds the letter immediately.

### 2026-11-02 · e5fbeec85aa0 · #9352 · @agenticore-app

**Turn automatic snapshots off in the swarm cli test fixture**

This change disables automatic snapshotting in the swarm cli test fixture by setting `AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES=0`, fixing a flaky test where the tick's snapshot step, run inline on a cold worker, exceeded its time budget and caused the engine to abandon the step, dropping the tick's actions and triggering a `KeyError`. Since no swarm cli test actually exercises automatic snapshots, disabling it removes an unnecessary source of timing-dependent failures and lets the late handoff redirect test pass reliably on first run.

## v2.17.578 · 2026-11-02

### 2026-11-02 · 167efdbe8118 · #9343 · @agenticore-app

**Fail the mutation shard merge on a short or unmeasured shard**

This change hardens the mutation shard merge step so it no longer silently accepts a shard whose report claims success but actually graded fewer mutants than it owns, or carries no measurement at all. `merge.main` now fails and lists every such shard via `short_shards`, catching previously undetected incomplete coverage before it masks real mutants surviving undetected. `merge_reports` itself is untouched, so downstream consumers like `mutation_wait` and replay keep their existing completeness checks. Verified with planted short and unmeasured shard tests going red, and a complete run staying green.

## v2.17.574 · 2026-11-02

### 2026-11-02 · 1d6375b61a05 · #9322 · @nestorcolt

**Hold a tick step whose earlier run is still alive**

Previously, if a tick step ran past its time budget, the next pass could start that same step again while the old run was still going, which for a step like placement meant it could spawn twice. The engine now tracks each step's running thread by name under a lock; if an earlier run is still alive when the next pass starts, it returns a new `held` outcome instead of starting a second thread, and resumes normal runs once the earlier one finishes. This closes a real race that let a slow step overlap itself across passes.

## v2.17.572 · 2026-11-02

### 2026-11-02 · e8753f43f9f9 · #9321 · @agenticore-app

**Refresh the hive ready marker from the headroom thread during long beats**

This change fixes a readiness bug where a long agent launch inside the daemon beat could leave the hive ready marker stale past its sixty-second freshness window, causing rollout readiness checks to fail even while the hive was actually serving. Now the headroom publish path calls a new refresh_ready function after each successful publish, touching the marker independently of the launch step, so it stays fresh regardless of how long dispatch.poll takes. It only touches the file once it already exists, preserving the original behavior that readiness starts on this process's first successful beat.

## v2.17.570 · 2026-11-02

### 2026-11-02 · 085fdfa8e901 · #9316 · @agenticore-app

**Document measured tick budgets and spawn prerequisites (Refs #9285)**

This change adds reference documentation for the tick engine's step budgets and intervals delivered in #9278: a new `docs/reference/tick-engine-steps.md` explains how each step's budget is derived from measured p95 latency plus headroom, lists the declared intervals (60, 120, 600 seconds), gives configuration examples, describes late-worker and overlap behavior, and documents spawn's prerequisites and the forty-second bound, plus troubleshooting guidance. The reference index and swarm pillar doc are updated to link to it. This matters because it makes the engine's timing guarantees—especially that spawn is never starved by slower steps—visible and verifiable to operators and future contributors.

## v2.17.569 · 2026-11-02

### 2026-11-02 · 6644444ff98a · #9278 · @nestorcolt

**Bound each tick step by its measured budget so spawn starts by forty seconds**

This change gives every registered tick step a measured time budget (derived from real p95 run times, with intervals from the plan table) and runs each step in an isolated daemon thread capped at that budget, so a slow or hung step gets recorded as late or abandoned instead of blocking the pass. Spawn's needs are trimmed to just judge, orphans, and preempt, guaranteeing it starts within forty seconds even if an unrelated step runs long. This closes issue 9220 and ensures spawn can no longer be starved by slow steps, unblocking stage two of the rollout.

## v2.17.566 · 2026-11-01

### 2026-11-01 · 67fb3d888da3 · #9299 · @agenticore-app

**Remind seated sessions to read seat notes on every user prompt**

This change adds an automatic reminder on every user prompt in a session bound to a swarm seat, so lane agents (eng, ci, master, planner, dispatcher) see a one-line nudge naming their swarm's learned notes command before making any tool calls. It runs as a UserPromptSubmit step right after operator steps, routed through the shared context-injection path so it works consistently across Claude, Codex and Copilot. This prevents wasted tool calls re-deriving context already captured in seat notes, and new tests confirm seated sessions get the line while unseated ones don't, across all three targets.

## v2.17.563 · 2026-11-01

### 2026-11-01 · 6cd258b2c2ec · #9273 · @nestorcolt

**Hold spawning when tick pass p95 exceeds the stage budget**

This change pauses new worker spawning whenever the p95 of the last ten completed tick passes exceeds the rollout stage's time budget (S1 384s, S2 240s, S3 120s, S4 60s), keeping this hold separate from transient host holds so each is tracked and cleared independently. It notifies the master once per breach with retry-safe delivery and automatically lifts the hold once tick performance recovers, preventing runaway spawning during slow rollout stages while avoiding noisy or duplicate alerts.

## v2.17.562 · 2026-11-01

### 2026-11-01 · 55f90c828b8a · #9277 · @agenticore-app

**Document per record fencing keys and the fenced batch**

This change adds a new reference page documenting how per-record fencing keys and the atomic fenced batch work, covering the Redis key layout, the Lua script's lease/epoch/revision checks, how fencing.write translates changes into puts, deletes, and reads with retries, the one-time migration path, inspection commands, measured bytes per change, and known limitations. It links this page from the reference index and the swarm-v2 execution-identity doc. This matters because it gives operators a verified, checked-against-source explanation of behavior already shipped in PR #9249, closing the documentation gap tracked in issue #9276.

## v2.17.561 · 2026-11-01

### 2026-11-01 · bc83baf076c5 · #9271 · @nestorcolt

**List open pull requests through the source control port in fleet red**

Fleet red's open-pull-request check now goes through the source control port instead of shelling out to `gh pr list`. The port adds a new read tool, `open_changes`, which the GitHub adapter answers with a single GraphQL query (capped at 200 PRs, matching the old limit) covering each PR's newest-commit rollup checks, and which the fake answers for tests. Fleet red uses this with the same 60 second deadline and unchanged red-check rule, surfacing stack port errors instead of the old `ReadError`, and drops off the Semgrep source control allowlist, leaving six callers still pending the same migration.

## v2.17.560 · 2026-11-01

### 2026-11-01 · e6d19c945d9c · #9272 · @agenticore-app

**Restore coverage of competing fencing document creation**

This change adds a test case to fencing.read that re-establishes coverage lost during a previous push: it verifies that when the initial document creation loses a race to a competing writer, the code correctly recovers from the resulting StateConflict and returns the competing document unchanged rather than overwriting it. No production logic changed, only test coverage was restored to satisfy the coverage-ratchet check that previously flagged two untested lines, confirmed via mutation testing showing the touched lines are properly exercised.

## v2.17.556 · 2026-11-01

### 2026-11-01 · f6d70a31a48b · #9211 · @nestorcolt

**Run the tick's start and observation steps as registered engine steps**

This change refactors the tick's start and observation logic out of hand-written inline calls into formally registered engine steps, moving each step body verbatim into dedicated `step_*` functions organized under `scripts.tick.steps.observe`, with an adapter that passes parameters by name and preserves legacy execution order and exception propagation. It matters because it makes these steps consistent with the engine's step framework, improving testability and traceability while keeping behavior identical to the previous implementation, as verified by tick equivalence tests and a planted-fault regression test that confirms failures are still caught correctly.

## v2.17.554 · 2026-11-01

### 2026-11-01 · 0a840aea3e0d · #9246 · @nestorcolt

**Hand the tick wrapper steps after fencing the fenced runtime**

This fix closes a regression from pull request 9225: after the fencing step ran, the wrapper's pass state was still carrying the pre-fencing runtime, so later steps—ledger watchdog, ledger probe, reboot pass, and the event/metrics steps—were operating on the unfenced runtime and ledger instead of the fenced one. The change updates the pass state to take the fenced runtime with the fenced ledger, ensuring all downstream steps see consistent, properly fenced state rather than silently reverting to pre-fence data.

## v2.17.550 · 2026-11-01

### 2026-11-01 · 6b86ac25c522 · #9236 · @agenticore-app

**Document the tick ledger view and export parts**

This change adds the documentation for the Tick ledger view feature delivered in #9224, giving operators a clear reference for how the system avoids rereading the whole ledger on every pass. It covers the stored view file location under the scheduler runtime folder, the refresh table and its full-read fallback conditions, the HTTP 400 skip behavior, and the export parts request/reply shapes including the 256 generation change window. It also adds a check script, troubleshooting guidance, tests, a reference index entry, and a changelog fragment, so the delivered behavior is now fully documented and verifiable against merged dev.

### 2026-11-01 · c5f6822cae33 · #9231 · @nestorcolt

**Add run listing and run cancel port tools and move the panic cancel onto the port**

This change extends the source control port with `latest_runs` and `cancel_run` tools, letting the GitHub adapter fetch and cancel workflow runs through audited, deadline-bound calls rather than raw `gh run list`/`gh run cancel` commands. Panic's fleet-wide cancel logic (`cancel_runs`, `tick_pass`, and the panic button) now routes through this single port per repository under a sixty-second deadline, with matching fake support and effect-registry entries. This shrinks the shell-call allowlist further, keeps GitHub access auditable and testable, and moves the project closer to fully eliminating hardcoded GitHub CLI usage outside the adapter.

## v2.17.549 · 2026-11-01

### 2026-11-01 · 866f11b0e334 · #9213 · @nestorcolt

**Run the tick's master and dispatcher seat steps as registered engine steps**

This change converts the tick's master and dispatcher seat logic—eleven hand written calls spanning masters, master seats, dispatch seat, and master watch—into registered engine steps defined in a new `scripts/tick/steps/masters.py` module, with each tick site reduced to a single extend call that runs the group and surfaces exceptions properly. This shrinks the tick module's complexity (type baseline drops from 3496 to 3490), keeps execution order and behavior identical as verified by tick equivalence and planted-fault tests, and sets up a clean path for a follow up to remove the temporary untyped `SEAT` namespace once the seat modules are fully typed.

### 2026-11-01 · cb15ee2bea3d · #9224 · @nestorcolt

**Patch a stored tick ledger view from one export read of named parts**

Each tick pass now patches a cached ledger view (tasks, metadata, phases) with a single delta export since its last generation, instead of re-reading the whole ledger every time. The export route gains an optional `parts` filter so callers fetch only what they need, and the view logic falls back to a full read only when the server's change window no longer covers the gap. This cuts CPU and contention on large ledgers, letting parallel waves run without colliding, and unblocks the next stage of the rollout; servers predating this change degrade gracefully with a stderr warning rather than failing.

### 2026-11-01 · e9a97ee92519 · #9232 · @agenticore-app

**Document the empty registry tick integration contract**

This change updates the tick adapter documentation to fully describe the empty registry engine contract delivered in #9201: the seven ordered group call sites (start, observe, agents, masters, tasks, place, close), the wrapper-before-and-completion-only-after pattern, fresh empty views per group, and the independent 600 second deadline each group gets. It also adds internal usage notes, configuration limits, early-return behavior, troubleshooting guidance, and the golden equivalence evidence proving byte-identical output with no steps registered, while explicitly scoping that empty-registry guarantee to this delivery so future work registering real steps isn't mistakenly assumed to preserve it.

## v2.17.548 · 2026-11-01

### 2026-11-01 · 2ee703361052 · #9221 · @nestorcolt

**Read renewed Codex tokens in balance like the Claude rows**

This change fixes `agentihooks balance` so Codex account rows pick up freshly renewed login tokens instead of a stale shell environment, matching how Claude rows already work; previously, logging into a Codex account in a new shell wouldn't show up until the old shell was closed, now it correctly reports status like OPEN, Pro, 83 percent of the week immediately. It also resolves a type-checking regression in the tick module caused by a prior refactor, suppressing now-irrelevant unused-function and unused-import warnings and lowering the strict type count baseline so pull requests from dev stop failing the type gate.

## v2.17.547 · 2026-11-01

### 2026-11-01 · fcfc09affd1d · #9217 · @agenticore-app

**Confirm the frozen controller termination from the container runtime in kind smoke**

This fixes an intermittent kind smoke failure where, after the liveness probe restarted a frozen controller, Kubernetes sometimes reports a new container with an empty `lastState`, so the script couldn't confirm the old container's termination. `kind-smoke.sh` now polls for up to a minute, falling back to the kind node's container runtime (`crictl ps -a`) to check if the old container exited or was removed, before releasing the tick lock. The failure message also now reports the current id, last terminated id, and runtime state, making future diagnosis faster and reducing flaky red runs on the helm-kind smoke job.

## v2.17.544 · 2026-11-01

### 2026-11-01 · e79ef3b830de · #9196 · @nestorcolt

**Build every swarm gh command through the GitHub adapter and ban the builder outside it**

This change routes every swarm gh command through the GitHub adapter's command builder, and adds a Semgrep rule that forbids using that builder anywhere outside the adapter, with a shrinking allowlist covering thirteen caller files plus the adapter itself. Publish's merged-branch read and the panic fix's branch read now go through the source control port, so an unreadable fix branch correctly reports a failed panic cancel. Health checks still use gh pr checks pending commit-status support. This moves the project closer to eliminating hardcoded GitHub calls, per the adapter gate task.

## v2.17.542 · 2026-11-01

### 2026-11-01 · ea63bbb18ad8 · #9194 · @agenticore-app

**Document the tick source control port and the GitHub adapter**

This change adds documentation for the source control port and its GitHub adapter introduced in PR #9166, covering the provider-neutral records, the nine operations split by read/write effects, and how GitHubSourceControl handles audited gh calls, timeouts, paging, merge queue behavior, tag listing via git ls-remote, and error handling. It also documents the first consumer (swarm stack change used by park and publish), the FakeSourceControl test defaults, and adds troubleshooting entries, a reference index row, and a changelog fragment, giving operators a clear map of how source control effects are declared and swapped between providers.

## v2.17.540 · 2026-11-01

### 2026-11-01 · ef39ec8cea30 · #9188 · @agenticore-app

**Document the tick runtime and processes adapters**

This change updates the tick adapters reference documentation to cover behavior already shipped in PR #9161, describing how RouterRuntime handles arguments, operations, unknown handles, launch request keys, outcome passthrough, and single deadline checks, plus how PassProcesses performs scan and rescan so each tick does exactly one process scan shared across steps rather than a scan per step. It adds the declared effects rows, fakes, troubleshooting entries, index entry, and a changelog fragment, giving operators and contributors an accurate, trustworthy reference for how these adapters actually behave rather than leaving the delivered seam undocumented.

## v2.17.539 · 2026-11-01

### 2026-11-01 · dc405c20089b · #9183 · @agenticore-app

**Retry worker image tool downloads on a cut response body**

This change fixes a worker-image build failure where tool downloads would die on a cut response body, raising http.client.IncompleteRead, which the fetch retry loop didn't treat as transient. Now fetch also retries IncompleteRead and ConnectionResetError using the same five-attempt backoff already applied to 5xx responses and timeouts, while permanent HTTP errors, DNS failures, and checksum mismatches still fail immediately. This should prevent flaky build breaks caused by truncated downloads over unreliable connections.

## v2.17.538 · 2026-11-01

### 2026-11-01 · 34a2f997caf3 · #9181 · @agenticore-app

**Document the inbox, llm, metrics and host tick adapters**

This change adds a new reference page documenting the tick adapters introduced earlier (StoreInbox, ApiLlm, SpoolMetrics, JobHost, and local_host), covering their operations, return values, errors, declared effects via Tools.for_effects, their fakes, and the import check that keeps tick steps from reaching into the adapted modules directly, plus troubleshooting guidance. It also adds an index row and a changelog fragment. It's documentation only, verified by running the page's own examples against current code, so it carries no runtime risk but gives operators and contributors a clear, tested reference for how these adapters behave and fail.

## v2.17.535 · 2026-11-01

### 2026-11-01 · 0242bb8836e7 · #9153 · @nestorcolt

**Record bounded tick costs and report pass gaps**

This change adds durable visibility into tick performance by recording one finished entry per tick step plus one pass summary per run, each written into capped per-swarm Redis streams (bounded to 50,000 records) so history doesn't grow unbounded. A new CLI command, agentihooks swarm SLUG tick-report, surfaces this data as per-step counts, median and p95 latency, CPU share, and pass-level p95 and gaps, making it possible to see exactly where time and CPU go on the live tick and catch regressions before they spread, which is the foundation the rest of the measured-and-guarded phase depends on.

### 2026-11-01 · 11e4d6f52763 · #9150 · @agenticore-app

**Replay tick golden scenarios in an advisory equivalence job**

This adds a new workflow-dispatch-only CI job that replays all twenty four canonical tick golden scenarios concurrently on a chosen base and head, comparing their outputs to prove equivalence before any phase B move pull request merges, and verifies the check actually catches regressions by failing outward when a reap action fault is planted. It runs independently of the existing frozen ledger equivalence workflow and required gates, so nothing already protecting merges is touched, while giving every future move PR a concrete, attachable proof run id showing base and head behave identically.

## v2.17.534 · 2026-11-01

### 2026-11-01 · 0343ad72fa2c · #9165 · @nestorcolt

**Read externalized archive history in fenced execution lookups**

This change fixes a reader gap left by the fencing archive migration: `TaskAuthority._execution` and `OperationJournal._current` were still looking for execution rows only in the raw document, so archived executions wrongly fell into the "unknown identity" branch instead of being recognized as stale. A new shared helper, `fencing.execution_row`, now checks current rows, then the inline archive, then the external archive history, without writing back to the document, and both readers use it. This closes the last gap exposed by the archive migration, keeping task authority admission and the operation journal correct for archived executions while leaving the stored document shape unchanged.

## v2.17.532 · 2026-11-01

### 2026-11-01 · dfdddf09cd01 · #9163 · @nestorcolt

**Add inbox, llm, metrics and host tick adapters behind deadline ports**

This change wires the inbox store, LLM classifier, metrics spool, and host jobs behind the tick system's deadline-aware ports, so tick steps call through uniform adapters instead of touching those implementations directly. Each adapter rejects calls once its deadline has passed, and only the classifier call passes along remaining time to its underlying HTTP timeout. An AST-based test enforces that no tick step module bypasses these adapters with direct or relative imports, with a planted fault proving the check works. Wiring the adapters into the actual tick composition root is left as follow-up work.

## v2.17.531 · 2026-11-01

### 2026-11-01 · 83dbf1e5bd46 · #9157 · @nestorcolt

**fix: make agentienv's multiline check shell-neutral so zsh can source the block**

This fix replaces the multiline-value check in the agentienv rc block, which previously relied on bash-only features (`compgen` and `${!name}`), with a portable awk one-liner that scans exported environment variables for embedded newlines. The old check broke on macOS's default zsh shell, causing a "command not found" error when sourcing the block, as seen in the Smith matrix run against v2.17.527. The new approach works identically under bash and zsh, keeps the existing filtering and warning logic intact, and never exposes value text outside awk. New tests confirm the check is shell-neutral and that zsh can source it without errors.

## v2.17.530 · 2026-11-01

### 2026-11-01 · 6f5b56f55f75 · #9149 · @nestorcolt

**Open Claude seats from the week when no five hour window is reported**

This change fixes a seat-allocation bug introduced after Claude dropped the five-hour window from Max account reporting: previously, accounts lacking that window were treated as unknown and skipped, silently starving the fleet of seats and leaving tonight's fifteen-agent tick plan far short of capacity. Now, session cap, routing, account state, and the session quota policy fall back to opening seats from the current week when no five-hour window is reported, while still honoring explicit rejections and respecting real reported bands when present, restoring full seat availability.

## v2.17.529 · 2026-11-01

### 2026-11-01 · 07e0adfc1e53 · #9155 · @agenticore-app

**Define tick ports and enforce declared tool effects**

This change establishes nine typed external ports for tick steps, each with mandatory deadlines, so every outside system interaction goes through a well-defined, swappable contract rather than ad hoc calls. Unsupported capabilities now return explicit answers instead of silent failures, and Tools enforce declared effects by refusing writes outside their stated scope while still allowing reads. Recording fakes cover all ports for deterministic testing, with fake_tools able to mirror the same effect restrictions. This locks in the contract that dependent engine and adapter work will build on, catching undeclared-effect misuse early through tests rather than at runtime in production.

## v2.17.528 · 2026-11-01

### 2026-10-31 · 1e6ecd36ab8a · #9135 · @agenticore-app

**Define tick step contracts and validate dependency waves**

This change introduces typed tick step contracts (Step, Domain, Lane, Context, Write, Result) plus a Registry that validates steps before they can run: it rejects duplicate names, unknown or cyclic dependencies, and same-lane steps writing a shared domain without an ordered dependency path, then computes safe execution waves respecting order and registration sequence. A Deadline type with clamped remaining time and non-extending child deadlines is also added. This establishes a guarded boundary for scheduling future tick execution safely; wiring the actual engine execution is deferred to a later change.

### 2026-10-31 · 518902c206e5 · #9142 · @agenticore-app

**Characterise swarm tick passes with canonical goldens**

This change adds a safety net ahead of upcoming structural changes to the swarm tick logic: it introduces twelve scenarios run through both tick entry points, using fake Redis, ledger, runtime and Herdr, and commits canonical JSON goldens of the resulting actions and state writes. A new feature entry registers baseline and dropped-reap-action checks, and an exported output lets other tests compare against the same goldens. This ensures any future refactor that silently drops an action, like removing the first reap, is caught immediately rather than discovered later.

## v2.17.526 · 2026-10-31

### 2026-10-31 · 56a7b44d795b · #9116 · @agenticore-app

**Keep workstation and hive pinned tasks off events hive offers**

This change fixes a bug in the events engine where tasks marked as workstation-only, hive-pinned, or needs-pinned could be offered to, claimed by, or admitted onto hives that could never run them, leaving orphaned claims with no agent. Now offer generation, spoke takes, and hub admission all honor these three flags consistently, and the workstation tick itself handles launching workstation tasks under events. This prevents stuck claims and ensures tasks land only where they're actually runnable, matching the legacy engine's behavior.

### 2026-10-31 · db667f7fb6ed · #9130 · @agenticore-app

**Bound Redis state history and trim old document copies**

This change trims Redis document history retention from 64 rows down to just the current document and one prior revision, reducing memory usage significantly. A maintenance routine now safely removes excess old entries using atomic single-row deletions and a resumable cursor, processing up to 16 entries per run by default (max 128), so operators can repeatedly invoke it until both cursor and removed count reach zero. This matters because unchecked history growth was straining Redis memory, and the fix is irreversible for discarded revisions, so verify backups or acceptable data loss before running cleanup broadly.

### 2026-10-31 · bc66b2def2d2 · #9123 · @nestorcolt

**Reap process timers abandoned for an hour so scheduler documents stop growing**

This change fixes scheduler documents growing unbounded because failed `process_timer` starts or retires under write contention left orphaned entries behind, which bloated the shared entries document, slowed every write under the bucket-wide WATCH, and caused the observed scheduler delivery lag. Now a busy `Scheduler.run_due` pass also reaps `process`-owned timers that are finished or never started once they're an hour or more past due, using the same removal path as normal retirement, so the document stops accumulating leaked entries and write latency stays bounded.

### 2026-10-31 · d96138f5b397 · #9118 · @agenticore-app

**Open the inbox seat bus off the ledger request path behind one lock**

This change fixes a ledger stall: the inbox seat publisher used to open its NATS connection inside the ledger request thread with no lock, so a down bus made every write wait out the full connect timeout, and concurrent writers each started their own connect. Now a single background daemon thread opens the bus under one lock; only the triggering sender waits, capped at 0.25s, and others return immediately. If the bus isn't open, the event drops and relies on the existing Redis wake-outbox replay to deliver it later. Ledger writes now stay fast even when the bus is down.

## v2.17.525 · 2026-10-31

### 2026-10-31 · 37ee75d4c899 · #9033 · @nestorcolt

**Select pull request tests by the files they read as data**

This change closes a gap in pull request test selection by tracking not just files a test imports, but files it reads as plain data, since those reads previously went unnoticed and caused real failures to slip through unselected (29 merge groups, 35 failing tests over the week studied). The coverage recorder now distinguishes genuine imports from data opens using call-frame heuristics, `ci_select` pulls in every test whose recorded run touched a changed file, and manifest-based reuse checks now consult these recorded reads before falling back to source-unit comparisons, tightening selection accuracy without over-selecting on shared files everyone reads.

## v2.17.524 · 2026-10-31

### 2026-10-31 · 4d0d1fc2e730 · #9049 · @nestorcolt

**Read coverage ratchet base sources through one git cat-file batch**

This change replaces the coverage ratchet's per-path `git show` reads with a single long-lived `git cat-file --batch` process that serves every source lookup for a revision, and has `renamed` build one source per revision instead of one per path. Output stays byte-for-byte identical to the old reader, but it cuts process spawning dramatically: a full-source probe dropped from 11.98s to 1.38s, and the dev test shard's wall time fell from 26.5s to 22.6s, so CI's "hold every line the base ran" step should get noticeably faster without changing results.

## v2.17.523 · 2026-10-31

### 2026-10-31 · 5b9f5adc6266 · #9113 · @nestorcolt

**Index tasks and agents once per metrics row builder instead of scanning per row**

The metrics row builders in scripts.swarm.metrics_swarm were scanning the full agent history on every row to find a matching task or owning agent, which made them scale linearly with history size; on rig-grade-swarm this pushed metrics._collect to about 85-95 s and caused run_tick to brush against its 450 s deadline, missing it twice. This change adds one-time indexes (_Tasks, _Owners) built per builder instead of per row, cutting measured runtimes from seconds down to tens of milliseconds while producing byte-identical output, verified against live inputs and a new test bounding per-record reads.

## v2.17.518 · 2026-10-30

### 2026-10-30 · 03e07b5c3dca · #8990 · @agenticore-app

**Clear comments in the hook integrations**

This change strips all non-directive comments from the nine hooks/integrations modules, trimming module docstrings and folding constraint notes that were previously left as comments directly into docstrings for the affected classes and functions, including a stale, inaccurate comment about Postgres insert behavior that was simply dropped rather than preserved. It adds these modules to the comment-free allowlist and shrinks the size allowlist now that dynamodb.main fits the standard limit, and adds targeted tests covering lines whose comments were removed so coverage doesn't regress, with no behavioral or logic changes verified by AST comparison against the prior version.

## v2.17.517 · 2026-10-30

### 2026-10-30 · ae3aafaf487e · #8976 · @agenticore-app

**Watch hub admitted agents on another hive as remote in the tick**

This change fixes a false-positive loss detection in the tick's reap pass: agent records that name a remote hive but haven't yet received a runtime target (as written during hub admission) were wrongly treated as local, so any hive whose startup took longer than the six-minute grace period got marked lost and had its task reopened prematurely. Now such records are treated as remote and held as suspect until their runtime responds, deferring actual loss detection to the hub reconciler's presence check. Records with any runtime target, including local Codex launches, are unaffected and keep their prior behavior.

### 2026-10-30 · a730655d1f5c · #8961 · @agenticore-app

**Split heavy test files across the selected unit legs**

This change fixes uneven CI leg timing by letting `scripts.ci_select.legs_for` break up large test files into their top-level tests or classes before distributing work across unit legs, instead of assigning whole files as indivisible units. Previously, a single heavy file like `tests/test_gate_protected.py` could monopolize one leg (507 stored seconds, causing a 210s vs 138s runtime gap). Now such files split safely—skipping anything pytest can't collect as a standalone node—so the same selection spreads across six legs at roughly 150-152 seconds each, closing the timing gap and keeping CI runs more balanced and predictable.

### 2026-10-30 · 95ea2ea0c22f · #8975 · @agenticore-app

**Inventory the messaging and ledger features in the feature map**

This change adds 54 new inventory entries to feature-map.json covering messaging (inbox, masters channel, ledger reads/writes, artifacts, plans) and the page UI, then tags 161 existing tests with matching feature markers so they trace back to these entries, with no changes to test logic itself. This closes out another slice of the broader feature-mapping effort, improving traceability between code behavior and test coverage. Some tests using unconventional TestCase naming can't be mapped yet and are tracked separately; feature-map validation and lint checks pass cleanly on the final commit.

### 2026-10-30 · 227e1ae5af8e · #8973 · @agenticore-app

**Allow Stop after an accepted swarm handoff**

This change fixes a gap where a finished predecessor task could still be hit with Stop escalation even after its handoff to a successor had been accepted, letting repeated stops potentially block progress while the successor kept working. ClaimStop now checks whether a matching retained handoff transfer exists and, if so, clears the predecessor's refusal streak before any task reading or mutation occurs, so it no longer gets penalized. Normal workers and unrelated transfers are unaffected and continue to be enforced as before, keeping the fix narrowly scoped to the handoff-acceptance case.

### 2026-10-30 · 17d95ffc15ed · #8971 · @agenticore-app

**Allow blocker escalation when the critic has no session capacity**

Previously, if every eligible Claude account was at session capacity, the blind critic couldn't launch, and the blocker protocol would stall the engineer indefinitely since no critic verdict could be produced. This change treats that specific routing refusal as valid critic evidence, letting the engineer escalate with a blocker reason and proceed rather than getting stuck. All other critic failure modes still require the critic step as before, so this only loosens the rule for the capacity-exhaustion case, unblocking engineers without weakening the broader review requirement.

### 2026-10-30 · 887c0bba9345 · #8912 · @agenticore-app

**Issue and check swarm credentials in an auth service with signed tokens**

This change centralizes credential issuing and checking into a single auth service that signs short lived tokens, instead of letting every service inspect shared member maps directly. Agent, ledger, controller, tick, Cloudflare Access, and agent credentials now all route through this service, each backed by its own independent record, while the ledger page and other services simply verify tokens locally with a shared key. It also adds a Helm deployment for the auth service and tests covering agent authentication even when the ledger page is down, closing issue #8848 and tightening credential isolation across the swarm.

## v2.17.515 · 2026-10-30

### 2026-10-30 · 7aeca1153cb1 · #8958 · @agenticore-app

**Start the writer lock ledger Postgres from the already pulled service image**

This change makes the writer-lock ledger's Postgres container start from the pgvector/pgvector:0.8.0-pg16 image that the job's service container already pulls, using --pull never, instead of retrying a separate pull. It now starts before checkout so readiness checks overlap with setup rather than blocking afterward. This cuts the slow, flaky manifest-inspect-and-pull step (around 23–37 seconds) down to about 1 second, shaving roughly 25–37 seconds off each run and making the writer-lock scenario job noticeably faster and more reliable.

### 2026-10-30 · 4b6b5475b7b6 · #8922 · @agenticore-app

**Allow ledger joins past queued talk and refresh launch evidence**

This change lets a solo authorized ledger join go through to the server even while other ledger talk is still queued, including talk tied to a different ledger, instead of being blocked behind it; normal write ordering is unaffected. It also refreshes join evidence that was missing before the system evaluates pending launches, so launch decisions are made on current data rather than stale records. The existing launch window rules for rejecting late or absent joins are unchanged, and durable join acceptance during a genuine outage remains separate follow-up work, tracked under the still-open parent issue.

### 2026-10-30 · 52d97c022718 · #8952 · @agenticore-app

**Keep moved tasks on their pull request delivery branch**

This change fixes a bug where a task moved between hosts could get stuck because leftover branch records from its old host conflicted with its current one, causing publication to reject the delivery branch. Now, when such a conflict is detected, the system resolves it by checking the open pull request's head branch for the current repository and using that, only falling back to the existing selection if no matching open pull request is found. This prevents moved tasks from losing their correct delivery branch and avoids publication failures caused by stale branch mappings.

### 2026-10-30 · 6cf536b17568 · #8938 · @agenticore-app

**Comment gate for shell scripts, ledger JavaScript and style sheets**

The comment gate now covers shell scripts, the ledger's front-end JavaScript, and its style sheets, using pinned tree-sitter grammars instead of regex so constructs like `${x#y}` or `//` inside strings aren't mistaken for comments. Shell allows only shebang, one header block, and shellcheck directives; JavaScript allows a header, doc blocks before functions/classes, and eslint/ts directives; CSS allows one header. The ten stray comments inside ledger JavaScript catch blocks were removed and those blocks given real logic to satisfy SonarJS S108. New planted-fault tests per language confirm the parser isn't fooled, closing out this enforcement task.

## v2.17.514 · 2026-10-30

### 2026-10-30 · f5e69c4d3abf · #8953 · @agenticore-app

**Hold mapped feature tests against disabling and unrecorded removal**

This change strengthens the feature map validator so mapped tests can no longer be quietly disabled or deleted. It now reuses the shared disabling checks to reject skipped, xfailed, skipif'd, or early-returning mapped tests, and introduces a `retired` ledger so removing a feature or its tests requires an explicit, non-reusable retirement record checked against the base. The validator runs from the protected grader copy (with `--base`) so a pull request cannot loosen its own gate. Planted red and green CI runs confirm each rule triggers and passes correctly, closing a gap where feature coverage could silently erode.

## v2.17.513 · 2026-10-30

### 2026-10-30 · 1a9b9eb12705 · #8948 · @agenticore-app

**Publish the release chart only after kind installs the packaged archive**

This change fixes a release ordering bug where the chart was pushed to GHCR before its kind install was verified. The workflow now runs package, then kind (installing the exact packaged archive via a new chart-artifact input and CHART_DIR mode), then publish, which depends on kind and has no bypass condition. A contract test locks in these dependencies and artifact wiring so the bug can't silently return. This matters because it guarantees users only receive chart releases that have actually been proven to install successfully in kind, preventing broken charts from reaching production.

## v2.17.511 · 2026-10-30

### 2026-10-30 · 3fc9e4cd061c · #8937 · @agenticore-app

**Provision hive brain binding and credential references**

This change fixes hive engineers starting without brain tools by introducing optional `workers.brainBinding` chart settings that mount an existing binding Secret and pass through credential Secret key references. Worker startup now installs the projected binding document as a private, owned regular file before profile rendering, while the binding resolver keeps refusing to proceed when the document is missing. Validation confirms correct failure and success paths across startup, chart contracts, and kind integration. Full task completion still depends on the separate antoncore hive template mapping and the corresponding infrastructure provisioning and deployed proof, tracked under #8932 and #8936.

### 2026-10-30 · 9116367b0b63 · #8931 · @agenticore-app

**Read large inbox mailboxes in bounded Redis pages**

This change fixes an unbounded Redis range read that caused connection resets on oversized mailboxes by fetching message identifiers in bounded pages of 500 before the existing row hydration step, while preserving message ordering, seat aggregation, and cleanup of dangling records. It directly resolves the reproduced failure where large inboxes triggered a connection reset, and the fix is backed by focused proofs covering paging, row batches, dangling indexes, CLI behavior, and seat handling, plus a clean mutation report, so operators should see large mailbox reads succeed reliably without behavioral regressions.

### 2026-10-30 · 34c9ef125d5a · #8939 · @agenticore-app

**Prove in kind that a rolled hive waits for its agent's handoff**

This adds a kind smoke proof confirming that when a worker hive is rolled with `workers.rollout.enabled`, the old hive's container doesn't stop until its agent records its own handoff. A scripted agent and rollout lease checks verify the preStop hook actually waits for drain, the lease stays held by the release, and the replacement serves afterward, running alongside the existing controller lease proofs. It was validated green against the real preStop logic and confirmed red when a planted change made drain give up immediately, catching the bug via a mismatched handoff reason instead of the expected recycle-triggered one.

## v2.17.510 · 2026-10-30

### 2026-10-30 · d0df00db0692 · #8926 · @agenticore-app

**Inventory the swarm runtime features in the feature map**

This change adds 44 inventory entries to feature-map.json documenting the swarm runtime's internals: tick passes, locks, claim lifecycle, master seat behavior, handoff mechanics, recovery, health findings, and scaling controls. It tags 99 existing tests with feature markers linking them to these entries, without altering test logic. No live checks exist yet for these behaviors. Two files hit the project's line cap so their tests remain unmarked, and worker idle retirement is explicitly deferred to a follow-up. This keeps the feature map accurate as a reference for what's tested versus what still needs coverage.

## v2.17.508 · 2026-10-30

### 2026-10-30 · 695a52daf0cb · #8920 · @agenticore-app

**Feature suite harness on real services and scripted agents**

This adds a feature-suite harness that exercises real Redis, Postgres, and a live ledger server instead of the in-process fakes, launching a scripted agent process that joins the ledger, beats its canary, and hands off a document so the full launch-validate-handoff path is tested end to end. A new GitHub Actions workflow runs it with real service containers, gated behind an env flag so the existing unit suite and its Redis refusal stay untouched; this gives genuine confidence that the ledger, swarm, and agent lifecycle work together, not just against mocks.

## v2.17.507 · 2026-10-30

### 2026-10-30 · f616c3e518d4 · #8917 · @nestorcolt

**Scan account keys in pages of ten thousand in fleet_held**

This change fixes `accounts.fleet_held` to scan the `accounts:*` keyspace using a SCAN count of 10000, matching what `stored_accounts` already does, instead of redis-py's default page size of 10. The default was taking over 11,000 SCAN calls and 60+ seconds in the hosted controller pod, stalling the quota capacity read long enough that the liveness probe killed the controller before another proof swarm's lease expired. With count 10000, the same scan completes in about 0.58 seconds.

## v2.17.503 · 2026-10-30

### 2026-10-30 · 45ad94b4bfab · #8891 · @nestorcolt

**Use each master holder record in shared login home readers**

When a shared Claude login home is used by multiple masters, this change makes sure each joining master sees and validates their own rendered profile and overlays instead of whatever the creating master had, fixing a bug where launch checks, enforcement, status display, and hive profile/brain checks could use the wrong holder's data. It preserves each holder's own chain and overlay records, supports older overlay-only records, and falls back on render stamps when needed, so shared homes behave correctly regardless of which master set them up.

## v2.17.502 · 2026-10-30

### 2026-10-30 · 133ed086e8ea · #8879 · @agenticore-app

**Gate Python comments on changed lines with a growing comment free list**

This change adds a grader that blocks new Python comments and standalone string statements on changed lines, limits module docstrings to twenty lines, and tracks exempt files in a growing list at tests/COMMENT_FREE_PATHS.json; tool directives still work, and Semgrep annotations are only allowed in .semgrep* fixture folders. It runs in both the lint job and the prepush plan, with a `--all` option to check the whole tree, keeping comment hygiene enforced automatically as the codebase grows rather than relying on manual review.

## v2.17.500 · 2026-10-30

### 2026-10-30 · 8c756e0ae2d4 · #8847 · @agenticore-app

**Launch an admitted order on its admitted account without rereading the hive seat view**

This change fixes a routing bug where an admitted order could be bounced back for readmission if the hive's local seat view was stale, full, draining, or missing the account. Now `HerdrRuntime._route_account` sends an admitted order directly to its admitted account instead of rereading the hive's own quota view, so a stale local view can no longer override a controller decision. The controller remains the single source of truth for seat assignment, aggregating live hive reports and only placing work on hives that advertise the needed slot, which eliminates the readmission loop that was failing all ten cases in `test_admitted_quota_launch.py`.

### 2026-10-30 · 384eb72ebca1 · #8839 · @agenticore-app

**Reset request metrics journal state between swarm ledger tests**

This change fixes test isolation for request metrics by adding an autouse fixture in the swarm ledger conftest that resets journal state (path, held since, lost spans, pending rows, samples, evicted through) before each test, since the ledger server serve tests previously left this global state dirty for subsequent tests on the same worker. The ledger writer's serving fixture now stubs metrics_journal to match other serve tests, and a new ordered test pair verifies the fix, preventing flaky failures caused by leaked journal state between tests.

## v2.17.499 · 2026-10-30

### 2026-10-30 · 63db7370f00f · #8825 · @nestorcolt

**Recover telemetry exporters from scheduler failures**

This change fixes telemetry exporters that were being terminated by scheduler state conflicts, which could silently drop monitoring data. It now recovers from these conflicts instead of exiting, wraps the entire timer lifecycle within the polling timeout so setup and cleanup are properly bounded, preserves interruption state and prior alarms across restarts, and tags failure records with the exporting session for easier diagnosis. It also adds a Doctor rates report showing distinct telemetry stale incidents per hour, reporting unknown when collection history is missing, giving the operator visibility into recurrence before and after the fix is applied in production.

## v2.17.498 · 2026-10-30

### 2026-10-30 · d1b68b08aa13 · #8800 · @nestorcolt

**Keep a finished agent finished so a mid tick master handoff launches the successor**

This change fixes a race in `ExecutionRegistry._update` where a master agent's `finished` status could be overwritten back to `working` if a handoff landed mid-tick, between `_reap`'s read of the agent list and `_watch_idle`'s write-back. Because that stale write only compared identity fields, it silently reverted completed masters, preventing `_ended` from firing and blocking successor launches. Now a `finished` record stays finished unless the write itself ends the execution, guarded under the registry's lock so all tick paths are protected, with tests confirming successors spawn correctly on handoff.

### 2026-10-30 · fb2f01823752 · #8834 · @nestorcolt

**Read claims and clear fleet red hold marks in one Redis call each**

This change batches the fleet red notice pass so it reads claim state for every open unclaimed task with a single Redis MGET and clears all stale hold marks with one Redis DEL at the end of the pass, instead of issuing a separate GET and DEL per task. On rig-grade-swarm that per-task round-trip pattern was costing 76 to 80 seconds of every tick pass despite only 1.7 to 1.8 seconds of actual CPU work, so cutting it to two bulk calls removes most of that wall-clock time without altering which tasks get held, noticed, or cleared.

## v2.17.497 · 2026-10-30

### 2026-10-30 · a9db9ee548c2 · #8833 · @agenticore-app

**Add the service split design record**

This change adds docs/reference/service-split.md, the design record for task da1 of plan #8818, laying out how the ledger application splits into four services plus the agent WebSocket. It defines the contracts for the frontend, API, app server and auth service, maps every route, rule, side effect and auth path from the dev inventory to its target service, and lays out seven strangler steps with switches, rollbacks, resource budgets and the Compose developer build. This gives the team a verified, reviewed blueprint to safely execute the service split in phase one, closing #8827.

### 2026-10-30 · 5874938044ca · #8832 · @agenticore-app

**Accept allowlists registered in the head shrink only literal**

This change fixes a bug where newly added allowlist or baseline files registered in the same pull request were incorrectly flagged as unregistered by the protected threshold registry. Now, `registry_errors()` reads the head's `SHRINK_ONLY` literal via `constant()` to recognize fresh registrations, while still rejecting unregistered files, registered allowlists that grow, and registrations that only appear in `GRADED_BY`. This lets legitimate new allowlist additions land cleanly without fighting the gate, while preserving protection against unauthorized growth or bypass.

### 2026-10-30 · 610a3dde478b · #8829 · @agenticore-app

**Skip mutation lines in modules whose bare syntax tree did not change**

This change teaches `changes_since` to recognize when a file's edits only touched comments, docstrings, or plain function signature annotations without altering the actual logic, and skips generating mutation lines for those files in that case. It avoids wasted mutation-testing effort and noisy survivors on purely cosmetic diffs, while still fully grading any file that contains a real logic change. Exceptions remain for decorated functions, assignment annotations like dataclass fields, and functions invoked by reference at runtime, where annotations still matter and continue to be graded.

## v2.17.495 · 2026-10-30

### 2026-10-29 · 65249ec02f45 · #8816 · @nestorcolt

**Publish the hive worker once per release version**

This change fixes the hive worker release script so each version is published exactly once instead of being rebuilt and repushed on every rerun. If the version tag already exists in GHCR, the script now exits cleanly without pushing; if a prior run partially published (e.g. release tagged but not version), it retags from the already-built commit image instead of rebuilding. Any registry error other than "not found" still fails the run. This closes a gap where reruns or partial failures could cause wasted builds or inconsistent `:release`/version tags.

## v2.17.494 · 2026-10-29

### 2026-10-29 · 82bf4260e98f · #8810 · @nestorcolt

**Give hive launches the rest of an order-bound deadline for the profile canary**

This change fixes agent launches timing out before completing their startup canary: instead of a fixed 120s (Claude) or 90s (Codex) wait counted from route report, `init-agent` now waits for the rest of the actual launch deadline, bounded by a new `--launch-until` flag. `Consumer.launch` computes this from the order's expiry minus a 15s acknowledgement margin, converted to the hive's wall clock, so a late-starting launch no longer runs past its order's lifetime and gets wrongly marked expired. Docs were updated to match, and tests confirm queued orders under realistic timing no longer expire.

### 2026-10-29 · 71a1784e74ea · #8813 · @nestorcolt

**Write hive agent tokens without rewriting member maps**

This change stops hive agent token issuance from rewriting the entire member record, which previously meant touching tens of thousands of digests for a single new token. Instead, tokens now get their own small credential record carrying the current ledger digest plus exact scope, with a safety check that clears the new record if a revocation happens concurrently, so member contents and revision history stay intact. Revocation now writes tombstones for legacy-only records to keep old tokens properly invalidated under the new scheme. This reduces write amplification and risk during issuance while preserving compatibility with existing readers.

### 2026-10-29 · fb368cb4dac6 · #8806 · @nestorcolt

**Time the parts of agent record writes inside the tick**

This change adds fine-grained timing around agent record writes inside the tick, breaking down ExecutionRegistry.put and update into their transaction bodies and individual Redis pipeline commits, so we can see where the previously unexplained 4.3-second median write time actually goes. It's a diagnostic step toward the tick-pass speedup goal: since neither CPU contention nor Redis slowlog accounts for the slowness, these new step records should reveal whether the write-lock wait, retry commits, or something else is the real bottleneck. No behavior changes, just added visibility to guide the next optimization.

## v2.17.493 · 2026-10-29

### 2026-10-29 · 7551daf897c7 · #8787 · @nestorcolt

**Run a mutant's direct tests before the fallback cohort**

This change improves how mutation testing prioritizes which tests run first for each mutant: after the previously known killer, it now runs tests whose recorded coverage actually reaches the mutant's changed lines, before falling back to mutmut's default ordering. The planner records this mapping in a new direct-tests file, and the runner and KillMemory use it to rank tests accordingly. The payoff is substantial: a benchmark replay that previously finished only 217 of 225 shard units within the time budget now completes all 347 of 347, comfortably inside the limit, meaning more mutants get properly graded instead of timing out.

## v2.17.492 · 2026-10-29

### 2026-10-29 · c14df669b14a · #8807 · @nestorcolt

**Publish the release chart only after the hive worker image moved release**

This change fixes a race where the Helm chart was published to the registry before the hive worker image actually finished moving its `:release` tag, which could cause hives to roll onto a stale image. Now the chart release is triggered by the completion of the Swarm worker image workflow itself, only for successful release-triggered runs, and it builds from that run's exact tag and commit rather than the default branch head. The kind install step is also sequenced after the images it depends on exist, ensuring each release rolls hives exactly once onto the correct image.

## v2.17.488 · 2026-10-29

### 2026-10-29 · 09120043fa79 · #8796 · @nestorcolt

**Delete the coverage baseline's dead dependency manifest cache steps**

This change removes three now-dead steps in the coverage-baseline job that downloaded the `dep-manifest` artifact and saved it as a cache keyed by commit SHA, but only when a job it doesn't depend on succeeded — a condition that was never true on dev pushes, so the steps were always skipped and nothing ever restored that cache. Deleting them simplifies the workflow with no behavior change, and a test now pins that coverage-baseline carries no manifest step going forward.

## v2.17.487 · 2026-10-29

### 2026-10-29 · 1e512ef06b7b · #8790 · @nestorcolt

**Let the protected grader accept an announced dependency manifest gate need**

This change updates the protected grader so its base branch now accepts the dep-manifest entry in the Gate — Required needs inventory, mirroring the fix previously made for install-smoke in #7692. It exists specifically to unblock a follow-up pull request that adds the dep-manifest job to the gate, since that PR needs a base branch whose grader already recognizes this new need rather than flagging it as unexpected or missing.

## v2.17.486 · 2026-10-29

### 2026-10-29 · c0a1ee139fc7 · #8791 · @nestorcolt

**Document plan invalidation after task text rewrites**

This change updates the swarm guide to explain that rewriting a task's title or description invalidates any existing traced plan, forcing a fresh plan and a new intent plan judgment, while unchanged rewrites still reuse the prior verdict and incremental tracing continues to apply. It also documents gate configuration, upgrade recovery steps, and adds a home navigation link so operators can find this section quickly. Clarifying this behavior prevents confusion when task edits silently invalidate cached plans, and ensures operators know how to recover gracefully after upgrades without re-deriving context manually.

## v2.17.485 · 2026-10-29

### 2026-10-29 · b7f901945c65 · #8779 · @nestorcolt

**Select the locked tests manifest check for locked test and manifest changes**

This change updates the pull request test selector so that editing a locked test module or the locked tests manifest now triggers `tests/test_locked_tests.py` directly on that pull request, rather than waiting for the merge group to catch problems. Previously, a manifest that under-recorded assertions could slip through pull request checks since only the queue ran that test, even though the lint grader already caught over-recorded manifests. This closes the gap so stale or incomplete manifests fail fast on the originating pull request.

## v2.17.484 · 2026-10-29

### 2026-10-29 · b5afc17f17dd · #8764 · @agenticore-app

**Fail the ledger load gate at setup when a write preflight is refused**

This change adds a one-time write preflight check to the ledger load gate before it starts its timed measurement window. If that preflight request is refused, the gate stops immediately and reports the HTTP status and reason rather than proceeding into an invalid run. When the preflight succeeds, the timed window and its grading behave exactly as before, and the preflight write itself is excluded from the count. This closes a gap where the gate could start timing a load test even when writes were already being rejected, which would have produced misleading results.

## v2.17.483 · 2026-10-29

### 2026-10-29 · 8fe6ea0b6ec5 · #8775 · @nestorcolt

**Bound concurrent hive credential work in the ledger server**

Hosted ledger pods were OOM killed because every hive credential request spun up an unbounded thread decoding a member's full token map, each costing tens of megabytes; under swarm load dozens of concurrent requests exhausted the 4Gi pod limit. This change caps hive credential reads and token issues at four concurrent operations in the ledger server, with a five second wait before returning a 503 "busy" that clients already retry. It directly targets the memory spike measured on ledger-0 and leaves the underlying token-map storage work for later fixes.

### 2026-10-29 · ba6014fd4e71 · #8778 · @nestorcolt

**Skip consumed handoffs in Doctor reads**

This change fixes a race in the Doctor's handoff diagnostics where a successor consuming a pending handoff between separate reads could make the removed record look like an unattributed finding. It now fetches the document, seat, and envelope together in a single Redis MGET and skips any record whose document has disappeared, while still correctly flagging genuinely malformed records and preserving the successor-prompt reader. CI reproduced the original phantom finding and confirmed it's resolved, with reviews and regression tests passing.

## v2.17.480 · 2026-10-29

### 2026-10-29 · 0a112ea5e313 · #8738 · @agenticore-app

**Skip promotion red fixers for checks a newer dev run already passed**

This change makes the promotion step smarter about red-to-green test fixing by checking whether a more recent development run has already passed a given check; if so, the promotion red fixer skips re-fixing it, avoiding redundant work and wasted cycles chasing failures that newer runs have already resolved. It closes issue #8735 and ships as a tests-only commit, with the actual fix link to follow, reducing noise and saving compute by trusting fresher passing evidence over stale red results.

### 2026-10-29 · 4169a5862712 · #8707 · @agenticore-app

**Use the runner wheelhouse for selected shard setup**

Selected pull request shards now reuse the pinned uv installer and runner wheelhouse instead of restoring a 123 MB dependency cache, cutting a median 9-second step on self-hosted runners while keeping the same constraints, virtual environment, PyPI fallback, and test commands; hosted runners are unaffected and keep their existing cache path. A one-run pilot (40870061916) showed a 59-second test-to-job difference versus the 60-second target, but this doesn't replace the required ten-run after-merge validation, which is still pending alongside an unrelated, separately owned locked-manifest CI blocker.

## v2.17.479 · 2026-10-29

### 2026-10-29 · e00e4d101c45 · #8759 · @agenticore-app

**Index the threshold pins committed copy from HEAD's tree**

The `committed` module fixture was running `git add -A` over a 7168-file archive copy, which on busy dev shards blew past the 45s faulthandler and 60s thread timeouts and crashed worker gw3, forcing the rebound-pin test to pass only on retry. This change replaces that slow staging step with `git read-tree` pulling the index directly from HEAD's tree via an objects alternate on the source repo, with `threshold_pins.tracked` now relying solely on `git ls-files`. Verified runs show the suite completing in under 19s with zero reruns, eliminating the flaky retries entirely.

## v2.17.478 · 2026-10-29

### 2026-10-29 · 1959413b8276 · #8756 · @agenticore-app

**Upload each selected leg's coverage database once**

Each selected pull-request leg was uploading its coverage database to Sonar twice, once for branch coverage and again for shard coverage, wasting roughly five seconds per leg across 139 runs. The fix skips the shard upload whenever the branch upload already carries the same database, letting Sonar reuse the branch coverage download as that leg's shard coverage instead. Fork pull requests, other base branches, and legs lacking a branch record still upload shard coverage as before, so correctness is preserved while same-repo dev pull requests get faster, cheaper CI runs.

## v2.17.477 · 2026-10-29

### 2026-10-29 · 1a78d66d05b5 · #8708 · @agenticore-app

**Judge launched literals by command position in the local test guard**

This change fixes a false positive in the local test guard, which previously flagged any subprocess-launching script that contained a string literal matching a runner name, even in unrelated contexts like CI job labels such as "unit pytest shard." Now the guard only treats literals as runner invocations when they appear in an actual command position—at line start, after shell separators, wrappers, flags, assignments, or path prefixes like uv run or .venv/bin/—while still scanning non-literal code normally. This prevents legitimate scripts from being wrongly denied.

## v2.17.476 · 2026-10-29

### 2026-10-29 · ea708842345e · #8673 · @agenticore-app

**Invalidate cached plan verdicts after task text changes**

This change fixes a bug where editing a task's title or description could leave stale, now-invalid plan verdicts in place. Rewrites now properly invalidate cached intent plan checks and traced verdicts, while unchanged text and plans continue reusing their existing verdicts for efficiency. Incremental tracing re-checks the earlier prefix against the current task text, and the build gate reads from the same task-bound digest, closing five reproduced stale-verdict cases. Existing plans will need one fresh trace after upgrading to pick up this fix.

### 2026-10-29 · 1ff3c2be6de5 · #8749 · @nestorcolt

**Read independent hive token credentials before changing issuance**

This change updates `auth.agent_member` so it can read independent hive token records alongside the existing legacy two-field member scopes, checking exact ledger and agent scope and validating current ledger membership for revocation, while issuance logic itself remains untouched. This read-compatibility step must be deployed to every verifier before the upcoming writer change that actually migrates tokens to independent records, ensuring a safe rolling deployment without breaking verification mid-rollout. Tests confirm correctness, including mutant coverage and intended reader regression failures, with Standards and Spec readers both reconfirming pass status.

### 2026-10-29 · 03e16c0dcc8e · #8744 · @agenticore-app

**Map common ends of long repeated modules before diffing coverage lines**

The ratchet’s line_map was running Python’s difflib SequenceMatcher over entire files, and on files with thousands of identical lines its longest-match search scaled quadratically, pushing runs past the ten-second budget and causing a flaky test that only passed on retry. This change has line_map first identify and map the common prefix and suffix of the files directly, then run the matcher only on the remaining changed middle section, cutting measured runtime from several seconds (up to 11.58s under load) down to under a millisecond for the repeated-line case while keeping results correct and the budget intact.

## v2.17.473 · 2026-10-29

### 2026-10-29 · 1620412a540a · #8730 · @nestorcolt

**Time each read inside the tick idle watch**

This change wraps each individual read inside the tick's idle watch step with timing.timed, so instead of a single opaque 3.5-second span per agent, the tick step records separately name the refusal check, pane state write, outage handling, heartbeat waits, ledger probe hold, and similar reads, letting the slowest one be identified by its median duration. It matters because the reap step was burning roughly 3.5 seconds of wall time per agent on under 0.2 seconds of actual CPU work, and this instrumentation is the needed diagnostic groundwork for finding and fixing that bottleneck without changing any behavior itself.
