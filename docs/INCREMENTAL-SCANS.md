# Incremental scans

[← README](../README.md)

A scan stats every audio and cue file and compares its size and time with
the last scan. A folder with a file added, removed or changed is parsed
again as a whole (a cue sheet only finds files in its own folder); every
other folder keeps its tracks from the state file. A file's time is compared
in whole seconds, so a scan on a NAS and one from another machine over SMB
can share one destination: SMB reports times less precisely. While parsing, the
state is saved at least once a minute, and when the scan is stopped (Ctrl+C,
an error), so the next scan parses only the folders that were not done yet.
The collection itself is written when parsing is complete. Two scans of
one destination never run at once: the second stops with an error and
exit code 75 (`EX_TEMPFAIL`), so a caller can try again later. A lock
left behind by a scan that died is removed when its process is gone, or
after 24 hours.
