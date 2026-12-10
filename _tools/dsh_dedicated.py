"""Prepare and verify the project-owned DeepSeek Harness instance."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path, PurePosixPath
from queue import Empty, Queue
import re
import shutil
from stat import FILE_ATTRIBUTE_REPARSE_POINT
import subprocess
import sys
import tarfile
from threading import Thread
import time
from urllib.parse import urljoin, urlsplit
from uuid import uuid4


PROJECT = Path(__file__).resolve(strict=True).parents[1]
ROOT = PROJECT / ".runtime/dsh-worldanalysis"
RUNTIME = ROOT / "runtime"
HOME_DIR = ROOT / "home"
PROFILE = "worldanalysis-dedicated"
PROFILE_MANIFEST = HOME_DIR / "profiles" / PROFILE / "package.json"
PROFILE_BUNDLES = {"@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app", "dsh-mcp-bridge-server"}
MARKET_BUNDLE = "@deepseek-ai/dsh-experimental-plugin-market-bundle"
BUNDLE = PROJECT / ".runtime/v4-dsh-bridge-install/dsh-mcp-bridge-server-1.1.0.tgz"
BUNDLE_SHA256S = frozenset({
    "9c4633e05295a5393c3470985b99fe60280a071849b3d839b9611411805d7044",
    "1eb8ca7284f9bfca4d4e0c801f3e7e252e4a72d55592bfb29ceb03d4fa80e2b3",
})
PLUGIN = ROOT / "plugins/dsh-mcp-bridge"
BRIDGE = ROOT / "bridge"
DISCOVERY = BRIDGE / "mcp-bridge.json"
DESKTOP_MANIFEST = HOME_DIR / "profiles/desktop/package.json"
DESKTOP_DISCOVERY = ROOT / "desktop-bridge/mcp-bridge.json"
DESKTOP_READBACK_BINDING = ROOT / "desktop-session-readback.json"
NETDISK_CREDENTIAL_RECORD = ROOT / "desktop-netdisk-credentials/access-token.dpapi"
BROWSER_ELECTRON_VERSION = "44.10.2"
BROWSER_ELECTRON_ROOT = ROOT / "browser-runtime" / f"electron-{BROWSER_ELECTRON_VERSION}"
BROWSER_ELECTRON_RECORD = BROWSER_ELECTRON_ROOT.with_name(f"{BROWSER_ELECTRON_ROOT.name}.json")
DISPATCH_LOCK = PROJECT / '.runtime/v4-dsh-control-dispatches/.active-dispatch.json'
CHECKPOINT = ROOT / "readiness.json"
ISOLATION_PATCH = ROOT / "config/runtime-isolation.yml"
DESKTOP_EXE = "DeepSeek Harness.exe"
DESKTOP_PUBLISHER = "Hangzhou DeepSeek Artificial Intelligence Co., Ltd."
CLI_ASAR = "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
INTEGRITY_FILES = (DESKTOP_EXE, "resources/app.asar")
MAX_RESPONSE = 1_048_576
WEB_LAUNCH = re.compile(rb"dsh web: (http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9_-]+)")
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
DEVICE_NAME = re.compile(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", re.IGNORECASE)
DSH_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
DOWNLOAD_RUNNER_SAMPLE = b'Worldanalysis dedicated download runner\n'
DOWNLOAD_FIXTURE_URL = 'http://127.0.0.1:8782/'
CLOUD_DESTINATION_READBACK = 'dedicated_cloud_destination_readback'
READBACK_KINDS = frozenset({'dedicated_local_readback', 'dedicated_transfer_readback',
                            'dedicated_download_runner_readback', CLOUD_DESTINATION_READBACK,
                            'dedicated_storage_readback'})


def exact(path):
    info = path.lstat()
    if (path.resolve(strict=True) != path or path.is_symlink()
            or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("项目运行路径包含重解析点")
    return path


def project_directory(path):
    if not path.is_relative_to(PROJECT):
        raise ValueError("运行数据必须位于 Worldanalysis 内")
    relative = path.relative_to(PROJECT)
    for parent in (*reversed(relative.parents), relative):
        current = PROJECT / parent
        current.mkdir(exist_ok=True)
        if not exact(current).is_dir():
            raise ValueError("运行目录不可用")
    return path


def read_record_bytes(path, limit=MAX_RESPONSE):
    with exact(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("运行记录超出读取范围")
    return raw


def read_json(path):
    return json.loads(read_record_bytes(path))


def write_json(path, value):
    project_directory(path.parent)
    if path.exists():
        exact(path)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temp.replace(path)


def create_record(path, value):
    project_directory(path.parent)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def digest(path):
    with exact(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def launcher_lock():
    import msvcrt

    path = project_directory(ROOT) / "launcher.lock"
    if path.exists():
        exact(path)
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError("专用 DSH 另一项准备或验证正在执行") from error
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def signed_distribution(source):
    executable = exact(source / DESKTOP_EXE)
    env = {**os.environ, "WORLDANALYSIS_DSH_DISTRIBUTION_EXE": str(executable)}
    command = (
        "$s=Get-AuthenticodeSignature -FilePath $env:WORLDANALYSIS_DSH_DISTRIBUTION_EXE\n"
        "[pscustomobject]@{valid=($s.Status -eq 'Valid');subject=$s.SignerCertificate.Subject;"
        "version=(Get-Item -LiteralPath $env:WORLDANALYSIS_DSH_DISTRIBUTION_EXE).VersionInfo.ProductVersion}"
        " | ConvertTo-Json -Compress"
    )
    powershell = shutil.which("pwsh") or "powershell.exe"
    output = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", command],
                            env=env, capture_output=True, text=True, timeout=25, check=True)
    signer = json.loads(output.stdout)
    if signer.get("valid") is not True or DESKTOP_PUBLISHER not in (signer.get("subject") or ""):
        raise ValueError("请提供已安装且签名有效的 DeepSeek Harness 官方发行目录")
    return signer["version"]


def distribution_files(source):
    for item in source.iterdir():
        if item.name in {"locales", "resources"}:
            exact(item)
            for child in item.rglob("*"):
                exact(child)
                if child.is_file() and child.name not in {"app-update.yml", "elevate.exe"}:
                    yield child
        elif item.is_file() and not item.name.startswith("Uninstall"):
            yield exact(item)


def copy_distribution(source):
    source = exact(source.resolve(strict=True))
    version = signed_distribution(source)
    destination = project_directory(RUNTIME)
    if (ROOT / "runtime.json").exists():
        existing = check_runtime()
        if existing["version"] == version and all(
                digest(source / name) == existing["files_sha256"][name] for name in INTEGRITY_FILES):
            return existing
        raise ValueError("专用运行目录已有不同版本，请先对照升级记录")
    files = size = 0
    for item in distribution_files(source):
        target = destination / item.relative_to(source)
        project_directory(target.parent)
        length = item.stat().st_size
        if target.exists():
            if not exact(target).is_file() or digest(item) != digest(target):
                raise ValueError("专用运行目录已有不同版本，请先对照升级记录")
        else:
            shutil.copy2(item, target)
        files += 1
        size += length
    record = {"version": version, "files": files, "bytes": size,
              "files_sha256": {name: digest(destination / name) for name in INTEGRITY_FILES}}
    write_json(ROOT / "runtime.json", record)
    return record


def stage_plugin():
    if digest(BUNDLE) not in BUNDLE_SHA256S:
        raise ValueError("项目已有 MCP 插件包的指纹不匹配")
    project_directory(PLUGIN)
    with tarfile.open(exact(BUNDLE)) as bundle:
        for member in bundle:
            parts = PurePosixPath(member.name).parts
            if not parts or parts[0] != "package" or any(part in {"..", "."} or "\\" in part or ":" in part for part in parts):
                raise ValueError("插件包的路径无效")
            if member.isdir():
                continue
            if not member.isfile() or len(parts) < 2:
                raise ValueError("插件包包含不受支持的项目")
            # The upstream patch targets the general instance. Use the dedicated root instead.
            target = PLUGIN.joinpath(*parts[1:])
            if target.name == "cordis.patch.yml":
                continue
            project_directory(target.parent)
            if target.exists():
                exact(target)
            target.write_bytes(bundle.extractfile(member).read())
    project_directory(BRIDGE)
    write_json(PLUGIN / "cordis.patch.yml", [{"insert": [{"id": "dsh-mcp-bridge", "name": "dsh-mcp-bridge-server",
        "config": {"host": "127.0.0.1", "port": 0, "interactionMode": "ui", "exposeSubagents": False,
                   "exposeZcodeTools": False, "discoveryPath": DISCOVERY.as_posix(),
                   "statePath": (BRIDGE / "mcp-bridge-state.json").as_posix()}}]}])


def cli(*args):
    return [str(exact(RUNTIME / DESKTOP_EXE)), "--expose-internals", str(RUNTIME / CLI_ASAR), *args]


def browser_electron():
    if not BROWSER_ELECTRON_RECORD.exists():
        return None
    try:
        receipt = read_json(BROWSER_ELECTRON_RECORD)
        if (receipt["version"] != BROWSER_ELECTRON_VERSION
                or Path(receipt["destination"]) != BROWSER_ELECTRON_ROOT):
            return None
        program = BROWSER_ELECTRON_ROOT / "electron.exe"
        if receipt.get("verified_location") == "original_installed":
            original = (Path.home() / ".dsh/profiles/desktop/node_modules/electron/dist").resolve(strict=True)
            if original != Path(receipt["source"]):
                return None
            program = original / "electron.exe"
        elif receipt.get("verified_location") != "project_copy":
            return None
        return program if digest(program) == receipt["files"].get("electron.exe") else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def runtime_environment():
    system_keys = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "OS", "PROCESSOR_ARCHITECTURE",
                   "NUMBER_OF_PROCESSORS", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}
    env = {key: value for key, value in os.environ.items() if key.upper() in system_keys}
    npm_config = project_directory(ROOT / "config") / "npmrc"
    if not npm_config.exists():
        with npm_config.open("x", encoding="utf-8") as stream:
            stream.write("update-notifier=false\n")
    temporary = str(project_directory(ROOT / "temp"))
    env.update(DSH_HOME=str(project_directory(HOME_DIR)), ELECTRON_RUN_AS_NODE="1", TEMP=temporary, TMP=temporary,
               npm_config_userconfig=str(exact(npm_config)),
               npm_config_cache=str(project_directory(ROOT / "npm-cache")))
    if browser := browser_electron():
        env["ELECTRON_PATH"] = str(browser)
    return env


def run_cli(name, *args):
    log = project_directory(ROOT / "logs") / f"{name}.log"
    if log.exists():
        exact(log)
    with log.open("wb") as stream:
        outcome = subprocess.run(cli(*args), env=runtime_environment(), cwd=PROJECT,
                                 stdout=stream, stderr=subprocess.STDOUT, timeout=90,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if outcome.returncode:
        raise ValueError(f"专用 DSH {name} 失败，日志在 {log.as_posix()}")


def check_runtime():
    record = read_json(ROOT / "runtime.json")
    if any(digest(RUNTIME / name) != record["files_sha256"][name] for name in INTEGRITY_FILES):
        raise ValueError("专用 DSH 运行发行件已变化，请核对版本后重试")
    return record


def matching_installed_desktop(fingerprints=None):
    import winreg

    uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            key = winreg.OpenKey(hive, uninstall)
        except FileNotFoundError:
            continue
        with key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                try:
                    with winreg.OpenKey(key, winreg.EnumKey(key, index)) as entry:
                        name = winreg.QueryValueEx(entry, "DisplayName")[0]
                        if name != "DeepSeek Harness":
                            continue
                        publisher = winreg.QueryValueEx(entry, "Publisher")[0]
                        location = winreg.QueryValueEx(entry, "InstallLocation")[0]
                    if publisher != DESKTOP_PUBLISHER or not isinstance(location, str) or not Path(location).is_absolute():
                        continue
                    folder = Path(location).resolve(strict=True)
                    if fingerprints is None:
                        signed_distribution(folder)
                        exact(folder / "resources/app.asar")
                    elif any(digest(folder / item) != fingerprints[item] for item in INTEGRITY_FILES):
                        continue
                    return folder
                except (OSError, ValueError, subprocess.SubprocessError):
                    continue
    return None


def existing_desktop_owner(executables, user_data):
    """Identify the owning window from the authenticated G project host."""
    try:
        import psutil
    except ImportError:
        return None
    try:
        discovery = read_json(DESKTOP_DISCOVERY)
        binding = read_desktop_binding()
        observed = bridge_probe(discovery, session_id=binding['session_id'], deadline=time.monotonic() + 1.5)['session']
        if not desktop_session_summary(observed, binding)['identity_verified'] or observed.get('live') is not True:
            return None
        process = psutil.Process(discovery['pid'])
        latest = read_json(DESKTOP_DISCOVERY)
        if any(latest.get(key) != discovery.get(key) for key in ('url', 'pid', 'instanceId', 'running')):
            return None
        for candidate in (process, *process.parents()[:4]):
            image = Path(candidate.exe())
            if image not in executables:
                continue
            directories = [Path(arg.split('=', 1)[1]) for arg in candidate.cmdline()
                           if arg.casefold().startswith('--user-data-dir=')]
            if directories == [user_data] and candidate.is_running():
                return candidate.pid, image
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException, psutil.Error):
        return None
    return None


def desktop_window_readback(pid, executable, *, existing=False):
    helper = exact(PROJECT / '_tools/dsh_desktop_welcome.py')
    arguments = [sys.executable, '-B', '-E', '-X', 'utf8', str(helper), str(pid), str(executable)]
    if existing:
        arguments.append('--existing')
    try:
        result = subprocess.run(arguments, cwd=PROJECT, capture_output=True, text=True,
                                timeout=15 if existing else 17,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        return 'window_readback_timed_out'
    readback = result.stdout.strip()
    known = {'workspace_ready', 'workspace_after_skip', 'workspace_background', 'welcome_entry', 'welcome_setup',
             'welcome_waiting', 'workspace_not_read_back', 'process_exited', 'target_path_unavailable', 'target_path_mismatch'}
    ready = {'workspace_ready', 'workspace_after_skip', 'workspace_background', 'welcome_entry', 'welcome_setup', 'welcome_waiting'}
    if readback not in known or (readback in ready and result.returncode != 0):
        return 'readback_unavailable'
    return readback


def desktop_launch_feedback(readback, log):
    if readback in {'workspace_ready', 'workspace_after_skip'}:
        return 0
    instructions = {
        'workspace_background': '专用工作区已打开。请从 Windows 任务栏切到 DeepSeek Harness。',
        'welcome_entry': '专用 DSH 已打开欢迎页。可选择「添加 API Key」后点「稍后配置」，或按需在应用内登录。',
        'welcome_setup': '专用 DSH 已打开设置页。可点「稍后配置」进入工作区。',
        'welcome_waiting': '专用 DSH 已打开欢迎窗口。请按窗口中实际显示的提示继续。',
    }.get(readback)
    if instructions is not None:
        if sys.stdout is not None:
            print(instructions)
        return 2
    raise ValueError(f'专用 DSH 窗口尚未确认。请先查看任务栏中的原窗口。启动记录位于 {log}')


def start_desktop():
    started = time.monotonic()
    # The current Windows installation can start the registered build when the identical portable copy exits early.
    if (ROOT / "runtime.json").exists():
        runtime = check_runtime()
        folder = matching_installed_desktop(runtime["files_sha256"]) or RUNTIME
        executables = {folder / DESKTOP_EXE, RUNTIME / DESKTOP_EXE}
    else:
        folder = matching_installed_desktop()
        if folder is None:
            raise ValueError("请先安装并打开官方 DeepSeek Harness 桌面版，完成 Windows 安装登记。")
        executables = {folder / DESKTOP_EXE}
    executable = exact(folder / DESKTOP_EXE)
    desktop_data = project_directory(ROOT / "desktop-user-data")
    logs = project_directory(ROOT / "logs")
    log = logs / "desktop-launcher.log"
    if log.exists():
        exact(log)

    def recorded_readback(pid, readback, route):
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        with log.open('a', encoding='utf-8') as output:
            output.write(f'{now} 专用工作区 {pid}: {readback} ({route}, {time.monotonic() - started:.2f}s)\n')
        return desktop_launch_feedback(readback, log)

    if owner := existing_desktop_owner(executables, desktop_data):
        pid, image = owner
        readback = desktop_window_readback(pid, image, existing=True)
        if readback not in {'process_exited', 'workspace_not_read_back'}:
            return recorded_readback(pid, readback, 'existing')

    env = runtime_environment()
    env.pop("ELECTRON_RUN_AS_NODE", None)
    env["DSH_DESKTOP_DIAGNOSTIC_FILE"] = str(logs / "desktop-startup.txt")
    env["DSH_BAIDU_NETDISK_CREDENTIAL_DIR"] = str(project_directory(ROOT / "desktop-netdisk-credentials"))
    env["DSH_INNER_BROWSER_STATE_DIR"] = str(project_directory(ROOT / "desktop-inner-browser"))
    env["BSK_HOME"] = str(project_directory(ROOT / "desktop-browser-skill"))
    process = subprocess.Popen([str(executable), f'--user-data-dir={desktop_data}'], cwd=folder, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stamp = datetime.now().astimezone().isoformat(timespec='seconds')
    with log.open('a', encoding='utf-8') as output:
        output.write(f'{stamp} 已启动 {process.pid} {executable}\n')
    readback = desktop_window_readback(process.pid, executable)
    code = process.poll()
    if code not in (None, 0):
        return recorded_readback(process.pid, f'launch_exit_0x{code:08X}', 'started')
    if code == 0 or readback == 'process_exited':
        if owner := existing_desktop_owner(executables, desktop_data):
            pid, image = owner
            return recorded_readback(pid, desktop_window_readback(pid, image, existing=True), 'single_instance')
        readback = 'single_instance_not_verified'
    return recorded_readback(process.pid, readback, 'started')


def prepare():
    if not PROFILE_MANIFEST.exists():
        run_cli("profile-bootstrap", "--profile", PROFILE, "--from-default-profile", "web", "--dump-config")
    profile = read_json(PROFILE_MANIFEST)
    if "dsh-mcp-bridge-server" not in profile["dsh"]["profile"]["bundles"]:
        store = project_directory(ROOT / "pnpm-store")
        run_cli("plugin-install", "plugin", "--profile", PROFILE, "add", "file:" + PLUGIN.as_posix(),
                "--offline", "--store-dir", str(store))
        profile = read_json(PROFILE_MANIFEST)
    if "dsh-mcp-bridge-server" not in profile["dsh"]["profile"]["bundles"]:
        raise ValueError("专用 Profile 缺少 MCP 插件")
    spill = project_directory(ROOT / "spill")
    write_json(ISOLATION_PATCH, [{"id": "spill-local", "config": {"root": spill.as_posix(), "cleanupPeriodDays": 0}}])


def configure_market(enabled):
    check_runtime()
    manifest = read_json(PROFILE_MANIFEST)
    profile = manifest["dsh"]["profile"]
    before = profile["bundles"]
    if not PROFILE_BUNDLES.issubset(before):
        raise ValueError("请先准备专用 DSH Profile")
    after = [bundle for bundle in before if bundle != MARKET_BUNDLE]
    if enabled:
        after.append(MARKET_BUNDLE)
    if after != before:
        profile["bundles"] = after
        write_json(PROFILE_MANIFEST, manifest)
    try:
        composed = subprocess.run(cli("--profile", PROFILE, "--patch", str(exact(ISOLATION_PATCH)), "--dump-config"),
                                  env=runtime_environment(), cwd=PROJECT, capture_output=True, timeout=25, check=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ids = set(re.findall(rb"^\s*- id: ([a-z0-9-]+)\s*$", composed.stdout, re.MULTILINE))
        market_ids = {b"plugin-market", b"ui-plugin-market"}
        composed_market = market_ids.issubset(ids) if enabled else not (market_ids & ids)
        if not composed_market or b"preset-cordis" not in ids:
            raise ValueError("官方配置组合未读回预期的插件市场和创造预设")
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        if after != before:
            profile["bundles"] = before
            write_json(PROFILE_MANIFEST, manifest)
        raise
    return {"profile": PROFILE, "market_enabled": enabled, "creator_preset": "cordis", "composition_verified": True}


def endpoint(record):
    url = urlsplit(record["url"])
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or url.path != "/mcp"
            or url.username or url.password or url.query or url.fragment or type(record.get("pid")) is not int):
        raise ValueError("专用 DSH 发现记录的地址无效")
    return url.port


def request(port, method, route, headers=None, body=None, *, timeout=3):
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(method, route, body=body, headers=headers or {})
        response = connection.getresponse()
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("MCP 返回超出读取范围")
        return response.status, {key.casefold(): value for key, value in response.headers.items()}, raw
    finally:
        connection.close()


def bridge_identity(record, *, timeout=3):
    port = endpoint(record)
    instance = record.get("instanceId")
    if not isinstance(instance, str) or not instance or record.get("running") is not True or record["pid"] <= 0:
        raise ValueError("专用 DSH 当前未报告运行")
    status, _, raw = request(port, "GET", "/healthz", timeout=timeout)
    health = json.loads(raw)
    if status != 200 or (health.get("pid"), health.get("instanceId")) != (record["pid"], instance):
        raise ValueError("专用 DSH 的发现记录和健康状态不一致")
    return port


def bridge_probe(record, *, session_id=None, deadline=None, recent=False):
    def remaining():
        if deadline is None:
            return 3
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise TimeoutError("专用桌面读回超时")
        return timeout

    port = bridge_identity(record, timeout=remaining())
    token = record.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-fA-F]{16,}", token):
        raise ValueError("专用 DSH 发现记录缺少可核对的本地授权")
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

    def post(serial, method, params, *, unauthenticated=False):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if serial is not None:
            body["id"] = serial
        status, response_headers, raw = request(port, "POST", "/mcp", headers, json.dumps(body).encode("utf-8"),
                                                timeout=remaining())
        if unauthenticated:
            if status != 401:
                raise ValueError("隔离 MCP 未拒绝无凭据请求")
            return None
        if serial is None and status in {200, 202, 204}:
            return None
        reply = json.loads(raw)
        if status != 200 or reply.get("id") != serial or "error" in reply:
            raise ValueError("专用 MCP 握手未完成")
        transport = response_headers.get("mcp-session-id")
        if transport:
            headers["Mcp-Session-Id"] = transport
        return reply["result"]

    initialise = {"protocolVersion": "2025-11-25", "capabilities": {},
                  "clientInfo": {"name": "worldanalysis-dedicated-verification", "version": "1"}}
    post(1, "initialize", initialise, unauthenticated=True)
    headers["Authorization"] = "Bearer " + token
    details = post(1, "initialize", initialise)
    headers["MCP-Protocol-Version"] = details["protocolVersion"]
    post(None, "notifications/initialized", {})
    catalog = post(2, "tools/list", {})
    tools = {item["name"] for item in catalog["tools"]}
    if "dsh_list_sessions" not in tools or "dsh_list_workspaces" not in tools:
        raise ValueError("专用 MCP 没有实际 DSH 会话工具")
    observed = post(3, "tools/call", {"name": "dsh_list_sessions", "arguments": {}})
    if observed.get("isError") is not False:
        raise ValueError("专用 DSH Host 的会话读回未通过")
    sessions = observed.get("structuredContent")
    if isinstance(sessions, dict) and isinstance(sessions.get("sessions"), list):
        sessions = sessions["sessions"]
    if not isinstance(sessions, list):
        raise ValueError("专用 DSH 会话读回格式不匹配")
    result = {"loopback": True, "unauthenticated_status": 401, "protocol": details["protocolVersion"],
              "tools": len(tools), "session_readback": len(sessions)}
    if session_id is not None:
        arguments = {"sessionId": session_id}
        if recent:
            arguments.update(includeRecentEvents=True, maxMessages=60)
        observed = post(4, "tools/call", {"name": "dsh_get_session", "arguments": arguments})
        session = observed.get("structuredContent")
        if observed.get("isError") is not False or not isinstance(session, dict):
            raise ValueError("专用桌面未返回已配置会话")
        result["session"] = session
    return result


def await_bridge(process, log):
    for _ in range(90):
        if process.poll() is not None:
            raise ValueError(f"专用 DSH Host 提前退出，日志在 {log.as_posix()}")
        try:
            entry = read_json(DISCOVERY)
            if entry.get("running") is True and entry.get("pid") == process.pid:
                return bridge_probe(entry)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.25)
    raise ValueError(f"没有读回专用 DSH Host 的 MCP 服务，日志在 {log.as_posix()}")


def log_host_output(source, destination, launch):
    with source:
        for line in source:
            matched = WEB_LAUNCH.search(line)
            if matched:
                launch.put(matched.group(1).decode("ascii"))
                line = b"dsh web: local launch credential received\n"
            destination.write(line)
            destination.flush()


def web_readback(location, requested_port):
    url = urlsplit(location)
    if (url.hostname != "127.0.0.1" or url.scheme != "http" or url.path != "/"
            or not url.port or (requested_port and url.port != requested_port)):
        raise ValueError("专用 DSH 界面地址不匹配")
    status, headers, body = request(url.port, "GET", f"{url.path}?{url.query}")
    if status in {302, 303}:
        destination = headers.get("location", "")
        landing = urlsplit(urljoin(location, destination))
        cookie = headers.get("set-cookie", "").split(";", 1)[0]
        if (not destination or (landing.scheme, landing.netloc) != (url.scheme, url.netloc)
                or not landing.path.startswith("/") or not cookie):
            raise ValueError("专用 DSH 界面登录读回不匹配")
        route = f"{landing.path}?{landing.query}" if landing.query else landing.path
        status, headers, body = request(url.port, "GET", route, {"Cookie": cookie})
    if status != 200 or "text/html" not in headers.get("content-type", "") or b"<html" not in body.lower():
        raise ValueError("专用 DSH 界面未返回可读的页面")
    return status


@contextmanager
def running_host(web_port, *, open_browser=False):
    runtime = check_runtime()
    stage_plugin()
    prepare()
    log = project_directory(ROOT / "logs") / "isolated-host.log"
    if log.exists():
        exact(log)
    with log.open("wb") as stream:
        args = ("--profile", PROFILE, "--patch", str(exact(ISOLATION_PATCH)), "--host", "127.0.0.1", "--port", str(web_port))
        process = subprocess.Popen(cli(*args, *(() if open_browser else ("--no-open",))),
                                   env=runtime_environment(), cwd=PROJECT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        launch = Queue()
        reader = Thread(target=log_host_output, args=(process.stdout, stream, launch), daemon=True)
        reader.start()
        try:
            result = await_bridge(process, log)
            try:
                location = launch.get(timeout=5)
            except Empty as error:
                raise ValueError(f"专用 DSH 界面未完成监听，日志在 {log.as_posix()}") from error
            if not open_browser:
                result["web_status"] = web_readback(location, web_port)
            yield runtime, process, result
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=8)
            reader.join(timeout=3)


def verify():
    with running_host(0) as (runtime, _, result):
        pass
    checkpoint = {"profile": PROFILE, "distribution": runtime["version"], "plugin_sha256": digest(BUNDLE),
                  "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "production_execution": "disabled", "isolated_host": "stopped", "readback": result}
    write_json(CHECKPOINT, checkpoint)
    return checkpoint


def intake_binding(frozen=None):
    from workspace_paths import UNIFIED_INTAKE_LAYOUT, path_bindings

    version = frozen.get('version_id') if isinstance(frozen, dict) else None
    if frozen is not None and (not isinstance(version, str) or set(frozen) not in ({'version_id', 'root'},
                                                                                {'version_id', 'root', 'layout'})):
        raise ValueError('收件位置需要固定目录和版本')
    values = path_bindings(workspace=PROJECT, version_id=version)
    value = values['paths']['intake']
    root = Path(value) if value else None
    if root is None or not root.is_relative_to(PROJECT) or root == PROJECT or not exact(root).is_dir():
        raise ValueError('任务收件目录不可用')
    binding = {'version_id': values['version_id'], 'root': root.as_posix()}
    if values.get('intake_layout') == UNIFIED_INTAKE_LAYOUT:
        binding['layout'] = UNIFIED_INTAKE_LAYOUT
    if frozen is not None and (frozen.get('layout') != binding.get('layout')
            or frozen.get('root') not in (binding['root'], root.relative_to(PROJECT).as_posix())):
        raise ValueError('任务固定收件位置与登记不一致')
    return binding


def install_v4_import_path():
    branch = PROJECT / '_ingest/wangzjk-to-pan'
    for folder in (branch, branch / 'v4-review'):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    return branch


def receipt_path_matches(value, location):
    return (isinstance(value, str) and
            (value == location.relative_to(PROJECT).as_posix() or Path(value) == location))


def new_readback_task(kind, transfer_request_id=None, *, windows_download_client=False):
    if kind not in READBACK_KINDS or kind in {CLOUD_DESTINATION_READBACK, 'dedicated_storage_readback'}:
        raise ValueError('仅支持专用 DSH 只读交接任务')
    inputs = {'kind': kind}
    if windows_download_client:
        if kind != 'dedicated_download_runner_readback' or transfer_request_id is not None:
            raise ValueError('仅下载能力只读任务可声明官方 Windows 客户端')
        inputs['download_provider'] = 'baidu_windows_client'
    if transfer_request_id is not None:
        if kind != 'dedicated_transfer_readback':
            raise ValueError('仅账号与目录读回可绑定转存申请')
        _, request_ref, _ = task_file(transfer_request_id, '_exchange/control/transfer-requests')
        inputs['transfer_request_ref'] = request_ref
    task_id = 'dsh-readback-' + uuid4().hex
    if kind == 'dedicated_download_runner_readback' and not windows_download_client:
        project_directory(PROJECT / '下载暂存/.worldanalysis-download-checks')
    relative = f'_exchange/control/tasks/{task_id}.json'
    create_record(PROJECT / relative, {
        'schema_version': 1, 'record_type': 'control_task', 'producer': 'codex-control',
        'plan_version': 'V4', 'state': 'ready', 'task_id': task_id, 'target_role': 'dedicated_dsh',
        'receipt_path': f'_exchange/dsh/receipts/{task_id}.json', 'execution_allowed': False,
        'authorization_ref': None, 'inputs': inputs,
    })
    return {'task_id': task_id, 'task_path': relative}


def notify_readback(task_id):
    preflight_task(task_id)
    return notify_bound_task('dsh_send_dedicated_readback', {'taskId': task_id})


def notify_transfer(task_id):
    if not TASK_ID.fullmatch(task_id) or DEVICE_NAME.fullmatch(task_id):
        raise ValueError('任务编号无效')
    observed = preflight(task_id)
    if not observed['claim_enabled'] or observed['execution_gate'] != 'ready_for_bound_task':
        raise ValueError(f"正式派发未就绪 {observed['execution_gate']}")
    session = read_desktop_binding()['session_id']
    return notify_bound_task('dsh_send_message', {
        'sessionId': session, 'taskId': task_id, 'taskPath': f'_exchange/control/tasks/{task_id}.json',
    })


def notify_bound_task(name, arguments):
    bridge = exact(PROJECT / '_tools/v4-dsh-control.mjs')
    node = shutil.which('node')
    if node is None:
        raise ValueError('需要本机 Node.js 运行专用交接桥')
    frames = [
        {'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25', 'capabilities': {},
            'clientInfo': {'name': 'worldanalysis-dedicated-readback', 'version': '1'}}},
        {'method': 'notifications/initialized'},
        {'id': 2, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}},
    ]
    command = ''.join(json.dumps({'jsonrpc': '2.0', **frame}) + '\n' for frame in frames).encode('utf-8')
    env = {key: value for key, value in os.environ.items() if key.upper() != 'NODE_OPTIONS'}
    try:
        output = subprocess.run([node, str(bridge)], input=command, capture_output=True, cwd=PROJECT,
                                timeout=30, check=True, env=env, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except subprocess.SubprocessError as error:
        raise ValueError('通知结果未读回，请查同一任务的尝试记录和回执') from error
    if len(output) > 65_536:
        raise ValueError('通知结果未读回，请查同一任务的尝试记录和回执')
    replies = {reply['id']: reply for line in output.splitlines() if (reply := json.loads(line))}
    result = replies[2]['result']
    if result['isError'] is not False:
        raise ValueError(result['structuredContent']['error'])
    return result['structuredContent']


def preflight_task(task_id):
    if not TASK_ID.fullmatch(task_id) or DEVICE_NAME.fullmatch(task_id):
        raise ValueError("任务编号无效")
    name = f"{task_id}.json"
    receipt_path = PROJECT / "_exchange/dsh/receipts" / name
    task_path = PROJECT / "_exchange/control/tasks" / name
    try:
        raw = read_record_bytes(task_path)
    except FileNotFoundError:
        return {"task_id": task_id, "state": "missing"}
    task = json.loads(raw)
    received_path = task.get("receipt_path")
    if (task.get("schema_version") != 1 or task.get("record_type") != "control_task"
            or task.get("producer") != "codex-control" or task.get("plan_version") != "V4"
            or task.get("task_id") != task_id or task.get("demo") is True
            or not receipt_path_matches(received_path, receipt_path)):
        raise ValueError("共享任务身份或回执路径不匹配")
    inputs = task.get('inputs') or {}
    planned = inputs.get('intake_binding')
    portable = task.get('target_role') == 'dedicated_dsh' and task.get('execution_allowed') is False
    if not portable:
        install_v4_import_path()
    intake = None if portable else intake_binding(planned if planned is not None else
                              {'version_id': 'legacy', 'root': (PROJECT / '分析目标下载地址').as_posix()})
    expected_session = task.get('target_session_id')
    task_sha = hashlib.sha256(raw).hexdigest()
    attempt_recorded = False
    if portable:
        try:
            attempt = read_json(DISPATCH_LOCK.parent / f'{task_id}.attempt.json')
        except FileNotFoundError:
            attempt = {}
        if (attempt.get('taskId') == task_id and attempt.get('sha256') == task_sha
                and attempt.get('kind') == inputs.get('kind')):
            expected_session = attempt.get('sessionId')
            attempt_recorded = bool(expected_session)
    receipt = "missing"
    if receipt_path.exists():
        row = read_json(receipt_path)
        receipt = "unmatched"
        if (row.get("task_id") == task_id and row.get("task_sha256") == task_sha
                and expected_session and row.get("session_id") == expected_session
                and (not portable or (row.get('producer'), row.get('record_type'), row.get('plan_version'),
                                      row.get('schema_version'), row.get('execution_allowed'))
                     == ('dsh', 'dsh_receipt', 'V4', 1, False))):
            receipt = "task_identity_matched"
    try:
        registered_session = read_desktop_binding()['session_id']
    except (OSError, ValueError, KeyError, TypeError):
        registered_session = None
    result = {"task_id": task_id, "state": "ready" if task.get("state") == "ready" else "not_ready",
            "authorization": "reference_present_unverified" if task.get("authorization_ref") else "missing",
            "receipt": receipt, "intake": intake, "intake_frozen": planned is not None,
            "dedicated_session_bound": bool(registered_session and (portable or registered_session == expected_session)),
            "dispatch_session_id": expected_session}
    if portable:
        if receipt != 'missing':
            result['dispatch_state'] = 'response_received' if receipt == 'task_identity_matched' else 'reconcile_required'
        elif not attempt_recorded:
            result['dispatch_state'] = 'awaiting_notification'
        else:
            try:
                accepted = read_json(DISPATCH_LOCK.parent / f'{task_id}.accepted.json')
            except FileNotFoundError:
                accepted = {}
            acknowledged = (accepted.get('accepted') is True and accepted.get('taskId') == task_id
                            and accepted.get('sha256') == task_sha and accepted.get('sessionId') == expected_session)
            result['dispatch_state'] = 'notification_accepted' if acknowledged else 'reconcile_required'
    return result


def desktop_session_summary(session, binding):
    projections = session["projections"]
    if (session.get("sessionId") != binding["session_id"] or session.get("workspaceId") != binding["workspace_id"]
            or projections.get("title") != binding["title"]
            or any(Path(session.get(key) or "") != PROJECT for key in ("workspacePath", "cwd"))
            or Path(projections.get("workingDirectory") or "") != PROJECT):
        return {"state": "identity_mismatch", "identity_verified": False, "read_only_ready": False}
    state = session["state"]
    permissions = projections.get("permissions") or {}
    preset = permissions.get("currentValue", permissions.get("preset"))
    role = (session.get("live") is True and session.get("interactionMode") == "ui"
            and preset == permissions.get("sandbox", preset) == "danger-full-access"
            and permissions.get("approval", "never") == "never")
    pending = (state.get("pendingInput"), session.get("pendingInteractions"))
    busy = (state.get("queue"), session.get("activeWorkflowRuns", []))
    if "desktopPendingEvents" in session:
        pending += (session["desktopPendingEvents"],)
    cursor = state.get("cursor")
    if not role:
        status = "role_unverified"
    elif not all(isinstance(rows, list) for rows in (*pending, *busy)):
        status = "readback_incomplete"
    elif any(pending):
        status = "awaiting_user"
    elif (any(busy) or state.get("running") is not False or session.get("turnSettled") is not True
          or (projections.get("plan") or {}).get("active") is not False):
        status = "busy"
    elif type(cursor) is not int or cursor < 0:
        status = "readback_incomplete"
    else:
        status = "ready"
    return {"state": status, "identity_verified": True, "read_only_ready": status == "ready",
            "role_verified": role, "cursor": cursor if type(cursor) is int and cursor >= 0 else None}


def read_desktop_binding():
    binding = read_json(DESKTOP_READBACK_BINDING)
    root_bound = ((binding.get('schema_version') == 1 and Path(binding['project_path']) == PROJECT)
                  or (binding.get('schema_version') == 2 and binding.get('project_path') == '.'))
    if (not root_bound or binding.get('purpose') != 'read_only_preflight'
            or not re.fullmatch(DSH_UUID, binding['workspace_id'])
            or not re.fullmatch('session-' + DSH_UUID, binding['session_id'])
            or not isinstance(binding['title'], str) or not 0 < len(binding['title']) <= 128):
        raise ValueError('只读会话绑定无效')
    return binding


@contextmanager
def dispatch_lock(operation):
    project_directory(DISPATCH_LOCK.parent)
    marker = json.dumps({'operation': operation, 'pid': os.getpid()}).encode('utf-8')
    with DISPATCH_LOCK.open('xb') as lock:
        lock.write(marker)
        lock.flush()
        os.fsync(lock.fileno())
    try:
        yield
    finally:
        if read_record_bytes(DISPATCH_LOCK) != marker:
            raise ValueError('控制锁变化，请核对未完成操作')
        DISPATCH_LOCK.unlink()


def prior_readback_attempt(attempt):
    if attempt.get('kind') not in READBACK_KINDS:
        return False
    try:
        task_id = attempt.get('taskId')
        _, ref, task = task_file(task_id, '_exchange/control/tasks/')
    except (OSError, ValueError, TypeError):
        return False
    return (ref['sha256'] == attempt.get('sha256') and task.get('task_id') == task_id
            and task.get('record_type') == 'control_task' and task.get('producer') == 'codex-control'
            and task.get('plan_version') == 'V4' and task.get('schema_version') == 1
            and task.get('target_role') == 'dedicated_dsh' and task.get('execution_allowed') is False
            and task.get('authorization_ref') is None and task.get('demo') is not True
            and task.get('receipt_path') == f'_exchange/dsh/receipts/{task_id}.json'
            and (task.get('inputs') or {}).get('kind') == attempt['kind'])


def verify_prior_desktop_download(attempt):
    from dsh_download_receipt import CONFIRMATIONS, TASKS, download_provider, latest_receipt, verify_download_receipt

    task_id = attempt['taskId']
    _, task_ref, task = task_file(task_id, TASKS)
    _, authorization_ref, auth = task_file(task_id, CONFIRMATIONS)
    receipt_ref = latest_receipt(PROJECT, task_id, download_provider(auth))
    if (receipt_ref is None or task_ref['sha256'] != attempt.get('sha256') or task.get('session_id') != attempt['sessionId']
            or task.get('authorization_ref') != authorization_ref):
        raise ValueError('原专用会话的下载任务与派发记录不符')
    verified = verify_download_receipt(PROJECT, authorization_ref=authorization_ref,
        transfer_task_ref=auth['transfer_task_ref'], receipt_ref=receipt_ref, expected_session=attempt['sessionId'])
    if not verified['download_complete']:
        raise ValueError('原专用会话仍有未对账的下载，先核对实际文件')


def rebind_desktop(session_id):
    if not re.fullmatch('session-' + DSH_UUID, session_id):
        raise ValueError('专用 DSH 会话编号无效')
    with dispatch_lock('dsh_desktop_rebind'):
        route = ROOT / 'transfer-route.json'
        if route.exists() and read_json(route).get('mode') not in {'legacy', 'paused'}:
            raise ValueError('先关闭当前专用执行归属，再换会话')
        existing = read_json(DESKTOP_READBACK_BINDING) if DESKTOP_READBACK_BINDING.exists() else {}
        outstanding_readbacks = []
        if existing.get('session_id') != session_id and existing.get('session_id') is not None:
            for location in sorted(DISPATCH_LOCK.parent.glob('*.attempt.json')):
                row = read_json(location)
                if row.get('sessionId') != existing['session_id']:
                    continue
                try:
                    if row.get('kind') == 'dedicated_download':
                        verify_prior_desktop_download(row)
                        continue
                    _, _, receipt = task_file(row.get('taskId'), '_exchange/dsh/receipts/')
                except FileNotFoundError:
                    if prior_readback_attempt(row):
                        outstanding_readbacks.append(row['taskId'])
                        continue
                    raise ValueError('原专用会话仍有无回执任务，先核对实际结果') from None
                if (receipt.get('task_id') != row.get('taskId') or receipt.get('session_id') != row['sessionId']
                        or receipt.get('task_sha256') != row.get('sha256') or receipt.get('producer') != 'dsh'):
                    raise ValueError('原专用会话仍有未核对任务')
        discovery = read_json(DESKTOP_DISCOVERY)
        observed = bridge_probe(discovery, session_id=session_id, deadline=time.monotonic() + 3)['session']
        binding = {'schema_version': 2, 'purpose': 'read_only_preflight', 'project_path': '.',
                   'session_id': session_id, 'workspace_id': observed.get('workspaceId'),
                   'title': (observed.get('projections') or {}).get('title')}
        if (not isinstance(binding['workspace_id'], str) or not re.fullmatch(DSH_UUID, binding['workspace_id'])
                or not isinstance(binding['title'], str) or not 0 < len(binding['title']) <= 128
                or not desktop_session_summary(observed, binding)['read_only_ready']):
            raise ValueError('指定会话尚未核实为当前项目中的空闲专用接收端')
        newest = read_json(DESKTOP_DISCOVERY)
        if any(discovery.get(key) != newest.get(key) for key in ('url', 'pid', 'instanceId', 'running')):
            raise ValueError('专用桥接在读回期间更换，请重新核对')
        write_json(DESKTOP_READBACK_BINDING, binding)
        saved = read_desktop_binding()
        if outstanding_readbacks:
            saved['unresolved_readbacks'] = outstanding_readbacks
        return saved


def desktop_preflight():
    bridge = {"connected": False, "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    session = {"state": "unconfigured", "identity_verified": False, "read_only_ready": False}
    result = {"profile": "desktop", "profile_ready": False, "bridge": bridge, "session": session}
    try:
        bundles = read_json(DESKTOP_MANIFEST)["dsh"]["profile"]["bundles"]
        result["profile_ready"] = PROFILE_BUNDLES.issubset(bundles)
        if not result["profile_ready"]:
            return result
        record = read_json(DESKTOP_DISCOVERY)
        bridge_identity(record, timeout=0.5)
        bridge["connected"] = True
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException):
        session["state"] = "bridge_unavailable"
        return result
    try:
        binding = read_desktop_binding()
    except FileNotFoundError:
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        session["state"] = "invalid_binding"
        return result
    try:
        observed = bridge_probe(record, session_id=binding["session_id"], deadline=time.monotonic() + 1.5)
        current = read_json(DESKTOP_DISCOVERY)
        identity = ("url", "pid", "instanceId", "running")
        if any(current.get(key) != record.get(key) for key in identity):
            bridge["connected"] = False
            raise ValueError("专用桌面桥接身份在读回期间变化")
        result["session"] = desktop_session_summary(observed["session"], binding)
        bridge["authenticated_readback"] = True
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException):
        session["state"] = "readback_failed"
    return result


def preflight(task_id=None):
    bundles = set()
    if PROFILE_MANIFEST.exists():
        bundles = set(read_json(PROFILE_MANIFEST)["dsh"]["profile"]["bundles"])
    profile_ready = PROFILE_BUNDLES.issubset(bundles)
    checkpoint = read_json(CHECKPOINT) if CHECKPOINT.exists() else {}
    last_verified_at = checkpoint.get("verified_at") if checkpoint.get("profile") == PROFILE else None
    connected = False
    if profile_ready and DISCOVERY.exists():
        try:
            bridge_identity(read_json(DISCOVERY))
            connected = True
        except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException):
            pass
    desktop = desktop_preflight()
    formal = formal_route_status(desktop, task_id)
    result = {"schema_version": 1, "profile": PROFILE, "profile_ready": profile_ready,
              "bridge": {"connected": connected, "last_verified_at": last_verified_at},
              "desktop": desktop,
              "profile_market_enabled": MARKET_BUNDLE in bundles,
              "session_binding": "dedicated" if desktop['session']['identity_verified'] else "unbound",
              **formal}
    if task_id is not None:
        result["handoff"] = preflight_task(task_id)
    return result


def transfer_policy():
    from importlib.util import module_from_spec, spec_from_file_location

    branch = install_v4_import_path()
    spec = spec_from_file_location('v4_confirmed_policy', branch / 'v4-confirmed.py')
    policy = module_from_spec(spec)
    spec.loader.exec_module(policy)
    return policy


def scope_readback_age(proof):
    if proof.get('acquisition_scope') == 'project_folder' and proof.get('current_account_ref'):
        from transfer_requests import CURRENT_ACCOUNT_SCOPE_MAX_SECONDS

        return CURRENT_ACCOUNT_SCOPE_MAX_SECONDS
    return 300


def verify_route_capacity(policy, proof, package_bytes, *, floor, clock=None, capacity_policy_ref=None):
    now = clock or datetime.now(timezone.utc)
    if not policy.fresh(proof, scope_readback_age(proof), now) or proof.get('account_matches') is not True:
        raise ValueError('专用会话的账号及空间读回已失效')
    readback_clock = datetime.fromisoformat(proof['observed_at'].replace('Z', '+00:00'))
    # Route designation uses the recorded account readback, while the live
    # pre-claim and pre-click checks still use their own current 30-second clock.
    options = {} if capacity_policy_ref is None else {'capacity_policy_ref': capacity_policy_ref}
    policy.revalidate_capacity(proof.get('capacity'), package_bytes, floor=floor, clock=readback_clock, **options)


def verify_scoped_route_capacity(policy, proof, scopes, *, floor):
    capacity_ref = scopes[0].get('capacity_policy_ref') if len(scopes) == 1 else None
    budget = scopes[0]['bytes'] if capacity_ref is not None else sum(row['bytes'] for row in scopes)
    verify_route_capacity(policy, proof, budget, floor=floor, capacity_policy_ref=capacity_ref)


def route_holds(policy, queue, permission=None):
    active = {row['scope'] for row in queue['blocks']
              if not row['resolved'] and not policy.scoped_historical_block(row, permission)}
    return (active | {row['scope'] for row in queue['invalid']}) & {'site', 'platform:baidu', 'platform:wangzjk'}


def formal_route_status(desktop, task_id=None):
    result = {'netdisk_account': 'unverified', 'production_execution': 'disabled',
              'claim_enabled': False, 'download_enabled': False, 'download_state': 'awaiting_verified_runner'}
    if not (PROJECT / '_ingest/wangzjk-to-pan/v4-confirmed.py').is_file():
        return {**result, 'execution_gate': 'executor_unavailable'}
    try:
        policy = transfer_policy()
        route = policy.execution_route()
        queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
        result['execution_route'] = route['mode']
        holds = route_holds(policy, queue)
        if holds and (route['mode'] != 'dedicated' or holds != {'platform:baidu'}):
            return {**result, 'execution_gate': 'platform_hold'}
        if route['mode'] != 'dedicated':
            return {**result, 'execution_gate': 'dedicated_route_not_enabled'}
        if 'purpose' in route:
            return {**result, 'execution_gate': 'dedicated_route_download_only'}
        if not desktop['session']['read_only_ready']:
            return {**result, 'execution_gate': 'dedicated_session_unavailable'}
        task_ref = route['task_ref']
        if task_id is not None and task_ref['path'] != f'{policy.TASKS}{task_id}.json':
            return {**result, 'execution_gate': 'another_dedicated_task_bound'}
        # Restarts use the pinned bytes and exact user decision again.
        _, _, _, scope = policy.build_artifacts(task_ref)
        permission = scope[0].get('current_project_historical_hold') if len(scope) == 1 else None
        if route_holds(policy, queue, permission):
            return {**result, 'execution_gate': 'platform_hold'}
        receipt, _ = policy.pin(route['readback_ref'], '_exchange/dsh/receipts/', 65_536)
        proof = receipt['result']['dedicated_transfer_readback']
        if not policy.fresh(proof, scope_readback_age(proof), datetime.now(timezone.utc)) or proof.get('account_matches') is not True:
            return {**result, 'execution_gate': 'stale_account_readback'}
        result['netdisk_account'] = 'verified_for_task'
        floor = read_json(policy.BRANCH / 'state/capacity-policy.json')['minimum_free_bytes']
        verify_scoped_route_capacity(policy, proof, scope, floor=floor)
        result['capacity_bytes'] = proof['capacity']['remaining_bytes']
        if queue['control_phase'] != 'paused' or queue['lease']['held'] or DISPATCH_LOCK.exists():
            return {**result, 'execution_gate': 'dispatch_requires_reconciliation'}
        if task_id is None:
            task_id = Path(task_ref['path']).stem
        if (DISPATCH_LOCK.parent / f'{task_id}.attempt.json').exists() or (PROJECT / '_exchange/dsh/receipts' / f'{task_id}.json').exists():
            return {**result, 'execution_gate': 'task_already_dispatched'}
        return {**result, 'production_execution': 'dedicated', 'claim_enabled': True,
                'execution_gate': 'ready_for_bound_task'}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return {**result, 'execution_gate': 'dedicated_execution_unverified'}


def legacy_host_census(pid, port):
    """Locate the recorded PID and any desktop that cannot be matched to the dedicated profile."""
    command = r'''
$ErrorActionPreference = 'Stop'
$recorded = [int]$env:WORLDANALYSIS_LEGACY_CENSUS_PID
$port = [int]$env:WORLDANALYSIS_LEGACY_CENSUS_PORT
$dedicated = $env:WORLDANALYSIS_DEDICATED_CENSUS_ROOT + '\'
$rows = @(Get-CimInstance Win32_Process -Filter "ProcessId = $recorded OR Name = 'DeepSeek Harness.exe' OR Name = 'dsh.exe' OR Name = 'node.exe'")
$hosts = @($rows | Where-Object {
    $_.Name -in @('DeepSeek Harness.exe', 'dsh.exe') -or
    ($_.Name -eq 'node.exe' -and $_.CommandLine -match '@deepseek-ai[\\/]dsh|\.dsh-mcp-worldanalysis')
})
$unbound = @($hosts | Where-Object {
    -not $_.CommandLine -or $_.CommandLine.IndexOf($dedicated, [System.StringComparison]::OrdinalIgnoreCase) -lt 0
})
[pscustomobject]@{
    recorded_pid_present = (@($rows | Where-Object { $_.ProcessId -eq $recorded }).Count -ne 0)
    unbound_host_count = $unbound.Count
    listener_count = @((Get-NetTCPConnection -State Listen) | Where-Object { $_.LocalPort -eq $port }).Count
} | ConvertTo-Json -Compress
'''
    powershell = shutil.which('pwsh') or 'powershell.exe'
    env = {**os.environ, 'WORLDANALYSIS_LEGACY_CENSUS_PID': str(pid), 'WORLDANALYSIS_LEGACY_CENSUS_PORT': str(port),
           'WORLDANALYSIS_DEDICATED_CENSUS_ROOT': str(ROOT)}
    result = subprocess.run([powershell, '-NoProfile', '-NonInteractive', '-Command', command],
                            check=True, capture_output=True, env=env, timeout=8,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return json.loads(result.stdout)


def legacy_dispatches_settled(session):
    if not exact(DISPATCH_LOCK.parent).is_dir():
        return False
    formal = {}
    for path in DISPATCH_LOCK.parent.glob('*.attempt.json'):
        attempt = read_json(path)
        name = path.name.removesuffix('.attempt.json')
        if (attempt.get('taskId') != name or not TASK_ID.fullmatch(name)
                or not re.fullmatch(r'session-' + DSH_UUID, attempt.get('sessionId') or '')):
            return False
        if attempt['sessionId'] != session:
            continue
        accepted = read_json(path.with_name(name + '.accepted.json'))
        task_raw = read_record_bytes(PROJECT / '_exchange/control/tasks' / (name + '.json'))
        task = json.loads(task_raw)
        receipt_path = PROJECT / '_exchange/dsh/receipts' / (name + '.json')
        receipt_raw = read_record_bytes(receipt_path)
        receipt = json.loads(receipt_raw)
        if (accepted.get('accepted') is not True or not re.fullmatch(r'[a-f0-9]{64}', attempt.get('sha256') or '')
                or any(accepted.get(key) != attempt[key] for key in ('taskId', 'sessionId', 'sha256'))
                or hashlib.sha256(task_raw).hexdigest() != attempt['sha256']
                or receipt.get('producer') != 'dsh' or receipt.get('record_type') != 'dsh_receipt'
                or receipt.get('execution_allowed') is not False
                or receipt.get('state') not in ('ready_for_review', 'completed', 'blocked', 'needs_followup')
                or (receipt.get('task_id'), receipt.get('session_id'), receipt.get('task_sha256'))
                        != (name, session, attempt['sha256'])):
            return False
        if task.get('execution_allowed') is True:
            relative = receipt_path.relative_to(PROJECT).as_posix()
            formal[relative] = (receipt, hashlib.sha256(receipt_raw).hexdigest())
    return legacy_schedule_closed(formal)


def legacy_schedule_closed(formal):
    """Require the completed pause readback to close the earlier unsuccessful schedule attempt."""
    for path, (receipt, _) in formal.items():
        previous = receipt.get('predecessor_receipt') or {}
        previous_path = previous.get('path')
        if (not isinstance(previous_path, str) or previous_path == path or set(formal) != {path, previous_path}
                or formal[previous_path][1] != previous.get('sha256')):
            continue
        predecessor = formal[previous_path][0]
        schedule = receipt.get('schedule') or {}
        action_counts = receipt.get('side_effects') or {}
        preceding_counts = predecessor.get('side_effects') or {}
        fields = ('baidu_pan_actions', 'source_or_business_writes', 'discovery_runs_or_writes')
        if (receipt.get('state') == 'completed' and receipt.get('authorization_verified') is True
                and receipt.get('unresolved') == [] and schedule.get('paused_readback_verified') is True
                and (schedule.get('after') or {}).get('status') == 'paused'
                and schedule.get('possible_in_flight_delivery') is False
                and schedule.get('before_delivery_has_completed_checkpoint') is True
                and (receipt.get('discovery_checkpoint') or {}).get('unchanged') is True
                and (receipt.get('protected_state') or {}).get('all_six_sha256_unchanged') is True
                and predecessor.get('state') == 'blocked'
                and all(type(counts.get(key)) is int and counts[key] == 0
                        for counts in (action_counts, preceding_counts) for key in fields)):
            return True
    return False


def legacy_offline_preflight(discovery, session):
    if os.name != 'nt':
        return False
    census = legacy_host_census(discovery['pid'], endpoint(discovery))
    return (census.get('recorded_pid_present') is False and type(census.get('unbound_host_count')) is int
            and census['unbound_host_count'] == 0 and type(census.get('listener_count')) is int
            and census['listener_count'] == 0 and legacy_dispatches_settled(session))


def legacy_preflight(policy):
    unavailable = {'state': 'unavailable', 'identity_verified': False, 'read_only_ready': False}
    try:
        settings = policy.legacy_control_binding(PROJECT)
        if settings is None:
            return unavailable
        session = settings['primary_session_id']
        binding = {'session_id': session, 'workspace_id': settings['workspace_id'], 'title': settings['sessions'][session]}
        discovery_path = Path.home() / '.dsh-mcp-worldanalysis/mcp-bridge.json'
        discovery = read_json(discovery_path)
        try:
            observed = bridge_probe(discovery, session_id=session, deadline=time.monotonic() + 4)
        except ConnectionRefusedError:
            if legacy_offline_preflight(discovery, session) and read_json(discovery_path) == discovery:
                return {**unavailable, 'state': 'offline_verified', 'routing_can_suspend': True,
                        'recorded_pid': discovery['pid']}
            return unavailable
        return desktop_session_summary(observed['session'], binding)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException, subprocess.SubprocessError):
        return unavailable


def cutover_inspect(task_id=None):
    policy = transfer_policy()
    route = policy.execution_route()
    queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
    blocked = {row['scope'] for row in queue['blocks'] if not row['resolved']} | {row['scope'] for row in queue['invalid']}
    desktop = desktop_preflight()
    holds = sorted(blocked & {'site', 'platform:baidu', 'platform:wangzjk'})
    formal = formal_route_status(desktop, task_id)
    result = {'mode': route['mode'], 'revision': route['revision'], 'legacy': legacy_preflight(policy),
              'desktop': desktop, 'intake': intake_binding(), 'legacy_queue': queue['control_phase'],
              'coordinator_held': queue['lease']['held'], 'dispatch_unsettled': DISPATCH_LOCK.exists() or DISPATCH_LOCK.is_symlink(),
              'platform_hold': bool(holds), 'hold_scopes': holds,
              'netdisk_authorization_file_present': NETDISK_CREDENTIAL_RECORD.is_file(),
              'target_readback': 'verified_for_task' if formal['netdisk_account'] == 'verified_for_task' else 'unverified',
              'dedicated_task_bound': route['mode'] == 'dedicated', 'capacity_bytes': None,
              'download_performed': False, **formal}
    if task_id is not None:
        result['handoff'] = preflight_task(task_id)
    return result


def task_file(task_id, directory, *, limit=MAX_RESPONSE):
    if not TASK_ID.fullmatch(task_id or '') or DEVICE_NAME.fullmatch(task_id):
        raise ValueError('任务编号无效')
    path = PROJECT / directory / f'{task_id}.json'
    raw = read_record_bytes(path, limit)
    return path, {'path': path.relative_to(PROJECT).as_posix(), 'sha256': hashlib.sha256(raw).hexdigest()}, json.loads(raw)


def serve_download_fixture():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/':
                content_type = 'text/html; charset=utf-8'
                body = b'<!doctype html><a href="/sample.txt" download>Download sample</a>'
            elif self.path == '/sample.txt':
                content_type = 'text/plain; charset=utf-8'
                body = DOWNLOAD_RUNNER_SAMPLE
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            if self.path == '/sample.txt':
                self.send_header('Content-Disposition', 'attachment; filename="sample.txt"')
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(('127.0.0.1', 8782), Handler) as app:
        print('专用下载验证样本 http://127.0.0.1:8782/', flush=True)
        app.serve_forever()


def saved_download_browser_matches(proof, scope, *, client_account=True):
    """Accept a current official parent readback without changing transfer provenance."""
    from confirm_gate import valid_browser_binding

    original = scope.get('browser_binding')
    current = proof.get('browser_binding')
    if isinstance(original, dict) and original == current:
        return True
    if not valid_browser_binding(original) or not valid_browser_binding(current, share_required=False):
        return False
    recovery = proof.get('browser_recovery')
    if not isinstance(recovery, dict):
        return False
    prior_session = original['browserSession']
    live_session = current['browserSession']
    account_tab = current['accountTab']
    target_tab = recovery.get('target_tab_id')
    if (prior_session == live_session or not re.fullmatch('browser:' + DSH_UUID, live_session)
            or not re.fullmatch('tab:' + DSH_UUID, account_tab)
            or not isinstance(target_tab, str) or not re.fullmatch('tab:' + DSH_UUID, target_tab)
            or recovery.get('prior_browser_session') != prior_session
            or recovery.get('prior_instance_unavailable') is not True or recovery.get('direct_parent_only') is not True
            or (target_tab != account_tab and recovery.get('same_official_account_context') is not True)):
        return False

    if not client_account:
        return target_tab == account_tab
    identity = proof.get('same_account_evidence')
    if not isinstance(identity, dict):
        return False
    basis = identity.get('basis')
    if basis == 'official_stable_identity_match':
        browser_account = identity.get('web_account_sha256')
        return (isinstance(browser_account, str) and re.fullmatch(r'[a-f0-9]{64}', browser_account) is not None
                and identity.get('client_account_sha256') == browser_account)
    if basis == 'official_private_target_object_match':
        from cloud_destination_readback import is_private_cloud_destination

        root_id = scope.get('target_root_id')
        target = scope.get('target')
        return (isinstance(root_id, str) and root_id.isdigit() and is_private_cloud_destination(target)
                and identity.get('web_target_root_id') == identity.get('client_target_root_id') == root_id
                and identity.get('web_target_parent') == identity.get('client_target_parent') == target)
    return False


WEB_FOLDER_HANDOFF = 'official_web_to_windows'


def verify_web_folder_handoff(auth, proof, scope, client, *, frozen_confirmation_only=False):
    from dsh_baidu_client_download import staging_path
    from dsh_baidu_web_handoff import registered_baidu_browser_handoff

    transfer_id = Path(auth['transfer_task_ref']['path']).stem
    key = f"{transfer_id}:{auth['item_rank']}:{auth['operation_id']}"
    task_id = 'download-' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:40]
    local_intake = scope.get('local_intake')
    staging_parent = (PROJECT / local_intake['default_root'] if local_intake
                      else (PROJECT / staging_path(task_id, scope['root_name'])).parent)
    handoff = proof.get('web_client_handoff')
    handler = handoff.get('handler') if isinstance(handoff, dict) else None
    destination_verified = isinstance(handoff, dict) and (
        (isinstance(handoff.get('staging_parent_readback'), str)
         and Path(handoff['staging_parent_readback']) == staging_parent
         and handoff.get('configured_destination_confirmed') is True)
        or (frozen_confirmation_only and local_intake
            and handoff.get('native_per_download_destination_supported') is True))
    if (not isinstance(handoff, dict) or handoff.get('method') != WEB_FOLDER_HANDOFF
            or handoff.get('web_target_parent') != scope['target']
            or handoff.get('web_root_id') != scope['target_root_id']
            or not destination_verified
            or handoff.get('other_downloads_active') is not False
            or (local_intake and handoff.get('native_per_download_destination_supported') is not True)
            or not isinstance(handler, dict) or handler.get('running_client_pinned') is not True
            or handler.get('client_binary_sha256') != client['binary_sha256']
            or handler != registered_baidu_browser_handoff()):
        raise ValueError('官网母项交接须核对验签接管入口、空闲传输及官方统一保存位置')


def verify_download_runner(auth, policy, binding, clock=None, *, frozen_confirmation_only=False):
    from dsh_download_receipt import download_provider, local_file
    from dsh_baidu_client_download import PROVIDER as WINDOWS_CLIENT, CLIENT_RECEIPT_TYPE, same_binary, windows_client

    workspace = PROJECT
    provider = download_provider(auth)
    ref = auth.get('runner_receipt_ref')
    receipt, _ = policy.pin(ref, policy.RECEIPTS, 65_536, workspace)
    readback_id = Path(ref['path']).stem
    _, task_ref, task = task_file(readback_id, policy.TASKS)
    authenticated = preflight_task(readback_id)
    proof = (receipt.get('result') or {}).get('dedicated_download_runner_readback') or {}
    if provider == WINDOWS_CLIENT:
        proof = (receipt.get('result') or {}).get(CLIENT_RECEIPT_TYPE) or {}
        client = windows_client()
        saved_scope = auth.get('download_readback_scope')
        method = auth.get('folder_initiation')
        web_handoff = method == WEB_FOLDER_HANDOFF
        if method not in (None, WEB_FOLDER_HANDOFF) or (web_handoff and saved_scope is None):
            raise ValueError('无效的母文件夹下载入口')
        if saved_scope is not None and (
                task.get('inputs', {}).get('download_readback_scope') != saved_scope
                or proof.get('download_readback_scope') != saved_scope
                or auth.get('account_readback_ref') != ref
                or not saved_download_browser_matches(proof, saved_scope, client_account=not web_handoff)
                or proof.get('official_account_logged_in') is not True
                or proof.get('official_challenge_visible') is not False
                or proof.get('verified_web_root_id') != saved_scope['target_root_id']
                or (not web_handoff and proof.get('verified_client_root_name') != saved_scope['root_name'])
                or proof.get('root_download_control_read_only') is not True
                or proof.get('cloud_subdirectories_entered_or_listed') is not False):
            raise ValueError('需要已转存同一母项目、官方账号及客户端母项下载控件的新只读回证')
        if (authenticated.get('dispatch_state') != 'response_received'
                or (task.get('inputs') or {}).get('kind') != 'dedicated_download_runner_readback'
                or (task.get('inputs') or {}).get('download_provider') != WINDOWS_CLIENT
                or receipt.get('task_sha256') != task_ref['sha256'] or receipt.get('session_id') != binding['session_id']
                or Path(receipt.get('cwd', '')) != workspace or receipt.get('execution_allowed') is not False
                or (receipt.get('state') != 'ready_for_review'
                    and not (frozen_confirmation_only and web_handoff and receipt.get('state') == 'needs_followup'))
                or not same_binary(client, auth.get('client_identity')) or proof.get('client_identity') != client
                or proof.get('provider') != provider or proof.get('transfer_panel_verified') is not True
                or (not web_handoff and proof.get('folder_download_controls_verified') is not True)
                or proof.get('client_account_ref') != auth.get('client_account_ref')
                or (not web_handoff and proof.get('same_account_verified') is not True)
                or type(proof.get('cloud_submissions')) is not int
                or proof['cloud_submissions'] != 0 or not policy.fresh(proof, 300, clock or datetime.now(timezone.utc))):
            raise ValueError('须由登记 DSH 只读核对同一官方客户端、账号及整目录下载和传输面板')
        if web_handoff:
            verify_web_folder_handoff(auth, proof, saved_scope, client,
                                      frozen_confirmation_only=frozen_confirmation_only)
        return ref
    if (authenticated.get('dispatch_state') != 'response_received'
            or (task.get('inputs') or {}).get('kind') != 'dedicated_download_runner_readback'
            or receipt.get('task_sha256') != task_ref['sha256'] or receipt.get('session_id') != binding['session_id']
            or Path(receipt.get('cwd', '')) != workspace
            or proof.get('browser_session') != auth.get('browser_session')
            or proof.get('provider') != provider or proof.get('saved') is not True
            or proof.get('internet_accessed') is not False
            or not policy.fresh(proof, 300, clock or datetime.now(timezone.utc))):
        raise ValueError('需要专用会话通过同一浏览器能力保存并核对本地样本')
    if provider == 'dsh_builtin_browser':
        if receipt.get('state') != 'ready_for_review' or authenticated.get('state') != 'ready':
            raise ValueError('专用 DSH 本机样本任务或回执尚未就绪')
        sample = workspace / f'下载暂存/.worldanalysis-download-checks/{readback_id}.txt'
    else:
        sample = workspace / f'.runtime/dsh-worldanalysis/download-runner-proofs/{readback_id}.txt'
    expected = hashlib.sha256(DOWNLOAD_RUNNER_SAMPLE).hexdigest()
    if proof.get('sample_sha256') != expected:
        raise ValueError('下载执行器样本或宿主工具回执不匹配')
    local_file(workspace, sample, size=len(DOWNLOAD_RUNNER_SAMPLE), fingerprint=expected)
    ack = read_json(DISPATCH_LOCK.parent / f'{readback_id}.accepted.json')
    if (ack.get('accepted') is not True or ack.get('sessionId') != binding['session_id']
            or ack.get('taskId') != readback_id or ack.get('sha256') != task_ref['sha256']
            or type(ack.get('cursorBefore')) is not int):
        raise ValueError('下载执行器样本未见同一宿主的派发记录')
    bridge = read_json(DESKTOP_DISCOVERY)
    session = bridge_probe(bridge, session_id=binding['session_id'], recent=True)['session']
    if not desktop_session_summary(session, binding)['read_only_ready']:
        raise ValueError('下载执行器会话未完成')
    events = [event for event in session.get('recentEvents', []) if event.get('seq', 0) > ack['cursorBefore']]
    if provider == 'dsh_builtin_browser':
        native_download_events(events, auth['browser_session'], sample)
    else:
        browser_runner_events(events, auth['browser_session'], sample)
    return ref


def native_download_events(events, session_id, sample):
    browser_checks = set()
    download_calls = set()
    browser_verified = False
    for event in events:
        call = event.get('callId')
        if not isinstance(call, str) or not call:
            continue
        if event.get('type') == 'tool/call':
            tool = event.get('tool')
            if tool == 'dsh_browser_session':
                browser_checks.add(call)
            elif tool == 'dsh_browser_download' and browser_verified:
                args = json.loads(event.get('arguments', '{}'))
                if (isinstance(args, dict) and args.get('url') == DOWNLOAD_FIXTURE_URL + 'sample.txt'
                        and Path(args.get('savePath', '')) == sample):
                    download_calls.add(call)
        elif event.get('type') == 'tool/result' and not event.get('error') and not event.get('isError'):
            output = event.get('text', '').splitlines()
            if call in browser_checks:
                browser_verified = (bool(output) and output[0] == f'Session {session_id}'
                                    and any(line.startswith('* ') and line.split()[-1] == DOWNLOAD_FIXTURE_URL
                                            for line in output[1:]))
            elif call in download_calls and output and output[0].startswith('Downloaded to ') and output[0].endswith('.'):
                if Path(output[0][len('Downloaded to '):-1]) == sample:
                    return
    raise ValueError('专用宿主未返回同一 DSH 浏览器的本机样本保存结果')


def browser_runner_events(events, session_id, sample):
    locally_opened = False
    matching_call = None
    for event in events:
        if event.get('type') == 'tool/call' and event.get('tool') in ('bsk_page', 'bsk_interact'):
            args = json.loads(event.get('arguments', '{}'))
            if args.get('session') != session_id:
                continue
            if event['tool'] == 'bsk_page' and args.get('action') == 'navigate':
                locally_opened = args.get('url') == DOWNLOAD_FIXTURE_URL
            if (locally_opened and event['tool'] == 'bsk_interact' and args.get('action') == 'download'
                    and Path(args.get('output', '')) == sample and args.get('overwrite') in (None, False)):
                matching_call = event.get('callId')
        elif (matching_call and event.get('type') == 'tool/result' and event.get('callId') == matching_call
              and not event.get('error') and not event.get('isError')):
            outcome = event.get('text', '').replace('\\', '/').casefold()
            if (str(sample).replace('\\', '/').casefold() in outcome
                    and not re.search(r'\b(error|denied|failed|exception)\b', outcome)):
                return
    raise ValueError('专用宿主未返回本机样本对应的原浏览器保存结果')


def download_stage_gate(policy, queue, route, scope=None, *, in_dispatch=False, owns_lease=False):
    permission = scope.get('permission') if scope is not None else None
    if route_holds(policy, queue, permission):
        return 'platform_hold'
    if scope is not None:
        relevant = {row['scope'] for row in queue['blocks'] if not row['resolved']} | {row['scope'] for row in queue['invalid']}
        if ('article:' + scope['article_id'] in relevant
                or any(name.startswith('share:') and hashlib.sha256(name.removeprefix('share:').encode()).hexdigest() == scope['source_sha256']
                       for name in relevant)):
            return 'project_hold'
    external_lease = queue['lease']['held'] and not (owns_lease and queue['lease'].get('owned_by_this_instance'))
    if (queue['control_phase'] != 'paused' or external_lease
            or ((DISPATCH_LOCK.exists() or DISPATCH_LOCK.is_symlink()) and not in_dispatch)):
        return 'dispatch_requires_reconciliation'
    if route['mode'] != 'dedicated':
        return 'dedicated_route_not_enabled'
    return 'awaiting_verified_runner'


def saved_download_readback_id(policy, scope, previous=None):
    marker = hashlib.sha256(policy.bytes_for({'scope': scope, 'previous': previous})).hexdigest()[:32]
    return 'dsh-readback-' + marker


def _persist_saved_download_readback(policy, verified, previous=None):
    from dsh_baidu_client_download import PROVIDER

    task_id = saved_download_readback_id(policy, verified, previous)
    relative = f'{policy.TASKS}{task_id}.json'
    record = {'schema_version': 1, 'record_type': 'control_task', 'producer': 'codex-control',
              'plan_version': 'V4', 'state': 'ready', 'task_id': task_id, 'target_role': 'dedicated_dsh',
              'receipt_path': f'{policy.RECEIPTS}{task_id}.json', 'execution_allowed': False, 'authorization_ref': None,
              'inputs': {'kind': 'dedicated_download_runner_readback', 'download_provider': PROVIDER,
                         'download_readback_scope': verified,
                         **({'previous_download_readback_ref': previous} if previous else {})}}
    try:
        create_record(PROJECT / relative, record)
    except FileExistsError:
        if read_json(PROJECT / relative) != record:
            raise ValueError('已有不同的已转存项目下载核对任务') from None
    return {'task_id': task_id, 'task_path': relative}


def prepare_saved_download_readback(transfer_id, rank, operation_id, *, refresh_from=None):
    from dsh_download_authorize import reviewed_transfer, saved_download_readback_scope, require_download_gate

    policy = transfer_policy()
    task, route, registered, auth, item, scope, targets = reviewed_transfer(transfer_id, rank, operation_id, policy)
    require_download_gate(policy, route, item, scope)
    verified = saved_download_readback_scope(task, route, auth, item, scope, targets)
    previous = None
    if refresh_from is not None:
        _, old_task_ref, old_task = task_file(refresh_from, policy.TASKS)
        _, old_receipt_ref, old_receipt = task_file(refresh_from, policy.RECEIPTS, limit=65_536)
        if (old_task.get('inputs', {}).get('download_readback_scope') != verified
                or old_receipt.get('task_sha256') != old_task_ref['sha256']
                or old_receipt.get('producer') != 'dsh' or old_receipt.get('execution_allowed') is not False
                or old_receipt.get('session_id') != registered['session_id']
                or preflight_task(refresh_from).get('dispatch_state') != 'response_received'):
            raise ValueError('只可沿已读回的同一原下载核对更新现场证据')
        previous = old_receipt_ref
    return _persist_saved_download_readback(policy, verified, previous)


def settled_native_saved_download(transfer_id, *, workspace=None):
    """Verify the existing Native settlement and both durable proofs, without switching routes."""
    policy = transfer_policy()

    from dsh_baidu_client_download import UNIFIED_INTAKE_LAYOUT
    from dsh_download_authorize import settled_transfer
    from transfer_requests import DISPATCHES, REQUESTS, ranked_task_id, read_record

    workspace = PROJECT if workspace is None else workspace
    task, task_ref = read_record(workspace, policy.TASKS, transfer_id, missing=True)
    if task is None:
        return None
    inputs = task.get('inputs') or {}
    rank = inputs.get('request_item_rank')
    if (inputs.get('kind') != 'confirmed_transfer' or inputs.get('acquisition_scope') != 'project_folder'
            or (inputs.get('intake_binding') or {}).get('layout') != UNIFIED_INTAKE_LAYOUT
            or type(rank) is not int or rank < 1 or task.get('execution_allowed') is not True):
        return None
    request_ref = inputs.get('transfer_request_ref') or {}
    request_id = Path(request_ref.get('path', '')).stem
    request, exact_request = read_record(workspace, REQUESTS, request_id)
    if (exact_request != request_ref or request.get('transport_first') is not True or rank > len(request['items'])
            or ranked_task_id(request_id, rank) != transfer_id):
        return None
    for suffix in ('-corrective', '-followup', ''):
        attempt, _ = read_record(workspace, DISPATCHES, transfer_id, missing=True, suffix=f'.native{suffix}-attempt.json')
        receipt, receipt_ref = read_record(workspace, policy.RECEIPTS, f'{transfer_id}-native{suffix}-run', missing=True)
        if attempt is not None or receipt is not None:
            break
    else:
        return None
    session = task.get('target_session_id')
    if (not attempt or not receipt or attempt.get('taskId') != transfer_id or attempt.get('taskRef') != task_ref
            or attempt.get('sessionId') != session or receipt.get('task_id') != transfer_id
            or receipt.get('task_sha256') != task_ref['sha256'] or receipt.get('session_id') != session
            or receipt.get('record_type') != 'dsh_receipt' or receipt.get('producer') != 'dsh'):
        return None
    native = (receipt.get('result') or {}).get('confirmed_transfer') or {}
    verified = native.get('verified')
    if (native.get('state') != 'transferred' or type(native.get('cloud_submissions')) is not int
            or native['cloud_submissions'] != 1 or native.get('unresolved') != []
            or not isinstance(verified, list) or len(verified) != 1 or not isinstance(verified[0], dict)
            or verified[0].get('state') != 'saved_root_verified'):
        return None
    operation = verified[0].get('operation_id')
    decision, _ = policy.pin(task['authorization_ref'], policy.DECISIONS, 65_536, workspace)
    _, plan_ref = read_record(workspace, policy.PLANS, decision['batch_id'])
    if plan_ref != native.get('plan_ref') or plan_ref != attempt.get('planRef'):
        raise ValueError('原专用转存计划与正式读回不一致')
    auth, item, scope, targets = settled_transfer(workspace, task_ref, task, plan_ref, 1, operation, policy)
    names = verified[0].get('target_ids') or []
    if not isinstance(names, list) or len(names) != 1 or list(targets.values()) != names:
        raise ValueError('原专用转存母项、计划或正式读回已变化')
    return {'transfer_task_ref': task_ref, 'request_ref': request_ref, 'receipt_ref': receipt_ref,
            'transfer_plan_ref': plan_ref, 'operation_id': operation, 'target_root_ids': names,
            'task': task, 'request': request, 'auth': auth, 'item': item, 'scope': scope, 'targets': targets}


def _native_saved_download_context(transfer_id):
    from dsh_baidu_client_download import UNIFIED_INTAKE_LAYOUT
    from dsh_download_authorize import reviewed_transfer, saved_download_readback_scope

    settled = settled_native_saved_download(transfer_id)
    if settled is None:
        return None
    policy = transfer_policy()
    operation = settled['operation_id']
    task, route, _, auth, item, scope, targets = reviewed_transfer(transfer_id, 1, operation, policy, settled=settled)
    inputs = task['inputs']
    intake_binding(inputs['intake_binding'])
    verified_scope = saved_download_readback_scope(task, route, auth, item, scope, targets)
    require_intake = verified_scope.get('local_intake') or {}
    if require_intake.get('layout') != UNIFIED_INTAKE_LAYOUT:
        raise ValueError('本次下载核对缺少原任务的统一收件位置')
    download_id = 'download-' + hashlib.sha256(f'{transfer_id}:1:{operation}'.encode()).hexdigest()[:40]
    readback_id = saved_download_readback_id(policy, verified_scope)
    return policy, route, item, scope, verified_scope, {'task_id': readback_id, 'operation_id': operation,
                                                        'download_task_id': download_id}


def group_download_membership(task_ref, task, request_id):
    from grouped_acquisition import assert_group_download_ready
    from transfer_requests import REQUESTS, TASKS, batch_control_status

    inputs = task['inputs']
    transfer_id = task['task_id']
    if (inputs.get('transfer_request_ref', {}).get('path') != f'{REQUESTS}{request_id}.json'
            or task_ref.get('path') != f'{TASKS}{transfer_id}.json'
            or inputs.get('acquisition_scope') != 'project_folder' or inputs.get('request_item_rank') != 1
            or batch_control_status(PROJECT, request_id)['paused']):
        raise ValueError('当前母项、原申请或其暂停状态不允许分组下载')
    return assert_group_download_ready(PROJECT, request_id, transfer_id)


def grouped_download_binding(policy, task_ref, task, route, membership=None):
    """Check the original browser provenance separately from the fresh signed runner."""
    request_ref = task['inputs']['transfer_request_ref']
    request_id = Path(request_ref['path']).stem
    membership = group_download_membership(task_ref, task, request_id) if membership is None else membership
    if (route.get('purpose') != policy.GROUP_DOWNLOAD_PURPOSE or route.get('group_ref') != membership['group_ref']
            or route.get('request_ref') != request_ref or route.get('readback_ref') != task['inputs']['scope_receipt_ref']):
        raise ValueError('分组下载归属与冻结申请、同组回执或原浏览器证据不同')
    session, browser = policy.dedicated_execution_binding(task_ref, route, PROJECT)
    receipt, _ = policy.pin(route['readback_ref'], policy.RECEIPTS, 65_536, PROJECT)
    proof = (receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
    observations = proof.get('item_results')
    if (session != task.get('target_session_id') or browser != proof.get('browser_binding')
            or proof.get('account_matches') is not True or proof.get('target_readback_verified') is not True
            or proof.get('acquisition_scope') != 'project_folder' or proof.get('transfer_request_ref') != request_ref
            or not isinstance(observations, list) or len(observations) != 1
            or not isinstance(observations[0], dict) or observations[0].get('item_rank') != 1):
        raise ValueError('原转存会话、账号、母项或浏览器证据不同，先核对原凭据')
    return session, browser


def enable_group_download(request_id, transfer_id):
    """Bind only the settled group child's saved parent to the official download route."""
    from dsh_baidu_client_download import ATTEMPTS, PROVIDER
    from dsh_download_receipt import CONFIRMATIONS, TASKS, latest_receipt

    policy = transfer_policy()
    queue = policy.CrawlQueue(policy.BRANCH / 'state')
    with dispatch_lock('dsh_cutover'), queue.lease('dsh-cutover'):
        route = policy.execution_route()
        live = queue.status()
        if route['mode'] != 'paused' or live['control_phase'] != 'paused':
            raise ValueError('分组下载须等待原专用操作完成，并保持旧队列暂停')
        settled = settled_native_saved_download(transfer_id)
        if settled is None:
            raise ValueError('原母项缺少唯一正式转存成功回执')
        task_ref, task = settled['transfer_task_ref'], settled['task']
        membership = group_download_membership(task_ref, task, request_id)
        operation = settled['operation_id']
        download_id = 'download-' + hashlib.sha256(f'{transfer_id}:1:{operation}'.encode()).hexdigest()[:40]
        if latest_receipt(PROJECT, download_id, PROVIDER) or any(path.exists() or path.is_symlink() for path in (
                *(PROJECT / directory / f'{download_id}.json' for directory in (CONFIRMATIONS, TASKS, ATTEMPTS)),
                *(DISPATCH_LOCK.parent / f'{download_id}.{suffix}.json'
                  for suffix in ('attempt', 'accepted', 'notification-uncertain')))):
            raise ValueError('本项目已有下载授权或原尝试，请沿原编号核对，勿重新绑定')
        if not desktop_preflight()['session']['read_only_ready']:
            raise ValueError('登记的专用 DSH 工作区尚未就绪')
        inputs = task['inputs']
        binding = read_desktop_binding()
        readback_ref = inputs['scope_receipt_ref']
        receipt, _ = policy.pin(readback_ref, policy.RECEIPTS, 65_536, PROJECT)
        download_scope = {'article_id': settled['item']['article_id'], 'source_sha256': settled['scope']['source_sha256'],
                          'permission': settled['scope'].get('download_historical_hold')}
        candidate = {'mode': 'dedicated', 'purpose': policy.GROUP_DOWNLOAD_PURPOSE, 'task_ref': task_ref,
                     'session_id': binding['session_id'], 'group_ref': membership['group_ref'],
                     'request_ref': settled['request_ref'], 'readback_ref': readback_ref,
                     'browser_binding': receipt['result']['dedicated_transfer_readback']['browser_binding'],
                     'intake_binding': inputs['intake_binding'],
                     'desktop_binding_ref': {'path': policy.DEDICATED_BINDING, 'sha256': digest(DESKTOP_READBACK_BINDING)},
                     'schema_version': 1, 'revision': route['revision'] + 1,
                     'observed_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        grouped_download_binding(policy, task_ref, task, candidate, membership)
        if download_stage_gate(policy, live, candidate, download_scope, in_dispatch=True,
                               owns_lease=True) != 'awaiting_verified_runner':
            raise ValueError('平台或原项目仍有暂停记录，先核对同一任务')
        if policy.execution_route() != route:
            raise ValueError('核对期间专用执行归属已变化')
        write_json(PROJECT / policy.EXECUTOR_ROUTE, candidate)
        if policy.execution_route() != candidate:
            raise ValueError('分组下载归属保存未读回，请核对原记录')
        return candidate


def _saved_download_notification_state(policy, identity):
    from dsh_download_receipt import CONFIRMATIONS

    task_id = identity['task_id']
    approval = PROJECT / CONFIRMATIONS / f"{identity['download_task_id']}.json"
    if approval.exists() or approval.is_symlink():
        return 'download_authorization_present'
    state = preflight_task(task_id).get('dispatch_state', 'awaiting_notification')
    if state != 'awaiting_notification':
        return state
    markers = [PROJECT / policy.RECEIPTS / f'{task_id}.json',
               *(DISPATCH_LOCK.parent / f'{task_id}.{suffix}.json' for suffix in ('attempt', 'accepted', 'notification-uncertain'))]
    if any(marker.exists() or marker.is_symlink() for marker in markers):
        return 'reconcile_required'
    return state


def saved_download_readback_pending(transfer_id):
    """Read existing files for the current unified Native item without launching the bridge."""
    try:
        context = _native_saved_download_context(transfer_id)
        return bool(context and _saved_download_notification_state(context[0], context[-1]) == 'awaiting_notification')
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ensure_saved_download_readback(transfer_id):
    """Persist and notify one original authorized child's read-only signed-client check."""
    from dsh_download_authorize import require_download_gate

    context = _native_saved_download_context(transfer_id)
    if context is None:
        return {'dispatch_state': 'verified_native_transfer_required'}
    policy, route, item, scope, verified, identity = context
    state = _saved_download_notification_state(policy, identity)
    if state != 'awaiting_notification':
        return {**identity, 'dispatch_state': state}
    if DISPATCH_LOCK.exists() or DISPATCH_LOCK.is_symlink():
        return {**identity, 'dispatch_state': 'dispatch_busy'}
    require_download_gate(policy, route, item, scope)
    prepared = _persist_saved_download_readback(policy, verified)
    if not desktop_preflight()['session']['read_only_ready']:
        return {**identity, **prepared, 'dispatch_state': 'desktop_not_ready'}
    state = _saved_download_notification_state(policy, identity)
    if state != 'awaiting_notification':
        return {**identity, **prepared, 'dispatch_state': state}
    if policy.execution_route(PROJECT) != route:
        return {**identity, **prepared, 'dispatch_state': 'route_changed'}
    try:
        notify_readback(identity['task_id'])
    except (OSError, KeyError, TypeError, ValueError):
        state = _saved_download_notification_state(policy, identity)
        if state == 'awaiting_notification' and not (DISPATCH_LOCK.exists() or DISPATCH_LOCK.is_symlink()):
            raise
        if state == 'awaiting_notification':
            state = 'dispatch_busy'
        return {**identity, **prepared, 'dispatch_state': state}
    return {**identity, **prepared, 'dispatch_state': _saved_download_notification_state(policy, identity)}


def latest_saved_download_runner_ref(policy, scope, current):
    for _ in range(16):
        successor = saved_download_readback_id(policy, scope, current)
        try:
            _, _, task = task_file(successor, policy.TASKS)
        except FileNotFoundError:
            break
        inputs = task.get('inputs') or {}
        if (inputs.get('download_readback_scope') != scope or inputs.get('previous_download_readback_ref') != current
                or task.get('execution_allowed') is not False or task.get('authorization_ref') is not None):
            raise ValueError('原下载能力续核与当前母项目不同')
        _, current, _ = task_file(successor, policy.RECEIPTS, limit=65_536)
    else:
        raise ValueError('下载能力续核链待核对')
    return current


def verify_current_download_runner(auth, policy, binding, *, clock=None):
    """Refresh only the live evidence, keeping fixed user approval and task bytes."""
    scope = auth.get('download_readback_scope')
    if scope is None:
        return verify_download_runner(auth, policy, binding, clock=clock)
    current = latest_saved_download_runner_ref(policy, scope, auth['runner_receipt_ref'])
    verify_download_runner({**auth, 'runner_receipt_ref': current, 'account_readback_ref': current},
                           policy, binding, clock=clock)
    return auth['runner_receipt_ref']


def download_status(task_id=None, *, in_dispatch=False):
    from dsh_download_receipt import CONFIRMATIONS, download_dispatch_time, download_provider, latest_receipt, verify_download_receipt
    from dsh_baidu_client_download import PROVIDER as WINDOWS_CLIENT, ATTEMPTS, UNIFIED_INTAKE_LAYOUT, staging_path

    policy = transfer_policy()
    queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
    route = policy.execution_route()
    result = {'download_enabled': False, 'download_complete': False, 'runner_verified': False,
              'queue': queue['control_phase'], 'route': route['mode']}
    gate = download_stage_gate(policy, queue, route, in_dispatch=in_dispatch)
    result['download_gate'] = gate
    if task_id is None:
        return result

    try:
        _, auth_ref, auth = task_file(task_id, CONFIRMATIONS)
    except FileNotFoundError:
        return {**result, 'task_id': task_id, 'state': 'awaiting_download_authorization'}
    provider = download_provider(auth)
    receipt_ref = latest_receipt(PROJECT, task_id, provider)
    registered = read_desktop_binding()
    progress = verify_download_receipt(PROJECT, authorization_ref=auth_ref,
                                       transfer_task_ref=auth['transfer_task_ref'], receipt_ref=receipt_ref,
                                       expected_session=registered['session_id'], for_execution_gate=True)
    scope = progress.pop('execution_scope')
    if route.get('task_ref') == auth['transfer_task_ref'] and route.get('session_id') == registered['session_id']:
        gate = download_stage_gate(policy, queue, route, scope, in_dispatch=in_dispatch)
        result['download_gate'] = gate
    result.update(task_id=task_id, **progress)
    project_folder = progress.get('acquisition_scope') == 'project_folder'
    if project_folder and provider != WINDOWS_CLIENT:
        if gate == 'awaiting_verified_runner':
            result['download_gate'] = 'awaiting_project_folder_provider'
        return result
    if 'purpose' in route and receipt_ref is None and gate == 'awaiting_verified_runner':
        try:
            transfer_id = Path(auth['transfer_task_ref']['path']).stem
            _, transfer_ref, transfer = task_file(transfer_id, policy.TASKS, limit=65_536)
            if (not project_folder or auth.get('route_revision') != route['revision']
                    or transfer_ref != auth['transfer_task_ref']):
                raise ValueError('下载任务没有绑定当前分组下载归属')
            grouped_download_binding(policy, transfer_ref, transfer, route)
        except (OSError, ValueError, KeyError, TypeError):
            return {**result, 'download_gate': 'grouped_download_not_verified'}
    if (gate != 'awaiting_verified_runner' or receipt_ref is not None
            or (DISPATCH_LOCK.parent / f'{task_id}.attempt.json').exists()):
        return result
    if (route.get('task_ref') != auth['transfer_task_ref'] or route.get('session_id') != registered['session_id']
            or not desktop_preflight()['session']['read_only_ready']):
        return {**result, 'download_gate': 'dedicated_session_or_route_unverified'}
    if project_folder and (PROJECT / ATTEMPTS / f'{task_id}.json').is_file():
        return {**result, 'download_gate': 'reconcile_official_client_attempt'}
    if provider == 'dsh_builtin_browser' and (route.get('browser_binding') or {}).get('browserSession') != auth['browser_session']:
        return {**result, 'download_gate': 'dedicated_session_or_route_unverified'}
    now = datetime.now(timezone.utc)
    if not policy.fresh({'observed_at': download_dispatch_time(auth)}, 1800, now):
        return {**result, 'download_gate': 'fresh_account_or_authorization_required'}
    if auth.get('download_readback_scope') is None:
        account_ref = auth.get('account_readback_ref', route['readback_ref'])
        readback, _ = policy.pin(account_ref, policy.RECEIPTS, 65_536)
        account = (readback.get('result') or {}).get('dedicated_transfer_readback') or {}
        if (account.get('account_matches') is not True or account.get('browser_binding') != route.get('browser_binding')
                or readback.get('session_id') != registered['session_id'] or not policy.fresh(account, 300, now)):
            return {**result, 'download_gate': 'fresh_account_or_authorization_required'}
        if account_ref != route['readback_ref']:
            account_task_id = Path(account_ref['path']).stem
            _, verified = verified_readback(account_task_id, policy, registered, expected_target=progress['cloud_folder'])
            if verified != account:
                return {**result, 'download_gate': 'fresh_account_or_authorization_required'}
    try:
        runner_ref = verify_current_download_runner(auth, policy, registered, clock=now)
    except (OSError, ValueError, KeyError, TypeError):
        return result
    unified = (auth.get('intake_binding') or {}).get('layout') == UNIFIED_INTAKE_LAYOUT
    return {**result, 'runner_verified': True, 'download_enabled': True, 'download_gate': 'ready_for_bound_download',
            'authorization_ref': auth_ref, 'runner_receipt_ref': runner_ref, 'browser_binding': route['browser_binding'],
            'download_browser_session': auth['browser_session'], 'session_id': registered['session_id'], 'route_revision': route['revision'],
            **({'staging_folder': progress['source_folder'] if unified else staging_path(task_id, next(iter(progress['target_roots']))),
                'client_identity': auth['client_identity'], 'client_account_ref': auth['client_account_ref']}
               if project_folder else {}),
            **({'intake_layout': UNIFIED_INTAKE_LAYOUT} if unified else {}),
            **({'folder_initiation': auth['folder_initiation']} if 'folder_initiation' in auth else {}),
            **({'download_provider': provider} if 'download_provider' in auth else {})}


def prepare_download(task_id):
    from dsh_download_receipt import TASKS

    view = download_status(task_id)
    if not view['download_enabled']:
        raise ValueError(f"本次下载未就绪 {view['download_gate']}")
    location = f'{TASKS}{task_id}.json'
    handoff = download_handoff(view)
    if view.get('acquisition_scope') == 'project_folder':
        parent = project_directory((PROJECT / view['staging_folder']).parent)
        if any(parent.iterdir()):
            raise ValueError('暂存目录已有来件，请先按原尝试对账')
    for row in view['progress']:
        destination = PROJECT / view['source_folder'] / row['file']
        project_directory(destination.parent)
        if destination.exists() or destination.is_symlink():
            raise ValueError('下载文件已存在，先核对本地来件')
    project_directory(PROJECT / Path(handoff['receipt_path']).parent)
    try:
        create_record(PROJECT / location, handoff)
    except FileExistsError:
        if read_json(PROJECT / location) != handoff:
            raise ValueError('已有不同的下载任务，先核对原记录')
    return {'task_id': task_id, 'task_path': location, 'sha256': digest(PROJECT / location)}


def download_handoff(view):
    handoff = {key: view[key] for key in ('task_id', 'authorization_ref', 'runner_receipt_ref', 'session_id',
                                         'browser_binding', 'download_browser_session', 'source_folder', 'cloud_folder', 'target_roots',
                                         'range_manifest_ref', 'route_revision')}
    if view.get('acquisition_scope') == 'project_folder':
        handoff.update({key: view[key] for key in ('acquisition_scope', 'staging_folder', 'client_identity',
                                                   'client_account_ref', 'folder_budget_bytes')})
        if view.get('folder_initiation') is not None:
            handoff['folder_initiation'] = view['folder_initiation']
        if view.get('intake_layout') is not None:
            handoff['intake_layout'] = view['intake_layout']
    return {**handoff, **({'download_provider': view['download_provider']} if 'download_provider' in view else {}),
            'schema_version': 1, 'record_type': 'dedicated_download_task', 'producer': 'codex-control',
            'receipt_path': f"_exchange/dsh/download-receipts/{view['task_id']}.json"}


def check_download_dispatch(task_id):
    from dsh_download_receipt import TASKS

    lock = read_json(DISPATCH_LOCK)
    if lock.get('kind') != 'dedicated_download' or lock.get('taskId') != task_id:
        raise ValueError('下载派发未持有本任务锁')
    view = download_status(task_id, in_dispatch=True)
    if not view['download_enabled']:
        raise ValueError(f"本次下载未就绪 {view['download_gate']}")
    _, ref, task = task_file(task_id, TASKS)
    if task != download_handoff(view) or lock.get('sha256') != ref['sha256']:
        raise ValueError('专用下载任务内容或版本已变化')
    return {'task_id': task_id, 'sha256': ref['sha256'], 'session_id': view['session_id']}


def reserve_download_folder(task_id):
    """Reserve precisely one official-client submission. A repeat is readback only."""
    from dsh_baidu_client_download import (ATTEMPTS, PROVIDER, UNIFIED_INTAKE_LAYOUT, local_folder_space, same_binary,
                                          windows_client)
    from dsh_download_receipt import CONFIRMATIONS, TASKS, download_dispatch_time, no_links

    policy = transfer_policy()
    _, task_ref, task = task_file(task_id, TASKS)
    _, auth_ref, auth = task_file(task_id, CONFIRMATIONS)
    accepted = read_json(DISPATCH_LOCK.parent / f'{task_id}.accepted.json')
    session = read_desktop_binding()['session_id']
    client = windows_client()
    context = desktop_preflight()['session']
    gate = download_status(task_id)
    route = policy.execution_route()
    if (task.get('download_provider') != PROVIDER or task.get('acquisition_scope') != 'project_folder'
            or task.get('authorization_ref') != auth_ref or task.get('session_id') != session
            or task.get('folder_initiation') != auth.get('folder_initiation')
            or not same_binary(client, task.get('client_identity'))
            or accepted.get('kind') != 'dedicated_download' or accepted.get('accepted') is not True
            or accepted.get('sessionId') != session or accepted.get('sha256') != task_ref['sha256']
            or accepted.get('taskId') != task_id or gate['download_gate'] != 'awaiting_verified_runner'
            or route.get('revision') != task['route_revision'] or route.get('task_ref') != auth['transfer_task_ref']
            or route.get('session_id') != session or route.get('browser_binding') != task['browser_binding']
            or not context.get('role_verified') or not context.get('identity_verified') or context.get('state') != 'busy'):
        raise ValueError('本项官方客户端下载未绑定到正在执行的登记专用任务')
    path = PROJECT / ATTEMPTS / f'{task_id}.json'
    staging = PROJECT / task['staging_folder']
    unified = (auth.get('intake_binding') or {}).get('layout') == UNIFIED_INTAKE_LAYOUT
    if (unified and (task.get('intake_layout') != UNIFIED_INTAKE_LAYOUT
            or task.get('staging_folder') != task.get('source_folder'))):
        raise ValueError('母文件夹下载位置须与正式版本收件目录一致')
    facts = {'schema_version': 1, 'record_type': 'dedicated_folder_download_attempt', 'state': 'reserved',
             'task_id': task_id, 'task_sha256': task_ref['sha256'], 'session_id': session,
             'authorization_ref': auth_ref, 'output_folder': task['source_folder'], 'staging_folder': task['staging_folder'],
             'target_root_id': next(iter(task['target_roots'].values())), 'client_identity': client}
    if not path.exists():
        budget = task.get('folder_budget_bytes')
        if ('folder_budget_bytes' not in task or 'folder_budget_bytes' not in gate
                or budget != gate['folder_budget_bytes'] or (budget is None and not unified)):
            raise ValueError('下载任务容量与已核实的正式收件范围不同')
        no_links(PROJECT, staging.parent)
        space = local_folder_space(staging.parent, budget, unified=unified)
        if (not policy.fresh({'observed_at': download_dispatch_time(auth)}, 1800, datetime.now(timezone.utc))
                or any(staging.parent.iterdir()) or space['state'] != 'space_available'):
            raise ValueError('正式下载授权、G 盘暂存或实际可用空间需要重新核对')
        verify_current_download_runner(auth, policy, read_desktop_binding())
        try:
            create_record(path, {**facts, 'reserved_at': datetime.now(timezone.utc).isoformat(),
                                  'local_space_at_reservation': space})
        except FileExistsError:
            pass
        else:
            return {'action': 'start_once', 'staging_parent': str(staging.parent), 'local_space': space,
                    'attempt_ref': {'path': path.relative_to(PROJECT).as_posix(), 'sha256': digest(path)}}
    saved = read_json(path)
    if any(saved.get(key) != value for key, value in facts.items() if key != 'client_identity'):
        raise ValueError('原下载尝试身份发生变化，请先对账')
    return {'action': 'watch_existing_only', 'staging_parent': str(staging.parent),
            'attempt_ref': {'path': path.relative_to(PROJECT).as_posix(), 'sha256': digest(path)}}


def official_folder_attempt(task_id):
    from dsh_baidu_client_download import ATTEMPTS, PROVIDER, same_binary
    from dsh_download_receipt import CONFIRMATIONS, TASKS

    _, task_ref, task = task_file(task_id, TASKS)
    _, auth_ref, auth = task_file(task_id, CONFIRMATIONS)
    _, attempt_ref, attempt = task_file(task_id, ATTEMPTS)
    if (task.get('download_provider') != PROVIDER or task.get('acquisition_scope') != 'project_folder'
            or task.get('authorization_ref') != auth_ref or attempt.get('authorization_ref') != auth_ref
            or task.get('task_id') != task_id or attempt.get('task_id') != task_id
            or task_ref['sha256'] != attempt.get('task_sha256')
            or read_desktop_binding()['session_id'] != attempt.get('session_id')
            or auth.get('session_id') != attempt.get('session_id')
            or not same_binary(auth.get('client_identity'), attempt.get('client_identity'))):
        raise ValueError('缺少原登记专用 DSH 的官方客户端母文件夹尝试')
    return task, auth, attempt, auth_ref, attempt_ref


def download_folder_space(task_id):
    """Read the destination volume of the exact reserved attempt without starting or retrying it."""
    from dsh_baidu_client_download import UNIFIED_INTAKE_LAYOUT, local_folder_space
    from dsh_download_receipt import no_links

    task, auth, attempt, _, attempt_ref = official_folder_attempt(task_id)
    staging = task['staging_folder']
    unified = (auth.get('intake_binding') or {}).get('layout') == UNIFIED_INTAKE_LAYOUT
    if (staging != attempt.get('staging_folder') or 'folder_budget_bytes' not in task
            or (unified and staging != task.get('source_folder'))):
        raise ValueError('收件卷与原客户端下载尝试不同')
    parent = (PROJECT / staging).parent
    no_links(PROJECT, parent)
    budget = task['folder_budget_bytes']
    space = local_folder_space(parent, budget, unified=unified)
    return {'task_id': task_id, 'attempt_ref': attempt_ref, 'free_bytes': space['free_bytes'],
            'total_bytes': space['total_bytes'], 'folder_budget_bytes': budget,
            'state': 'disk_full' if space['state'] == 'disk_full' else 'space_available',
            'action': 'pause_original_and_reconcile' if space['state'] == 'disk_full' else 'watch_existing_only'}


def download_observation_result(path, record):
    reference = {'path': path.relative_to(PROJECT).as_posix(), 'sha256': digest(path)}
    return {key: record[key] for key in ('state', 'operation_id', 'progress_percent', 'observed_at')} | {'observation_ref': reference}


def observe_download_folder(task_id, pane, row, state, local_path, progress_id=None, file=None, *,
                            visible_row=False, completed_row=False, background_only=False):
    from dsh_baidu_client_download import (
        OBSERVATIONS, UNIFIED_INTAKE_LAYOUT, NativeObservationUnavailable, client_transfer_observation, same_binary,
        signed_completed_transfer_observation, signed_visible_transfer_observation, windows_client,
    )

    task, auth, attempt, _, attempt_ref = official_folder_attempt(task_id)
    policy = transfer_policy()
    if file is not None and not policy.relative_file(file):
        raise ValueError('文件不在这次读取的本机原母项下')
    client = windows_client()
    if not same_binary(client, attempt['client_identity']):
        raise ValueError('原尝试的官方客户端已换版本，先核对原结果')
    target = PROJECT / task['staging_folder']
    expected = target / file if file is not None else target
    if background_only and not (visible_row or completed_row):
        raise ValueError('--background-only 适用于原传输行或完成行自动读回')
    if visible_row or completed_row:
        if any(value is not None for value in (pane, row, state, local_path, progress_id)):
            raise ValueError('自动读取签名客户端时不接受调用者提供的界面控件')
        options = {'allow_visible_fallback': False} if background_only else {}
        try:
            if completed_row:
                if file is not None:
                    raise ValueError('完成表的组合读回只适用于整个母文件夹')
                if task.get('intake_layout') == UNIFIED_INTAKE_LAYOUT:
                    options['intake_binding'] = auth['intake_binding']
                pane_result = signed_completed_transfer_observation(client, expected, attempt['reserved_at'], **options)
            else:
                pane_result = signed_visible_transfer_observation(client, expected, **options)
        except NativeObservationUnavailable as unavailable:
            return {'task_id': task_id, 'attempt_ref': attempt_ref, 'state': 'awaiting_client_display',
                    'reason': str(unavailable)}
        row_identity = 'signed-absolute-path\0' + os.path.normcase(str(target))
    else:
        if not all(value is not None for value in (pane, row, state, local_path)):
            raise ValueError('指定四个真实控件、--visible-row 或 --completed-row')
        pane_result = client_transfer_observation(client, pane, row, state, local_path, progress_id)
        row_identity = pane + '\0' + row
    if not isinstance(pane_result['path'], str) or Path(pane_result['path']) != expected:
        raise ValueError('本机传输行的实际落盘位置与预留目标不同')
    records = project_directory(PROJECT / OBSERVATIONS)
    prior_path, prior = None, None
    for old in reversed(sorted(records.glob(f'{task_id}-*.json'))):
        value = read_json(old)
        if value.get('scope') == 'whole_project_folder' and value.get('attempt_ref') == attempt_ref:
            prior_path, prior = old, value
            break
    if prior and (prior.get('schema_version') != 1
                  or prior.get('record_type') != 'official_client_transfer_observation'
                  or prior.get('task_id') != task_id or prior.get('staging_folder') != task['staging_folder']
                  or not isinstance(prior.get('operation_id'), str)
                  or not re.fullmatch(r'client-[a-f0-9]{40}', prior['operation_id'])
                  or not same_binary(client, prior.get('client_identity'))):
        raise ValueError('既有传输观察与原下载任务或客户端不同，须先核对')
    now = datetime.now(timezone.utc).isoformat()
    if file is not None:
        if prior is None:
            raise ValueError('请先在原传输面板读回同一母项的本机传输行')
        operation_id = prior['operation_id']
        started, changed = prior['started_at'], prior['progress_changed_at']
    else:
        operation_id = 'client-' + hashlib.sha256((attempt_ref['sha256'] + '\0' + row_identity).encode()).hexdigest()[:40]
        signed_methods = ('signed_client_accessible_completed_row', 'signed_client_completed_row')
        evidence = pane_result.get('evidence') or {}
        signed_completion = (completed_row and pane_result['state'] == 'complete' and pane_result['progress_percent'] == 100
                             and evidence.get('method') in (signed_methods[:1] if background_only else signed_methods))
        if prior and prior['state'] == 'complete':
            if pane_result['state'] != 'complete':
                raise ValueError('同一原下载已有完成回证，须沿原结果核对')
            prior_evidence = prior.get('observation_evidence') or {}
            if signed_completion and prior_evidence.get('method') in signed_methods:
                proof_fields = ('staging_files', 'staging_bytes', 'staging_created_at', 'client_row_time')
                if all(key in prior_evidence and prior_evidence[key] == evidence.get(key) for key in proof_fields):
                    return download_observation_result(prior_path, prior)
                raise ValueError('同一原下载的完成回证已有变化，须先核对')
        if prior and prior['operation_id'] != operation_id:
            # Explicit UIA identifiers and a signed completion use different keys.
            # Only an already verified completion of this attempt's frozen path may join the former.
            if not signed_completion or prior['state'] not in ('running', 'paused'):
                raise ValueError('客户端出现不同传输行，请核对原下载任务，不创建新操作')
            operation_id = prior['operation_id']
        started = prior['started_at'] if prior else now
        unchanged = (prior and all(prior.get(key) == pane_result[key] for key in ('state', 'progress_percent')))
        changed = prior['progress_changed_at'] if unchanged else now
    record = {'schema_version': 1, 'record_type': 'official_client_transfer_observation', 'attempt_ref': attempt_ref,
              'task_id': task_id, 'operation_id': operation_id, 'scope': 'local_file' if file is not None else 'whole_project_folder',
              **({'file': file} if file is not None else {}), 'state': pane_result['state'],
              **({'observation_evidence': pane_result['evidence']} if 'evidence' in pane_result else {}),
              'progress_percent': pane_result['progress_percent'], 'staging_folder': task['staging_folder'],
              'observed_at': now, 'started_at': started, 'progress_changed_at': changed, 'client_identity': client}
    path = records / f'{task_id}-{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}-{uuid4().hex[:8]}.json'
    create_record(path, record)
    return download_observation_result(path, record)


def receive_download_folder(task_id, observation_id, closed_ids):
    from dsh_baidu_client_download import (OBSERVATIONS, STABILITY_WINDOW_SECONDS, UNIFIED_INTAKE_LAYOUT,
                                          copy_closed_file, folder_source_budget, frozen_folder_progress,
                                          verify_completed_staging_amount)
    from dsh_download_receipt import RECEIPTS, checked_time, latest_receipt, no_links, verified_transfer

    task, auth, attempt, auth_ref, attempt_ref = official_folder_attempt(task_id)
    _, parent_ref, parent = task_file(observation_id, OBSERVATIONS)
    if parent.get('attempt_ref') != attempt_ref or parent.get('scope') != 'whole_project_folder':
        raise ValueError('母项读回与原下载尝试不同')
    now = datetime.now(timezone.utc)
    policy = transfer_policy()
    staging = PROJECT / task['staging_folder']
    intake = PROJECT / task['source_folder']
    prior_ref = latest_receipt(PROJECT, task_id, auth['download_provider'])
    prior = policy.pin(prior_ref, RECEIPTS, 8_388_608)[0] if prior_ref else None
    before = (prior or {}).get('client_transfer') or {}
    if before and (before.get('operation_id') != parent.get('operation_id')
            or checked_time(parent['observed_at']) < checked_time(before['native_observed_at'])):
        raise ValueError('母项传输记录回退，须先核对原任务进度')
    if before.get('state') == 'complete':
        return {'state': 'already_received', 'receipt_ref': prior_ref}
    current = policy.Journal(policy.BRANCH / 'state')
    _, _, scope, targets = verified_transfer(vars(policy), PROJECT, auth, auth['transfer_task_ref'], current)
    unified = (auth.get('intake_binding') or {}).get('layout') == UNIFIED_INTAKE_LAYOUT
    budget = folder_source_budget(scope, unified=unified)
    if 'folder_budget_bytes' not in task or task['folder_budget_bytes'] != budget:
        raise ValueError('本次正式收件容量与原授权范围不同')
    complete = parent.get('state') == 'complete'
    closed = {row['file']: row for row in before.get('closed_files', [])}
    new_sources = {}
    received_directories = []
    if complete:
        stack = [staging]
        while stack:
            parent_path = stack.pop()
            no_links(PROJECT, parent_path)
            for path in parent_path.iterdir():
                if path.is_symlink() or not path.is_dir():
                    no_links(PROJECT, path, file=True)
                    new_sources[path.relative_to(staging).as_posix()] = (parent_ref, parent['observed_at'])
                else:
                    no_links(PROJECT, path)
                    relative = path.relative_to(staging).as_posix()
                    if not policy.relative_file(relative):
                        raise ValueError('暂存目录的目录名未得到核实')
                    received_directories.append(relative)
                    stack.append(path)
    else:
        for closed_id in closed_ids:
            _, leaf_ref, leaf = task_file(closed_id, OBSERVATIONS)
            if (leaf.get('attempt_ref') != attempt_ref or leaf.get('scope') != 'local_file'
                    or leaf.get('state') != 'complete' or leaf.get('operation_id') != parent.get('operation_id')
                    or not policy.relative_file(leaf.get('file'))):
                raise ValueError('部分实收只能登记原任务中已经完成的本机下载文件')
            new_sources[leaf['file']] = (leaf_ref, leaf['observed_at'])
    files = []
    for file, (observation, recorded_at) in new_sources.items():
        if now.timestamp() - checked_time(recorded_at).timestamp() < STABILITY_WINDOW_SECONDS:
            raise ValueError('等本机文件完成写入后再验证实收')
        if not policy.relative_file(file) or file.casefold().endswith(('.part', '.tmp', '.crdownload', '.baiduyun.p.downloading', '.bdtmp')):
            raise ValueError('暂存还有未完成文件，请留在原传输任务核实')
        path = staging / file
        source = no_links(PROJECT, path, file=True)
        files.append((file, observation, recorded_at, path, source.st_size))
    total = sum(size for _, _, _, _, size in files) + sum(row['bytes'] for name, row in closed.items() if name not in new_sources)
    if budget is not None and total > budget:
        raise ValueError('本次来件超出已确认的母文件夹下载范围预算')
    if complete:
        verify_completed_staging_amount(parent, len(files), total)
    for file, observation, recorded_at, path, size in files:
        fingerprint = digest(path)
        if staging != intake:
            copy_closed_file(PROJECT, path, intake / file, size, fingerprint)
        closed[file] = {'file': file, 'bytes': size, 'sha256': fingerprint,
                        'official_closed': True, 'completed_at': recorded_at, 'observation_ref': observation}
    if complete:
        for name in sorted(received_directories):
            project_directory(intake / name)
    transfer = {'observation': 'official_windows_transfer_panel', 'observation_ref': parent_ref,
                'scope': 'whole_project_folder', 'target_root_id': attempt['target_root_id'],
                'staging_folder': task['staging_folder'], 'output_folder': task['source_folder'],
                'account_ref': auth['client_account_ref'], 'client_identity': parent['client_identity'],
                'operation_id': parent['operation_id'], 'state': parent['state'], 'folder_selected_without_listing': True,
                'started_at': parent['started_at'], 'progress_changed_at': parent['progress_changed_at'],
                'native_observed_at': parent['observed_at'], 'closed_files': sorted(closed.values(), key=lambda item: item['file']),
                **({'all_children_completed': True, 'pending_count': 0, 'failed_count': 0,
                    'closed_directories': sorted(received_directories)} if complete else {})}
    receipt = {'schema_version': 1, 'record_type': 'dsh_download_receipt', 'producer': 'dsh',
               'task_id': task_id, 'task_sha256': attempt['task_sha256'], 'authorization_ref': auth_ref,
               'session_id': auth['session_id'], 'browser_session': auth['browser_session'], 'provider': auth['download_provider'],
               'acquisition_scope': 'project_folder', 'observed_at': now.isoformat(), 'attempt_ref': attempt_ref,
               'client_transfer': transfer}
    # Validate the candidate directly before making the new immutable receipt visible to production.
    result = frozen_folder_progress(PROJECT, vars(policy), auth, receipt, auth_ref, task_id, task['source_folder'], scope, targets)
    revision = 1 if prior_ref is None else int(Path(prior_ref['path']).stem.rsplit('-', 1)[1]) + 1
    target_path = PROJECT / RECEIPTS / f'{task_id}-{revision:06d}.json'
    create_record(target_path, receipt)
    reference = {'path': target_path.relative_to(PROJECT).as_posix(), 'sha256': digest(target_path)}
    return {'state': result['state'], 'received_files': len(result['files']), 'received_bytes': result['stable_bytes'],
            'download_complete': result['download_complete'], 'receipt_ref': reference}


def authorized_download_file(task_id, name):
    from dsh_download_receipt import CONFIRMATIONS, TASKS, download_provider, verify_download_receipt

    policy = transfer_policy()
    _, task_ref, task = task_file(task_id, TASKS)
    _, auth_ref, auth = task_file(task_id, CONFIRMATIONS)
    accepted = read_json(DISPATCH_LOCK.parent / f'{task_id}.accepted.json')
    session = read_desktop_binding()['session_id']
    route = policy.execution_route()
    queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
    holds = {row['scope'] for row in queue['blocks'] if not row['resolved']} | {row['scope'] for row in queue['invalid']}
    current = desktop_preflight()['session']
    if (route.get('mode') != 'dedicated' or route.get('revision') != task.get('route_revision')
            or route.get('task_ref') != auth.get('transfer_task_ref') or route.get('session_id') != session
            or route.get('browser_binding') != task.get('browser_binding')
            or not current.get('identity_verified') or not current.get('role_verified') or current.get('state') != 'busy'
            or task.get('session_id') != session or task.get('authorization_ref') != auth_ref
            or accepted.get('kind') != 'dedicated_download' or accepted.get('accepted') is not True
            or accepted.get('sessionId') != session or accepted.get('sha256') != task_ref['sha256']
            or accepted.get('taskId') != task_id or holds & {'site', 'platform:baidu', 'platform:wangzjk'}
            or queue['control_phase'] != 'paused' or queue['lease']['held']):
        raise ValueError('专用下载任务未运行、平台已暂停或实际授权已变化')
    if not policy.fresh({'observed_at': auth.get('confirmed_at')}, 1800, datetime.now(timezone.utc)):
        raise ValueError('本次下载授权已失效')
    progress = verify_download_receipt(PROJECT, authorization_ref=auth_ref, transfer_task_ref=route['task_ref'], expected_session=session)
    candidates = [item for item in progress['progress'] if item['file'] == name]
    if len(candidates) != 1 or task['range_manifest_ref'] != progress['range_manifest_ref']:
        raise ValueError('文件不在当前授权下载范围')
    output = PROJECT / progress['source_folder'] / name
    exact(output.parent)
    key = hashlib.sha256(name.encode()).hexdigest()
    reservation = ROOT / 'download-file-attempts' / task_id / f'{key}.json'
    facts = {'task_id': task_id, 'file': name, 'task_ref': task_ref, 'session_id': session,
             'expected_bytes': candidates[0]['bytes'], 'output': str(output),
             'cloud_path': progress['cloud_folder'] + '/' + name,
             'target_root_id': progress['target_roots'][name.split('/', 1)[0]],
             'download_browser_session': auth['browser_session']}
    if download_provider(auth) == 'dsh_builtin_browser':
        stage = PROJECT / '下载暂存/.worldanalysis-downloads' / task_id / f'{key}.part'
        facts['download_path'] = str(stage)
    return reservation, facts


def reserve_download_file(task_id, name):
    reservation, facts = authorized_download_file(task_id, name)
    output = Path(facts['output'])
    if output.exists() or output.is_symlink():
        raise ValueError('实际文件已存在，先核对原下载结果')
    if 'download_path' in facts:
        stage = Path(facts['download_path'])
        project_directory(stage.parent)
        if stage.exists() or stage.is_symlink():
            raise ValueError('暂存文件已存在，先核对原下载结果')
    try:
        create_record(reservation, {**facts, 'reserved_at': datetime.now(timezone.utc).isoformat()})
    except FileExistsError:
        raise ValueError('已有该文件的下载尝试，核对同一原操作后续查') from None
    return facts


def finalize_download_file(task_id, name, fingerprint):
    from dsh_download_receipt import HASH, local_file, no_links

    reservation, facts = authorized_download_file(task_id, name)
    recorded = read_json(reservation)
    if ('download_path' not in facts or set(recorded) != {*facts, 'reserved_at'}
            or any(recorded[key] != value for key, value in facts.items()) or not HASH.fullmatch(fingerprint)):
        raise ValueError('下载预留、暂存文件或摘要不匹配')
    stage, output = Path(facts['download_path']), Path(facts['output'])
    local_file(PROJECT, stage, size=facts['expected_bytes'], fingerprint=fingerprint)
    if no_links(PROJECT, stage.parent).st_dev != no_links(PROJECT, output.parent).st_dev:
        raise ValueError('暂存与实际收件必须位于同一卷')
    if os.name != 'nt':
        raise ValueError('专用桌面下载使用 Windows 的同卷收件操作')
    # On Windows rename fails when the destination exists. A retry must reconcile the same receipt.
    stage.rename(output)
    verified = local_file(PROJECT, output, size=facts['expected_bytes'], fingerprint=fingerprint)
    return {'task_id': task_id, 'file': name, 'output': str(output), **verified}


def verify_ranked_readback(task_id, task_ref, inputs, request, policy, session, proof, rank, *, acquisition_scope=None,
                           library=None, receipt_ref=None):
    from catalog_model import open_index
    from confirm_gate import stamp
    from transfer_requests import (DISPATCHES, IDENTITY, MAX_BATCH, RANGES, REQUEST_ID, REQUESTS,
                                   current_account_selection, current_scope, read_record, scope_dispatch, valid_scope_inputs,
                                   validate_elastic_capacity, verified_previous_step)

    request_ref = inputs.get('transfer_request_ref')
    scope_options = {} if acquisition_scope is None else {'acquisition_scope': acquisition_scope}
    capacity_policy_ref = inputs.get('capacity_policy_ref')
    if capacity_policy_ref is not None:
        validate_elastic_capacity(PROJECT, request_ref, capacity_policy_ref)
        if proof.get('capacity_policy_ref') != capacity_policy_ref:
            raise ValueError('单项核对的容量政策与任务不一致')
    project_folder = acquisition_scope == 'project_folder'
    request_id = request.get('record_id') if request else None
    items = request.get('items') if request else None
    if (type(rank) is not int or not isinstance(items, list) or not 1 <= rank <= len(items) <= MAX_BATCH
            or (len(items) == 1 and request.get('transport_first') is not True)
            or not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id)
            or request_ref['path'] != REQUESTS + request_id + '.json'
            or request.get('record_type') != 'transfer_request' or request.get('producer') != 'codex-control'
            or request.get('state') != 'await_dsh_scope' or request.get('execution_allowed') is not False
            or request.get('order_mode') != 'strict' or request.get('receive_target') != proof['target']
            or not valid_scope_inputs(inputs, request_ref) or inputs.get('item_rank') != rank
            or not verified_previous_step(PROJECT, request, request_ref, rank, inputs)
            or inputs.get('acquisition_scope') != acquisition_scope or proof.get('acquisition_scope') != acquisition_scope):
        raise ValueError('单项核对须匹配原申请、顺位及目标目录')
    current_id, _, current_ref = current_scope(PROJECT, request_id, request_ref)
    if (current_id != task_id or current_ref != task_ref
            or scope_dispatch(PROJECT, task_id, task_ref) != ('notification_accepted', session)):
        raise ValueError('单项核对缺少当前任务的专用 DSH 接收记录')
    account_ref = inputs.get('current_account_ref')
    if account_ref is not None:
        if (proof.get('current_account_ref') != account_ref or proof.get('account_logged_in') is not True
                or proof.get('current_official_challenge_visible') is not False or proof.get('account_matches') is not True):
            raise ValueError('当前官网账号、用户选择或验证状态尚未读回')
        current_account_selection(PROJECT, account_ref, request_ref, proof['browser_binding'], session, readback_ref=receipt_ref)
    attempt, _ = read_record(PROJECT, DISPATCHES, task_id, suffix='.attempt.json')
    accepted, _ = read_record(PROJECT, DISPATCHES, task_id, suffix='.accepted.json')
    attempted_at, received_at, observed_at = (stamp(attempt.get('at')), stamp(accepted.get('at')),
                                               stamp(proof.get('observed_at')))
    if not (attempted_at and received_at and observed_at and attempted_at <= received_at <= observed_at):
        raise ValueError('单项核对的实际派发、接收与观察时间不一致')

    item = items[rank - 1]
    manifests = proof.get('range_manifests')
    observations = proof.get('item_results')
    if (not isinstance(item, dict) or type(item.get('item_rank')) is not int or item['item_rank'] != rank
            or not isinstance(manifests, list) or len(manifests) != 1
            or not isinstance(observations, list) or len(observations) != 1 or not isinstance(observations[0], dict)):
        raise ValueError('单项核对须提供唯一的实际清单和单项观察')
    observation = observations[0]
    item_at = stamp(observation.get('observed_at'))
    if (type(observation.get('item_rank')) is not int or observation['item_rank'] != rank
            or any(observation.get(key) != item.get(key) for key in ('article_id', 'resource_version_id'))
            or not item_at or not received_at <= item_at <= observed_at
            or observation.get('project_folder_visible' if project_folder else 'share_file_list_visible') is not True
            or any(observation.get(key) is True for key in ('security_verification_visible', 'login_required',
                                                           'site_rejection_visible'))):
        raise ValueError('单项核对缺少同版资料清单的实际观察')
    manifest, _ = policy.pin(manifests[0], RANGES, 2_000_000)
    if any(not item.get(key) or item[key] != manifest.get(key) for key in IDENTITY):
        raise ValueError('单项核对清单的发布来源或资料版本不同')
    if library is None:
        library = open_index()
    version = library.by_id.get(item['resource_version_id']) or {}
    if not any(all(source.get(key) == item[key] for key in ('site_id', 'article_id', 'article_revision'))
               for source in version.get('sources', ())):
        raise ValueError('原申请的同版资料入口已变化')
    article = policy.current_article(library.adapters[policy.SITE].articles, library.share_locations,
                                     {**item, 'receive_target': request['receive_target']})
    share = article['shares'][0]['url']
    source_key = policy.source_key(share)
    source_id = f'src_{source_key}'
    source_revision = manifest.get('source_revision')
    if (not source_key or manifest.get('source_id') != source_id
            or manifest.get('share_sha256') != hashlib.sha256(share.encode()).hexdigest()
            or item.get('source_id') not in (None, source_id)
            or item.get('source_revision') not in (None, source_revision)):
        raise ValueError('单项核对清单与同版获授权分享不一致')
    fact = policy.range_facts({**item, 'source_id': source_id, 'source_revision': source_revision}, manifest, **scope_options)
    if fact.get('capacity_policy_ref') != capacity_policy_ref:
        raise ValueError('单项清单的容量政策与任务不一致')
    if (observation.get('browser_tab_id') != proof['browser_binding']['panTab']
            or observation.get('canonical_share_sha256') != fact['source_sha256']):
        raise ValueError('单项核对的原分享标签或网址指纹不一致')
    counts = {'root_count': len(fact['roots'])}
    if project_folder:
        size = fact['size_evidence']
        size_at = stamp(size['observed_at'])
        size_deadline = observed_at if size.get('evidence_class') == 'prior_official_listing_estimate' else item_at
        if (observation.get('source_root_id') != fact['roots'][0]['source_id'] or observation.get('size_evidence') != size
                or (size.get('evidence_class') == 'prior_official_listing_estimate'
                    and size.get('basis_ref') != inputs.get('capacity_estimate_ref'))
                or not size_at or not received_at <= size_at <= size_deadline):
            raise ValueError('母文件夹标识或官方整项容量未获同一回证')
    else:
        counts.update(recursive_file_count=len(fact['files']), total_bytes=fact['bytes'])
    if (fact['destination'] != proof['target']
            or any(type(observation.get(key)) is not int or observation[key] != count for key, count in counts.items())):
        raise ValueError('单项核对的原目标、件数或字节不一致')
    floor = read_json(policy.BRANCH / 'state/capacity-policy.json')['minimum_free_bytes']
    if type(floor) is not int or floor <= 0:
        raise ValueError('网盘容量策略不可用')
    verify_route_capacity(policy, proof, fact['bytes'], floor=floor, capacity_policy_ref=capacity_policy_ref)


def verified_readback(task_id, policy, binding, *, expected_target=None, expected_item_rank=None, acquisition_scope=None, library=None):
    return _verified_readback(task_id, policy, binding, expected_target=expected_target,
                              expected_item_rank=expected_item_rank, acquisition_scope=acquisition_scope, library=library)


def verified_takeover_readback(task_id, policy, binding, *, expected_target):
    """Verify the current account for native takeover separately from historical identity."""
    return _verified_readback(task_id, policy, binding, expected_target=expected_target, verification_takeover=True)


def _verified_readback(task_id, policy, binding, *, expected_target, expected_item_rank=None, verification_takeover=False,
                       acquisition_scope=None, library=None):
    from confirm_gate import valid_browser_binding

    if not desktop_preflight()['session']['read_only_ready']:
        raise ValueError('专用桌面会话未就绪')
    _, task_ref, task = task_file(task_id, policy.TASKS)
    receipt_path, receipt_ref, receipt = task_file(task_id, '_exchange/dsh/receipts/')
    inputs = task.get('inputs') or {}
    result = receipt.get('result') or {}
    proof = result.get('dedicated_transfer_readback') or {}
    if (acquisition_scope not in (None, 'project_folder')
            or (acquisition_scope is not None and (type(expected_item_rank) is not int or not 1 <= expected_item_rank <= 4
                                                  or inputs.get('item_rank') != expected_item_rank))
            or inputs.get('acquisition_scope') != acquisition_scope or proof.get('acquisition_scope') != acquisition_scope):
        raise ValueError('专用 DSH 回执的母文件夹范围未获当次明确核对')
    session = binding['session_id']
    portable = task.get('target_role') == 'dedicated_dsh' and task.get('execution_allowed') is False
    if verification_takeover:
        takeover = proof.get('verification_takeover')
        account_id = takeover.get('account_id_sha256') if isinstance(takeover, dict) else None
        valid_account = (portable and isinstance(account_id, str) and re.fullmatch(r'[a-f0-9]{64}', account_id) is not None
                         and takeover.get('current_account_verified') is True)
    else:
        valid_account = proof.get('account_matches') is True
    if portable:
        handoff = preflight_task(task_id)
        session_matches = handoff['dispatch_session_id'] == session and handoff['receipt'] == 'task_identity_matched'
    else:
        session_matches = task.get('target_session_id') == session
    request = None
    request_ref = inputs.get('transfer_request_ref')
    if request_ref is not None:
        request, _ = policy.pin(request_ref, '_exchange/control/transfer-requests/', 65_536)
    expected_state = 'ready_for_review' if expected_item_rank is None else 'needs_followup'
    if (not session_matches or task.get('authorization_ref') is not None
            or task.get('demo') is True or inputs.get('kind') != 'dedicated_transfer_readback'
            or not receipt_path_matches(task.get('receipt_path'), receipt_path) or task.get('state') != 'ready'
            or task.get('schema_version') != 1 or task.get('task_id') != task_id or task.get('record_type') != 'control_task'
            or task.get('plan_version') != 'V4' or task.get('producer') != 'codex-control'
            or receipt.get('producer') != 'dsh' or receipt.get('record_type') != 'dsh_receipt'
            or receipt.get('schema_version') != 1 or receipt.get('plan_version') != 'V4'
            or Path(receipt.get('cwd', '')) != PROJECT
            or receipt.get('task_id') != task_id or receipt.get('session_id') != session
            or receipt.get('task_sha256') != task_ref['sha256'] or receipt.get('state') != expected_state
            or receipt.get('demo') is True or receipt.get('execution_allowed') is not False
            or type(proof.get('cloud_submissions')) is not int or proof['cloud_submissions'] != 0
            or proof.get('evidence_class') != 'normal_dsh_browser_readback'
            or not valid_account or proof.get('target') != (expected_target or policy.TARGET)
            or proof.get('transfer_request_ref') != request_ref
            or proof.get('target_readback_verified') is not True or not policy.fresh(proof, scope_readback_age(proof), datetime.now(timezone.utc))):
        raise ValueError('缺少专用会话当次账号及目标目录只读回执')
    require_share = not verification_takeover or takeover.get('original_page_accessible') is not False
    if not valid_browser_binding(proof.get('browser_binding'), share_required=require_share):
        raise ValueError('网盘浏览器绑定不完整')
    if expected_item_rank is not None:
        if not portable:
            raise ValueError('单项核对须经专用 DSH 只读任务处理')
        verify_ranked_readback(task_id, task_ref, inputs, request, policy, session, proof, expected_item_rank,
                               acquisition_scope=acquisition_scope, library=library, receipt_ref=receipt_ref)
    return receipt_ref, proof


def change_route(action, revision, task_id=None, readback_task_id=None):
    policy = transfer_policy()
    queue = policy.CrawlQueue(policy.BRANCH / 'state')
    with dispatch_lock('dsh_cutover'):
        with queue.lease('dsh-cutover'):
            route = policy.execution_route()
            live = queue.status()
            if route['revision'] != revision or live['control_phase'] != 'paused':
                raise ValueError('执行归属已变化或旧队列未停止，请重新检查')
            if action == 'suspend':
                if route['mode'] != 'legacy' or not desktop_preflight()['session']['read_only_ready']:
                    raise ValueError('旧入口未绑定或专用接收端尚未验证')
                legacy = legacy_preflight(policy)
                if not legacy['read_only_ready'] and legacy.get('routing_can_suspend') is not True:
                    raise ValueError('旧会话尚未读回空闲，请先核对已有任务')
                change = {'mode': 'paused'}
            elif action == 'enable':
                if route['mode'] != 'paused':
                    raise ValueError('请先暂停旧入口并核对执行归属')
                holds = route_holds(policy, live)
                if holds and holds != {'platform:baidu'}:
                    raise ValueError('平台门禁尚未解除')
                binding = read_desktop_binding()
                _, task_ref, task = task_file(task_id, policy.TASKS)
                _, _, readback_task = task_file(readback_task_id, policy.TASKS)
                task_inputs = task.get('inputs') or {}
                request_ref = task_inputs.get('transfer_request_ref')
                if (readback_task.get('inputs') or {}).get('transfer_request_ref') != request_ref:
                    raise ValueError('任务与专用读回使用不同的转存申请')
                if request_ref is not None:
                    from workspace_paths import configured_cloud_root

                    rank_options = {}
                    if 'request_item_rank' in task_inputs:
                        rank = task_inputs['request_item_rank']
                        if type(rank) is not int or not 1 <= rank <= 4:
                            raise ValueError('正式单件任务须绑定原申请的当前顺位')
                        rank_options['expected_item_rank'] = rank
                    if 'acquisition_scope' in task_inputs:
                        if task_inputs['acquisition_scope'] != 'project_folder' or not rank_options:
                            raise ValueError('正式母文件夹范围须明确绑定原申请的当前顺位')
                        rank_options['acquisition_scope'] = 'project_folder'
                    target = configured_cloud_root({'cloud_destination': task_inputs.get('receive_target')})
                    receipt_ref, proof = verified_readback(readback_task_id, policy, binding,
                                                           expected_target=target, **rank_options)
                    if receipt_ref != task_inputs.get('scope_receipt_ref'):
                        raise ValueError('本次范围回执与正式任务锁定的回执不一致')
                else:
                    receipt_ref, proof = verified_readback(readback_task_id, policy, binding)
                observed_intake = task_inputs.get('intake_binding')
                if observed_intake is None or not intake_binding(observed_intake):
                    raise ValueError('正式任务尚未锁定收件位置')
                _, _, _, scopes = policy.build_artifacts(task_ref, expected_session=binding['session_id'])
                permission = scopes[0].get('current_project_historical_hold') if len(scopes) == 1 else None
                if route_holds(policy, live, permission):
                    raise ValueError('平台门禁尚未解除')
                minimum = int(read_json(policy.BRANCH / 'state/capacity-policy.json')['minimum_free_bytes'])
                verify_scoped_route_capacity(policy, proof, scopes, floor=minimum)
                change = {'mode': 'dedicated', 'task_ref': task_ref, 'session_id': binding['session_id'],
                          'readback_ref': receipt_ref, 'browser_binding': proof['browser_binding'], 'intake_binding': observed_intake,
                          'desktop_binding_ref': {'path': policy.DEDICATED_BINDING, 'sha256': digest(DESKTOP_READBACK_BINDING)}}
            elif action == 'rollback':
                if route['mode'] != 'dedicated':
                    raise ValueError('目前没有已启用的专用任务')
                change = {'mode': 'paused'}
            elif action == 'restore-legacy':
                if (route['mode'] != 'paused' or not legacy_preflight(policy)['read_only_ready']
                        or not desktop_preflight()['session']['read_only_ready']):
                    raise ValueError('双端会话尚未核实空闲，暂不能恢复旧接收端')
                change = {'mode': 'legacy'}
            else:
                raise ValueError('不支持的执行归属操作')
            saved = {**change, 'schema_version': 1, 'revision': revision + 1,
                     'observed_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
            write_json(PROJECT / policy.EXECUTOR_ROUTE, saved)
            if policy.execution_route() != saved:
                raise ValueError('执行归属保存未读回，请人工核对')
            return {'mode': saved['mode'], 'revision': saved['revision'], 'legacy_queue': live['control_phase'],
                    'task_bound': saved['mode'] == 'dedicated'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    install = commands.add_parser("prepare", help="从本机签名发行件准备项目内运行目录")
    install.add_argument("distribution", type=Path)
    commands.add_parser("verify", help="启动隔离服务，核对 MCP 和本机界面后退出")
    serve = commands.add_parser("serve", help="在当前终端运行专用界面，使用 Ctrl+C 退出")
    serve.add_argument("--port", type=int, default=8781)
    serve.add_argument("--open", action="store_true", help="通过官方启动器打开已认证的本机界面")
    commands.add_parser("desktop", help="打开 Worldanalysis 专用 Windows 桌面程序")
    commands.add_parser("status", help="查看隔离验证记录和正式接管状态")
    market = commands.add_parser("market", help="启用或关闭专用 Profile 的内置插件市场")
    market.add_argument("state", choices=("enable", "disable"))
    check = commands.add_parser("preflight", help="只读检查专用桥接、正式派发门禁及共享任务")
    check.add_argument("--task-id")
    rebind = commands.add_parser('rebind-desktop', help='现场核对并登记替换后的专用桌面会话')
    rebind.add_argument('session_id')
    readback = commands.add_parser('prepare-readback', help='持久化一项无执行授权的专用 DSH 读回任务')
    readback.add_argument('kind', choices=('dedicated_local_readback', 'dedicated_transfer_readback', 'dedicated_download_runner_readback'))
    readback.add_argument('--transfer-request-id')
    readback.add_argument('--windows-download-client', action='store_true')
    saved_download = commands.add_parser('prepare-saved-download-readback', help='核对已转存的同一母项目的官方客户端下载能力')
    saved_download.add_argument('transfer_task_id')
    saved_download.add_argument('rank', type=int)
    saved_download.add_argument('operation_id')
    saved_download.add_argument('--refresh-from')
    auto_readback = commands.add_parser('ensure-saved-download-readback', help='接续 Native 已转存的统一收件项目的只读下载核对')
    auto_readback.add_argument('transfer_task_id')
    notify = commands.add_parser('notify-readback', help='通知专用 DSH 读取既有只读任务')
    notify.add_argument('task_id')
    for action in ('notify-cloud-cleanup', 'check-cloud-cleanup-dispatch', 'reserve-cloud-cleanup-operation'):
        command = commands.add_parser(action, help='核对账号、保全、确切云范围与独立授权后接续原云任务')
        command.add_argument('task_id')
    transfer = commands.add_parser('notify-transfer', help='派发已切换且已授权的单份正式转存任务')
    transfer.add_argument('task_id')
    download = commands.add_parser('download-status', help='只读核对单项下载门禁、回执及本地文件')
    download.add_argument('--task-id')
    for action, help_text in (('prepare-download', '准备已单独授权的专用下载任务'),
                              ('notify-download', '通知专用 DSH 领取既有下载任务'),
                              ('check-download-dispatch', '核对已持专用派发锁的下载任务')):
        command = commands.add_parser(action, help=help_text)
        command.add_argument('task_id')
    commands.add_parser('serve-download-fixture', help='只在本机 8782 提供固定下载验证样本')
    reserve_download = commands.add_parser('reserve-download-file', help='专用 DSH 在实际点击前持久登记单个已授权的文件')
    reserve_download.add_argument('task_id')
    reserve_download.add_argument('file')
    reserve_folder = commands.add_parser('reserve-download-folder', help='仅为原母文件夹登记一次官方客户端下载尝试')
    reserve_folder.add_argument('task_id')
    continue_handoff = commands.add_parser('continue-download-folder-handoff', help='领取已核实原生未确认的原母项接续')
    continue_handoff.add_argument('task_id')
    continue_handoff.add_argument('--after-reboot', action='store_true',
                                  help='原生确认窗因已核实的 Windows 重启消失时，只重开同一确认窗')
    folder_space = commands.add_parser('download-folder-space', help='只读取原下载尝试所用收件卷的实际可用空间')
    folder_space.add_argument('task_id')
    commands.add_parser('probe-official-download-client', help='只核对本机打开的官方百度网盘客户端')
    focus_download = commands.add_parser('focus-official-download-client', help='在当前桌面切换到经过签名核对的下载客户端')
    focus_kind = focus_download.add_mutually_exclusive_group()
    focus_kind.add_argument('--owned-window', type=int, help='当前验签客户端实际拥有的下载对话框')
    focus_kind.add_argument('--settings-window', type=int, help='已确认出自同一签名客户端的实际设置窗口')
    commands.add_parser('probe-official-browser-handoff', help='只核对官方网页转客户端的本机注册处理器')
    observe_folder = commands.add_parser('observe-download-folder', help='读取原尝试对应的本机官方客户端传输行')
    observe_folder.add_argument('task_id')
    for element in ('pane', 'row', 'state', 'path'):
        observe_folder.add_argument('--' + element)
    observation_mode = observe_folder.add_mutually_exclusive_group()
    observation_mode.add_argument('--visible-row', action='store_true')
    observation_mode.add_argument('--completed-row', action='store_true')
    observe_folder.add_argument('--background-only', action='store_true',
                                help='仅使用后台控件，未读到时保留原任务且不录入进度')
    observe_folder.add_argument('--progress')
    observe_folder.add_argument('--file')
    receive_folder = commands.add_parser('receive-download-folder', help='接收已由同一正式传输明确完成的本机实物')
    receive_folder.add_argument('task_id')
    receive_folder.add_argument('observation_id')
    receive_folder.add_argument('--closed-file', action='append', default=[])
    finalize_download = commands.add_parser('finalize-download-file', help='核对没有覆盖的专用下载并接收入库')
    finalize_download.add_argument('task_id')
    finalize_download.add_argument('file')
    finalize_download.add_argument('sha256')
    commands.add_parser('intake-binding', help='只读取得当前收件目录及版本，供新任务保存')
    cutover = commands.add_parser('cutover', help='核对或切换现有正式派发归属')
    cutover.add_argument('step', choices=('inspect', 'suspend', 'enable', 'rollback', 'restore-legacy'))
    cutover.add_argument('--revision', type=int)
    cutover.add_argument('--task-id')
    cutover.add_argument('--readback-task-id')
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            record = read_json(CHECKPOINT) if CHECKPOINT.exists() else {"production_execution": "disabled", "readback": None}
        elif args.action == "preflight":
            record = preflight(args.task_id)
        elif args.action == 'rebind-desktop':
            record = rebind_desktop(args.session_id)
        elif args.action == 'prepare-readback':
            record = new_readback_task(args.kind, args.transfer_request_id, windows_download_client=args.windows_download_client)
        elif args.action == 'prepare-saved-download-readback':
            record = prepare_saved_download_readback(args.transfer_task_id, args.rank, args.operation_id,
                                                     refresh_from=args.refresh_from)
        elif args.action == 'ensure-saved-download-readback':
            record = ensure_saved_download_readback(args.transfer_task_id)
        elif args.action == 'notify-readback':
            record = notify_readback(args.task_id)
        elif args.action in ('notify-cloud-cleanup', 'check-cloud-cleanup-dispatch', 'reserve-cloud-cleanup-operation'):
            install_v4_import_path()
            from cloud_cleanup_dispatch import check_dispatch, reserve_operation
            record = (reserve_operation if args.action == 'reserve-cloud-cleanup-operation' else check_dispatch)(PROJECT, args.task_id)
            if args.action == 'notify-cloud-cleanup':
                record = notify_bound_task('dsh_send_dedicated_cloud_cleanup', {'taskId': args.task_id})
        elif args.action == 'notify-transfer':
            record = notify_transfer(args.task_id)
        elif args.action == 'download-status':
            record = download_status(args.task_id)
        elif args.action == 'prepare-download':
            record = prepare_download(args.task_id)
        elif args.action == 'notify-download':
            record = notify_bound_task('dsh_send_dedicated_download', {'taskId': args.task_id})
        elif args.action == 'check-download-dispatch':
            record = check_download_dispatch(args.task_id)
        elif args.action == 'serve-download-fixture':
            serve_download_fixture()
            return 0
        elif args.action == 'reserve-download-file':
            record = reserve_download_file(args.task_id, args.file)
        elif args.action == 'reserve-download-folder':
            record = reserve_download_folder(args.task_id)
        elif args.action == 'continue-download-folder-handoff':
            from dsh_download_handoff_continuation import admit_download_handoff_once, admit_rebooted_handoff_once
            admission = admit_rebooted_handoff_once if args.after_reboot else admit_download_handoff_once
            record = admission(args.task_id)
        elif args.action == 'download-folder-space':
            record = download_folder_space(args.task_id)
        elif args.action == 'probe-official-download-client':
            from dsh_baidu_client_download import windows_client
            record = windows_client()
        elif args.action == 'focus-official-download-client':
            from dsh_baidu_web_handoff import focus_official_download_client
            record = focus_official_download_client(owned_window=args.owned_window, settings_window=args.settings_window)
        elif args.action == 'probe-official-browser-handoff':
            from dsh_baidu_web_handoff import registered_baidu_browser_handoff
            record = registered_baidu_browser_handoff()
        elif args.action == 'observe-download-folder':
            record = observe_download_folder(args.task_id, args.pane, args.row, args.state, args.path, args.progress,
                                             args.file, visible_row=args.visible_row, completed_row=args.completed_row,
                                             background_only=args.background_only)
        elif args.action == 'receive-download-folder':
            record = receive_download_folder(args.task_id, args.observation_id, args.closed_file)
        elif args.action == 'finalize-download-file':
            record = finalize_download_file(args.task_id, args.file, args.sha256)
        elif args.action == 'intake-binding':
            install_v4_import_path()
            record = intake_binding()
        elif args.action == 'cutover':
            if args.step == 'inspect':
                record = cutover_inspect(args.task_id)
            else:
                if args.revision is None or args.revision < 0:
                    raise ValueError('请提供刚读回的执行归属版本')
                record = change_route(args.step, args.revision, args.task_id, args.readback_task_id)
        elif args.action == "desktop":
            return start_desktop()
        else:
            with launcher_lock():
                if args.action == "prepare":
                    record = copy_distribution(args.distribution)
                    stage_plugin()
                    prepare()
                elif args.action == "market":
                    record = configure_market(args.state == "enable")
                elif args.action == "serve":
                    if not 1024 <= args.port <= 65535:
                        raise ValueError("请指定 1024 至 65535 之间的端口")
                    with running_host(args.port, open_browser=args.open) as (_, process, _):
                        print(f"专用 DSH 已监听本机 {args.port} 端口。", flush=True)
                        return process.wait()
                else:
                    record = verify()
        print(json.dumps(record, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException, subprocess.SubprocessError) as error:
        if args.action == "desktop" and sys.stderr is None:
            from ctypes import windll

            windll.user32.MessageBoxW(None, str(error), "Worldanalysis DSH", 0x10)
        else:
            print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
