"""跑 AI 分析,漏掉的股票自動補跑。

Gemini 忙線時(503)會有股票等太久被放棄。這裡看哪幾檔還沒有結果,
換比較不塞車的模型再跑,最多補兩次。休市的股票 main.py 會自己跳過。
"""
import os, sqlite3, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "stock_analysis.db"
BACKUP = "gemini/gemini-3.5-flash-lite"


def missing(codes):
    if not DB.exists():
        return codes
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    try:
        done = {r[0].upper() for r in con.execute("select distinct code from analysis_history")}
    finally:
        con.close()
    return [c for c in codes if c.upper() not in done]


def main():
    force = ["--force-run"] if "--force-run" in sys.argv else []
    codes = [c.strip() for c in os.environ["STOCK_LIST"].split(",") if c.strip()]
    base = [sys.executable, "main.py", "--no-notify", "--no-market-review", *force]
    rc = subprocess.run(base, cwd=ROOT).returncode
    if not DB.exists():                               # 全部休市就不會有資料庫
        sys.exit(rc)
    for wait in (20, 60):
        left = missing(codes)
        if not left:
            break
        print(f"還沒有結果:{'、'.join(left)},{wait} 秒後補跑(休市的會自動跳過)", flush=True)
        time.sleep(wait)
        env = {**os.environ, "LITELLM_MODEL": BACKUP, "STOCK_LIST": ",".join(left)}
        subprocess.run([*base, "--stocks", ",".join(left)], cwd=ROOT, env=env)
    left = missing(codes)
    if len(left) == len(codes):
        sys.exit("每一檔都分析失敗,看上面的紅字;半小時內會自動再試")
    if left:
        print(f"::notice::這次沒有出:{'、'.join(left)}(休市,或 AI 忙線)")


if __name__ == "__main__":
    main()
