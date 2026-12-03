"""The categories lessons are browsed by, and the checks for a lesson's ``catalog`` block.

``catalog/taxonomy.json`` is the one list of roles, positions, game moments, techniques, levels,
setups and durations; the app reads the same file to draw its shelves and filter chips.
``catalog/collections.json`` groups lessons into ordered sets and ``catalog/stubs.json`` lists
planned lessons shown as "coming soon".

Two levels of checking:

* ``check_catalog`` looks at one lesson's block: every id it names exists, the game moment and
  techniques belong to the lesson's role. ``validate`` runs it on every lesson that has a block.
* ``check_library`` looks at a set of lessons together: ids are unique, ``prerequisites`` and
  ``counters`` point at lessons that exist, prerequisites never loop, and collections hold real
  lessons. A reference to a missing lesson is a warning (the lesson may not be written yet) unless
  ``strict``; a prerequisite loop is always an error, because the app could not order the path.
"""
from __future__ import annotations

import json
import re
import shutil
from functools import lru_cache
from pathlib import Path

SLUG = re.compile(r'^[a-z0-9][a-z0-9-]{0,40}$')

FOLDER = Path(__file__).resolve().parent / 'catalog'
MAX_MINUTES = 120
# The keys of the schema's `$defs/catalog`; kept here so `validate` needs no jsonschema.
KEYS = {'role', 'moment', 'level', 'positions', 'techniques', 'setup', 'minutes', 'prerequisites',
        'counters', 'featured'}


def _read(name: str) -> dict:
    return json.loads((FOLDER / name).read_text())


@lru_cache(maxsize=1)
def taxonomy() -> dict:
    return _read('taxonomy.json')


def collections() -> list[dict]:
    return _read('collections.json')['collections']


def stubs() -> list[dict]:
    return _read('stubs.json')['stubs']


def _ids(items, key='id') -> list:
    return [item[key] for item in items]


def check_taxonomy(tax: dict | None = None) -> list[str]:
    """The taxonomy file itself: unique ids, and every role it refers to exists."""
    tax = tax or taxonomy()
    errors = []
    roles = set(_ids(tax['roles']))
    for group in ('roles', 'positions', 'moments', 'techniques', 'setups', 'durations'):
        ids = _ids(tax[group])
        if len(ids) != len(set(ids)):
            errors.append(f'taxonomy {group}: ids must be unique')
    for moment in tax['moments']:
        if moment['role'] not in roles:
            errors.append(f'taxonomy moment {moment["id"]!r}: unknown role {moment["role"]!r}')
    for technique in tax['techniques']:
        if not technique['roles'] or not set(technique['roles']) <= roles:
            errors.append(f'taxonomy technique {technique["id"]!r}: roles must be known roles')
    for role in roles:
        if not any(m['role'] == role for m in tax['moments']):
            errors.append(f'taxonomy role {role!r}: has no game moments')
    if _ids(tax['levels'], 'value') != list(range(1, len(tax['levels']) + 1)):
        errors.append('taxonomy levels: values must run 1, 2, 3, … in order')
    # Durations cover every whole minute from 1 to MAX_MINUTES exactly once.
    for minutes in range(1, MAX_MINUTES + 1):
        if len([d for d in tax['durations'] if _in_duration(minutes, d)]) != 1:
            errors.append(f'taxonomy durations: {minutes} min must fall in exactly one duration')
            break
    return errors


def _in_duration(minutes: int, duration: dict) -> bool:
    return duration.get('minMinutes', 0) <= minutes <= duration.get('maxMinutes', MAX_MINUTES)


def duration_of(minutes: int, tax: dict | None = None) -> str:
    """The duration bucket id for a lesson's ``minutes``."""
    return next(d['id'] for d in (tax or taxonomy())['durations'] if _in_duration(minutes, d))


def check_catalog(catalog, lesson_id: str | None = None, tax: dict | None = None) -> list[str]:
    """Errors in one ``catalog`` block. The JSON schema checks its shape; this checks the ids."""
    tax = tax or taxonomy()
    if not isinstance(catalog, dict):
        return ['catalog: must be an object']
    errors = []
    err = errors.append
    for key in sorted(set(catalog) - KEYS):
        err(f'catalog.{key}: not a catalog field')
    role = catalog.get('role') if isinstance(catalog.get('role'), str) else None
    roles = {r['id'] for r in tax['roles']}
    if role not in roles:
        err(f'catalog.role: must be one of {sorted(roles)}')
    moments = {m['id']: m for m in tax['moments']}
    moment = catalog.get('moment') if isinstance(catalog.get('moment'), str) else None
    if moment not in moments:
        err(f'catalog.moment: unknown game moment {moment!r}')
    elif role in roles and moments[moment]['role'] != role:
        err(f'catalog.moment: {moment!r} is a {moments[moment]["role"]} moment, not {role}')
    levels = {lv['value'] for lv in tax['levels']}
    level = catalog.get('level')
    if type(level) is not int or level not in levels:
        err(f'catalog.level: must be one of {sorted(levels)}')

    def known(key, allowed):
        values = catalog.get(key, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            err(f'catalog.{key}: must be a list of ids')
            return []
        if len(values) != len(set(values)):
            err(f'catalog.{key}: must not repeat an id')
        for value in values:
            if value not in allowed:
                err(f'catalog.{key}: unknown id {value!r}')
        return values

    known('positions', {p['id'] for p in tax['positions']})
    known('setup', {s['id'] for s in tax['setups']})
    techniques = {t['id']: t for t in tax['techniques']}
    for value in known('techniques', techniques):
        if value in techniques and role in roles and role not in techniques[value]['roles']:
            err(f'catalog.techniques: {value!r} is not a {role} technique')
    minutes = catalog.get('minutes')
    if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, int)
                                or not 1 <= minutes <= MAX_MINUTES):
        err(f'catalog.minutes: must be a whole number from 1 to {MAX_MINUTES}')
    if 'featured' in catalog and not isinstance(catalog['featured'], bool):
        err('catalog.featured: must be true or false')
    for key in ('prerequisites', 'counters'):
        values = catalog.get(key, [])
        if not isinstance(values, list) or not all(isinstance(v, str) and SLUG.fullmatch(v) for v in values):
            err(f'catalog.{key}: must be a list of lesson ids')
        elif lesson_id is not None and lesson_id in values:
            err(f'catalog.{key}: a lesson cannot name itself')
        elif len(values) != len(set(values)):
            err(f'catalog.{key}: must not repeat an id')
    return errors


def check_library(lessons: dict, *, collection_list: list | None = None, stub_list: list | None = None,
                  strict: bool = False, tax: dict | None = None) -> tuple[list[str], list[str]]:
    """Check lessons together. ``lessons`` maps a lesson id to its ``catalog`` block, or to None
    for a lesson without one (it appears only under All lessons and is otherwise ignored)."""
    tax = tax or taxonomy()
    collection_list = collections() if collection_list is None else collection_list
    stub_list = stubs() if stub_list is None else stub_list
    errors, warnings = [], []
    missing = errors.append if strict else warnings.append

    stub_ids = [s['id'] for s in stub_list]
    for stub_id in sorted({i for i in stub_ids if stub_ids.count(i) > 1}):
        errors.append(f'stub {stub_id!r}: id is used twice')
    for stub_id in sorted(set(stub_ids) & set(lessons)):
        errors.append(f'stub {stub_id!r}: a lesson with this id has shipped; remove the stub')
    entries = {**{s['id']: s.get('catalog') for s in stub_list}, **lessons}
    is_stub = set(stub_ids) - set(lessons)
    for stub in stub_list:
        if not isinstance(stub.get('catalog'), dict) or not stub.get('title'):
            errors.append(f'stub {stub["id"]!r}: needs a title and a catalog block')

    for lesson_id, catalog in entries.items():
        if catalog is None:
            continue
        where = f'{"stub" if lesson_id in is_stub else "lesson"} {lesson_id!r}'
        found = check_catalog(catalog, lesson_id, tax)
        errors.extend(f'{where}: {e}' for e in found)
        if found:
            continue                                     # its references can't be trusted
        for prerequisite in catalog.get('prerequisites') or []:
            if prerequisite not in entries:
                missing(f'{where}: prerequisite {prerequisite!r} is not a lesson')
            elif prerequisite in is_stub and lesson_id not in is_stub:
                missing(f'{where}: prerequisite {prerequisite!r} has not shipped yet')
        for counter in catalog.get('counters') or []:
            if counter not in entries:
                missing(f'{where}: counter {counter!r} is not a lesson')
                continue
            other = entries[counter]
            if not isinstance(other, dict):
                continue
            if other.get('role') == catalog.get('role'):
                errors.append(f'{where}: counter {counter!r} must be a lesson for another role')
            elif lesson_id not in (other.get('counters') or []):
                warnings.append(f'{where}: {counter!r} does not list it back in its counters')

    for loop in _prerequisite_loops(entries):
        errors.append(f'prerequisites loop: {" → ".join(loop)}')

    roles = {r['id'] for r in tax['roles']}
    collection_ids = [c.get('id') for c in collection_list]
    for collection in collection_list:
        where = f'collection {collection.get("id")!r}'
        if collection_ids.count(collection.get('id')) > 1:
            errors.append(f'{where}: id is used twice')
        if not collection.get('title'):
            errors.append(f'{where}: needs a title')
        if collection.get('role') not in roles:
            errors.append(f'{where}: role must be one of {sorted(roles)}')
        members = collection.get('lessonIds') or []
        if len(members) < 2 or len(members) != len(set(members)):
            errors.append(f'{where}: lessonIds must name two or more different lessons')
        for member in members:
            if member not in lessons:
                missing(f'{where}: {member!r} is not a lesson')
            elif isinstance(lessons[member], dict) and lessons[member].get('role') != collection.get('role'):
                warnings.append(f'{where}: {member!r} is a {lessons[member].get("role")} lesson')
        if collection.get('cover') is not None and collection['cover'] not in members:
            errors.append(f'{where}: cover must be one of its lessonIds')
    return errors, warnings


def _prerequisite_loops(entries: dict) -> list[list[str]]:
    """Each prerequisite cycle once, as the ids along it with the first repeated at the end."""
    def prerequisites(catalog):
        values = catalog.get('prerequisites') if isinstance(catalog, dict) else None
        return [p for p in values if isinstance(p, str) and p in entries] if isinstance(values, list) else []
    graph = {i: prerequisites(c) for i, c in entries.items()}
    state, loops, path = {}, [], []

    def visit(node):
        state[node] = 'open'
        path.append(node)
        for nxt in graph[node]:
            if state.get(nxt) == 'open':
                loops.append(path[path.index(nxt):] + [nxt])
            elif nxt not in state:
                visit(nxt)
        path.pop()
        state[node] = 'done'

    for node in sorted(graph):
        if node not in state:
            visit(node)
    return loops


def library_catalogs(folder: Path) -> dict:
    """``{lesson id: catalog or None}`` for every lesson in ``folder``: app bundles
    (``Lesson-<id>.bundle/lesson.json``) or work folders (``<name>/lesson.json``)."""
    out = {}
    for path in sorted(Path(folder).glob('*/lesson.json')):
        lesson = json.loads(path.read_text())
        if lesson['id'] in out:
            raise ValueError(f'two lessons in {folder} have the id {lesson["id"]!r}')
        out[lesson['id']] = lesson.get('catalog')
    return out


def sync_app(frontend: Path) -> Path:
    """Copy the catalog files into the iOS app's ``SampleData/LessonCatalog.bundle``, which the
    app reads at launch, so the app browses lessons by the same categories the pipeline checks."""
    app_folder = Path(frontend) / 'FootyLevels-Frontend'
    if not app_folder.is_dir():
        raise ValueError(f'{frontend} is not the Frontend repository (no FootyLevels-Frontend folder)')
    dest = app_folder / 'SampleData' / 'LessonCatalog.bundle'
    dest.mkdir(parents=True, exist_ok=True)
    for source in sorted(FOLDER.glob('*.json')):
        shutil.copyfile(source, dest / source.name)
    return dest
