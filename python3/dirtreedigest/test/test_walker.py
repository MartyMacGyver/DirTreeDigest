""" Test directory walker functions """

import logging
import sys

import pytest

import dirtreedigest.__config__ as dtconfig
import dirtreedigest.utils as dtutils
import dirtreedigest.walker as dtwalker


@pytest.fixture
def walk(tmp_path, monkeypatch, caplog):
    """ Returns a function that creates files, walks them without digesting,
        and returns the relative names visited and the control data """
    def run(names, drive=False, xdirs=()):
        for name in names:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('x')
        root = dtutils.unixify_path(str(tmp_path))
        control_data = {
            'root_dir': root,
            'system_names': dtconfig.CONTROL_DATA['system_names'],
            'drive_names': dtconfig.CONTROL_DATA['drive_names'],
            'ignored_files': [],
            'ignored_dirs': list(xdirs),
            'ignore_path_case': False,
            'counts': {'ignored': 0, 'errors': 0},
        }
        monkeypatch.setattr(dtutils, 'is_drive_root', lambda path: drive)
        walker = dtwalker.Walker()
        walker._init_misc(control_data)  # pylint: disable=protected-access
        monkeypatch.setattr(walker, 'visit_element', lambda _, path, __: dtutils.get_relative_path(root, path))
        with caplog.at_level(logging.INFO):
            return sorted(walker.process_tree(control_data)), control_data
    return run


def test_muxcopy_record_is_ignored_in_root_only(walk, caplog):
    found, control_data = walk(dtwalker.MUXCOPY_RECORD_FILES + (
        'muxcopy.thd.txt', 'my.muxcopy.thd', '.a.muxcopy-resume', 'a', 'sub/muxcopy.thd'))
    assert found == ['.a.muxcopy-resume', 'a', 'muxcopy.thd.txt', 'my.muxcopy.thd', 'sub', 'sub/muxcopy.thd']
    assert control_data['counts'] == {'ignored': 4, 'errors': 0}
    for name in dtwalker.MUXCOPY_RECORD_FILES:
        assert f"F IGNORED: {control_data['root_dir']}/{name} (MuxCopy record of this tree)" in caplog.messages


NAMES = ('$RECYCLE.BIN/x', 'swapfile.sys', 's/System Volume Information/x', 'Temp/t', 'found.000/f',
         'Recovery/r', '.bzvol/id', 'Recycled/y', 's/Recovery/r', 's/.bzvol/id')
ALWAYS = ['Temp', 'Temp/t', 'found.000', 'found.000/f', 's', 's/.bzvol', 's/.bzvol/id', 's/Recovery', 's/Recovery/r']


def test_system_names(walk, caplog):
    found, control_data = walk(NAMES)
    assert found == sorted(ALWAYS + ['Recovery', 'Recovery/r', '.bzvol', '.bzvol/id', 'Recycled', 'Recycled/y'])
    assert control_data['counts']['ignored'] == 3
    root = control_data['root_dir']
    for message in ('D IGNORED: %s/$RECYCLE.BIN', 'F IGNORED: %s/swapfile.sys', 'D IGNORED: %s/s/System Volume Information'):
        assert message % root + ' (belongs to the drive or system)' in caplog.messages


def test_system_names_on_whole_drive(walk):
    found, control_data = walk(NAMES, drive=True)
    assert found == sorted(ALWAYS)
    assert control_data['counts']['ignored'] == 6


def test_excluded_dirs_still_work(walk):
    assert walk(NAMES, drive=True, xdirs=['Temp'])[0] == sorted(x for x in ALWAYS if not x.startswith('Temp'))


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows only')
def test_windows_names_and_drives(walk):
    assert walk(['$Recycle.Bin/x', 'PAGEFILE.SYS', 'RECYCLER/y', 'a'], drive=True)[0] == ['a']


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows only')
@pytest.mark.parametrize(('path', 'rval'), [
    ('C:/', True), ('C:\\', True), ('C:/Windows', False), ('//server/share', False), ('//server/share/', False),
])
def test_is_drive_root(path, rval):
    assert dtutils.is_drive_root(path) is rval
