# Authenticated private staging

After both endpoints support the protocol, use an execute-scoped bearer for the selected eligible node with the signed bridge enabled. Supply GWAY_UPLOAD_BEARER through the environment. Never paste credentials or file bytes into a chat. Example with placeholders:

    python -m gway_remote.upload_client "$NODE" "$FILE" --request-id "$RID"

Use a fresh random 32-character lowercase hex RID per transfer. Rerun with the same file, principal, node and RID to resume. Add --action status to inspect or --action cancel to remove an unfinished transfer. After cancellation the state is missing. Completed files are never removed by cancel.

MCP node_file_upload repeats node, request_id, destination (staging), size (0 through 67108864) and sha256 (lowercase hex) on every action. Begin with action begin. A partial receipt gives the next byte offset. For append supply offset and data (standard base64 of 36864 bytes or the exact smaller remainder). Identical replay is safe. Use status after ambiguous transport failures. On digest_mismatch cancel and restart. On busy retry later. Only complete verifies the full digest and publishes atomically without replacement. Partial offsets describe observed length, with durability guaranteed only after successful sync at completion.

Receipts echo the manifest and action without data. Only status complete supplies a relative path under the installation user's home, .gway-uploads/<opaque key>/payload. No unpack, install or execution occurs. Linux requires renameat2. Other platforms return unsupported pending #1270. Private directories use 0700 and files 0600. Eight transfer directories including completed files and a 64 MiB free space floor bound storage. After consumption the local user must remove the consumed payload and its empty transfer directory. No automatic sweeper.

The client uses one HTTPS request per action. A 48,675,161 byte object needs 1321 appends plus begin and complete. Local synthetic timing excludes real network and SSH startup latency.
