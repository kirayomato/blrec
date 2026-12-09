import {
  Component,
  ChangeDetectionStrategy,
  Input,
  ChangeDetectorRef,
  OnChanges,
} from '@angular/core';

import { EChartsOption } from 'echarts';

import { RunningStatus, TaskStatus, TaskStatusHistory } from '../../shared/task.model';
import { toByteRateString, formatDuration } from '../../../shared/utils';

interface ChartDataItem {
  name: string;
  value: [string, number];
}

const CHART_WINDOW_MS = 60 * 60 * 1000; // 1 hour

const LAG_THRESHOLD_MARK_LINES: any[] = [
  { name: '预警', yAxis: 10 },
  { name: '严重', yAxis: 30 },
  { name: '重启阈值', yAxis: 60 },
];

@Component({
  selector: 'app-task-recording-detail',
  templateUrl: './task-recording-detail.component.html',
  styleUrls: ['./task-recording-detail.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class TaskRecordingDetailComponent implements OnChanges {
  @Input() loading: boolean = true;
  @Input() taskStatus!: TaskStatus;
  @Input() history: TaskStatusHistory[] = [];

  initialChartOptions: EChartsOption = {};
  updatedChartOptions: EChartsOption = {};
  initialLagChartOptions: EChartsOption = {};
  updatedLagChartOptions: EChartsOption = {};

  private chartData: ChartDataItem[] = [];
  private mediaRateChartData: ChartDataItem[] = [];
  private lagChartData: ChartDataItem[] = [];

  constructor(private changeDetector: ChangeDetectorRef) {
    this.initChartOptions();
    this.initLagChartOptions();
  }

  ngOnChanges(): void {
    if (this.history.length > 0) {
      this.loadHistory(this.history);
      // history 只消费一次，避免后续轮询重复回放
      this.history = [];
    }
    if (this.taskStatus.running_status === RunningStatus.RECORDING) {
      this.updateChartOptions();
      this.updateLagChartOptions();
    }
  }

  private loadHistory(history: TaskStatusHistory[]): void {
    const now = Date.now();
    const items = history
      .filter((h) => h.timestamp * 1000 > now - CHART_WINDOW_MS)
      .map(
        (h): ChartDataItem => ({
          name: new Date(h.timestamp * 1000).toLocaleString('zh-CN', {
            hour12: false,
          }),
          value: [new Date(h.timestamp * 1000).toISOString(), h.rec_rate],
        })
      );
    const mediaRateItems = history
      .filter((h) => h.timestamp * 1000 > now - CHART_WINDOW_MS)
      .map(
        (h): ChartDataItem => ({
          name: new Date(h.timestamp * 1000).toLocaleString('zh-CN', {
            hour12: false,
          }),
          value: [new Date(h.timestamp * 1000).toISOString(), h.media_rate],
        })
      );
    if (items.length > 0) {
      this.chartData = items;
      this.mediaRateChartData = mediaRateItems;
      this.updatedChartOptions = {
        series: [
          { data: this.chartData },
          { data: this.mediaRateChartData },
        ],
      };
    }

    const lagItems = history
      .filter((h) => h.timestamp * 1000 > now - CHART_WINDOW_MS)
      .map(
        (h): ChartDataItem => ({
          name: new Date(h.timestamp * 1000).toLocaleString('zh-CN', {
            hour12: false,
          }),
          value: [new Date(h.timestamp * 1000).toISOString(), h.rec_lag],
        })
      );
    if (lagItems.length > 0) {
      this.lagChartData = lagItems;
      this.updatedLagChartOptions = {
        series: [
          {
            data: this.lagChartData,
            markLine: { data: this.lagRestartMarkLines() },
          },
        ],
      };
    }

    this.changeDetector.markForCheck();
  }

  private initChartOptions(): void {
    const timestamp = Date.now();

    for (let i = 60 - 1; i >= 0; i--) {
      const date = new Date(timestamp - i * 1000);
      const item: ChartDataItem = {
        name: date.toLocaleString('zh-CN', { hour12: false }),
        value: [date.toISOString(), 0],
      };
      this.chartData.push(item);
      this.mediaRateChartData.push({ ...item });
    }

    this.initialChartOptions = {
      title: {
        // text: '录制速度',
      },
      legend: {
        data: ['录制速度', '媒体码率'],
      },
      tooltip: {
        trigger: 'axis',
        formatter: (params: any) => {
          const items = params as ChartDataItem[];
          const lines = items
            .map(
              (param) =>
                `<div>${(param as any).seriesName}: ${toByteRateString(
                  param.value[1]
                )}</div>`
            )
            .join('');
          return `
            <div>
              <div>
                ${new Date(items[0].name).toLocaleTimeString('zh-CN', {
                  hour12: false,
                })}
              </div>
              ${lines}
            </div>
          `;
        },
        axisPointer: {
          animation: false,
        },
      },
      xAxis: {
        type: 'time',
        name: '时间',
        min: 'dataMin',
        max: 'dataMax',
        splitLine: {
          show: true,
        },
      },
      yAxis: {
        type: 'value',
        name: '录制速度',
        // boundaryGap: [0, '100%'],
        splitLine: {
          show: true,
        },
        axisLabel: {
          formatter: (value: number) => {
            return toByteRateString(value);
          },
        },
      },
      series: [
        {
          name: '录制速度',
          type: 'line',
          showSymbol: false,
          smooth: true,
          lineStyle: {
            width: 1,
          },
          areaStyle: {
            opacity: 0.2,
          },
          data: this.chartData,
        },
        {
          name: '媒体码率',
          type: 'line',
          showSymbol: false,
          smooth: true,
          lineStyle: {
            width: 1,
            type: 'dashed',
          },
          data: this.mediaRateChartData,
        },
      ],
    };
  }

  private updateChartOptions(): void {
    const date = new Date();
    this.chartData.push({
      name: date.toLocaleString('zh-CN', { hour12: false }),
      value: [date.toISOString(), this.taskStatus.rec_rate],
    });
    this.mediaRateChartData.push({
      name: date.toLocaleString('zh-CN', { hour12: false }),
      value: [date.toISOString(), this.taskStatus.media_rate],
    });
    this.trimChartData(this.chartData);
    this.trimChartData(this.mediaRateChartData);

    this.updatedChartOptions = {
      series: [
        {
          data: this.chartData,
        },
        {
          data: this.mediaRateChartData,
        },
      ],
    };

    this.changeDetector.markForCheck();
  }

  private initLagChartOptions(): void {
    const timestamp = Date.now();

    for (let i = 60 - 1; i >= 0; i--) {
      const date = new Date(timestamp - i * 1000);
      this.lagChartData.push({
        name: date.toLocaleString('zh-CN', { hour12: false }),
        value: [date.toISOString(), 0],
      });
    }

    this.initialLagChartOptions = {
      tooltip: {
        trigger: 'axis',
        formatter: (params: any) => {
          const param = params[0] as ChartDataItem;
          return `
            <div>
              <div>
                ${new Date(param.name).toLocaleTimeString('zh-CN', {
                  hour12: false,
                })}
              </div>
              <div>落后直播 ${formatDuration(param.value[1])}</div>
            </div>
          `;
        },
        axisPointer: {
          animation: false,
        },
      },
      xAxis: {
        type: 'time',
        name: '时间',
        min: 'dataMin',
        max: 'dataMax',
        splitLine: {
          show: true,
        },
      },
      yAxis: {
        type: 'value',
        name: '落后直播',
        min: 0,
        splitLine: {
          show: true,
        },
        axisLabel: {
          formatter: (value: number) => {
            return formatDuration(value);
          },
        },
      },
      series: [
        {
          name: '落后直播',
          type: 'line',
          showSymbol: false,
          smooth: true,
          lineStyle: {
            width: 1,
          },
          areaStyle: {
            opacity: 0.2,
          },
          markLine: {
            silent: true,
            symbol: 'none',
            label: {
              formatter: '{b}: {c}',
            },
            data: LAG_THRESHOLD_MARK_LINES,
          },
          data: this.lagChartData,
        },
      ],
    };
  }

  private updateLagChartOptions(): void {
    const date = new Date();
    this.lagChartData.push({
      name: date.toLocaleString('zh-CN', { hour12: false }),
      value: [date.toISOString(), this.taskStatus.rec_lag],
    });
    this.trimChartData(this.lagChartData);

    this.updatedLagChartOptions = {
      series: [
        {
          data: this.lagChartData,
          markLine: { data: this.lagRestartMarkLines() },
        },
      ],
    };

    this.changeDetector.markForCheck();
  }

  private lagRestartMarkLines(): any[] {
    const cutoff = Date.now() - CHART_WINDOW_MS;
    const restarts = (this.taskStatus.lag_restart_times || [])
      .filter((time) => time * 1000 > cutoff)
      .map((time) => ({
        name: '重启',
        xAxis: new Date(time * 1000).toISOString(),
        lineStyle: { type: 'dashed' },
        label: { formatter: '重启' },
      }));

    return [...LAG_THRESHOLD_MARK_LINES, ...restarts];
  }

  private trimChartData(data: ChartDataItem[]): void {
    const cutoff = Date.now() - CHART_WINDOW_MS;
    while (data.length > 0 && Date.parse(data[0].value[0]) < cutoff) {
      data.shift();
    }
  }
}
