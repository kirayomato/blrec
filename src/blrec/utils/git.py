import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Final, NamedTuple, Optional

import blrec


__all__ = ('GitInfo', 'get_git_info')


_SEARCH_DEPTH: Final[int] = 5
_TIMEOUT: Final[float] = 5.0
_NO_WINDOW: Final[int] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class GitInfo(NamedTuple):
    version: Optional[str] = None
    branch: Optional[str] = None
    title: Optional[str] = None
    time: Optional[str] = None


def get_git_info() -> GitInfo:
    """Collect the git revision of the source tree the package runs from.

    Returns an empty GitInfo if the package is not inside a git working tree
    or git is unavailable.
    """
    repo_dir = _find_repo_dir()
    if repo_dir is None:
        return GitInfo()

    version = _run_git(repo_dir, 'describe', '--tags', '--always', '--dirty')
    if version is None:
        return GitInfo()

    branch = _run_git(repo_dir, 'rev-parse', '--abbrev-ref', 'HEAD')
    if branch == 'HEAD':
        branch = None

    title = _run_git(repo_dir, 'log', '-1', '--pretty=%s')

    time = None
    if time_string := _run_git(repo_dir, 'log', '-1', '--pretty=%cI'):
        try:
            time = (
                datetime.fromisoformat(time_string)
                .astimezone()
                .strftime('%Y-%m-%d %H:%M:%S')
            )
        except ValueError:
            pass

    return GitInfo(version=version, branch=branch, title=title, time=time)


def _run_git(repo_dir: Path, *args: str) -> Optional[str]:
    try:
        result = subprocess.run(
            ['git', *args],
            cwd=repo_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if result.returncode != 0:
        return None

    return result.stdout.decode('utf-8', 'replace').strip() or None


def _find_repo_dir() -> Optional[Path]:
    path = Path(blrec.__file__).resolve().parent
    for _ in range(_SEARCH_DEPTH):
        if (path / '.git').exists():
            return path
        if path.parent == path:
            break
        path = path.parent
    return None
