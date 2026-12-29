# W3 workspace fixture proposal

[case.json](case.json) defines inputs, expected results and two ordered request sequences. [responses.json](responses.json) holds the normalized command streams, witness bytes and [Docker capture](https://github.com/lilong555/fast-sandbox/actions/runs/52468951519/job/162315720698) revisions. Pin both files to one commit.

## Assertion rules

1. Start with an attached workspace in `/tmp`. Select a sequence before replay. Go uses `direct`. Python uses `with_parent` because its upload issues `mkdir -p /tmp` internally. Match each operation once, in order, including that request. Allow variable health probes and endpoint lookups.
2. Match foreground scripts directly or as `sh -c` arguments. Concatenate UTF-8 text in arrival order **within each stream**, preserving whitespace. Compare stdout and stderr separately. Run both recorded interleavings. Require one final event and the exact integer exit code, including 7 from `CommandExecError`.
3. Check the path and mode in the JSON metadata file part. Hash the raw uploaded bytes against the digest of the decoded Base64 input. Hash each download independently. Digests are lowercase SHA-256 hex.
4. For each `drop_terminal` case, replay through that operation, remove its last event and end the response normally. Require `missing_terminal` from that call. A timeout or inferred exit fails. Skip subsequent work and verify one successful delete in every case.

The loopback service serves the captured `AB` witness, echoes the uploaded bytes and simulates discovery and deletion. The Docker runs verify command side effects and container cleanup. The [replay workflow](../../.github/workflows/w3-workspace.yml) exercises both clients offline.
