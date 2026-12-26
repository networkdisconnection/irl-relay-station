"""跑全部的單元測試：一個檔案一個行程，同時跑幾個。用法：python all.py [同時幾個] [檔名的樣式]"""
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).parent


def run(name):
    t = time.monotonic()
    r = subprocess.run([sys.executable, '-m', 'unittest', name], env={**os.environ, 'PYTHONPATH': str(HERE)}, capture_output=True, text=True)      # 工作目錄是映像裡的 /srv
    return name, r.returncode, time.monotonic() - t, r.stdout + r.stderr


def main(n=3, only='test_*'):
    names = [f.stem for f in sorted(HERE.glob(f'{only}.py'), key=lambda f: -f.stat().st_size)]      # 大的先跑，最後才不會只剩一個在跑
    total = bad = 0
    with ThreadPoolExecutor(int(n)) as pool:
        for job in as_completed([pool.submit(run, name) for name in names]):
            name, code, secs, said = job.result()
            count = re.search(r'^Ran (\d+) tests?', said, re.M)
            total += int(count[1]) if count else 0
            bad += code != 0
            print(f"  {'FAIL' if code else 'ok  '}  {name}（{count[1] if count else 0} 項，{secs:.0f} 秒）", flush=True)
            if code or 'Warning' in said:
                print(said, flush=True)
    print(f'共 {total} 項' + (f'，{bad} 個檔案沒過' if bad else ''))
    return bool(bad) or not total


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
