# Offline activation rehearsal

This opt-in adapter is stacked on the content and supervisor changes. Nothing
imports it on the live path. It adds no service, admission policy, staging
permission, workflow or repair command. Do not use it to enroll an existing
installation.

## Reproduce on disposable unprivileged Linux

The short test uses the actual broker and activation controller with tiny
stand-in files. The explicit build requires CPython 3.12 x86-64 Linux, pip
with --python support and the exact public inputs below. Use a private empty
input directory. Prepare the data separately, outside the test process.

```sh
rev=84a8e1411e70e11ba8d5ca2e96d97cad53739832
curl -fsSL "https://codeload.github.com/arthexis/arthexis/tar.gz/$rev" -o source.tar.gz
tar -xOf source.tar.gz "arthexis-$rev/requirements.txt" > requirements.txt
python3 -I -m pip --isolated download --only-binary=:all: -d wheels -r requirements.txt
```

Use the exact distributions in tests/deployment/arthexis-lab.sha256 if the
resolver has moved. The test verifies the archive and each of 42 local wheels
before use. No fallback to network, building packages or accepting a new hash.
From the Remote repository run

```sh
python3 -I -B -m unittest discover -s tests/deployment -p test_arthexis_activation.py -v
python3 -I -B tests/deployment/test_arthexis_activation.py "$INPUT_DIRECTORY"
```

The second command creates a new release in a temporary directory. It uses
a copied interpreter, removes only the new lib64 alias, installs the pinned
wheel set offline, runs pip check and imports the seven direct requirements.
It exercises the actual bridge over a socket pair. Source archive SHA-256 is
53a4dde085fdda9d41fdf732608ba0ab51ff8cdadc9fd3cd40148a24456879dc.
The tested source is the archive without .git. The production checkout and
native target wheels need independent qualification. Never edit an installed
tree to fit the no-link profile.

## Boundary exercised

The lab calls broker accept, worker, run and request_status. It substitutes
the worker spawn and runner invocation, using the real arthexis-activate.py
main, its activation lock, journal, pointer and SQLite integrity check.
In full mode it runs the product generation check, migrate and seed in the
fresh venv and GET /health/ through Django's test client. The host identity,
package and canary checks, systemd, port check, cgroup, component health
and observed installed revision are simulated. Kernel cleanup first fails
and then succeeds. The real broker publishes request and status. The test
checks a second SQLite admission and competing worker cannot enter during
completion. Replacing current even with the same target invalidates the
session. This exercises a cooperating writer protocol, not privileged
writers or simultaneous independent hosts.

The trusted caller owns a pinned root FD and walks each protected ancestor
with provision. For a future root process start at / and supply each path
component down to an existing root-private parent on the same mount.
Mode, ownership, inode and link checks run again during use. Each request
gets exclusive 0700 directories for content and journal and a synced random
0400 key. No existing namespace is reopened. The lab alone uses the local
UID and a private temporary anchor. Logical isolation within one UID cannot
demonstrate separation of real service identities. Provisioning does not
change existing permissions or provide any credentials to the installer.

Under the worker publication lock, enter new_release before creating the
release and leave only after activation succeeds. The two inherited Linux
lock descriptions must be verified in reconcile/deploy order, or both
must be available for exclusive acquisition. Do not pass the supervisor,
key or witness to the worker. After worker exit, cleanup and release of both
owner locks, finish takes the broker SQLite admission transaction and the
activation lock. The supervisor takes the owner, transition, provider and
worker locks within each snapshot. Locks are not a continuous barrier across
snapshots. Claims are blocked during the full scan and observation. Do not
enable this on a busy broker before measuring contention. A failed call,
missing key, restart or ambiguous result must quarantine the attempt.
The checks cover a point observation only.

## Cutover gate

The actual shell holds reconcile FD 8 across the worker while the separate
runner holds deploy FD 9. The lab launches two independent unprivileged
owner processes. Each holds a real flock and transmits one open file
description on its own inherited Unix seqpacket socket. The supervisor
checks kernel SCM_CREDENTIALS against the live child's PID and UID, the
request and role label, descriptor count, truncation flags, inode and lock
ownership. Wrong sender fails. No public socket or listener exists.
The parent must establish private socketpairs with SO_PASSCRED before
launch, track live non-reaped children, prevent descriptor forwarding and
serialize calls. Owners must never explicitly unlock the borrowed open
description while in use. This protocol assumes cooperative trusted owners.
Production still needs reviewed wiring across the actual systemd boundary
and a trusted process whose lifetime spans worker exit and cleanup.
A direct call inside the current runner would contend with the shell and
lose the witness on exit. No host IPC or new privileges are enabled here.

Before consumer cutover, separately authorize a single supervised **new**
activation in an isolated ABB-equivalent systemd environment with the real
service identities, target architecture and staging boundary once that
handoff exists. No current node or existing release is a test target.
Without live owner authorization, fresh identity and an uninterrupted write
barrier spanning readback and rollback, manual manifest repair is unsafe.
The adapter grants no write authority over the manifest.
