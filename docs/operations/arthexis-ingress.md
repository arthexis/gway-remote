# Adopting the ABB Arthexis site

This opt-in transition targets the reviewed public installation on ocpp-abb-1.
It requires the existing certificate, ACME webroot, root-owned profile,
dedicated site and enabled symlink. It does not bootstrap TLS or a fresh host.
Run only from a reviewed root-owned GWay checkout after separate rollout approval.
Keep ordinary application deployments paused during adoption. Verify that
future release staging includes the matching arthexis-activate.py before
enabling this on an existing installation. Do not edit pinned broker recipes.

1. Record the active revision and shared service fingerprints. Review the diff
   against /etc/nginx/sites-available/arthexis.com and
   /etc/systemd/system/arthexis.service.d/50-public-web.conf. These are the only
   managed configuration inputs. Other sites, TLS material, runtime.env,
   site.env, mail.env and their credentials stay in place.
2. As root on ABB, run the following from the checkout with the full current
   commit in REV. Check mode checks eligibility and drift. Apply also collects
   assets, saves originals in a private directory under /opt/arthexis, validates
   Nginx, reloads it and checks local HTTPS with certificate verification.
   The effective profile must already match. No application restart is needed.

   ```sh
   python3 -I -B deploy/abb/arthexis-ingress.py "$REV" --check
   python3 -I -B deploy/abb/arthexis-ingress.py "$REV" --apply
   python3 -I -B deploy/abb/arthexis-ingress.py "$REV" --check
   ```

3. Expect no change on repeat. Verify both forms, admin CSS, application
   health, private readiness, CSRF and path-free access logging. Check the
   unrelated vhosts and OCPP identities. Do not request a recovery email.
   Record only revision, results and the protected backup location.

The .managed-ingress marker enables static preparation before later
activations. The unprivileged collector uses no production database or
mail settings. Each complete tree is served via current/.public-static.
Switching current changes the application and asset set together. Ensure
a rollback release also has prepared assets before manually reverting it.
The first adoption prepares the currently active release before reloading.

On a validation error the installer reinstates the two files and reloads.
For manual rollback after interruption, hold the same .activation.lock and
check that .activation-pending is absent. Restore both originals from the
recorded backup as root-owned 0644 files using same-directory atomic renames.
Run nginx -t, systemctl daemon-reload and systemctl reload nginx. Remove
/opt/arthexis/.managed-ingress only if it was absent before adoption.
Repeat the route and service checks. Keep prior releases and backups.
