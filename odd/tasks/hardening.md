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
| T1 | Repair cancel semantics for delete and transfer | S4, S5 | inline | `a98c2af` |
| T2 | Repair drag-and-drop copy and download filename validation | S3, S7 | inline | `a98c2af` |
| T3 | Symlink-safe recursive deletion and traversal-safe rename | S7 | inline | `a98c2af` |
| T4 | Argument-vector command execution for chmod/chown/mount/umount | S6 | inline | `b763b7f` |
| T5 | Compression: always answer the queue, validate 7z, consistent binary | S8 | inline | `b763b7f` |
| T6 | Reliability truths: atomic config, honest return values, log timestamps | S9 | inline | `b763b7f` |
| T7 | Test suite: pure helpers plus regression tests | S9 | inline | `test: add regression suite` |
| T8 | Project hygiene: tracked pyproject, pinned deps, dev requirements | S9 | inline | `chore: repair project hygiene` |

### Delivery shape

Slice boundary: T1-T3 in `a98c2af`, T4-T6 in `b763b7f`, T7-T8 in the final commit.
The first two units exceed the ~400 authored line preference (1203 lines total) because
one hardening pass touches every entry point of the same concern; if this is published
as a PR it should be chained, one commit per PR slice, in commit order.

### Verification evidence

- `venv/bin/python -m compileall App.py controls entity utilities views icons` → OK.
- `venv/bin/python -m pytest -q` → 23 passed.
- Differential run: the new behaviour tests copied into a tree of base commit `b3534e6`
  produce 3 failures and 5 errors (rename escapes the parent directory, `execute_cmd`
  accepts a shell string and a list as `argv`, `Thread.exitcode`, missing
  `wait_copy_result`), and `test_safe_path.py` errors on the missing module.
  The same tests pass on the fixed tree.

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
L4. Not applied, with reasons (all need a running GTK window to verify):
    - Explorer split into listing/watchdog/search/preview services (#28).
    - Single dialog base class replacing hand-rolled chrome and futures (#53).
    - `Gtk.MessageDialog` → `Gtk.AlertDialog` migration (#52).
    - Properties polling thread that builds widgets off the main thread (#50).
    - `time.sleep(0.1)` before the context-menu popup (#45): it may be a workaround
      for a GTK race, so removing it blind is not safe.
    - Accessibility pass on the path bar (#52/a11y), live language switching (#40).
    - Copy/move transaction journal with rollback (#12).
    - CI workflow and the full utility suite (#35, #36).
    - `action_keys` module-level double-press state (#32): it needs a class to move to.
