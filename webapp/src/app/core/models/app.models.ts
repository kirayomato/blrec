export interface AppInfo {
  name: string;
  version: string;
  git_version: string | null;
  git_branch: string | null;
  git_title: string | null;
  git_time: string | null;
  pid: number;
  ppid: number;
  create_time: number;
  cwd: string;
  exe: string;
  cmdline: string[];
}

export interface appStatus {
  cpu_percent: number;
  memory_percent: number;
  num_threads: number;
}
