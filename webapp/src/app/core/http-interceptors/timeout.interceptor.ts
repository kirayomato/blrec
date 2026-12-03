import { Injectable } from '@angular/core';
import {
  HttpRequest,
  HttpHandler,
  HttpEvent,
  HttpInterceptor,
  HttpErrorResponse,
  HttpHeaders,
} from '@angular/common/http';
import { Observable, TimeoutError } from 'rxjs';
import { timeout, catchError } from 'rxjs/operators';

/**
 * GET 请求的响应超时（毫秒）。轮询请求正常应在 1 秒内返回，
 * 一旦后端线程池被阻塞的文件系统调用卡住，请求会无限挂起。
 * exhaustMap 不会取消已发出的请求，因此需要一个超时兜底，
 * 超时后转成 HttpErrorResponse 交给既有的错误处理与重试逻辑。
 */
const GET_TIMEOUT_MS = 20000;

@Injectable()
export class TimeoutInterceptor implements HttpInterceptor {
  intercept(
    request: HttpRequest<unknown>,
    next: HttpHandler
  ): Observable<HttpEvent<unknown>> {
    if (request.method !== 'GET') {
      return next.handle(request);
    }

    return next.handle(request).pipe(
      timeout(GET_TIMEOUT_MS),
      catchError((error) => {
        if (error instanceof TimeoutError) {
          throw new HttpErrorResponse({
            error: error,
            status: 0,
            statusText: 'Gateway Timeout',
            url: request.url,
            headers: new HttpHeaders(),
          });
        }
        throw error;
      })
    );
  }
}