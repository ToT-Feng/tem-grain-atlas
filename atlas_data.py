
import csv
import re
from collections import Counter

import gemmi
import json
import shutil
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from openpyxl import load_workbook


def uid():
    return uuid4().hex


def map_labels(names):
    """Recognize EDS element channels while keeping unrecognized file names intact."""
    parsed = {}
    for key, name in names.items():
        stem = Path(name).stem
        tokens = re.findall(r'(?<![A-Za-z])([A-Za-z]{1,2})(?![A-Za-z])', stem)
        elements = [token.capitalize() for token in tokens
                    if gemmi.Element(token.capitalize()).atomic_number and token.upper() not in ('BF', 'DF')]
        if len(elements) == 1:
            numbers = re.findall(r'(?<!\d)\d{2,}(?!\d)', stem)
            parsed[key] = elements[0], numbers[-1] if numbers else ''
    counts = Counter(element for element, _ in parsed.values())
    labels = dict(names)
    for key, (element, number) in parsed.items():
        labels[key] = f'{element} · {number}' if counts[element] > 1 and number else element
    repeated = Counter(labels.values())
    return {key: name if repeated[labels[key]] > 1 else labels[key] for key, name in names.items()}


class Project:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.file = self.folder / '图谱.json'
        self.data = json.loads(self.file.read_text(encoding='utf-8')) if self.file.exists() else {
            'version': 1, 'note': '', 'views': {}, 'grains': {}, 'files': {}, 'history': []
        }
        if self.data['version'] != 1:
            raise ValueError('项目版本不兼容')
        self.baseline = deepcopy(self.data) if self.file.exists() else None
        self.staged = {}

    @property
    def dirty(self):
        return self.data != self.baseline

    def add_file(self, source, raw=None):
        source = Path(source).resolve(strict=True)
        key = uid()
        self.data['files'][key] = dict(name=source.name, origin=str(source),
                                      location=f'归档/{key}{source.suffix.lower()}')
        self.staged[key] = source.read_bytes() if raw is None else raw
        return key

    def path(self, key):
        return self.folder / self.data['files'][key]['location']

    def content(self, key):
        return self.staged[key] if key in self.staged else self.path(key).read_bytes()

    def save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        for key, content in self.staged.items():
            path = self.path(key)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        with NamedTemporaryFile(dir=self.folder, delete=False) as scratch:
            scratch.write(json.dumps(self.data, ensure_ascii=False, indent=2, allow_nan=False).encode())
        try:
            Path(scratch.name).replace(self.file)
        finally:
            Path(scratch.name).unlink(missing_ok=True)
        self.baseline = deepcopy(self.data)
        self.staged.clear()

    def package(self, destination):
        destination = Path(destination)
        if destination.resolve() == self.file.resolve() or destination.resolve() in {
            self.path(key).resolve() for key in self.data['files']
        }:
            raise ValueError('请选择项目数据之外的项目包路径')
        with NamedTemporaryFile(dir=destination.parent, delete=False) as scratch:
            temp = Path(scratch.name)
        try:
            with ZipFile(temp, 'w', ZIP_DEFLATED) as archive:
                archive.write(self.file, self.file.name)
                for key, entry in self.data['files'].items():
                    archive.write(self.path(key), entry['location'])
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def unpack(source, folder):
        folder = Path(folder)
        if any(folder.iterdir()):
            raise ValueError('请选择空文件夹')
        with ZipFile(source) as archive:
            raw = archive.read('图谱.json')
            data = json.loads(raw)
            if data['version'] != 1:
                raise ValueError('项目版本不兼容')
            for entry in data['files'].values():
                relative = Path(entry['location'])
                if len(relative.parts) != 2 or relative.parts[0] != '归档' or relative.name in ('.', '..'):
                    raise ValueError('归档路径无效')
                if not (folder / relative).resolve().is_relative_to(folder.resolve()):
                    raise ValueError('归档路径无效')
                archive.getinfo(entry['location'])
            for entry in data['files'].values():
                target = folder / entry['location']
                target.parent.mkdir(exist_ok=True)
                with archive.open(entry['location']) as stream, target.open('xb') as output:
                    shutil.copyfileobj(stream, output)
            (folder / '图谱.json').write_bytes(raw)
        return Project(folder)

    def new_grain(self):
        key = uid()
        taken = {g['name'].casefold() for g in self.data['grains'].values()}
        number = 1
        while f'g-{number:03d}' in taken:
            number += 1
        self.data['grains'][key] = dict(name=f'G-{number:03d}', phase='', mode='主物相',
                                         note='', marks={}, points={}, attachments={}, saed={})
        return key


def rows(path, raw):
    if path.lower().endswith('.xlsx'):
        from io import BytesIO
        workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
        try:
            return list(workbook.active.values)
        finally:
            workbook.close()
    for encoding in ('utf-8-sig', 'gb18030', 'utf-16'):
        try:
            from io import StringIO
            return list(csv.reader(StringIO(raw.decode(encoding))))
        except UnicodeError:
            continue
    raise ValueError('无法读取表格编码')


def composition(table):
    for index, row in enumerate(table):
        aliases = {'at.%': 'atomic fraction', 'at%': 'atomic fraction', 'atomic %': 'atomic fraction',
                   '原子百分比': 'atomic fraction', 'wt.%': 'mass fraction', 'wt%': 'mass fraction',
                   'weight %': 'mass fraction', '质量百分比': 'mass fraction', '元素': 'element'}
        headers = [aliases.get(str(value).strip().lower(), str(value).strip().lower()) for value in row]
        if {'element', 'atomic fraction', 'mass fraction'}.issubset(headers):
            return [dict(zip(headers, line)) for line in table[index + 1:]
                    if len(line) >= len(headers) and str(line[headers.index('element')]).isalpha()]
    return []


def quantify(included, masses):
    weighted = []
    for record, factor, correction in included:
        element = record['element']
        mass = float(record['net intensity']) * factor * correction
        weighted.append((element, mass, mass / masses[element]))
    total_mass = sum(row[1] for row in weighted)
    total_atomic = sum(row[2] for row in weighted)
    if total_mass <= 0 or total_atomic <= 0:
        raise ValueError('请选择有正净峰强度的元素')
    return {element: (100 * atoms / total_atomic, 100 * mass / total_mass)
            for element, mass, atoms in weighted}



