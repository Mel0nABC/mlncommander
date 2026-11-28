# Hardening pass: P0 correctness, path/command security, reliability

Branch `feat/hardening`. Scope accepted by the user with "aplica todo lo que consideres"
over the review table delivered in that same session.

## Specs

S1. Verbatim user authorization:
    "aplica todo lo que consideres"

S2. Verbatim user request that produced the reviewed table:
    "revisa el proyecto y hazme una tabla numerada y por preferencias con las mejoras que encuentres"

S3. Derived from table row #1 (accepted): a local drag-and-drop with action label
    "copiar" must copy. It must never delete the source item.

S4. Derived from table row #2 (accepted): pressing "Cancelar" in the deleting dialog
    must stop the deletion, close the dialog, and must not disable later deletions.

S5. Derived from table rows #3 and #4 (accepted): cancelling a transfer must not raise
    AttributeError and must not hang the main thread. `threading.Thread` has no
    `terminate()` and no `exitcode`; a queue read that can block must be bounded and
    must always end with a user-visible outcome.

S6. Derived from table rows #5 and #6 (accepted): no shell string interpolation of
    user-controlled names. Privileged file operations must pass an argument vector,
    and a password must never appear in an argument vector or in shell text.

S7. Derived from table rows #8 and #9 (accepted): deleting a directory must not follow
    symlinks into another tree, and a download filename taken from `Content-Disposition`
    must not escape the destination directory.

S8. Derived from table rows #10, #11 and #13 (accepted): every compression entry point
    must post exactly one result to its queue, and the bundled 7z binary must be
    validated before use and used consistently.

S9. Every fix ships with at least one runnable check that fails before it and passes
    after it, run through the public interface: `python -m unittest discover -s test`.

## Tasks

| ID | Task | Specs | Route | Commit |
|----|------|-------|-------|--------|
| T1 | Repair cancel semantics for delete and transfer | S4, S5 | inline | `fix(transfer): repair cancel semantics` |
| T2 | Repair drag-and-drop copy and download filename validation | S3, S7 | inline | `fix(explorer): copy on drop and validate download name` |
| T3 | Symlink-safe recursive deletion and traversal-safe rename | S7 | inline | `fix(fs): stop following symlinks on delete` |
| T4 | Argument-vector command execution for chmod/chown/mount/umount | S6 | inline | `fix(fs): run privileged commands without a shell` |
| T5 | Compression: always answer the queue, validate 7z, consistent binary | S8 | inline | `fix(compression): always answer and validate 7z` |
| T6 | Reliability truths: atomic config, honest return values, log timestamps | S9 | inline | `fix(core): make state reflect reality` |
| T7 | Test suite: pure helpers plus regression tests | S9 | inline | `test: add regression suite` |
| T8 | Project hygiene: tracked pyproject, pinned deps, dev requirements | S9 | inline | `chore: repair project hygiene` |

## Out of scope (reported, not silently dropped)

Large refactors from the review table that cannot be verified without a display
(#28 Explorer split, #35 CI pipeline, #36 full suite, #40 live language switching)
and the multi-day transaction journal (#12). Each is reported as remaining.

## Log

L1. "aplica todo lo que consideres"
L2. Prior turn: "revisa el proyecto y hazme una tabla numerada y por preferencias con las mejoras que encuentres"
L3. Audit produced 53 numbered improvements; user authorized applying all that the
    orchestrator considers appropriate. Orchestrator decision: apply every item that can
    be verified without a display, keep the rest as reported remaining work.
