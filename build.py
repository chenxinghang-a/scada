"""
打包脚本：SCADA 系统 → 单个 exe（自动开浏览器）

零删除设计（勿改）：
    本机环境注入了批量删除保护，`shutil.rmtree('dist')` 之类的清理会被
    弹窗拦截（SAFE_DELETE_BULK_CONFIRM_REQUIRED → SystemExit 1）。
    因此本脚本**从不删除任何目录**，改为每次构建输出到带版本号的独立目录：

        构建产物   dist-scada-<VERSION>/SCADA.exe
        工作目录   build-scada-<VERSION>/

    版本变了就换个目录，天然隔离；同版本重复构建时用
    PyInstaller 自带的 ``--noconfirm`` 让它自己覆盖同名文件
    （PyInstaller 覆盖不触发环境的批量删除保护，它走的是单文件写路径）。

    不再需要"先 mv 成 .prev 再删"这种打补丁手法。
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent

EDITION_SPECS = {
    'sim': {
        'edition': 'simulator',
        'exe_name': 'SCADA-Sim',
        'setup_name': 'SCADA-Sim-Setup',
        'runtime_dir': 'scada_sim_runtime',
        'label': '模拟版 (Simulator Edition)',
    },
    'real': {
        'edition': 'real',
        'exe_name': 'SCADA-Real',
        'setup_name': 'SCADA-Real-Setup',
        'runtime_dir': 'scada_real_runtime',
        'label': '真实版 (Real Edition)',
    },
}


def _read_version() -> str:
    """读取 VERSION 文件（与后端运行时同一真源）。"""
    vf = PROJECT_ROOT / 'VERSION'
    try:
        return vf.read_text(encoding='utf-8').strip() or 'dev'
    except OSError:
        return 'dev'


def _write_marker_file(work_dir: Path, edition_value: str) -> Path:
    marker_dir = work_dir / 'edition_marker'
    marker_dir.mkdir(parents=True, exist_ok=True)
    marker = marker_dir / 'EDITION'
    marker.write_text(f"{edition_value}\n", encoding='utf-8')
    return marker


def _build_one_edition(key: str, version: str, release_dir: Path | None) -> Path:
    spec = EDITION_SPECS[key]
    edition_val = spec['edition']
    exe_name = spec['exe_name']
    tag = f"scada-{key}-{version}"
    dist_dir = PROJECT_ROOT / f"dist-{tag}"
    work_dir = PROJECT_ROOT / f"build-{tag}"
    spec_dir = work_dir

    print("=" * 50)
    print(f"  SCADA 系统打包 —— {spec['label']}")
    print(f"  版本: {version} | 标识: {edition_val}")
    print(f"  输出: {dist_dir.relative_to(PROJECT_ROOT)}")
    print("=" * 50)

    marker_file = _write_marker_file(work_dir, edition_val)

    data_dirs = [
        '模板', '静态资源', '配置', 'core', '采集层', '存储层',
        '报警层', '展示层', '智能层', '用户层', 'timeseries', 'tools',
        # round 377：工厂插件目录必须随包分发（否则 exe 里找不到 example/自写插件）
        '扩展',
    ]

    cmd = [
        sys.executable, '-m', 'PyInstaller',
        '--onefile', '--name', exe_name, '--console', '--noconfirm',
        # 关键：显式指定输出/工作/配置目录，避免落到默认的 dist/ 与 build/
        '--distpath', str(dist_dir),
        '--workpath', str(work_dir),
        '--specpath', str(spec_dir),
        '--add-data', f'{marker_file};.',
    ]

    for d in data_dirs:
        dp = PROJECT_ROOT / d
        if dp.exists():
            cmd.extend(['--add-data', f'{dp};{d}'])

    # round 354：**`VERSION` 必须一起打进去**。
    # `core/version.py` 用 `Path(__file__).parent.parent / 'VERSION'` 定位，
    # 冻结后即 `_internal/VERSION`；两个 `.spec` 都加了它，唯独这条
    # `--onefile` 路径漏了 → `build.py` 打出的 SCADA.exe 启动后版本号退化成
    # `0.0.0`（界面、`/api/health/status`、升级检查全显示 0.0.0）。
    for f in ['paths.py', 'config.py', 'VERSION']:
        fp = PROJECT_ROOT / f
        if fp.exists():
            cmd.extend(['--add-data', f'{fp};.'])

    for imp in ['flask', 'flask_socketio', 'socketio', 'engineio',
                'pymodbus', 'asyncua', 'paho.mqtt', 'jwt', 'bcrypt',
                'pandas', 'numpy', 'yaml', 'loguru', 'apscheduler',
                'openpyxl', 'dotenv', 'requests', 'psutil']:
        cmd.extend(['--hidden-import', imp])

    for exc in ['tkinter', 'matplotlib', 'PIL']:
        cmd.extend(['--exclude-module', exc])

    cmd.append('launcher.py')
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))

    exe = dist_dir / f'{exe_name}.exe'
    if result.returncode == 0 and exe.exists():
        size_mb = exe.stat().st_size / (1024 * 1024)
        rt_dir = dist_dir / spec['runtime_dir']
        for d in ['data', 'logs', 'exports']:
            (rt_dir / d).mkdir(parents=True, exist_ok=True)
        if not (rt_dir / '.env').exists() and (PROJECT_ROOT / '.env.example').exists():
            shutil.copy2(PROJECT_ROOT / '.env.example', rt_dir / '.env')

        if release_dir is not None:
            release_dir.mkdir(parents=True, exist_ok=True)
            out_exe = release_dir / f"{exe_name}-{version}.exe"
            shutil.copy2(exe, out_exe)

        print(f"\n{'=' * 50}")
        print(f"  打包成功: {exe}")
        print(f"  大小: {size_mb:.1f} MB")
        print(f"  运行目录隔离: {rt_dir.relative_to(PROJECT_ROOT)}")
        print(f"  双击 {exe.name} 自动启动并打开浏览器")
        print(f"{'=' * 50}")
        return exe

    print(f"\n打包失败（{exe_name} PyInstaller returncode={result.returncode}）")
    # CI 靠退出码判成败；只打印文字会让失败流水线显示绿色
    raise SystemExit(1)


def _find_makensis() -> Path | None:
    """查找 NSIS 编译器 makensis.exe（环境变量 > PATH > 标准安装目录 > electron-builder 缓存）。"""
    env_path = os.environ.get('SCADA_MAKENSIS')
    if env_path:
        cand = Path(env_path.strip().strip('"'))
        if cand.is_file():
            return cand

    which_path = shutil.which('makensis')
    if which_path:
        cand = Path(which_path)
        if cand.is_file():
            return cand

    for fixed in (
        Path(r'C:\Program Files (x86)\NSIS\makensis.exe'),
        Path(r'C:\Program Files\NSIS\makensis.exe'),
    ):
        if fixed.is_file():
            return fixed

    cache_root = Path.home() / 'AppData' / 'Local' / 'electron-builder' / 'Cache' / 'nsis'
    if cache_root.is_dir():
        cached = sorted(cache_root.glob('*/Bin/makensis.exe'), reverse=True)
        for cand in cached:
            if cand.is_file():
                return cand
    return None


def _to_vi_version(version: str) -> str:
    """将版本串规整为 NSIS VIProductVersion 所需的四段式数字 X.X.X.X。"""
    nums = re.findall(r'\d+', version or '')
    parts = (nums + ['0', '0', '0', '0'])[:4]
    return '.'.join(parts)


def _build_nsis_installer(
    key: str,
    version: str,
    exe_path: Path,
    out_dir: Path,
    makensis: Path,
) -> Path:
    """使用参数化 NSIS 脚本为指定版本构建独立 Windows 安装包。"""
    nsi_script = PROJECT_ROOT / 'installer' / 'scada-backend.nsi'
    if not nsi_script.is_file():
        print(f"\nNSIS 脚本不存在: {nsi_script}")
        raise SystemExit(1)

    spec = EDITION_SPECS[key]
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{spec['setup_name']}-{version}.exe"

    cmd = [
        str(makensis),
        '/NOCD',
        '/INPUTCHARSET', 'UTF8',
        f"-DEDITION={spec['edition']}",
        f"-DEXE_FILE={exe_path.name}",
        f"-DSRC_DIR={exe_path.parent}",
        f"-DOUT_FILE={out_file}",
        f"-DVERSION={version}",
        f"-DVI_VERSION={_to_vi_version(version)}",
        str(nsi_script),
    ]
    print(f"\n正在编译 {spec['label']} NSIS 安装包: {out_file.name}")
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    if result.returncode != 0 or not out_file.is_file():
        print(f"\nNSIS 安装包编译失败（{spec['setup_name']} returncode={result.returncode}）")
        raise SystemExit(1)

    size_mb = out_file.stat().st_size / (1024 * 1024)
    print(f"  已产出安装程序: {out_file} ({size_mb:.1f} MB)")
    return out_file


def _package_dual_onedir_zips(version: str, release_dir: Path) -> None:
    """基于 dist/scada-backend 分别封装带版本标记的独立 onedir 压缩包。"""
    onedir_src = PROJECT_ROOT / 'dist' / 'scada-backend'
    if not (onedir_src / 'scada-backend.exe').is_file():
        return
    release_dir.mkdir(parents=True, exist_ok=True)
    skip_dirs = {'logs', 'data', 'exports', '__pycache__', 'backups', 'metrics'}
    for key, spec in EDITION_SPECS.items():
        zip_path = release_dir / f"scada-backend-{key}-{version}.zip"
        with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(onedir_src.rglob('*')):
                rel = item.relative_to(onedir_src)
                if any(part in skip_dirs for part in rel.parts):
                    continue
                if item.is_file():
                    if rel.as_posix() in ('_internal/EDITION', 'EDITION', '_internal/.env', '.env'):
                        continue
                    zf.write(item, rel.as_posix())
            zf.writestr('_internal/EDITION', f"{spec['edition']}\n")
        print(f"  已产出独立版后端包: {zip_path}")


def build(argv=None):
    parser = argparse.ArgumentParser(description='构建独立双版本后端安装包 (Sim / Real)')
    parser.add_argument('--edition', choices=['sim', 'real', 'both'], default='both',
                        help='构建目标版本（默认 both：同时构建模拟版与真实版）')
    parser.add_argument('--skip-pip', action='store_true',
                        help='跳过 pip install pyinstaller 检查')
    parser.add_argument('--release-dir', default='dist/release-backend',
                        help='双版本发布归档输出目录（默认 dist/release-backend）')
    parser.add_argument('--installer', dest='installer', action='store_true', default=None,
                        help='强制生成 Windows NSIS 安装包（找不到 makensis 时失败退出）')
    parser.add_argument('--no-installer', dest='installer', action='store_false',
                        help='跳过生成 Windows NSIS 安装包')
    args = parser.parse_args(argv)

    version = _read_version()
    if not args.skip_pip:
        # 安装失败必须中止：继续往下跑只会在 PyInstaller 阶段报一个无关错误
        install = subprocess.run(
            [sys.executable, '-m', 'pip', 'install', 'pyinstaller', '-q'])
        if install.returncode != 0:
            print(f"\n依赖安装失败（pip returncode={install.returncode}）")
            raise SystemExit(1)

    release_dir = PROJECT_ROOT / args.release_dir if args.release_dir else None
    targets = ['sim', 'real'] if args.edition == 'both' else [args.edition]
    built_pairs = [(k, _build_one_edition(k, version, release_dir)) for k in targets]
    if release_dir is not None:
        _package_dual_onedir_zips(version, release_dir)

    if args.installer is not False:
        makensis = _find_makensis()
        if makensis is None:
            if args.installer is True:
                print("\n未找到 NSIS 编译器 makensis.exe（可通过 SCADA_MAKENSIS 指定路径）")
                raise SystemExit(1)
            print("\n提示: 未检测到 makensis.exe，跳过 NSIS 安装包生成（可传 --no-installer 抑制）")
        else:
            print(f"\n检测到 NSIS 编译器: {makensis}")
            for key, exe_path in built_pairs:
                out_dir = release_dir if release_dir is not None else exe_path.parent
                _build_nsis_installer(key, version, exe_path, out_dir, makensis)

    return [exe_path for _, exe_path in built_pairs]


if __name__ == '__main__':
    build()
