import {
  Component,
  ChangeDetectionStrategy,
  Input,
  OnChanges,
} from '@angular/core';

import {
  NzTableSortFn,
  NzTableSortOrder,
  NzTableFilterFn,
  NzTableFilterList,
} from 'ng-zorro-antd/table';

import {
  DanmakuFileDetail,
  VideoFileDetail,
  VideoFileStatus,
} from '../../shared/task.model';

type FileDetail = VideoFileDetail | DanmakuFileDetail;
type FileDetailRow = FileDetail & {
  startMs: number | null;
  endMs: number | null;
};
interface ColumnItem {
  name: string;
  sortFn: NzTableSortFn<FileDetailRow> | null;
  sortOrder: NzTableSortOrder | null;
  sortDirections: NzTableSortOrder[];
  filterFn: NzTableFilterFn<FileDetailRow> | null;
  listOfFilter: NzTableFilterList;
  filterMultiple: boolean;
}

const OrderedStatuses = [
  VideoFileStatus.RECORDING,
  VideoFileStatus.INJECTING,
  VideoFileStatus.REMUXING,
  VideoFileStatus.COMPLETED,
  VideoFileStatus.MISSING,
];

@Component({
  selector: 'app-task-file-detail',
  templateUrl: './task-file-detail.component.html',
  styleUrls: ['./task-file-detail.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class TaskFileDetailComponent implements OnChanges {
  @Input() loading: boolean = true;
  @Input() videoFileDetails: VideoFileDetail[] = [];
  @Input() danmakuFileDetails: DanmakuFileDetail[] = [];

  readonly VideoFileStatus = VideoFileStatus;

  fileDetails: FileDetailRow[] = [];

  columns: ColumnItem[] = [
    {
      name: '文件',
      sortOrder: 'ascend',
      sortFn: (a: FileDetail, b: FileDetail) => a.path.localeCompare(b.path),
      sortDirections: ['ascend', 'descend'],
      filterMultiple: false,
      listOfFilter: [
        { text: '视频', value: 'video' },
        { text: '弹幕', value: 'danmaku' },
      ],
      filterFn: (value: string, item: FileDetail) => {
        switch (value) {
          case 'video':
            return item.path.endsWith('.flv') || item.path.endsWith('.mp4');
          case 'danmaku':
            return item.path.endsWith('.xml');
          default:
            return false;
        }
      },
    },
    {
      name: '录制区间',
      sortOrder: null,
      sortFn: (a: FileDetailRow, b: FileDetailRow) =>
        (a.startMs ?? 0) - (b.startMs ?? 0),
      sortDirections: ['ascend', 'descend', null],
      filterMultiple: true,
      listOfFilter: [],
      filterFn: null,
    },
    {
      name: '视频长度',
      sortOrder: null,
      sortFn: (a: FileDetailRow, b: FileDetailRow) =>
        (videoDuration(a) ?? 0) - (videoDuration(b) ?? 0),
      sortDirections: ['ascend', 'descend', null],
      filterMultiple: true,
      listOfFilter: [],
      filterFn: null,
    },
    {
      name: '弹幕条数',
      sortOrder: null,
      sortFn: (a: FileDetailRow, b: FileDetailRow) =>
        (danmuCount(a) ?? 0) - (danmuCount(b) ?? 0),
      sortDirections: ['ascend', 'descend', null],
      filterMultiple: true,
      listOfFilter: [],
      filterFn: null,
    },
    {
      name: '大小',
      sortOrder: null,
      sortFn: (a: FileDetailRow, b: FileDetailRow) => a.size - b.size,
      sortDirections: ['ascend', 'descend', null],
      filterMultiple: true,
      listOfFilter: [],
      filterFn: null,
    },
    {
      name: '状态',
      sortOrder: null,
      sortFn: (a: FileDetail, b: FileDetail) =>
        OrderedStatuses.indexOf(a.status as VideoFileStatus) -
        OrderedStatuses.indexOf(b.status as VideoFileStatus),
      sortDirections: ['ascend', 'descend', null],
      filterMultiple: true,
      listOfFilter: [
        { text: '录制中', value: [VideoFileStatus.RECORDING] },
        {
          text: '处理中',
          value: [VideoFileStatus.INJECTING, VideoFileStatus.REMUXING],
        },
        { text: '已完成', value: [VideoFileStatus.COMPLETED] },
        { text: '不存在', value: [VideoFileStatus.MISSING] },
      ],
      filterFn: (filterValues: VideoFileStatus[][], item: FileDetail) =>
        filterValues.some((listOfStatus) =>
          listOfStatus.some((status) => status === item.status)
        ),
    },
  ];

  constructor() {}

  ngOnChanges() {
    this.fileDetails = [...this.videoFileDetails, ...this.danmakuFileDetails].map(
      (item) => ({
        ...item,
        startMs: toMilliseconds('start_time' in item ? item.start_time : null),
        endMs: toMilliseconds('end_time' in item ? item.end_time : null),
      })
    );
  }

  durationText(data: FileDetailRow): string {
    const duration = videoDuration(data);
    if (duration === null) {
      return '—';
    }
    const recordDuration = recordedDuration(data);
    if (recordDuration === null || recordDuration <= 0) {
      return formatDuration(duration);
    }
    const percent = Math.round((duration / recordDuration) * 100);
    return `${formatDuration(duration)} / ${formatDuration(
      recordDuration
    )} (${percent}%)`;
  }

  danmuCountText(data: FileDetailRow): string {
    const count = danmuCount(data);
    return count === null ? '—' : `${count}`;
  }

  trackByPath(index: number, data: FileDetailRow): string {
    return data.path;
  }
}

function toMilliseconds(time: number | null): number | null {
  return time !== null ? time * 1000 : null;
}

function videoDuration(data: FileDetail): number | null {
  return 'duration' in data ? data.duration : null;
}

function recordedDuration(data: FileDetail): number | null {
  if (!('end_time' in data)) {
    return null;
  }
  return data.start_time !== null && data.end_time !== null
    ? data.end_time - data.start_time
    : null;
}

function danmuCount(data: FileDetail): number | null {
  return 'danmu_count' in data ? data.danmu_count : null;
}

function formatDuration(seconds: number): string {
  const total = Math.round(seconds);
  const pad = (value: number) => `${value}`.padStart(2, '0');
  return `${pad(Math.floor(total / 3600))}:${pad(
    Math.floor((total % 3600) / 60)
  )}:${pad(total % 60)}`;
}
