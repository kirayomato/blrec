"""合并同一目录下的多个 XML 录制文件，按时间戳排序后输出。

源文件会被移动到 <root_dir>/origin 归档，合并结果写回 <root_dir>/<首个文件名>。
"""

from __future__ import annotations

import argparse
import logging
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# 参与合并的事件标签（顺序决定相同时间戳时的相对顺序）
EVENT_TAGS = ("d", "sc", "gift", "toast", "guard")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"
ARCHIVE_DIR_NAME = "origin"


def find_event_tags(root: ET.Element) -> list[ET.Element]:
    """按 EVENT_TAGS 的分组顺序收集事件标签。"""
    return [tag for name in EVENT_TAGS for tag in root.findall(f".//{name}")]


def get_timestamp(tag: ET.Element) -> float:
    """d 标签取 p 属性第一段，其余标签取 ts 属性。"""
    if tag.tag == "d":
        return float(tag.get("p", "").split(",")[0])
    return float(tag.get("ts", ""))


def shift_timestamp(tag: ET.Element, offset: float) -> None:
    """整体平移标签的时间戳。"""
    if tag.tag == "d":
        parts = tag.get("p", "").split(",")
        parts[0] = f"{float(parts[0]) + offset:.3f}"
        tag.set("p", ",".join(parts))
    else:
        tag.set("ts", f"{float(tag.get('ts', '')) + offset:.3f}")


def read_start_time(root: ET.Element) -> datetime:
    """读取 XML 中的 record_start_time。"""
    node = root.find(".//record_start_time")
    if node is None or not node.text:
        raise ValueError("XML 中缺少 record_start_time 节点")
    return datetime.strptime(node.text[:19], TIME_FORMAT)


def archive(path: Path, archive_dir: Path) -> None:
    """把已处理的源文件移入归档目录。"""
    shutil.move(str(path), str(archive_dir / path.name))


def merge_xml_files(root_dir: Path) -> Path:
    """合并 root_dir 下的 XML 文件，返回生成文件的路径。"""
    root_dir = Path(root_dir)
    xml_files = sorted(p for p in root_dir.glob("*.xml") if p.is_file())
    if not xml_files:
        raise FileNotFoundError(f"{root_dir} 下没有 XML 文件")

    archive_dir = root_dir / ARCHIVE_DIR_NAME
    archive_dir.mkdir(exist_ok=True)

    # 以第一个文件为基准
    base_root = ET.parse(xml_files[0]).getroot()
    base_time = read_start_time(base_root)
    base_events = find_event_tags(base_root)
    base_count = len(base_events)
    logger.info("基准文件 %s：%d 条事件", xml_files[0].name, base_count)
    archive(xml_files[0], archive_dir)

    # 收集后续文件的事件标签并平移时间戳
    events: list[ET.Element] = list(base_events)
    per_file_counts: list[tuple[str, int]] = []
    for path in xml_files[1:]:
        root = ET.parse(path).getroot()
        offset = (read_start_time(root) - base_time).total_seconds()
        file_events = find_event_tags(root)
        count = len(file_events)
        per_file_counts.append((path.name, count))
        if count == 0:
            logger.warning("文件 %s 中未找到相关标签", path.name)
        else:
            logger.info("文件 %s：%d 条事件（偏移 %+.3fs）", path.name, count, offset)
        for tag in file_events:
            shift_timestamp(tag, offset)
            events.append(tag)
        archive(path, archive_dir)

    # —— 合并前统计 ——
    total_before = base_count + sum(c for _, c in per_file_counts)
    empty_files = sum(1 for _, c in per_file_counts if c == 0)
    logger.info(
        "合并前：共 %d 个文件，%d 条事件（空文件 %d 个）",
        len(xml_files),
        total_before,
        empty_files,
    )
    if total_before == 0:
        logger.warning("所有文件均无事件标签，输出将为空")

    events.sort(key=get_timestamp)

    # 用基准文件的根节点重建文档：先保留元数据，再写入排序后的事件
    new_root = ET.Element(base_root.tag, base_root.attrib)
    base_event_ids = {id(tag) for tag in base_events}
    for child in base_root:
        if id(child) not in base_event_ids:
            new_root.append(child)
    new_root.extend(events)

    # —— 合并后校验 ——
    total_after = len(find_event_tags(new_root))
    if total_after != total_before:
        logger.error(
            "合并后条数不一致：合并前 %d 条，合并后 %d 条（差 %+d）",
            total_before,
            total_after,
            total_after - total_before,
        )
    else:
        logger.info("合并后：共 %d 条事件，与合并前一致 ✓", total_after)

    output_path = root_dir / xml_files[0].name
    ET.ElementTree(new_root).write(output_path, encoding="utf-8", xml_declaration=True)
    logger.info("合并完成：%s", output_path)
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="合并同一目录下的 XML 录制文件")
    parser.add_argument("path", nargs="?", help="XML 所在目录；省略时交互输入")
    args = parser.parse_args()
    merge_xml_files(Path(args.path or input("path:")))
    input("done")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
