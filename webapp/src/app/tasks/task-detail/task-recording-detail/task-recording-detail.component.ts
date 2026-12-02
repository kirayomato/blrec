import {
  Component,
  ChangeDetectionStrategy,
  Input,
  ChangeDetectorRef,
  OnChanges,
} from '@angular/core';

import { EChartsOption } from 'echarts';

import { RunningStatus, TaskStatus } from '../../shared/task.model';
import { toByteRateString, formatDuration } from '../../../shared/utils';

interface ChartDataItem {
  name: string;
  value: [string, number];
}

@Component({
  selector: 'app-task-recording-detail',
  templateUrl: './task-recording-detail.component.html',
  styleUrls: ['./task-recording-detail.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class TaskRecordingDetailComponent implements OnChanges {
  @Input() loading: boolean = true;
  @Input() taskStatus!: TaskStatus;

  initialChartOptions: EChartsOption = {};
  updatedChartOptions: EChartsOption = {};
  initialLagChartOptions: EChartsOption = {};
  updatedLagChartOptions: EChartsOption = {};

  private chartData: ChartDataItem[] = [];
  private lagChartData: ChartDataItem[] = [];

  constructor(private changeDetector: ChangeDetectorRef) {
    this.initChartOptions();
    this.initLagChartOptions();
  }

  ngOnChanges(): void {
    if (this.taskStatus.running_status === RunningStatus.RECORDING) {
      this.updateChartOptions();
      this.updateLagChartOptions();
    }
  }

  private initChartOptions(): void {
    const timestamp = Date.now();

    for (let i = 60 - 1; i >= 0; i--) {
      const date = new Date(timestamp - i * 1000);
      this.chartData.push({
        name: date.toLocaleString('zh-CN', { hour12: false }),
        value: [date.toISOString(), 0],
      });
    }

    this.initialChartOptions = {
      title: {
        // text: '录制速度',
      },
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
              <div>${toByteRateString(param.value[1])}</div>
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
      ],
    };
  }

  private updateChartOptions(): void {
    const date = new Date();
    this.chartData.push({
      name: date.toLocaleString('zh-CN', { hour12: false }),
      value: [date.toISOString(), this.taskStatus.rec_rate],
    });
    this.chartData.shift();

    this.updatedChartOptions = {
      series: [
        {
          data: this.chartData,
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
            data: [
              { name: '预警', yAxis: 10 },
              { name: '严重', yAxis: 30 },
            ],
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
    this.lagChartData.shift();

    this.updatedLagChartOptions = {
      series: [
        {
          data: this.lagChartData,
        },
      ],
    };

    this.changeDetector.markForCheck();
  }
}
