# Recuperar el servicio de enrollment desde la consola de Watchtower

Esta operación local continúa **solo un intento de cuarentena admitido** que dejó
un recibo de esta versión. Funciona sin MCP, sin token de GitHub y sin conexión
de red durante el incidente. No sirve para iniciar una migración nueva.

## Preparación obligatoria antes del corte

1. Integra la recuperación y #1373 en main tras revisión independiente y CI.
   El SHA del intento debe incluir ambos cambios. Un intento anterior sin recibo
   no se puede recuperar con este comando. No uses un merge de prueba.
2. Confirma autorización de cuarentena, ventana, operador de consola, ausencia
   de otros escritores y custodia de evidencia. Reserva espacio para el código,
   las siete copias privadas (hasta 56 MiB), la copia previa de SQLite y una
   captura completa del ledger con sus archivos auxiliares por recuperación.
3. Prepara un clon nuevo de root desde la consola de ubuntu. Anota la ruta y
   el SHA en el parte privado. Guarda también la revisión histórica limpia
   sin ejecutarla. No uses el checkout mutable del runner. El SHA se copia
   del commit fusionado y aprobado en la interfaz de GitHub.

```bash
set -euo pipefail
set +x
umask 077
test "$(id -un)" = ubuntu
sudo -v
read -r -p 'SHA exacto de main aprobado > ' SHA
[[ $SHA =~ ^[0-9a-f]{40}$ ]]
KIT=$(sudo mktemp -d /opt/enrollment-console.XXXXXXXX)
NEW=$KIT/release
sudo git clone --no-checkout https://github.com/arthexis/gway-remote.git "$NEW"
test "$(sudo git -C "$NEW" rev-parse origin/main)" = "$SHA"
sudo git -C "$NEW" checkout --detach "$SHA"
sudo git -C "$NEW" worktree add --detach "$KIT/historical" 8463712ebeb3b2ba366a5848fe2164755944c505
test "$(sudo git -C "$KIT/historical" rev-parse HEAD:gway_remote)" = 8c646a71ad6961403e00b3780b3ab210eb9939a4
sudo test -f "$NEW/scripts/enrollment_console.py"
sudo git -C "$NEW" diff --quiet HEAD --
sudo env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin /usr/bin/python3 -I -B - "$NEW" "$SHA" <<'PY'
import runpy,sys
tool=runpy.run_path(sys.argv[1]+"/scripts/enrollment_console.py")
tool["checkout"](sys.argv[2])
tool["load_release"]()
tool["wiring"]()
tool["healthy"]()
print("Consola, unidad y escucha verificadas")
PY
sudo df -h /opt /var/lib/gway-remote/watchtower /var/backups/gway-remote-watchtower/enrollment
printf 'KIT=%s SHA=%s\n' "$KIT" "$SHA"
```

Detente ante cualquier error. Conserva el clon intacto y el acceso por consola
durante la ventana. No abras un segundo lock manual. El despliegue inicial sigue
siendo exclusivo del workflow admitido en main con la revisión indicada,
apply_migrations y quarantine_legacy activados e inspect_schema desactivado.
No simules Actions ni generes recibos manualmente. La guardia de cuarentena
usa enlaces físicos dentro del directorio de drop-ins. El fichero oculto de
cada intento se identifica con la huella del recibo (RUN, SHA, ticket e
identidad del ledger). El marcador .enrollment-current continúa vigente tras
retirar la guardia. Solo la admisión de otro intento puede sustituirlo.
No copies, borres, renombres ni reconstruyas estos archivos.

## Incidente · comprobar antes de autorizar

Espera a que el intento haya terminado. Confirma que no hay otro trabajo,
operador o escritor. Anota SHA, ID numérico de la URL de Actions (no el job ni
el número de intento), resultado y última etapa. La cuenta ubuntu necesita sudo
y una terminal interactiva. No uses tuberías para responder a la confirmación.

```bash
set -euo pipefail
set +x
umask 077
test "$(id -un)" = ubuntu
sudo -v
read -r -p 'KIT del parte > ' KIT
read -r -p 'SHA que recibió admisión > ' SHA
read -r -p 'ID de ejecución de Actions > ' RUN
[[ $KIT =~ ^/opt/enrollment-console\.[[:alnum:]]{8}$ ]]
[[ $SHA =~ ^[0-9a-f]{40}$ && $RUN =~ ^[1-9][0-9]{0,19}$ ]]
NEW=$KIT/release
S=gway-remote-watchtower-enroll.service
F=/etc/systemd/system/$S.d/90-enrollment-maintenance.conf
R=/var/backups/gway-remote-watchtower/enrollment/enrollment-admitted-$RUN
test "$(sudo realpath -e "$KIT")" = "$KIT"
test "$(sudo stat -c '%u:%a' "$KIT")" = 0:700
test "$(sudo git -C "$NEW" rev-parse HEAD)" = "$SHA"
sudo git -C "$NEW" diff --quiet HEAD --
sudo systemctl show "$S" -p ActiveState -p SubState -p MainPID -p Result -p DropInPaths -p NRestarts
sudo stat -c '%n %u %a' "$R" "$R/admitted"
sudo test ! -e "$R/complete"
if sudo test -e "$F"; then
  sudo stat -c '%n %u %a' "$F"
else
  sudo test -f "$R/starting"
fi
sudo env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin /usr/bin/python3 -I -B - "$NEW" "$SHA" "$RUN" <<'PY'
import runpy,sys
tool=runpy.run_path(sys.argv[1]+"/scripts/enrollment_console.py")
tool["checkout"](sys.argv[2])
tool["load_release"]()
tool["receipt"](sys.argv[2],sys.argv[3])
print("Recibo vigente y guardia compatibles")
PY
```

Si falla esta verificación, detente. Un recibo antiguo no puede adoptar la
guardia de otro RUN aunque coincidan el SHA, el paquete y el ledger. Tampoco
puede usar el intervalo entre retirada y arranque de un intento posterior.
Sin guardia ni starting no hubo traspaso recuperable. Si el servicio sigue
activo antes del corte, no lo pares. Si ya existe complete, no repitas el
intento. Un fallo posterior a la recuperación verificada es otro incidente.

## Orden de recuperación autorizada

Obtén autorización expresa para el SHA y RUN, parar el proceso si procede,
preservar evidencia privada, permitir la recuperación automática de SQLite
si quedó un journal de rollback, terminar el intercambio y las migraciones
pendientes, converger el drop-in y arrancar el servicio. Ejecuta **solo**
este bloque en la misma consola tras las comprobaciones anteriores.

```bash
sudo env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin /usr/bin/python3 -I -B \
  "$NEW/scripts/enrollment_console.py" "$SHA" "$RUN"
```

Escribe exactamente `RECOVER FORWARD <RUN> <SHA>` sustituyendo ambos valores
por los impresos. El comando toma el mismo flock de ubuntu sobre
~ubuntu/.local/state/gway-remote/deploy.lock. Si está ocupado, no lo borres.
Verifica el recibo de root, el inode del ledger, la revisión y la unidad.
Estas son las ramas automáticas de la misma orden.

| Situación | Acción |
|---|---|
| Guardia válida antes del intercambio, incluso proceso aún activo | Recarga, para y captura. Exige el mismo ticket, leases y referencia histórica antes de preservar e intercambiar. Nunca inicia el árbol antiguo. |
| Paquete nuevo y legacy-pre-windows | Verifica la cuarentena original, manifest y siete copias. Ejecuta 000, 001 y 002 en una transacción con backup previo. |
| Interrupción de SQL | La disposición real decide. Tras rollback íntegro continúa la transacción completa. Con current no reproduce SQL. Rechaza estados parciales. |
| Paquete nuevo y current | Preserva DB y WAL actuales. Verifica código, lanzador, configuración y drop-in. Retira la guardia solo tras revalidar. |
| Caída después de retirar la guardia o fallo de arranque | Exige starting y código exacto. Si ya está sano verifica y cierra. En otro caso vuelve a armar la guardia, detiene y recupera la versión actual. |
| Error de escucha o inicio durante recuperación | Intenta volver a armar la guardia y parar. Comprueba el resultado en consola. Corrige la causa, vuelve a obtener autorización y ejecuta la misma orden con el mismo recibo incompleto. |

### Corte durante una transacción SQLite

No abras el ledger con sqlite3 ni ejecutes check sobre la copia activa antes
de la captura. Usa la misma orden de consola. Con lock, propietario detenido
y guardia del intento verificada, guarda el conjunto original en incident-*,
sincroniza archivos y directorio, compara hashes e identidades y vuelve a
comprobar que no haya escritores. Si existe -journal, solo admite DB y journal
juntos. Abre la base existente en modo rw sin crearla y pide BEGIN EXCLUSIVE.
El motor SQLite puede revertir páginas y retirar su propio journal al recuperar.
El operador no debe borrar, truncar ni reproducir archivos auxiliares. Se
conserva la copia previa del journal. Si hay WAL sin journal de rollback se
mantiene la vía normal de lectura y conservación del WAL.

La consola exige integridad, claves foráneas, esquema y disponibilidad, y
confirma el mismo estado en lectura antes de decidir si procede la migración.
Si falta evidencia, hay sidecars incompatibles, bloqueo, corrupción o esquema
ambiguo, detente con la guardia puesta. Conserva todo para revisión.

## Evidencia de éxito y límites

```bash
sudo test -f "$R/complete"
sudo test ! -e "$F"
sudo test ! -L "$F"
systemctl is-enabled --quiet "$S"
systemctl is-active --quiet "$S"
sudo systemctl show "$S" -p MainPID -p ActiveState -p NRestarts -p Result
sudo ss -H -ltnp 'sport = :8788'
sudo find "$R" -maxdepth 1 -type d -name 'incident-*' -printf '%f %U %m\n'
```

Exige RECOVERED y una sola escucha en 127.0.0.1:8788 del MainPID estable.
La escucha no prueba la salud funcional. Verifica también la señal de salud
autorizada del sitio sin generar inscripciones. Conserva los directorios
incident-* de root con DB, WAL, SHM o journal presentes y hashes.json. Si
cambió el drop-in gestionado se conserva su contenido anterior. No publiques
archivos, rutas privadas, datos de dispositivos ni credenciales.

Ante STOP, corte de energía o desconexión, repite las comprobaciones del
incidente antes de decidir. No presupongas que la guardia quedó puesta.
Una guardia ajena, falta de recibo, inode distinto, paquete o ticket alterado,
backup no verificable, sesiones vivas, fallo de integridad o cambios en el
checkout exigen revisión independiente. El lock y la revisión de /proc no
sustituyen la exclusión de escritores externos.

**No hay rollback destructivo en esta orden.** Si avanzar es imposible, conserva
todas las versiones y exige otra aprobación de restauración. Comprueba la
procedencia e integridad del backup pretransacción y concilia todas las
escrituras posteriores, incluidos WAL, recibos, invitaciones y efectos externos.
Si no se puede demostrar su ausencia o conciliación, no restaures datos.
Ensaya con el checkout histórico limpio y copias aisladas. Nunca uses el
árbol en cuarentena ni sus .bin como código. No retires la guardia a mano.
