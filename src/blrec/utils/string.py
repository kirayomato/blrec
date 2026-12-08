import re
from datetime import datetime
from typing import Optional


def snake_case(string: str) -> str:
    return re.sub(
        r'([a-z])([A-Z])', lambda m: m.group(1) + '_' + m.group(2).lower(), string
    )


def camel_case(string: str) -> str:
    words = string.split('_')
    return ''.join([words[0].casefold()] + [word.capitalize() for word in words[1:]])


def extract_uid_from_cookie(cookie: str) -> Optional[int]:
    match = re.search(r'DedeUserID=(\d+);', cookie)
    if match:
        return int(match.group(1))
    else:
        return None


def extract_buvid_from_cookie(cookie: str) -> Optional[str]:
    match = re.search(r'buvid3=([\w-]+);', cookie)
    if match:
        return match.group(1)
    else:
        return None


# 文件名里的录制开始时间：默认模板产出 2026-09-14-164227 形式，
# 去掉分隔符时是 20260914164227。
_TIME_PATTERNS = (
    re.compile(r'(?<!\d)(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})(\d{2})(?!\d)'),
    re.compile(r'(?<!\d)(\d{14})(?!\d)'),
)

_MIN_YEAR = 2009
_MAX_YEAR = 2100


def parse_recording_time(stem: str) -> Optional[float]:
    """从文件名解析录制开始时间的时间戳，解析不出时返回 None。"""

    for pattern in _TIME_PATTERNS:
        for match in pattern.finditer(stem):
            groups = match.groups()
            if len(groups) == 1:
                value = groups[0]
                groups = (
                    value[:4],
                    value[4:6],
                    value[6:8],
                    value[8:10],
                    value[10:12],
                    value[12:14],
                )
            try:
                year, month, day, hour, minute, second = map(int, groups)
                if not _MIN_YEAR <= year <= _MAX_YEAR:
                    continue
                return datetime(year, month, day, hour, minute, second).timestamp()
            except ValueError:
                continue
    return None
