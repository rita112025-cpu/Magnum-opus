"""Environment check used by setup.bat / start.bat (prints readable Chinese messages)."""
import sqlite3
import sys


def main() -> int:
    ok = True
    if sys.version_info < (3, 11):
        print(f"[錯誤] 需要 Python 3.11 以上，目前為 {sys.version.split()[0]}")
        ok = False
    try:
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
        print(f"[通過] SQLite {sqlite3.sqlite_version}（FTS5 trigram 可用）")
    except sqlite3.Error as exc:
        print(f"[錯誤] 此 Python 內建的 SQLite {sqlite3.sqlite_version} 不支援 FTS5 trigram（需 3.34 以上）：{exc}")
        print("        請改用 python.org 的 Python 3.11 以上安裝程式（可選『僅為目前使用者安裝』，不需系統管理員）。")
        ok = False
    if ok:
        print(f"[通過] Python {sys.version.split()[0]}（{sys.executable}）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
