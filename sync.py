"""
sync.py — 自动同步到 Gitee 的脚本

【给小白看的用法】

方法 1：手动跑（任何时候）
  .venv\\Scripts\\python.exe sync.py

方法 2：双击 sync.bat

方法 3：Windows 任务计划程序配定时

【行为】
  1. 检查 git status 是否有未提交的变更
  2. 没变更 → 退出，不污染 Gitee 历史
  3. 有变更 → 自动 git add + commit + push
  4. commit 信息自动生成：auto sync YYYY-MM-DD HH:MM:SS

【认证】
  HTTPS + Gitee Access Token
  第一次 push 时会让你输入 username + token
  之后 Windows 凭据管理器自动记住，不用每次输
"""

import subprocess
import sys
import os
from datetime import datetime

REMOTE = 'origin'
BRANCH = 'main'


def run(cmd, cwd=None):
    """
    执行 git 命令，返回 (returncode, stdout, stderr)。
    cwd 默认用脚本所在目录（项目根目录）。
    """
    if cwd is None:
        cwd = os.path.dirname(os.path.abspath(__file__))
    result = subprocess.run(
        cmd, cwd=cwd,
        capture_output=True, text=True, shell=True
    )
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def has_changes():
    """检查是否有未提交的变更（staged + unstaged + untracked）"""
    rc, out, _ = run('git status --porcelain')
    return rc == 0 and bool(out)


def main():
    cwd = os.path.dirname(os.path.abspath(__file__))
    os.chdir(cwd)

    print(f'[{datetime.now().isoformat()}] checking for changes in {cwd}')

    if not has_changes():
        print('no changes, skip')
        return 0

    print('changes detected, syncing...')

    # 1. git add .
    rc, out, err = run('git add .')
    if rc != 0:
        print(f'git add failed: {err}')
        return 1
    print('  git add ok')

    # 2. git commit
    msg = f'auto sync {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}'
    rc, out, err = run(f'git commit -m "{msg}"')
    if rc != 0:
        print(f'git commit failed: {err}')
        return 1
    print(f'  git commit ok: {msg}')

    # 3. git push
    rc, out, err = run(f'git push {REMOTE} {BRANCH}')
    if rc != 0:
        print(f'git push failed: {err}')
        print('  hint: 第一次 push 需要 Gitee Access Token，详见 README')
        return 1
    print(f'  git push ok: {out}')

    print(f'[{datetime.now().isoformat()}] sync done')
    return 0


if __name__ == '__main__':
    sys.exit(main())
