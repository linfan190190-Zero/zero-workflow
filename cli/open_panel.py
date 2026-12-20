"""Open the dashboard immediately. A project folder argument is optional."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow.panel import project, serve


if __name__ == "__main__":
    root = project(sys.argv[1]) if sys.argv[1:] else None
    print("正在打开 Zero Dex。请保留此窗口，按 Ctrl+C 停止服务。")
    print("若浏览器没有自动打开，请复制下方完整网址到本机浏览器。请勿转发此链接。")
    serve(root)
