import {
  Component,
  OnInit,
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  OnDestroy,
} from '@angular/core';
import { ActivatedRoute, ParamMap, Router } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';

import { interval, of, Subscription, zip } from 'rxjs';
import { catchError, concatAll, exhaustMap } from 'rxjs/operators';
import { NzNotificationService } from 'ng-zorro-antd/notification';

import { retry } from 'src/app/shared/rx-operators';
import { TaskService } from '../shared/services/task.service';
import {
  TaskData,
  DanmakuFileDetail,
  TaskStatusHistory,
  VideoFileDetail,
} from '../shared/task.model';

@Component({
  selector: 'app-task-detail',
  templateUrl: './task-detail.component.html',
  styleUrls: ['./task-detail.component.scss'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class TaskDetailComponent implements OnInit, OnDestroy {
  roomId!: number;
  taskData!: TaskData;
  videoFileDetails: VideoFileDetail[] = [];
  danmakuFileDetails: DanmakuFileDetail[] = [];
  taskStatusHistory: TaskStatusHistory[] = [];

  loading: boolean = true;
  private dataSubscription?: Subscription;
  private historySubscription?: Subscription;

  private readonly onVisibilityChange = (): void => {
    if (document.visibilityState === 'visible') {
      this.syncData();
      this.syncHistory();
    } else {
      this.desyncData();
      this.desyncHistory();
    }
  };

  constructor(
    private route: ActivatedRoute,
    private router: Router,
    private changeDetector: ChangeDetectorRef,
    private notification: NzNotificationService,
    private taskService: TaskService
  ) {
    document.addEventListener('visibilitychange', this.onVisibilityChange);
  }

  ngOnInit(): void {
    this.route.paramMap.subscribe((params: ParamMap) => {
      this.roomId = parseInt(params.get('id')!);
      this.syncData();
      this.syncHistory();
    });
  }

  ngOnDestroy(): void {
    this.desyncData();
    this.desyncHistory();
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
  }

  private syncHistory(): void {
    this.desyncHistory();
    this.historySubscription = of(of(0), interval(10000))
      .pipe(
        concatAll(),
        exhaustMap(() =>
          this.taskService.getTaskStatusHistory(this.roomId).pipe(
            catchError((error: HttpErrorResponse) => {
              this.notification.error('获取任务历史数据出错', error.message);
              return of(null);
            })
          )
        )
      )
      .subscribe((history) => {
        if (history) {
          this.taskStatusHistory = history;
          this.changeDetector.markForCheck();
        }
      });
  }

  private desyncHistory(): void {
    this.historySubscription?.unsubscribe();
  }

  private syncData(): void {
    this.desyncData();
    this.dataSubscription = of(of(0), interval(1000))
      .pipe(
        concatAll(),
        exhaustMap(() =>
          zip(
            this.taskService.getTaskData(this.roomId),
            this.taskService.getVideoFileDetails(this.roomId),
            this.taskService.getDanmakuFileDetails(this.roomId)
          )
        ),
        catchError((error: HttpErrorResponse) => {
          this.notification.error('获取任务数据出错', error.message);
          throw error;
        }),
        retry(10, 3000)
      )
      .subscribe(
        ([taskData, videoFileDetails, danmakuFileDetails]) => {
          this.loading = false;
          this.taskData = taskData;
          this.videoFileDetails = videoFileDetails;
          this.danmakuFileDetails = danmakuFileDetails;
          this.changeDetector.markForCheck();
        },
        (error: HttpErrorResponse) => {
          this.notification.error(
            '获取任务数据出错',
            '网络连接异常, 请待网络正常后刷新。',
            { nzDuration: 0 }
          );
        }
      );
  }

  private desyncData(): void {
    this.dataSubscription?.unsubscribe();
  }
}
