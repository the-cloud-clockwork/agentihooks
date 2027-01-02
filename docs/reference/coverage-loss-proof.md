# Coverage loss proof

After landing, an author can request a warning-only measurement of the current dev head:

```bash
gh workflow run proofs.yml --ref dev -f proof=coverage-loss -f head=LANDED_COMMIT
```

The report covers the Python files that commit changed. For a push containing several commits, pass its previous dev head with `-f base=BEFORE_PUSH` to cover the whole landing.

The proof first waits, for at most 60 minutes, until no full gate on dev has unfinished test parts. Its job `gate-wait` prints the gate it waits for.

The proof runs the complete head test suite in twenty coverage shards. It restores the gate's measured promoted base and invokes the gate's own grader, including line mapping, renames, changed tests and coverage history. Its report uses the gate's sentence for each lost line. Missing, failed or mismatched measurements name the affected files as **not judged**.

The coverage options, their environment and the number of reruns come from the unit step of `test.yml`, read by `scripts.ci_test_plugins`, so a changed gate option reaches the proof with no edit here.

Read the job summary and the `coverage-loss-report` artifact. The proof emits warnings and holds no landing or release. The gate's ratchet is unchanged. The dev round does not run this proof automatically.
