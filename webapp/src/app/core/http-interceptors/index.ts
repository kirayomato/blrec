/* "Barrel" of Http Interceptors */
import { HTTP_INTERCEPTORS } from '@angular/common/http';

import { AuthInterceptor } from './auth.interceptor';
import { TimeoutInterceptor } from './timeout.interceptor';

/** Http interceptor providers in outside-in order */
export const httpInterceptorProviders = [
  // 超时放在最外层，使单次请求（含 AuthInterceptor 的 retry(3)）整体被封顶
  { provide: HTTP_INTERCEPTORS, useClass: TimeoutInterceptor, multi: true },
  { provide: HTTP_INTERCEPTORS, useClass: AuthInterceptor, multi: true },
];
