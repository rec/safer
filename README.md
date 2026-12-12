# safer

Replace a file only after you finish writing it. For existing streams,
callbacks and stream sockets, delay delivery until the output is ready.

Install with `pip install safer` on Python 3.10 or later.
See the [API reference](https://rec.github.io/safer/) for modes and options.

## Save a file or discard an edit

```python
from pathlib import Path
from tempfile import TemporaryDirectory

import safer

with TemporaryDirectory() as directory:
    path = Path(directory) / "report.txt"
    with safer.open(path, "w", encoding="utf-8") as output:
        output.write("complete")

    try:
        with safer.open(path, "w", encoding="utf-8") as output:
            output.write("unfinished")
            raise ValueError("generation failed")
    except ValueError:
        assert path.read_text(encoding="utf-8") == "complete"
```

The default mode reads. Use `w` to replace a regular file. Specify an
encoding for portable text. `open` uses Python's default encoding and
`safer.dump` defaults to UTF-8 for paths and binary destinations.

Let the context manager close the wrapper. Explicit `close()` commits
immediately. A later exception cannot undo it. If you catch an error
inside the block, set `output.safer_failed = True` before exit to abort.
Enter each wrapper once and give it one owner. Avoid concurrent calls
or calling back into it during delivery. A second close does not wait.

## Choose a buffer

Memory buffering holds the full output in RAM. Use `temp_file=True`
for large outputs. Named writes always need room on disk for the entire
replacement alongside the original. Prefer generated sibling files.
An explicit scratch path must be unused and on the same filesystem for
replacement. Use trusted directories since entries can change between
identity checks and publication.

Memory append edits only the suffix and copies the original at close.
Disk append copies at open and always writes at the end. Use disk
buffering for update modes. `r+` edits a snapshot and `w+` starts empty.

For a preview, pass `dry_run=True` to discard the result or a callback
to receive it once, including empty output. Callback return values are
ignored. Allow memory for the entire preview even with disk buffering.
Memory previews show logical input. Disk file previews decode the staged
contents, including newline conversion and encoding replacements.
Strict encoding errors can abort a disk preview. Requested directories
and scratch files may still be created.

## What replacement protects

A successful replacement is atomic where the filesystem supports it.
Writers are independent and the last replacement wins. Append and update
can lose concurrent changes. Use `x` for exclusive creation. It requires
memory buffering and hard link support.

Symlinks resolve to their targets before writing. Exclusive creation
rejects existing links. Other hard links retain the old contents.
On POSIX, new files start with private permissions (0600 filtered by
the umask). Existing targets supply their mode bits at publication.
Ownership, ACLs, timestamps and extended attributes can change.
Directory permissions may allow replacement of a read-only file.
Open handles may prevent replacement on Windows.

There is no file or directory sync guarantee after power loss.
Abandoned wrappers abort during garbage collection. Forced shutdown
can leave scratch files behind.

## Deliver to an existing stream

Use `safer.writer(stream)` to leave the destination open or
`safer.closer(stream)` to close it. Opening a native file in write mode
already truncates it. Pass a path to safer to protect existing contents.
Disk buffering replays chunks to the stream.

Delivery can block or fail after a prefix was accepted. Set a timeout
where possible. Retrying can duplicate output. Use `delete_failures=False`
with disk buffering to retain scratch data for manual recovery. Check
stderr for its path. Staging failures can leave only a prefix. Replay
or owned close failures leave the complete staged output. A cleanup
warning after success does not mean you should resend.

### Sending a response

Use a stream socket with a timeout. Catch generation errors inside the
block and discard the buffered response before sending an alternative.

    def reply(sock, build_response):
        sock.settimeout(5)
        with safer.writer(sock) as output:
            try:
                build_response(output)
            except ValueError:
                output.safer_failed = True
        if output.safer_failed:
            sock.sendall(b"invalid request\n")

A delivery failure escapes the block and skips the alternative response.
The peer may have received a prefix. Close the connection or follow your
protocol's recovery rules before attempting another message.
