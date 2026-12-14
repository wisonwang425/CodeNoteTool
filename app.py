# -*- coding: utf-8 -*-
"""CodeNoteTool - AUTOSAR C 代码学习大纲工具（v2）

学习方式：
  - 左栏：手工搭建的架构大纲树（可折叠，节点=函数，跟着下钻过程生长）
  - 右栏：函数源码为中心 —— 代码里的函数名是可点击链接（调用关系长在代码上），
          支持行级批注（点代码行写笔记）和函数级备注
  - 数据：data/outline.json（大纲）+ data/notes.json（笔记），自动保存
  - 导出：Markdown 学习大纲（层级 + 函数备注 + 行级批注）
"""

import datetime
import json
import os
import re
import shutil
import sys
import threading
import copy
import webbrowser

from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
STATIC_DIR = os.path.join(BASE_DIR, "static")

PORT = 8642
HOST = "127.0.0.1"

DEFAULT_DIR = (
    r"D:\work\Qirui\KP31_CTMM2\app_chery_kp31_mlock_ctmm2_learn\Code\BSW"
)

MAX_FILES = 3000

KEYWORDS = {
    "if", "while", "for", "switch", "return", "sizeof", "else", "do",
    "case", "default", "goto", "break", "continue",
}
CALL_EXCLUDE = KEYWORDS | {
    "FUNC", "P2VAR", "P2CONST", "P2FUNC", "TYPEDECL",
    "OS_FUNC_ATTRIBUTE_DECLARATION", "OS_FUNC_ATTRIBUTE_DEFINITION",
    "OS_LOCAL", "AUTOMATIC",
}

app = Flask(__name__, static_folder="static")


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def load_config():
    try:
        with open(os.path.join(DATA_DIR, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def get_analyze_dir():
    return active_platform().get("analyze_dir") or DEFAULT_DIR


def _safe_name(name):
    return re.sub(r'[\\/:*?"<>|]', "_", (name or "").strip()) or "default"


def load_platforms():
    d = load_data("platforms.json", None)
    if isinstance(d, dict) and d.get("platforms"):
        return d
    # 首次运行：把现有全局大纲/笔记迁移为默认平台 CTMM2
    name = "CTMM2"
    plats = {"platforms": [{"name": name,
                            "analyze_dir": load_config().get("analyze_dir") or DEFAULT_DIR}],
             "active": name}
    pdir = os.path.join(DATA_DIR, _safe_name(name))
    os.makedirs(pdir, exist_ok=True)
    for f in ("outline.json", "notes.json"):
        src = os.path.join(DATA_DIR, f)
        if os.path.exists(src):
            try:
                os.replace(src, os.path.join(pdir, f))
            except Exception:
                pass
    save_data("platforms.json", plats)
    return plats


def active_platform_name():
    p = load_platforms()
    return p.get("active") or (p["platforms"][0]["name"] if p["platforms"] else "CTMM2")


def active_platform():
    name = active_platform_name()
    for p in load_platforms()["platforms"]:
        if p["name"] == name:
            return p
    return {"name": name, "analyze_dir": DEFAULT_DIR}


def _data_sub():
    return _safe_name(active_platform_name())


def load_data(name, default, sub=None):
    try:
        path = os.path.join(DATA_DIR, name) if not sub else os.path.join(DATA_DIR, sub, name)
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_data(name, obj, sub=None):
    path = os.path.join(DATA_DIR, name) if not sub else os.path.join(DATA_DIR, sub, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):  # 简单备份，防写坏
        try:
            # 轮转备份：保留最近 3 份，防连续两次误写把备份也覆盖掉
            for i in (3, 2):
                older = "%s.bak%d" % (path, i)
                newer = "%s.bak%d" % (path, i - 1)
                if os.path.exists(newer):
                    shutil.copy2(newer, older)
            if os.path.exists(path + ".bak1"):
                shutil.copy2(path + ".bak1", path + ".bak2")
            shutil.copy2(path, path + ".bak1")
        except Exception:
            pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# C 代码解析（与 v1 相同的解析核心）
# ---------------------------------------------------------------------------

def read_text(path):
    with open(path, "rb") as f:
        data = f.read()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


CODE_NOISE_RE = re.compile(
    r'//[^\n]*'                       # 行注释
    r'|/\*.*?\*/'                     # 块注释
    r'|"(?:\\.|[^"\\\n])*"'           # 字符串
    r"|'(?:\\.|[^'\\\n])*'",          # 字符字面量
    re.S,
)


def _blank(m):
    s = m.group(0)
    return "".join(c if c == "\n" else " " for c in s)


def strip_code(text):
    """注释和字符串/字符字面量替换为空白，保持总长度与换行位置不变。"""
    return CODE_NOISE_RE.sub(_blank, text)


def match_paren(s, open_idx):
    depth = 0
    for j in range(open_idx, len(s)):
        c = s[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
    return -1


def match_brace(s, open_idx):
    depth = 0
    for j in range(open_idx, len(s)):
        c = s[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j
    return -1


def match_bracket(s, open_idx):
    depth = 0
    for j in range(open_idx, len(s)):
        c = s[j]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return j
    return -1


def split_args(s):
    parts, depth, cur = [], 0, []
    for c in s:
        if c == "(":
            depth += 1
            cur.append(c)
        elif c == ")":
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
    if cur:
        parts.append("".join(cur).strip())
    return parts


def skip_ws(s, i):
    n = len(s)
    while i < n and s[i].isspace():
        i += 1
    return i


IDENT = re.compile(r"[A-Za-z_]\w*")


def scan_defs(stripped):
    """返回 [(name, def_start_offset, brace_open_offset), ...]，仅定义（后面跟 {）。"""
    defs = []
    seen = set()
    n = len(stripped)

    # 写法 A: FUNC(返回值, 内存类) 函数名(参数) {
    for m in re.finditer(r"\bFUNC\s*\(", stripped):
        close = match_paren(stripped, m.end() - 1)
        if close < 0:
            continue
        k = skip_ws(stripped, close + 1)
        m2 = IDENT.match(stripped, k)
        if not m2:
            continue
        name = m2.group(0)
        k2 = skip_ws(stripped, m2.end())
        if k2 < n and stripped[k2] == "(":
            pclose = match_paren(stripped, k2)
            if pclose < 0:
                continue
            j = skip_ws(stripped, pclose + 1)
            if j < n and stripped[j] == "{":
                key = (name, j)
                if key not in seen:
                    seen.add(key)
                    defs.append((name, m.start(), j))

    # 写法 B: OS_FUNC_ATTRIBUTE_DEFINITION(返回值, 内存类, 属性, 函数名, (参数)) {
    for m in re.finditer(r"\bOS_FUNC_ATTRIBUTE_DEFINITION\s*\(", stripped):
        close = match_paren(stripped, m.end() - 1)
        if close < 0:
            continue
        args = split_args(stripped[m.end():close])
        if len(args) < 4:
            continue
        m2 = IDENT.match(args[3].strip())
        if not m2:
            continue
        name = m2.group(0)
        j = skip_ws(stripped, close + 1)
        if j < n and stripped[j] == "{":
            key = (name, j)
            if key not in seen:
                seen.add(key)
                defs.append((name, m.start(), j))

    # 写法 C: 普通 C 定义（允许 { 在下一行，最多跨 3 行签名）
    plain = re.compile(
        r"(?m)^[ \t]*(?:[A-Za-z_][A-Za-z0-9_ \t\*]*?[\s\*])?"
        r"([A-Za-z_]\w*)[ \t]*\([^;{}]*\)[ \t]*(?:[ \t]*\r?\n){0,3}[ \t]*\{"
    )
    for m in plain.finditer(stripped):
        name = m.group(1)
        if name in KEYWORDS or name in {"struct", "union", "enum", "sizeof", "signed", "unsigned"}:
            continue
        key = (name, m.end() - 1)
        if key not in seen:
            seen.add(key)
            defs.append((name, m.start(), m.end() - 1))

    # 写法 D: TASK(任务名) {   （AUTOSAR 任务入口）
    for m in re.finditer(r"\bTASK\s*\(\s*([A-Za-z_]\w*)\s*\)(?:[ \t]*\r?\n){0,2}[ \t]*\{", stripped):
        name = m.group(1)
        key = (name, m.end() - 1)
        if key not in seen:
            seen.add(key)
            defs.append((name, m.start(), m.end() - 1))

    return defs


CALL_RE = re.compile(r"([A-Za-z_]\w*)\s*\(")


def scan_consts(stripped):
    """扫描常量：CONST(...) 名 = 值;  /  #define 宏  /  行首 const 名 = 值;
    返回 [(kind, name, start_off, end_off, value), ...]"""
    out = []
    seen = set()
    n = len(stripped)

    # 1) CONST / CONSTP2CONST(类型, 内存类) 名字[长度] = 值;   （Vector 风格全局常量，含数组）
    for m in re.finditer(r"\bCONST(?:P2CONST)?\s*\(", stripped):
        close = match_paren(stripped, m.end() - 1)
        if close < 0:
            continue
        k = skip_ws(stripped, close + 1)
        m2 = IDENT.match(stripped, k)
        if not m2:
            continue
        name = m2.group(0)
        k2 = skip_ws(stripped, m2.end())
        if k2 < n and stripped[k2] == "[":
            bend = match_bracket(stripped, k2)
            if bend < 0:
                continue
            k2 = skip_ws(stripped, bend + 1)
        if k2 < n and stripped[k2] == "=":
            semi = stripped.find(";", k2)
            if semi < 0:
                continue
            value = re.sub(r"\s+", " ", stripped[k2 + 1:semi]).strip()[:200]
            if name not in seen:
                seen.add(name)
                out.append(("const", name, m.start(), semi, value))

    # 2) #define 宏（对象宏/函数宏，取第一行）
    for m in re.finditer(r"(?m)^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)[ \t(]", stripped):
        name = m.group(1)
        is_func_macro = stripped[m.end() - 1] == "("
        rest = stripped[m.end():]
        nl = rest.find("\n")
        val = (rest[:nl] if nl >= 0 else rest).strip()
        if name not in seen and val:
            seen.add(name)
            end = m.end() + (nl if nl >= 0 else len(rest))
            out.append(("macro_func" if is_func_macro else "macro", name, m.start(), end, val[:200]))

    # 3) 行首 const 类型 名字 = 值;
    for mm in re.finditer(r"(?m)^[ \t]*const\b[^;(){}=]{0,300}?\b([A-Za-z_]\w*)(?:\s*\[[^\]]*\])?[ \t]*=", stripped):
        name = mm.group(1)
        semi = stripped.find(";", mm.end())
        if semi < 0:
            continue
        val = re.sub(r"\s+", " ", stripped[mm.end():semi]).strip()[:200]
        if name not in seen:
            seen.add(name)
            out.append(("const", name, mm.start(), semi, val))

    return out


def scan_enum_blocks(stripped):
    """收集 typedef enum { ... } 的成员：[(块内项列表 [(名字, 显式表达式或None)], ...)]"""
    blocks = []
    for m in re.finditer(r"\benum\s*[^;{()=]*\{", stripped):
        open_idx = m.end() - 1
        close = match_brace(stripped, open_idx)
        if close < 0:
            continue
        body = stripped[open_idx + 1: close]
        items = []
        for part in split_args(body):
            part = part.strip()
            m2 = re.match(r"([A-Za-z_]\w*)\s*(?:=\s*(.+))?$", part, re.S)
            if m2 and m2.group(1):
                expr = m2.group(2)
                items.append((m2.group(1), expr.strip() if expr else None))
        if items:
            blocks.append(items)
    return blocks


def split_top_commas(s):
    """按最外层逗号切分（考虑 {} () [] 嵌套）。"""
    parts, depth, cur = [], 0, []
    for ch in s:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur))
    return parts


def _strip_casts(s):
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\(\s*[A-Za-z_]\w*\s*\)\s*", "", s, count=1)
    return s.strip()


def resolve_value(expr, macro_expr, enum_vals, depth=0):
    """把 C 常量表达式解析成整数：去强转 → 递归展开宏/枚举 → 求值。失败返回 None。"""
    if depth > 8 or not expr:
        return None
    s = _strip_casts(expr)
    for _ in range(8):
        changed = [False]

        def _rep(m):
            name = m.group(0)
            if name in macro_expr:
                changed[0] = True
                return "( " + macro_expr[name] + " )"
            if name in enum_vals:
                changed[0] = True
                return "( %d )" % enum_vals[name]
            return name

        s = re.sub(r"\b[A-Za-z_]\w*\b", _rep, s)
        if not changed[0]:
            break
    s = _strip_casts(s)
    s = re.sub(r"(?<=[0-9a-fA-F])[uUlL]{1,3}\b", "", s)   # 去后缀 5uL → 5
    probe = re.sub(r"0[xX][0-9a-fA-F]+", "0", s)
    if re.search(r"[A-Za-z_]", probe):
        return None   # 还有解析不了的名字
    s = s.strip()
    if not s or not re.fullmatch(r"[0-9a-fA-FxX+\-*/%<>&|~^ ()]*", s):
        return None
    try:
        val = eval(s, {"__builtins__": {}}, {})
    except Exception:
        return None
    if isinstance(val, float):
        return int(val) if val.is_integer() else None
    return val if isinstance(val, int) else None


def build_index(root):
    root = os.path.abspath(root)
    files = []
    files_h = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if fn.lower().endswith(".c"):
                files.append(os.path.join(dirpath, fn))
            elif fn.lower().endswith(".h"):
                files_h.append(os.path.join(dirpath, fn))
    files.sort()
    too_many = len(files) > MAX_FILES
    files = files[:MAX_FILES]

    funcs = {}
    defs_by_file = []
    # 函数定义：.c 为主；.h 里的 inline 定义也收录（声明因无 { 自然排除）
    for path in files + files_h[:MAX_FILES]:
        text = read_text(path)
        stripped = strip_code(text)
        file_defs = []
        for name, start, brace in scan_defs(stripped):
            if name in funcs:
                continue
            end = match_brace(stripped, brace)
            if end < 0:
                continue
            rel = os.path.relpath(path, root).replace("\\", "/")
            funcs[name] = {
                "name": name,
                "file": rel,
                "path": path,
                "line": text.count("\n", 0, start) + 1,
                "end_line": text.count("\n", 0, end) + 1,
                "sig": re.sub(r"\s+", " ", text[start:brace]).strip()[:400],
            }
            file_defs.append((name, brace, end))
        defs_by_file.append((path, text, stripped, file_defs))

    for path, text, stripped, file_defs in defs_by_file:
        for name, brace, end in file_defs:
            body = stripped[brace + 1:end]
            callees = set()
            unknown = {}
            for m in CALL_RE.finditer(body):
                nm = m.group(1)
                if nm in CALL_EXCLUDE:
                    continue
                if nm in funcs:
                    callees.add(nm)
                else:
                    unknown[nm] = unknown.get(nm, 0) + 1
            funcs[name]["callees"] = sorted(callees)
            funcs[name]["unknown"] = sorted(unknown.items(), key=lambda x: -x[1])[:50]

    callers = {name: [] for name in funcs}
    for name, f in funcs.items():
        for c in f["callees"]:
            if c in callers:
                callers[c].append(name)
    for name in callers:
        callers[name].sort()

    # 常量索引：.c 和 .h 都扫（函数定义仍只认 .c）
    consts = {}
    enum_blocks = []
    for path in files + files_h[:MAX_FILES]:
        try:
            text = read_text(path)
        except Exception:
            continue
        stripped = strip_code(text)
        for kind, name, start, end, value in scan_consts(stripped):
            if name in consts:
                continue
            consts[name] = {
                "name": name,
                "kind": kind,
                "file": os.path.relpath(path, root).replace("\\", "/"),
                "path": path,
                "line": text.count("\n", 0, start) + 1,
                "end_line": text.count("\n", 0, end) + 1,
                "value": value,
            }
        enum_blocks.extend(scan_enum_blocks(stripped))

    # 枚举成员求值（显式=表达式解析，隐式按顺序递增）
    macro_expr = {name: c["value"] for name, c in consts.items() if c["kind"] == "macro"}
    enum_vals = {}
    for block in enum_blocks:
        counter = None
        for name, expr in block:
            if name in enum_vals:
                continue
            if expr is None:
                val = (counter + 1) if counter is not None else 0
            else:
                val = resolve_value(expr, macro_expr, enum_vals)
            if val is not None:
                enum_vals[name] = val
                counter = val
    macro_resolved = {name: resolve_value(v, macro_expr, enum_vals)
                      for name, v in macro_expr.items()}

    return {
        "root": root,
        "funcs": funcs,
        "consts": consts,
        "enumvals": enum_vals,
        "macro_resolved": macro_resolved,
        "callers": callers,
        "files_count": len(files),
        "too_many": too_many,
    }


INDEX = None
INDEX_DIR = None
INDEX_LOCK = threading.Lock()


def _norm_line_text(s):
    return " ".join(s.split())


def _load_notes_normalized():
    """读取 notes.json，行批注统一为 {note, anchor} 结构（兼容旧版纯字符串）。"""
    notes = load_data("notes.json", {"funcs": {}, "lines": {}}, sub=_data_sub())
    for d in notes.get("lines", {}).values():
        for k, v in list(d.items()):
            if isinstance(v, str):
                d[k] = {"note": v, "anchor": ""}
    return notes


def resolve_line_notes(name, notes, all_lines, heal=False):
    """解析某函数的行批注：校验锚点是否仍对得上，漂移则±50行内按原语句找回。
    返回 {原始行号: {"note":..., "cur": 当前行号或None(语句已找不到)}}"""
    ln_raw = notes.get("lines", {}).get(name, {})
    out = {}
    healed = False
    for k, v in list(ln_raw.items()):
        try:
            L = int(k)
        except ValueError:
            continue
        note = v.get("note", "")
        anchor = v.get("anchor", "")
        cur = L
        if anchor:
            if 1 <= L <= len(all_lines) and _norm_line_text(all_lines[L - 1]) == anchor:
                cur = L
            else:
                cur = None
                for off in range(1, 51):
                    for cand in (L - off, L + off):
                        if 1 <= cand <= len(all_lines) and _norm_line_text(all_lines[cand - 1]) == anchor:
                            cur = cand
                            break
                    if cur is not None:
                        break
        out[L] = {"note": note, "cur": cur}
        if heal and cur is not None and cur != L and str(cur) not in ln_raw:
            ln_raw[str(cur)] = {"note": note, "anchor": anchor}
            del ln_raw[k]
            healed = True
    if healed:
        save_data("notes.json", notes, sub=_data_sub())
    return out


def get_index():
    global INDEX, INDEX_DIR
    with INDEX_LOCK:
        d = get_analyze_dir()
        if INDEX is None or INDEX_DIR != d:
            INDEX = build_index(d)
            INDEX_DIR = d
        return INDEX


def index_ready():
    return INDEX is not None and INDEX_DIR == get_analyze_dir()


# ---------------------------------------------------------------------------
# 大纲操作：模块（OS/CAN/DEM…）→ 各自的根节点树
# 数据: outline.json = {"modules": [{id, title, collapsed, nodes: [树...]}]}
# ---------------------------------------------------------------------------

_ID_SEQ = [0]


def _new_id(prefix="n"):
    _ID_SEQ[0] += 1
    return "%s%d_%d_%d" % (prefix, os.getpid(),
                           int(datetime.datetime.now().timestamp() * 1000) % 10 ** 10, _ID_SEQ[0])


def _locate(nodes, node_id, parent=None):
    """在树中定位节点，返回 (node, parent_node, parent_list, index_in_list)。"""
    for i, nd in enumerate(nodes):
        if nd.get("id") == node_id:
            return nd, parent, nodes, i
        hit = _locate(nd.get("children", []), node_id, nd)
        if hit[0] is not None:
            return hit
    return None, None, None, None


def new_node(title):
    return {"id": _new_id("n"), "title": title, "collapsed": False, "children": []}


def load_outline():
    data = load_data("outline.json", None, sub=_data_sub())
    if data is None:
        return []
    if isinstance(data, dict) and "modules" in data:
        modules = data["modules"]
    # 兼容旧版平铺树：整体迁入"默认模块"
    else:
        modules = [{"id": _new_id("m"), "title": "默认模块", "collapsed": False,
                    "nodes": data.get("tree", []) if isinstance(data, dict) else []}]
    for m in modules:
        m.setdefault("pins", {"consts": {"collapsed": False, "items": []},
                              "funcs": {"collapsed": False, "items": []}})
    return modules


def save_outline(modules):
    save_data("outline.json", {"modules": modules}, sub=_data_sub())


def _find_module(modules, module_id):
    for m in modules:
        if m.get("id") == module_id:
            return m
    return None


def _enrich_module_pins(mod, idx):
    """把模块 pins 里的名字填充为 {name, value, file, line, ok}（仅用于响应，不改存储）。"""
    pins = mod.get("pins")
    if not pins:
        return
    for kind, pool in (("consts", idx["consts"]), ("funcs", idx["funcs"])):
        sec = pins.get(kind)
        if not sec:
            continue
        enriched = []
        for it in sec["items"]:
            name = it["name"] if isinstance(it, dict) else it
            info = pool.get(name)
            entry = {"name": name, "ok": bool(info), "file": "", "line": 0, "value": ""}
            if info:
                entry["file"] = info["file"]
                entry["line"] = info["line"]
                if kind == "consts":
                    entry["value"] = info.get("value", "")
            enriched.append(entry)
        sec["items"] = enriched


def _enriched_modules(modules):
    out = copy.deepcopy(modules)
    idx = get_index()
    for m in out:
        _enrich_module_pins(m, idx)
    return out


def _locate_any(modules, node_id):
    """跨所有模块定位节点，返回 (module, node, parent_node, parent_list, index)。"""
    for mod in modules:
        nd, parent, lst, i = _locate(mod.get("nodes", []), node_id)
        if nd is not None:
            return mod, nd, parent, lst, i
    return None, None, None, None, None


def outline_op(data):
    """data: {op, id?, module_id?, title?, dir?}  返回 (modules, message)"""
    modules = load_outline()
    op = data.get("op")
    nid = data.get("id")
    mid = data.get("module_id")
    msg = "ok"
    if op == "add_module":
        modules.append({"id": _new_id("m"), "title": data.get("title") or "新模块",
                        "collapsed": False, "nodes": []})
    elif op == "rename_module":
        mod = _find_module(modules, nid)
        if mod is None:
            return modules, "未找到模块"
        mod["title"] = data.get("title") or mod["title"]
    elif op == "delete_module":
        before = len(modules)
        modules = [m for m in modules if m.get("id") != nid]
        if len(modules) == before:
            msg = "未找到模块"
    elif op == "toggle_module":
        mod = _find_module(modules, nid)
        if mod is not None:
            mod["collapsed"] = not mod.get("collapsed", False)
    elif op == "pin_add":
        mod = _find_module(modules, mid)
        if mod is None:
            return modules, "未找到模块，请先点选一个模块"
        kind = data.get("kind")
        if kind not in ("consts", "funcs"):
            return modules, "未知类型"
        name = (data.get("name") or "").strip()
        pool = get_index()["consts" if kind == "consts" else "funcs"]
        if name not in pool:
            return modules, "索引中未找到: %s" % name
        pins = mod.setdefault("pins", {"consts": {"collapsed": False, "items": []},
                                       "funcs": {"collapsed": False, "items": []}})
        if name not in pins[kind]["items"]:
            pins[kind]["items"].append(name)
        mod["collapsed"] = False
        pins[kind]["collapsed"] = False
    elif op == "pin_remove":
        mod = _find_module(modules, mid)
        if mod is not None:
            pins = mod.get("pins") or {}
            sec = pins.get(data.get("kind"))
            name = data.get("name")
            if sec and name in sec["items"]:
                sec["items"].remove(name)
    elif op == "pin_toggle":
        mod = _find_module(modules, mid)
        if mod is not None:
            pins = mod.get("pins") or {}
            sec = pins.get(data.get("kind"))
            if sec is not None:
                sec["collapsed"] = not sec.get("collapsed", False)
    elif op == "add_root":
        mod = _find_module(modules, mid)
        if mod is None:
            return modules, "未找到模块，请先选中一个模块下的节点"
        mod["nodes"].append(new_node(data.get("title") or "新节点"))
        mod["collapsed"] = False
    elif op == "add_child":
        mod, parent, _, _, _ = _locate_any(modules, nid)
        if parent is None:
            return modules, "未找到节点"
        parent.setdefault("children", []).append(new_node(data.get("title") or "新节点"))
        parent["collapsed"] = False
        mod["collapsed"] = False
    elif op == "rename":
        mod, nd, _, _, _ = _locate_any(modules, nid)
        if nd is None:
            msg = "未找到节点"
        else:
            nd["title"] = data.get("title") or nd["title"]
            mod["collapsed"] = False
    elif op == "delete":
        mod, nd, _, lst, i = _locate_any(modules, nid)
        if nd is None:
            msg = "未找到节点"
        else:
            del lst[i]
            mod["collapsed"] = False
    elif op == "move":
        mod, nd, _, lst, i = _locate_any(modules, nid)
        if nd is None:
            return modules, "未找到节点"
        if data.get("dir") == "up":
            if i > 0:
                lst[i - 1], lst[i] = lst[i], lst[i - 1]
            else:
                msg = "已经在最上面"
        else:
            if i < len(lst) - 1:
                lst[i + 1], lst[i] = lst[i], lst[i + 1]
            else:
                msg = "已经在最下面"
    elif op == "indent":
        mod, nd, _, lst, i = _locate_any(modules, nid)
        if nd is None:
            return modules, "未找到节点"
        if i == 0:
            msg = "没有前一个兄弟节点"
        else:
            prev = lst[i - 1]
            del lst[i]
            prev.setdefault("children", []).append(nd)
            prev["collapsed"] = False
            mod["collapsed"] = False
    elif op == "outdent":
        mod, nd, parent, lst, i = _locate_any(modules, nid)
        if nd is None:
            return modules, "未找到节点"
        if parent is None:
            msg = "已经是模块的顶级节点"
        else:
            _, _, gp_list, j = _locate(mod.get("nodes", []), parent["id"])
            del lst[i]
            gp_list.insert(j + 1, nd)
            mod["collapsed"] = False
    elif op == "toggle":
        mod, nd, _, _, _ = _locate_any(modules, nid)
        if nd is not None:
            nd["collapsed"] = not nd.get("collapsed", False)
    elif op == "collapse_all":
        def _c(ns):
            for n in ns:
                if n.get("children"):
                    n["collapsed"] = True
                    _c(n["children"])
        for mod in modules:
            mod["collapsed"] = True
            _c(mod.get("nodes", []))
    elif op == "expand_all":
        def _e(ns):
            for n in ns:
                n["collapsed"] = False
                _e(n.get("children", []))
        for mod in modules:
            mod["collapsed"] = False
            _e(mod.get("nodes", []))
    else:
        return modules, "未知操作"
    save_outline(modules)
    return modules, msg


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

@app.route("/")
def index_page():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/api/state")
def api_state():
    ready = index_ready()
    return jsonify({
        "analyze_dir": get_analyze_dir(),
        "default_dir": DEFAULT_DIR,
        "platforms": [p["name"] for p in load_platforms()["platforms"]],
        "active_platform": active_platform_name(),
        "building": not ready,
        "total_functions": len(INDEX["funcs"]) if ready else 0,
        "files_count": INDEX["files_count"] if ready else 0,
        "names": sorted(INDEX["funcs"].keys()) if ready else [],
    })


@app.route("/api/analyze_dir", methods=["POST"])
def api_analyze_dir():
    data = request.get_json(force=True)
    d = (data.get("dir") or "").strip()
    if not os.path.isdir(d):
        return jsonify({"error": "目录不存在: %s" % d}), 400
    plats = load_platforms()
    for p in plats["platforms"]:
        if p["name"] == active_platform_name():
            p["analyze_dir"] = os.path.abspath(d)
    save_data("platforms.json", plats)
    global INDEX, INDEX_DIR
    with INDEX_LOCK:
        INDEX = None
        INDEX_DIR = None
    threading.Thread(target=get_index, daemon=True).start()
    return jsonify({"ok": True, "analyze_dir": os.path.abspath(d)})


@app.route("/api/platforms", methods=["GET", "POST"])
def api_platforms():
    if request.method == "GET":
        p = load_platforms()
        return jsonify({"platforms": [x["name"] for x in p["platforms"]],
                        "active": p.get("active")})
    data = request.get_json(force=True)
    op = data.get("op")
    name = (data.get("name") or "").strip()
    plats = load_platforms()
    if op == "switch":
        if not name or not any(x["name"] == name for x in plats["platforms"]):
            return jsonify({"error": "平台不存在: %s" % name}), 400
        plats["active"] = name
        save_data("platforms.json", plats)
        global INDEX, INDEX_DIR
        if INDEX_DIR != get_analyze_dir():   # 目录没变就不重建索引（切平台秒切）
            with INDEX_LOCK:
                INDEX = None
                INDEX_DIR = None
            threading.Thread(target=get_index, daemon=True).start()
        return jsonify({"ok": True, "active": name})
    if op == "add":
        if not name:
            return jsonify({"error": "平台名不能为空"}), 400
        if any(x["name"] == name for x in plats["platforms"]):
            return jsonify({"error": "平台已存在: %s" % name}), 400
        plats["platforms"].append({"name": name, "analyze_dir": get_analyze_dir()})
        save_data("platforms.json", plats)
        return jsonify({"ok": True, "platforms": [x["name"] for x in plats["platforms"]]})
    return jsonify({"error": "未知操作"}), 400


@app.route("/api/rebuild", methods=["POST"])
def api_rebuild():
    global INDEX, INDEX_DIR
    with INDEX_LOCK:
        INDEX = None
        INDEX_DIR = None
    threading.Thread(target=get_index, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/functions")
def api_functions():
    idx = get_index()
    q = (request.args.get("q") or "").strip().lower()
    exact, prefix, contains = [], [], []
    result = []
    if q:
        for name in sorted(idx["funcs"], key=str.lower):
            nl = name.lower()
            if nl == q:
                exact.append((name, idx["funcs"][name]))
            elif nl.startswith(q):
                f = idx["funcs"][name]
                prefix.append((name, f))
            elif q in nl:
                contains.append((name, idx["funcs"][name]))
    def emit(items):
        for name, f in items:
            result.append({"name": name, "file": f["file"], "line": f["line"]})
    emit(exact)
    emit(prefix)
    emit(contains)
    result = result[:50]
    return jsonify(result)


@app.route("/api/search_consts")
def api_search_consts():
    idx = get_index()
    q = (request.args.get("q") or "").strip().lower()
    exact, prefix, contains = [], [], []
    if q:
        for name in sorted(idx["consts"], key=str.lower):
            nl = name.lower()
            item = idx["consts"][name]
            entry = {"name": name, "kind": item["kind"], "value": item["value"],
                     "file": item["file"], "line": item["line"]}
            if nl == q:
                exact.append(entry)
            elif nl.startswith(q):
                prefix.append(entry)
            elif q in nl:
                contains.append(entry)
    result = (exact + prefix + contains)[:50]
    return jsonify(result)


@app.route("/api/const/<name>")
def api_const(name):
    idx = get_index()
    c = idx["consts"].get(name)
    if not c:
        return jsonify({"error": "未找到常量: %s" % name}), 404
    fl = read_text(c["path"]).split("\n")
    src = "\n".join(fl[c["line"] - 1: c["end_line"]])
    resolved = None
    fields = []
    resolved_line = None
    if c["kind"] in ("macro", "macro_func"):
        resolved = idx.get("macro_resolved", {}).get(name)
        if resolved is not None:
            resolved_line = c["end_line"]
    elif c["kind"] == "const":
        fields = parse_const_fields(c, idx)
    return jsonify({
        "name": name,
        "kind": c["kind"],
        "file": c["file"],
        "line": c["line"],
        "end_line": c["end_line"],
        "value": c["value"],
        "resolved": resolved,
        "resolved_line": resolved_line,
        "fields": fields,
        "source": src,
    })


def parse_const_fields(c, idx):
    """解析 CONST(...) 名 = { /* .字段 = */ 值, ... } 的每个字段并求值。"""
    try:
        fl = read_text(c["path"]).split("\n")
        body = "\n".join(fl[c["line"] - 1: c["end_line"]])
        i = body.find("{")
        if i < 0:
            return []
        close = match_brace(body, i)
        if close < 0:
            close = len(body)
        inner = body[i + 1: close]
        macro_expr = {n: cc["value"] for n, cc in idx["consts"].items() if cc["kind"] == "macro"}
        enum_vals = idx.get("enumvals", {})
        out = []
        parts = []
        cur, start, depth = [], 0, 0
        for j, ch in enumerate(inner):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            if ch == "," and depth == 0:
                parts.append(("".join(cur), start))
                cur = []
                start = j + 1
            else:
                cur.append(ch)
        if cur:
            parts.append(("".join(cur), start))
        for p, startoff in parts:
            p_stripped = p.strip()
            lead = len(p) - len(p.lstrip())   # 跳过逗号后的换行/空白，定位字段内容首字符所在行
            pline = c["line"] + body.count("\n", 0, i + 1 + startoff + lead)
            p = p_stripped
            if not p:
                continue
            m = re.match(r"/\*\s*\.\s*([A-Za-z_]\w*)\s*=\s*\*/\s*(.*)", p, re.S)
            if not m:
                m = re.match(r"\.\s*([A-Za-z_]\w*)\s*=\s*(.*)", p, re.S)
            if m:
                field, raw = m.group(1), m.group(2)
            else:
                field, raw = None, p
            raw = re.sub(r"\s+", " ", raw).strip().rstrip(",").strip()
            if not raw:
                continue
            out.append({"field": field, "raw": raw[:150], "line": pline,
                        "resolved": resolve_value(raw, macro_expr, enum_vals)})
        return out
    except Exception:
        return []


@app.route("/api/func/<name>")
def api_func(name):
    idx = get_index()
    f = idx["funcs"].get(name)
    if not f:
        return jsonify({"error": "未找到函数: %s" % name}), 404
    text = read_text(f["path"])
    lines = text.split("\n")
    src = "\n".join(lines[f["line"] - 1: f["end_line"]])
    notes = _load_notes_normalized()
    fn = notes["funcs"].get(name, {})
    callees = [{"name": c, "count": len(idx["funcs"][c]["callees"]) if c in idx["funcs"] else 0}
               for c in f["callees"]]
    callers = [{"name": c, "count": len(idx["callers"].get(c, []))} for c in idx["callers"].get(name, [])]
    line_notes = resolve_line_notes(name, notes, text.split("\n"), heal=True)
    return jsonify({
        "name": name,
        "file": f["file"],
        "line": f["line"],
        "end_line": f["end_line"],
        "sig": f["sig"],
        "source": src,
        "callees": callees,
        "callers": callers,
        "unknown": [u[0] for u in f.get("unknown", [])],
        "note": fn.get("note", ""),
        "line_notes": line_notes,
    })


@app.route("/api/outline", methods=["GET", "POST"])
def api_outline():
    if request.method == "GET":
        return jsonify({"modules": _enriched_modules(load_outline())})
    data = request.get_json(force=True)
    modules, msg = outline_op(data)
    return jsonify({"modules": _enriched_modules(modules), "message": msg})


@app.route("/api/note", methods=["POST"])
def api_note():
    data = request.get_json(force=True)
    name = data.get("func") or ""
    if not name:
        return jsonify({"error": "缺少函数名"}), 400
    notes = load_data("notes.json", {"funcs": {}, "lines": {}}, sub=_data_sub())
    note = (data.get("note") or "").strip()
    if note:
        notes["funcs"].setdefault(name, {})["note"] = note
    else:
        notes["funcs"].pop(name, None)
    save_data("notes.json", notes, sub=_data_sub())
    return jsonify({"ok": True})


@app.route("/api/line_note", methods=["POST"])
def api_line_note():
    data = request.get_json(force=True)
    name = data.get("func") or ""
    line = str(data.get("line") or "")
    if not name or not line:
        return jsonify({"error": "缺少参数"}), 400
    notes = _load_notes_normalized()
    text = (data.get("text") or "").strip()
    if text:
        reanchor = data.get("reanchor_to")
        no_anchor = bool(data.get("no_anchor"))
        key_line = int(reanchor) if reanchor else int(line)
        anchor = ""
        if not no_anchor:
            f = get_index()["funcs"].get(name)
            if f:
                fl = read_text(f["path"]).split("\n")
                if 1 <= key_line <= len(fl):
                    anchor = _norm_line_text(fl[key_line - 1])
        if reanchor and key_line != int(line):
            notes["lines"].get(name, {}).pop(str(line), None)
        notes["lines"].setdefault(name, {})[str(key_line)] = {"note": text, "anchor": anchor}
    else:
        notes["lines"].get(name, {}).pop(line, None)
        if not notes["lines"].get(name):
            notes["lines"].pop(name, None)
    save_data("notes.json", notes, sub=_data_sub())
    return jsonify({"ok": True})


@app.route("/api/export", methods=["POST"])
def api_export():
    idx = get_index()
    modules = load_outline()
    notes = _load_notes_normalized()
    body_req = request.get_json(silent=True) or {}
    with_source = bool(body_req.get("with_source"))
    out = ["# 代码学习大纲", "",
           "- 平台：**%s**" % active_platform_name(),
           "- 分析目录：`%s`" % idx["root"],
           "- 导出时间：%s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), ""]

    def walk(nodes, depth):
        for nd in nodes:
            title = (nd.get("title") or "").strip() or "（未命名）"
            f = idx["funcs"].get(title)
            level = "#" * min(depth + 2, 6)
            if f:
                out.append("%s %s" % (level, title))
                out.append("")
                out.append("> `%s:%d`" % (f["file"], f["line"]))
            else:
                out.append("%s %s" % (level, title))
            out.append("")
            fn = notes["funcs"].get(title)
            ln_raw = notes["lines"].get(title, {})
            ln = resolve_line_notes(title, notes, read_text(f["path"]).split("\n")) if (f and ln_raw) else {}
            if fn and fn.get("note"):
                out.append(fn["note"])
                out.append("")
            if ln:
                out.append("**行级批注：**")
                out.append("")
                for k in sorted(ln, key=lambda x: int(x)):
                    info = ln[k]
                    if info["cur"] is None:
                        out.append("- **L%d（⚠ 原语句已变更，未能自动定位）**：%s" % (int(k), info["note"].replace("\n", " / ")))
                    else:
                        out.append("- **L%d**：%s" % (info["cur"], info["note"].replace("\n", " / ")))
                out.append("")
            if with_source and f and ((fn and fn.get("note")) or ln):
                src_md = render_source_markdown(f, ln)
                if src_md:
                    out.append(src_md)
                    out.append("")
            walk(nd.get("children", []), depth + 1)

    for mod in modules:
        out.append("#" * min(2, 6) + " " + (mod.get("title") or "（未命名模块）"))
        out.append("")
        walk(mod.get("nodes", []), 1)
    if not modules:
        out.append("（大纲为空）")
    path = os.path.join(BASE_DIR, "学习大纲_%s.md" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    try:
        os.startfile(path)
    except Exception:
        pass
    return jsonify({"ok": True, "path": path})


def render_source_markdown(f, line_notes):
    """把函数源码渲染为带行号的 markdown 代码块；超长函数只保留批注附近片段。"""
    fl = read_text(f["path"]).split("\n")
    body = fl[f["line"] - 1: f["end_line"]]
    n = len(body)
    annotated = {}
    for k, info in (line_notes or {}).items():
        pos = info["cur"] if info["cur"] is not None else int(k)
        annotated[pos] = info["note"]
    base = f["line"]
    parts = ["```c"]
    if n <= 400 or not annotated:
        segs = [[1, min(n, 400 if not annotated else n)]]
        if segs[0][1] < n:
            parts.append("……（函数过长，仅收录前 %d 行；可在大纲节点上加行级批注以定向收录）……" % segs[0][1])
    else:
        segs = []
        for p in sorted(annotated):
            a, b = max(1, p - 15), min(n, p + 15)
            if segs and a <= segs[-1][1] + 1:
                segs[-1][1] = max(segs[-1][1], b)
            else:
                segs.append([a, b])
    prev = 0
    for a, b in segs:
        if a > prev + 1:
            parts.append("……（省略 %d 行，无批注）……" % (a - prev - 1))
        for i in range(a, b + 1):
            parts.append("%5d| %s" % (base + i - 1, body[i - 1]))
        prev = b
    if prev < n and n > 400 and annotated:
        parts.append("……（省略 %d 行，无批注）……" % (n - prev))
    parts.append("```")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def open_browser_later():
    def _open():
        try:
            webbrowser.open("http://%s:%d/" % (HOST, PORT))
        except Exception:
            pass
    threading.Timer(1.2, _open).start()


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    # 防止重复启动：若端口已有本工具在运行，则只打开浏览器并退出
    try:
        import urllib.request
        urllib.request.urlopen("http://%s:%d/api/state" % (HOST, PORT), timeout=2)
        print("工具已在运行，直接打开 http://%s:%d/" % (HOST, PORT))
        webbrowser.open("http://%s:%d/" % (HOST, PORT))
        sys.exit(0)
    except Exception:
        pass
    threading.Thread(target=get_index, daemon=True).start()
    open_browser_later()
    print("CodeNoteTool: http://%s:%d/  (Ctrl+C 退出)" % (HOST, PORT))
    try:
        app.run(host=HOST, port=PORT, debug=False, use_reloader=False)
    except OSError:
        print("端口 %d 被占用，工具可能已经在运行，请直接打开 http://%s:%d/" % (PORT, HOST, PORT))
