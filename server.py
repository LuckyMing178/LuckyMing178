# -*- coding: utf-8 -*-
"""OpenCode 网页版后端 + 双击启动入口。

双击打包后的 OpenCodeWebChat.exe 后：
1. 在 127.0.0.1:28686 启动本地网页服务（仅本机访问）；
2. 自动弹出浏览器打开网页版聊天；
3. 网页里发的问题经本服务转发到本地 OpenCode 服务对应会话，由 AI 回答后网页轮询展示。

并发策略（可多个网页/标签页同时使用）：
- 不同会话之间互不影响、可以并行；
- 同一个会话同一时刻只允许一条问题在执行，其余问题按发送顺序排队，
  等上一条 AI 完整回答后自动依次发送，避免多标签页同时提问互相打断；
- 每个发送请求带客户端生成的唯一 id，重复点击/重复提交会被去重，不会发出两遍。

直接用 Python 跑也可以：python server.py [--no-browser] [--port=28686] [--pass=口令]
（给 --pass 后所有请求都要 HTTP Basic 登录，用于经隧道对外网开放。）
"""
import base64
import datetime
import gzip
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = 28686
# 公网模式：非空时所有请求都要求 HTTP Basic 鉴权（用户名随意，密码为本值）。
# 只经命令行 --pass=xxx 或环境变量 OWC_PASS 注入，默认空 = 本机模式，行为与旧版完全一致。
PUBLIC_PASS = os.environ.get("OWC_PASS") or None
_AUTH_FAILS = {}   # ip -> (连续失败次数, 首次失败时间)
_AUTH_LOCK = threading.Lock()
BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
INDEX_PATH = os.path.join(BASE_DIR, "web", "index.html")
FAVICON_PATH = os.path.join(BASE_DIR, "web", "app.ico")
LOG_PATH = os.path.join(os.environ.get("TEMP", "."), "opencode-web-chat.log")

# 公网模式注入：去掉 7.4MB 的中文 webfont，改用系统字体（外网拉字体比接口还慢）
_PUBLIC_FONT_STYLE = (
    b'<style id="oc-public-font">:root{--font-sans:"Inter",-apple-system,'
    b'BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",'
    b'"Noto Sans",Helvetica,Arial,sans-serif}</style>'
)


def _index_bytes():
    """读取前端页面；公网模式下注入字体覆盖，避免外网拉大字体。"""
    with open(INDEX_PATH, "rb") as f:
        body = f.read()
    if PUBLIC_PASS:
        body = body.replace(b"</head>", _PUBLIC_FONT_STYLE + b"</head>", 1)
    return body


def _gzip_if_wanted(data, accept):
    if len(data) >= 1024 and "gzip" in (accept or "").lower():
        return gzip.compress(data, 6), True
    return data, False


def _default_dir():
    """默认新建会话目录：本机有 D:\\Projects 就沿用（保持现有习惯），
    否则用 %USERPROFILE%\\Projects 并自动创建（换电脑没有 D 盘时也能开箱即用）。"""
    if os.path.isdir(r"D:\Projects"):
        return r"D:\Projects"
    d = os.path.join(os.path.expanduser("~"), "Projects")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


DEFAULT_DIR = _default_dir()

_server = None
_oc_url = None
_oc_password = None
_oc_lock = threading.Lock()

# ---- 每会话发送队列（防多网页并发冲突）----
_q_lock = threading.Lock()
_queues = {}   # session_id -> deque[(text, client_id)]
_busy = {}     # session_id -> 正在执行的用户消息 id（address占位表示有worker在跑）
_paused_sessions = set()  # 已暂停的会话：worker 不出队发送，直到 resume
_seen = {}     # client_id -> 首次提交时间戳（去重窗口 120 秒）


def log(*args):
    msg = " ".join(str(a) for a in args)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%H:%M:%S] ") + msg + "\n")
    except Exception:
        pass
    try:
        print(msg, flush=True)
    except Exception:
        pass


def _bundled_opencode():
    """便携包自带 opencode.exe 时返回其路径（与本 exe 同目录优先），没有则 None。

    换到没装 OpenCode 的新电脑时，把 opencode.exe 放在本程序同目录即可，
    本程序会自动用它拉起后台服务，无需另装 Node 或 OpenCode CLI。
    """
    dirs = []
    if getattr(sys, "frozen", False):
        dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    try:
        dirs.append(os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        dirs.append(meipass)
    for d in dirs:
        for rel in ("opencode.exe", os.path.join("bin", "opencode.exe")):
            p = os.path.join(d, rel)
            if os.path.isfile(p):
                return p
    return None


def _find_opencode_cmd():
    """找 opencode：自带 opencode.exe > PATH > 常见安装位置（桌面双击启动时 PATH 可能不全）。"""
    bundled = _bundled_opencode()
    if bundled:
        return bundled
    found = shutil.which("opencode.cmd") or shutil.which("opencode")
    if found:
        return found
    candidates = []
    appdata = os.environ.get("APPDATA", "")
    local = os.environ.get("LOCALAPPDATA", "")
    home = os.path.expanduser("~")
    if appdata:
        candidates.append(os.path.join(appdata, "npm", "opencode.cmd"))
    if local:
        candidates.append(os.path.join(local, "Programs", "opencode", "opencode.cmd"))
    candidates.append(os.path.join(home, "AppData", "Roaming", "npm", "opencode.cmd"))
    candidates.append(os.path.join(
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        "nodejs", "node_modules", "@opencode", "cli", "bin", "opencode.exe"))
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return "opencode.cmd"


def _run_opencode(*args, timeout=60):
    """运行一次 opencode 子命令，返回 stdout（strip 后）。自带 .exe 直接跑，.cmd 经 cmd /c。"""
    exe = _find_opencode_cmd()
    if os.path.isfile(exe):
        argv = [exe, *args]
    else:
        cmd_exe = shutil.which("cmd") or os.path.join(
            os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "cmd.exe")
        argv = [cmd_exe, "/c", exe, *args]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    return (r.stdout or "").strip()


def _service_url():
    """探测本地 OpenCode 后台服务地址，没在跑返回空字符串。"""
    try:
        out = _run_opencode("service", "status", timeout=25)
    except Exception:
        return ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("http://") or line.startswith("https://"):
            return line.rstrip("/")
    return ""


def discover_opencode():
    """找到本地 OpenCode 服务地址与密码（service status + service.json）。

    服务没在跑时尝试自动拉起（`service start`）再重新探测——新电脑首次
    运行、或只拷了便携包过来时也能直接用，不用用户手动先开 OpenCode。

    公网实例可以用 OWC_OC_URL / OWC_OC_PASSWORD 指定一个独立的 OpenCode
    服务（独立数据目录），从而和本机 28686 的会话库完全隔离。
    """
    global _oc_url, _oc_password
    env_url = os.environ.get("OWC_OC_URL", "").strip()
    env_pw = os.environ.get("OWC_OC_PASSWORD", "")
    if env_url and env_pw:
        with _oc_lock:
            _oc_url = env_url.rstrip("/")
            _oc_password = env_pw
        return _oc_url, env_pw
    url = _service_url()
    if not url:
        log("OpenCode 服务未运行，尝试自动启动后台服务…")
        try:
            _run_opencode("service", "start", timeout=90)
        except Exception as e:
            log("自动启动 OpenCode 服务失败:", repr(e))
        for _ in range(6):
            time.sleep(2)
            url = _service_url()
            if url:
                break
    if not url:
        raise RuntimeError(
            "未找到 OpenCode 服务地址：请确认已安装 OpenCode 并让其后台服务运行，"
            "或把自带 opencode.exe 放在本程序同一文件夹后重试")
    cfg = os.path.expanduser(r"~\.config\opencode\service.json")
    if not os.path.isfile(cfg):
        # 服务刚被我们拉起时密码文件可能稍晚落盘，等一等再读
        for _ in range(5):
            time.sleep(2)
            if os.path.isfile(cfg):
                break
    with open(cfg, encoding="utf-8") as f:
        pw = json.load(f)["password"]
    with _oc_lock:
        _oc_url = url.rstrip("/")
        _oc_password = pw
    return _oc_url, pw


def oc(method, path, body=None, timeout=30, retry=True):
    """调用本地 OpenCode 服务 API，返回 (status, parsed_json)。"""
    global _oc_url, _oc_password
    if _oc_url is None or _oc_password is None:
        discover_opencode()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(_oc_url + path, data=data, method=method)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"opencode:{_oc_password}".encode()).decode())
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace") if e.fp else ""
        if e.code == 401 and retry:
            discover_opencode()
            return oc(method, path, body, timeout, retry=False)
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {"message": raw[:300]}
        return e.code, parsed
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        if retry:
            discover_opencode()
            return oc(method, path, body, timeout, retry=False)
        raise


def unwrap(d):
    if isinstance(d, dict) and "data" in d:
        return d["data"]
    return d


def simplify_session(s):
    return {
        "id": s.get("id"),
        "title": s.get("title") or "未命名会话",
        "projectID": s.get("projectID"),
        "directory": (s.get("location") or {}).get("directory", ""),
        "updated": (s.get("time") or {}).get("updated", 0),
        "created": (s.get("time") or {}).get("created", 0),
        "tokens": s.get("tokens") or {},
        "cost": s.get("cost") or 0,
        "agent": s.get("agent") or "",
        "model": ({"id": (s.get("model") or {}).get("id", ""), "providerID": (s.get("model") or {}).get("providerID", ""),
                   "variant": (s.get("model") or {}).get("variant", "")}
                  if isinstance(s.get("model"), dict) else {"id": "", "providerID": "", "variant": ""}),
    }


_active_cache = {"at": 0.0, "ids": set()}


def _active_ids(max_age=1.2):
    """当前正在执行的会话 id 集合（1.2 秒缓存，供多个网页标签同时轮询）。"""
    now = time.time()
    if now - _active_cache["at"] < max_age:
        return set(_active_cache["ids"])
    ids = set()
    try:
        _, act = oc("GET", "/api/session/active", timeout=10)
        act_data = unwrap(act)
        if isinstance(act_data, dict):
            ids = set(act_data.keys())
        elif isinstance(act_data, list):
            ids = {(a if isinstance(a, str) else (a.get("id") or a.get("sessionID"))) for a in act_data}
    except Exception:
        pass
    _active_cache["at"] = now
    _active_cache["ids"] = ids
    return set(ids)


_forms_cache = {}


def _pending_forms(sid, max_age=2.5):
    """会话待回答的 AI 提问表单（上游 form 接口），2.5 秒缓存供轮询共用。"""
    now = time.time()
    ent = _forms_cache.get(sid)
    if ent and not max_age is None and now - ent[0] < (max_age or 0):
        return ent[1]
    forms = []
    try:
        st, resp = oc("GET", f"/api/session/{sid}/form", timeout=8)
        if st < 400:
            data = unwrap(resp) or []
            forms = [f for f in data if isinstance(f, dict)] if isinstance(data, list) else []
    except Exception:
        forms = ent[1] if ent else []
    _forms_cache[sid] = (now, forms)
    return forms


_history_cache = {}


def _history_msgs_cached(sid, max_age=8.0, max_pages=12):
    """会话完整消息历史（归一化后），供上下文被压缩时补回旧消息显示；8 秒缓存。"""
    now = time.time()
    ent = _history_cache.get(sid)
    if ent and now - ent[0] < max_age:
        return ent[1]
    items_desc = []
    seen = set()
    url = f"/api/session/{sid}/message?order=desc&limit=200"
    for _page in range(max_pages):
        try:
            st, resp = oc("GET", url, timeout=20)
        except Exception:
            break
        if st >= 400:
            break
        if isinstance(resp, dict):
            items = resp.get("data") or resp.get("messages") or []
            nxt = ((resp.get("cursor") or {}).get("next") or "")
        elif isinstance(resp, list):
            items = resp
            nxt = ""
        else:
            break
        if not items:
            break
        for m in items:
            if isinstance(m, dict) and m.get("id") and m["id"] not in seen:
                seen.add(m["id"])
                items_desc.append(m)
        if not nxt:
            break
        url = f"/api/session/{sid}/message?limit=200&cursor={urllib.parse.quote(nxt)}"
    items_desc.reverse()
    msgs = normalize_context(items_desc)
    _history_cache[sid] = (now, msgs)
    return msgs


_workdir_cache = {}


def _session_workdir(s):
    """会话的详细工作子文件夹：记录目录本身很宽（如 D:\\Projects）时，
    从该会话工具调用里实际操作过的绝对路径中，统计最常用的第一级子文件夹。"""
    sid = s.get("id") or ""
    loc = s.get("location") or {}
    dir0 = (loc.get("directory") or "").strip()
    if not sid or not dir0:
        return dir0
    updated = ((s.get("time") or {}).get("updated") or 0)
    ent = _workdir_cache.get(sid)
    if ent and ent[0] == updated and time.time() - ent[1] < 300:
        return ent[2]
    result = dir0
    parts = [p for p in re.split(r"[\\/]+", dir0) if p and not p.endswith(":")]
    broad = len(parts) <= 1 or (len(parts) == 2 and parts[0].lower() == "users")
    if broad:
        try:
            _, ctx = oc("GET", f"/api/session/{sid}/context", timeout=15)
            items = unwrap(ctx) or []
            if isinstance(items, dict):
                items = items.get("items") or []
            counts, last_idx = {}, {}
            seq = 0
            prefix = dir0.rstrip("\\/") + "\\"
            for it in (items or []):
                if not isinstance(it, dict):
                    continue
                for part in (it.get("content") or []):
                    if not isinstance(part, dict) or part.get("type") != "tool":
                        continue
                    stt = part.get("state") if isinstance(part.get("state"), dict) else {}
                    stack = [stt.get("input") or {}]
                    while stack:
                        v = stack.pop()
                        if isinstance(v, str):
                            for mm in re.findall(r"[A-Za-z]:\\[^\s\"'<>|]+", v):
                                seq += 1
                                p = mm.rstrip(".,;:)\"]").rstrip("\\")
                                base_name = p.rsplit("\\", 1)[-1]
                                folder = "\\".join(p.split("\\")[:-1]) if re.search(r"\.[A-Za-z0-9]{1,8}$", base_name) else p
                                if not folder.lower().startswith(prefix.lower()):
                                    continue
                                low = folder.lower()
                                if "\\appdata\\" in low or "\\temp\\" in low or "node_modules" in low:
                                    continue
                                first = folder[len(prefix):].split("\\")[0]
                                if not first or first.lower() in ("appdata", "temp", ".config", ".local"):
                                    continue
                                cand = prefix + first
                                counts[cand] = counts.get(cand, 0) + 1
                                last_idx[cand] = seq
                        elif isinstance(v, dict):
                            stack.extend(v.values())
                        elif isinstance(v, list):
                            stack.extend(v)
            if counts:
                result = max(counts, key=lambda c: (counts[c], last_idx.get(c, 0)))
        except Exception:
            pass
    _workdir_cache[sid] = (updated, time.time(), result)
    return result


def _open_folder_front(directory):
    """用资源管理器打开指定文件夹（精确到该路径本身），并把新开的窗口带到最前面。"""
    directory = os.path.normpath(directory)
    before = None
    user32 = kernel32 = None
    try:
        import ctypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        def cabinets():
            found = []
            CB = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def cb(hwnd, _):
                cls = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls, 256)
                if cls.value == "CabinetWClass":
                    t = ctypes.create_unicode_buffer(512)
                    user32.GetWindowTextW(hwnd, t, 512)
                    found.append((hwnd, t.value, bool(user32.IsWindowVisible(hwnd))))
                return True

            user32.EnumWindows(CB(cb), 0)
            return found

        before = {h for h, _, _v in cabinets()}
    except Exception:
        before = None
    subprocess.Popen(["explorer.exe", directory], close_fds=True)
    if before is None:
        return
    base = os.path.basename(directory.rstrip("\\/")) or directory
    target = None
    deadline = time.time() + 3.0
    while time.time() < deadline:
        cabs = cabinets()
        new = [h for h, _t, vis in cabs if h not in before and vis]
        if new:
            target = new[0]
            break
        for h, t, vis in cabs:
            if vis and (t == base or t.startswith(base + " - ")):
                target = h
                break
        if target:
            break
        time.sleep(0.08)
    if not target:
        return
    try:
        user32.restype = ctypes.c_void_p
        fg_deadline = time.time() + 2.5
        while time.time() < fg_deadline:
            if user32.GetForegroundWindow() == target:
                break
            user32.ShowWindow(target, 9)  # SW_RESTORE
            user32.BringWindowToTop(target)
            user32.keybd_event(0x12, 0, 0, 0)  # synthetic Alt, releases foreground lock
            user32.keybd_event(0x12, 0, 2, 0)
            user32.SetForegroundWindow(target)
            if user32.GetForegroundWindow() != target:
                cur_tid = kernel32.GetCurrentThreadId()
                fg = user32.GetForegroundWindow()
                fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                tg_tid = user32.GetWindowThreadProcessId(target, None)
                attached = []
                try:
                    if fg_tid and fg_tid != tg_tid and user32.AttachThreadInput(cur_tid, fg_tid, True):
                        attached.append(fg_tid)
                    if tg_tid and tg_tid != fg_tid and user32.AttachThreadInput(cur_tid, tg_tid, True):
                        attached.append(tg_tid)
                    user32.SetForegroundWindow(target)
                    user32.BringWindowToTop(target)
                finally:
                    for tid in reversed(attached):
                        user32.AttachThreadInput(cur_tid, tid, False)
            time.sleep(0.12)
    except Exception:
        pass


def _sys_memory():
    """Windows 物理内存占用（用于网页侧进度条）。"""
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return {"total": int(st.ullTotalPhys), "available": int(st.ullAvailPhys), "load": int(st.dwMemoryLoad)}
    except Exception:
        pass
    return {}


_rank_cache = {"at": 0.0, "data": None, "refreshing": False}
_rank_lock = threading.Lock()
_exh_cache = {"at": 0.0, "data": None, "refreshing": False}
_exh_lock = threading.Lock()
_RANK_TTL = 120
_EXH_TTL = 180
_model_test = {"running": False, "startedAt": 0, "doneAt": 0, "total": 0, "current": "", "results": [], "error": ""}
_model_test_lock = threading.Lock()
_test_exhausted = {}


def _local_tz_name():
    """本地时区 IANA 名（供上游按本地日期分组 activity）；识别不了退回 UTC。"""
    try:
        k = datetime.datetime.now().astimezone().tzinfo.key
        if k:
            return k
    except Exception:
        pass
    names = (getattr(time, "tzname", None) or [""])[0] or ""
    known = {
        "China Standard Time": "Asia/Shanghai", "中国标准时间": "Asia/Shanghai",
        "Tokyo Standard Time": "Asia/Tokyo", "日本标准时间": "Asia/Tokyo",
        "Korea Standard Time": "Asia/Seoul", "韩国标准时间": "Asia/Seoul",
        "UTC": "UTC", "协调世界时": "UTC",
        "Eastern Standard Time": "America/New_York", "Pacific Standard Time": "America/Los_Angeles",
        "GMT Standard Time": "Europe/London", "W. Europe Standard Time": "Europe/Berlin",
    }.get(names)
    if known:
        return known
    # 兜底：按当前 UTC 偏移选代表性 IANA 时区（同偏移无夏令时地区分组结果一致）
    try:
        off = datetime.datetime.now().astimezone().utcoffset()
        hours = int(off.total_seconds() // 3600) if off else 0
        return {8: "Asia/Shanghai", 9: "Asia/Tokyo", 10: "Australia/Sydney", 5: "Asia/Karachi",
                1: "Europe/Berlin", 0: "UTC", -5: "America/New_York", -8: "America/Los_Angeles"}.get(hours, "UTC")
    except Exception:
        return "UTC"


def _stats_range(frm, to, tz=None):
    q = f"/api/experimental/session/stats?from={int(frm)}&to={int(to)}&tools=none"
    if tz:
        q += "&timezone=" + urllib.parse.quote(tz)
    _, st = oc("GET", q, timeout=20)
    return unwrap(st) or {}


def _models_of(d):
    """从一次 stats 响应里按模型合并（各档位求和）拆分用量。"""
    out = {}
    for mm in d.get("models") or []:
        if not isinstance(mm, dict):
            continue
        model = mm.get("model") or {}
        mid = model.get("id") or ""
        prov = model.get("providerID") or ""
        if not mid:
            continue
        tok = mm.get("tokens") or {}
        cache = tok.get("cache") or {}
        rec = out.setdefault(f"{prov}/{mid}", {
            "id": mid, "providerID": prov, "input": 0, "output": 0, "reasoning": 0,
            "cacheRead": 0, "cacheWrite": 0, "steps": 0, "cost": 0,
        })
        rec["input"] += int(tok.get("input") or 0)
        rec["output"] += int(tok.get("output") or 0)
        rec["reasoning"] += int(tok.get("reasoning") or 0)
        rec["cacheRead"] += int(cache.get("read") or 0)
        rec["cacheWrite"] += int(cache.get("write") or 0)
        rec["steps"] += int(mm.get("steps") or 0)
        rec["cost"] += mm.get("cost") or 0
    for rec in out.values():
        rec["tokens"] = rec["input"] + rec["output"] + rec["reasoning"]
    return list(out.values())


def _period_tokens(frm, to):
    d = _stats_range(frm, to)
    tok = d.get("tokens") or {}
    cache = tok.get("cache") or {}
    inp = int(tok.get("input") or 0)
    out = int(tok.get("output") or 0)
    rea = int(tok.get("reasoning") or 0)
    return {
        "input": inp, "output": out, "reasoning": rea,
        "cacheRead": int(cache.get("read") or 0), "cacheWrite": int(cache.get("write") or 0),
        "tokens": inp + out + rea, "steps": int(d.get("steps") or 0),
        "cost": d.get("cost") or 0, "sessions": d.get("sessions") or 0, "prompts": d.get("prompts") or 0,
        "byModel": _models_of(d),
    }


def _compute_rankings():
    """年月日消耗排行：按本地日历区间逐日查上游统计（与总计同源求和一致）。"""
    tz = _local_tz_name()
    full = _stats_range(0, 9999999999999, tz)
    dates = sorted({str(a.get("date")) for a in (full.get("activity") or []) if isinstance(a, dict) and a.get("date")})

    def day_bounds(ds):
        y, mo, dd = [int(x) for x in ds.split("-")[:3]]
        start = datetime.datetime(y, mo, dd)
        return int(start.timestamp() * 1000), int((start + datetime.timedelta(days=1)).timestamp() * 1000)

    daily = []
    daily_by_model = {}
    for ds in dates[-366:]:  # 每日逐查设上限：只查最近 366 个活跃日，月/年排行另行按月/年区间查全量
        f_, t_ = day_bounds(ds)
        rec = _period_tokens(f_, t_)
        by_model = rec.pop("byModel", [])
        daily.append({"period": ds, **rec})
        for mb in by_model:
            key = f"{mb['providerID']}/{mb['id']}"
            entry = daily_by_model.setdefault(key, {"id": mb["id"], "providerID": mb["providerID"], "days": []})
            entry["days"].append({
                "period": ds, "input": mb["input"], "output": mb["output"], "reasoning": mb["reasoning"],
                "cacheRead": mb["cacheRead"], "cacheWrite": mb["cacheWrite"], "steps": mb["steps"],
                "cost": mb["cost"], "tokens": mb["tokens"],
            })
    monthly = []
    for mo in sorted({d[:7] for d in dates}):
        y, m = int(mo[:4]), int(mo[5:7])
        start = datetime.datetime(y, m, 1)
        end = datetime.datetime(y + (m == 12), 1 if m == 12 else m + 1, 1)
        rec = _period_tokens(int(start.timestamp() * 1000), int(end.timestamp() * 1000))
        rec.pop("byModel", None)
        monthly.append({"period": mo, **rec})
    yearly = []
    for yr in sorted({d[:4] for d in dates}):
        y = int(yr)
        start = datetime.datetime(y, 1, 1)
        end = datetime.datetime(y + 1, 1, 1)
        rec = _period_tokens(int(start.timestamp() * 1000), int(end.timestamp() * 1000))
        rec.pop("byModel", None)
        yearly.append({"period": yr, **rec})
    rank = lambda lst: sorted(lst, key=lambda r: (-r["tokens"], r["period"]))
    models_list = sorted(_models_of(full), key=lambda r: -r["tokens"])
    return {
        "daily": daily, "dailyRank": rank(daily), "monthlyRank": rank(monthly), "yearlyRank": rank(yearly),
        "dailyByModel": daily_by_model, "modelsList": models_list,
        "streak": int(full.get("streak") or 0), "activeDays": int(full.get("activeDays") or len(dates)),
        "timezone": tz, "computedAt": int(time.time() * 1000), "days": len(dates), "dailyCapped": len(dates) > 366,
    }


_EMPTY_RANKINGS = {"daily": [], "dailyRank": [], "monthlyRank": [], "yearlyRank": [], "dailyByModel": {}, "modelsList": [], "streak": 0, "activeDays": 0, "timezone": "", "computedAt": 0, "days": 0, "dailyCapped": False}


def _refresh_rankings_bg():
    try:
        data = _compute_rankings()
        with _rank_lock:
            _rank_cache["data"] = data
            _rank_cache["at"] = time.time()
    except Exception as e:
        log("消耗排行计算失败：", repr(e))
    finally:
        with _rank_lock:
            _rank_cache["refreshing"] = False


def _rankings():
    now = time.time()
    with _rank_lock:
        data = _rank_cache["data"]
        if data is not None and now - _rank_cache["at"] < _RANK_TTL:
            return data
        if data is not None:
            if not _rank_cache["refreshing"]:
                _rank_cache["refreshing"] = True
                threading.Thread(target=_refresh_rankings_bg, daemon=True).start()
            return data
    try:
        data = _compute_rankings()
    except Exception as e:
        log("消耗排行计算失败：", repr(e))
        return dict(_EMPTY_RANKINGS)
    with _rank_lock:
        _rank_cache["data"] = data
        _rank_cache["at"] = time.time()
    return data


def _compute_exhausted():
    """扫描各会话上下文里 provider.free-limit 错误，得到当前免费余额耗尽的模型。"""
    _, sess = oc("GET", "/api/session", timeout=20)
    found = {}
    for s in unwrap(sess) or []:
        sid = s.get("id") if isinstance(s, dict) else None
        if not sid:
            continue
        try:
            _, ctx = oc("GET", f"/api/session/{sid}/context", timeout=20)
        except Exception:
            continue
        for m in unwrap(ctx) or []:
            if not isinstance(m, dict) or m.get("type") != "assistant":
                continue
            err = m.get("error") if isinstance(m.get("error"), dict) else None
            if not err:
                continue
            etype = str(err.get("type") or "")
            msg = str(err.get("message") or "")
            if etype != "provider.free-limit" and "free usage limit" not in msg.lower():
                continue
            model = m.get("model") or {}
            mid = model.get("id") or ""
            prov = model.get("providerID") or ""
            if not mid:
                continue
            created = int((m.get("time") or {}).get("created") or 0)
            try:
                retry = int(err.get("retryAfterMs") or 0)
            except Exception:
                retry = 0
            key = f"{prov}/{mid}"
            cur = found.get(key)
            if cur is None:
                found[key] = {"id": mid, "providerID": prov, "lastAt": created, "retryAfterMs": retry,
                              "until": (created + retry if created and retry else 0), "message": msg[:200], "count": 1}
            else:
                cur["count"] += 1
                if created >= cur["lastAt"]:
                    cur["lastAt"] = created
                    cur["retryAfterMs"] = retry
                    cur["until"] = created + retry if created and retry else 0
                    cur["message"] = msg[:200]
    now_ms = int(time.time() * 1000)
    out = []
    for rec in found.values():
        until = rec["until"] or (rec["lastAt"] + 24 * 3600 * 1000 if rec["lastAt"] else 0)
        if until and now_ms < until:
            item = dict(rec)
            item["until"] = until
            item["exhausted"] = True
            out.append(item)
    out.sort(key=lambda r: (r["providerID"], r["id"]))
    return out


def _refresh_exhausted_bg():
    try:
        data = _compute_exhausted()
        with _exh_lock:
            _exh_cache["data"] = data
            _exh_cache["at"] = time.time()
    except Exception as e:
        log("余额耗尽扫描失败：", repr(e))
    finally:
        with _exh_lock:
            _exh_cache["refreshing"] = False


def _merged_exhausted(scan):
    """合并主动测试结果：测可用的模型从扫描名单中摘除，测耗尽的按其恢复时间加入。"""
    now_ms = int(time.time() * 1000)
    tests = dict(_test_exhausted)
    out = []
    for m in scan or []:
        key = f"{m.get('providerID')}/{m.get('id')}"
        tv = tests.pop(key, None)
        if tv is not None:
            if tv.get("status") == "ok":
                continue
            if tv.get("status") == "exhausted":
                out.append(tv)
            continue
        out.append(m)
    for tv in tests.values():
        if tv.get("status") == "exhausted" and (not tv.get("until") or tv["until"] > now_ms):
            out.append(tv)
    return out


def _exhausted_models():
    """当前余额耗尽的免费模型列表（缓存 180 秒，后台刷新不阻塞页面轮询）。"""
    now = time.time()
    with _exh_lock:
        data = _exh_cache["data"]
        if data is not None and now - _exh_cache["at"] < _EXH_TTL:
            return _merged_exhausted(data)
        if not _exh_cache["refreshing"]:
            _exh_cache["refreshing"] = True
            threading.Thread(target=_refresh_exhausted_bg, daemon=True).start()
        return _merged_exhausted(data or [])


def _exhausted_map():
    return {f"{m.get('providerID')}/{m.get('id')}": m for m in _exhausted_models()}


_OUTPUT_KINDS = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".webp": "image",
    ".bmp": "image", ".svg": "image",
    ".mp4": "video", ".mov": "video", ".mkv": "video", ".webm": "video", ".avi": "video", ".m4v": "video",
    ".md": "doc", ".markdown": "doc", ".txt": "doc", ".pdf": "doc", ".json": "doc", ".html": "doc",
    ".htm": "doc", ".csv": "doc", ".doc": "doc", ".docx": "doc", ".xls": "doc", ".xlsx": "doc",
    ".ppt": "doc", ".pptx": "doc", ".zip": "other", ".rar": "other", ".7z": "other",
}
_OUTPUT_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "build", "dist", ".cache"}
_outputs_cache = {"at": 0.0, "data": [], "roots": []}
_outputs_lock = threading.Lock()


def _output_roots():
    roots = {os.path.realpath(DEFAULT_DIR)}
    try:
        _, sess = oc("GET", "/api/session", timeout=15)
        for s in unwrap(sess) or []:
            if isinstance(s, dict):
                d = ((s.get("location") or {}).get("directory") or "").strip()
                if d:
                    roots.add(os.path.realpath(d))
    except Exception:
        pass
    return sorted(roots)


def _scan_outputs(roots=None):
    if roots is None:
        roots = _output_roots()
    found = []
    scanned = 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            rel = os.path.relpath(dirpath, root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirnames[:] = [d for d in dirnames if d not in _OUTPUT_SKIP_DIRS and not d.startswith(".")]
            if depth >= 2:
                dirnames[:] = []
            scanned += len(filenames) + len(dirnames)
            if scanned > 30000:
                break
            for fn in filenames:
                ext = os.path.splitext(fn)[1].lower()
                kind = _OUTPUT_KINDS.get(ext)
                if not kind:
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                found.append({
                    "name": fn, "path": full, "ext": ext, "kind": kind,
                    "size": int(st.st_size), "mtime": int(st.st_mtime * 1000),
                })
        if scanned > 30000:
            break
    found.sort(key=lambda x: -x["mtime"])
    return found[:80], roots


def _outputs_cached(max_age=10):
    now = time.time()
    with _outputs_lock:
        if _outputs_cache["data"] and now - _outputs_cache["at"] < max_age:
            return _outputs_cache["data"], _outputs_cache["roots"]
    data, roots = _scan_outputs()
    with _outputs_lock:
        _outputs_cache["at"] = time.time()
        _outputs_cache["data"] = data
        _outputs_cache["roots"] = roots
    return data, roots


_outputs_dir_cache = {}
_model_steps_cache = {}


def _outputs_for_dir(d):
    key = os.path.realpath(d)
    now = time.time()
    hit = _outputs_dir_cache.get(key)
    if hit and now - hit[0] < 10:
        return hit[1]
    data, _roots = _scan_outputs([key])
    _outputs_dir_cache[key] = (now, data)
    return data


def _test_one_model(tsid, mm):
    """在临时测试会话里切到该模型最低档位，发一条极简消息判断免费额度是否可用。"""
    mid = mm["id"]
    prov = mm["providerID"]
    variants = mm.get("variants") or []
    variant = variants[0] if variants else ""
    base = {"id": mid, "providerID": prov, "name": mm.get("name") or mid, "variant": variant}
    try:
        payload_model = {"id": mid, "providerID": prov}
        if variant:
            payload_model["variant"] = variant
        st, _r = oc("POST", f"/api/session/{tsid}/model", {"model": payload_model}, timeout=20)
        if st >= 400:
            return {**base, "status": "error", "message": f"切换模型失败（HTTP {st}）", "tokens": 0, "until": 0, "lastAt": 0}
        st, resp = oc("POST", f"/api/session/{tsid}/prompt", {"text": "只回复OK两个字"}, timeout=60)
        if st >= 400:
            return {**base, "status": "error", "message": f"发送失败（HTTP {st}）", "tokens": 0, "until": 0, "lastAt": 0}
        user_msg_id = (unwrap(resp) or {}).get("id", "")
        started_ms = int(time.time() * 1000)
        finished = _wait_finished(tsid, user_msg_id, timeout_s=60)
        _, ctx = oc("GET", f"/api/session/{tsid}/context", timeout=20)
        items = unwrap(ctx) or []
        last = None
        seen = False
        for m in items:
            if m.get("id") == user_msg_id:
                seen = True
                continue
            if seen and m.get("type") == "assistant":
                last = m
        if last is None:
            for m in reversed(items):
                if isinstance(m, dict) and m.get("type") == "assistant":
                    last = m
                    break
        err = last.get("error") if last and isinstance(last.get("error"), dict) else {}
        created = int((last.get("time") or {}).get("created") or started_ms) if last else started_ms
        etype = str(err.get("type") or "")
        emsg = str(err.get("message") or "")
        if err and (etype == "provider.free-limit" or "free usage limit" in emsg.lower()):
            try:
                retry = int(err.get("retryAfterMs") or 0)
            except Exception:
                retry = 0
            return {**base, "status": "exhausted", "message": emsg[:160] or "免费额度已用完",
                    "until": created + retry if retry else 0, "lastAt": created, "tokens": 0}
        if err or (last and last.get("finish") == "error"):
            return {**base, "status": "error", "message": (emsg or "模型返回错误")[:160], "tokens": 0, "until": 0, "lastAt": created}
        if last and isinstance(last.get("tokens"), dict) and last["tokens"]:
            tok = last["tokens"]
            total = int(tok.get("input") or 0) + int(tok.get("output") or 0) + int(tok.get("reasoning") or 0)
            return {**base, "status": "ok", "message": "", "tokens": total, "until": 0, "lastAt": created}
        if finished and last:
            return {**base, "status": "ok", "message": "", "tokens": 0, "until": 0, "lastAt": created}
        return {**base, "status": "error", "message": "无回复（超时）", "tokens": 0, "until": 0, "lastAt": created}
    except Exception as e:
        return {**base, "status": "error", "message": repr(e)[:160], "tokens": 0, "until": 0, "lastAt": 0}


def _model_test_run():
    with _model_test_lock:
        if _model_test["running"]:
            return
        _model_test["running"] = True
        _model_test["startedAt"] = int(time.time() * 1000)
        _model_test["doneAt"] = 0
        _model_test["results"] = []
        _model_test["current"] = ""
        _model_test["total"] = 0
        _model_test["error"] = ""
    tsid = ""
    try:
        models = []
        last_st = 0
        for attempt in range(2):
            last_st, models_resp = oc("GET", "/api/model", timeout=20)
            raw = unwrap(models_resp)
            if not isinstance(raw, list):
                raw = []
            models = []
            for it in raw:
                if not isinstance(it, dict) or it.get("type") not in (None, "chat"):
                    continue
                mid = it.get("modelID") or it.get("id") or ""
                if not mid:
                    continue
                models.append({
                    "id": mid, "providerID": it.get("providerID") or "",
                    "name": it.get("name") or mid,
                    "variants": [v.get("id") for v in (it.get("variants") or []) if isinstance(v, dict)],
                })
            if models:
                break
            time.sleep(2)
        if not models:
            with _model_test_lock:
                _model_test["error"] = f"模型列表获取失败（HTTP {last_st}）"
            return
        with _model_test_lock:
            _model_test["total"] = len(models)
        st, created = oc("POST", "/api/session",
                         {"title": "[模型测试] 请勿在网页中操作此会话", "location": {"directory": DEFAULT_DIR}}, timeout=30)
        if st < 400:
            tsid = (unwrap(created) or {}).get("id", "")
        if not tsid:
            with _model_test_lock:
                _model_test["error"] = "测试会话创建失败"
            return
        for mm in models:
            with _model_test_lock:
                _model_test["current"] = mm["name"]
            res = _test_one_model(tsid, mm)
            _test_exhausted[f"{res['providerID']}/{res['id']}"] = res
            with _model_test_lock:
                _model_test["results"].append(res)
    except Exception as e:
        log("模型测试失败：", repr(e))
        with _model_test_lock:
            _model_test["error"] = repr(e)[:200]
    finally:
        if tsid:
            try:
                oc("DELETE", f"/api/session/{tsid}", timeout=20)
            except Exception:
                pass
        with _model_test_lock:
            _model_test["running"] = False
            _model_test["doneAt"] = int(time.time() * 1000)
            _model_test["current"] = ""


def _warm_caches():
    try:
        _exhausted_models()
    except Exception:
        pass
    try:
        _rankings()
    except Exception:
        pass


def _clean_text(s):
    """去掉个别免费模型漏出的原始推理标记（如 </think> 前缀）。"""
    s = re.sub(r"<think>.*?</think>", "", str(s or ""), flags=re.S)
    if "</think>" in s:
        tail = s.rsplit("</think>", 1)[-1]
        if tail.strip():
            s = tail
    return s


def _truncate(s, limit):
    s = str(s or "")
    if len(s) > limit:
        return s[:limit] + f"\n…（内容过长，已截断，原长 {len(s)} 字）"
    return s


def tool_detail(part):
    state = part.get("state") or {}
    inp = state.get("input")
    inp_text = ""
    if inp is not None:
        try:
            inp_text = json.dumps(inp, ensure_ascii=False, indent=1)
        except Exception:
            inp_text = str(inp)
    out_texts = []
    for c in state.get("content") or []:
        if isinstance(c, dict) and c.get("text"):
            out_texts.append(c["text"])
    if state.get("output"):
        out_texts.append(str(state["output"]))
    if state.get("error"):
        out_texts.append("错误：" + str(state["error"]))
    return {
        "kind": "tool",
        "id": part.get("id", ""),
        "name": part.get("name", "工具"),
        "status": state.get("status", ""),
        "input": _truncate(inp_text, 600),
        "output": _truncate("\n".join(out_texts), 1500),
        "truncated": bool((state.get("metadata") or {}).get("truncated")),
    }


def normalize_context(items):
    """把 OpenCode 的 context 条目整理成网页好渲染的时间线（含工具调用细节同步）。"""
    out = []
    for m in items or []:
        t = m.get("type")
        if t == "synthetic" and str(m.get("text") or "").lstrip().startswith("<background-result"):
            # 子 Agent 完成后的交接通知：当作用户侧特殊消息展示（前端渲染成交接卡）
            out.append({
                "id": m.get("id"), "role": "user", "text": m.get("text") or "", "images": [],
                "time": (m.get("time") or {}).get("created", 0),
            })
        elif t == "user":
            text = m.get("text") or ""
            images = []
            for f in (m.get("files") or []):
                if isinstance(f, dict):
                    u = f.get("uri") or f.get("url") or ""
                    if u.startswith("data:") or u.startswith("http"):
                        images.append(u)
                    elif f.get("data") and f.get("mime"):
                        # OpenCode 上下文里图片存为 {data: 纯base64, mime: image/png}
                        images.append(f"data:{f['mime']};base64,{f['data']}")
            for part in (m.get("content") or []):
                if isinstance(part, dict) and part.get("type") in ("file", "image"):
                    u = part.get("url") or (part.get("imageUrl") or {}).get("url") or ""
                    if not u and isinstance(part.get("source"), dict):
                        u = part["source"].get("url") or ""
                    if u.startswith("data:") or u.startswith("http"):
                        images.append(u)
            if text.strip() or images:
                out.append({
                    "id": m.get("id"), "role": "user", "text": text, "images": images,
                    "time": (m.get("time") or {}).get("created", 0),
                })
        elif t == "assistant":
            events, texts = [], []
            for part in m.get("content") or []:
                pt = part.get("type")
                if pt == "text" and (part.get("text") or "").strip():
                    cleaned = _clean_text(part["text"])
                    if not cleaned.strip():
                        continue
                    texts.append(cleaned)
                    events.append({"kind": "text", "text": cleaned})
                elif pt == "tool":
                    events.append(tool_detail(part))
                elif pt == "reasoning" and (part.get("text") or "").strip():
                    events.append({"kind": "reasoning", "text": _truncate(part["text"], 800)})
            if events:
                out.append({
                    "id": m.get("id"), "role": "assistant",
                    "text": "\n".join(texts), "events": events,
                    "agent": m.get("agent") or "",
                    "model": m.get("model") or {},
                    "time": (m.get("time") or {}).get("created", 0),
                    "timeCompleted": (m.get("time") or {}).get("completed", 0),
                    "tokens": m.get("tokens") or {},
                    "cost": m.get("cost") or 0,
                    "finished": "finish" in m,
                })
    return out


def compute_task_state(items, active):
    """由原始 context 条目计算顶部状态：idle/thinking/tool/done/error。"""
    items = items or []
    if not items:
        return "idle"
    last_user_idx = -1
    for i, m in enumerate(items):
        if m.get("type") == "user":
            last_user_idx = i
    after = items[last_user_idx + 1:] if last_user_idx >= 0 else []
    if active:
        last_asst = None
        for m in after:
            if m.get("type") == "assistant":
                last_asst = m
        if last_asst is None:
            return "thinking"
        if last_asst.get("error") or last_asst.get("finish") == "error":
            return "error"
        for part in (last_asst.get("content") or []):
            if part.get("type") == "tool":
                st = ((part.get("state") or {}).get("status") or "")
                if st in ("running", "pending", ""):
                    return "tool"
        parts = last_asst.get("content") or []
        if parts and parts[-1].get("type") == "tool":
            return "tool"
        return "thinking"
    # 不在活跃列表：看最近的 idle 结果或最后一条 assistant 是否完成
    for rev_i, m in enumerate(reversed(items)):
        if m.get("type") == "idle":
            if last_user_idx >= 0 and (len(items) - 1 - rev_i) >= last_user_idx:
                outcome = m.get("outcome") or ""
                if outcome in ("failed", "interrupted", "error"):
                    return "error"
                if outcome == "succeeded":
                    return "done"
            break
        if m.get("type") == "assistant":
            if m.get("error") or m.get("finish") == "error":
                return "error"
            # 活跃列表偶发滞后时：还没收尾的 assistant 按"思考中"算，避免误报空闲
            return "done" if "finish" in m else "thinking"
        if m.get("type") == "user":
            return "idle"
    return "idle"


# ---------- 每会话发送队列 ----------

def _wait_finished(sid, user_msg_id, timeout_s=600):
    """等本轮 AI 回答完成：该用户消息之后出现带 finish 的 assistant 条目即完成。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(2)
        try:
            _, ctx = oc("GET", f"/api/session/{sid}/context", timeout=15)
        except Exception:
            continue
        items = unwrap(ctx) or []
        seen_user = False
        for m in items:
            if m.get("id") == user_msg_id:
                seen_user = True
                continue
            if seen_user and m.get("type") == "assistant" and "finish" in m:
                return True
        if not seen_user and items:
            # 拿不到消息 id 时的兜底：上下文最后一条是已完成的 assistant
            last = items[-1]
            if last.get("type") == "assistant" and "finish" in last:
                return True
    log("等待会话回答超时，继续处理队列：", sid)
    return False


def _queue_worker(sid):
    while True:
        paused_wait = False
        with _q_lock:
            q = _queues.get(sid)
            if not q:
                _busy.pop(sid, None)
                _queues.pop(sid, None)
                return
            if sid in _paused_sessions:
                paused_wait = True
            else:
                text, client_id, files = q.popleft()
        if paused_wait:
            time.sleep(0.5)
            continue
        user_msg_id = ""
        try:
            payload = {"text": text}
            if files:
                payload["files"] = files
            status, resp = oc("POST", f"/api/session/{sid}/prompt", payload, timeout=60)
            if status >= 400:
                log("队列发送失败：", sid, status, str(resp)[:200])
                continue
            user_msg_id = (unwrap(resp) or {}).get("id", "")
        except Exception as e:
            log("队列发送异常：", sid, repr(e))
            continue
        with _q_lock:
            _busy[sid] = user_msg_id
        _wait_finished(sid, user_msg_id)


def enqueue_prompt(sid, text, client_id="", files=None):
    now = time.time()
    with _q_lock:
        # 清理过期去重记录
        for k in [k for k, v in _seen.items() if now - v > 120]:
            _seen.pop(k, None)
        if client_id and client_id in _seen:
            return {"ok": True, "duplicated": True, "queued": 0}
        if client_id:
            _seen[client_id] = now
        q = _queues.setdefault(sid, deque())
        q.append((text, client_id, files or []))
        position = len(q)  # 前方等待条数（含正在执行时排在后面的）
        busy = sid in _busy
        start = not busy and position == 1 and len(q) == 1
        if start:
            _busy[sid] = ""  # 先占位，防止并发再起一个 worker
    if start:
        threading.Thread(target=_queue_worker, args=(sid,), daemon=True).start()
    ahead = (position - 1) + (1 if busy else 0)
    return {"ok": True, "queued": ahead}


def queue_status(sid):
    with _q_lock:
        return {"queued": len(_queues.get(sid, [])), "busy": sid in _busy, "paused": sid in _paused_sessions}


# ---------- 多 Agent 协作（Manager 调度：每角色一个子会话，顺序执行、交接上下文）----------

_runs = {}
_runs_lock = threading.Lock()
_SPEAKER_RE = re.compile(r"^\s*【发言·([^】]{1,30})】")


def _ma_log(run, text):
    run["log"].append({"time": int(time.time() * 1000), "text": text})
    if len(run["log"]) > 200:
        run["log"] = run["log"][-200:]
    run["updatedAt"] = int(time.time() * 1000)


def _ma_public(run, with_transcript=False):
    pub = {
        "id": run["id"], "sessionID": run["sessionID"], "task": run["task"],
        "state": run["state"], "createdAt": run["createdAt"], "updatedAt": run["updatedAt"],
        "stages": run["stages"], "log": run["log"], "result": run.get("result", ""),
        "groupSessionID": run.get("groupSessionID") or "",
        "rounds": run.get("rounds") or 1,
    }
    if with_transcript:
        try:
            pub["transcript"] = _ma_transcript(run)
        except Exception:
            pub["transcript"] = []
    return pub


def _ma_interrupt(sid):
    try:
        oc("POST", f"/api/session/{sid}/interrupt", {}, timeout=15)
    except Exception as e:
        log("multi-agent interrupt 失败：", sid, repr(e))


def _ma_context(sid):
    try:
        _, ctx = oc("GET", f"/api/session/{sid}/context", timeout=15)
        return unwrap(ctx) or []
    except Exception:
        return []


def _ma_msg_text(m):
    """从 context 条目里提取纯文本正文（用户/助手通用）。"""
    parts = []
    for p in (m.get("content") or []):
        if isinstance(p, dict) and p.get("type") == "text":
            t = _clean_text(p.get("text") or "")
            if t.strip():
                parts.append(t)
    if not parts and m.get("text"):
        t = _clean_text(m.get("text") or "")
        if t.strip():
            parts.append(t)
    return "\n".join(parts)


def _ma_transcript(run):
    """共享群聊会话 → 带发言人归属的聊天实录，最多每 1.5 秒抓取一次。"""
    group = run.get("groupSessionID") or ""
    if not group:
        return []
    now = time.time()
    cache = run.get("_trCache")
    if cache and now - cache.get("at", 0) < 1.5:
        return cache.get("items") or []
    items = []
    speaker = "助手"
    for m in _ma_context(group):
        t = m.get("type")
        when_ms = (m.get("time") or {}).get("created", 0)
        if t == "user":
            text = _ma_msg_text(m) or str(m.get("text") or "")
            hit = _SPEAKER_RE.match(text or "")
            if hit:
                speaker = hit.group(1)
                items.append({"kind": "cue", "speaker": speaker, "time": when_ms,
                              "text": f"轮到「{speaker}」发言"})
            else:
                speaker = "助手"
                if text.strip():
                    items.append({"kind": "user", "speaker": "你", "time": when_ms,
                                  "text": _truncate(text, 1200)})
        elif t == "assistant":
            text = _ma_msg_text(m)
            if not text.strip():
                err = m.get("error") if isinstance(m.get("error"), dict) else {}
                if err or m.get("finish") == "error":
                    msg = str(err.get("message") or "模型返回错误")[:300]
                    items.append({
                        "kind": "say", "speaker": speaker, "time": when_ms,
                        "text": f"（本轮发言失败：{msg}）",
                        "agent": m.get("agent") or "",
                        "model": m.get("model") or {},
                    })
                continue
            items.append({
                "kind": "say", "speaker": speaker, "time": when_ms,
                "text": _truncate(text, 2400),
                "agent": m.get("agent") or "",
                "model": m.get("model") or {},
            })
    items = items[-120:]
    run["_trCache"] = {"at": now, "items": items}
    return items


def _ma_last_output(child_sid):
    # 取最后一个带正文的 assistant 消息（恢复执行时最后一跳可能只有工具调用）
    best = []
    for m in _ma_context(child_sid):
        if m.get("type") == "assistant":
            cur = [_clean_text(p.get("text", "")) for p in (m.get("content") or []) if p.get("type") == "text"]
            cur = [c for c in cur if c.strip()]
            if cur:
                best = cur
    return _truncate("\n".join(best), 3000)


def _ma_turn_result(child_sid, since_ms):
    """一轮发言的结果：done / error / ""（尚未结束）。finish=error 不能误判为完成。"""
    for m in _ma_context(child_sid):
        if m.get("type") == "assistant" and "finish" in m and (m.get("time") or {}).get("created", 0) >= since_ms:
            if m.get("error") or m.get("finish") == "error":
                return "error"
            return "done"
    return ""


def _ma_last_error(child_sid, since_ms):
    for m in reversed(_ma_context(child_sid)):
        if m.get("type") == "assistant" and (m.get("time") or {}).get("created", 0) >= since_ms:
            err = m.get("error") if isinstance(m.get("error"), dict) else {}
            if err or m.get("finish") == "error":
                return str(err.get("message") or "模型返回错误")[:300]
    return ""


def _ma_switch_agent(sid, agent):
    try:
        oc("POST", f"/api/session/{sid}/agent", {"agent": agent}, timeout=15)
    except Exception as e:
        log("multi-agent 切换成员智能体失败：", agent, repr(e))


def _ma_set_model(sid, model):
    if not isinstance(model, dict) or not model.get("id") or not model.get("providerID"):
        return False
    payload = {"id": model.get("id"), "providerID": model.get("providerID")}
    if model.get("variant"):
        payload["variant"] = model.get("variant")
    try:
        status, _ = oc("POST", f"/api/session/{sid}/model", {"model": payload}, timeout=15)
        return status < 400
    except Exception as e:
        log("multi-agent 设置群聊模型失败：", repr(e))
        return False


def _ma_parent_model(session_id):
    try:
        _, sess = oc("GET", "/api/session", timeout=15)
        for s in unwrap(sess) or []:
            if s.get("id") == session_id and isinstance(s.get("model"), dict):
                return s.get("model") or {}
    except Exception as e:
        log("multi-agent 读取父会话模型失败：", repr(e))
    return {}


def _ma_prompt(run, stage, rnd, attempt):
    rounds = run.get("rounds") or 1
    team = "、".join(str(s.get("role") or "") for s in run["stages"])
    p = (
        f"【发言·{stage['role']}】群聊第 {rnd}/{rounds} 轮，轮到「{stage['role']}」发言。\n"
        f"总任务：{run['task']}\n"
        f"群聊成员：{team}\n"
        f"你的职责：{stage.get('instruction') or '围绕总任务完成你角色的工作并给出结论'}\n\n"
    )
    if rnd <= 1:
        p += "请先通读本群聊上方已有的全部发言，再接着开展你的工作：补充方案、直接实现、或指出问题，不要重复别人已说过的内容。\n"
    else:
        p += "这是后续讨论轮次：请基于前面所有轮次的发言做收敛、修正、验证或补漏，不要重复已有内容，必要时给出最终结论。\n"
    if attempt:
        p += "（上一轮发言被暂停中断，请从断点继续完成。）\n"
    p += "只输出你这一轮的发言正文（中文、简洁、可执行，关键代码或步骤可附上），不要复述他人原文。"
    return p


def _ma_speak(run, stage, rnd, idx):
    """让一位成员在共享群聊里完成一轮发言。返回 done/stopped/error。"""
    group = run["groupSessionID"]
    attempt = 0
    while True:
        if run.get("stopRequested"):
            return "stopped"
        stage["status"] = "running"
        stage["round"] = rnd
        stage["startedAt"] = int(time.time() * 1000)
        stage["output"] = ""
        _ma_switch_agent(group, stage["agent"])
        _ma_log(run, f"第 {rnd}/{run['rounds']} 轮 · {stage['role']} 发言中（{stage['agent']}）")
        enqueue_prompt(group, _ma_prompt(run, stage, rnd, attempt),
                       client_id=f"ma-{run['id']}-{rnd}-{idx}-{attempt}")
        started = time.time()
        outcome = ""
        while time.time() - started < 900:
            time.sleep(2)
            if run.get("stopRequested"):
                _ma_interrupt(group)
                outcome = "stopped"
                break
            if run.get("pauseRequested"):
                _ma_interrupt(group)
                outcome = "paused"
                break
            turn = _ma_turn_result(group, stage["startedAt"] - 5000)
            if turn:
                outcome = turn
                break
        if outcome == "done":
            stage["output"] = _ma_last_output(group)
            stage["status"] = "done"
            stage["endedAt"] = int(time.time() * 1000)
            _ma_log(run, f"{stage['role']} 发言完毕")
            return "done"
        if outcome == "stopped":
            stage["status"] = "stopped"
            return "stopped"
        if outcome == "paused":
            stage["status"] = "paused"
            run["state"] = "paused"
            _ma_log(run, f"协作已暂停（{stage['role']} 的发言被中断）")
            while run.get("pauseRequested") and not run.get("stopRequested"):
                time.sleep(1)
            if run.get("stopRequested"):
                stage["status"] = "stopped"
                return "stopped"
            run["state"] = "running"
            _ma_log(run, f"恢复协作：{stage['role']} 从断点继续发言")
            attempt += 1
            continue
        if outcome == "error":
            stage["status"] = "error"
            stage["output"] = _ma_last_error(group, stage["startedAt"] - 5000) or "（该成员发言失败）"
            run["state"] = "error"
            _ma_log(run, f"「{stage['role']}」发言失败，协作已停止：{stage['output'][:80]}")
            return "error"
        stage["status"] = "error"
        stage["output"] = "（该成员发言超时）"
        run["state"] = "error"
        _ma_log(run, f"「{stage['role']}」发言超时，协作异常结束")
        return "error"


def _ma_orchestrate(run_id):
    run = _runs[run_id]
    if not run.get("groupSessionID"):
        run["state"] = "error"
        _ma_log(run, "群聊会话创建失败，协作无法开始")
        return
    for rnd in range(1, (run.get("rounds") or 1) + 1):
        for idx, stage in enumerate(run["stages"]):
            result = _ma_speak(run, stage, rnd, idx)
            if result == "stopped":
                run["state"] = "stopped"
                _ma_log(run, "协作已终止")
                return
            if result == "error":
                return
    run["state"] = "done"
    last = next((s.get("output") for s in reversed(run["stages"]) if s.get("output")), "")
    run["result"] = last
    _ma_log(run, "群聊讨论全部完成")


def ma_create(session_id, task, roles, rounds=1, model=None):
    run_id = "run-" + uuid.uuid4().hex[:10]
    try:
        rounds = max(1, min(3, int(rounds or 1)))
    except Exception:
        rounds = 1
    stages = []
    for r in roles or []:
        role = str(r.get("role") or "Agent").strip()[:30]
        agent = str(r.get("agent") or "build").strip() or "build"
        instruction = str(r.get("instruction") or "").strip()
        stages.append({
            "role": role, "agent": agent, "instruction": instruction,
            "childSessionID": "", "status": "pending",
            "output": "", "startedAt": 0, "endedAt": 0, "round": 0,
        })
    # 全体成员共用同一个群聊会话：后续成员能直接看到前面所有发言，实现真正的群聊协作
    group_sid = ""
    try:
        st_, created = oc("POST", "/api/session",
                          {"parentID": session_id, "title": f"[群聊] {str(task)[:24]}"}, timeout=30)
        if st_ < 400:
            group_sid = (unwrap(created) or {}).get("id", "")
    except Exception as e:
        log("multi-agent 建群聊会话失败：", repr(e))
    chosen_model = {}
    if group_sid:
        chosen_model = model if isinstance(model, dict) and model.get("id") and model.get("providerID") else _ma_parent_model(session_id)
        if chosen_model:
            _ma_set_model(group_sid, chosen_model)
    run = {
        "id": run_id, "sessionID": session_id, "task": task, "state": "running",
        "stages": stages, "log": [], "createdAt": int(time.time() * 1000),
        "updatedAt": int(time.time() * 1000), "pauseRequested": False, "stopRequested": False,
        "result": "", "groupSessionID": group_sid, "rounds": rounds,
    }
    if group_sid:
        model_note = f"（模型 {chosen_model.get('id')}）" if chosen_model.get("id") else ""
        _ma_log(run, f"群聊已创建：{len(stages)} 位成员，共 {rounds} 轮轮流发言{model_note}")
    else:
        run["state"] = "error"
        _ma_log(run, "群聊会话创建失败，请检查 OpenCode 服务")
    with _runs_lock:
        _runs[run_id] = run
    if group_sid:
        threading.Thread(target=_ma_orchestrate, args=(run_id,), daemon=True).start()
    return _ma_public(run, with_transcript=bool(group_sid))


def ma_get(run_id):
    with _runs_lock:
        run = _runs.get(run_id)
    return run


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 才能复用连接：走隧道时每个请求少一次 TLS 握手，轮询延迟明显下降
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log("http:", fmt % args)

    def version_string(self):
        # 不暴露 Python/BaseHTTP 版本
        return "OpenCodeWebChat"

    def end_headers(self):
        # 公网可用时的基础安全响应头（对静态页、接口、文件流一并生效）
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def _require_auth(self):
        """公网模式校验 HTTP Basic：通过返回 True；否则回 401/429 并返回 False。"""
        if not PUBLIC_PASS:
            return True
        auth = self.headers.get("Authorization") or ""
        pw = ""
        if auth[:6].lower() == "basic ":
            try:
                raw = base64.b64decode(auth[6:].strip() + "===").decode("utf-8", "replace")
                pw = raw.split(":", 1)[1] if ":" in raw else ""
            except Exception:
                pw = ""
        if pw and hmac.compare_digest(pw, PUBLIC_PASS):
            with _AUTH_LOCK:
                _AUTH_FAILS.pop(self.client_address[0], None)
            return True
        # 失败计数：同一 IP 10 分钟内失败过多直接 429，避免在线暴力破解拖垮服务
        ip = self.client_address[0]
        now = time.time()
        with _AUTH_LOCK:
            cnt, first = _AUTH_FAILS.get(ip, (0, now))
            if now - first > 600:
                cnt, first = 0, now
            cnt += 1
            _AUTH_FAILS[ip] = (cnt, first)
        body = json.dumps({"error": "需要登录（HTTP Basic 用户名随意，密码为公网口令）"},
                          ensure_ascii=False).encode("utf-8")
        self.send_response(429 if cnt > 40 else 401)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if cnt <= 40:
            self.send_header("WWW-Authenticate", 'Basic realm="OpenCode WebChat", charset="UTF-8"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        time.sleep(0.35)
        return False

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        body, gz = _gzip_if_wanted(body, self.headers.get("Accept-Encoding"))
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_HEAD(self):
        if not self._require_auth():
            return
        # 健康检查类探测只需要响应头
        gz = False
        try:
            body, gz = _gzip_if_wanted(_index_bytes(), self.headers.get("Accept-Encoding"))
            size = len(body)
        except Exception:
            size = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(size))
        self.end_headers()

    def do_GET(self):
        if not self._require_auth():
            return
        path = self.path.split("?")[0]
        try:
            if path in ("/", "/index.html"):
                body, gz = _gzip_if_wanted(_index_bytes(), self.headers.get("Accept-Encoding"))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                if gz:
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/app.ico" and os.path.exists(FAVICON_PATH):
                with open(FAVICON_PATH, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/x-icon")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path.startswith("/fonts/"):
                name = os.path.basename(path)
                fpath = os.path.join(BASE_DIR, "web", "fonts", name)
                if name.endswith(".woff2") and os.path.exists(fpath):
                    with open(fpath, "rb") as f:
                        body = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "font/woff2")
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_json(404, {"error": "字体未找到"})
                return
            if path == "/api/health":
                self.send_json(200, {"ok": True})
                return
            if path == "/api/models":
                _, models = oc("GET", "/api/model")
                items = unwrap(models) or []
                exh = _exhausted_map()
                out = []
                for it in items:
                    if it.get("type") not in (None, "chat"):
                        continue
                    mid = it.get("modelID") or it.get("id") or ""
                    prov = it.get("providerID") or ""
                    costs = [c for c in (it.get("cost") or []) if isinstance(c, dict)]
                    is_free = bool(costs) and all((c.get("input") or 0) == 0 and (c.get("output") or 0) == 0 for c in costs)
                    em = exh.get(f"{prov}/{mid}")
                    out.append({
                        "id": mid,
                        "providerID": prov,
                        "name": it.get("name") or mid or "",
                        "variants": [v.get("id") for v in (it.get("variants") or []) if isinstance(v, dict)],
                        "vision": "image" in (((it.get("capabilities") or {}).get("input")) or []),
                        "free": is_free,
                        "exhausted": bool(em),
                        "exhaustedUntil": (em or {}).get("until") or 0,
                    })
                self.send_json(200, {"models": out})
                return
            if path == "/api/models/test":
                with _model_test_lock:
                    snap = {
                        "running": _model_test["running"], "startedAt": _model_test["startedAt"],
                        "doneAt": _model_test["doneAt"], "total": _model_test["total"],
                        "current": _model_test["current"], "error": _model_test["error"],
                        "done": len(_model_test["results"]), "results": list(_model_test["results"]),
                    }
                self.send_json(200, snap)
                return
            if path == "/api/agents":
                _, agents = oc("GET", "/api/agent")
                items = unwrap(agents) or []
                out = [{"id": a.get("id") or a.get("name") or "", "name": a.get("name") or a.get("id") or ""}
                       for a in items if isinstance(a, dict) and (a.get("id") or a.get("name"))]
                # 只展示可供选择的智能体（隐藏内部工具型智能体如标题/摘要生成）
                _hidden = {"compaction", "title", "summary"}
                out = [a for a in out if a["id"].lower() not in _hidden and a["name"].lower() not in _hidden]
                self.send_json(200, {"agents": out})
                return
            if path == "/api/multi-agent/runs":
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                sid_filter = (qs.get("sessionID") or [""])[0]
                with _runs_lock:
                    runs = [r for r in _runs.values() if not sid_filter or r["sessionID"] == sid_filter]
                runs.sort(key=lambda r: -r["createdAt"])
                latest_id = runs[0]["id"] if runs else ""
                self.send_json(200, {"runs": [_ma_public(r, with_transcript=(r["id"] == latest_id))
                                               for r in runs[:10]]})
                return
            if path.startswith("/api/multi-agent/runs/"):
                run_id = path[len("/api/multi-agent/runs/"):]
                run = ma_get(run_id)
                if not run:
                    self.send_json(404, {"error": "协作任务不存在"})
                    return
                self.send_json(200, _ma_public(run, with_transcript=True))
                return
            if path == "/api/state":
                _, sess = oc("GET", "/api/session")
                _, projs = oc("GET", "/api/project")
                _, stats = oc("GET", "/api/experimental/session/stats")
                active_ids = _active_ids()
                with _runs_lock:
                    for r in _runs.values():
                        if r.get("state") in ("running", "paused"):
                            active_ids.add(r["sessionID"])
                with _q_lock:
                    queued_map = {sid: len(q) for sid, q in _queues.items() if q}
                    paused_set = set(_paused_sessions)
                sessions = []
                raw_top = []
                for s in unwrap(sess):
                    if s.get("parentID"):
                        continue
                    raw_top.append(s)
                    ss = simplify_session(s)
                    ss["active"] = ss["id"] in active_ids
                    ss["queued"] = queued_map.get(ss["id"], 0)
                    ss["paused"] = ss["id"] in paused_set
                    sessions.append(ss)
                try:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=6) as _ex:
                        _wds = list(_ex.map(_session_workdir, raw_top))
                    for _ss, _wd in zip(sessions, _wds):
                        _ss["workdir"] = _wd
                except Exception:
                    for _ss in sessions:
                        _ss.setdefault("workdir", _ss.get("directory") or "")
                sessions.sort(key=lambda s: -s["updated"])
                projects = [
                    {"id": p.get("id"), "canonical": p.get("canonical", ""), "name": p.get("name", "")}
                    for p in (unwrap(projs) or [])
                ]
                st = unwrap(stats) or {}
                exhausted_list = _exhausted_models()
                exh_map = {f"{m.get('providerID')}/{m.get('id')}": m for m in exhausted_list}
                by_model = []
                for mm in (st.get("models") or []):
                    model = mm.get("model") or {}
                    tok = mm.get("tokens") or {}
                    em = exh_map.get(f"{model.get('providerID') or ''}/{model.get('id') or ''}")
                    by_model.append({
                        "id": model.get("id") or "", "providerID": model.get("providerID") or "",
                        "variant": model.get("variant") or "", "steps": mm.get("steps") or 0,
                        "input": tok.get("input") or 0, "output": tok.get("output") or 0,
                        "reasoning": tok.get("reasoning") or 0,
                        "cacheRead": (tok.get("cache") or {}).get("read") or 0,
                        "cacheWrite": (tok.get("cache") or {}).get("write") or 0,
                        "cost": mm.get("cost") or 0,
                        "exhausted": bool(em),
                        "exhaustedUntil": (em or {}).get("until") or 0,
                    })
                by_model.sort(key=lambda x: -(x["input"] + x["output"]))
                self.send_json(200, {
                    "sessions": sessions,
                    "projects": projects,
                    "publicMode": bool(PUBLIC_PASS),
                    "stats": {
                        "sessions": st.get("sessions"), "prompts": st.get("prompts"),
                        "steps": st.get("steps"), "tokens": st.get("tokens") or {},
                        "cost": st.get("cost") or 0, "byModel": by_model,
                        "activity": st.get("activity") or [],
                        "rankings": _rankings(),
                        "exhaustedModels": exhausted_list,
                    },
                })
                return
            if path == "/api/model-steps":
                qs1 = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                mspec = (qs1.get("model") or [""])[0]
                mdate = (qs1.get("date") or [""])[0]
                prov, sep, mid = mspec.partition("/")
                try:
                    d0 = datetime.datetime.strptime(mdate, "%Y-%m-%d")
                except Exception:
                    self.send_json(400, {"error": "date 格式应为 YYYY-MM-DD"})
                    return
                if not sep or not mid:
                    self.send_json(400, {"error": "model 格式应为 providerID/modelID"})
                    return
                day_start = int(d0.timestamp() * 1000)
                day_end = int((d0 + datetime.timedelta(days=1)).timestamp() * 1000)
                cache_key = (mspec, mdate)
                hit = _model_steps_cache.get(cache_key)
                if hit and time.time() - hit[0] < 60:
                    self.send_json(200, hit[1])
                    return
                _, sess_all = oc("GET", "/api/session", timeout=20)
                sess_list = unwrap(sess_all) or []
                titles = {s.get("id"): (s.get("title") or "") for s in sess_list if isinstance(s, dict)}
                steps_out = []
                seen_ids = set()
                truncated = False
                for s in sess_list:
                    if not isinstance(s, dict):
                        continue
                    ssid = s.get("id")
                    if not ssid:
                        continue
                    url = f"/api/session/{ssid}/message?type=assistant&order=desc&limit=200"
                    for _page in range(25):
                        try:
                            _st, resp = oc("GET", url, timeout=30)
                        except Exception:
                            break
                        if _st >= 400 or not isinstance(resp, dict):
                            break
                        items = resp.get("data") or []
                        if not items:
                            break
                        oldest = None
                        for m in items:
                            if not isinstance(m, dict):
                                continue
                            info = m.get("info") if isinstance(m.get("info"), dict) else m
                            created = int((info.get("time") or {}).get("created") or 0)
                            if oldest is None or created < oldest:
                                oldest = created
                            if created < day_start or created >= day_end:
                                continue
                            model = info.get("model") or {}
                            if model.get("id") != mid or (model.get("providerID") or "") != prov:
                                continue
                            tok = info.get("tokens")
                            if not isinstance(tok, dict) or not tok:
                                continue
                            mid_msg = info.get("id") or m.get("id") or ""
                            if mid_msg and mid_msg in seen_ids:
                                continue
                            if mid_msg:
                                seen_ids.add(mid_msg)
                            cache_t = tok.get("cache") or {}
                            preview = ""
                            for part in (info.get("content") or []):
                                if isinstance(part, dict) and part.get("type") == "text" and (part.get("text") or "").strip():
                                    preview = " ".join(part["text"].split())[:120]
                                    break
                            if not preview:
                                for part in (info.get("content") or []):
                                    if isinstance(part, dict) and part.get("type") == "tool":
                                        _st = part.get("state") if isinstance(part.get("state"), dict) else {}
                                        tname = part.get("name") or part.get("tool") or _st.get("title") or "工具调用"
                                        preview = "[工具] " + str(tname)
                                        break
                            inp = int(tok.get("input") or 0)
                            outp = int(tok.get("output") or 0)
                            rea = int(tok.get("reasoning") or 0)
                            steps_out.append({
                                "time": created, "sessionID": ssid,
                                "sessionTitle": titles.get(ssid, ""),
                                "agent": info.get("agent") or "",
                                "variant": model.get("variant") or "",
                                "input": inp, "output": outp, "reasoning": rea,
                                "cacheRead": int(cache_t.get("read") or 0),
                                "cacheWrite": int(cache_t.get("write") or 0),
                                "tokens": inp + outp + rea,
                                "cost": info.get("cost") or 0,
                                "preview": preview,
                            })
                        if oldest is not None and oldest < day_start:
                            break
                        nxt = ((resp.get("cursor") or {}).get("next") or "")
                        if not nxt:
                            break
                        url = f"/api/session/{ssid}/message?type=assistant&limit=200&cursor={urllib.parse.quote(nxt)}"
                    else:
                        truncated = True
                steps_out.sort(key=lambda x: x["time"])
                tot = {"input": 0, "output": 0, "reasoning": 0, "cacheRead": 0, "cacheWrite": 0, "tokens": 0}
                for x in steps_out:
                    for k in tot:
                        tot[k] += x[k]
                payload = {"model": mspec, "date": mdate, "count": len(steps_out),
                           "total": tot, "truncated": truncated, "steps": steps_out}
                _model_steps_cache[cache_key] = (time.time(), payload)
                self.send_json(200, payload)
                return
            if path == "/api/outputs":
                qs0 = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                dirp = (qs0.get("dir") or [""])[0].strip()
                if dirp:
                    target_dir = os.path.realpath(urllib.parse.unquote(dirp))
                    _all, roots = _outputs_cached()
                    base = os.path.realpath(DEFAULT_DIR)
                    allowed = (target_dir == base or target_dir.startswith(base + os.sep)
                               or any(target_dir == r or target_dir.startswith(r + os.sep) for r in roots))
                    if not allowed:
                        self.send_json(403, {"error": "目录不在允许的产出范围内"})
                        return
                    if not os.path.isdir(target_dir):
                        self.send_json(404, {"error": "目录不存在"})
                        return
                    self.send_json(200, {"outputs": _outputs_for_dir(target_dir), "dir": target_dir, "roots": roots})
                    return
                data, roots = _outputs_cached()
                self.send_json(200, {"outputs": data, "roots": roots})
                return
            if path == "/api/outputs/file":
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                raw_path = (qs.get("path") or [""])[0]
                target = os.path.realpath(urllib.parse.unquote(raw_path))
                ext = os.path.splitext(target)[1].lower()
                kind = _OUTPUT_KINDS.get(ext)
                _data, roots = _outputs_cached()
                allowed = any(target == r or target.startswith(r + os.sep) for r in roots)
                if not allowed or not kind:
                    self.send_json(403, {"error": "文件不在允许的产出目录内"})
                    return
                if not os.path.isfile(target):
                    self.send_json(404, {"error": "文件不存在"})
                    return
                mime_map = {
                    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                    ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
                    ".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
                    ".webm": "video/webm", ".avi": "video/x-msvideo", ".m4v": "video/mp4",
                    ".md": "text/markdown; charset=utf-8", ".markdown": "text/markdown; charset=utf-8",
                    ".txt": "text/plain; charset=utf-8", ".pdf": "application/pdf",
                    ".json": "application/json", ".html": "text/html; charset=utf-8",
                    ".htm": "text/html; charset=utf-8", ".csv": "text/csv; charset=utf-8",
                }
                size = os.path.getsize(target)
                start, end, status = 0, size - 1, 200
                rng = self.headers.get("Range") or ""
                if rng.startswith("bytes=") and size:
                    try:
                        spec = rng[6:].split(",")[0].strip()
                        a_s, _, b_s = spec.partition("-")
                        if a_s.strip() == "":
                            suffix = int(b_s) if b_s.strip().isdigit() else 0
                            start = max(0, size - suffix)
                        else:
                            start = int(a_s)
                            end = int(b_s) if b_s.strip().isdigit() else size - 1
                        end = min(end, size - 1)
                        if 0 <= start <= end:
                            status = 206
                        else:
                            start, end, status = 0, size - 1, 200
                    except Exception:
                        start, end, status = 0, size - 1, 200
                length = end - start + 1 if size else 0
                force_download = (qs.get("download") or [""])[0] in ("1", "true")
                inline = kind in ("image", "video") or ext in (".pdf", ".md", ".markdown", ".txt", ".json", ".html", ".htm")
                disp = "attachment" if (force_download or not inline) else "inline"
                fname_q = urllib.parse.quote(os.path.basename(target))
                self.send_response(status)
                self.send_header("Content-Type", mime_map.get(ext, "application/octet-stream"))
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Disposition", f"{disp}; filename*=UTF-8''{fname_q}")
                self.end_headers()
                try:
                    with open(target, "rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(256 * 1024, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    pass
                return
            if path == "/api/active":
                ids = _active_ids()
                with _runs_lock:
                    for r in _runs.values():
                        if r.get("state") in ("running", "paused"):
                            ids.add(r["sessionID"])
                with _q_lock:
                    queued = {sid: len(q) for sid, q in _queues.items() if q}
                    paused_list = sorted(_paused_sessions)
                awaiting = sorted(sid for sid in ids if _pending_forms(sid))
                self.send_json(200, {"active": sorted(ids), "queued": queued, "paused": paused_list, "awaiting": awaiting})
                return
            if path.startswith("/api/sessions/") and path.endswith("/usage"):
                sid = path[len("/api/sessions/"):-len("/usage")]
                status, usage = oc("GET", f"/api/experimental/session/{sid}/context/usage")
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(usage) or usage)[:300]})
                    return
                data = unwrap(usage) or {}
                prompt = data.get("prompt") or {}

                def _sum_tokens(parts):
                    return sum(int(p.get("tokens") or 0) for p in (parts or []) if isinstance(p, dict))

                buckets = [
                    {"id": b.get("id") or "", "tokens": int(b.get("tokens") or 0), "count": int(b.get("count") or 0)}
                    for b in (data.get("buckets") or []) if isinstance(b, dict)
                ]
                steps = []
                for sp in (data.get("steps") or [])[-40:]:
                    if not isinstance(sp, dict):
                        continue
                    steps.append({
                        "seq": sp.get("seq") or 0, "prompt": sp.get("prompt") or 0,
                        "input": sp.get("input") or 0, "output": sp.get("output") or 0,
                        "cacheRead": sp.get("cacheRead") or 0, "delta": sp.get("delta") or 0,
                        "label": str(sp.get("label") or "")[:80],
                    })
                self.send_json(200, {
                    "sessionID": sid,
                    "estimatedTotal": data.get("estimatedTotal") or 0,
                    "compacted": bool(data.get("compacted")),
                    "compactionCount": data.get("compactionCount") or 0,
                    "window": data.get("window") or {},
                    "cache": data.get("cache") or {},
                    "media": data.get("media") or {},
                    "prompt": {"system": _sum_tokens(prompt.get("system")), "tools": _sum_tokens(prompt.get("tools")),
                               "source": prompt.get("source") or ""},
                    "buckets": buckets,
                    "steps": steps,
                    "memory": _sys_memory(),
                })
                return
            if path.startswith("/api/sessions/") and path.endswith("/context"):
                sid = path[len("/api/sessions/"):-len("/context")]
                _, ctx = oc("GET", f"/api/session/{sid}/context")
                running = sid in _active_ids()
                raw_items = unwrap(ctx) or []
                msgs = normalize_context(raw_items)
                if not running and msgs:
                    last_user = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=-1)
                    last_asst = max((i for i, m in enumerate(msgs) if m["role"] == "assistant" and m["text"].strip()), default=-1)
                    running = last_user > last_asst
                qs = queue_status(sid)
                task_state = compute_task_state(raw_items, running)
                # 上下文被压缩（compaction）后旧消息不在 context 里，但完整历史还在：
                # 把 compaction 时刻之前的、context 里缺失的历史消息补回显示，避免聊天记录“消失”。
                comp_times = [int((it.get("time") or {}).get("created") or 0) for it in (raw_items or []) if isinstance(it, dict) and it.get("type") == "compaction"]
                if comp_times:
                    ctime = max(comp_times)
                    hist = _history_msgs_cached(sid)
                    if hist:
                        have = {m.get("id") for m in msgs if m.get("id")}
                        old = [h for h in hist if h.get("id") not in have and int(h.get("time") or 0) < ctime]
                        if old:
                            msgs = old + msgs
                forms = _pending_forms(sid)
                total = len(msgs)
                payload = {"messages": msgs, "running": running, "queued": qs["queued"], "paused": qs.get("paused", False), "taskState": task_state, "forms": forms, "total": total}
                # 公网加速：since=客户端最后一条消息 id → 只回这条及之后的变化（增量）
                #            tail=N 首次加载只回最后 N 条
                q0 = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                since = (q0.get("since") or [""])[0].strip()
                if since:
                    idx0 = next((i for i, m in enumerate(msgs) if m.get("id") == since), -1)
                    if idx0 >= 0:
                        payload["messages"] = msgs[idx0:]
                        payload["incremental"] = True
                else:
                    try:
                        n_tail = int((q0.get("tail") or ["0"])[0])
                    except ValueError:
                        n_tail = 0
                    if 0 < n_tail < total:
                        payload["messages"] = msgs[-n_tail:]
                        payload["older"] = total - n_tail
                self.send_json(200, payload)
                return
            self.send_json(404, {"error": "未找到该地址"})
        except Exception as e:
            log("GET 错误:", path, repr(e))
            self.send_json(500, {"error": f"服务错误：{e}"})

    def do_POST(self):
        if not self._require_auth():
            return
        path = self.path.split("?")[0]
        body = self.read_body()
        try:
            if path == "/api/exit":
                self.send_json(200, {"ok": True, "message": "服务正在关闭"})
                threading.Thread(target=shutdown_server, daemon=True).start()
                return
            if path == "/api/open-folder":
                directory = (body.get("path") or "").strip()
                if not directory or not os.path.isdir(directory):
                    self.send_json(400, {"error": "项目文件夹不存在"})
                    return
                _open_folder_front(directory)
                self.send_json(200, {"ok": True})
                return
            if path == "/api/multi-agent/run":
                session_id = body.get("sessionID") or ""
                task = (body.get("task") or "").strip()
                roles = body.get("roles") or []
                if not session_id or not task or not roles:
                    self.send_json(400, {"error": "缺少 sessionID / task / roles"})
                    return
                pub = ma_create(session_id, task, roles[:8], body.get("rounds") or 1, body.get("model") or {})
                self.send_json(200, pub)
                return
            if path.startswith("/api/multi-agent/runs/"):
                parts = path[len("/api/multi-agent/runs/"):].split("/")
                run_id = parts[0] if parts else ""
                action = parts[1] if len(parts) > 1 else ""
                run = ma_get(run_id)
                if not run:
                    self.send_json(404, {"error": "协作任务不存在"})
                    return
                if action == "pause":
                    run["pauseRequested"] = True
                    _ma_log(run, "已请求暂停（将中断当前成员发言）")
                    self.send_json(200, {"ok": True})
                    return
                if action == "resume":
                    run["pauseRequested"] = False
                    if run["state"] in ("paused",):
                        run["state"] = "running"
                    _ma_log(run, "已请求恢复协作")
                    self.send_json(200, {"ok": True})
                    return
                if action == "stop":
                    run["stopRequested"] = True
                    run["pauseRequested"] = False
                    group = run.get("groupSessionID")
                    if group:
                        _ma_interrupt(group)
                    self.send_json(200, {"ok": True})
                    return
                if action == "message":
                    text = (body.get("text") or "").strip()
                    if not text:
                        self.send_json(400, {"error": "消息不能为空"})
                        return
                    target_sid = run.get("groupSessionID") or run["sessionID"]
                    role = (body.get("role") or "").strip()
                    prefix = ""
                    if role:
                        for stg in run["stages"]:
                            if stg.get("role") == role:
                                prefix = f"【发言·{role}】（用户插话）"
                                if run.get("groupSessionID"):
                                    _ma_switch_agent(target_sid, stg.get("agent") or "build")
                                break
                    result = enqueue_prompt(target_sid, prefix + text, body.get("client_id") or uuid.uuid4().hex)
                    _ma_log(run, f"用户介入消息{'（@'+role+'）' if role else ''}已排队")
                    self.send_json(200, result)
                    return
                self.send_json(404, {"error": "未知操作"})
                return
            if path.startswith("/api/sessions/") and path.endswith("/rename"):
                sid = path[len("/api/sessions/"):-len("/rename")]
                title = (body.get("title") or "").strip()[:120]
                if not sid or not title:
                    self.send_json(400, {"error": "名称不能为空"})
                    return
                status, resp = oc("PATCH", f"/api/session/{sid}", {"title": title}, timeout=20)
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                self.send_json(200, {"ok": True, "id": sid, "title": title})
                return
            if path.startswith("/api/sessions/") and path.endswith("/delete"):
                sid = path[len("/api/sessions/"):-len("/delete")]
                if not sid:
                    self.send_json(400, {"error": "缺少会话 id"})
                    return
                status, resp = oc("DELETE", f"/api/session/{sid}", timeout=20)
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                with _q_lock:
                    _queues.pop(sid, None)
                    _paused_sessions.discard(sid)
                self.send_json(200, {"ok": True, "id": sid})
                return
            if path == "/api/models/test":
                with _model_test_lock:
                    already = _model_test["running"]
                if already:
                    self.send_json(200, {"started": False, "running": True})
                    return
                threading.Thread(target=_model_test_run, daemon=True).start()
                self.send_json(200, {"started": True, "running": True})
                return
            if path.startswith("/api/sessions/") and path.endswith("/pause"):
                sid = path[len("/api/sessions/"):-len("/pause")]
                if not sid:
                    self.send_json(400, {"error": "缺少会话 id"})
                    return
                with _q_lock:
                    _paused_sessions.add(sid)
                    qlen = len(_queues.get(sid, []))
                _ma_interrupt(sid)
                self.send_json(200, {"ok": True, "paused": True, "queued": qlen})
                return
            if path.startswith("/api/sessions/") and path.endswith("/resume"):
                sid = path[len("/api/sessions/"):-len("/resume")]
                if not sid:
                    self.send_json(400, {"error": "缺少会话 id"})
                    return
                with _q_lock:
                    _paused_sessions.discard(sid)
                    qlen = len(_queues.get(sid, []))
                    busy = sid in _busy
                    if qlen and not busy:
                        _busy[sid] = ""
                if qlen and not busy:
                    threading.Thread(target=_queue_worker, args=(sid,), daemon=True).start()
                self.send_json(200, {"ok": True, "paused": False, "queued": qlen})
                return
            if path.startswith("/api/sessions/") and path.endswith("/form-reply"):
                sid = path[len("/api/sessions/"):-len("/form-reply")]
                form_id = str(body.get("formID") or "").strip()
                answer = body.get("answer")
                if not sid or not form_id or not isinstance(answer, dict):
                    self.send_json(400, {"error": "缺少表单 id 或答案"})
                    return
                status, resp = oc("POST", f"/api/session/{sid}/form/{form_id}/reply", {"answer": answer}, timeout=20)
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                _forms_cache.pop(sid, None)
                self.send_json(200, {"ok": True})
                return
            if path.startswith("/api/sessions/") and path.endswith("/form-cancel"):
                sid = path[len("/api/sessions/"):-len("/form-cancel")]
                form_id = str(body.get("formID") or "").strip()
                if not sid or not form_id:
                    self.send_json(400, {"error": "缺少表单 id"})
                    return
                cancel_path = f"/api/session/{sid}/form/{form_id}"
                msg = str(body.get("message") or "").strip()
                if msg:
                    cancel_path += "?message=" + urllib.parse.quote(msg)
                status, resp = oc("DELETE", cancel_path, timeout=20)
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                _forms_cache.pop(sid, None)
                self.send_json(200, {"ok": True})
                return
            if path == "/api/projects/delete":
                pid = (body.get("projectID") or "").strip()
                if not pid:
                    self.send_json(400, {"error": "缺少 projectID"})
                    return
                _, sess = oc("GET", "/api/session", timeout=20)
                targets = [s.get("id") for s in (unwrap(sess) or [])
                           if isinstance(s, dict) and s.get("projectID") == pid and not s.get("parentID") and s.get("id")]
                deleted, failed = [], []
                for sid in targets:
                    try:
                        st_, _resp = oc("DELETE", f"/api/session/{sid}", timeout=20)
                    except Exception:
                        st_ = 500
                    with _q_lock:
                        _queues.pop(sid, None)
                        _paused_sessions.discard(sid)
                    (deleted if st_ < 400 else failed).append(sid)
                self.send_json(200, {"ok": not failed, "deleted": deleted, "failed": failed, "count": len(deleted)})
                return
            if path == "/api/sessions":
                title = (body.get("title") or "").strip() or time.strftime("网页版会话 %m-%d %H:%M")
                directory = (body.get("directory") or "").strip() or DEFAULT_DIR
                status, created = oc("POST", "/api/session", {"title": title, "location": {"directory": directory}})
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(created) or created)[:300]})
                    return
                self.send_json(200, simplify_session(unwrap(created) or {}))
                return
            if path.startswith("/api/sessions/") and path.endswith("/prompt"):
                sid = path[len("/api/sessions/"):-len("/prompt")]
                text = (body.get("text") or "").strip()
                files = []
                for f in (body.get("files") or []):
                    if isinstance(f, dict):
                        uri = f.get("uri") or ""
                        if uri.startswith("data:") and len(uri) < 28_000_000:
                            files.append({"uri": uri})
                if not text and not files:
                    self.send_json(400, {"error": "问题不能为空"})
                    return
                result = enqueue_prompt(sid, text, body.get("client_id", ""), files)
                self.send_json(200, result)
                return
            if path.startswith("/api/sessions/") and path.endswith("/model"):
                sid = path[len("/api/sessions/"):-len("/model")]
                model = {"id": body.get("modelID") or body.get("id") or "", "providerID": body.get("providerID") or ""}
                if body.get("variant"):
                    model["variant"] = body["variant"]
                if not model["id"] or not model["providerID"]:
                    self.send_json(400, {"error": "缺少模型参数"})
                    return
                status, resp = oc("POST", f"/api/session/{sid}/model", {"model": model})
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                self.send_json(200, {"ok": True})
                return
            if path.startswith("/api/sessions/") and path.endswith("/agent"):
                sid = path[len("/api/sessions/"):-len("/agent")]
                agent = body.get("agent") or ""
                if not agent:
                    self.send_json(400, {"error": "缺少智能体参数"})
                    return
                status, resp = oc("POST", f"/api/session/{sid}/agent", {"agent": agent})
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                self.send_json(200, {"ok": True})
                return
            if path.startswith("/api/sessions/") and path.endswith("/revert/stage"):
                sid = path[len("/api/sessions/"):-len("/revert/stage")]
                message_id = body.get("messageID") or ""
                if not message_id:
                    self.send_json(400, {"error": "缺少要撤回的消息 id"})
                    return
                status, resp = oc("POST", f"/api/session/{sid}/revert/stage", {"messageID": message_id})
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                self.send_json(200, {"ok": True, "revert": unwrap(resp) or {}})
                return
            if path.startswith("/api/sessions/") and path.endswith("/revert/commit"):
                sid = path[len("/api/sessions/"):-len("/revert/commit")]
                status, resp = oc("POST", f"/api/session/{sid}/revert/commit", {})
                if status >= 400:
                    self.send_json(status, {"error": str(unwrap(resp) or resp)[:300]})
                    return
                self.send_json(200, {"ok": True})
                return
            self.send_json(404, {"error": "未找到该地址"})
        except Exception as e:
            log("POST 错误:", path, repr(e))
            self.send_json(500, {"error": f"服务错误：{e}"})

    def do_DELETE(self):
        if not self._require_auth():
            return
        path = self.path.split("?")[0]
        try:
            if path.startswith("/api/sessions/") and path.endswith("/revert"):
                sid = path[len("/api/sessions/"):-len("/revert")]
                status, resp = oc("DELETE", f"/api/session/{sid}/revert")
                self.send_json(200 if status < 400 else status,
                               {"ok": status < 400, "error": str(unwrap(resp) or "")[:200] if status >= 400 else ""})
                return
            self.send_json(404, {"error": "未找到该地址"})
        except Exception as e:
            log("DELETE 错误:", path, repr(e))
            self.send_json(500, {"error": f"服务错误：{e}"})


class Server(ThreadingHTTPServer):
    # 关掉 SO_REUSEADDR：端口被占时二次启动必须明确失败，才能走“直接打开已有网页”的逻辑，
    # 否则两个实例会同时监听、请求被随机分发。
    allow_reuse_address = False
    daemon_threads = True


_shutting_down = False


def shutdown_server():
    global _shutting_down
    _shutting_down = True
    time.sleep(0.3)
    if _server is not None:
        _server.shutdown()


def _parse_args():
    """支持 --port=、--pass=、--no-browser（也认环境变量 OWC_PORT / OWC_PASS）。"""
    global PORT, PUBLIC_PASS
    env_port = os.environ.get("OWC_PORT")
    if env_port:
        try:
            PORT = int(env_port)
        except ValueError:
            pass
    for a in sys.argv[1:]:
        if a.startswith("--port="):
            try:
                PORT = int(a.split("=", 1)[1])
            except ValueError:
                pass
        elif a.startswith("--pass="):
            PUBLIC_PASS = a.split("=", 1)[1] or None


def main():
    global _server
    _parse_args()
    no_browser = "--no-browser" in sys.argv
    try:
        discover_opencode()
        log("OpenCode 服务：", _oc_url)
    except Exception as e:
        log("发现 OpenCode 服务失败（网页打开后会自动重试）：", repr(e))
    threading.Thread(target=_warm_caches, daemon=True).start()
    url = f"http://{HOST}:{PORT}/"
    opened = False
    # 服务主循环自愈：非人为关闭（/api/exit）时异常自动 1 秒后重建监听，页面可无感恢复
    while not _shutting_down:
        try:
            server = Server((HOST, PORT), Handler)
        except OSError:
            log(f"端口 {PORT} 已被占用，服务已在运行，直接打开网页")
            if not no_browser:
                webbrowser.open(url)
            return
        _server = server
        if not opened:
            log("网页版已启动：", url)
            opened = True
            if not no_browser:
                threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        try:
            server.serve_forever(poll_interval=0.2)
            break
        except KeyboardInterrupt:
            break
        except Exception as e:
            if _shutting_down:
                break
            log("服务循环异常，1 秒后自动重启：", repr(e))
            try:
                server.server_close()
            except Exception:
                pass
            time.sleep(1)


if __name__ == "__main__":
    main()
