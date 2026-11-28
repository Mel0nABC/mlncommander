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

S10. Follow-up from review table row #50: the properties view must not create or
     mutate GTK widgets from background threads; background filesystem scans must
     stop publishing UI updates after the properties window is closed. Preserve
     the visible summary and per-path details.

S11. Found by independent verification of T9: closing the properties window before
     the summary scan finishes must not leave a non-daemon poller thread alive, and
     the application must still exit afterwards. The permissions page summary must
     still appear when the scan does finish.

S12. Found by independent verification of T10: the test suite must stay importable
     and green without a display, and the early-close guard must not be lost
     headless. Display-dependent cases may skip, but the module must import and the
     non-display tests must still run.

S13. From non-blocking finding R2-002: `Information.result_total_files` has a single
     owner, assigned in the main context only; the worker must not write it before
     dispatching.

S14. From non-blocking finding R4-COPY-WAIT-ALIVE: the copy wait must not loop
     forever when its worker is alive but never posts a result. It must end in a
     bounded time with a user-visible outcome, without losing the cancel path.

S15. From non-blocking finding R2-001: the compression password read must not block
     forever without posting a result to the queue; the documented contract must
     match what the code does on every exit path.

S16. Attribution of escalated R1-001: `utilities/remove.py:81-82` resets a shared
     `stop_deleting` flag before starting a new deletion while an older worker is
     never joined and still polls that flag. Cancelling a large deletion and then
     deleting anything else must not let the cancelled worker keep unlinking, and
     must not let it finish the wrong dialog.

S17. Attribution of escalated R4-DOWNLOAD-RACE: the download path in
     `views/mlncommander_explorer.py` checks existence on the main loop and writes
     from a worker thread, and on failure unlinks the destination it did not
     create. Two drops of the same filename must not interleave one file, and a
     failed worker must not delete a completed file written by another.

S18. Attribution of escalated R3-001: `utilities/file_manager.py` writes the sudo
     password once to a pty and then reads until EOF with no deadline, so a wrong
     password makes sudo re-prompt and the read blocks forever. A wrong password
     must end with the visible "Password incorrecto" outcome in bounded time.

S19. Found by independent verification of T14: the wrong-password markers are
     English-only, so under a localized sudo the re-prompt is missed and the caller
     waits out the whole deadline. A wrong password must be recognised in any locale,
     and command output that merely contains a marker-like phrase must never stop a
     running command or turn a success into "Password incorrecto".

S20. User decision after T15: a privileged command must still report its own errors in
     the user's language, while sudo itself keeps answering in the fixed untranslated
     locale the wrong-password detection depends on. The password must still never
     appear in argv, shell text or failure output, and no shell may be involved.

S21. User report: "cuando hago f5 para copiar un archivo, se me hace muy lento" and "el
     problema es cuando copio por red". Measured on the CIFS share: `shutil.copy`
     with its 256 KiB buffer reaches 270 MB/s, the same copy with a 4 MiB buffer
     reaches 751 MB/s. A file copy must not be limited by the buffer size.

S22. While copying, the transfer loop re-listed both directories in a tight loop with
     no pause: 206 ms per iteration for a 200-entry directory, so about a second per
     iteration per 1000 entries, on a mount with `actimeo=0`. Progress must be
     collected without continuous full listings and without blocking the main thread.

S23. A single copy must not refresh each panel more than once, and must not refresh
     one of them synchronously on the main thread at close.

S24. User report: entering a directory with many entries such as /bin shows a lag,
     and the visible rows should appear immediately with the rest filling in. Measured
     on /usr/bin with 5159 entries: scandir with names only takes 2.1 ms,
     `File_manager.get_path_list` takes 642.8 ms and building the per-entry objects
     about 550 ms more, all on the main thread before the first paint.

S25. The first paint must show the rows that fit on screen from a names-only pass that
     does not stat each entry, and the remaining metadata must arrive in batches from a
     background thread, never blocking the main loop.

S26. Sorting and the search mode must keep working while the metadata arrives, and no
     GTK call may happen off the main thread.

S27. User report after T18: "no aparecen los directorios y archivos ordenados por
     nombre". Entering /bin or /usr/bin must show directories first and then files by
     name, exactly as the blocking listing did, before any metadata has arrived.

S28. User report after T18: "para que aparezcan los metadatos, tienes que bajar filas
     como para que redibuje". An enriched value must appear in its cell without the user
     scrolling, as soon as its batch is applied.

S29. User request: "haz lo que toque para poder generar un appimage". The repository must
     carry a reproducible build script that turns the current commit into a runnable
     AppImage without manual steps, without root, and cleaning its own work directory.

S30. The AppImage must run the application from the bundled copy of the code and the
     virtualenv, must not depend on the virtualenv path of this machine, and must state
     plainly what it still requires from the host system.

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
| T8 | Project hygiene: tracked pyproject, pinned deps, dev requirements | S9 | inline | `f81cb2a` |
| T9 | Move properties scans off GTK main thread without worker GTK access | S9, S10 | scoped worker | `32be48a` |
| T10 | Stop the permissions poller on early close without stranding a non-daemon thread | S9, S11, S12 | scoped worker | `c28d658`, `9065656` |
| T11 | Close the actionable review findings without touching delivery | S9, S13-S15 | scoped worker | `bb72412` |
| T12 | Per-deletion cancel token instead of a shared reset flag | S9, S16 | scoped worker | `faa196e` |
| T13 | Download to an exclusive destination without deleting another worker's file | S9, S17 | scoped worker | `3ad1ab5` |
| T14 | Bounded sudo password read with a real wrong-password outcome | S9, S18 | scoped worker | `3611d1e` |
| T15 | Catch a re-prompt in any locale without killing a running command | S9, S19 | scoped worker | `7a00656` |
| T16 | Keep the user locale for privileged command output while sudo stays untranslated | S9, S20 | scoped worker | `7cde1b5` |
| T17 | Make network copies fast: large buffer, throttled progress, one refresh | S9, S21-S23 | scoped worker | `36c0d25` |
| T18 | Progressive listing: names first, metadata enriched in the background | S9, S24-S26 | scoped worker | `82c1173` |
| T19 | Fix the T18 regressions: name order and metadata that only appears on scroll | S9, S27-S28 | scoped worker | `03def91` |
| T20 | Reproducible AppImage build script | S29-S30 | scoped worker | `523fded` |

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

## Resume after moving the worktree

State at handoff (all of it is committed; the tree is clean):

- Branch `feat/hardening`, base `b3534e67bf33fa163b60784a1712d5b3f17d8e22`,
  HEAD `f81cb2ade12fb103810774accfcb0a54f1df91a3`.
- Commits: `a98c2af` (T1-T3), `b763b7f` (T4-T6), `f81cb2a` (T7-T8).
- Nothing pushed. `origin` is `git@github.com:Mel0nABC/mlncommander.git`.
- `git fsck --no-dangling` clean. A verified full-history bundle was written to
  `/tmp/mlncommander-hardening-20261128-1624.bundle` (9.4M); `/tmp` does not
  survive a reboot, so copy it somewhere durable before moving.
- `stash@{0}` exists but only holds a stale `controls/__pycache__/*.pyc`; it is
  safe to drop.

After the move, in the new location:

1. Delete `venv/` (54M) and recreate it. The existing venv already has a stale
   shebang pointing at `/home/mel0n/Downloads/mlncommander/venv/bin/python`,
   so `venv/bin/pip` is broken today and will be broken after the move too:
   `python -m venv venv && venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt`
   PyGObject must come from the distribution, not from pip.
2. `venv/bin/python -m pytest -q` → 23 passed is the expected baseline.
3. Native review was never created. `gentle-ai review assess` reported risk
   high / `reviewDue` true (`shell_process` signal in `utilities/compression.py`),
   `inspect` returned `action: start` with lineage `review-94e650f78c167869` and
   target `sha256:e3b7086d27cfbc3532d2a2dff49af24f4d501d33c15b05072697f1bd4e3321aa`,
   but START failed three times with `native-operation-failed` /
   `provider-unavailable`, `lineage_created: false`. Root cause: no `gentle-ai`
   executable exists on this machine (`command -v gentle-ai` empty, nothing under
   `~/.gentle-shell/agent/bin`, `~/.gentle-shell/bin` or `~/.gentle-shell/versions`).
   The lineage id is bound to the old workspace path, so run `inspect` fresh at
   the new path instead of reusing it.
4. RDD stays on: the pre-delivery guard blocks a push or PR for this range until
   a native review resolves or the switch is turned off explicitly.

## Open review transaction (2026-11-28)

`review-985d60af464539ad` is **open**, not approved and not closed.

- Target `sha256:5c653a22f0a487fed94859d74e4ce25e38ff0cfe3a82a915d024553e17abbb7b`,
  tier high, correction budget 200 (untouched), state `reviewing`,
  `generation: 1`, authority revision `sha256:46589662d0182109281a91ee658f705459b560d2e9db672b7e53c7e6390d703b`.
- Consent was granted by the user for this exact target.
- The provider CLI relayed that consent and created the lineage, because the Pi
  facade could not: `gentle_review` start returned `provider-unavailable` while
  the provider itself emitted a valid `gentle-ai.review-integration.consent/v3`
  envelope. Driving the provider's own printed invocation worked.
- The four reviewers then ran on `deepseek/deepseek-flash` (risk, resilience,
  readability, reliability; 4 model runs, roughly 0.26 USD total, 131-300 s each).
  Submission failed with `native-operation-failed`, `submitted_reviewers: 0`,
  `mutation_outcome: unknown`.
- One STATUS reconciliation confirms nothing was admitted: action is still
  `collect` with the same four slots. The capture is not replayed, per policy.
- Consequence: the reviewer findings were produced but never recorded, so there
  is no verdict to relay. The delivery gate stays closed.

### Unblocking options

1. Relaunch the group capture once, knowingly paying for four more model runs,
   if the facade defect is fixed first. Ask before doing it.
2. `gentle-ai review mode disable` for this clone, then deliver under ordinary
   repository policy with the gate explicitly off.
3. `reset`/`abandon` the lineage, which needs explicit user authorization and a
   fresh native approval; the lineage is bound to the current workspace path and
   will not resolve from the new one after the move.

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
    - Properties polling thread that builds widgets off the main thread (#50):
      applied as T9 for `Information`; `views/properties/mlncommander_permissions.py`
      still spawns a sleeping thread that creates widgets and polls
      `information.result_total_files` off the main thread. Same defect class,
      separate follow-up task (T10: it strands a non-daemon thread on early close).
    - `time.sleep(0.1)` before the context-menu popup (#45): it may be a workaround
      for a GTK race, so removing it blind is not safe.
    - Accessibility pass on the path bar (#52/a11y), live language switching (#40).
    - Copy/move transaction journal with rollback (#12).
    - CI workflow and the full utility suite (#35, #36).
    - `action_keys` module-level double-press state (#32): it needs a class to move to.
L5. "hay que continuar con los trabajos". Resumed from the saved hardening state;
    baseline 23 tests pass on local ext4 and the GTK4 display is available. T9
    reopens #50; the prior review lineage remains open and its failed capture
    must not be replayed without fresh authorization.

### T9 evidence (2026-11-28)

Specs covered: S10; S9 through `test/test_properties_threads.py`.

- `Main_thread_dispatcher` queues callables into the GLib main context and
  refuses/drops delivery after `invalidate()`, so a closing window cannot touch
  destroyed widgets.
- `Properties_scanner` is filesystem-only and publishes progress/results through
  the dispatcher; `File_manager.properties_path_list`/`properties_path` no longer
  require a `Gtk.Label`, only an optional progress callback.
- `Information` creates every widget, spinner and icon in the main context and
  keeps real `threading.Thread` handles.
- `views/properties/mlncommander_properties.py` calls `information.stop()` on
  unrealize: shared stop flag plus dispatcher invalidation.
- RED: the new test module cannot import `Main_thread_dispatcher` against the
  pre-change tree (reproduced independently in a scratch copy of `HEAD`).
- GREEN: `pytest -o addopts="" -q` → 33 passed, 12 subtests; `unittest discover`
  in the venv → 32 tests OK; `compileall` OK.
- Display smoke (`DISPLAY=:0`, independent probe): summary `{folders, files,
  total_size}` correct, both rows filled for a duplicated path, 0 widget
  creations off the main thread, dispatcher dead after `stop()`, clean destroy.
- Slice boundary: T9 is one commit (`32be48a`, 445 changed lines in the view);
  the whole branch is past the ~400-line guidance, so publishing should be
  chained per commit.

### T10 evidence (2026-11-28)

Found by independent verification of T9, not by the implementation report.

- RED before the fix: the display-gated early-close test failed with
  `Thread-1 (waiting_to_create) still polling after the window closed`, and the
  run then hung until its 180 s timeout (exit 124) because the non-daemon poller
  was joined at interpreter shutdown. The off-main-thread test failed with a
  second thread in the GTK access set.
- GREEN: `DISPLAY=:0 pytest test/test_properties_threads.py` -> 13 passed;
  `pytest -o addopts="" -q` -> 36 passed, 12 subtests; `unittest discover -s test`
  -> 35 tests OK.
- Independent parent probe (25x300 files, close at 80 ms): dispatchers dead,
  no `waiting_to_create` thread after 1 s, no non-daemon threads left, process
  exit 0.
- Change: the poller waits on a stop event set by `Information.stop()`, is a
  daemon, is never joined, and builds its summary in the main context through
  the dispatcher. `Properties.on_unrealize` stops both pages.

### T10 reopened (S12, 2026-11-28)

Independent verification of `c28d658` found the fix correct but the test module
broken headless: `test/test_properties_threads.py` imports `Properties` at module
level, which pulls `utilities/screen_info.py`, whose class body calls `tk.Tk()`.
`unittest discover` headless went from 32 OK to 23 tests with 1 import error, so
the early-close guard does not exist headless at all. Blocker to fix: keep the
module importable without a display, import the window where it is used, and pin
the headless contract plus the process-exit contract with durable tests.

### T10 reopen closed (S12, 2026-11-28)

- Fix: the test module imports `Properties` lazily inside `build_properties()`,
  so importing it no longer reaches the Tk-based `screen_info`; the display gate
  requires both a GDK display and a working Tk root.
- New durable tests: headless import, process exit after an early close, GTK
  access on the main thread for the permissions page, stop-listener ordering.
- Headless `env -u DISPLAY -u WAYLAND_DISPLAY unittest discover -s test` ->
  Ran 39, OK (skipped=5). With `DISPLAY=:0`: `pytest -o addopts="" -q` ->
  40 passed, 12 subtests.

### T11 scope (user decision, 2026-11-28)

User chose "Dejar la revisión terminal y seguir corrigiendo": the review stays
terminal at `native_stop_required` and delivery stays untouched, while the
actionable findings are fixed. `R3-003` is excluded as a false positive
(`utilities/remove.py:237` awaits `wait_response_dialog`, which destroys the
dialog after the future resolves); the escalated `R3-001` and
`R4-DOWNLOAD-RACE` were never surfaced and stay open for inspection.

### T11 evidence (2026-11-28)

- S13: `result_total_files` now has one writer, in the main context; the
  permissions poller no longer assigns it either. RED: the scan worker stored the
  summary off the main thread.
- S15: the password read is bounded by `PASSWORD_TIMEOUT` and returns the same
  cancellation result the dialog produces, so `uncompress` posts exactly one
  result on every exit path. RED: the extraction blocked forever on the read.
- S14: `wait_copy_result` ends with a visible outcome instead of looping while its
  worker stays alive. RED: the wait never returned and `copy_file` hung.

Parent correction on top of the worker's S14 fix: the first version reused the
failure branch, which unlinks the destination. A stalled-not-failed copy may
still be writing that file, so a timeout would have deleted a destination the
user was copying over. Now only a destination that stops growing for
`RESULT_TIMEOUT` counts as stalled, the wait sets `copy_wait_timed_out`, and that
path reports the stall without touching the file. RED for this rule: with the
progress signal patched away, the slow-but-progressing copy is reported stalled
(`None != {'ok': True, 'error': None}`); GREEN with it.

Evidence: `pytest -o addopts="" -q` -> 48 passed, 12 subtests; headless
`unittest discover -s test` -> Ran 47, OK (skipped=6).

### Attribution of the escalated findings (2026-11-28)

Read-only attribution against base b3534e6. All three are candidate-caused:

- R1-001: base went straight from the confirmation to the worker with no reset;
  the branch added `stop_deleting = False` before spawning, so a cancelled worker
  can be revived by the next deletion.
- R4-DOWNLOAD-RACE: base downloaded inside the main-loop callback, so it could not
  interleave. Moving the transfer to a thread turned the pre-existing check into a
  real race, and the failure branch unlinks a file the worker may not own.
- R3-001: base piped the password into `sudo -S`, which gave sudo EOF and failed
  fast; the pty rewrite keeps the pty open, so a re-prompt blocks forever.
- The stale location the review reported for R4-DOWNLOAD-RACE is
  `views/mlncommander_explorer.py:719,745-750,761,763-764`.

### T12-T14 evidence (2026-11-28)

- T12: RED `0 != 5` ("the cancelled deletion kept unlinking its tree") plus the
  cancelled worker finishing the next deletion's dialog. GREEN with a per-deletion
  event; the second deletion completes normally.
- T13: RED 3 failures (two drops both claimed one name; a failed download deleted
  another worker's file; the refused drop still reached the network). GREEN with an
  O_EXCL claim; success path, name and messages unchanged.
- T14: RED 6 failures (no bounded read existed). GREEN after bounding every wait,
  detecting a re-prompt by its markers, and reaping and closing on every path.
  Echo is off, so the password no longer appears in failure output.
- Parent correction to T14: the first version used a 10 s inactivity deadline, which
  would stop a legitimate silent recursive chown/chmod halfway and leave the tree
  half-changed. The deadline is now 300 s and exists only as a stuck guard; the
  wrong-password path is still detected by its markers in milliseconds.
- Evidence: `pytest -o addopts="" -q` -> 61 passed, 12 subtests; headless
  `unittest discover -s test` -> Ran 60, OK (skipped=6).

### T14 verification outcome (2026-11-28)

- S16 MET: per-deletion event, per-call dialog, no shared cancellable flag left in
  the delete path; probes in both directions.
- S17 MET: exclusive claim, symlink target untouched, own partial removed only;
  residuals are the same class as base (a hard death leaves a stale partial).
- S18 NOT MET for non-English locales: sudo's "Sorry, try again." is translated in
  34 locales, so the markers missed it and the read waited the full 300 s, returning
  raw sudo text instead of "Password incorrecto".
- Advisories to fix in T15: a marker phrase inside command output stops a running
  command and reports a false wrong password; an injected `spawn` raising a
  non-OSError leaks `master_fd`.
- Mutation checks confirmed the three new test modules are non-vacuous.

### T15 evidence (2026-11-28)

- Blocking finding closed: the privileged child runs with a fixed untranslated
  locale, and a rejection is a second sudo prompt line ending the output, not a
  phrase. RED before the fix: the Spanish re-prompt waited out the deadline and
  returned raw sudo text.
- Second clause: a command failure whose text contains a marker phrase is reported
  as itself (`cannot access`) instead of `Password incorrecto`. RED before: it was
  reported as a wrong password.
- Descriptor leak from a non-OSError `spawn` closed: every path now closes once, and
  a spawn exception becomes a failure result. RED before: the exception escaped.
- Durable tests added from the verification set: locale re-prompt, marker and prompt
  in output, a child ignoring the stop signal, both spawn failures, reverse
  delete-cancel, recursive cancellation, symlink destination, and a claim that
  fails while a second drop is refused. Mutation check: the end-anchor rule is
  non-vacuous.
- Deliberate behaviour change: privileged commands run through this sudo path now
  inherit `LC_ALL=C`, so their own error text is English even for a Spanish user.
  The pkexec path is unchanged. Reverting it would cost locale-independent
  wrong-password detection.
- Evidence: `pytest -o addopts="" -q` -> 71 passed, 12 subtests; headless
  `unittest discover -s test` -> Ran 70, OK (skipped=6).

### T16 evidence (2026-11-28)

- sudo keeps the fixed untranslated locale; the command after `--` is started
  through `env` with one validated `LC_ALL` assignment, so command errors are back
  in the user's language while rejection detection still works.
- The locale is read from `LC_ALL`, then `LC_MESSAGES`, then `LANG`, and used only
  when it is a single safe token; otherwise the fixed fallback applies. An already
  untranslated locale adds no argument. Every value is one argument, no shell.
- RED before the change: the vector lacked the assignment (10 failures). GREEN
  after: focused file 16 passed; hostile values such as `es_ES.UTF-8; rm -rf /`
  produce a single token or the fallback.
- Not executed against a real sudo (no password available here); the locale
  delivery was verified with the real `env` binary.
- Evidence: `pytest -o addopts="" -q` -> 75 passed, 23 subtests; headless
  `unittest discover -s test` -> Ran 74, OK (skipped=6).

### T17 evidence (2026-11-28)

- Measured on the real CIFS mount before the change: `shutil.copy` (sendfile)
  276-284 MB/s; buffered loop 716-737 MB/s at 256 KiB and 776-806 MB/s at 4 MiB.
  Block curve on the mount: 0.25/1/4/8/16 MiB -> 710/745/776/767/759 MB/s, so the
  size plateaus at 1-4 MiB and the real factor is avoiding sendfile on this mount.
  Locally sendfile stays about 11% faster (4432 vs 3948 MB/s), accepted.
- After the change, 64 MiB to the share with 7 interleaved runs: best 275 MB/s
  before, 760 MB/s after (2.6-2.9x), copies byte-identical.
- Progress no longer re-lists both directories in a tight loop (RED showed 447542
  listings in 2 s and closing blocked 20 s inside a listing). Updates are paced at
  0.5 s from the destination size, the lost-mount listing runs at most every 5 s
  and never while a file is being written, and the close path does not join.
- Each panel refreshes at most once per copy, always through the main loop; the
  transfer window no longer lists the destination on close (RED: 2 refreshes).
- No filesystem detection was added: measured cost of skipping it is about 11% on
  local disks, and the block size beyond 1 MiB brings nothing.
- Behaviour changes accepted: the destination panel is not reloaded if the user
  navigates it away mid-copy, and a dead mount during one huge file surfaces as
  the worker error instead of the network-loss dialog.
- Evidence: `pytest -o addopts="" -q` -> 83 passed, 23 subtests; headless
  `unittest discover -s test` -> Ran 82, OK (skipped=6).

### T17 verification (2026-11-28)

No blockers. Independent reproduction on the share: `shutil.copy`/sendfile median
247.7 MB/s (best 259.4) against the committed worker's median 724.4 MB/s (best
790.7), 2.92x, 16/16 copies byte-identical; local penalty 0.93x, as documented.

Important caveat from that verification, which matches the parent's own diagnosis
of the user's 3 GiB copy: when the mount itself delivers 35-120 MB/s, the buffer
change makes no difference (0.86-0.99x). The win only exists above roughly
250 MB/s per stream, so a share that is slow in every client is a mount or server
problem, not an application one.

Also verified: copy correctness across sizes and modes, cancellation and failure
leaving only their own partial, the close path never blocking the main thread,
pacing (0 listings while a file is written, at most one per interval otherwise),
and exactly one refresh per panel. Mutation checks confirmed the new tests bite.
Durable tests from that verification live in `test/test_copy_pacing_verifier.py`.

Parent diagnosis of the 3 GiB copy (measured): network 8.7 Gbit/s per iperf and
1.076 GB/s aggregate with four parallel readers; a single stream reaches only
176-422 MB/s, and sustained writes settle at about 200 MB/s after the server cache
burst. The ceiling is the mount's single-stream behaviour (`cache=none`,
`actimeo=0`, no readahead or write-behind), not the application. Recommended fix
is a mount change the user applies with root: `cache=strict,actimeo=30`.

### T18 measurements (2026-11-28, /usr/bin, 5159 entries)

- `os.scandir` names only: 2.1 ms.
- `File_manager.get_path_list`: 642.8 ms.
- `File_or_directory_info` per entry: about 0.9 ms, ~550 ms for the directory.
- Conclusion: the lag is model construction on the main thread, not GTK drawing;
  `Gtk.ColumnView` already virtualises rows.

### T18 evidence (2026-11-28)

- /usr/bin with 5159 entries, three runs each, same probe against the base commit:
  `Explorer.load_data` 673-709 ms -> 122-125 ms; entry to first paint 724-754 ms ->
  143-145 ms. Phase one alone (scandir, name sort, 5160 rows) is 62 ms. Metadata
  arrives in 52 batches with a worst main-loop block of 5.6-7.2 ms instead of one
  690 ms block.
- Phase one uses `DirEntry.is_dir(follow_symlinks=False)` with no stat, no compressed
  probe and no permission lookup; phase two enriches from a daemon worker that
  publishes plain dicts through the main-context dispatcher and is cancelled on
  directory change or destroy.
- Rows keep one GObject property (`path`, the one the selected-items views read); the
  other nine fields are plain attributes, because nine property writes per row were
  most of the model cost.
- S25 is only partly met end to end: model construction is 62 ms, but the first paint
  is about 143 ms because roughly 60 ms is the pre-existing per-visible-cell
  `set_model`/setup cost, identical with 300 rows and with 5160 rows. Reaching "low
  tens of ms" needs that cell setup refactored, which is a separate item.
- Pre-existing defect found and NOT caused by this change (reproduced on the base
  commit): filtering a 5160-row store attached to a `Gtk.ColumnView` aborts GTK in
  `controls/action_keys.py::find_name_path` (`gtklistitemmanager.c:1039`). So "type
  in the search bar on a huge directory" could not be verified end to end; the model
  rule is pinned by a test instead. Worth its own task.
- Evidence: `pytest -o addopts="" -q` -> 107 passed, 23 subtests; headless
  `unittest discover -s test` -> Ran 106, OK (skipped=6).

### T19 evidence (2026-11-28)

- S28 fixed: `size`, `date_created_str` and `permissions` are GObject properties again and the cell
  binds them with SYNC_CREATE; the icon follows a `type-changed` signal; unbind releases every
  binding of a recycled cell; the batch no longer re-splices. Real window: 204 stale labels out of
  205 visible cells -> 0, with no scrolling. RED reproduced through the real bind: the label was
  empty before and after enrichment while the row already had its size.
- S27 partly: the store order was NOT reproducible as wrong in a fresh window. The reproducible
  defect was that phase one and the column sorters used different comparators, one of them not
  antisymmetric (file against directory returned 0), case-sensitive, with no tie-break. Both now
  share one documented order: back row, directories, files, by lower-case name with a case tie-break.
  GTK 4.24 caches ColumnView sorter keys, so enrichment never re-sorts on its own; the sorted
  column's sorter is replaced once when enrichment finishes, and only for a non-name column
  (~81 ms once on 5160 rows).
- Measured on /usr/bin, real window, medians of 5 runs (82c1173 -> this change): phase one
  53.8 -> 58.7 ms; `set_model` 94.9 -> 118.6 ms (bind work moved inline, 8.7 -> 46.3 ms, and labels
  now actually update); folder-icon lookups 19.2 -> 1.2 ms; longest main-loop block 226.4 -> 124.2 ms.
  `load_data` total 120.5 -> 142.4 ms: more honest work in the same place, with a shorter worst block.
- Evidence: `DISPLAY=:0 pytest -o addopts="" -q` -> 125 passed, 23 subtests; headless
  `unittest discover -s test` -> Ran 124, OK (skipped=10); display run -> 124 OK, 0 skipped.
- Still open: a probe window stayed visible up to ~90 s before the close directive (now every probe
  destroys its window in a finally under a timeout); the pre-existing search abort on a huge
  directory; and the completion re-sort block of ~81 ms.

### Real-use confirmation (2026-11-28)

The user ran the published build (`main` at 4c1847d) and confirmed the result: entering
/bin shows the names instantly and the metadata fills in about a second later. That
closes S27/S28 in real use, beyond the probes: the listing paints from the names-only
pass and the enriched values reach already bound cells without scrolling.

### T20 evidence (2026-11-28)

- `packaging/build_appimage.sh`: no root, no network, temporary work directory it
  removes. Builds the AppDir from the current commit, ships the payload with a
  relocated Python 3.14 and the virtualenv site-packages, installs the desktop file
  and icon, names the artifact from `git describe --tags`, runs appimagetool, then
  smoke tests: extracts to a random path, proves the third-party imports resolve from
  the bundled tree and not from this machine, and starts the app under a timeout
  (verified it acquires `com.mel0n.mlncommander` on the session bus).
- Parent re-ran it on this machine: exit 0 in 26 s, artifact 18 MB
  (`mlnCommander_v1.05-1-g6eaddc0.AppImage`), smoke passed, no build path such as
  `/opt/mlncommander` embedded.
- `--bundle-gtk` variant: 25 MB, libgtk-4 and libpython loaded from the mount; its
  GTK is the build machine's, so it is not portable and the script says so.
- Host requirements documented in README and in the script header: GTK 4 with matching
  typelibs, libtk8.6 and libtcl8.6 (the window queries the screen size through Tk),
  an X11 display, and glibc at least as new as the build machine's.
- Verified tag naming in a throw-away clone: `v9.99.0` produced
  `mlnCommander_v9.99.0.AppImage`, matching the naming used by earlier releases.
- Not run: the test suite (application source untouched).
