# A Lane streams its transcript

A Lane ran under `--output-format json` and its output was captured in one
buffer. Nothing reached disk until the process exited. So a Run in flight
stated nothing about itself, and a Driver killed part way through left a Run
directory holding a Briefing and no evidence at all.

A Lane now runs under `--output-format stream-json --verbose`, and the Driver
writes each event to `attempt-NN.jsonl` as it arrives. The last event is the
same result document the classifier already reads, so classification is
unchanged in substance.

## Consequences

The Driver also passes `--include-partial-messages`. It consumes those chunk
events and does not store them: they advance the Progress Record and are
dropped. Without them a Lane that thinks for six minutes on one turn emits
nothing for six minutes, and "no activity" would describe the format rather
than the Lane. With them stored, one night of work writes about a gigabyte.

`attempt-NN.json` becomes `attempt-NN.jsonl`. This is a stored-format change.
A reader of an older Run directory still finds the old file.

The classifier must accept a truncated stream. A killed Lane leaves a file
whose final result event never arrived, which is a case it never saw before.
Read that as `launch_failed`, never as success.

Warning: the reader blocks on the pipe, so a timeout cannot be checked inside
the read loop. A Lane that hangs before it writes anything would never be
killed, and `--lane-timeout` would silently stop working for the one case it
exists to catch. The clock runs on its own thread for that reason. A timeout
still reports exit code 124, the number `capture` reports and `classify`
reads.

Measured 2026-08-01, against `claude 2.1.220`: `--output-format stream-json`
under `--print` refuses without `--verbose`, with
`Error: When using --print, --output-format=stream-json requires --verbose`.
