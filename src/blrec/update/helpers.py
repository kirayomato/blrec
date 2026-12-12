import asyncio
from pathlib import Path
from typing import Optional, Tuple

import aiohttp


from .api import PypiApi
from .typing import Metadata

__all__ = (
    'get_project_metadata',
    'get_release_metadata',
    'get_latest_version_string',
    'find_repo_dir',
    'git_pull',
    'git_head_commit',
)


async def get_project_metadata(project_name: str) -> Optional[Metadata]:
    async with aiohttp.ClientSession(raise_for_status=True) as session:
        api = PypiApi(session)
        return await api.get_project_metadata(project_name)


async def get_release_metadata(
    project_name: str, version: str
) -> Optional[Metadata]:
    async with aiohttp.ClientSession(raise_for_status=True) as session:
        api = PypiApi(session)
        return await api.get_release_metadata(project_name, version)


async def get_latest_version_string(project_name: str) -> Optional[str]:
    metadata = await get_project_metadata(project_name)
    if not metadata:
        return None
    return metadata['info']['version']


def find_repo_dir() -> Optional[Path]:
    """从包所在目录向上找 git 仓库根目录，找不到返回 None"""
    for path in Path(__file__).resolve().parents:
        if (path / '.git').exists():
            return path
    return None


async def git_pull(repo_dir: Path) -> Tuple[int, str]:
    """只接受 fast-forward 更新，无法快进时 git 直接报错退出，工作区不变"""
    process = await asyncio.create_subprocess_exec(
        'git',
        'pull',
        '--ff-only',
        cwd=str(repo_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await process.communicate()
    return process.returncode, stdout.decode(errors='replace').strip()


async def git_head_commit(repo_dir: Path) -> Optional[str]:
    process = await asyncio.create_subprocess_exec(
        'git',
        'rev-parse',
        'HEAD',
        cwd=str(repo_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await process.communicate()
    if process.returncode != 0:
        return None
    return stdout.decode(errors='replace').strip()
