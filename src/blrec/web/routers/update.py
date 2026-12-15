import asyncio

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from loguru import logger

from ... import __prog__
from ...application import Application
from ...update.helpers import (
    find_repo_dir,
    get_latest_version_string,
    git_head_commit,
    git_pull,
)
from ..schemas import ResponseMessage

app: Application = None  # type: ignore  # bypass flake8 F821

router = APIRouter(prefix='/api/v1/update', tags=['update'])


@router.get('/version/latest')
async def get_latest_version() -> str:
    try:
        return await get_latest_version_string(__prog__) or ''
    except asyncio.TimeoutError:
        logger.warning('Timeout error occurred while getting the latest version string')
        return ''


@router.post('/git')
async def pull_git_repository() -> JSONResponse:
    repo_dir = find_repo_dir()
    if repo_dir is None:
        message = 'Git repository not found'
        logger.warning(message)
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=dict(
                ResponseMessage(code=status.HTTP_404_NOT_FOUND, message=message)
            ),
        )

    logger.info(f'Pulling git repository: {repo_dir}')
    old_commit = await git_head_commit(repo_dir)
    returncode, output = await git_pull(repo_dir)

    if returncode != 0:
        logger.warning(
            'git pull (fast-forward only) failed with exit code '
            f'{returncode}:\n{output}'
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=dict(
                ResponseMessage(
                    code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    message=output or 'git pull failed',
                )
            ),
        )

    logger.info(f'Successfully pulled git repository:\n{output}')
    new_commit = await git_head_commit(repo_dir)
    updated = new_commit != old_commit

    if not updated:
        logger.info('The repository is already up to date, no need to reload')
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=dict(
                ResponseMessage(
                    message='The repository is already up to date, no reload scheduled',
                    data=dict(
                        output=output,
                        commit=new_commit,
                        updated=False,
                        reload_queued=False,
                    ),
                )
            ),
        )

    queued = app.reload_code_when_idle()
    if not queued:
        message = 'Application has been updated, already waiting to reload code'
    elif app.is_idle():
        message = 'Application has been updated, recorder is idle, reloading code'
    else:
        message = (
            'Application has been updated, '
            'will reload code when there are no recording tasks'
        )

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=dict(
            ResponseMessage(
                message=message,
                data=dict(
                    output=output,
                    commit=new_commit,
                    updated=True,
                    reload_queued=queued,
                ),
            )
        ),
    )
