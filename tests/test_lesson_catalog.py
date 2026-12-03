"""Learn tab categories: the taxonomy file, one lesson's catalog block and a library of lessons."""
import copy
import json
from pathlib import Path

import pytest

from lesson_pipeline import cli, experiment_prompts, passes, prompting, taxonomy
from lesson_pipeline.validate import validate

EXAMPLES = Path(__file__).resolve().parents[1] / 'lesson_pipeline' / 'examples'
SCHEMA = Path(__file__).resolve().parents[1] / 'lesson_pipeline' / 'schema' / 'lesson.schema.json'
CHOP = {'role': 'attack', 'moment': 'beat-your-man', 'level': 2, 'positions': ['winger', 'striker'],
        'techniques': ['chop', 'turn'], 'setup': ['solo', 'partner'], 'minutes': 8,
        'counters': ['jockey-inside'], 'featured': True}
JOCKEY = {'role': 'defend', 'moment': 'jockey', 'level': 2, 'techniques': ['footwork', 'body-shape'],
          'counters': ['chop']}


# --- The shipped files -------------------------------------------------------------------------
def test_shipped_taxonomy_is_consistent():
    assert taxonomy.check_taxonomy() == []


def test_every_role_has_shelves_and_levels_run_one_to_five():
    tax = taxonomy.taxonomy()
    assert [r['id'] for r in tax['roles']] == ['attack', 'defend', 'keep']
    assert [lv['value'] for lv in tax['levels']] == [1, 2, 3, 4, 5]


def test_shipped_collections_and_stubs_check_against_the_examples():
    assert taxonomy.check_library(taxonomy.library_catalogs(EXAMPLES), strict=True) == ([], [])


def test_every_example_lesson_is_catalogued_and_keeps_it_when_resolved():
    # The build writes the resolved lesson into the app bundle, so the block must survive it.
    for folder in (path for path in EXAMPLES.iterdir() if path.is_dir()):
        authored = json.loads((folder / 'lesson.json').read_text())
        resolved = json.loads((folder / 'lesson.resolved.json').read_text())
        assert authored.get('catalog'), f'{folder.name} has no catalog block'
        assert taxonomy.check_catalog(authored['catalog'], authored['id']) == []
        assert resolved['catalog'] == authored['catalog']


def test_sync_app_copies_the_catalog_into_the_frontend(tmp_path):
    with pytest.raises(ValueError):
        taxonomy.sync_app(tmp_path)
    (tmp_path / 'FootyLevels-Frontend').mkdir()
    dest = taxonomy.sync_app(tmp_path)
    assert dest == tmp_path / 'FootyLevels-Frontend' / 'SampleData' / 'LessonCatalog.bundle'
    for name in ('taxonomy.json', 'collections.json', 'stubs.json'):
        assert (dest / name).read_bytes() == (taxonomy.FOLDER / name).read_bytes()


def test_schema_and_checker_agree_on_the_catalog_fields():
    schema = json.loads(SCHEMA.read_text())
    assert set(schema['$defs']['catalog']['properties']) == taxonomy.KEYS


@pytest.mark.parametrize('minutes, bucket', [(1, 'quick'), (4, 'quick'), (5, 'session'), (10, 'session'),
                                             (11, 'long'), (120, 'long')])
def test_minutes_fall_in_one_duration(minutes, bucket):
    assert taxonomy.duration_of(minutes) == bucket


@pytest.mark.parametrize('broken, message', [
    (lambda t: t['moments'].append({**t['moments'][0]}), 'unique'),
    (lambda t: t['moments'][0].update(role='midfield'), 'unknown role'),
    (lambda t: t['techniques'][0].update(roles=[]), 'roles must be known'),
    (lambda t: t.update(moments=[m for m in t['moments'] if m['role'] != 'keep']), 'no game moments'),
    (lambda t: t['levels'].pop(1), 'levels'),
    (lambda t: t['durations'].pop(1), 'durations'),
])
def test_broken_taxonomy_is_reported(broken, message):
    tax = copy.deepcopy(taxonomy.taxonomy())
    broken(tax)
    assert any(message in e for e in taxonomy.check_taxonomy(tax))


# --- One catalog block -------------------------------------------------------------------------
def test_a_complete_block_passes():
    assert taxonomy.check_catalog(CHOP, 'chop') == []
    assert taxonomy.check_catalog({'role': 'keep', 'moment': 'shot-stopping', 'level': 1}) == []


@pytest.mark.parametrize('change, message', [
    ({'moment': 'jockey'}, 'is a defend moment, not attack'),
    ({'role': 'midfield'}, 'catalog.role'),
    ({'moment': 'rabona'}, 'unknown game moment'),
    ({'level': 6}, 'catalog.level'),
    ({'level': True}, 'catalog.level'),
    ({'level': '2'}, 'catalog.level'),
    ({'positions': ['sweeper']}, "unknown id 'sweeper'"),
    ({'positions': ['winger', 'winger']}, 'must not repeat'),
    ({'techniques': ['slide']}, 'is not a attack technique'),
    ({'setup': ['gym']}, "unknown id 'gym'"),
    ({'setup': 'solo'}, 'must be a list of ids'),
    ({'techniques': [{'id': 'chop'}]}, 'must be a list of ids'),
    ({'minutes': 0}, 'catalog.minutes'),
    ({'minutes': 7.5}, 'catalog.minutes'),
    ({'featured': 'yes'}, 'catalog.featured'),
    ({'prerequisites': ['chop']}, 'cannot name itself'),
    ({'counters': ['Not A Slug']}, 'list of lesson ids'),
    ({'difficulty': 'easy'}, 'not a catalog field'),
])
def test_a_wrong_field_is_reported(change, message):
    errors = taxonomy.check_catalog({**CHOP, **change}, 'chop')
    assert any(message in e for e in errors), errors


@pytest.mark.parametrize('field', ['role', 'moment', 'level'])
def test_role_moment_and_level_are_required(field):
    catalog = {k: v for k, v in CHOP.items() if k != field}
    assert taxonomy.check_catalog(catalog)


@pytest.mark.parametrize('value', [None, [], 'attack', {'role': ['attack'], 'moment': ['x'], 'level': [2]}])
def test_odd_values_are_reported_not_raised(value):
    assert taxonomy.check_catalog(value)


# --- A library of lessons ----------------------------------------------------------------------
def library(**extra):
    return {'chop': dict(CHOP), 'jockey-inside': dict(JOCKEY), **extra}


def test_a_matching_attack_and_defend_pair_passes():
    lessons = library()
    lessons['jockey-inside']['counters'] = ['chop']
    assert taxonomy.check_library(lessons, collection_list=[], stub_list=[], strict=True) == ([], [])


def test_missing_references_warn_unless_strict():
    lessons = library(spin={'role': 'attack', 'moment': 'turn-away', 'level': 3, 'prerequisites': ['drag-back']})
    errors, warnings = taxonomy.check_library(lessons, collection_list=[], stub_list=[])
    assert errors == [] and any("'drag-back' is not a lesson" in w for w in warnings)
    errors, _ = taxonomy.check_library(lessons, collection_list=[], stub_list=[], strict=True)
    assert any("'drag-back' is not a lesson" in e for e in errors)


def test_a_prerequisite_loop_is_always_an_error():
    lessons = library(
        a={'role': 'attack', 'moment': 'turn-away', 'level': 1, 'prerequisites': ['b']},
        b={'role': 'attack', 'moment': 'turn-away', 'level': 2, 'prerequisites': ['c']},
        c={'role': 'attack', 'moment': 'turn-away', 'level': 3, 'prerequisites': ['a']},
    )
    errors, _ = taxonomy.check_library(lessons, collection_list=[], stub_list=[])
    assert errors == ['prerequisites loop: a → b → c → a']


def test_counters_must_be_another_role_and_should_point_back():
    lessons = library(spin={'role': 'attack', 'moment': 'turn-away', 'level': 3, 'counters': ['chop']})
    errors, warnings = taxonomy.check_library(lessons, collection_list=[], stub_list=[])
    assert any("counter 'chop' must be a lesson for another role" in e for e in errors)
    lessons = library()
    lessons['jockey-inside']['counters'] = []
    errors, warnings = taxonomy.check_library(lessons, collection_list=[], stub_list=[])
    assert errors == [] and any('does not list it back' in w for w in warnings)


def test_lessons_without_a_block_are_left_alone():
    lessons = {'old-lesson': None, **library()}
    lessons['chop']['prerequisites'] = ['old-lesson']
    assert taxonomy.check_library(lessons, collection_list=[], stub_list=[], strict=True) == ([], [])


def test_an_invalid_block_does_not_also_raise_on_its_references():
    lessons = library(bad={'role': 'attack', 'moment': 'turn-away', 'level': 1, 'prerequisites': [{'x': 1}]})
    errors, _ = taxonomy.check_library(lessons, collection_list=[], stub_list=[])
    assert any("lesson 'bad'" in e for e in errors)


def test_stubs_count_as_lessons_but_not_as_shipped_prerequisites():
    stub = {'id': 'block-the-cross', 'title': 'Block the cross',
            'catalog': {'role': 'defend', 'moment': 'aerial', 'level': 3, 'prerequisites': ['jockey-inside']}}
    lessons = library()
    lessons['chop']['prerequisites'] = ['block-the-cross']
    errors, warnings = taxonomy.check_library(lessons, collection_list=[], stub_list=[stub])
    assert errors == [] and any('has not shipped yet' in w for w in warnings)
    errors, _ = taxonomy.check_library({'block-the-cross': None, **library()}, collection_list=[], stub_list=[stub])
    assert any('remove the stub' in e for e in errors)
    errors, _ = taxonomy.check_library(library(), collection_list=[], stub_list=[{'id': 'x', 'title': 'X'}])
    assert any('needs a title and a catalog block' in e for e in errors)


@pytest.mark.parametrize('collection, message', [
    ({'id': 'set', 'title': 'Set', 'role': 'attack', 'lessonIds': ['chop']}, 'two or more'),
    ({'id': 'set', 'title': 'Set', 'role': 'attack', 'lessonIds': ['chop', 'chop']}, 'two or more'),
    ({'id': 'set', 'title': 'Set', 'role': 'midfield', 'lessonIds': ['chop', 'jockey-inside']}, 'role must be'),
    ({'id': 'set', 'role': 'attack', 'lessonIds': ['chop', 'jockey-inside']}, 'needs a title'),
    ({'id': 'set', 'title': 'Set', 'role': 'attack', 'lessonIds': ['chop', 'jockey-inside'], 'cover': 'spin'}, 'cover'),
])
def test_collection_errors(collection, message):
    errors, _ = taxonomy.check_library(library(), collection_list=[collection], stub_list=[])
    assert any(message in e for e in errors), errors


def test_collection_members_should_share_its_role():
    collection = {'id': 'set', 'title': 'Set', 'role': 'attack', 'lessonIds': ['chop', 'jockey-inside'], 'cover': 'chop'}
    errors, warnings = taxonomy.check_library(library(), collection_list=[collection], stub_list=[])
    assert errors == [] and any("'jockey-inside' is a defend lesson" in w for w in warnings)


# --- Where the checks run ----------------------------------------------------------------------
def test_validate_reports_a_bad_catalog_block():
    folder = EXAMPLES / 'chop-and-spin'
    lesson = json.loads((folder / 'lesson.json').read_text())
    analysis = json.loads((folder / 'analysis.json').read_text())
    baseline = validate(lesson, analysis)[0]
    lesson['catalog'] = {**CHOP, 'moment': 'jockey'}
    assert validate(lesson, analysis)[0] == baseline + ['catalog.moment: \'jockey\' is a defend moment, not attack']
    lesson['catalog'] = CHOP
    assert validate(lesson, analysis)[0] == baseline


def test_full_schema_accepts_a_catalog_and_rejects_unknown_fields():
    jsonschema = pytest.importorskip('jsonschema')
    lesson = json.loads((EXAMPLES / 'chop-and-spin' / 'lesson.json').read_text())
    validator = jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text()))
    lesson['catalog'] = CHOP
    assert not list(validator.iter_errors(lesson))
    lesson['catalog'] = {**CHOP, 'difficulty': 'easy'}
    assert list(validator.iter_errors(lesson))


def test_model_facing_schemas_leave_the_catalog_out():
    for schema in (prompting.lesson_schema(), prompting.authored_schema(), experiment_prompts.shared_schema()):
        assert 'catalog' not in schema['properties']
        assert 'catalog' not in json.dumps(schema['$defs'])


def test_grounded_teach_cannot_set_a_catalog():
    lesson = {'catalog': CHOP, 'skills': []}
    passes.fix_to_timeline(lesson, 'chop', [])
    assert 'catalog' not in lesson


def test_catalog_command(tmp_path, capsys):
    for lesson_id, catalog in (('chop', {**CHOP, 'counters': []}), ('cover-inside', {**JOCKEY, 'counters': []}),
                               ('old', None)):
        folder = tmp_path / f'Lesson-{lesson_id}.bundle'
        folder.mkdir()
        document = {'id': lesson_id, **({'catalog': catalog} if catalog else {})}
        (folder / 'lesson.json').write_text(json.dumps(document))
    assert cli.main(['catalog', '--lessons', str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert 'only under All lessons): old' in out and '3 lesson(s), 0 error(s)' in out
    bad = json.loads((tmp_path / 'Lesson-chop.bundle' / 'lesson.json').read_text())
    bad['catalog']['prerequisites'] = ['missing']
    (tmp_path / 'Lesson-chop.bundle' / 'lesson.json').write_text(json.dumps(bad))
    assert cli.main(['catalog', '--lessons', str(tmp_path)]) == 0
    assert cli.main(['catalog', '--lessons', str(tmp_path), '--strict']) == 1
