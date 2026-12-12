"""Buffered publication for named files, streams, sockets, and text serializers.

See the project README for examples, concurrency, ownership, recovery, and
filesystem limitations: https://github.com/rec/safer#readme
"""

from __future__ import annotations

import builtins
import codecs
import contextlib
import errno
import functools
import importlib
import io
import os
import shutil
import socket
import stat
import sys
import tempfile
import typing as t
from pathlib import Path

__all__ = 'writer', 'open', 'closer', 'dump', 'printer'

Write = t.Callable[[str | bytes], object]
DryRun = bool | t.Callable[[str | bytes], object]


class _SafeStream(t.Protocol):
    safer_failed: bool
    safer_closer: _Closer | None
    mode: str

    def close(self) -> None: ...


class _SocketStream(t.Protocol):
    send: Write


class _Closable(t.Protocol):
    def close(self) -> object: ...


class _DumperModule(t.Protocol):
    safe_dump: t.Callable[..., object]
    dump: t.Callable[..., object]


def writer(
    stream: t.TextIO | t.BinaryIO | Write | os.PathLike[str] | str | None = None,
    is_binary: bool | None = None,
    close_on_exit: bool = False,
    temp_file: bool | str | Path = False,
    chunk_size: int = 0x100000,
    delete_failures: bool = True,
    dry_run: DryRun = False,
    enabled: bool = True,
) -> t.TextIO | t.BinaryIO | Write:
    """
    Write safely to file streams, sockets and callables.

    `safer.writer` yields an in-memory stream that you can write
    to, but which is only written to the original stream if the
    context finishes without raising an exception.

    Because the actual writing happens at the end, it's possible to block
    indefinitely when the context exits if the underlying socket, stream or
    callable does!
    Configure socket timeouts or callback cancellation before wrapping a
    destination. safer does not reconnect or retry failed delivery.
    A finalization error may follow delivery of a prefix. The closed wrapper
    cannot resume; retrying all output can duplicate that prefix. With disk
    buffering, delete_failures=False retains scratch output for recovery.
    Replay or owned close failures leave the complete staged value.
    Staging failures can leave only a prefix. Check stderr for the path.

    Raw IO and socket destinations must report accepted bytes; a raw IO
    result of None means no progress. For callbacks and custom writers, None
    means the whole supplied value was accepted. Integer results must be
    between one and the supplied value's length for nonempty writes.

    Only stream sockets are supported. send(data) buffers bytes like
    write(data). Flags and sendall are unavailable. The returned count
    measures bytes buffered.

    Args:
      stream: A file stream, a socket, or a callable that will receive data.

          If stream is `None`, output is written to `sys.stdout`

          If stream is a string or `Path`, the file with that name is
          opened for writing.

      is_binary: Is `stream` a binary stream?

          If `is_binary` is ``None``, deduce whether it's a binary file from
          the stream, or assume it's text otherwise.

      close_on_exit: Owned streams and sockets must provide close().
        Bare callbacks may provide close(failed), called with True on
        abort or setup failure. Previews never take ownership.

      temp_file: If `temp_file` is truthy, write to a disk file and use
          os.replace() at the end, otherwise cache the writes in memory.

          If `temp_file` is a string, use it as the name of the temporary
          file, otherwise select one in the same directory as the target
          file, or in the system tempfile for streams that aren't files.

      chunk_size: Transfer size from the temporary file to the destination,
          measured in bytes for binary streams and characters for text streams.

      delete_failures: If false, any temporary files created are not deleted
        if there is an exception.

      dry_run: If `dry_run` is truthy, the stream or file is left unchanged.

        If `dry_run` is also callable, the results of the stream are passed to
        `dry_run()` rather than being written to the stream.

      enabled: If false, return the original destination unchanged (None means
        stdout), or use native open for paths. Safer-only options are ignored.
        A callable or socket remains a callable or socket, not an IO context.
    """
    if not enabled:
        if isinstance(stream, (str, os.PathLike)):
            return t.cast(
                t.TextIO | t.BinaryIO,
                builtins.open(
                    t.cast(str | os.PathLike[str], stream), 'wb' if is_binary else 'w'
                ),
            )
        return t.cast(
            t.TextIO | t.BinaryIO | Write, sys.stdout if stream is None else stream
        )

    _validate_scratch(temp_file)

    if type(chunk_size) is not int:
        raise TypeError('chunk_size must be a positive integer')
    if chunk_size <= 0:
        raise ValueError('chunk_size must be a positive integer')

    if isinstance(stream, (str, os.PathLike)):
        if chunk_size != 0x100000:
            raise ValueError('chunk_size only applies to streams')
        return t.cast(
            t.TextIO | t.BinaryIO,
            open(
                t.cast(str | os.PathLike[str], stream),
                'wb' if is_binary else 'w',
                delete_failures=delete_failures,
                temp_file=temp_file,
                dry_run=dry_run,
                enabled=enabled,
            ),
        )

    if stream is None:
        stream = sys.stdout
    write: Write | None
    close_callback: t.Callable[[bool], object] | None = None

    if close_on_exit and (stream is sys.stdout or stream is sys.stderr):
        raise ValueError('You cannot close stdout or stderr')

    if callable(dry_run) or dry_run:
        close_on_exit = False

    if close_on_exit and (hasattr(stream, 'write') or hasattr(stream, 'send')):
        if not callable(getattr(stream, 'close', None)):
            raise TypeError('An owned stream must provide close()')

        def close_stream(failed: bool) -> object:
            if failed and hasattr(stream, 'safer_failed'):
                t.cast(_SafeStream, stream).safer_failed = True
            return t.cast(_Closable, stream).close()

        close_callback = close_stream
    elif close_on_exit and callable(stream):
        close_callback = getattr(stream, 'close', None)
        if close_callback is not None and not callable(close_callback):
            raise TypeError('A callback close hook must be callable')

    try:
        is_binary = _stream_is_binary(stream, is_binary)
        preview = dry_run if callable(dry_run) else None
        if preview is not None:
            write, dry_run = len, True

        elif dry_run:
            write = len

        else:
            write = getattr(stream, 'write', None)

        send = getattr(stream, 'send', None)
        mode = getattr(stream, 'mode', None)

        if write is not None:
            if not callable(write):
                raise TypeError('Expected a callable write method')
            if isinstance(mode, str) and mode and not set('w+ax').intersection(mode):
                raise ValueError(f'Stream mode "{mode}" is not a write mode')
            if isinstance(stream, io.IOBase) and not stream.writable():
                raise ValueError('Stream is not writable')

        elif callable(send) and callable(getattr(stream, 'recv', None)):
            if getattr(stream, 'type', socket.SOCK_STREAM) != socket.SOCK_STREAM:
                raise ValueError('Expected a stream socket')
            write = t.cast(Write, send)

        elif callable(stream):
            write = t.cast(Write, stream)

        else:
            raise ValueError('Stream is not a file, a socket, or callable')

        assert write is not None
        allow_none = bool(dry_run) or (
            send is not write and not isinstance(stream, io.RawIOBase)
        )
        closer: _StreamCloser

        if temp_file:
            closer = _FileStreamCloser(
                write,
                close_on_exit,
                is_binary,
                temp_file,
                chunk_size,
                delete_failures,
                close_callback,
                allow_none=allow_none,
            )
        else:
            closer = _MemoryStreamCloser(
                write,
                close_on_exit,
                is_binary,
                close_callback,
                allow_none=allow_none,
            )

        closer.preview = preview
        if callable(send) and callable(getattr(stream, 'recv', None)):
            t.cast(_SocketStream, closer.fp).send = t.cast(
                Write, t.cast(t.IO, closer.fp).write
            )

        return t.cast(t.TextIO | t.BinaryIO, closer.fp)

    except BaseException:
        try:
            if close_callback is not None:
                close_callback(True)
        except BaseException as error:
            _diagnose('safer cleanup failed:', error)
        raise


def open(
    name: str | os.PathLike[str],
    mode: str = 'r',
    buffering: int = -1,
    encoding: str | None = None,
    errors: str | None = None,
    newline: str | None = None,
    closefd: bool = True,
    opener: t.Callable | None = None,
    make_parents: bool = False,
    delete_failures: bool = True,
    temp_file: bool | str | Path = False,
    dry_run: DryRun = False,
    enabled: bool = True,
) -> t.IO:
    """
    Args:
      make_parents: If true, create the parent directory of the file if needed

      delete_failures: If false, any temporary files created are not deleted
        if there is an exception.

      temp_file: If `temp_file` is truthy, write to a disk file and use
         os.replace() at the end, otherwise cache the writes in memory.

         If `temp_file` is a string, use it as the name of the temporary
         file, otherwise select one in the same directory as the target
         file, or in the system tempfile for streams that aren't files.

      dry_run: True or a callable prevents publication to the target file.
         A callable receives the final buffered contents. make_parents still
         creates directories, and disk buffering still writes scratch data.
         IO options are validated, but a preview does not check target write
         permissions or replacement success. Memory previews show logical
         input. Disk previews decode the staged bytes without translating
         newlines, so encoding and error handling apply.

      enabled:
         If `enabled` is falsey, safer is entirely bypassed, and
         native `open()` is used with the original name and IO arguments.
         Safer-only options, including make_parents, are ignored.

    The remaining arguments follow built-in `open()`, except custom openers
    are supported only for reads and enabled=False. Transactional writes
    cannot allow an opener to redirect the scratch path.

    `safer.open()` replaces the target when close() is called successfully. It
    does not coordinate concurrent writers: the last successful close wins.
    Append and update modes copy the target before writing, so they can
    overwrite concurrent changes.

    It works as follows:

    If a stream `fp` return from `safer.open()` is used as a context
    manager and an exception is raised, the property `fp.safer_failed` is
    set to `True`.

    In the method `fp.close()`, if `fp.safer_failed` is *not* set, then the
    cached results replace the original file, successfully completing the
    write.

    If `fp.safer_failed` is true, then if `delete_failures` is true, the
    temporary file is deleted.

    In memory, append edits only the suffix. seek, tell, truncate and
    preview refer to that suffix. The original is copied at close.
    On disk, append snapshots the whole file at open. Positions, truncate
    and preview refer to the full file and writes always go to its end.
    r+ starts from a snapshot at open. w+ starts empty.

    Note that if the `temp_file` argument is set, `safer` uses an extra
    temporary file which replaces the file only after the stream closes
    without failing. This uses as much disk space as the old and new files put
    together.
    """
    if not enabled:
        return builtins.open(
            name, mode, buffering, encoding, errors, newline, closefd, opener
        )

    _validate_scratch(temp_file)

    encoding = _validate_open_options(
        mode, buffering, encoding, errors, newline, opener
    )
    if 'x' in mode and '+' in mode:
        raise ValueError('x+ is unsupported for transactional writes')
    if not temp_file and '+' in mode:
        raise ValueError('+ mode requires a temp_file argument')
    if temp_file and 'x' in mode:
        raise ValueError('x mode cannot safely use a temporary file')

    is_copy = ('r' in mode and '+' in mode) or 'a' in mode
    is_read = 'r' in mode and not is_copy
    is_binary = 'b' in mode
    if opener is not None and not is_read:
        raise ValueError('opener is only supported for reads or enabled=False')

    kwargs = dict(encoding=encoding, errors=errors, newline=newline, opener=opener)

    if not closefd:
        raise ValueError('Cannot use closefd=False with file name')

    try:
        name = os.fspath(name)
    except TypeError:
        raise TypeError(
            f'`name` must be path-like, not {type(name).__name__}'
        ) from None

    if not isinstance(name, str):
        raise TypeError(f'`name` must be text, not {type(name).__name__}')

    if not is_read:
        parent_name, leaf = os.path.split(name)
        if leaf in ('', '.', '..'):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), name)
        if '..' in Path(parent_name).parts:
            os.path.realpath(parent_name, strict=True)
    if 'x' in mode and not temp_file and os.path.lexists(name):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), name)
    name = os.path.realpath(name)
    if not is_read and 'x' not in mode:
        if not _regular_target(name) and 'r' in mode:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)
    if isinstance(temp_file, (str, Path)) and os.path.realpath(temp_file) == name:
        raise ValueError('temp_file must differ from the target path')
    parent = os.path.dirname(os.path.abspath(name))
    if not is_read and not os.path.exists(parent):
        if not make_parents:
            raise OSError('Directory does not exist')
        os.makedirs(parent, exist_ok=True)

    if is_read:
        return builtins.open(
            name, mode, buffering, encoding, errors, newline, closefd, opener
        )

    def stage() -> t.IO:
        closer = _FileRenameCloser(
            name,
            temp_file or True,
            delete_failures,
            parent,
            dry_run,
            is_binary,
            encoding,
            errors,
            exclusive='x' in mode,
        )
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(closer._cleanup_after_error)
            closer._reserve()
            if is_copy:
                try:
                    source = builtins.open(name, 'rb', opener=_open_snapshot)
                except FileNotFoundError:
                    if 'a' not in mode:
                        raise
                else:
                    with (
                        source,
                        builtins.open(closer.fd, 'wb', closefd=False) as output,
                    ):
                        shutil.copyfileobj(source, output)
                    os.lseek(closer.fd, 0, os.SEEK_SET)
            size = buffering
            if size < 0 or (is_binary and size == 1):
                size = io.DEFAULT_BUFFER_SIZE
            staged = closer._make_stream(size, mode, **kwargs)
            cleanup.pop_all()
            return staged

    if temp_file:
        return stage()

    def publish(value: str | bytes) -> None:
        with stage() as staged:
            if is_binary and buffering == 0:
                remaining = memoryview(t.cast(bytes, value))
                while remaining:
                    count = staged.write(remaining)
                    if not count:
                        raise BlockingIOError('No scratch write progress')
                    remaining = remaining[count:]
            else:
                staged.write(value)

    closer = _MemoryStreamCloser(
        len if callable(dry_run) or dry_run else publish,
        False,
        is_binary,
        allow_none=True,
    )
    if callable(dry_run):
        closer.preview = dry_run
    fp = closer.fp
    fp.mode = mode
    return t.cast(t.IO, fp)


def _open_snapshot(name: str, flags: int) -> int:
    flags |= getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(name, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, 'Expected a regular file', name)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _regular_target(name: str) -> bool:
    try:
        info = os.lstat(name)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise OSError(errno.EINVAL, 'Expected a regular file', name)
    return True


def closer(
    stream: t.IO, is_binary: bool | None = None, close_on_exit: bool = True, **kwds
) -> t.Callable | t.IO:
    """
    Like `safer.writer()` but with `close_on_exit=True` by default

    ARGUMENTS
      Same as for `safer.writer()`
    """
    return writer(
        t.cast(t.TextIO | t.BinaryIO | Write, stream),
        is_binary,
        close_on_exit,
        **kwds,
    )


def dump(
    obj: object,
    stream: t.Callable | None | t.IO | os.PathLike[str] | str = None,
    dump: object = None,
    encoding: str = 'utf-8',
    *,
    is_binary: bool | None = None,
    **kwargs: object,
) -> object:
    """
    Safely serialize `obj` with a text serializer to `fp` (a
    `.write()`-supporting file-like object, or a filename),
    using `json.dump` by default

    ARGUMENTS
      obj:
        The object to be serialized

      stream:
        A file stream, a socket, or a callable that will receive data.
        If stream is `None`, output is written to `sys.stdout`.
        If stream is a string or `Path`, the file with that name is opened for
        writing.

      dump:
        A function or module or the name of a function or module to dump data.
        If omitted, .yaml and .yml use YAML and .toml uses TOML
        (case insensitive). All other names use JSON. Install the
        corresponding serializer before using YAML or TOML.

      is_binary:
        Set True for a custom byte sink without a binary mode. Paths
        always use text mode. Serializers must need only write(str).

      kwargs:
        Additional arguments to `dump`.

      encoding:
        Output encoding for file paths and binary destinations (UTF-8 by
        default). Existing text streams retain their own encoding. This is a
        safer option, not a keyword forwarded to the serializer; bind a
        serializer-specific encoding with functools.partial if needed.
    """
    name = (
        os.fspath(stream)
        if isinstance(stream, (str, os.PathLike))
        else getattr(stream, 'name', '')
    )

    if isinstance(stream, (str, os.PathLike)) and is_binary:
        raise ValueError('dump paths use text mode')
    is_binary = _stream_is_binary(sys.stdout if stream is None else stream, is_binary)

    if dump is None:
        suffix = (
            Path(name).suffix.lower() if isinstance(name, (str, os.PathLike)) else ''
        )
        dump = {'.yaml': 'yaml', '.yml': 'yaml', '.toml': 'toml'}.get(suffix, 'json')
    dump = _get_dumper(dump)

    writer_stream = t.cast(
        t.TextIO | t.BinaryIO | Write | os.PathLike[str] | str | None, stream
    )
    destination = (
        open(t.cast(str | os.PathLike[str], stream), 'w', encoding=encoding)
        if isinstance(stream, (str, os.PathLike))
        else writer(writer_stream, is_binary=is_binary)
    )
    with t.cast(t.IO, destination) as fp:
        if is_binary:
            encoded = _EncodedWriter(fp, encoding)
            result = dump(obj, encoded, **kwargs)
            encoded.finish()
            return result
        return dump(obj, fp, **kwargs)


def _validate_scratch(temp_file: object) -> None:
    if not isinstance(temp_file, (bool, str, Path)):
        raise TypeError('temp_file must be a bool, string, or Path')
    if temp_file == '':
        raise ValueError('Empty scratch filename')


def _validate_open_options(
    mode: str,
    buffering: int,
    encoding: str | None,
    errors: str | None,
    newline: str | None,
    opener: t.Callable | None,
) -> str | None:
    if not isinstance(mode, str):
        raise TypeError('mode must be a string')
    if 'b' in mode and 't' in mode:
        raise ValueError("can't have text and binary mode at once")
    if (
        not mode
        or any(c not in 'rwaxbt+' for c in mode)
        or len(set(mode)) != len(mode)
        or sum(mode.count(c) for c in 'rwax') != 1
    ):
        raise ValueError(f'invalid mode: {mode!r}')
    if not isinstance(buffering, int):
        raise TypeError('buffering must be an integer')
    if opener is not None and not callable(opener):
        raise TypeError('opener must be callable')
    if 'b' in mode:
        for name, value in (
            ('encoding', encoding),
            ('errors', errors),
            ('newline', newline),
        ):
            if value is not None:
                raise ValueError(
                    f"binary mode doesn't take an {name} argument"
                    if name != 'newline'
                    else "binary mode doesn't take a newline argument"
                )
    else:
        if buffering == 0:
            raise ValueError("can't have unbuffered text I/O")
        with io.TextIOWrapper(
            io.BytesIO(), encoding=encoding, errors=errors, newline=newline
        ) as probe:
            encoding = probe.encoding
        if errors is not None:
            codecs.lookup_error(errors)
    return encoding


class _EncodedWriter:
    def __init__(self, stream: t.IO, encoding: str) -> None:
        self.stream = stream
        self.encoder = codecs.getincrementalencoder(encoding)()

    def write(self, value: str) -> int:
        if not isinstance(value, str):
            raise TypeError(
                'safer.dump supports text serializers only: write() requires str'
            )
        t.cast(t.BinaryIO, self.stream).write(self.encoder.encode(value))
        return len(value)

    def finish(self) -> None:
        self.stream.write(self.encoder.encode('', final=True))


def _stream_is_binary(stream: object, requested: bool | None = None) -> bool:
    socket = callable(getattr(stream, 'send', None)) and callable(
        getattr(stream, 'recv', None)
    )
    mode = getattr(stream, 'mode', None)
    if isinstance(mode, str):
        detected = 'b' in mode
    elif isinstance(stream, (io.BufferedIOBase, io.RawIOBase)) or socket:
        detected = True
    elif isinstance(stream, io.TextIOBase):
        detected = False
    else:
        return bool(requested)
    if requested is not None and requested != detected:
        if socket:
            raise ValueError('is_binary=False is inconsistent with a socket')
        raise ValueError('is_binary is inconsistent with the file stream')
    return detected


def _get_dumper(dump: object) -> t.Callable[..., object]:
    if isinstance(dump, str):
        module_name = 'json' if not dump else 'yaml' if dump == 'yml' else dump

        try:
            dump = importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            if '.' not in module_name or error.name != module_name:
                raise
            mod, name = module_name.rsplit('.', maxsplit=1)
            dump = getattr(importlib.import_module(mod), name)

    if callable(dump):
        return dump

    module = t.cast(_DumperModule, dump)
    try:
        return module.safe_dump
    except AttributeError:
        return module.dump


@contextlib.contextmanager
def printer(
    name: os.PathLike[str] | str, mode: str = 'w', *args, **kwargs
) -> t.Iterator[t.Callable]:
    """
    A context manager that yields a function that prints to the opened file,
    only writing to the original file at the exit of the context,
    and only if there was no exception thrown

    ARGUMENTS
      Same as for `safer.open()`
    """
    if 'r' in mode and '+' not in mode:
        raise OSError('File not open for writing')

    if 'b' in mode:
        raise ValueError('Cannot print to a file open in binary mode')

    with open(name, mode, *args, **kwargs) as fp:

        def emit(
            *values: object,
            sep: str | None = ' ',
            end: str | None = '\n',
            flush: bool = False,
        ) -> None:
            print(*values, sep=sep, end=end, flush=flush, file=fp)

        yield emit


class _Closer:
    fp: _SafeStream
    closed: bool = False

    def close(self, parent_close: t.Callable[[_SafeStream], object]) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            parent_close(self.fp)
        except BaseException:
            self._cleanup_after_error()
            raise
        if self.fp.safer_failed:
            self._failure()
            return
        try:
            self._success()
        except BaseException:
            self._cleanup_after_error()
            raise

    def _cleanup_after_error(self) -> None:
        try:
            self._failure()
        except BaseException as error:
            _diagnose('safer cleanup failed:', error)

    def _success(self) -> None:
        raise NotImplementedError

    def _failure(self) -> None:
        pass

    def _wrap(self, stream_cls):
        @functools.wraps(stream_cls)
        def wrapped(*args, **kwargs):
            wrapped_cls = _wrap_class(stream_cls)
            fp = t.cast(_SafeStream, wrapped_cls.__new__(wrapped_cls))
            self.fp = fp
            fp.safer_closer = self
            fp.safer_failed = True
            try:
                stream_cls.__init__(fp, *args, **kwargs)
            except BaseException:
                self.closed = True
                try:
                    stream_cls.close(fp)
                except BaseException as error:
                    _diagnose('safer cleanup failed:', error)
                raise
            fp.safer_failed = False
            return fp

        return wrapped


# Wrap an existing IO class so that it calls safer at the end
@functools.lru_cache
def _wrap_class(stream_cls):
    def enter(self):
        if self.safer_entered:
            raise RuntimeError('Cannot re-enter a safer wrapper')
        stream_cls.__enter__(self)
        self.safer_entered = True
        return self

    @functools.wraps(stream_cls.__exit__)
    def exit(self, *args):
        self.safer_failed = self.safer_failed or bool(args[0])
        try:
            return stream_cls.__exit__(self, *args)
        except BaseException as error:
            if args[0] is None:
                raise
            _diagnose('safer cleanup failed:', error)
            return False

    @functools.wraps(stream_cls.close)
    def close(self):
        closer = self.safer_closer
        if closer is None or closer.closed:
            if isinstance(self, io.BytesIO) and not self.closed:
                stream_cls.close(self)
            return
        try:
            closer.close(stream_cls.close)
        finally:
            self.safer_closer = None

    def finalize(self):
        self.safer_failed = True
        self.close()

    members = {
        'safer_entered': False,
        '__enter__': enter,
        '__exit__': exit,
        '__del__': finalize,
        'close': close,
    }
    return type('Safer' + stream_cls.__name__, (stream_cls,), members)


def _diagnose(*parts: object) -> None:
    try:
        print(*parts, file=sys.stderr)
    except BaseException:
        pass


class _FileCloser(_Closer):
    """Own scratch allocation and cleanup; subclasses decide publication."""

    def __init__(self, temp_file, delete_failures, parent=None):
        self.temp_file = temp_file
        self.delete_failures = delete_failures
        self.parent = parent
        self.fd = -1
        self.identity = None

    def _reserve(self) -> None:
        if self.temp_file is True:
            self.fd, self.temp_file = tempfile.mkstemp(dir=self.parent)
        else:
            path = Path(self.temp_file)
            self.temp_file = path.parent.resolve() / path.name
            self.fd = os.open(
                self.temp_file,
                os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, 'O_BINARY', 0),
                0o600,
            )
        self.identity = os.fstat(self.fd)

    def _check_identity(self, info: os.stat_result) -> None:
        if self.identity is None or not os.path.samestat(self.identity, info):
            raise OSError('Scratch file changed', self.temp_file)

    def _checked_open(self, name: str, flags: int) -> int:
        fd = _open_snapshot(name, flags & ~(os.O_CREAT | os.O_TRUNC))
        try:
            self._check_identity(os.fstat(fd))
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _failure(self) -> None:
        if self.fd < 0 and self.identity is None:
            return
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            try:
                if self.identity is None:
                    self.identity = os.fstat(fd)
            finally:
                os.close(fd)
        try:
            self._check_identity(os.lstat(self.temp_file))
        except FileNotFoundError:
            return
        if self.delete_failures:
            Path(self.temp_file).unlink(missing_ok=True)
        else:
            _diagnose('Temp_file saved:', self.temp_file)

    def _discard_after_success(self) -> None:
        try:
            self._check_identity(os.lstat(self.temp_file))
            os.remove(self.temp_file)
        except OSError as error:
            _diagnose(
                'safer operation succeeded but cleanup failed:', self.temp_file, error
            )

    def _make_stream(self, buffering, mode, **kwargs):
        makers = [io.FileIO]
        if buffering > 1:
            if '+' in mode:
                makers.append(io.BufferedRandom)
            else:
                makers.append(io.BufferedWriter)

        if 'b' not in mode:
            makers.append(io.TextIOWrapper)

        makers[-1] = self._wrap(makers[-1])

        new_mode = mode.replace('x', 'w').replace('t', '')
        kwargs.pop('opener', None)
        with contextlib.ExitStack() as cleanup:
            raw = makers.pop(0)
            if 'a' in mode:
                fp = raw(self.temp_file, new_mode, opener=self._checked_open)
            else:
                fp = raw(self.fd, new_mode, closefd=False)
            cleanup.callback(fp.close)
            if buffering > 1:
                fp = makers.pop(0)(fp, buffering)
                cleanup.callback(fp.close)
            if makers:
                line_buffering = buffering == 1
                fp = makers[0](fp, line_buffering=line_buffering, **kwargs)
                fp.mode = mode
            cleanup.pop_all()
            return fp

    def _finish_staging(self) -> None:
        fd, self.fd = self.fd, -1
        os.close(fd)
        self._check_identity(os.lstat(self.temp_file))


class _FileRenameCloser(_FileCloser):
    def __init__(
        self,
        target_file,
        temp_file,
        delete_failures,
        parent,
        dry_run,
        is_binary,
        encoding,
        errors,
        *,
        exclusive: bool,
    ):
        self.exclusive = exclusive
        self.target_file = target_file
        self.dry_run = dry_run
        self.is_binary = is_binary
        self.encoding = encoding
        self.errors = errors

        super().__init__(temp_file, delete_failures, parent)

    def _success(self) -> None:
        self._finish_staging()
        if not self.dry_run and not callable(self.dry_run):
            if not self.exclusive and _regular_target(self.target_file):
                shutil.copymode(self.target_file, self.temp_file)
            if self.exclusive:
                os.link(self.temp_file, self.target_file)
                self._discard_after_success()
            else:
                os.replace(self.temp_file, self.target_file)

        elif callable(self.dry_run):
            with builtins.open(
                self.temp_file,
                opener=self._checked_open,
                mode='rb' if self.is_binary else 'r',
                encoding=None if self.is_binary else self.encoding,
                errors=None if self.is_binary else self.errors,
                newline=None if self.is_binary else '',
            ) as fp:
                value = fp.read()
            self.dry_run(value)

        if self.dry_run or callable(self.dry_run):
            self._discard_after_success()


class _StreamCloser(_Closer):
    """Own destination delivery and optional closure, not scratch storage."""

    preview: Write | None = None

    def __init__(self, write, close_on_exit, close_callback=None, allow_none=False):
        self.write = write
        self.close_on_exit = close_on_exit
        self.close_callback = close_callback
        self.allow_none = allow_none

    def close(self, parent_close):
        if self.closed:
            return
        delivered = False
        try:
            super().close(parent_close)
            delivered = True
        finally:
            if not delivered:
                self.fp.safer_failed = True
            if self.close_callback is not None:
                try:
                    self.close_callback(self.fp.safer_failed)
                except BaseException as error:
                    if delivered:
                        raise
                    _diagnose('safer cleanup failed:', error)

    def _write_on_success(self, value: str | bytes) -> None:
        if not value:
            self.write(value)
            return

        offset = 0
        window = len(value)
        while offset < len(value):
            block = value if offset == 0 else value[offset : offset + window]
            written = self.write(block)
            if written is None:
                if self.allow_none:
                    written = len(block)
                else:
                    raise BlockingIOError('The destination made no write progress')
            if type(written) is not int or written > len(block):
                raise ValueError('The destination returned an invalid write count')
            if written <= 0:
                raise BlockingIOError('The destination made no write progress')
            offset += written
            window = written * 2 if written == len(block) else written


class _MemoryStreamCloser(_StreamCloser):
    value: str | bytes | None = None

    def __init__(
        self, write, close_on_exit, is_binary, close_callback=None, allow_none=False
    ):
        super().__init__(write, close_on_exit, close_callback, allow_none)
        io_class = io.BytesIO if is_binary else io.StringIO
        fp = self._wrap(io_class)()
        assert fp == self.fp

    def close(self, parent_close=None):
        if self.closed:
            return
        try:
            if not self.fp.safer_failed:
                self.value = t.cast(io.StringIO | io.BytesIO, self.fp).getvalue()
        except BaseException:
            self.fp.safer_failed = True
            try:
                super().close(parent_close)
            except BaseException as error:
                _diagnose('safer cleanup failed:', error)
            raise
        try:
            super().close(parent_close)
        finally:
            self.value = None

    def _success(self) -> None:
        assert self.value is not None
        if self.preview is not None:
            self.preview(self.value)
        else:
            self._write_on_success(self.value)


class _FileStreamCloser(_StreamCloser, _FileCloser):
    """Deliver and close via _StreamCloser; explicitly clean via _FileCloser.

    Both bases are initialized directly. Successful replay removes scratch;
    failed replay delegates only scratch cleanup to _FileCloser._failure.
    """

    def __init__(
        self,
        write,
        close_on_exit,
        is_binary,
        temp_file,
        chunk_size,
        delete_failures,
        close_callback=None,
        allow_none=False,
    ):
        _StreamCloser.__init__(self, write, close_on_exit, close_callback, allow_none)
        _FileCloser.__init__(self, temp_file, delete_failures)

        self.is_binary = is_binary
        self.chunk_size = chunk_size
        mode = 'wb' if is_binary else 'w'

        with contextlib.ExitStack() as cleanup:
            cleanup.callback(self._cleanup_after_error)
            self._reserve()
            kwargs = {} if is_binary else dict(encoding='utf-8', newline='')
            self.fp = self._make_stream(io.DEFAULT_BUFFER_SIZE, mode, **kwargs)
            cleanup.pop_all()

    def close(self, parent_close):
        if self.closed:
            return
        try:
            super().close(parent_close)
        except BaseException:
            if not self.fp.safer_failed:
                self._cleanup_after_error()
            raise
        if not self.fp.safer_failed:
            self._discard_after_success()

    def _success(self) -> None:
        self._finish_staging()
        mode = 'rb' if self.is_binary else 'r'
        with builtins.open(
            self.temp_file,
            mode,
            opener=self._checked_open,
            encoding=None if self.is_binary else 'utf-8',
            newline=None if self.is_binary else '',
        ) as fp:
            if self.preview is not None:
                self.preview(fp.read())
                return
            while True:
                data = fp.read(self.chunk_size)
                if not data:
                    break
                self._write_on_success(data)
