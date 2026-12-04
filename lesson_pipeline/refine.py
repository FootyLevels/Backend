"""Cleans the ball track and the feet's contact with the ground after ``analysis.analyze``.

From one camera, the reconstruction gets two things visibly wrong:

* **The ball's depth jumps.** Its distance from the camera comes from its size on screen, so a
  frame can put it a metre away from its neighbours: faster than any kick. Those frames are
  dropped, short gaps inside a shot are filled along a straight path (on the turf when both ends
  are), the track is lightly smoothed, the ball never sinks into the turf, and a shot that needed
  too many frames dropped is marked untrusted and shows no ball.
* **Planted feet slide and sink.** The body is estimated frame by frame, so a foot that is planted
  on the pitch drifts and dips below it. During each detected plant the whole body is shifted so
  the planted foot stays where it landed and its sole rests on the turf. The shift eases out over
  a few frames after the plant, and no part of the body is ever left below the turf.

It works on the analysis outputs (``analysis.json``, ``motion/`` and ``mesh.json``'s foot sets),
so it runs at the end of ``analyze`` and can also upgrade an existing analysis folder or app bundle.
Running it twice changes nothing: ``analysis.json`` records that it ran.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import numpy as np

VERSION = 1
BALL_R = 0.11
MAX_BALL_SPEED = 30.0        # m/s: faster than a hard shot; a step this fast is a depth error
MAX_FILL = 9                 # frames (0.3 s at 30 fps): longer gaps stay gaps
SHORT_RUN = 5                # a run of at most this many frames cut off by impossible jumps is dropped
UNTRUSTED_SHARE = 0.3        # a shot that loses more of its ball frames than this shows no ball
RAMP = 4                     # frames over which a foot correction eases out
MAX_SLIDE = 0.25             # m: a larger correction means the estimate is wrong, not the contact
MAX_LIFT = 0.15              # m


# --- ball ------------------------------------------------------------------------------------

def clean_ball(ball, air, shots, fps):
    """Returns (ball, air, per-shot stats). ``ball`` is a list of None or [x, y, z] per frame."""
    n = len(ball)
    b = np.array([p if p is not None else [np.nan] * 3 for p in ball], float)
    air = np.array(air, bool)
    stats = {}
    for s in shots:
        lo, hi = s['start'], s['end']
        tracked = [i for i in range(lo, hi) if not np.isnan(b[i, 0])]
        kept = set(tracked)

        def speed(i, j):
            return float(np.linalg.norm(b[j] - b[i])) * fps / abs(j - i)

        changed = True
        while changed:
            changed = False
            order = sorted(kept)
            # One-frame spikes: far from both neighbours, which agree with each other.
            for k, i in enumerate(order):
                p = order[k - 1] if k > 0 else None
                q = order[k + 1] if k + 1 < len(order) else None
                if p is not None and q is not None:
                    vin, vout, skip = speed(p, i), speed(i, q), speed(p, q)
                    if vin > MAX_BALL_SPEED and vout > MAX_BALL_SPEED and skip < max(vin, vout) / 2:
                        kept.discard(i)
                        changed = True
                        break
                elif (p is None) != (q is None):
                    other = q if p is None else p
                    if speed(i, other) > MAX_BALL_SPEED and len(order) > SHORT_RUN:
                        kept.discard(i)
                        changed = True
                        break
            if changed:
                continue
            # Short runs cut off from the rest of the track by impossible jumps.
            order = sorted(kept)
            runs, run = [], [order[0]] if order else []
            for p, q in zip(order, order[1:]):
                if speed(p, q) > MAX_BALL_SPEED:
                    runs.append(run)
                    run = []
                run.append(q)
            if run:
                runs.append(run)
            if len(runs) > 1:
                longest = max(len(r) for r in runs)
                for r in runs:
                    if len(r) <= SHORT_RUN and len(r) < longest:
                        kept.difference_update(r)
                        changed = True
        rejected = [i for i in tracked if i not in kept]
        b[rejected] = np.nan

        share = len(rejected) / len(tracked) if tracked else 0.0
        trusted = s.get('ballTrusted', True) and not (len(tracked) >= 10 and share > UNTRUSTED_SHARE)
        filled = 0
        if not trusted:
            b[lo:hi] = np.nan
        else:
            order = sorted(kept)
            for p, q in zip(order, order[1:]):
                if 1 < q - p <= MAX_FILL + 1:
                    ground = not air[p] and not air[q]
                    for i in range(p + 1, q):
                        t = (i - p) / (q - p)
                        b[i] = b[p] + (b[q] - b[p]) * t
                        if ground:
                            b[i, 1] = BALL_R
                        air[i] = not ground
                        filled += 1
            raw = b.copy()
            for i in range(lo + 1, hi - 1):
                if not np.isnan(raw[i - 1: i + 2, 0]).any():
                    smooth = raw[i - 1] * 0.25 + raw[i] * 0.5 + raw[i + 1] * 0.25
                    b[i, 0], b[i, 2] = smooth[0], smooth[2]
                    if air[i]:
                        b[i, 1] = smooth[1]
        on = ~np.isnan(b[lo:hi, 0])
        b[lo:hi, 1] = np.where(on, np.maximum(b[lo:hi, 1], BALL_R), np.nan)
        air[lo:hi] &= on
        stats[s['id']] = {'trusted': bool(trusted), 'rejected': len(rejected), 'filled': filled}
    out = [None if np.isnan(p[0]) else [round(float(x), 3) for x in p] for p in b]
    return out, air.astype(int).tolist(), stats


# --- feet ------------------------------------------------------------------------------------

def foot_tracks(pos, foot_sets, swap):
    """Per labelled foot ('left'/'right', after leg-swap correction): centre and lowest point."""
    n = len(pos)
    mesh = {side: np.array(foot_sets[side]) for side in ('left', 'right')}
    out = {}
    for side, other in (('left', 'right'), ('right', 'left')):
        centre, sole = np.zeros((n, 3)), np.zeros(n)
        for i in range(n):
            ids = mesh[other] if swap[i] else mesh[side]
            centre[i] = pos[i, ids].mean(0)
            sole[i] = pos[i, ids, 1].min()
        out[side] = (centre, sole)
    return out


def contact_correction(pos, foot_sets, plants, shots, swap):
    """Per-frame body shift that keeps each planted foot still and on the turf."""
    n = len(pos)
    feet = foot_tracks(pos, foot_sets, swap)
    total, count = np.zeros((n, 3)), np.zeros(n)
    for p in plants:
        centre, sole = feet[p['foot']]
        frames = np.arange(p['start'], p['end'] + 1)
        anchor = np.median(centre[frames[:3]][:, [0, 2]], axis=0)
        total[frames, 0] += anchor[0] - centre[frames, 0]
        total[frames, 2] += anchor[1] - centre[frames, 2]
        total[frames, 1] += -sole[frames]
        count[frames] += 1
    planted = count > 0
    corr = np.zeros((n, 3))
    corr[planted] = total[planted] / count[planted, None]
    slide = np.linalg.norm(corr[:, [0, 2]], axis=1)
    corr[:, [0, 2]] *= np.minimum(1, MAX_SLIDE / np.maximum(slide, 1e-9))[:, None]
    corr[:, 1] = np.clip(corr[:, 1], -MAX_LIFT, MAX_LIFT)

    shot = np.zeros(n, int)
    for s in shots:
        shot[s['start']:s['end']] = s['id']
    eased = corr.copy()
    for i in np.flatnonzero(~planted):
        best = None
        for d in range(1, RAMP + 1):
            for j in (i - d, i + d):
                if 0 <= j < n and planted[j] and shot[j] == shot[i]:
                    best = (d, j)
                    break
            if best:
                break
        if best:
            eased[i] = corr[best[1]] * (1 - best[0] / (RAMP + 1))
    # Smooth only the easing: a planted frame keeps its exact correction, so the foot stays put.
    smooth = eased.copy()
    for i in range(1, n - 1):
        if not planted[i] and shot[i - 1] == shot[i] == shot[i + 1]:
            smooth[i] = eased[i - 1] * 0.25 + eased[i] * 0.5 + eased[i + 1] * 0.25
    lowest = pos[:, :, 1].min(1)
    smooth[:, 1] = np.maximum(smooth[:, 1], -lowest)      # never below the turf
    return smooth


# --- measurements that depend on the cleaned ball and body -------------------------------------

def _per_shot_diff(arr, shots, fps):
    out = np.zeros_like(arr)
    for s in shots:
        a, b = s['start'], s['end']
        if b - a >= 3:
            out[a + 1:b - 1] = (arr[a + 2:b] - arr[a:b - 2]) * fps / 2
            out[a] = out[a + 1]
            out[b - 1] = out[b - 2]
    return out


def refine(analysis: dict, pos: np.ndarray, foot_sets: dict) -> tuple[dict, np.ndarray]:
    """Returns the refined analysis and body positions; inputs are left unchanged."""
    if analysis.get('refined'):
        return analysis, pos
    a = json.loads(json.dumps(analysis))
    f, fps, shots = a['frames'], a['fps'], a['shots']
    n = a['frameCount']
    pos = pos.astype(np.float64, copy=True)

    ball, air, stats = clean_ball(f['ball'], f['ballAir'], shots, fps)
    f['ball'], f['ballAir'] = ball, air
    for s in shots:
        st = stats[s['id']]
        s['ballTrusted'] = st['trusted']
        s['ballRejected'], s['ballFilled'] = st['rejected'], st['filled']

    swap = np.array(f['legSwap'], bool)
    corr = contact_correction(pos, foot_sets, a['events']['plants'], shots, swap)
    pos += corr[:, None, :]
    for key in ('com', 'left', 'right'):
        f[key] = np.round(np.array(f[key], float) + corr, 3).tolist()
    feet = foot_tracks(pos, foot_sets, swap)
    f['leftSole'] = np.round(feet['left'][1], 3).tolist()
    f['rightSole'] = np.round(feet['right'][1], 3).tolist()
    com_y = np.array(f['com'])[:, 1]
    drop = np.zeros(n)
    for s in shots:
        lo, hi = s['start'], s['end']
        drop[lo:hi] = np.clip((np.percentile(com_y[lo:hi], 85) - com_y[lo:hi]) * 100, 0, None)
    f['comDropCm'] = np.round(drop, 1).tolist()

    b = np.array([p if p is not None else [np.nan] * 3 for p in ball], float)
    speed = np.linalg.norm(_per_shot_diff(np.nan_to_num(b), shots, fps), axis=1)
    speed[np.isnan(b[:, 0])] = 0
    f['ballSpeed'] = np.round(speed, 2).tolist()
    # Touches and foot-ball gaps were measured on the full-resolution feet against the fitted ball,
    # which this light mesh can't redo as well. Keep them where the ball survived cleaning.
    gone = np.isnan(b[:, 0])
    f['gapL'] = [9.0 if gone[i] else g for i, g in enumerate(f['gapL'])]
    f['gapR'] = [9.0 if gone[i] else g for i, g in enumerate(f['gapR'])]
    a['events']['touches'] = [dict(t, ballSpeed=round(float(speed[min(t['frame'] + 2, n - 1)]), 2))
                              for t in a['events']['touches'] if not gone[t['frame']]]
    a['ballFrames'] = int((~np.isnan(b[:, 0])).sum())
    a['refined'] = {'version': VERSION, 'ballFramesRejected': sum(s['ballRejected'] for s in shots),
                    'ballFramesFilled': sum(s['ballFilled'] for s in shots),
                    'maxFootCorrectionCm': round(float(np.abs(corr).max()) * 100, 1) if n else 0.0}
    return a, pos


# --- files -----------------------------------------------------------------------------------

def _read_motion(motion: Path):
    seq = json.loads((motion / 'sequence.json').read_text())
    v, n = seq['vertexCount'], seq['frameCount']
    lo, span = np.array(seq['min'], np.float64), np.array(seq['span'], np.float64)
    pos = np.zeros((n, v, 3))
    for c in seq['chunks']:
        raw = np.frombuffer(gzip.decompress((motion / c['file']).read_bytes()), '<u2')
        pos[c['start']:c['start'] + c['count']] = lo + raw.reshape(c['count'], v, 3).astype(np.float64) * (span / 65535)
    return seq, pos


def _write_motion(motion: Path, seq: dict, pos: np.ndarray, analysis: dict):
    lo = pos.reshape(-1, 3).min(0)
    span = np.maximum(pos.reshape(-1, 3).max(0) - lo, 1e-6)
    q = np.round((pos - lo) / span * 65535).astype('<u2')
    for c in seq['chunks']:
        blob = gzip.compress(q[c['start']:c['start'] + c['count']].tobytes(), compresslevel=9)
        (motion / c['file']).write_bytes(blob)
        c['bytes'] = len(blob)
    seq['min'], seq['span'] = np.round(lo, 6).tolist(), np.round(span, 6).tolist()
    seq['validBallFrames'] = analysis['ballFrames']
    for frame, ball in zip(seq['frames'], analysis['frames']['ball']):
        frame['ball'] = ball
    (motion / 'sequence.json').write_text(json.dumps(seq, separators=(',', ':')))


def refine_folder(folder: Path) -> dict | None:
    """Refines an analysis folder or ``Lesson-<id>.bundle`` in place: ``analysis.json``,
    ``mesh.json`` and ``motion/``. Returns the summary, or None when it was already refined."""
    folder = Path(folder)
    analysis = json.loads((folder / 'analysis.json').read_text())
    if analysis.get('refined'):
        return None
    foot_sets = json.loads((folder / 'mesh.json').read_text())['footSets']
    seq, pos = _read_motion(folder / 'motion')
    if seq['frameCount'] != analysis['frameCount']:
        raise ValueError('the motion and the measurements cover different frames')
    refined, pos = refine(analysis, pos, foot_sets)
    _write_motion(folder / 'motion', seq, pos, refined)
    (folder / 'analysis.json').write_text(json.dumps(refined, separators=(',', ':')))
    return refined['refined']
