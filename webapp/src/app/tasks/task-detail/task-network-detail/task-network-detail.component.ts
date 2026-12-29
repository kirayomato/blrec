import {
  Component,
  ChangeDetectionStrategy,
  Input,
  ChangeDetectorRef,
  OnChanges,
  SimpleChanges,
} from '@angular/core';

import { EChartsOption } from 'echarts';

import { TaskStatus, TaskStatusHistory } from '../../shared/task.model';
import { toBitRateString } from '../../../shared/utils';

interface ChartDataItem {
  name: string;
  value: [string, number];
}

@Component({
  selector: 'app-task-network-detail',
  templateUrl: './task-network-detail.component.html',
  styleUrls: ['./task-network-detail.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class TaskNetworkDetailComponent implements OnChanges {
  @Input() loading: boolean = true;
  @Input() taskStatus!: TaskStatus;
  @Input() history: TaskStatusHistory[] = [];

  initialChartOptions: EChartsOption = {};
  updatedChartOptions: EChartsOption = {};

  private chartData: ChartDataItem[] = [];
  private historyKey = '';

  constructor(private changeDetector: ChangeDetectorRef) {
    this.initChartOptions();
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (!changes['history']) {
      return;
    }
    const history = this.history;
    const key = history.length
      ? `${history.length}:${history[history.length - 1].timestamp}`
      : '';
    if (key === this.historyKey) {
      return;
    }
    this.historyKey = key;
    this.loadHistory(history);
  }

  private loadHistory(history: TaskStatusHistory[]): void {
    this.chartData = history.map(
      (h): ChartDataItem => ({
        name: new Date(h.timestamp * 1000).toLocaleString('zh-CN', {
          hour12: false,
        }),
        value: [new Date(h.timestamp * 1000).toISOString(), h.dl_rate * 8],
      })
    );
    this.updatedChartOptions = { series: [{ data: this.chartData }] };
    this.changeDetector.markForCheck();
  }

  private initChartOptions(): void {
    this.initialChartOptions = {
      title: {
        // text: '下载速度',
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
              <div>${toBitRateString(param.value[1])}</div>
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
        name: '下载速度',
        // boundaryGap: [0, '100%'],
        splitLine: {
          show: true,
        },
        axisLabel: {
          formatter: function (value: number) {
            return toBitRateString(value);
          },
        },
      },
      series: [
        {
          name: '下载速度',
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
}
