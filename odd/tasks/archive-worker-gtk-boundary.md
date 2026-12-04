# Archive worker GTK boundary
Branch: `fix/archive-worker-gtk-boundary`.
Scope decision: confine this change to moving compression and extraction widget access to the GTK main context; leave transfer concurrency and cancellation semantics unchanged.

## Specs
S1. "ok, aplica las medidas que consideres, haz una rama nueva"
S2. "lo que quiero esque me indiques, si sería mejorableo no"

## Tasks
- [ ] T1 (S1-S2): Route compression option capture and UI completion through GTK main context; inline; commit pending.
- [x] T2 (S1-S2): Route extraction completion widgets through GTK main context; inline; commit pending.
- [ ] T3 (S1): Run focused and full checks, independent verification of concurrency change, and close feature branch; inline; commit pending.

## Log
L1. "ok, aplica las medidas que consideres, haz una rama nueva"
L2. Branch created: `fix/archive-worker-gtk-boundary`; read-only audit found worker-thread widget access in compression and extraction.
L3. T2 test RED (worker created Gtk.Label); GREEN after routing completion to idle callback; 129 tests passed.
