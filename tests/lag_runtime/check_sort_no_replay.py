"""Offline regression: sort() must not replay a failed GOP after a data-loss jump.

Feeds two connection segments through flv_ops.process(sort_tags=True): the
second segment's timestamps jump forward beyond the fix() delta limit so fix()
raises EOFError, then the same connection is retried with an FlvHeader. sort()
must clear its GOP buffer before emitting so failed tags are not replayed on
the next FlvHeader / avc_end_sequence (which used to cause an endless reconnect
loop).

By default the segments are built from tmp/lag_runtime/live_fixture.flv
(generate it with make_flv_fixture.py). Two captured FLV files can be passed
instead: python check_sort_no_replay.py <conn1.flv> <conn2.flv>
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, 'src')
if os.path.isdir(SRC):
    sys.path.insert(0, SRC)

import blrec.setting  # noqa: F401,E402  avoid circular import
from loguru import logger  # noqa: E402
from reactivex.subject import Subject  # noqa: E402

logger.remove()
logger.add(sys.stderr, level='ERROR')

from blrec.flv import operators as flv_ops  # noqa: E402
from blrec.flv.common import create_avc_end_sequence_tag  # noqa: E402
from blrec.flv.io import FlvReader  # noqa: E402
from blrec.flv.models import (  # noqa: E402
    FlvHeader,
    FlvTag,
    ScriptTag,
    VideoTag,
)

WORK = os.path.join(ROOT, 'tmp', 'lag_runtime')
DEFAULT_FIXTURE = os.path.join(WORK, 'live_fixture.flv')
SYNTHETIC_CUT_MS = 8000
SYNTHETIC_TAIL_MS = 25000
SYNTHETIC_JUMP_MS = 20000


def load(path):
    items = []
    with open(path, 'rb') as f:
        reader = FlvReader(f, backup_timestamp=True)
        items.append(reader.read_header())
        while True:
            try:
                items.append(reader.read_tag())
            except EOFError:
                break
    return items


def synthetic_segments(fixture):
    items = load(fixture)
    header, tags = items[0], items[1:]
    conn1 = [header] + [t for t in tags if t.timestamp <= SYNTHETIC_CUT_MS]
    conn2 = [header] + [
        t.evolve(timestamp=t.timestamp + SYNTHETIC_JUMP_MS)
        for t in tags
        if t.timestamp <= SYNTHETIC_TAIL_MS
    ]
    return conn1, conn2


def main() -> int:
    if len(sys.argv) == 3:
        conn1, conn2 = load(sys.argv[1]), load(sys.argv[2])
    else:
        if not os.path.exists(DEFAULT_FIXTURE):
            raise SystemExit(
                f'fixture not found: {DEFAULT_FIXTURE}; run make_flv_fixture.py first'
            )
        conn1, conn2 = synthetic_segments(DEFAULT_FIXTURE)

    v1 = [t for t in conn1 if isinstance(t, VideoTag)]
    v2 = [t for t in conn2 if isinstance(t, VideoTag)]
    jump = v2[0].timestamp - v1[-1].timestamp if v1 and v2 else None
    print(
        'conn1 video',
        len(v1),
        v1[0].timestamp if v1 else None,
        '->',
        v1[-1].timestamp if v1 else None,
    )
    print(
        'conn2 video',
        len(v2),
        v2[0].timestamp if v2 else None,
        '->',
        v2[-1].timestamp if v2 else None,
        'jump',
        jump,
    )

    subject = Subject()
    outputs = []
    errors = []
    subject.pipe(flv_ops.process(sort_tags=True)).subscribe(
        on_next=outputs.append, on_error=errors.append
    )

    eof_hits = []

    def feed(items, phase):
        for it in items:
            try:
                subject.on_next(it)
            except EOFError:
                eof_hits.append(
                    (phase, type(it).__name__, getattr(it, 'timestamp', None))
                )
                if len(eof_hits) > 5:
                    return False
        return True

    # connection 1, then same-connection tags of connection 2 WITHOUT header -> timestamp jump
    ok1 = feed(conn1, 'phase1_conn1')
    ok2 = feed(conn2[1:], 'phase1_conn2_no_header')

    # parse finally: emit avc end sequence tag after the exception
    last_tag = v1[-1]
    end_tag = create_avc_end_sequence_tag(
        offset=last_tag.next_tag_offset, timestamp=last_tag.timestamp
    )
    try:
        subject.on_next(end_tag)
    except EOFError:
        eof_hits.append(('phase1_end_seq', 'AvcEndSequence', None))

    n_after_err = len(outputs)
    # retry reconnect: a fresh connection with header from the start
    ok3 = feed(conn2, 'phase2_retry_conn2')

    outputs_after_retry = len(outputs) - n_after_err
    summary = {
        'eof_hits': eof_hits,
        'errors': [repr(e)[:100] for e in errors],
        'outputs_total': len(outputs),
        'outputs_after_retry': outputs_after_retry,
        'ok': [ok1, ok2, ok3],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))

    tags = [o for o in outputs if isinstance(o, ScriptTag) and b'onJoinPoint' in o.body]
    print(
        'join_points:',
        len(tags),
        'headers_out:',
        sum(1 for o in outputs if isinstance(o, FlvHeader)),
    )
    vout = [
        o.timestamp
        for o in outputs
        if isinstance(o, VideoTag) and not o.is_avc_header()
    ]
    print('out video tags:', len(vout), 'first', vout[:3], 'last', vout[-3:])
    gaps = [
        (vout[i], vout[i + 1], vout[i + 1] - vout[i])
        for i in range(len(vout) - 1)
        if vout[i + 1] - vout[i] > 500
    ]
    print('video gaps >500ms:', gaps[:10])

    passed = (
        len(eof_hits) == 1
        and eof_hits[0][0] == 'phase1_conn2_no_header'
        and all([ok1, ok2, ok3])
        and outputs_after_retry > 0
        and not errors
    )
    print('PASS' if passed else 'FAIL')
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
