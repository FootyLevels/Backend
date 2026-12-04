"""Cleaning the ball track and the feet's contact with the turf (lesson_pipeline/refine.py)."""
import gzip
import json
from pathlib import Path

import numpy as np
import pytest

from lesson_pipeline import refine

EXAMPLES = Path(__file__).resolve().parents[1] / 'lesson_pipeline' / 'examples'
FPS = 30.0
R = refine.BALL_R


def rolling_ball(n, speed=3.0):
    """A ball rolling along x on the turf at `speed` m/s."""
    return [[round(i * speed / FPS, 3), R, 1.0] for i in range(n)]


# --- ball ------------------------------------------------------------------------------------

def test_a_one_frame_depth_spike_is_dropped_and_refilled():
    ball = rolling_ball(40)
    ball[20] = [ball[20][0], R, 3.5]                       # 2.5 m deeper for one frame
    out, air, stats = refine.clean_ball(ball, [0] * 40, [{'id': 0, 'start': 0, 'end': 40, 'ballTrusted': True}], FPS)
    assert stats[0] == {'trusted': True, 'rejected': 1, 'filled': 1}
    assert abs(out[20][2] - 1.0) < 0.01 and out[20][1] == R


def test_short_gaps_are_filled_along_the_turf_and_long_ones_stay_empty():
    ball = rolling_ball(60)
    for i in list(range(10, 15)) + list(range(30, 45)):
        ball[i] = None
    out, _, stats = refine.clean_ball(ball, [0] * 60, [{'id': 0, 'start': 0, 'end': 60}], FPS)
    assert all(out[i] is not None and out[i][1] == R for i in range(10, 15))
    assert all(out[i] is None for i in range(30, 45))
    assert stats[0]['filled'] == 5


def test_the_ball_never_sinks_into_the_turf():
    ball = rolling_ball(20)
    ball[5] = [ball[5][0], 0.02, 1.0]
    out, _, _ = refine.clean_ball(ball, [1] * 20, [{'id': 0, 'start': 0, 'end': 20}], FPS)
    assert min(p[1] for p in out) >= R


def test_a_short_run_cut_off_by_impossible_jumps_is_dropped():
    ball = rolling_ball(40)
    for i in range(18, 21):
        ball[i] = [ball[i][0], R, 4.0]
    out, _, stats = refine.clean_ball(ball, [0] * 40, [{'id': 0, 'start': 0, 'end': 40}], FPS)
    assert stats[0]['rejected'] == 3
    assert all(abs(out[i][2] - 1.0) < 0.01 for i in range(18, 21))


def test_a_shot_that_loses_too_much_of_its_ball_shows_none():
    rng = np.random.default_rng(1)
    ball = [[float(x), R, float(z)] for x, z in rng.uniform(-3, 3, (30, 2))]
    out, air, stats = refine.clean_ball(ball, [0] * 30, [{'id': 0, 'start': 0, 'end': 30}], FPS)
    assert not stats[0]['trusted']
    assert all(p is None for p in out) and not any(air)


def test_a_steady_track_is_left_alone_apart_from_smoothing():
    ball = rolling_ball(30)
    out, _, stats = refine.clean_ball(ball, [0] * 30, [{'id': 0, 'start': 0, 'end': 30}], FPS)
    assert stats[0] == {'trusted': True, 'rejected': 0, 'filled': 0}
    assert np.allclose(np.array(out), np.array(ball), atol=0.002)


def test_cleaning_never_crosses_a_cut():
    ball = rolling_ball(20) + [[5.0 + i * 0.1, R, 2.0] for i in range(20)]
    shots = [{'id': 0, 'start': 0, 'end': 20}, {'id': 1, 'start': 20, 'end': 40}]
    out, _, stats = refine.clean_ball(ball, [0] * 40, shots, FPS)
    assert stats[0]['rejected'] == stats[1]['rejected'] == 0


# --- feet ------------------------------------------------------------------------------------

FOOT_SETS = {'left': [0, 1], 'right': [2, 3]}


def walking_body(n=40):
    """Six vertices: two per foot and two for the body. The left foot is planted for frames
    10-25 but slides 1 cm a frame and sinks 5 cm, as a one-camera estimate does."""
    pos = np.zeros((n, 6, 3))
    for i in range(n):
        x = i * 0.04
        pos[i, 0] = [x, 0.0, 0.0]
        pos[i, 1] = [x + 0.2, 0.05, 0.0]
        if 10 <= i <= 25:
            pos[i, 0:2, 0] = [0.4 + (i - 10) * 0.01, 0.6 + (i - 10) * 0.01]
            pos[i, 0:2, 1] -= 0.05
        pos[i, 2] = [x, 0.2, 0.3]
        pos[i, 3] = [x + 0.2, 0.25, 0.3]
        pos[i, 4] = [x, 1.0, 0.15]
        pos[i, 5] = [x, 1.7, 0.15]
    return pos


def analysis_for(pos, plants):
    n = len(pos)
    left, right = pos[:, 0:2].mean(1), pos[:, 2:4].mean(1)
    return {'version': 1, 'fps': FPS, 'frameCount': n, 'duration': n / FPS,
            'shots': [{'id': 0, 'start': 0, 'end': n, 'ballTrusted': True}], 'ballFrames': n, 'ballDiameter': 2 * R,
            'frames': {'com': pos[:, 4:6].mean(1).tolist(), 'comDropCm': [0] * n, 'left': left.tolist(),
                       'right': right.tolist(), 'leftSole': pos[:, 0:2, 1].min(1).tolist(),
                       'rightSole': pos[:, 2:4, 1].min(1).tolist(), 'ball': rolling_ball(n),
                       'ballSpeed': [3.0] * n, 'gapL': [0.5] * n, 'gapR': [0.5] * n, 'ballAir': [0] * n,
                       'legSwap': [0] * n, 'valid': [1] * n},
            'events': {'plants': plants, 'touches': [{'frame': 12, 'foot': 'left', 'gapCm': 1.0, 'ballSpeed': 1.0}]}}


def test_a_planted_foot_stays_where_it_landed_and_on_the_turf():
    pos = walking_body()
    analysis = analysis_for(pos, [{'foot': 'left', 'start': 10, 'end': 25}])
    refined, out = refine.refine(analysis, pos, FOOT_SETS)
    foot = out[10:26, 0:2].mean(1)
    assert np.ptp(foot[:, 0]) < 0.005 and np.ptp(foot[:, 2]) < 0.005
    assert abs(out[10:26, 0:2, 1].min(1)).max() < 0.002
    assert out[:, :, 1].min() > -1e-9
    assert refined['frames']['leftSole'][15] == pytest.approx(0, abs=0.002)
    # The body moved with the foot, and the measurements moved with the body.
    assert np.allclose(np.array(refined['frames']['com'])[15], out[15, 4:6].mean(0), atol=0.002)
    assert refined['refined']['version'] == refine.VERSION


def test_corrections_ease_out_and_are_capped():
    pos = walking_body()
    pos[10:26, 0:2, 0] += np.linspace(0, 2.0, 16)[:, None]   # a 2 m slide is a bad estimate, not a plant
    analysis = analysis_for(pos, [{'foot': 'left', 'start': 10, 'end': 25}])
    _, out = refine.refine(analysis, pos, FOOT_SETS)
    shift = (out - pos)[:, 4, [0, 2]]
    assert np.linalg.norm(shift, axis=1).max() <= refine.MAX_SLIDE + 1e-6
    steps = np.linalg.norm(np.diff(shift, axis=0), axis=1)
    assert steps[26:].max() < refine.MAX_SLIDE / 2                 # no jump after the plant


def test_no_body_part_is_left_below_the_turf():
    pos = walking_body()
    pos[30:35, :, 1] -= 0.1
    analysis = analysis_for(pos, [])
    _, out = refine.refine(analysis, pos, FOOT_SETS)
    assert out[:, :, 1].min() > -1e-9


def test_touches_are_kept_unless_their_ball_was_dropped():
    pos = walking_body()
    analysis = analysis_for(pos, [])
    refined, _ = refine.refine(analysis, pos, FOOT_SETS)
    assert [t['frame'] for t in refined['events']['touches']] == [12]
    analysis['frames']['ball'] = [None] * len(pos)
    refined, _ = refine.refine(analysis, pos, FOOT_SETS)
    assert refined['events']['touches'] == [] and refined['frames']['gapL'][12] == 9.0


def test_refining_twice_changes_nothing():
    pos = walking_body()
    analysis = analysis_for(pos, [{'foot': 'left', 'start': 10, 'end': 25}])
    once, out = refine.refine(analysis, pos, FOOT_SETS)
    twice, out2 = refine.refine(once, out, FOOT_SETS)
    assert twice == once and np.array_equal(out2, out)
    assert 'refined' not in analysis                               # the input is left alone


# --- files -----------------------------------------------------------------------------------

def write_folder(folder, pos, analysis):
    (folder / 'motion').mkdir(parents=True)
    lo = pos.reshape(-1, 3).min(0)
    span = np.maximum(pos.reshape(-1, 3).max(0) - lo, 1e-6)
    q = np.round((pos - lo) / span * 65535).astype('<u2')
    (folder / 'motion' / 'body-000000.bin.gz').write_bytes(gzip.compress(q.tobytes()))
    n, v = pos.shape[:2]
    (folder / 'motion' / 'sequence.json').write_text(json.dumps({
        'vertexCount': v, 'frameCount': n, 'min': lo.tolist(), 'span': span.tolist(), 'fps': FPS,
        'chunks': [{'start': 0, 'count': n, 'file': 'body-000000.bin.gz', 'bytes': 0}],
        'frames': [{'index': i, 'ball': analysis['frames']['ball'][i]} for i in range(n)], 'validBallFrames': n}))
    (folder / 'mesh.json').write_text(json.dumps({'vertexCount': v, 'footSets': FOOT_SETS}))
    (folder / 'analysis.json').write_text(json.dumps(analysis))


def test_a_folder_is_refined_in_place_once(tmp_path):
    pos = walking_body()
    analysis = analysis_for(pos, [{'foot': 'left', 'start': 10, 'end': 25}])
    analysis['frames']['ball'][20] = [analysis['frames']['ball'][20][0], R, 4.0]
    write_folder(tmp_path, pos, analysis)
    summary = refine.refine_folder(tmp_path)
    assert summary['ballFramesRejected'] == 1
    seq, stored = refine._read_motion(tmp_path / 'motion')
    _, expected = refine.refine(analysis, pos, FOOT_SETS)
    assert np.abs(stored - expected).max() < 0.001
    assert seq['frames'][20]['ball'][2] == pytest.approx(1.0, abs=0.01)
    assert refine.refine_folder(tmp_path) is None


def test_mismatched_motion_is_refused(tmp_path):
    pos = walking_body()
    analysis = analysis_for(pos, [])
    analysis['frameCount'] = 10
    write_folder(tmp_path, pos, analysis)
    with pytest.raises(ValueError):
        refine.refine_folder(tmp_path)


@pytest.mark.parametrize('name', ['chop-and-spin', 'hocus-pocus', 'skill-ladder', 'three-1v1-moves', 'three-levels'])
def test_shipped_examples_are_refined(name):
    analysis = json.loads((EXAMPLES / name / 'analysis.json').read_text())
    assert analysis['refined']['version'] == refine.VERSION
    frames = analysis['frames']
    soles = []
    for plant in analysis['events']['plants']:
        soles += frames['leftSole' if plant['foot'] == 'left' else 'rightSole'][plant['start']:plant['end'] + 1]
    # With both feet planted at different heights (a heel lifting), one sole can sit a little up.
    assert np.median(np.abs(soles)) < 0.005 and max(abs(s) for s in soles) < 0.06
    balls = [b for b in frames['ball'] if b is not None]
    assert all(b[1] >= R - 1e-3 for b in balls)
