"""

    Copyright (c) 2017-2026 Martin F. Falatic

    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

        http://www.apache.org/licenses/LICENSE-2.0

    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.

"""

import logging

from collections import defaultdict
from enum import Enum

import dirtreedigest.digester as dtdigester
import dirtreedigest.utils as dtutils


# A digest made up of one of these means there is no digest: not digested (or
# not a file), couldn't be read, directory, linked directory
PLACEHOLDERS = ('?', '!', '-', 'x')


def is_known_digest(digest):
    """ False if a digest is missing or a placeholder """
    return bool(digest) and not any(digest == char * len(digest) for char in PLACEHOLDERS)


def size_of(elem):
    """ Size in bytes, or None if it isn't valid """
    try:
        return int(elem['size'], 16)
    except ValueError:
        return None


class DiffType(Enum):
    M_UNDEF = 0  # Undefined (error case)  # noqa: E221
    M_NONE  = 1  # Diff file Name, Diff Data ("no match" anywhere)  # noqa: E221
    M_SFSD  = 2  # Same Full name, Same Data (Opposite only)  # noqa: E221
    M_SFDD  = 3  # Same Full name, Diff Data (Opposite only)  # noqa: E221
    M_SNSD  = 4  # Same file Name, Same Data (Opposite and Same sides)  # noqa: E221
    M_DNSD  = 5  # Diff file Name, Same Data (Opposite and Same sides)  # noqa: E221


class Comparator(object):
    """ Digest blob comparator and supporting functions """
    elements_l = []
    elements_r = []
    files_by_name_l = {}
    files_by_name_r = {}
    basepath_l = ''
    basepath_r = ''
    best_digest = None
    digest_names = ()  # digests to compare by, most preferred first
    control_data = None

    def __init__(self, control_data):
        self.logger = logging.getLogger('comparator')
        self.control_data = control_data

    def choose_digests_for_compare(self, elems1, elems2):
        """ Digests both sides have, most preferred first. Ones that aren't
            known for any file on one of the sides come last. """
        names1, names2, known1, known2 = set(), set(), set(), set()
        for (elems, names, known) in ((elems1, names1, known1), (elems2, names2, known2)):
            for elem in elems:
                names.update(elem['digests'])
                if elem['type'] == 'F':
                    known.update(name for name, val in elem['digests'].items() if is_known_digest(val))
        common = [name for name in reversed(dtdigester.DIGEST_PRIORITY) if name in names1 & names2]
        if not common:
            self.logger.error('Cannot choose a digest - none in common')
            return ()
        return tuple(sorted(common, key=lambda name: name not in known1 & known2))

    def slice_data(self, elements):
        """ Index the files by name and by each of their known digests. Files
            with the same digest are grouped by which digests they have. """
        files_by_name = {elem['full_name']: elem for elem in elements if elem['type'] == 'F'}
        files_by_digest = defaultdict(lambda: defaultdict(list))
        for elem in elements:
            if elem['type'] == 'F':
                elem['known'] = {
                    name: elem['digests'][name] for name in self.digest_names
                    if is_known_digest(elem['digests'].get(name))}
                for item in elem['known'].items():
                    files_by_digest[item][frozenset(elem['known'])].append(elem)  #TODO: Mix in file size here?
        return (files_by_name, dict(files_by_digest))

    def digest_in_common(self, known1, known2):
        """ The preferred digest among those known for two files, or None """
        for name in self.digest_names:
            if name in known1 and name in known2:
                return name
        return None

    def same_data(self, elem1, elem2):
        """ True or False, or None if there's no way to tell """
        name = self.digest_in_common(elem1['known'], elem2['known'])
        if name:
            return elem1['known'][name] == elem2['known'][name]
        size1, size2 = size_of(elem1), size_of(elem2)
        if size1 is None or size2 is None:
            return None
        if size1 != size2:
            return False
        return True if size1 == 0 else None

    def find_same_data(self, elem, files_by_digest):
        """ Files on the other side with the same data """
        for name in self.digest_names:
            if name in elem['known']:
                # A match by a less preferred digest only counts for files
                # that have no better one to compare by
                groups = files_by_digest.get((name, elem['known'][name]), {})
                matches = [files for known, files in groups.items()
                           if self.digest_in_common(elem['known'], known) == name]
                if matches:
                    return matches[0] if len(matches) == 1 else sum(matches, [])
        return []

    @staticmethod
    def count_unsure(elems, others):
        """ How many of elems could have the same data as one of others, as far
            as can be told: same size, but no digest in common """
        known_by_size = defaultdict(set)
        for other in others:
            known_by_size[size_of(other)].add(frozenset(other['known']))
        return sum(
            any(known.isdisjoint(elem['known']) for known in known_by_size.get(size_of(elem), ()))
            for elem in elems)

    def compare_by_full_names(self, name_same):
        elems_changed = []
        elems_unknown = []
        for name in name_same:
            elem_l = self.files_by_name_l[name]
            elem_r = self.files_by_name_r[name]
            elem_l['match'] = self.find_same_data(elem_l, self.files_by_digest_r)
            elem_r['match'] = self.find_same_data(elem_r, self.files_by_digest_l)
            same = self.same_data(elem_l, elem_r)
            if same is None:
                elem_l['status'] = 'unknown'
                elem_r['status'] = 'unknown'
                elems_unknown.append(elem_r)
            elif same:
                self.files_by_name_l[name]['status'] = 'same'
                self.files_by_name_r[name]['status'] = 'same'
                if not self.control_data['notimestamps'] and self.files_by_name_l[name]['mtime'] != self.files_by_name_r[name]['mtime']:
                    time_l = int(self.files_by_name_l[name]['mtime'], 16)  # Negative before 1970
                    time_r = int(self.files_by_name_r[name]['mtime'], 16)
                    self.logger.info("SAME-T: %ss: \"%s\"", time_r - time_l, name)
            else:
                self.files_by_name_l[name]['status'] = 'changed'
                self.files_by_name_r[name]['status'] = 'changed'
                if not self.control_data['notimestamps'] and self.files_by_name_l[name]['mtime'] == self.files_by_name_r[name]['mtime']:
                    self.logger.info("MOD-T : \"%s\"", name)
                elems_changed.append(self.files_by_name_r[name])
        return (elems_changed, elems_unknown)

    def check_lhs(self, name_diff_l):
        elems_moved = []
        elems_deleted = []
        for name in name_diff_l:
            # print("checking", name)
            matches = self.find_same_data(self.files_by_name_l[name], self.files_by_digest_r)
            if matches:
                # matched_elems = [elem['full_name'] for elem in matches]
                # matched_names = ','.join(matched_elems)
                # print("< MOVED   {} == {}".format(name, matched_names))
                self.files_by_name_l[name]['status'] = 'moved'
                self.files_by_name_l[name]['match'] = matches
                elems_moved.append(self.files_by_name_l[name])
            else:
                # print("< DELETED {}".format(name))
                self.files_by_name_l[name]['status'] = 'deleted'
                elems_deleted.append(self.files_by_name_l[name])
        return (elems_moved, elems_deleted)

    def check_rhs(self, name_diff_r):
        elems_copied = []
        elems_added = []
        for name in name_diff_r:
            # print("checking", name)
            matches = self.find_same_data(self.files_by_name_r[name], self.files_by_digest_l)
            if matches:
                # matched_elems = [elem['full_name'] for elem in matches]
                # matched_names = ','.join(matched_elems)
                # print("> COPIED  {} == {}".format(name, matched_names))
                self.files_by_name_r[name]['status'] = 'copied'
                for elem in matches:
                    if elem['file_name'] == self.files_by_name_r[name]['file_name']:
                        self.logger.info("------: Found likely source: \"%s\"", self.files_by_name_r[name]['full_name'])
                        break
                self.files_by_name_r[name]['match'] = matches
                elems_copied.append(self.files_by_name_r[name])
            else:
                # print("> ADDED   {}".format(name))
                self.files_by_name_r[name]['status'] = 'added'
                elems_added.append(self.files_by_name_r[name])
        return (elems_copied, elems_added)

    def compare(self, file_l, file_r):
        """ Main entry: compare two dirtreedigest reports """
        (self.basepath_l, self.elements_l) = dtutils.read_dtd_report(file_l, self.logger)
        (self.basepath_r, self.elements_r) = dtutils.read_dtd_report(file_r, self.logger)

        self.logger.info("Root L: %s", self.basepath_l)
        self.logger.info("Root R: %s", self.basepath_r)

        self.digest_names = self.choose_digests_for_compare(self.elements_l, self.elements_r)
        if not self.digest_names:
            return None
        self.best_digest = self.digest_names[0]

        self.logger.info("BestDG: %s", self.best_digest)

        (self.files_by_name_l, self.files_by_digest_l) = self.slice_data(self.elements_l)
        (self.files_by_name_r, self.files_by_digest_r) = self.slice_data(self.elements_r)

        name_set_l = set(self.files_by_name_l)
        name_set_r = set(self.files_by_name_r)
        name_diff_l = name_set_l - name_set_r
        name_diff_r = name_set_r - name_set_l
        name_same = name_set_r & name_set_l

        (elems_changed, elems_unknown) = self.compare_by_full_names(name_same)
        (elems_moved, elems_deleted) = self.check_lhs(name_diff_l)
        (elems_copied, elems_added) = self.check_rhs(name_diff_r)

        for elem in sorted(elems_changed, key=lambda k: k['full_name']):
            self.logger.info(f"MOD   : \"{elem['full_name']}\"")

        for elem in sorted(elems_unknown, key=lambda k: k['full_name']):
            self.logger.info(f"UNK   : \"{elem['full_name']}\"")

        for elem in sorted(elems_added, key=lambda k: k['full_name']):
            self.logger.info(f"ADD   : \"{elem['full_name']}\"")

        for elem in sorted(elems_deleted, key=lambda k: k['full_name']):
            self.logger.info(f"DEL   : \"{elem['full_name']}\"")

        for elem in sorted(elems_copied, key=lambda k: k['full_name']):
            self.logger.info(f"COPY  : \"{elem['full_name']}\" == \"{'---'}\"")

        for elem in sorted(elems_moved, key=lambda k: k['full_name']):
            self.logger.info(f"MOVE  : \"{elem['full_name']}\" == \"{'---'}\"")

        self.logger.info("ElemsL: %d", len(self.elements_l))
        self.logger.info("ElemsR: %d", len(self.elements_r))
        self.logger.info("FilesL: %d", len(self.files_by_name_l))
        self.logger.info("FilesR: %d", len(self.files_by_name_r))
        self.logger.info("  Both: %d", len(name_same))
        self.logger.info("Only L: %d", len(name_diff_l))
        self.logger.info("Only R: %d", len(name_diff_r))

        # Only relevant if some digests aren't known
        undigested_l = sum(not elem['known'] for elem in self.files_by_name_l.values())
        undigested_r = sum(not elem['known'] for elem in self.files_by_name_r.values())
        other_digest = sum(
            self.digest_in_common(self.files_by_name_l[name]['known'], self.files_by_name_r[name]['known']) not in (self.best_digest, None)
            for name in name_same)
        unsure_del = self.count_unsure(elems_deleted, self.files_by_name_r.values())
        unsure_add = self.count_unsure(elems_added, self.files_by_name_l.values())
        if undigested_l or undigested_r:
            self.logger.info("NoDigL: %d", undigested_l)
            self.logger.info("NoDigR: %d", undigested_r)
        if elems_unknown:
            self.logger.info("   UNK: %d in both with the same size, but no digest to compare", len(elems_unknown))
        if other_digest:
            self.logger.info(" Other: %d compared by another digest, as %s isn't known", other_digest, self.best_digest)
        if unsure_del or unsure_add:
            self.logger.info("Unsure: %d DEL and %d ADD could be moves or copies, but have no digest to compare",
                             unsure_del, unsure_add)
