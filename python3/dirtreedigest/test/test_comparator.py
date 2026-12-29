""" Test comparator functions """

import logging

import pytest

import dirtreedigest.comparator as dtcompare


def entry(name, size=5, mtime=1, kind='F', **digests):
    """ A digest file line """
    field = ', '.join(f"{key}: {val}" for key, val in sorted(digests.items()))
    return f"{kind};{{{field}}};00000001;{mtime:08x};00000001;81b6;0020;{size:010x};{name}\n"


@pytest.fixture
def compare(tmp_path, caplog):
    """ Returns a function that compares two lists of lines; its result is
        the set of 'LABEL name' reported, plus the summary by label """
    def run(lines_l, lines_r):
        file_l, file_r = tmp_path / 'l.thd', tmp_path / 'r.thd'
        file_l.write_text('#  Base path: L\n' + ''.join(lines_l), encoding='utf-8')
        file_r.write_text('#  Base path: R\n' + ''.join(lines_r), encoding='utf-8')
        caplog.clear()
        with caplog.at_level(logging.INFO):
            dtcompare.Comparator({'notimestamps': False}).compare(str(file_l), str(file_r))
        files, summary = set(), {}
        for message in caplog.messages:
            label, _, rest = message.partition(':')
            if '"' in rest:
                files.add(f"{label.strip()} {rest.split(chr(34))[1]}")
            else:
                summary[label.strip()] = rest.strip()
        return files, summary
    return run


@pytest.mark.parametrize(
    ('digest', 'rval'), [
        ('d41d8cd98f00b204e9800998ecf8427e', True),
        ('00000000', True),
        ('????????', False),
        ('!!!!!!!!', False),
        ('--------', False),
        ('xxxxxxxx', False),
        ('', False),
        (None, False),
    ])
def test_is_known_digest(digest, rval):
    assert dtcompare.is_known_digest(digest) is rval


def test_all_digests_known(compare):
    """ Nothing about unknown digests is reported if there are none """
    files, summary = compare(
        [entry('same', md5='aa'), entry('time', md5='bb'), entry('mod', md5='cc'), entry('rot', md5='dd'),
         entry('del', md5='ee'), entry('old', md5='ff'), entry('d', kind='D', md5='--')],
        [entry('same', md5='aa'), entry('time', md5='bb', mtime=2), entry('mod', md5='c1', mtime=2), entry('rot', md5='d1'),
         entry('add', md5='e1'), entry('new', md5='ff'), entry('copy', md5='aa'), entry('d', kind='D', md5='--')])
    assert files == {'SAME-T time', 'MOD mod', 'MOD-T rot', 'MOD rot', 'DEL del', 'ADD add', 'MOVE old', 'COPY new', 'COPY copy'}
    assert summary['Both'] == '4'
    assert not {'NoDigL', 'NoDigR', 'UNK', 'Other', 'Unsure'} & set(summary)


@pytest.mark.parametrize(('dig_l', 'dig_r'), [('??', 'aa'), ('aa', '??'), ('??', '??'), ('!!', 'aa'), ('??', '!!')])
@pytest.mark.parametrize(
    ('size_r', 'mtime_r', 'rval'), [
        (5, 1, {'UNK f'}),  # and not MOD-T, which would suggest bit rot
        (5, 2, {'UNK f'}),
        (6, 2, {'MOD f'}),  # the size is enough to tell
        (6, 1, {'MOD f', 'MOD-T f'}),
    ])
def test_unknown_same_name(compare, dig_l, dig_r, size_r, mtime_r, rval):
    files, _ = compare([entry('f', md5=dig_l), entry('z', md5='bb')],
                       [entry('f', md5=dig_r, size=size_r, mtime=mtime_r), entry('z', md5='bb')])
    assert files == rval


def test_unknown_empty_files_are_the_same(compare):
    files, _ = compare([entry('f', md5='??', size=0)], [entry('f', md5='d4', size=0)])
    assert files == set()


def test_unknown_is_not_moved_or_copied(compare):
    """ Two unknown digests aren't the same data """
    files, summary = compare(
        [entry('a', md5='??'), entry('b', md5='??', size=7), entry('k', md5='bb')],
        [entry('c', md5='??'), entry('d', md5='cc', size=8), entry('k', md5='bb')])
    assert files == {'DEL a', 'DEL b', 'ADD c', 'ADD d'}
    assert summary['NoDigL'] == '2'
    assert summary['NoDigR'] == '1'
    # a and k have the same size as c; b and d are the only ones of their size
    assert summary['Unsure'].startswith('1 DEL and 1 ADD ')


def test_no_digest_known_at_all(compare):
    files, summary = compare([entry('a', md5='??'), entry('b', md5='??')], [entry('a', md5='??'), entry('b', md5='aa')])
    assert files == {'UNK a', 'UNK b'}
    assert summary['UNK'].startswith('2 ')


def test_digest_is_chosen_per_file(compare):
    """ Each pair is compared by the best digest that both have """
    files, summary = compare(
        [entry('a', md5='aa', sha256='??'), entry('b', md5='bb', sha256='b1'), entry('c', md5='cc', sha256='??'),
         entry('e', md5='??', sha256='e1')],
        [entry('a', md5='aa', sha256='a1'), entry('b', md5='bb', sha256='b2'), entry('c', md5='c2', sha256='c1'),
         entry('e', md5='ee', sha256='??')])
    assert files == {'MOD b', 'MOD-T b', 'MOD c', 'MOD-T c', 'UNK e'}
    assert summary['BestDG'] == 'sha256'
    assert summary['Other'].startswith('2 ')


def test_missing_digest_is_unknown(compare):
    """ As left behind by --update with another digest type (was a KeyError) """
    files, _ = compare([entry('a', md5='aa', sha1='a1'), entry('b', md5='bb')],
                       [entry('a', md5='aa'), entry('b', md5='bb', sha1='b1')])
    assert files == set()


def test_weaker_digest_does_not_overrule(compare):
    """ A crc32 collision isn't a move if a better digest says otherwise """
    files, _ = compare([entry('a', crc32='11', md5='aa'), entry('b', crc32='22', md5='??')],
                       [entry('c', crc32='11', md5='cc'), entry('d', crc32='22', md5='dd')])
    assert files == {'DEL a', 'ADD c', 'MOVE b', 'COPY d'}


def test_deleted_twin_of_changed_file(compare):
    """ b had the same data as a, whose data is now different: b is gone, not moved """
    files, _ = compare([entry('a', md5='aa'), entry('b', md5='aa')], [entry('a', md5='bb', mtime=2)])
    assert files == {'MOD a', 'DEL b'}
    files, _ = compare([entry('a', md5='bb')], [entry('a', md5='aa', mtime=2), entry('b', md5='aa')])
    assert files == {'MOD a', 'ADD b'}


def test_nothing_to_compare_by(compare):
    assert compare([entry('a', md5='aa')], [entry('a', sha1='aa')])[0] == set()
    assert compare([entry('a', md5='aa')], [])[0] == set()


@pytest.mark.parametrize(('mtime_l', 'mtime_r', 'delta'), [
    ('00000001', '-0015180', '-86401s'),  # before 1970 (was a ValueError)
    ('-0015180', '-0015170', '16s'),
    ('63dec31d', '63dec31e', '1s'),
])
def test_time_difference(compare, caplog, mtime_l, mtime_r, delta):
    line = "F;{md5: aa};00000001;%s;00000001;81b6;0020;0000000005;f\n"
    files, _ = compare([line % mtime_l], [line % mtime_r])
    assert files == {'SAME-T f'}
    assert f'SAME-T: {delta}: "f"' in caplog.messages
