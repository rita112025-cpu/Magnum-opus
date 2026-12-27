"""IFC 送審前自檢：IDS 必填資訊檢查＋碰撞候選清單（唯讀，本機執行）。"""
from __future__ import annotations

__version__ = "0.1.0"


def install_path_problem(path: str | None = None, encoding: str = "mbcs") -> str:
    """Return a message if ifcopenshell would crash because of where it is installed, else "".

    On Windows, ifcopenshell 0.9.0 converts its own location to the system ANSI code page.
    Characters outside that code page end the process with an access violation and no message.
    """
    import importlib.util
    import sys

    if path is None:
        if sys.platform != "win32":
            return ""
        spec = importlib.util.find_spec("ifcopenshell")
        if spec is None or not spec.origin:
            return ""
        path = spec.origin
    def encodable(ch: str) -> bool:
        try:
            ch.encode(encoding, "strict")
            return True
        except UnicodeEncodeError:
            return False

    # Per character, because the mbcs codec does not report where the error is.
    bad = "".join(dict.fromkeys(ch for ch in path if not encodable(ch)))
    if bad:
        return (f"資料夾路徑含有此電腦系統字碼頁無法表示的字元「{bad}」，ifcopenshell 會因此崩潰。"
                f"請把整個專案資料夾放到只含英文與數字的路徑（例如 C:\\tools\\Magnum-opus）再重新執行 setup.bat。"
                f"目前位置：{path}")
    return ""
