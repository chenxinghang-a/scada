# -*- coding: utf-8 -*-
"""双版本独立后端（SCADA-Sim.exe & SCADA-Real.exe）同目录并发实测脚本。

在同一个共享工作目录中同时启动：
  - ``SCADA-Sim.exe --no-browser``（默认端口 5000，隔离目录 ``scada_sim_runtime/``）
  - ``SCADA-Real.exe --no-browser``（默认端口 5001，隔离目录 ``scada_real_runtime/``）

验证项：
  1. 端口与运行目录隔离（各自写入独立的数据库与 ``runtime.json``，互不干扰）；
  2. ``GET /api/health/status`` 自报版本与运行形态（``simulator`` / ``real``）一致；
  3. 模拟版默认账号可直接登录（HTTP 200），但：
     - ``POST /api/devices`` 返回 403 ``SIMULATOR_NO_REAL_DEVICE``；
     - ``POST /api/system/simulation-mode`` 返回 403 ``EDITION_LOCKED``；
  4. 真实版首次登录返回 403 ``must_change_password``，且改密前访问业务接口被
     403 ``MUST_CHANGE_PASSWORD`` 阻断；调用 ``POST /api/auth/force-change-password``
     设置强口令后重新登录成功（HTTP 200），且真实版锁定 ``simulation_mode=False``；
  5. 结束时整树杀掉两个后端进程，不留孤儿进程。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
import paths  # noqa: E402

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_version() -> str:
    vf = PROJECT_ROOT / "VERSION"
    try:
        return vf.read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


def _discover_exe(edition_key: str, version: str) -> Path | None:
    exe_name = "SCADA-Sim" if edition_key == "sim" else "SCADA-Real"
    candidates = [
        PROJECT_ROOT / f"dist-scada-{edition_key}-{version}" / f"{exe_name}.exe",
        PROJECT_ROOT / "dist" / "release-backend" / f"{exe_name}-{version}.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.socket() as sock:
            sock.settimeout(0.4)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    headers: dict[str, str] = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(1 << 20).decode("utf-8", "replace")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read(1 << 20).decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except ValueError:
            body = {"raw": raw}
        return int(exc.code), body


def _kill_tree(pid: int) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                check=False,
            )
        else:
            subprocess.run(["pkill", "-P", str(pid)], capture_output=True, check=False)
            os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _wait_for_health(
    proc: subprocess.Popen[bytes],
    port: int,
    expected_edition: str,
    expected_version: str | None,
    timeout: float,
    log_path: Path,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/api/health/status"
    last_err = "port not ready"
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            tail_txt = _read_log_tail(log_path)
            raise RuntimeError(
                f"{expected_edition} 进程在健康就绪前退出 (rc={rc})\n--- 日志尾部 ---\n{tail_txt}"
            )
        if _is_port_open(port):
            try:
                status, body = _http_json("GET", url, timeout=5.0)
                if status == 200 and isinstance(body, dict) and body.get("success") is True:
                    data = body.get("data") or {}
                    if data.get("global_status") == "unhealthy":
                        raise RuntimeError(f"{expected_edition} 健康状态为 unhealthy: {body}")
                    if data.get("edition") != expected_edition:
                        raise RuntimeError(
                            f"{expected_edition} 自报 edition={data.get('edition')!r} "
                            f"!= {expected_edition!r}"
                        )
                    if expected_version and data.get("version") != expected_version:
                        raise RuntimeError(
                            f"{expected_edition} 自报 version={data.get('version')!r} "
                            f"!= {expected_version!r}"
                        )
                    return data
                last_err = f"HTTP {status}: {body}"
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
        time.sleep(0.8)

    tail_txt = _read_log_tail(log_path)
    raise TimeoutError(
        f"等待 {expected_edition} (127.0.0.1:{port}) 就绪超时 ({timeout:.0f}s): {last_err}\n"
        f"--- 日志尾部 ---\n{tail_txt}"
    )


def _read_log_tail(log_path: Path, limit: int = 3000) -> str:
    try:
        txt = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(无法读取日志)"
    return txt[-limit:] if len(txt) > limit else txt


def _verify_simulator(
    base_url: str,
    shared_dir: Path,
    sim_port: int,
    admin_password: str,
) -> None:
    print("\n[检查] 模拟版隔离目录与接口守卫...")
    rt_dir = shared_dir / "scada_sim_runtime"
    if not rt_dir.is_dir():
        raise AssertionError(f"缺少模拟版隔离目录: {rt_dir}")
    sim_db = rt_dir / "data" / Path(paths.get_db_path("simulated")).name
    if not sim_db.is_file():
        raise AssertionError(f"缺少模拟版数据库: {sim_db}")
    rt_json = rt_dir / "data" / "runtime.json"
    if not rt_json.is_file():
        raise AssertionError(f"缺少模拟版 runtime.json: {rt_json}")
    rt_meta = json.loads(rt_json.read_text(encoding="utf-8"))
    if rt_meta.get("port") != sim_port or rt_meta.get("edition") != "simulator":
        raise AssertionError(f"模拟版 runtime.json 异常: {rt_meta}")

    status, login_body = _http_json(
        "POST",
        f"{base_url}/api/auth/login",
        {"username": "admin", "password": admin_password},
    )
    if status != 200 or not login_body.get("token"):
        raise AssertionError(f"模拟版默认账号登录失败: HTTP {status} {login_body}")
    if login_body.get("edition") != "simulator":
        raise AssertionError(f"模拟版登录响应 edition 异常: {login_body}")
    token = login_body["token"]
    print("  [OK] 模拟版默认账号登录成功 (200)")

    dev_status, dev_body = _http_json(
        "POST",
        f"{base_url}/api/devices",
        {
            "id": "real_plc_probe",
            "name": "RealPLCProbe",
            "protocol": "modbus_tcp",
            "host": "192.168.1.99",
            "port": 502,
        },
        token=token,
    )
    if dev_status != 403 or dev_body.get("code") != "SIMULATOR_NO_REAL_DEVICE":
        raise AssertionError(
            f"模拟版 POST /api/devices 应返回 403 SIMULATOR_NO_REAL_DEVICE，"
            f"实际: HTTP {dev_status} {dev_body}"
        )
    print("  [OK] 模拟版禁止添加真实设备 (403 SIMULATOR_NO_REAL_DEVICE)")

    mode_status, mode_body = _http_json(
        "POST",
        f"{base_url}/api/system/simulation-mode",
        {"simulation_mode": False},
        token=token,
    )
    if mode_status != 403 or mode_body.get("code") != "EDITION_LOCKED":
        raise AssertionError(
            f"模拟版切换模式应返回 403 EDITION_LOCKED，实际: HTTP {mode_status} {mode_body}"
        )
    print("  [OK] 模拟版禁止切换运行模式 (403 EDITION_LOCKED)")


def _verify_real(
    base_url: str,
    shared_dir: Path,
    real_port: int,
    admin_password: str,
    new_password: str,
) -> None:
    print("\n[检查] 真实版隔离目录、强制改密闸门与锁定状态...")
    rt_dir = shared_dir / "scada_real_runtime"
    if not rt_dir.is_dir():
        raise AssertionError(f"缺少真实版隔离目录: {rt_dir}")
    real_db = rt_dir / "data" / Path(paths.get_db_path("real")).name
    if not real_db.is_file():
        raise AssertionError(f"缺少真实版数据库: {real_db}")
    rt_json = rt_dir / "data" / "runtime.json"
    if not rt_json.is_file():
        raise AssertionError(f"缺少真实版 runtime.json: {rt_json}")
    rt_meta = json.loads(rt_json.read_text(encoding="utf-8"))
    if rt_meta.get("port") != real_port or rt_meta.get("edition") != "real":
        raise AssertionError(f"真实版 runtime.json 异常: {rt_meta}")

    status, login_body = _http_json(
        "POST",
        f"{base_url}/api/auth/login",
        {"username": "admin", "password": admin_password},
    )
    if (
        status != 403
        or not login_body.get("must_change_password")
        or not login_body.get("token")
    ):
        raise AssertionError(
            f"真实版首次登录应返回 403 must_change_password 且带改密令牌，实际: HTTP {status} {login_body}"
        )
    if login_body.get("edition") != "real":
        raise AssertionError(f"真实版登录响应 edition 异常: {login_body}")
    init_token = login_body["token"]
    print("  [OK] 真实版首次登录触发 403 must_change_password")

    gate_status, gate_body = _http_json(
        "GET",
        f"{base_url}/api/system/status",
        token=init_token,
    )
    if gate_status != 403 or gate_body.get("code") != "MUST_CHANGE_PASSWORD":
        raise AssertionError(
            f"真实版未改密前应拒绝业务接口 (403 MUST_CHANGE_PASSWORD)，"
            f"实际: HTTP {gate_status} {gate_body}"
        )
    print("  [OK] 真实版未改密前业务接口被 403 MUST_CHANGE_PASSWORD 阻断")

    chg_status, chg_body = _http_json(
        "POST",
        f"{base_url}/api/auth/force-change-password",
        {"username": "admin", "new_password": new_password},
        token=init_token,
    )
    if chg_status != 200 or not chg_body.get("success"):
        raise AssertionError(f"真实版强制改密失败: HTTP {chg_status} {chg_body}")
    print("  [OK] 真实版强制改密成功 (200)")

    re_status, re_body = _http_json(
        "POST",
        f"{base_url}/api/auth/login",
        {"username": "admin", "password": new_password},
    )
    if re_status != 200 or not re_body.get("token"):
        raise AssertionError(f"真实版使用新密码重新登录失败: HTTP {re_status} {re_body}")
    new_token = re_body["token"]
    print("  [OK] 真实版新密码登录成功 (200)")

    sys_status, sys_body = _http_json(
        "GET",
        f"{base_url}/api/system/status",
        token=new_token,
    )
    if sys_status != 200:
        raise AssertionError(f"真实版改密后访问 /api/system/status 失败: HTTP {sys_status} {sys_body}")
    if (
        sys_body.get("edition") != "real"
        or sys_body.get("edition_locked") is not True
        or sys_body.get("simulation_mode") is not False
    ):
        raise AssertionError(f"真实版系统状态异常: {sys_body}")
    print("  [OK] 真实版系统状态校验通过 (edition=real, edition_locked=True, simulation_mode=False)")

    mode_status, mode_body = _http_json(
        "POST",
        f"{base_url}/api/system/simulation-mode",
        {"simulation_mode": True},
        token=new_token,
    )
    if mode_status != 403 or mode_body.get("code") != "EDITION_LOCKED":
        raise AssertionError(
            f"真实版切换模式应返回 403 EDITION_LOCKED，实际: HTTP {mode_status} {mode_body}"
        )
    print("  [OK] 真实版禁止切换到模拟模式 (403 EDITION_LOCKED)")


def verify_dual_editions(
    sim_exe: Path,
    real_exe: Path,
    *,
    shared_dir: Path | None = None,
    sim_port: int = 5000,
    real_port: int = 5001,
    timeout: float = 90.0,
    expect_version: str | None = None,
    admin_password: str = "admin123",
    new_real_password: str = "ScadaReal#2026",
    keep_workdir: bool = False,
) -> int:
    """在共享工作目录中并发启动 Sim 与 Real 双 exe 并完成全套契约校验。"""
    for label, exe_path in (("SCADA-Sim", sim_exe), ("SCADA-Real", real_exe)):
        if not exe_path.is_file():
            print(f"[FAIL] {label} 可执行文件不存在: {exe_path}", file=sys.stderr)
            return 1

    for label, port in (("Sim", sim_port), ("Real", real_port)):
        if _is_port_open(port):
            print(
                f"[FAIL] {label} 目标端口 127.0.0.1:{port} 已被占用，请先停止已有进程",
                file=sys.stderr,
            )
            return 1

    temp_created = shared_dir is None
    work_dir = Path(tempfile.mkdtemp(prefix="scada-dual-verify-")) if shared_dir is None else shared_dir
    work_dir.mkdir(parents=True, exist_ok=True)

    staged_sim = work_dir / "SCADA-Sim.exe"
    staged_real = work_dir / "SCADA-Real.exe"
    if sim_exe.resolve() != staged_sim.resolve():
        shutil.copy2(sim_exe, staged_sim)
    if real_exe.resolve() != staged_real.resolve():
        shutil.copy2(real_exe, staged_real)

    sim_log = work_dir / "verify_sim.log"
    real_log = work_dir / "verify_real.log"

    child_env = os.environ.copy()
    for var in (
        "SCADA_EDITION",
        "SCADA_DATA_DIR",
        "SCADA_CONFIG_DIR",
        "SCADA_LOG_DIR",
        "SCADA_PORT",
        "SCADA_REAL_PORT",
    ):
        child_env.pop(var, None)
    if sim_port != 5000:
        child_env["SCADA_PORT"] = str(sim_port)
    if real_port != 5001:
        child_env["SCADA_REAL_PORT"] = str(real_port)

    print(f"共享工作目录 : {work_dir}")
    print(f"Sim  exe    : {staged_sim} (port={sim_port})")
    print(f"Real exe    : {staged_real} (port={real_port})")
    print(f"期望版本    : {expect_version or '(未指定)'}")

    procs: list[subprocess.Popen[bytes]] = []
    passed = False
    try:
        with open(sim_log, "wb") as sim_f, open(real_log, "wb") as real_f:
            sim_proc = subprocess.Popen(
                [str(staged_sim), "--no-browser"],
                cwd=str(work_dir),
                env=child_env,
                stdout=sim_f,
                stderr=subprocess.STDOUT,
            )
            procs.append(sim_proc)
            real_proc = subprocess.Popen(
                [str(staged_real), "--no-browser"],
                cwd=str(work_dir),
                env=child_env,
                stdout=real_f,
                stderr=subprocess.STDOUT,
            )
            procs.append(real_proc)

            sim_health = _wait_for_health(
                sim_proc, sim_port, "simulator", expect_version, timeout, sim_log
            )
            print(
                f"[OK] Sim  /api/health/status 就绪: "
                f"edition={sim_health.get('edition')}, version={sim_health.get('version')}"
            )
            real_health = _wait_for_health(
                real_proc, real_port, "real", expect_version, timeout, real_log
            )
            print(
                f"[OK] Real /api/health/status 就绪: "
                f"edition={real_health.get('edition')}, version={real_health.get('version')}"
            )

        _verify_simulator(f"http://127.0.0.1:{sim_port}", work_dir, sim_port, admin_password)
        _verify_real(
            f"http://127.0.0.1:{real_port}",
            work_dir,
            real_port,
            admin_password,
            new_real_password,
        )
        print("\n[PASS] 双版本独立后端同目录并发隔离与全套接口校验通过！")
        passed = True
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"\n[FAIL] 双版本校验失败: {exc}", file=sys.stderr)
        return 1
    finally:
        for proc in procs:
            _kill_tree(proc.pid)
        for proc in procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

        if temp_created and passed and not keep_workdir:
            try:
                shutil.rmtree(work_dir, ignore_errors=True)
            except (OSError, SystemExit):
                pass
        elif not passed or keep_workdir:
            print(f"调试目录已保留: {work_dir}")


def main(argv: list[str] | None = None) -> int:
    version = _read_version()
    parser = argparse.ArgumentParser(
        description="同目录并发实测 SCADA-Sim.exe 与 SCADA-Real.exe 双版本隔离与安全契约"
    )
    parser.add_argument("--sim-exe", type=Path, default=None, help="SCADA-Sim.exe 路径")
    parser.add_argument("--real-exe", type=Path, default=None, help="SCADA-Real.exe 路径")
    parser.add_argument("--shared-dir", type=Path, default=None, help="共享运行目录（默认新建临时目录）")
    parser.add_argument("--sim-port", type=int, default=5000, help="模拟版期望端口（默认 5000）")
    parser.add_argument("--real-port", type=int, default=5001, help="真实版期望端口（默认 5001）")
    parser.add_argument("--timeout", type=float, default=90.0, help="启动等待超时秒数（默认 90）")
    parser.add_argument("--expect-version", default=version, help="期望版本号（默认读取 VERSION）")
    parser.add_argument(
        "--admin-password",
        default=os.environ.get("SCADA_ADMIN_PASSWORD", "admin123"),
        help="初始管理员密码（默认 admin123）",
    )
    parser.add_argument(
        "--new-real-password",
        default="ScadaReal#2026",
        help="真实版强制改密测试的新强密码（默认 ScadaReal#2026）",
    )
    parser.add_argument("--keep-workdir", action="store_true", help="通过后也保留共享临时目录")
    args = parser.parse_args(argv)

    sim_exe = args.sim_exe or _discover_exe("sim", version)
    real_exe = args.real_exe or _discover_exe("real", version)
    if sim_exe is None or real_exe is None:
        print(
            "[FAIL] 未找到双版本 exe，请先运行 `python build.py --edition both` "
            "或通过 --sim-exe / --real-exe 显式指定路径。",
            file=sys.stderr,
        )
        return 1

    return verify_dual_editions(
        sim_exe,
        real_exe,
        shared_dir=args.shared_dir,
        sim_port=args.sim_port,
        real_port=args.real_port,
        timeout=args.timeout,
        expect_version=args.expect_version,
        admin_password=args.admin_password,
        new_real_password=args.new_real_password,
        keep_workdir=args.keep_workdir,
    )


if __name__ == "__main__":
    raise SystemExit(main())
