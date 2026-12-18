# Backend deployment order

The protected main push first classifies the complete revision range. One
trusted runner on gway-001 owns installs, without new runners or credentials.
The existing verified installers still own their local locks and rollback.

For an orchestration-only change, if both live installations point to the
healthy pre-push revision, the two installs can overlap: the executable and
protocol sources are unchanged in either mixed-version order. Any runtime or
unknown path, missing baseline, or mismatch uses the previous order (001,
then Watchtower, even if 001 failed). A node-only push never contacts Watchtower.

Joint verification runs only after both installers succeed and still checks the
exact active 001 backend plus the authenticated public Feed. The run summary
separates local installation, Watchtower installation and joint verification.
Keep production changes serial unless mixed-version compatibility is proven;
there is no operator override that bypasses this guard.

Both the operator wrapper and the main-push installer source the same
Watchtower MCP transaction function in the shell holding descriptor 9.
It prepares the supervisor under the ordinary lock, closes that descriptor
while systemd owns the transaction, then reacquires the lock. The remaining
Watchtower playbooks run only after the selected revision matches and the
journal is clear. Pending preparations require recovery before another
push can proceed. The push path no longer requests automatic supersession.
