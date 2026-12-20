import gc
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import pytest
import tdir

import safer

FILENAME = Path('one')


def test_memory_publication_keeps_original_encoding(tmp_path, monkeypatch):
    class ChangingDefault(io.TextIOWrapper):
        default = 'latin-1'

        def __init__(self, buffer, encoding=None, **options):
            super().__init__(buffer, encoding=encoding or self.default, **options)

    monkeypatch.setattr(io, 'TextIOWrapper', ChangingDefault)
    target = tmp_path / 'target'
    with safer.open(target, 'w') as fp:
        fp.write('é')
        ChangingDefault.default = 'ascii'
    assert target.read_bytes() == 'é'.encode('latin-1')


@pytest.mark.parametrize(
    'mode,scratch', [('r', False), ('r+', True), ('x+', False), ('x+', True), ('w', '')]
)
def test_invalid_or_missing_source_never_creates_parent(tmp_path, mode, scratch):
    parent = tmp_path / 'missing'
    with pytest.raises((ValueError, FileNotFoundError)):
        safer.open(parent / 'target', mode, temp_file=scratch, make_parents=True)
    assert not parent.exists()


@pytest.mark.parametrize('disk', [False, True])
def test_portable_binary_edit(tmp_path: Path, disk: bool) -> None:
    target = tmp_path / 'target'
    with safer.open(target, 'wb', temp_file=disk) as fp:
        fp.writelines([b'ab', b'cd'])
        fp.seek(1)
        fp.write(b'X')
        fp.truncate(3)
        fp.flush()
        assert not target.exists()
    assert target.read_bytes() == b'aXc'


@pytest.mark.parametrize('disk', [False, True])
@pytest.mark.parametrize('preview', [False, True])
def test_append_edit_scope_and_snapshot(tmp_path, disk, preview):
    target = tmp_path / 'target'
    target.write_bytes(b'A')
    values = []
    with safer.open(
        target, 'ab', temp_file=disk, dry_run=values.append if preview else False
    ) as fp:
        assert fp.tell() == int(disk)
        fp.write(b'BZ')
        fp.truncate(fp.tell() - 1)
        fp.seek(0)
        fp.write(b'C')
        target.write_bytes(b'X')
    if preview:
        assert values == [b'ABC' if disk else b'C']
        assert target.read_bytes() == b'X'
    else:
        assert target.read_bytes() == (b'ABC' if disk else b'XC')


def test_interrupt_after_reservation_releases_descriptor(tmp_path, monkeypatch):
    native = os.fstat
    descriptors = []

    def interrupt_once(fd):
        if not descriptors:
            descriptors.append(fd)
            raise KeyboardInterrupt
        return native(fd)

    monkeypatch.setattr(os, 'fstat', interrupt_once)
    with pytest.raises(KeyboardInterrupt):
        safer.open(tmp_path / 'target', 'w', temp_file=True)
    with pytest.raises(OSError):
        native(descriptors[0])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name == 'nt', reason='requires renaming an open file')
@pytest.mark.parametrize('stream', [False, True])
def test_replaced_scratch_is_never_used(tmp_path: Path, stream: bool) -> None:
    scratch = tmp_path / 'scratch'
    target = tmp_path / 'target'
    values = []
    fp = safer.writer(values.append if stream else target, temp_file=scratch)
    scratch.rename(tmp_path / 'moved')
    scratch.write_text('unrelated')
    fp.write('pending')
    with pytest.raises(OSError, match='Scratch file changed'):
        fp.close()
    assert scratch.read_text() == 'unrelated'
    assert not target.exists()
    assert values == []


@pytest.mark.parametrize('exclusive', [False, True])
def test_cleanup_after_commit_is_reported_once(
    tmp_path, monkeypatch, capsys, exclusive
):
    target = tmp_path / 'target'
    values = []
    calls = []

    def fail(path):
        calls.append(path)
        raise PermissionError('denied')

    monkeypatch.setattr(os, 'remove', fail)
    with (
        safer.open(target, 'x')
        if exclusive
        else safer.writer(values.append, temp_file=tmp_path / 'scratch')
    ) as fp:
        fp.write('complete')
    fp.close()
    assert len(calls) == 1
    assert 'succeeded but cleanup failed' in capsys.readouterr().err
    assert [target.read_text()] == ['complete'] if exclusive else values == ['complete']


@pytest.mark.parametrize('disk', [False, True])
def test_nested_entry_aborts_but_explicit_close_commits(
    tmp_path: Path, disk: bool
) -> None:
    target = tmp_path / 'target'
    with pytest.raises(RuntimeError, match='re-enter'):
        with safer.open(target, 'w', temp_file=disk) as fp:
            assert fp.mode == 'w'
            fp.write('pending')
            with fp:
                pytest.fail('nested block entered')
    assert not target.exists()
    with pytest.raises(ValueError, match='late'):
        with safer.open(target, 'w', temp_file=disk) as fp:
            fp.write('committed')
            fp.close()
            raise ValueError('late')
    assert target.read_text() == 'committed'


@pytest.mark.parametrize('size', [0, 1, -1])
def test_short_scratch_write_cannot_publish_prefix(tmp_path, monkeypatch, size):
    class FullDisk(io.FileIO):
        def write(self, data):
            if self.tell():
                raise OSError('disk full')
            return super().write(data[:1])

    target = tmp_path / 'target'
    target.write_bytes(b'original')
    monkeypatch.setattr(io, 'FileIO', FullDisk)
    with pytest.raises(OSError, match='disk full'):
        with safer.open(target, 'wb', buffering=size) as fp:
            fp.write(b'replacement')
    assert target.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='requires FIFOs')
@pytest.mark.parametrize('disk', [False, True])
def test_fifo_cannot_be_replaced(tmp_path: Path, disk: bool) -> None:
    target = tmp_path / 'fifo'
    fp = safer.open(target, 'w', temp_file=disk)
    fp.write('pending')
    os.mkfifo(target)
    with pytest.raises(OSError, match='regular file'):
        fp.close()
    with pytest.raises(OSError, match='regular file'):
        safer.open(target, 'a', temp_file=disk)
    assert target.is_fifo()
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('disk', [False, True])
@pytest.mark.parametrize(
    'invalid', ['report/', 'report/.', 'missing/../report', 'report/../report']
)
def test_invalid_path_cannot_replace_file(
    tmp_path: Path, disk: bool, invalid: str
) -> None:
    target = tmp_path / 'report'
    target.write_text('original')
    with pytest.raises(OSError):
        with safer.open(os.path.join(tmp_path, invalid), 'w', temp_file=disk) as fp:
            fp.write('bad')
    assert target.read_text() == 'original'
    assert list(tmp_path.iterdir()) == [target]


def test_parent_traversal_through_existing_directory(tmp_path: Path) -> None:
    directory = tmp_path / 'existing'
    directory.mkdir()
    with safer.open(directory / '..' / 'report', 'w') as fp:
        fp.write('complete')
    assert (tmp_path / 'report').read_text() == 'complete'


@pytest.mark.parametrize('symlink', [True, False])
def test_exclusive_racing_creator_keeps_its_entry(
    tmp_path: Path, symlink: bool
) -> None:
    target = tmp_path / 'target'
    other = tmp_path / 'other'
    fp = safer.open(target, 'x')
    fp.write('pending')
    if symlink:
        try:
            target.symlink_to(other)
        except OSError as error:
            fp.safer_failed = True
            fp.close()
            if (
                not isinstance(error, PermissionError)
                and getattr(error, 'winerror', None) != 1314
            ):
                raise
            pytest.skip('symlink creation unavailable')
    else:
        target.write_text('winner')
    with pytest.raises(FileExistsError):
        fp.close()
    assert not other.exists()
    assert target.is_symlink() if symlink else target.read_text() == 'winner'


@pytest.mark.parametrize('abort', [False, True])
@pytest.mark.parametrize('stream', [False, True])
def test_scratch_survives_directory_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, abort: bool, stream: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    other = tmp_path / 'other'
    other.mkdir()
    sentinel = other / 'scratch'
    sentinel.write_text('unrelated')
    target = tmp_path / 'target'
    target.write_text('original')
    output = io.StringIO()
    with safer.writer(output if stream else target, temp_file='scratch') as fp:
        fp.write('pending')
        monkeypatch.chdir(other)
        fp.safer_failed = abort
    assert sentinel.read_text() == 'unrelated'
    assert not (tmp_path / 'scratch').exists()
    assert target.read_text() == ('original' if abort or stream else 'pending')
    assert output.getvalue() == ('pending' if stream and not abort else '')


@pytest.mark.parametrize('temp_file', [False, True])
@pytest.mark.parametrize('operation', ['copymode', 'replace'])
@tdir
def test_publication_error_preserves_target_and_cleans_scratch(
    monkeypatch, temp_file, operation
):
    FILENAME.write_text('original')

    def fail(*args):
        raise OSError('publication denied')

    monkeypatch.setattr(shutil if operation == 'copymode' else os, operation, fail)
    with pytest.raises(OSError, match='publication denied'):
        with safer.open(FILENAME, 'w', temp_file=temp_file) as fp:
            fp.write('replacement')
    assert FILENAME.read_text() == 'original'
    assert list(Path('.').iterdir()) == [FILENAME]


@tdir
def test_resource_exhaustion_during_text_wrapper_construction_cleans_scratch(
    monkeypatch,
):
    class Exhausted(io.TextIOWrapper):
        def __init__(self, *args, **kwargs):
            raise MemoryError('no memory')

    monkeypatch.setattr(io, 'TextIOWrapper', Exhausted)
    monkeypatch.setattr(tempfile, 'tempdir', str(Path.cwd()))
    values = []
    with pytest.raises(MemoryError, match='no memory'):
        safer.writer(values.append, temp_file=True)
    assert values == []
    assert list(Path('.').iterdir()) == []


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_dry_run_callback_resource_failure_cleans_scratch(temp_file):
    def exhausted(value):
        raise MemoryError('no memory')

    with pytest.raises(MemoryError, match='no memory'):
        with safer.open(FILENAME, 'w', temp_file=temp_file, dry_run=exhausted) as fp:
            fp.write('preview')
    assert list(Path('.').iterdir()) == []


@pytest.mark.parametrize('temp_file', [False, True, 'scratch'])
@tdir
def test_publication_replaces_only_one_hard_link(temp_file):
    FILENAME.write_text('original')
    os.link(FILENAME, 'other')
    with safer.open(FILENAME, 'w', temp_file=temp_file) as fp:
        fp.write('replacement')
    assert FILENAME.read_text() == 'replacement'
    assert Path('other').read_text() == 'original'


@pytest.mark.skipif(os.name == 'nt', reason='Windows read-only replacement differs')
@pytest.mark.parametrize('temp_file', [False, True, 'scratch'])
@tdir
def test_publication_can_replace_read_only_target(temp_file):
    FILENAME.write_text('original')
    FILENAME.chmod(0o400)
    with safer.open(FILENAME, 'w', temp_file=temp_file) as fp:
        fp.write('replacement')
    assert FILENAME.read_text() == 'replacement'
    assert FILENAME.stat().st_mode & 0o777 == 0o400


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_transactional_opener_rejected_without_side_effects(temp_file):
    def redirect(name, flags):
        pytest.fail('transactional opener must not run')

    with pytest.raises(ValueError, match='opener is only supported'):
        safer.open(
            'missing/file', 'w', opener=redirect, make_parents=True, temp_file=temp_file
        )
    assert list(Path('.').iterdir()) == []


@tdir
def test_native_read_and_disabled_write_accept_opener():
    calls = []

    def native(name, flags):
        calls.append(name)
        return os.open(name, flags)

    with safer.open(FILENAME, 'w', enabled=False, opener=native) as fp:
        fp.write('native')
    with safer.open(FILENAME, opener=native) as fp:
        assert fp.read() == 'native'
    assert len(calls) == 2


@tdir
def test_public_helpers_accept_custom_text_pathlike():
    class Name:
        def __fspath__(self):
            return 'custom.json'

    with safer.writer(Name()) as fp:
        fp.write('writer')
    assert Path('custom.json').read_text() == 'writer'
    with safer.printer(Name()) as print_value:
        print_value('printer')
    assert Path('custom.json').read_text() == 'printer\n'
    safer.dump({'value': 1}, Name())
    assert Path('custom.json').read_text() == '{"value": 1}'


@tdir
def test_disabled_open_uses_native_io_and_ignores_safer_options():
    with safer.open(
        FILENAME, 'w+', enabled=False, temp_file=object(), dry_run=True
    ) as fp:
        fp.write('native')
        fp.seek(0)
        assert fp.read() == 'native'
    with pytest.raises(FileNotFoundError):
        safer.open('missing/file', 'w', enabled=False, make_parents=True)
    assert not Path('missing').exists()


@tdir
def test_disabled_writer_preserves_destination_contract():
    values = []
    callback = values.append
    assert (
        safer.writer(callback, enabled=False, temp_file=object(), chunk_size=0)
        is callback
    )
    with safer.writer(FILENAME, enabled=False, dry_run=True) as fp:
        fp.write('native')
    assert FILENAME.read_text() == 'native'


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_dry_run_creates_requested_parents_but_not_target(temp_file):
    class Preview:
        def __init__(self):
            self.values = []

        def __bool__(self):
            return False

        def __call__(self, value):
            self.values.append(value)

    preview = Preview()
    with safer.open(
        'missing/file', 'w', make_parents=True, temp_file=temp_file, dry_run=preview
    ) as fp:
        fp.write('preview')
    assert preview.values == ['preview']
    destination = io.StringIO()
    with safer.closer(destination, dry_run=preview, temp_file=temp_file) as fp:
        fp.write('stream')
    assert preview.values == ['preview', 'stream']
    assert destination.getvalue() == ''
    assert Path('missing').is_dir()
    assert list(Path('missing').iterdir()) == []


@pytest.mark.parametrize('temp_file', [False, True])
@pytest.mark.parametrize(
    'options',
    [
        {'mode': 'ww'},
        {'mode': 'q'},
        {'mode': 'w++'},
        {'encoding': 'not-a-codec'},
        {'errors': 'not-an-error-handler'},
        {'newline': 'invalid'},
        {'buffering': 0},
        {'buffering': 1.5},
        {'mode': 'wb', 'encoding': ''},
        {'mode': 'wb', 'errors': ''},
        {'mode': 'wb', 'newline': ''},
    ],
)
@tdir
def test_invalid_options_fail_before_directory_creation(temp_file, options):
    arguments = {'mode': 'w', **options}
    with pytest.raises((ValueError, TypeError, LookupError)):
        safer.open(
            'missing/file',
            temp_file=temp_file,
            make_parents=True,
            dry_run=True,
            **arguments,
        )
    assert list(Path('.').iterdir()) == []


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_dry_run_reports_final_contents_after_edits(temp_file):
    values = []
    with safer.open(FILENAME, 'w', temp_file=temp_file, dry_run=values.append) as fp:
        fp.write('abc')
        fp.seek(0)
        fp.write('Z')
        fp.truncate(2)
    assert values == ['Zb']
    assert not FILENAME.exists()


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_binary_dry_run_reports_byteslike_edits(temp_file):
    values = []
    with safer.open(FILENAME, 'wb', temp_file=temp_file, dry_run=values.append) as fp:
        fp.write(memoryview(b'abc'))
        fp.seek(1)
        fp.write(bytearray(b'Z'))
    assert values == [b'aZc']


@tdir
def test_update_dry_run_includes_original_contents():
    FILENAME.write_text('abc')
    values = []
    with safer.open(FILENAME, 'r+', temp_file=True, dry_run=values.append) as fp:
        fp.write('Z')
    assert values == ['Zbc']
    assert FILENAME.read_text() == 'abc'


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_abandoned_file_aborts_without_publishing(temp_file):
    FILENAME.write_text('original')
    fp = safer.open(FILENAME, 'w', temp_file=temp_file)
    fp.write('replacement')
    del fp
    gc.collect()
    assert FILENAME.read_text() == 'original'
    assert list(Path('.').iterdir()) == [FILENAME]


@pytest.mark.parametrize('temp_file', [False, True])
@tdir
def test_explicit_failure_flag_aborts_normal_exit(temp_file):
    FILENAME.write_text('original')
    with safer.open(FILENAME, 'w', temp_file=temp_file) as fp:
        fp.write('replacement')
        fp.safer_failed = True
    assert FILENAME.read_text() == 'original'
    assert list(Path('.').iterdir()) == [FILENAME]


@tdir
def test_failed_snapshot_copy_removes_scratch(monkeypatch):
    FILENAME.write_text('original')

    def fail(source, target):
        target.write(b'partial')
        raise OSError('disk full')

    monkeypatch.setattr(shutil, 'copyfileobj', fail)
    with pytest.raises(OSError, match='disk full'):
        safer.open(FILENAME, 'a', temp_file=True)
    assert FILENAME.read_text() == 'original'
    assert list(Path('.').iterdir()) == [FILENAME]


@tdir
@pytest.mark.parametrize(
    'mode,error', [('r+', FileNotFoundError), ('a', PermissionError)]
)
def test_snapshot_open_error_aborts_edit(monkeypatch, mode, error):
    FILENAME.write_text('original')
    native = os.open

    def fail_source(path, flags, *args, **kwargs):
        if Path(path) == FILENAME.resolve():
            raise error('snapshot unavailable')
        return native(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, 'open', fail_source)
    with pytest.raises(error, match='snapshot unavailable'):
        safer.open(FILENAME, mode, temp_file=True)
    assert FILENAME.read_text() == 'original'
    assert list(Path('.').iterdir()) == [FILENAME]


@tdir
def test_successful_file_dry_run_removes_scratch():
    values = []
    for dry_run in (True, values.append):
        with safer.open(
            FILENAME,
            'w',
            temp_file='scratch',
            dry_run=dry_run,
            delete_failures=False,
        ) as fp:
            fp.write('payload')
        assert not Path('scratch').exists()
        assert not FILENAME.exists()
    assert values == ['payload']


@tdir
def test_truncating_update_starts_empty():
    FILENAME.write_text('original')
    with safer.open(FILENAME, 'w+', temp_file=True) as fp:
        assert fp.read() == ''
        fp.write('replacement')
    assert FILENAME.read_text() == 'replacement'


@tdir
def test_update_requires_existing_target():
    for mode in ('r+', 'r+b'):
        with pytest.raises(FileNotFoundError):
            safer.open(FILENAME, mode, temp_file=True)
        assert list(Path('.').iterdir()) == []


@tdir
def test_temporary_path_must_be_unoccupied():
    FILENAME.write_text('original')
    scratch = Path('scratch')
    scratch.write_text('unrelated')
    with pytest.raises(FileExistsError):
        safer.open(FILENAME, 'w', temp_file=scratch)
    assert scratch.read_text() == 'unrelated'
    with pytest.raises(ValueError, match='differ'):
        safer.open(FILENAME, 'w', temp_file=FILENAME)
    alias = Path('alias')
    os.link(FILENAME, alias)
    with pytest.raises(FileExistsError):
        safer.open(FILENAME, 'w', temp_file=alias)
    assert FILENAME.read_text() == 'original'
    assert alias.read_text() == 'original'


@tdir
def test_memory_encoding_failure_preserves_original():
    FILENAME.write_text('original')
    before = set(Path('.').iterdir())
    with pytest.raises(UnicodeEncodeError):
        with safer.open(FILENAME, 'w', encoding='ascii') as fp:
            fp.write('é')
    assert FILENAME.read_text() == 'original'
    assert set(Path('.').iterdir()) == before


@tdir
def test_memory_replacement_failure_preserves_original(monkeypatch):
    FILENAME.write_text('original')
    before = set(Path('.').iterdir())

    def fail(source, target):
        raise OSError('replacement failed')

    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(OSError, match='replacement failed'):
        with safer.open(FILENAME, 'w') as fp:
            fp.write('replacement')
    assert FILENAME.read_text() == 'original'
    assert set(Path('.').iterdir()) == before


@tdir
class TestSaferFiles(unittest.TestCase):
    def test_all_modes(self):
        modes = 'w', 'r', 'a', 'r+', 'w+', 'a+'

        for m in modes:
            with safer.open(FILENAME, m, temp_file=True):
                pass
            with safer.open(FILENAME, m + 'b', temp_file=True):
                pass

    def test_explicit_close(self):
        FILENAME.write_text('hello')
        assert FILENAME.read_text() == 'hello'
        before = set(os.listdir('.'))

        fp = safer.open(FILENAME, 'w', temp_file=True)
        fp.write('OK!')
        assert FILENAME.read_text() == 'hello'

        after = set(os.listdir('.'))
        assert len(before) + 1 == len(after)
        assert len(after.difference(before)) == 1

        fp.close()

        assert FILENAME.read_text() == 'OK!'
        after = set(os.listdir('.'))
        assert before == after

    def test_close_is_idempotent(self):
        fp = safer.open(FILENAME, 'w')
        fp.write('hello')
        fp.close()
        fp.close()
        assert FILENAME.read_text() == 'hello'

    def test_last_publication_wins_and_removes_sibling_files(self):
        target = Path('new/output')
        with safer.open(target, 'w', temp_file=True, make_parents=True) as outer:
            outer.write('last')
            with safer.open(target, 'wb', temp_file=True) as inner:
                inner.write(b'first')
                assert not target.exists()
                assert len(list(target.parent.iterdir())) == 2
            assert target.read_bytes() == b'first'
        assert target.read_bytes() == b'last'
        assert list(target.parent.iterdir()) == [target]

    def test_dry_run_uses_requested_encoding(self):
        results = []
        with safer.open(
            FILENAME,
            'w',
            encoding='latin-1',
            dry_run=results.append,
            temp_file=True,
        ) as fp:
            fp.write('é')
        assert results == ['é']

    def test_disk_preview_preserves_staged_newlines(self):
        results = []
        with safer.open(
            FILENAME,
            'w',
            newline='',
            dry_run=results.append,
            temp_file=True,
        ) as fp:
            fp.write('one\r\ntwo')
        assert results == ['one\r\ntwo']

    def test_disk_preview_applies_encoding_and_newline_policy(self):
        results = []
        with safer.open(
            FILENAME,
            'w',
            encoding='ascii',
            errors='replace',
            newline='\r\n',
            dry_run=results.append,
            temp_file=True,
        ) as fp:
            fp.write('é\n')
        assert results == ['?\r\n']
        FILENAME.write_bytes(b'a\r\nb')
        with safer.open(
            FILENAME,
            'r+',
            encoding='ascii',
            newline=None,
            dry_run=results.append,
            temp_file=True,
        ) as fp:
            assert fp.readline() == 'a\n'
            fp.seek(fp.tell())
            fp.write('c')
        assert results[-1] == 'a\r\nc'
        assert FILENAME.read_bytes() == b'a\r\nb'

    def test_explicit_scratch_removed_after_commit(self):
        temp_file = FILENAME.with_suffix('.temp_file')
        with safer.open(FILENAME, 'w', temp_file=temp_file) as fp:
            assert temp_file.exists()
            fp.write('hello')

        assert FILENAME.read_text() == 'hello'
        assert not temp_file.exists()

    def test_explicit_scratch_removed_after_abort(self):
        temp_file = FILENAME.with_suffix('.temp_file')

        with self.assertRaises(ValueError) as e:
            with safer.open(FILENAME, 'w', temp_file=temp_file) as fp:
                assert temp_file.exists()
                fp.write('hello')
                raise ValueError('Expected')
        assert e.exception.args[0] == 'Expected'

        assert not FILENAME.exists()
        assert not temp_file.exists()

    def test_recovery_option_still_removes_successful_scratch(self):
        temp_file = FILENAME.with_suffix('.temp_file')
        with safer.open(
            FILENAME, 'w', temp_file=temp_file, delete_failures=False
        ) as fp:
            assert os.path.exists(temp_file)
            fp.write('hello')

        assert FILENAME.read_text() == 'hello'
        assert not temp_file.exists()

    def test_recovery_option_retains_aborted_scratch(self):
        temp_file = FILENAME.with_suffix('.temp_file')
        with self.assertRaises(ValueError) as e:
            with safer.open(
                FILENAME, 'w', temp_file=temp_file, delete_failures=False
            ) as fp:
                assert os.path.exists(temp_file)
                fp.write('hello')
                raise ValueError('Expected')
        assert e.exception.args[0] == 'Expected'

        assert not FILENAME.exists()
        assert temp_file.exists()

    def test_read(self):
        FILENAME.write_text('hello')
        with safer.open(FILENAME, 'r+', temp_file=True) as fp:
            assert fp.read() == 'hello'

        with self.assertRaises(ValueError):
            safer.open(FILENAME, 'r+')

    def test_int_filename(self):
        with self.assertRaises(TypeError) as m:
            with safer.open(1, 'w', temp_file=True) as fp:
                fp.write('hello')

        arg = m.exception.args[0]
        assert arg == '`name` must be path-like, not int'

    def test_path_like_filename(self):
        class Name:
            def __fspath__(self):
                return 'path-like.txt'

        with safer.open(Name(), 'w') as fp:
            fp.write('hello')
        assert Path('path-like.txt').read_text() == 'hello'

    def test_invalid_temp_file(self):
        with self.assertRaises(TypeError) as e:
            safer.open(FILENAME, 'w', temp_file=1)
        assert e.exception.args[0] == 'temp_file must be a bool, string, or Path'

    def _error(self, mode='w', **kwds):
        with self.assertRaises(ValueError) as e:
            safer.open(FILENAME, mode, temp_file=True, **kwds)
        return e.exception.args[0]

    def test_filename_requires_closefd(self):
        a = self._error(closefd=False)
        assert a == 'Cannot use closefd=False with file name'

    def test_conflicting_text_and_binary_modes(self):
        a = self._error('bt')
        assert a == "can't have text and binary mode at once"

    def test_binary_rejects_newline(self):
        a = self._error('wb', newline=True)
        assert a == "binary mode doesn't take a newline argument"

    def test_binary_rejects_encoding(self):
        a = self._error('wb', encoding='utf8')
        assert a == "binary mode doesn't take an encoding argument"

    def test_binary_rejects_errors(self):
        a = self._error('wb', errors=True)
        assert a == "binary mode doesn't take an errors argument"
