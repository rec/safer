# 🧿 `safer`: A safer writer 🧿

Replace named files on successful close or defer delivery to an existing stream.

`safer` wraps file streams, sockets, or a callable, and offers an open-like
API for named files.

## Quick summary

### A tiny example

    import safer

    with safer.open(filename, 'w') as fp:
        fp.write('one')
        print('two', file=fp)
        raise ValueError
        # filename was not written.


### A note on AI use

The 6.x reliability work used a coding assistant to review failure paths.
The familiar APIs remain, but behavior is not identical to older versions:
file publication is atomic in memory mode too, invalid options fail earlier,
abandoned wrappers abort, socket sends buffer, and transactional custom openers
are rejected. `dump` accepts text serializers and has an output `encoding`
option. Please report problems through the
[issue tracker](https://github.com/rec/safer/issues/new).

### How to use

Use [pip](https://pypi.org/project/pip) to install `safer` from the command
line: `pip install safer`.

Requires Python 3.10 or later. An old Python 2.7 version is
[here](https://github.com/rec/safer/tree/v2.0.5).

See the Medium article [here](https://medium.com/@TomSwirly/%EF%B8%8F-safer-a-safer-file-writer-%EF%B8%8F-5fe267dbe3f5)

### The details

The package includes typing declarations for text/binary contexts, custom
writers, sockets, and `safer_failed`. Unknown custom binary writers require
`is_binary=True`, just as at runtime. Reads and disabled operations return
native objects without safer fields. The typing protocols are declarations,
not extra runtime classes. Caller examples live in `test/typing_examples.py`.

`safer` helps prevent programmer error from partially overwriting named files.
For sockets, callbacks, and other streams, it defers the first write until the
context succeeds. A final stream write can still block, fail, or be partially
accepted, so use an application-level framing and acknowledgement protocol
when delivery must be all-or-nothing.

If final stream delivery fails, the destination may already contain a prefix
and the wrapper cannot resume it. Do not retry the whole operation unless the
destination protocol makes that safe. Disk-buffered writers delete scratch
data on failure by default; use `delete_failures=False` to keep it for manual
recovery. The retained file holds the full buffered output, not just its unsent
suffix, and its path is reported on stderr. No delivery acknowledgement or
accepted-byte total is inferred from an exception.

Let the context manager close the wrapper. Explicit `close()` commits
immediately, even inside a context. A later exception cannot undo it.
If you catch an error inside the block, set `fp.safer_failed = True`
before exit to discard the output. Enter each wrapper only once.

Give each wrapper a single owner. Finish all writes before closing it.
Do not share it between threads or call back into it during delivery.
A second close does not wait for the first one to finish.

`safer` does not lock files or coordinate concurrent writers. Every file
writer replaces the target when it closes successfully, so concurrent writers
have last-successful-close-wins semantics. Append and update modes copy a
snapshot of the target and can overwrite another writer's changes. `x` mode
cannot be used with `temp_file=True`, because exclusive creation cannot be
preserved across delayed replacement.

`os.replace()` provides atomic visibility where the platform supports it, but
`safer` does not fsync the replacement file or its directory. A successful
close is therefore not a power-loss durability guarantee.

Every transactional file write replaces the target's directory entry, including
memory buffering. Other hard links keep the old contents, and a read-only file
can be replaced when the platform and directory permissions permit it. Open
handles can prevent replacement on Windows. Symlinks are resolved to their
targets before writing; `x` rejects an already existing symlink.

Existing target mode bits are copied at publication. Ownership, ACLs, timestamps,
and extended attributes are not guaranteed to survive. On POSIX, both
generated and explicit scratch files start with private permissions
(0600 filtered by your umask). New targets inherit these permissions.

Use trusted directories. Scratch identity checks cannot prevent changes
between a check and a rename or removal.
Prefer generated sibling scratch files; an explicit path on another filesystem
can fail at replacement with a cross-device error.

It also has a useful `dry_run` setting to let you test your code without
actually overwriting the target file.

A dry-run prevents target publication, not all filesystem activity:
`make_parents=True` creates directories and disk buffering writes scratch files.
Modes, codecs, and IO options are checked before allocation. A preview does not
prove target permissions or replacement success. Memory previews show
logical input before encoding. Disk previews of named files show the
decoded staged contents, including newline conversion and lossy encoding.
Strict encoding errors can still abort a disk preview.

A callable dry-run receives the final complete buffered value. Disk buffering
keeps writes on disk until that value is read for the callback; receiving the
whole value still requires memory proportional to the final output.

* `safer.writer()` wraps an existing writer, socket or stream and defers its
  write until successful context exit

* `safer.open()` is an open-like API for named files that delays replacement
  until successful context exit

* `safer.closer()` returns a stream like from `safer.writer()` that also
  closes the underlying stream or callable when it closes.

* `safer.dump()` supports serializers that write text, including JSON, YAML
  and TOML (not binary protocols such as pickle), and also allows you to
  write to file streams or any other callable.

* `safer.printer()` is `safer.open()` except that it yields a
  a function that prints to the stream.

By default, `safer` buffers the written data in memory in a `io.StringIO`
or `io.BytesIO`.

Text files use the platform default encoding unless you pass `encoding`, just
like built-in `open()`. Specify an encoding such as `utf-8` when output must
be portable across hosts with different locales.

For very large files, `safer.open()` has a `temp_file` argument which
writes the data to a temporary file on disk, which is moved over using
`os.replace` if the operation completes successfully. Windows is supported,
although replacement can fail while another process holds the target open.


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

### Example: `safer.open()` and json

`safer.open()` accepts named paths, not file descriptors. When used as a
context, it leaves the original file unchanged on failure.

It's easy to write broken JSON if something within it doesn't serialize.

    with open(filename, 'w') as fp:
        json.dump(data, fp)
        # If an exception is raised, the file is empty or partly written

`safer` prevents this:

    with safer.open(filename, 'w') as fp:
        json.dump(data, fp)
        # If an exception is raised, the file is unchanged.

`safer.open(filename)` reads. Use `safer.open(filename, 'w')` to replace a
file. Wrapping an existing stream cannot undo truncation from native open.
Disk buffering replays chunks to existing streams. Only named targets use
replacement or an exclusive hard link.

If `fp` is used as a context manager and an exception is raised, then the
property `fp.safer_failed` on the stream is automatically set to `True`.

And when `fp.close()` is called, the cached data is stored in `filename` -
*unless* `fp.safer_failed` is true.

Use a context manager or explicitly close each wrapper. Abandoned wrappers
abort on garbage collection; they never publish buffered output implicitly.
Cleanup timing is not guaranteed, and forced process termination may leave
scratch files behind.

### Example: `safer.printer()`

`safer.printer()` is similar to `safer.open()` except it yields a function
that prints to the open file - it's very convenient for printing text.

Like `safer.open()`, if an exception is raised within its context manager,
the original file is left unchanged.

Before.

    with open(file, 'w') as fp:
        for item in items:
            print(item, file=fp)
        # Prints lines until the first exception

With `safer`

    with safer.printer(file) as print:
        for item in items:
            print(item)
        # The file is replaced only after every line is printed


### [API Documentation](https://rec.github.io/safer#safer--api-documentation)

### Development and documentation

Use `uv sync --all-groups --locked` for the development environment. Run tests
with `uv run coverage run -m pytest` followed by `uv run coverage report`.
The release-only workflow checks Python 3.10 through 3.14 on Linux, macOS, and
Windows, including an installed wheel built from the source distribution.

Before creating a release tag:

* Verify each workflow `uses:` reference against the action's documented usage
  or published releases. Prefer a verified commit SHA for a reproducible action
  revision.
* Keep settings that affect dependency resolution in `pyproject.toml`, with a
  matching `uv.lock`, so local environments and CI use the same policy. Validate
  configuration values with the uv version used by the workflow.
* Run the commands in [the release workflow](.github/workflows/release-tests.yml)
  in a fresh environment, starting with `uv sync --all-groups --locked`. A passing
  test suite alone does not verify locked installation. Check the supported
  Python versions and the installed wheel as CI does, and use the workflow's
  tool versions when they differ from the local environment.
* Confirm that the tagged commit contains the intended workflow, configuration,
  and lockfile. Rerunning a failed tag uses that tag's original workflow; fixes
  committed later require a new release tag.

The README is the maintained source of shared examples and guarantees. Public
function docstrings supply the API reference; there is no generated help
snapshot to update. From the checkout, build the site without changing project
dependencies:

```sh
uv tool run --from mkdocs --with mkdocs-material --with 'mkdocstrings[python]' mkdocs build
```

This installs the optional documentation tools in an isolated tool environment.
The recipe follows the [mkdocstrings setup](https://mkdocstrings.github.io/).

The implementation stays in one modest-sized module. Closers separate scratch
ownership from destination delivery; the disk-stream closer explicitly combines
those responsibilities. This does not require a wholesale module split.
Memory buffers have no automatic size cap or spill-to-disk policy: choose disk
buffering for large output. Captured memory payloads are released after close,
including failed delivery; caller-held callback values remain caller-owned.

### Boundary with reccy

safer owns stream-oriented transactional writing: buffered IO, append/update,
callbacks, sockets, and dry-runs. reccy's `runtime.files.atomic_output` owns
path-oriented publication for external encoders, and its settings helpers
build on that path API. It can optionally fsync file contents; safer does not.
Neither API guarantees directory-fsync durability or coordinated writers.

The shared use of sibling scratch files and replacement does not make these
APIs interchangeable. Keep them independent: safer must not depend on reccy,
and reccy's path API should not be replaced with a stream wrapper. A shared
publication primitive would require an explicit design decision about paths,
permissions, synchronization, and ownership, not just deduplication.
