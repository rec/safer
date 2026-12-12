# safer review, 12 December 2026

Static review of main at `8f36fa3` (6.1.0). Bare line numbers refer to
`safer/__init__.py`. The checks below are proposed regressions. No application,
tests or hosted workflows were run. P1 covers potential data loss or indefinite
blocking, P2 observable contract and resource problems, P3 maintenance.

## Publication and failure handling

### 1. P1. Changing the working directory can publish or delete an unrelated file

Lines 360–363, 735–749, 801–823, 945–958. The target becomes absolute, but an
explicit scratch path stays relative. Open with `temp_file='scratch'` in A,
then switch to B before close. On success B/scratch can replace the target,
be replayed to a socket, or be passed to a preview. On abort B/scratch can be
unlinked. A/scratch is left behind. A callback can change directories between
replay and removal too. Resolve the scratch parent once before reservation,
retain the exclusive check on the final component, and use that stable path
through cleanup. Test with distinct sentinel files in B on success and abort.

### 2. P1. A failed inner constructor can commit the outer transaction

Lines 172–179, 219–249. Write a header to an outer safer file, then call
`safer.closer(outer, temp_file=occupied_path)`. Exclusive creation fails.
The exception handler calls outer.close() directly while its failure flag is
false. The header replaces the original before the outer context sees the
exception. Use the same abort-aware ownership logic for construction and
delivery. Test an occupied scratch path with both outer backends and verify
the old bytes survive even when the error escapes both scopes.

### 3. P1. Memory publication resolves the destination twice

Lines 358–360, 380–395, 801–809. Start an exclusive write to a missing name.
Before close, another actor creates a symlink there to a missing second name.
The inner open changes x to w and resolves the symlink again. The hard link
can now create the second name despite the requested name being occupied.
In w mode a newly introduced symlink can redirect replacement to an existing
file. Stage against the originally selected directory entry, carrying the
exclusive flag into publication directly. Test symlink insertion between
open and close, alongside a regular competing creator.

### 4. P1. Normalization can turn invalid filenames into valid overwrite targets

Lines 348–367. A string ending in `file/` or `file/.` can resolve to the
regular file itself. A misspelled path such as `missing/../report` can lose
the missing component. Native path traversal would fail. Check the original
path constraints before normalization. Test that existing content survives
invalid trailing components in both backends, including exclusive creation.

### 5. P1. Replacement can destroy a special file

Lines 337–360, 447–450, 801–809. Writing w to an existing FIFO or Unix
socket pathname in a writable directory can replace it with a regular file.
Copying an update source such as an unbounded character device can consume
disk indefinitely. Restrict transactional targets to regular files or absent
names. Check after following supported symlinks, before copying or replacing.
Use a local FIFO and mocked stat results, never a real device for this test.

### 6. P1. Update can silently start from an empty snapshot

Lines 429–450. For r+ the first existence check can pass and the second
fail after concurrent removal. The reserved scratch already exists, so r+
opens it successfully and can recreate the target from partial edits. For
append an existence check that reports false on a filesystem error can
also skip the old contents. Attempt the snapshot directly. Require success
for r+ and allow only an absent source for append. Test disappearance and
stat/read errors separately from a missing scratch directory.

### 7. P1. An unrelated handled exception can discard a successful nested write

Lines 835–855. Inside a caller's except block, sys.exc_info() still describes
the handled exception after super().close() returns normally. The closer
marks success as failure, tells a callable close(True), aborts an owned
outer transaction, and can suppress an actual destination close error.
Record whether this invocation raised. Test successful fallback output in
an except block and a destination that fails only on close.

### 8. P1. Short writes to scratch can publish a truncated file

Lines 380–395, 426–427, 751–775, 942. Binary buffering 0 or 1 exposes
FileIO directly. The memory publication path ignores the count returned by
its single write. A positive short write can therefore be committed as
complete. Disk stream staging also passes -1 straight to the layer builder,
which only buffers sizes above 1. Ensure internal whole-value writes account
for every byte and stall safely on zero progress. Inject a short raw write
followed by disk exhaustion and check that the target remains intact.

### 9. P1. Explicit close commits before the surrounding context has succeeded

Lines 664–680, 714–729. Calling close inside a with block, or exiting a
second with on the same wrapper, publishes immediately. A later exception
sets the flag too late. Serializers that close their argument can trigger
this too. Decide whether to defer publication or reject nested entry.
At minimum explain the commit point and test early close followed by failure.
Likewise a caught body error requires explicitly setting safer_failed.

### 10. P1. A successful delivery can be reported as a failed transaction

Lines 676–680, 805–807, 945–958. After os.link succeeds, removing the second
name can fail even though the new target exists. After replay, scratch
removal can fail after every byte was accepted. Both enter ordinary failure
cleanup, potentially retrying removal. A caller retrying can duplicate data.
Distinguish cleanup after commit from failure before commit. Inject removal
failure after linking and after the last callback and check observable state.

### 11. P2. Reservation and use are separated by a pathname race

Lines 735–767, 803–809, 947–958. Closing the exclusive descriptor and
reopening by name lets a renamed or replaced scratch entry redirect a
write, replay or unlink. Even in a trusted directory another cleanup job
can remove a live scratch file. Keep the reservation handle through staging
where possible, and verify identity before acting on a reopened path.
Account for Windows handle restrictions. README lines 87–90 already state
the trust assumption. A descriptor alone cannot protect the final rename.

### 12. P2. Snapshot metadata changes staging permissions

Lines 447–450, 739, 803–804. copy2 copies mode bits before reopening for
writing. An ordinary user can replace a read-only target in w but fail to
append in the same directory. Broad source permissions can also expose a
generated scratch file during editing. Explicit scratch files start with
ordinary creation permissions even for private targets. Separate staging
permissions from publication metadata. Test an unprivileged append and
inspect permissions while the wrapper is open, including retained failures.

### 13. P2. Sharing a wrapper can lose writes or give a premature success signal

Lines 664–680, 835–855, 891–907. The memory snapshot precedes the closed
flag. A write accepted between capture and native close is absent from
delivery. A second close can return while the first is blocked or about
to fail. Distinct wrappers already have documented last-replacement-wins
semantics. Specify single-owner use for each wrapper separately. If shared
use is intended, test with a gated destination and bounded waits, including
reentrant callback close. Avoid holding a lock across user code.

## Lifecycle, resources and delivery

### 14. P2. Cleanup can hide the original error or interrupt

Lines 246–249, 445–451, 673–686, 745–749, 852–855. Abort calls _failure
without the protection used on delivery failure. PermissionError while
unlinking can replace a body KeyboardInterrupt. Constructor cleanup and
printing diagnostics to a closed stderr can also mask the primary error.
Preserve the primary exception, make secondary diagnostics best effort and
test body failure plus cleanup failure with stderr unavailable.

### 15. P2. Acquisition has gaps before cleanup is registered

Lines 431–446, 694–707, 735–743, 932–943. A reservation exists before
os.close and before the caller registers cleanup. An interrupt or allocation
failure in this interval can strand a path or descriptor. If initialization
of a wrapper fails, the guard marks the closer closed even when native
initialization partially succeeded. Tie acquisition and rollback together.
Inject failures immediately after reservation and during layer construction,
checking descriptor ownership as well as directory contents.

### 16. P2. Failed native close can leave a permanently open wrapper

Lines 664–672, 720–726, 891–907. Hold a view from getbuffer() on a binary
memory wrapper. BytesIO.close can raise BufferError. The closer is already
marked closed, so after releasing the view a second close does nothing even
though fp.closed is false. Separate terminal publication state from native
resource release. Retrying release must never retry delivery.

### 17. P2. Closed wrappers retain destinations and defer abandoned cleanup

Lines 174–179, 699–701, 829–855. The wrapper and closer reference each
other. Bound write methods and close callbacks retain the destination and
its object graph even when the captured value is cleared. A retained closed
wrapper can keep a large sink alive. An abandoned open one can retain a
descriptor until cyclic collection. Drop delivery references after final
use. Check with weak references while retaining the closed wrapper, and
exercise abandoned disk and socket wrappers under collection.

### 18. P2. A false-valued preview callback can close the real destination

Lines 164–183. Ownership is disabled by truth testing before callability
is checked. A callable whose bool is false still receives the preview,
but closer also closes the real destination. A safer parent could then
publish pending data. Normalize preview state once before selecting ownership.
Extend the false-valued callback test in test/test_files.py to owned streams.

### 19. P2. Close protocols are inconsistent

Lines 172–179, 246–249, 844–855. Write objects get close(), bare callables
get close(failed), construction failure calls close() even for those
callables, and a write-only object without close can fail after delivery.
Memory file previews even install the dry-run callback as an owned sink
(409), unlike disk previews. Define ownership before accepting data,
document both signatures and exercise a callback with a close hook on
success, abort, preview and setup failure.

### 20. P2. Recovery data is removed before an owned destination flushes

Lines 835–855, 945–958 and README 55–61. A buffered destination can accept
the entire replay then fail during close. Even with delete_failures=False,
the scratch file is already gone. Conversely, an incomplete staging failure
may leave only a prefix. Defer successful removal until owned closure
finishes. Describe when retained data is complete and test a flush-only error.

### 21. P2. A single short write can make replay effectively stall

Lines 857–877. If a socket accepts one byte initially, window becomes one.
Every subsequent request is at most one byte even after the socket recovers.
Large memory buffers can require millions of calls. Keep bounded slices
but allow growth after successful full requests. Test one short result
followed by full acceptance and bound the call count. No internal lock
cycle was found. Blocking callbacks, socket sends and filesystem calls
still need caller-controlled deadlines where available.

### 22. P2. Socket replay assumes a byte stream

Lines 191–216, 239–242, 945–958. A connected datagram socket also has
send and recv. Multiple buffered sends become one datagram in memory or
arbitrary chunk boundaries on disk. Empty output sends an empty datagram
in memory and none on disk. State the stream-socket requirement and reject
known incompatible sockets before buffering. Test recorded message
boundaries with a local fake. Clarify that send flags and sendall are absent.

### 23. P2. Stream detection can reject valid writers or accept unusable ones

Lines 164–216, 598–613. Mode is treated as iterable even when a custom
writer exposes a numeric mode. A false-valued callable write attribute
can be skipped, while a truthy non-callable survives until delivery.
Membership in the standard-stream tuple also invokes custom equality.
Use identity for protected streams, inspect string modes only, require
callable operations and check writable() where the IO contract supplies it.
Test closed and read-only in-memory destinations before generating output.

## Buffering, previews and serialization

### 24. P2. Append has two different editing models

Lines 380–411, 447–450. Memory append starts with an empty seekable
buffer and snapshots the original only at close. Disk append snapshots
at open and uses native append. Starting with A, write B, seek to zero,
write C. Memory publishes AC and disk publishes ABC. A preview of a simple
append returns only the new suffix in memory and the full file on disk.
Define the preview and seek contract, including tell and truncate. Test
both backends with pre-existing content and a second writer in between.

### 25. P2. Preview callbacks have incompatible invocation contracts

Lines 182–186, 404–409, 811–823, 857–877, 945–958. README 101–103
promises one complete value. Disk writer callbacks receive one call per
chunk and none for empty output. A memory preview returning a count can
be called repeatedly, whereas the disk file path ignores that return.
Separate observation from partial-write delivery. Check empty output,
two chunks and a callback returning zero across open and writer.

### 26. P2. Disk preview can change the text or the edit itself

Lines 442–450, 811–820. A callback preview overrides newline and rereads
encoded scratch bytes. With ASCII and errors='replace', é becomes ? on
disk and survives in memory. With strict errors the disk write can fail.
Changing newline also changes update reads and byte positions. Decide
whether preview represents logical input or the resulting file, then test
lossy codecs and CRLF update operations. Correct README 95–103 accordingly.

### 27. P2. Memory and disk offer different file capabilities

Lines 400–411, 751–775, 883–889. A w memory stream allows reads and
arbitrary character seeks. A disk text writer rejects reads and uses
encoded positions. Seeking to offset one in a multibyte character can
produce invalid UTF-8. Memory truncate beyond EOF does not extend like
a regular file. Disk wrappers may expose a scratch name, buffer or raw
descriptor. Define the portable subset, including whether detach and
direct access to lower layers are supported. Add paired editing tests.

### 28. P2. Mode and option validation still has holes

Lines 331–367, 400–430, 535–578. x+ always fails because + requires
disk and x rejects it. A negative buffer size other than -1 skips
buffering, as does binary line buffering. Empty scratch strings select
memory silently. A missing r or r+ with make_parents can create a
directory before failing. Publish the supported mode table in the API
reference and validate unsupported combinations before filesystem changes.

### 29. P2. Default encoding can change during one operation

Lines 380–395, 573–578, 796–798, 812–819. Preflight discards the resolved
encoding. Memory publication chooses it again at close, and disk preview
can decode under a different locale from the one used to write. Capture
the effective text encoding once. Check a controlled change of default
between construction and finalization without changing the host locale.

### 30. P2. Filename inference can select an unintended serializer

Lines 507–525, 616–635. Despite the JSON default in the docstring, a
filename ending in .txt attempts to import txt. A suffix such as .pickle
selects an incompatible binary serializer. A file-like object's name
can do the same, and a false-valued explicit callable loses to inference.
Define a finite mapping for inferred formats, reserve arbitrary module
lookup for explicit requests and decide the compatibility policy for
unknown suffixes. Test uppercase extensions and explicit overrides.

### 31. P2. Binary dump has less information than writer

Lines 513–532, 581–613. dump accepts custom byte destinations in the stub
but offers no is_binary override. A mode-less byte sink receives strings.
Passing is_binary through kwargs sends it to the serializer. The adapter
only offers write and finish, so serializers expecting flush or encoding
also differ by sink. Specify the minimum serializer interface and supported
binary detection. Exercise a strict custom byte sink and an existing text
stream with the same serializer.

### 32. P2. printer permits output to escape the transaction

Lines 638–657. functools.partial permits overriding file at call time.
The supplied printer can write immediately to another stream and still
commit an empty replacement to the requested filename. Reject file overrides
or explicitly restrict the callable signature. Test with an existing target
and a second in-memory sink. Use a name like emit in examples to avoid
shadowing the built-in print beyond the with block.

## Public types, structure and testing

### 33. P2. Overloads misdescribe disabled and binary operations

`safer/__init__.pyi`, writer and closer overloads. Disabled writer(None)
can infer None instead of stdout. Disabled paths return a context of a
union that loses normal file methods. closer lacks disabled overloads.
Positional writer(path, True) and a runtime bool for enabled are poorly
covered. A byte callback passed to closer can infer bytes without a
runtime binary hint. Add caller checks for these cases, including actual
write argument types, and keep native returns distinct from SafeIO.

### 34. P2. The static examples endorse operations that fail at runtime

`test/typing_examples.py:10–22` reads immediately after writing 'text'
without rewinding and asserts its length equals the count. The cursor is
at EOF. Its write-only reads would also fail with disk buffering. The
stub's _IO omits iteration and mode, and Destination.write returning
object permits results rejected by replay. Make the examples realistic,
cover normal read iteration and check invalid callbacks. Verify the wheel
contains both py.typed and the stub, as caller checks currently use source.

### 35. P3. Validation and stream construction have duplicate paths

Lines 331–345, 369–430, 535–578, 751–775. The second +, binary option
and x checks are unreachable after preflight. simple_open has one caller,
the transactional opener is always None, and memory publication recursively
enters public open then mutates a cast closer. Consolidate validation once
and share internal staging with the chosen path and publication mode.
Retain the public open name for familiarity and qualify native opens.

### 36. P3. Lifecycle ownership is hard to follow in one file

The 961-line implementation mixes five APIs, serializer discovery, dynamic
IO subclasses and cleanup. _FileStreamCloser manually initializes two
bases and delegates _failure to _FileCloser even though method lookup
already reaches it. _FileRenameCloser also links and previews. Names
like simple_write and is_copy conceal a second transaction and snapshot
timing. Keep publication, scratch ownership and replay visibly separate
when fixing those paths. Serialization is the clearest extraction candidate.
No reason to inline the package markers, shared test helpers or site CSS.

### 37. P3. Reuse depends on what the caller needs to own

`../reccy/reccy/runtime/files.py:11–30` already supplies a temporary
pathname, replacement and optional file sync. Its settings helper and
`../enge/enge/render.py` use this path contract. In contrast,
`../gitz/gitz_doc/movies/cast.py:41–47` writes to a stream and
`../multi/multi/commands/update.py:194` uses safer.open. Reuse the
publication test cases where applicable. A direct substitution would
change parent creation, metadata, recovery and dependency requirements.
No shared helper found for the full stream contract.

### 38. P3. Several tests give misleading coverage signals

* `test/test_files.py:270` fails at codec preflight before construction.
  Keep the actual exhaustion test at line 37. Lines 372–400 repeat a
  and assert identical contents twice. Lines 439–486 and 522–541 could
  use descriptive parameter IDs instead of numbered methods.
* `test/test_writer.py:183` forces disk for both generated variants.
  Lines 489–514 mix failure cleanup with an unrelated successful close.
  Rename test_wrapper_bug for its observable guarantee.
* `test/test_open.py:169` checks final contents only, so it cannot detect
  broken line buffering. Line 275 assumes a narrow set of umasks. Compare
  with a native control file in the same directory. Probe actual symlink
  capability instead of assuming Windows requires administrator privileges.
* `test/test_dump.py:112–125` leaves a native file to implicit cleanup.
  The import failure fake at line 41 raises the same exception on every
  call, so even an erroneous fallback can pass. Fail on the second call.
  `test/test_printer.py:9–10` defines two unused partials.

### 39. P2. Release checks lag the advertised platforms

`pyproject.toml` advertises 3.15 while the workflow stops at 3.14.
The v6.1.0 tag precedes the test package naming fix in fd976d0.
Validate the next release with the corrected workflow, including 3.15
or narrow the claim. Keep the deliberate release-only trigger. The initial
sync installs the project before the wheel replaces it. Skip installing
the project during tool setup if checking an isolated wheel installation.
Check whether readme-renderer and tool.doks still have any external users.

## Documentation for users

### 40. P1. The socket example can corrupt a protocol after partial delivery

README 142–159. Both except lines have an extra space. The second handler
catches failures from context exit too and writes an error on the same
connection after a possible prefix. Keep generation failure separate from
delivery failure. Show how to abort before sending an alternative response
and require protocol-specific recovery once delivery has begun.

### 41. P2. Examples blur path replacement and stream delivery

README 3, 63–78, 124–131, 163–189 and lines 64–66, 102–107, 296–320.
The default open(filename) reads. Use an explicit write mode. Wrapping
an already opened w stream cannot undo truncation. Disk writer replays
chunks to existing streams. Only named writes publish by replacement
or exclusive link. w+ starts empty. Memory append snapshots at close.
Mention hard-link support for x and the disk space needed even for
memory publication. Distinguish dump's UTF-8 default from open's locale.

### 42. P3. The README buries the decisions a user must make

Keep installation, a runnable success and abort example, when to choose a
path versus an existing stream, memory costs, recovery and concurrency
limits. Put the memory warning at lines 257–259 next to the buffering
choice. Remove repeated descriptions of replacement and the five-function
catalogue already covered by docs/index.md. Move release checks, site build
instructions, AI history, implementation structure and reccy policy out
of the usage guide. Fix the repeated article at lines 118–119 and verify
the API anchor at 216 against the generated site. CHANGELIST still labels
changes present in v6.1.0 as Unreleased and jumps back to 4.4.1.

## Review boundaries

No project-owned native code, pointer arithmetic, unchecked array indexing
or background worker was found. The main memory risks are retained objects,
whole-value capture and unbounded output. No automatic spill, crash durability,
cross-process locking or network retry guarantee is assumed. The platform
and failure scenarios above need targeted verification before claiming fixes.

## Additional work beyond the prompt

None.
