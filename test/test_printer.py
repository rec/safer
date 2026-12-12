import io
from pathlib import Path
from unittest import TestCase

import tdir

import safer


@tdir
class TestPrinter(TestCase):
    filename = Path('test.txt')

    def test_printer_rejects_redirection(self) -> None:
        self.filename.write_text('original')
        other = io.StringIO()
        with self.assertRaises(TypeError):
            with safer.printer(self.filename) as emit:
                emit('escaped', file=other)
        assert other.getvalue() == ''
        assert self.filename.read_text() == 'original'

    def test_printer(self):
        with safer.printer(self.filename) as print:
            print('hello')
        assert self.filename.read_text() == 'hello\n'

    def test_printer_dry_run(self):
        assert not self.filename.exists()
        with safer.printer(self.filename, dry_run=True) as print:
            assert not self.filename.exists()
            print('hello')
        assert not self.filename.exists()

    def test_printer_dry_run_callable(self):
        results = []

        assert not self.filename.exists()
        with safer.printer(self.filename, dry_run=results.append) as print:
            assert not self.filename.exists()
            print('hello')
        assert not self.filename.exists()
        assert results == ['hello\n']

    def test_printer_errors(self):
        with safer.printer(self.filename):
            pass
        with self.assertRaises(IOError) as m:
            with safer.printer(self.filename, 'r'):
                pass
        assert 'not open' in m.exception.args[0].lower()

        with self.assertRaises(IOError) as m:
            with safer.printer(self.filename, 'rb'):
                pass
        assert 'not open' in m.exception.args[0].lower()

        with self.assertRaises(ValueError) as m:
            with safer.printer(self.filename, 'wb'):
                pass
        assert 'binary mode' in m.exception.args[0].lower()
