"""
SCADA 启动器 — Flask + 自动开浏览器
"""

import sys
import os
import shutil
import time
import webbrowser
import threading
from pathlib import Path

# 路径处理
if getattr(sys, 'frozen', False):
    BASE_DIR = Path(sys._MEIPASS)
    WORK_DIR = Path(os.path.dirname(sys.executable))
else:
    BASE_DIR = Path(__file__).parent
    WORK_DIR = BASE_DIR

sys.path.insert(0, str(BASE_DIR))


def _seed_dir_tree(src_dir: Path, dst_dir: Path) -> None:
    """首次运行独立版本时，将内置配置复制到版本专属目录（不覆盖已有用户配置）。"""
    dst_dir.mkdir(parents=True, exist_ok=True)
    if not src_dir.is_dir():
        return
    for item in src_dir.iterdir():
        target = dst_dir / item.name
        if item.is_dir():
            _seed_dir_tree(item, target)
        elif not target.exists():
            shutil.copy2(item, target)


def _detect_early_edition() -> str:
    """在导入 paths / core.edition 之前轻量判定版本，避免模块级路径常量提前固化。"""
    aliases = {
        'simulator': 'simulator',
        'sim': 'simulator',
        'simulation': 'simulator',
        'real': 'real',
        'prod': 'real',
        'production': 'real',
        'standard': 'standard',
        'std': 'standard',
    }
    args = sys.argv[1:]
    for idx, arg in enumerate(args):
        raw = None
        if arg == '--edition' and idx + 1 < len(args):
            raw = args[idx + 1]
        elif arg.startswith('--edition='):
            raw = arg.split('=', 1)[1]
        if raw:
            norm = aliases.get(raw.strip().lower())
            if norm:
                return norm

    env_val = (os.environ.get('SCADA_EDITION') or '').strip().lower()
    if env_val in aliases:
        return aliases[env_val]

    for cand in (BASE_DIR / 'EDITION', WORK_DIR / '_internal' / 'EDITION', WORK_DIR / 'EDITION'):
        try:
            if cand.is_file():
                line = cand.read_text(encoding='utf-8').strip().splitlines()[0].strip().lower()
                if line in aliases:
                    return aliases[line]
        except OSError:
            pass
    return 'standard'


def _setup_edition_runtime() -> tuple[str, str]:
    """按运行版本解析并隔离独立版数据/配置/日志目录（必须在 import paths/run 之前完成）。"""
    edition = _detect_early_edition()

    if edition == 'simulator':
        runtime_root = WORK_DIR / 'scada_sim_runtime'
        mode = 'simulator'
    elif edition == 'real':
        runtime_root = WORK_DIR / 'scada_real_runtime'
        mode = 'real'
    else:
        runtime_root = WORK_DIR
        mode = 'real' if '--real' in sys.argv else ('simulator' if '--simulator' in sys.argv else 'simulated')

    runtime_root.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('SCADA_DATA_DIR', str(runtime_root / 'data'))
    os.environ.setdefault('SCADA_CONFIG_DIR', str(runtime_root / '配置'))
    os.environ.setdefault('SCADA_LOG_DIR', str(runtime_root / 'logs'))
    os.environ.setdefault('SCADA_EDITION', edition)

    for sub in ('data', 'logs', 'exports'):
        (runtime_root / sub).mkdir(parents=True, exist_ok=True)
    _seed_dir_tree(BASE_DIR / '配置', Path(os.environ['SCADA_CONFIG_DIR']))

    if not (runtime_root / '.env').exists() and (BASE_DIR / '.env.example').exists():
        shutil.copy2(BASE_DIR / '.env.example', runtime_root / '.env')

    from core.edition import get_edition, parse_cli_edition, set_runtime_edition

    cli_edition = parse_cli_edition(sys.argv[1:], strict=False)
    if cli_edition is not None:
        set_runtime_edition(cli_edition)
    edition = get_edition()
    return edition, mode


def open_browser(port, timeout: float = 20.0):
    """等到端口真正可连再开浏览器（固定 sleep 会在慢启动时打开错误页面）。"""
    import socket
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(('127.0.0.1', int(port)), timeout=0.5):
                break
        except OSError:
            time.sleep(0.3)
    webbrowser.open(f'http://localhost:{port}')


def _resolve_port(mode: str) -> int:
    """与 run.py 用同一个端口真源（`config.FlaskConfig` ← `SCADA_PORT`/`SCADA_REAL_PORT`）。

    round 370（BUG-003）：原来这里硬编码 5000/5001，完全无视环境变量与
    `配置/system.yaml` —— 用自定义端口启动后，launcher 打印并自动打开的
    是**另一个端口**的浏览器地址（页面 404，看起来像服务没起来）。
    """
    try:
        from config import WebConfig
        return int(WebConfig.REAL_PORT if mode == 'real' else WebConfig.PORT)
    except Exception:  # noqa: BLE001 —— 配置导入失败也要能开浏览器
        return 5001 if mode == 'real' else 5000


def main():
    edition, mode = _setup_edition_runtime()

    port = _resolve_port(mode)
    edition_label = {
        'simulator': '模拟版（禁止添加真实设备）',
        'real': '真实版（首次登录强制修改密码）',
    }.get(edition, f'标准态 ({mode})')

    print(f"版本: {edition_label} | 地址: http://localhost:{port}")
    if edition == 'real':
        print("安全提示: 真实版首次登录请立即修改初始密码；按 Ctrl+C 停止")
    else:
        print("账号: admin / admin123 | 按 Ctrl+C 停止")

    # 自动开浏览器（支持 --no-browser 用于脚本/无头验证）
    if '--no-browser' not in sys.argv:
        threading.Thread(target=open_browser, args=(port,), daemon=True).start()

    from run import main as run_main
    run_main()


if __name__ == '__main__':
    main()
