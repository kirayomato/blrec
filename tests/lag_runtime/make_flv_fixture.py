"""Generate the local FLV fixture used by the lag runtime tests.

Writes tmp/lag_runtime/live_fixture.flv (45s, 320x240@10fps H.264 + AAC).
Refuses to overwrite an existing file unless --force is passed.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_OUTPUT = os.path.join(ROOT, 'tmp', 'lag_runtime', 'live_fixture.flv')

DURATION = 45.0
FPS = 10
GOP_SECONDS = 2


def make_fixture(output: str, *, force: bool = False) -> None:
    if not force and os.path.exists(output):
        raise SystemExit(f'{output} already exists; pass --force to overwrite')
    ffmpeg = os.environ.get('FFMPEG') or shutil.which('ffmpeg')
    if not ffmpeg:
        raise SystemExit('ffmpeg not found; install it or set FFMPEG to its path')
    out_dir = os.path.dirname(output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    gop = FPS * GOP_SECONDS
    cmd = [
        ffmpeg,
        '-y',
        '-hide_banner',
        '-loglevel',
        'error',
        '-f',
        'lavfi',
        '-i',
        f'testsrc=size=320x240:rate={FPS}',
        '-f',
        'lavfi',
        '-i',
        'sine=frequency=440:sample_rate=44100',
        '-t',
        str(DURATION),
        '-c:v',
        'libx264',
        '-preset',
        'ultrafast',
        '-pix_fmt',
        'yuv420p',
        '-g',
        str(gop),
        '-keyint_min',
        str(gop),
        '-sc_threshold',
        '0',
        '-c:a',
        'aac',
        '-b:a',
        '64k',
        '-f',
        'flv',
        output,
    ]
    subprocess.run(cmd, check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', nargs='?', default=DEFAULT_OUTPUT)
    parser.add_argument(
        '--force', action='store_true', help='overwrite existing output'
    )
    args = parser.parse_args()
    make_fixture(args.output, force=args.force)
    print(args.output)
