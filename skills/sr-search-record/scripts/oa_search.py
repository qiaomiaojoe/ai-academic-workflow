#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
oa_search.py · 系统综述检索执行器（OpenAlex 主引擎 + Europe PMC 补充）

给 `sr-search-record` skill 调用。只做机械动作：跑检索、数命中、抓全量、查种子召回、
引文追踪、去重。**不做任何纳入排除判断**——那是 AI + 人的事。

子命令
  probe      逐块累加命中数（生成 S1..Sn 检索记录表的原始数据）
  recall     检查种子文献（DOI）是否被当前检索式召回
  fetch      游标翻页全量抓取，落 CSV + JSONL
  cite       对已纳入文献做前向/后向引文追踪，产出候选补漏集
  epmc       Europe PMC 补充检索（医学健康题目，支持 MeSH）
  rank       records.csv → 按相关度排好序的筛选台账骨架（**只排序不排除**）
  merge      合并分片筛选结果回台账 + 报进度与续跑位置
  add        手工补充文献进台账（书 / 书章 / 库外经典），found_via=manual
  import     读学员自己从 WoS / Scopus 导出的文件（WoS 纯文本、WoS 制表符分隔、Scopus CSV、RIS），
             合并去重成和 fetch 一样的 records.csv（不连网）；--also 可并上 OpenAlex 抓的 records.csv

配置文件（JSON，UTF-8）
{
  "field": "title_and_abstract",          // 可选 title / title_and_abstract / fulltext
  "blocks": [
    {"name": "AI",     "terms": ["artificial intelligence", "machine learning"]},
    {"name": "采纳",   "terms": ["adoption", "implementation"]}
  ],
  "filters": {"publication_year": "2015-2026", "type": "article", "language": "en"},
  "sentinels": ["10.1016/j.jik.2025.100682"],
  "review_type": "systematic"          // systematic / semi-systematic / integrative
}                                       // 决定可筛区间、超限处置与终止规则（见 PROFILES）

用法
  python3 oa_search.py probe  -c config.json
  python3 oa_search.py recall -c config.json
  python3 oa_search.py fetch  -c config.json -o 文献/检索筛选/records
  python3 oa_search.py cite   -c config.json --dois-file included_dois.txt -o .../补漏
  python3 oa_search.py epmc   -q '(AI) AND (MESH:"Education, Nursing")' -o .../epmc
  python3 oa_search.py import -i savedrecs.txt scopus.csv -c config.json -o 文献/检索筛选/records

约定：所有请求带 mailto 进 OpenAlex 礼貌池；失败重试 3 次；不静默吞错。
OpenAlex 翻页（游标第二页起）要 API key（https://help.openalex.org/api/authentication/）：
  key 依次读环境变量 OPENALEX_API_KEY → 文件 ~/.config/openalex/api_key；
  mailto 依次读 OPENALEX_MAILTO → ~/.config/openalex/mailto。
  key 只放进请求参数，绝不打印、不写进任何输出文件或日志（报错里的 URL 也会把它抹掉）。
"""

import argparse
import base64
import collections
import csv
import http.client
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

OA_BASE = "https://api.openalex.org/works"
EPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


def _setting(env, fname):
    """先读环境变量，没有再读 ~/.config/openalex/<fname>（去掉首尾空白）。"""
    v = os.environ.get(env, "").strip()
    if v:
        return v
    try:
        with open(os.path.join(os.path.expanduser("~"), ".config", "openalex", fname), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


MAILTO = _setting("OPENALEX_MAILTO", "mailto")
API_KEY = _setting("OPENALEX_API_KEY", "api_key")
NO_KEY_MSG = ("OpenAlex 翻页需要 API key：在 AI学术工作站 左下角「AI学术环境配置」→ OpenAlex 里填，"
              "或写进 ~/.config/openalex/api_key")
PER_PAGE = 100  # OpenAlex 官方上限
UA = "sr-search-record/1.0 (systematic review search; AI academic workflow)"
PAUSE = 0.12


# ---------------------------------------------------------------- HTTP

class AuthError(Exception):
    """HTTP 401/403：OpenAlex 要 API key（或 key 无效）。"""


def _redact(url):
    return re.sub(r"(api_key=)[^&]*", r"\1***", url)


# 连接保持打开、多次请求复用（不用 urllib.urlopen）。
# 原因（2026-11-07 实测）：urllib 每次请求都带「Connection: close」，服务器发完就断开；
# Claude Code 沙箱的网络代理这时会把还没转给 Python 的数据丢掉，报 IncompleteRead，
# 重试几次都一样。保持连接就没有这个问题；不在沙箱里时也照常能用。
_CONNS = {}


def _proxy(host):
    """沿用系统代理设置（HTTPS_PROXY / NO_PROXY；Mac、Windows 没设环境变量时读系统设置）。"""
    try:
        if urllib.request.proxy_bypass(host):
            return None
        return urllib.request.getproxies().get("https")
    except Exception:  # noqa: BLE001
        return None


def _conn(host):
    c = _CONNS.get(host)
    if c is None:
        proxy = _proxy(host)
        if proxy:
            pu = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
            c = http.client.HTTPSConnection(pu.hostname, pu.port or 8080, timeout=60)
            hdr = {}
            if pu.username:
                cred = "%s:%s" % (urllib.parse.unquote(pu.username), urllib.parse.unquote(pu.password or ""))
                hdr["Proxy-Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
            c.set_tunnel(host, 443, headers=hdr)
        else:
            c = http.client.HTTPSConnection(host, 443, timeout=60)
        _CONNS[host] = c
    return c


def _drop(host):
    c = _CONNS.pop(host, None)
    if c is not None:
        c.close()


def _get(url, tries=5):
    """指数退避。OpenAlex 限流（429）时不要立刻放弃——限流是常态，不是失败。"""
    last = None
    u = urllib.parse.urlsplit(url)
    target = u.path + ("?" + u.query if u.query else "")
    for i in range(tries):
        try:
            c = _conn(u.hostname)
            c.request("GET", target, headers={"User-Agent": UA, "Accept": "application/json"})
            r = c.getresponse()
            body = r.read()
            if r.will_close:
                _drop(u.hostname)
            if r.status >= 400:
                last = "HTTP %s %s" % (r.status, r.reason)
                if r.status in (401, 403) and OA_BASE in url:
                    raise AuthError(last)
                if r.status in (429, 500, 502, 503):
                    wait = min(60, 4 * (2 ** i))
                    sys.stderr.write("[oa_search] %s，%d 秒后重试（第 %d/%d 次）\n" % (last, wait, i + 1, tries))
                    time.sleep(wait)
                    continue
                break
            return json.loads(body)
        except AuthError:
            raise
        except Exception as e:  # noqa: BLE001  连接断了、读不全、回的不是 JSON：换新连接重试
            _drop(u.hostname)
            last = "%s: %s" % (type(e).__name__, e)
            time.sleep(min(30, 3 * (2 ** i)))
    die("请求失败：%s\n  URL: %s\n"
        "  429 持续不退时的降级出路：等 30–60 分钟再跑；或把 filters.publication_year 拆成几段分批抓，\n"
        "  抓到的部分照常进流程，覆盖缺口写进检索记录的降级记录节——**不要因为限流停下整条流水线**。"
        % (last, _redact(url)))


def oa(params, auth_ok=False):
    """auth_ok=True 时 401/403 抛 AuthError 给调用方降级；否则直接报错退出。"""
    p = dict(params)
    if MAILTO:
        p["mailto"] = MAILTO
    if API_KEY:
        p["api_key"] = API_KEY
    time.sleep(PAUSE)
    try:
        return _get(OA_BASE + "?" + urllib.parse.urlencode(p))
    except AuthError as e:
        if auth_ok:
            raise
        die("%s。%s%s" % (e, NO_KEY_MSG, "" if not API_KEY else "（已读到 key，但 OpenAlex 不认，检查是否填错或过期）"))


def die(msg):
    sys.stderr.write("\n[oa_search] " + msg + "\n")
    sys.exit(1)


# ---------------------------------------------------------------- 配置 → 检索式

def load_cfg(path):
    if not os.path.exists(path):
        die("配置文件不存在：%s" % path)
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("blocks"):
        die("配置里没有 blocks（概念块）")
    for b in cfg["blocks"]:
        if not b.get("terms"):
            die("概念块 %s 没有 terms" % b.get("name", "?"))
    cfg.setdefault("field", "title_and_abstract")
    cfg.setdefault("filters", {})
    cfg.setdefault("sentinels", [])
    rt = str(cfg.get("review_type", "systematic")).strip().lower().replace("_", "-")
    if rt not in PROFILES:
        die("review_type 只能是 systematic / semi-systematic / integrative，收到：%s" % rt)
    cfg["review_type"] = rt
    return cfg


# ---- 全型共用的规模目标（摘要层定稿模式） ----
# 阶段 1 校准把命中压到 CAL_OK 里；阶段 2 按相关性排序截断到 SHORTLIST 条；
# 阶段 3 摘要筛选把 include 收敛到 INCLUDE_BAND。三个数一致，流程才闭得上。
CAL_OK = (300, 2000)      # 检索式校准的目标命中区间
SHORTLIST = 300           # 进入摘要筛选的候选数（截断线初值）
SHORTLIST_MAX = 900       # 扩线上限（最多扩 2 次：300 → 600 → 900）
INCLUDE_BAND = (60, 100)  # 摘要层 include 的目标带
PRECISION_LIMIT = 1000000  # 单个概念块命中超过它 = 该块混进了泛词，必须收紧

# 三型档位：检索内核与筛选内核完全共用，只有**报告规范与出表形状**按型切换。
# 摘要层定稿模式下三型都不做全文筛选——这是明示的方法学让步，写进局限，不伪装成完整 PRISMA。
PROFILES = {
    "systematic": {
        "label": "系统综述（PRISMA）", "goal": "尽可能完整地识别合格研究（摘要层定稿）",
        "ok": CAL_OK, "warn": 20000,
        "over": "偏大：交给阶段 2 的相关性排序截断，**不要为压数字收窄纳入标准或删种子**；"
                "但**含泛词的块必须收紧**（判据：种子召回不下降）",
        "far": "过宽，必须先收紧最泛的块或加限制器，再谈截断",
        "stop": "种子召回 100% + 命中落 300–2,000 + 本轮无改动",
        "note": "PRISMA 要求全文评估。本模式只在题摘层定稿，**产出须写明这一偏离**。",
    },
    "semi-systematic": {
        "label": "半系统 / 叙事综述（RAMESES）", "goal": "覆盖主要研究传统 / 主题，不追求穷尽",
        "ok": CAL_OK, "warn": 50000,
        "over": "交给阶段 2 排序截断（比随机抽样召回效率高得多）；同时收紧含泛词的块",
        "far": "过宽，先收紧最泛的块，或缩小时间窗并说明理由",
        "stop": "种子召回 100% + 命中落 300–2,000 + 本轮无改动",
        "note": "RAMESES 不强制全文评估层，本模式与该型不冲突。",
    },
    "integrative": {
        "label": "整合式综述（Torraco）", "goal": "覆盖构成概念论证所需的文献",
        "ok": CAL_OK, "warn": 20000,
        "over": "交给阶段 2 排序截断，并写明选择标准与理由（否则批判性整合站不住）",
        "far": "过宽，收紧概念块——整合式综述的语料应当是精选的",
        "stop": "种子召回 100% + 命中落 300–2,000 + 本轮无改动",
        "note": "Torraco 不强制全文评估层，本模式与该型不冲突。",
    },
}


def clean_term(t):
    """OpenAlex filter 语法里 , 是 AND、| 是 OR，词里出现会破坏解析。"""
    t = re.sub(r"[,|]", " ", str(t)).strip()
    t = re.sub(r"\s+", " ", t)
    return t


def block_filter(field, block):
    terms = []
    for t in block["terms"]:
        t = clean_term(t)
        if not t:
            continue
        terms.append('"%s"' % t if " " in t else t)
    return "%s.search:%s" % (field, "|".join(terms))


def base_filters(cfg):
    """限制器（年份/类型/语言）单独一组，便于 probe 分开报告。"""
    out = []
    f = cfg["filters"]
    for k in ("publication_year", "type", "language", "is_oa", "primary_topic.domain.id"):
        if f.get(k):
            out.append("%s:%s" % (k, f[k]))
    for k, v in f.items():  # 允许配置里写别的 OpenAlex filter
        if k not in ("publication_year", "type", "language", "is_oa", "primary_topic.domain.id") and v:
            out.append("%s:%s" % (k, v))
    return out


def count_of(filters):
    d = oa({"filter": ",".join(filters), "per_page": 1})
    return d["meta"]["count"]


# ---------------------------------------------------------------- probe

def cmd_probe(cfg, args):
    field, blocks = cfg["field"], cfg["blocks"]
    bf = [block_filter(field, b) for b in blocks]
    lim = base_filters(cfg)

    rows, wide = [], []
    for i, b in enumerate(blocks):
        c = count_of([bf[i]])
        rows.append((b.get("name", "块%d" % (i + 1)),
                     "单块：" + " OR ".join(b["terms"]), c))
        if c > PRECISION_LIMIT:
            wide.append((b.get("name", "块%d" % (i + 1)), c,
                         [t for t in b["terms"] if " " not in clean_term(t)]))
    n = len(blocks)
    for i in range(2, n + 1):
        rows.append(("S1–S%d 组合" % i,
                     " AND ".join(b.get("name", "?") for b in blocks[:i]), count_of(bf[:i])))
    final_no_lim = rows[-1][2]
    if lim:
        rows.append(("加限制器", "；".join(lim), count_of(bf + lim)))
    rows = [("S%d" % (i + 1),) + r for i, r in enumerate(rows)]

    print("\n检索记录表（原始数据 · OpenAlex，检索日期 %s）" % time.strftime("%Y-%m-%d"))
    print("| # | 概念块 / 步骤 | 内容 | 命中数 |")
    print("|---|---|---|---|")
    for r in rows:
        print("| %s | %s | %s | %s |" % (r[0], r[1], r[2], format(r[3], ",")))
    final = rows[-1][3]
    print("\n最终命中：%s" % format(final, ","))
    print("检索式（可复跑）：%s" % urllib.parse.unquote(",".join(bf + lim)))
    pf = PROFILES[cfg["review_type"]]
    lo, hi = pf["ok"]
    print("综述型：%s · 检索目标：%s" % (pf["label"], pf["goal"]))

    # ---- 精度守卫：单块命中过大 = 该块混进了泛词，先修词再谈规模 ----
    if wide:
        print("\n!! 精度守卫触发：以下概念块单块命中超过 %s，几乎肯定混进了泛词。"
              % format(PRECISION_LIMIT, ","))
        for name, c, singles in wide:
            print("   · 「%s」命中 %s；块内单词级词条：%s"
                  % (name, format(c, ","), "、".join(singles) if singles else "（无，检查短语是否过泛）"))
        print("   处置：删掉这些块里语义不专属的单词（如 verification / accountability / autonomy /")
        print("   responsibility / subjectivity 这类各学科通用词），改用精确短语。")
        print("   **合法性判据：改动前后 `recall` 的种子召回率不下降。** 守住这条就是纯赚精度，")
        print("   不算「为压数字改标准」——这与硬约束 6 不冲突，硬约束 6 禁的是提高纳入门槛。")

    if final == 0:
        print("!! 命中 0：概念块过窄或术语拼写有误，必须改式子重跑。")
    elif final < lo:
        print("!! 命中 <%d：偏窄，建议给命中最少的块补同义词。" % lo)
    elif final > pf["warn"]:
        print("!! 命中 >%s：%s" % (format(pf["warn"], ","), pf["far"]))
    elif final > hi:
        print("命中 %s（超出 %d–%d）：%s" % (format(final, ","), lo, hi, pf["over"]))
    else:
        print("命中数落在目标区间（%d–%d）。" % (lo, hi))
    print("终止规则：%s" % pf["stop"])
    print("下一步规模链：抓全量 → rank --shortlist %d 截断 → 摘要筛选 → include 收敛到 %d–%d"
          % (SHORTLIST, INCLUDE_BAND[0], INCLUDE_BAND[1]))
    print("本型报告提示：%s" % pf["note"])
    print("（未加限制器的组合命中：%s）" % format(final_no_lim, ","))
    return rows


# ---------------------------------------------------------------- recall

def norm_doi(d):
    if not d:
        return ""
    d = str(d).strip().lower()
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", d)
    return d


def cmd_recall(cfg, args):
    sentinels = [norm_doi(x) for x in (args.dois or cfg.get("sentinels") or []) if norm_doi(x)]
    if args.dois_file:
        with open(args.dois_file, encoding="utf-8") as f:
            sentinels += [norm_doi(l) for l in f if norm_doi(l)]
    sentinels = [s for s in dict.fromkeys(sentinels)]
    if not sentinels:
        die("没有种子 DOI：配置里写 sentinels，或用 --dois / --dois-file")

    field = cfg["field"]
    bf = [block_filter(field, b) for b in cfg["blocks"]]
    lim = base_filters(cfg)

    print("\n种子文献召回检查（%d 篇）" % len(sentinels))
    print("| DOI | 全式命中 | 未命中时：哪些块没过 |")
    print("|---|---|---|")
    miss = []
    for d in sentinels:
        hit = count_of(bf + lim + ["doi:%s" % d]) > 0
        why = "—"
        if not hit:
            bad = []
            in_oa = count_of(["doi:%s" % d]) > 0
            if not in_oa:
                why = "OpenAlex 无此 DOI（核对 DOI 是否正确）"
            else:
                for i, b in enumerate(cfg["blocks"]):
                    if count_of([bf[i], "doi:%s" % d]) == 0:
                        bad.append(b.get("name", "块%d" % (i + 1)))
                for l in lim:
                    if count_of([l, "doi:%s" % d]) == 0:
                        bad.append("限制器 " + l)
                why = "、".join(bad) if bad else "组合后丢失（检查字段范围）"
            miss.append((d, why))
        print("| %s | %s | %s |" % (d, "✅" if hit else "❌", why))
    rate = (len(sentinels) - len(miss)) / len(sentinels)
    print("\n召回率：%d/%d = %.0f%%" % (len(sentinels) - len(miss), len(sentinels), rate * 100))
    if miss:
        print("!! 未达 100%，不进入全量抓取：先给上面标出的块补同义词，再重跑 probe + recall。")
    else:
        print("种子全召回，可以进入 fetch 全量抓取。")
    return miss


# ---------------------------------------------------------------- fetch

SELECT = ("id,doi,display_name,publication_year,publication_date,type,language,"
          "primary_location,authorships,cited_by_count,referenced_works_count,"
          "abstract_inverted_index,open_access")


def inv_to_abstract(ii):
    if not ii:
        return ""
    pos = {}
    for term, ps in ii.items():
        for p in ps:
            pos[p] = term
    return " ".join(pos[k] for k in sorted(pos))


def norm_title(t):
    return re.sub(r"[^a-z0-9一-鿿]+", "", (t or "").lower())


def flatten(w, field, blocks):
    loc = (w.get("primary_location") or {}).get("source") or {}
    auth = [a.get("author", {}).get("display_name", "") for a in (w.get("authorships") or [])]
    ab = inv_to_abstract(w.get("abstract_inverted_index"))
    hay = ((w.get("display_name") or "") + " " + ab).lower()
    hits = [b.get("name", "块%d" % (i + 1)) for i, b in enumerate(blocks)
            if any(clean_term(t).lower() in hay for t in b["terms"])]
    return {
        "uid": norm_doi(w.get("doi")) or (w.get("id") or "").rsplit("/", 1)[-1],
        "openalex_id": (w.get("id") or "").rsplit("/", 1)[-1],
        "doi": norm_doi(w.get("doi")),
        "title": w.get("display_name") or "",
        "year": w.get("publication_year") or "",
        "date": w.get("publication_date") or "",
        "journal": loc.get("display_name") or "",
        "authors": "; ".join([a for a in auth if a]),
        "type": w.get("type") or "",
        "language": w.get("language") or "",
        "cited_by": w.get("cited_by_count", 0),
        "n_refs": w.get("referenced_works_count", 0),
        "oa_url": ((w.get("open_access") or {}).get("oa_url") or ""),
        "blocks_hit": "|".join(hits),
        "n_blocks_hit": len(hits),
        "has_abstract": "Y" if ab else "N",
        "abstract": ab,
    }


def pull(filters, blocks, field, cap=0, stats=None):
    """翻页抓取并去重。stats 传入一个 dict 时回填：
       raw      = 实际遍历过的原始记录数（不是 meta.count）
       dups     = 因同 DOI / 同题名被去掉的条数
       truncated= 是否因 cap 提前停止（此时"没抓到的"不等于"重复的"）
       auth_stop= 是否因翻页要 API key（401）提前停止——已抓到的照常返回，供降级使用"""
    out, cursor, seen = [], "*", set()
    raw = dups = 0
    truncated = auth_stop = False
    while True:
        try:
            d = oa({"filter": ",".join(filters), "per_page": PER_PAGE, "cursor": cursor, "select": SELECT},
                   auth_ok=bool(out))
        except AuthError:
            auth_stop = True
            break
        for w in d["results"]:
            raw += 1
            r = flatten(w, field, blocks)
            key = r["doi"] or norm_title(r["title"])
            if key in seen:
                dups += 1
                continue
            seen.add(key)
            out.append(r)
        cursor = (d.get("meta") or {}).get("next_cursor")
        if not cursor or not d["results"]:
            break
        if cap and len(out) >= cap:
            truncated = True
            break
    if stats is not None:
        stats.update({"raw": raw, "dups": dups, "truncated": truncated, "auth_stop": auth_stop})
    return out


COLS = ["uid", "doi", "title", "year", "date", "journal", "authors", "type", "language",
        "cited_by", "n_refs", "oa_url", "blocks_hit", "n_blocks_hit", "has_abstract",
        "found_via", "abstract"]


def write_out(rows, out_base, extra_note=""):
    os.makedirs(os.path.dirname(os.path.abspath(out_base)) or ".", exist_ok=True)
    with open(out_base + ".csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    with open(out_base + ".jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("已写出 %d 条 → %s.csv / .jsonl %s" % (len(rows), out_base, extra_note))


def cmd_fetch(cfg, args):
    field, blocks = cfg["field"], cfg["blocks"]
    pf = PROFILES[cfg["review_type"]]
    filters = [block_filter(field, b) for b in blocks] + base_filters(cfg)
    total = count_of(filters)
    print("检索式命中 %s 条，开始游标翻页抓取…（%s）" % (format(total, ","), pf["label"]))
    if total > pf["warn"] and not args.force:
        die("命中 %s 条 > %s：%s（确要抓取加 --force）"
            % (format(total, ","), format(pf["warn"], ","), pf["far"]))
    if total > pf["ok"][1]:
        print("!! 超出本型可筛区间 %d–%d：%s" % (pf["ok"][0], pf["ok"][1], pf["over"]))
    st = {}
    rows = pull(filters, blocks, field, cap=args.cap, stats=st)
    for r in rows:
        r["found_via"] = "database:OpenAlex"
    n_ab = sum(1 for r in rows if r["has_abstract"] == "Y")
    write_out(rows, args.out)
    print("摘要覆盖：%d/%d (%.0f%%)；无摘要的不得据题名排除，保留到全文阶段。"
          % (n_ab, len(rows), 100.0 * n_ab / max(len(rows), 1)))
    if st.get("auth_stop"):
        print("!! %s。" % NO_KEY_MSG)
        print("!! 翻页在第 %s 条之后被 OpenAlex 拒绝（HTTP 401），检索式实际命中 %s 条，**还有约 %s 条没抓**。"
              "已抓到的先照常进流程；这是降级，写进降级记录，收尾汇报提醒用户去环境配置里填 key 后重跑 fetch。"
              % (format(st["raw"], ","), format(total, ","), format(max(total - st["raw"], 0), ",")))
        print("!! 没抓到的那部分**不是去重差额，不得写进 PRISMA**；PRISMA 数字要等有 key 的完整抓取。")
    elif st.get("truncated"):
        print("!! 抓取被 --cap %d 截断：只遍历了前 %s 条（其中同 DOI/同题名重复 %d 条），"
              "检索式实际命中 %s 条，**还有约 %s 条没抓**。"
              % (args.cap, format(st["raw"], ","), st["dups"],
                 format(total, ","), format(max(total - st["raw"], 0), ",")))
        print("!! 没抓到的那部分**不是去重差额，不得写进 PRISMA**。"
              "PRISMA 的 Identification / 去重 / 待筛三个数必须用不带 --cap 的完整抓取产生；"
              "本次结果只能当试跑样本用。")
    else:
        print("PRISMA · Identification：数据库检索命中 %s，遍历 %s 条，去重删除 %d 条（同 DOI/同题名），去重后待筛 %d 条"
              % (format(total, ","), format(st.get("raw", len(rows)), ","), st.get("dups", 0), len(rows)))
        if st.get("raw") is not None and st["raw"] != total:
            print("   注：API 报的命中数（%s）与实际遍历数（%s）差 %d 条——写方法节时以**遍历数**为准并说明差异（OpenAlex 的 meta.count 是估算值，翻页时可能有出入）。"
                  % (format(total, ","), format(st["raw"], ","), abs(total - st["raw"])))
    return rows


# ---------------------------------------------------------------- cite

def cmd_cite(cfg, args):
    dois = [norm_doi(x) for x in (args.dois or [])]
    if args.dois_file:
        with open(args.dois_file, encoding="utf-8") as f:
            dois += [norm_doi(l) for l in f if norm_doi(l)]
    dois = [d for d in dict.fromkeys(dois) if d]
    if not dois:
        die("没有种子 DOI：用 --dois 或 --dois-file 给已纳入文献")

    field, blocks = cfg["field"], cfg["blocks"]
    lim = base_filters(cfg)
    known = set(dois)
    if args.known_csv and os.path.exists(args.known_csv):
        with open(args.known_csv, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row.get("doi"):
                    known.add(norm_doi(row["doi"]))

    seeds, back_ids = [], []
    for d in dois:
        r = oa({"filter": "doi:%s" % d, "per_page": 1, "select": "id,referenced_works"})
        if r["results"]:
            w = r["results"][0]
            seeds.append((w["id"].rsplit("/", 1)[-1], d))
            back_ids += [x.rsplit("/", 1)[-1] for x in (w.get("referenced_works") or [])]
        else:
            print("  ! OpenAlex 查不到 %s，跳过（记入待人工处理）" % d)
    print("种子 %d 篇；后向参考文献 %d 条（去重前）" % (len(seeds), len(back_ids)))

    rows = []
    back_ids = list(dict.fromkeys(back_ids))
    for i in range(0, len(back_ids), 50):
        chunk = "|".join(back_ids[i:i + 50])
        for w in pull(["openalex_id:" + chunk] + lim, blocks, field):
            w["found_via"] = "citation:backward"
            rows.append(w)
    cut = 0
    for oid, d in seeds:
        st = {}
        for w in pull(["cites:" + oid] + lim, blocks, field, stats=st):
            w["found_via"] = "citation:forward(%s)" % d
            rows.append(w)
        cut += 1 if st.get("auth_stop") else 0
    if cut:
        print("!! %d 篇种子的前向引用翻页被拒（HTTP 401），只拿到第一页——写进降级记录。%s。" % (cut, NO_KEY_MSG))

    seen, uniq = set(), []
    for r in rows:
        k = r["doi"] or norm_title(r["title"])
        if k in seen or k in known:
            continue
        seen.add(k)
        uniq.append(r)
    keep = [r for r in uniq if r["n_blocks_hit"] >= args.min_blocks]
    print("引文追踪去重后新增 %d 条；其中命中 ≥%d 个概念块的 %d 条进入待筛。"
          % (len(uniq), args.min_blocks, len(keep)))
    write_out(keep, args.out, "（引文追踪补漏，尚未筛选）")
    return keep


# ---------------------------------------------------------------- rank / merge（筛选台账）

SCREEN_COLS = ["seq", "uid", "doi", "title", "year", "journal", "has_abstract", "n_blocks_hit",
               "found_via", "oa_url", "rank_score", "pass1", "ai_decision", "ai_reason",
               "pdf_status", "evidence_level",
               "reviewer_1", "reviewer_2", "final_decision", "note"]
# AI 可写：摘要筛选 + （③ 成文阶段回填的）全文获取状态与证据级别
# ft_decision / ft_reason 已退休——摘要层定稿模式只有一层判定，ai_decision 就是纳入决定。
DECISION_COLS = ["pass1", "ai_decision", "ai_reason", "pdf_status", "evidence_level"]
# 只能人填
HUMAN_COLS = ["reviewer_1", "reviewer_2", "final_decision", "note"]
# 排序截断线以外的记录：**不是排除**，是"未进入筛选"，PRISMA/选择流程说明里单列
LOWRANK = "not-screened-lowrank"


def read_csv(path):
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_screen(rows, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SCREEN_COLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


_TERM_RE = {}


def term_re(t):
    """词边界匹配，避免 `LLM` 命中 `allmost`、`autonomy` 命中 `autonomous`。"""
    r = _TERM_RE.get(t)
    if r is None:
        r = re.compile(r"(?<![a-z0-9])" + re.escape(t.lower()) + r"(?![a-z0-9])")
        _TERM_RE[t] = r
    return r


def term_weight(t):
    """精确短语 3 分，单词 1 分。

    这是压制泛词噪音最直接的杠杆：一条只靠 `responsibility` 命中的记录，
    和一条命中 `epistemic responsibility` 的记录，相关性不是一个量级。
    """
    return 3 if " " in clean_term(t) else 1


def relevance(r, blocks):
    """相关性总分 = Σ_块 (题名最佳词权 × 2 + 摘要最佳词权)。

    题名权重加倍：概念出现在题名里，说明它是这篇文章讲的东西，而不是背景里带一句。
    """
    title = (r.get("title") or "").lower()
    abstract = (r.get("abstract") or "").lower()
    total = 0
    for b in blocks:
        tw = aw = 0
        for t in b["terms"]:
            t = clean_term(t)
            if not t:
                continue
            w = term_weight(t)
            rx = term_re(t)
            if w > tw and rx.search(title):
                tw = w
            if w > aw and rx.search(abstract):
                aw = w
        total += tw * 2 + aw
    return total


def cmd_rank(args):
    """把 records.csv（可多份）排成筛选台账骨架，并按相关性截断出候选集。

    与旧版的区别：旧版"只排序不排除、全部要筛完"，在命中上万时无法执行，
    实跑退化成了 1% 随机抽样。现在改为**按相关性排序后截断**——
    截断线以外的标 not-screened-lowrank，**不是排除**，如实写进选择流程说明。
    同样是"未穷尽"，但截断的召回效率远高于随机抽样。
    """
    if os.path.exists(args.out) and not args.overwrite:
        try:
            done = sum(1 for r in read_csv(args.out) if r.get("ai_decision"))
        except Exception:  # noqa: BLE001
            done = 0
        if done:
            die("台账 %s 已存在且已有 %d 条判定——重跑 rank 会把它们清空。\n"
                "  续跑筛选：直接从第一条 ai_decision 为空的记录接着筛，不要重跑 rank。\n"
                "  确实要重建：加 --overwrite（先备份）。" % (args.out, done))
    src = []
    for p in args.inputs:
        if not os.path.exists(p):
            die("输入不存在：%s" % p)
        src += read_csv(p)
    seen, rows = set(), []
    for r in src:
        k = norm_doi(r.get("doi")) or norm_title(r.get("title"))
        if k in seen:
            continue
        seen.add(k)
        rows.append(r)
    print("合并 %d 份输入，共 %d 条（去重删 %d）" % (len(args.inputs), len(rows), len(src) - len(rows)))

    blocks = load_cfg(args.config)["blocks"] if args.config else []
    if not blocks:
        print("!! 没给 -c 配置，无法按词权排序，退化为按命中块数 / 被引数排序（相关性会差很多）。")

    def score(r):
        try:
            nb = int(r.get("n_blocks_hit") or 0)
        except ValueError:
            nb = 0
        ab = 1 if r.get("has_abstract") == "Y" else 0
        try:
            cb = int(r.get("cited_by") or 0)
        except ValueError:
            cb = 0
        return (relevance(r, blocks) if blocks else 0, nb, ab, cb)

    scored = sorted(((score(r), r) for r in rows), key=lambda x: x[0], reverse=True)

    n = args.shortlist if args.shortlist is not None else SHORTLIST
    if n <= 0 or n >= len(scored):
        n = len(scored)
    out = []
    for i, (sc, r) in enumerate(scored, 1):
        o = {c: "" for c in SCREEN_COLS}
        o.update({k: r.get(k, "") for k in
                  ("uid", "doi", "title", "year", "journal", "has_abstract", "n_blocks_hit",
                   "found_via", "oa_url")})
        o["seq"] = i
        o["rank_score"] = sc[0]
        if i > n:
            o["pass1"] = LOWRANK  # 未进入筛选，**不是排除**
        out.append(o)
    write_screen(out, args.out)

    cut = out[n - 1]["rank_score"] if n else ""
    print("已写出筛选台账 %d 条 → %s" % (len(out), args.out))
    print("排序键：Σ_块(题名最佳词权 ×2 + 摘要最佳词权) → 命中块数 → 有无摘要 → 被引数")
    print("        词权：精确短语 3 分 / 单词 1 分（压制泛词噪音）")
    if n < len(out):
        print("\n**截断线 = 前 %d 条**（rank_score ≥ %s）进入摘要筛选；"
              "其余 %d 条标 %s。" % (n, cut, len(out) - n, LOWRANK))
        print("  截断不是排除：选择流程说明里单列一行「未进入筛选（低相关性排序）」。")
        print("  筛完若 include 不足 %d，用 `expand -b %s -n %d` 扩线，只筛新增部分。"
              % (INCLUDE_BAND[0], args.out, min(n * 2, SHORTLIST_MAX)))
    else:
        print("\n全部 %d 条都进入筛选（未触发截断）。" % len(out))
    dist = collections.Counter((r["n_blocks_hit"], r["has_abstract"]) for r in out[:n])
    print("候选集构成：")
    for k in sorted(dist, reverse=True)[:8]:
        print("  块数=%s 摘要=%s : %d 条" % (k[0] or "?", k[1] or "?", dist[k]))
    return out


def cmd_expand(args):
    """扩截断线：把 seq ≤ N 里被标为 not-screened-lowrank 的记录放回待筛。

    收敛闭环的一环——筛完 include 不够时扩线，**只筛新增的那批，已判定的一条都不动**。
    """
    base = read_csv(args.base)
    freed = 0
    for r in base:
        try:
            seq = int(r.get("seq") or 0)
        except ValueError:
            continue
        if seq <= args.n and r.get("pass1") == LOWRANK and not r.get("ai_decision"):
            r["pass1"] = ""
            freed += 1
    if not freed:
        print("没有可释放的记录（seq ≤ %d 的都已在待筛或已判定）。" % args.n)
        return base
    write_screen(base, args.base)
    still = sum(1 for r in base if r.get("pass1") == LOWRANK)
    print("截断线扩到 %d：释放 %d 条进入待筛；仍在线外 %d 条。" % (args.n, freed, still))
    print("**只筛这 %d 条新增的，已判定的不要重筛。**扩线动作要写进检索记录（含扩线前的 include 数与理由）。"
          % freed)
    return base


def cmd_add(args):
    """手工补充文献进台账（书 / 书章 / 数据库外的经典文献）。

    OpenAlex 对专著与书章的覆盖弱于期刊论文——整合式综述尤其容易漏掉最重要的一批。
    这个口子专门补它，补进来的记录 found_via = manual:<理由>，**在 PRISMA 里单列**。
    """
    base = read_csv(args.base)
    seen = {norm_doi(r.get("doi")) for r in base if norm_doi(r.get("doi"))}
    seen |= {norm_title(r.get("title")) for r in base if norm_title(r.get("title"))}
    try:
        nxt = max(int(r.get("seq") or 0) for r in base) + 1
    except ValueError:
        nxt = len(base) + 1

    new = []
    for d in (args.dois or []):
        d = norm_doi(d)
        if not d or d in seen:
            continue
        r = oa({"filter": "doi:%s" % d, "per_page": 1, "select": SELECT})
        if not r["results"]:
            print("  ! OpenAlex 查不到 %s —— 请改用 --csv 手工填题录（书 / 书章常见）" % d)
            continue
        new.append(flatten(r["results"][0], "title_and_abstract", []))
    if args.csv:
        for r in read_csv(args.csv):
            if not (r.get("title") or "").strip():
                die("--csv 每行至少要有 title：%s" % args.csv)
            new.append({"uid": norm_doi(r.get("doi")) or norm_title(r.get("title"))[:60],
                        "doi": norm_doi(r.get("doi")), "title": r.get("title", ""),
                        "year": r.get("year", ""), "journal": r.get("journal") or r.get("publisher", ""),
                        "has_abstract": "Y" if (r.get("abstract") or "").strip() else "N",
                        "n_blocks_hit": "", "oa_url": r.get("oa_url", "")})

    added = []
    for r in new:
        k = norm_doi(r.get("doi")) or norm_title(r.get("title"))
        if k in seen:
            continue
        seen.add(k)
        o = {c: "" for c in SCREEN_COLS}
        o.update({k2: r.get(k2, "") for k2 in
                  ("uid", "doi", "title", "year", "journal", "has_abstract", "n_blocks_hit", "oa_url")})
        o["seq"] = nxt
        o["found_via"] = "manual:%s" % (args.reason or "手工补充")
        nxt += 1
        added.append(o)
    if not added:
        print("没有新增（都已在台账里，或都没查到）。")
        return base
    write_screen(base + added, args.base)
    print("手工补充 %d 条 → %s（found_via=manual，seq 从 %d 起）"
          % (len(added), args.base, added[0]["seq"]))
    for r in added:
        print("  + %s %s" % (r.get("year") or "____", (r.get("title") or "")[:70]))
    print("这些记录走同样的筛选流程；**PRISMA 里要单列为「其他方法识别的记录」，不要混进数据库检索命中数。**")
    return base + added


def cmd_merge(args):
    """把分片写回的筛选结果合并进台账，并报进度与续跑位置。"""
    base = read_csv(args.base)
    parts = sorted(args.parts)
    # 三级匹配：uid → 归一化 DOI → 归一化题名（分片可能来自别的 id 体系）
    by_uid = {r["uid"]: r for r in base}
    by_doi = {norm_doi(r.get("doi")): r for r in base if norm_doi(r.get("doi"))}
    by_title = {norm_title(r.get("title")): r for r in base if norm_title(r.get("title"))}

    # 先全量校验，**不合规就一条都不写**
    guarded = sum(1 for p in parts for r in read_csv(p)
                  for c in HUMAN_COLS if r.get(c, ""))
    if guarded:
        die("分片里有 %d 处填写了 reviewer_1 / reviewer_2 / final_decision / note ——"
            "这四列只能由人填（硬约束 2）。**未写入任何内容**，请清空这些值后重跑 merge。" % guarded)

    applied, unknown, by_fallback = 0, 0, 0
    for p in parts:
        for r in read_csv(p):
            t = by_uid.get(r.get("uid", ""))
            if t is None:
                t = by_doi.get(norm_doi(r.get("doi"))) or by_title.get(norm_title(r.get("title")))
                if t is not None:
                    by_fallback += 1
            if t is None:
                unknown += 1
                continue
            for c in DECISION_COLS:
                if r.get(c, ""):
                    t[c] = r[c]
            applied += 1
    write_screen(base, args.base)
    if by_fallback:
        print("（%d 条靠 DOI / 题名回退匹配上，uid 体系与台账不同）" % by_fallback)
    if unknown:
        print("!! %d 条分片记录在台账里找不到对应，已忽略（检查是不是漏了把补漏集一起 rank 进台账）" % unknown)

    # 候选集 = 截断线以内的记录；线外的 not-screened-lowrank 是合法完成态，不算"未筛"
    pool = [r for r in base if r.get("pass1") != LOWRANK]
    lowrank = len(base) - len(pool)
    done = [r for r in pool if r.get("ai_decision")]
    todo = [r for r in pool if not r.get("ai_decision")]
    dist = collections.Counter(r["ai_decision"] for r in done)
    print("\n摘要筛选：%d / %d（%.1f%%）  合并了 %d 份分片、%d 条判定"
          % (len(done), len(pool), 100.0 * len(done) / max(len(pool), 1), len(parts), applied))
    if lowrank:
        print("  （台账共 %d 条，其中 %d 条在截断线外标 %s——**未进入筛选，不是排除**）"
              % (len(base), lowrank, LOWRANK))
    for k in ("include", "exclude", "unclear"):
        print("   %-8s %d" % (k, dist.get(k, 0)))
    if todo:
        nxt = todo[0]
        print("   **未筛 %d 条。续跑从 seq=%s 起**（uid=%s）。" % (len(todo), nxt.get("seq"), nxt.get("uid")))
        return base

    # ---- 收敛闭环：include 落带才算达标 ----
    inc = dist.get("include", 0)
    lo, hi = INCLUDE_BAND
    print("   **候选集全部筛完。**")
    print("\n收敛检查：include %d（目标 %d–%d）" % (inc, lo, hi))
    if inc < lo:
        nxt_n = min(len(pool) * 2, SHORTLIST_MAX)
        print("  → 偏少。扩截断线：`expand -b %s -n %d`，**只筛新增部分**，然后重跑 merge。"
              % (args.base, nxt_n))
        print("     扩线已达 %d 仍不足时：接受当前数字，如实记账，不再扩。" % SHORTLIST_MAX)
    elif inc > hi:
        print("  → 偏多。**不要扩线、也不要改纳入标准**：对 include 集按标准表里最核心的 1–2 条闸门")
        print("     再过一遍，边缘的降为 unclear（进候选池，**不是 exclude**），然后重跑 merge。")
    else:
        print("  → 达标。可以出表 + 入 Zotero 了。")
    print("  调整最多 2 次；两次后仍越界就接受当前数字并如实汇报，**不要为凑数字反复调**。")

    unc = dist.get("unclear", 0)
    if unc:
        print("\nunclear %d 条：全部保留进候选池交人复核（硬约束 3），不得自动排除。" % unc)
    print("\n摘要层定稿模式：ai_decision 就是纳入决定，没有全文筛选层。")
    print("  全文在 ③ 成文阶段 best-effort 获取，拿不到不改变纳入集，只影响 evidence_level。")
    print("  final_decision 仍由人填（本脚本拒绝 AI 写入）。")

    # 合并成功后归档分片，避免目录被空壳文件淹掉
    if not args.no_archive and parts:
        d = os.path.join(os.path.dirname(os.path.abspath(args.base)) or ".", "_parts")
        os.makedirs(d, exist_ok=True)
        moved = 0
        for p in parts:
            try:
                os.replace(p, os.path.join(d, os.path.basename(p)))
                moved += 1
            except OSError:
                pass
        if moved:
            print("\n已把 %d 份分片归档到 %s/（判定都在台账里了，分片只是续跑凭证）。" % (moved, d))
    return base


# ---------------------------------------------------------------- europe pmc

def cmd_epmc(args):
    rows, cursor, total = [], "*", None
    while True:
        p = {"query": args.query, "format": "json", "pageSize": 100,
             "cursorMark": cursor, "resultType": "core"}
        time.sleep(PAUSE)
        d = _get(EPMC_BASE + "?" + urllib.parse.urlencode(p))
        if total is None:
            total = d.get("hitCount", 0)
            print("Europe PMC 命中 %s 条" % format(total, ","))
            if total > 3000 and not args.force:
                die("命中过多，请收紧 query（或加 --force）")
        for w in d.get("resultList", {}).get("result", []):
            rows.append({
                "uid": norm_doi(w.get("doi")) or ("pmid:" + str(w.get("pmid") or w.get("id"))),
                "doi": norm_doi(w.get("doi")), "title": w.get("title") or "",
                "year": w.get("pubYear") or "", "date": w.get("firstPublicationDate") or "",
                "journal": w.get("journalTitle") or "", "authors": w.get("authorString") or "",
                "type": w.get("pubType") or "", "language": w.get("language") or "",
                "cited_by": w.get("citedByCount", 0), "n_refs": "", "oa_url": "",
                "blocks_hit": "", "n_blocks_hit": "", "abstract": w.get("abstractText") or "",
                "has_abstract": "Y" if w.get("abstractText") else "N",
                "found_via": "database:EuropePMC",
            })
        nxt = d.get("nextCursorMark")
        if not nxt or nxt == cursor:
            break
        cursor = nxt
    seen, uniq = set(), []
    for r in rows:
        k = r["doi"] or norm_title(r["title"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    write_out(uniq, args.out, "（Europe PMC 补充检索）")
    print("query（可复跑）：%s" % args.query)
    return uniq


# ---------------------------------------------------------------- import（学员自己的检索结果）
#
# 学员在 Web of Science / Scopus 里自己检索、导出，再交给本流程去重、排序、筛选、出表。
# 只做机械动作：认格式、拆字段、合并去重、数数。不连网，不做任何纳入排除判断。
# 认得四种：WoS 纯文本（savedrecs.txt）、WoS 制表符分隔、Scopus CSV、RIS（WoS / Scopus 都能导）。

NO_ABSTRACT_MARKS = ("[no abstract available]", "no abstract available")


class ImportSkip(Exception):
    """这个导出文件读不了：跳过它、别的照常导入（全部读不了才停）。"""


def _read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:4] == b"PK\x03\x04" or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ImportSkip("%s 是 Excel 文件，读不了。请回数据库重新导出：WoS 选 Plain text 或 Tab delimited，"
            "Scopus 选 CSV 或 RIS（都要带摘要）。" % path)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _clean_abstract(ab):
    ab = re.sub(r"\s+", " ", (ab or "")).strip()
    return "" if ab.lower() in NO_ABSTRACT_MARKS else ab


def _year(v):
    m = re.search(r"(1[89]|20)\d\d", str(v or ""))
    return m.group(0) if m else ""


def _wos_type(dt):
    dt = (dt or "").lower()
    for k, v in (("review", "review"), ("proceedings", "proceedings-paper"), ("book chapter", "book-chapter"),
                 ("editorial", "editorial"), ("letter", "letter"), ("article", "article")):
        if k in dt:
            return v
    return dt.strip()


def _record(src, **kw):
    r = {c: "" for c in COLS}
    r.update({k: (v if v is not None else "") for k, v in kw.items()})
    r["doi"] = norm_doi(r["doi"])
    r["title"] = re.sub(r"\s+", " ", r["title"]).strip()
    r["abstract"] = _clean_abstract(r["abstract"])
    r["has_abstract"] = "Y" if r["abstract"] else "N"
    r["year"] = _year(r["year"])
    r["found_via"] = "database:%s" % src
    r["uid"] = r["doi"] or r.pop("_alt_id", "") or norm_title(r["title"])[:60]
    r.pop("_alt_id", None)
    return r


def _wos_rows(fields_list):
    """fields_list：每条记录一个 {两字母字段: [值,…]}。WoS 纯文本和制表符分隔共用。"""
    out = []
    for f in fields_list:
        g = lambda k, sep=" ": sep.join(x.strip() for x in f.get(k, []) if x.strip())  # noqa: E731
        if not (g("TI") or g("DI")):
            continue
        out.append(_record(
            "WoS", title=g("TI"), doi=g("DI"), year=g("PY") or g("EA"), date=g("PD"),
            journal=g("SO"), authors=g("AU", "; "), type=_wos_type(g("DT")), language=g("LA"),
            cited_by=g("TC"), n_refs=g("NR"), abstract=g("AB"),
            _alt_id=("wos:" + g("UT").replace("WOS:", "")) if g("UT") else ""))
    return out


def _parse_wos_plain(text):
    recs, cur, tag = [], {}, None
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("   ") and tag:
            cur.setdefault(tag, []).append(line.strip())
            continue
        t = line[:2]
        if t == "ER":
            if cur:
                recs.append(cur)
            cur, tag = {}, None
            continue
        if t in ("FN", "VR", "EF"):
            tag = None
            continue
        tag = t
        cur.setdefault(tag, []).append(line[3:].strip())
    if cur:
        recs.append(cur)
    # 多行的 AU 是一人一行，TI / AB 是一段话断成几行——_wos_rows 用空格把它们接回去
    return _wos_rows(recs)


def _parse_tsv_wos(text):
    lines = [l for l in text.splitlines() if l.strip()]
    head = [h.strip() for h in lines[0].split("\t")]
    recs = []
    for l in lines[1:]:
        vals = l.split("\t")
        d = {}
        for i, h in enumerate(head):
            if h and i < len(vals) and vals[i].strip():
                d[h] = [vals[i]]
        if "AU" in d:
            d["AU"] = [d["AU"][0].replace(";", "; ").replace(";  ", "; ")]
        recs.append(d)
    return _wos_rows(recs)


def _parse_scopus_csv(text):
    rows = list(csv.DictReader(io.StringIO(text)))
    out = []
    for r in rows:
        r = {(k or "").strip().lstrip("﻿"): (v or "") for k, v in r.items()}
        if not (r.get("Title") or r.get("DOI")):
            continue
        out.append(_record(
            "Scopus", title=r.get("Title"), doi=r.get("DOI"), year=r.get("Year"),
            journal=r.get("Source title"), authors=r.get("Authors"),
            type=(r.get("Document Type") or "").strip().lower().replace(" ", "-"),
            language=r.get("Language of Original Document"), cited_by=r.get("Cited by"),
            oa_url="", abstract=r.get("Abstract"),
            _alt_id=("scopus:" + r["EID"].strip()) if (r.get("EID") or "").strip() else ""))
    return out


def _parse_ris(text):
    recs, cur = [], {}
    tag = None
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  -\s?(.*)$", line)
        if m:
            tag, val = m.group(1), m.group(2).strip()
            if tag == "ER":
                if cur:
                    recs.append(cur)
                cur, tag = {}, None
                continue
            cur.setdefault(tag, []).append(val)
        elif line.strip() and tag in ("AB", "N2", "TI", "T1"):
            cur[tag][-1] += " " + line.strip()  # 有的导出把长摘要折成几行
    if cur:
        recs.append(cur)
    out = []
    for f in recs:
        g = lambda *ks: next((f[k][0] for k in ks if f.get(k) and f[k][0]), "")  # noqa: E731
        blob = " ".join(" ".join(v) for v in f.values()).lower()
        if "scopus" in (g("DB") + g("UR") + g("DP")).lower() or "scopus.com" in blob:
            src = "Scopus"
        elif g("AN").upper().startswith("WOS:") or "web of science" in (g("DB") + g("DP")).lower():
            src = "WoS"
        else:
            src = ""
        title = g("TI", "T1", "CT")
        if not (title or g("DO")):
            continue
        ty = {"JOUR": "article", "CONF": "proceedings-paper", "CPAPER": "proceedings-paper",
              "CHAP": "book-chapter", "BOOK": "book"}.get(g("TY").upper(), g("TY").lower())
        an = g("AN")
        alt = ("wos:" + an[4:]) if an.upper().startswith("WOS:") else (("scopus:" + an) if src == "Scopus" and an else "")
        r = _record(src or "RIS", title=title, doi=g("DO", "DI"), year=g("PY", "Y1", "DA"),
                    journal=g("T2", "JO", "JF", "SO", "JA", "T3"),
                    authors="; ".join(f.get("AU", []) or f.get("A1", [])), type=ty,
                    language=g("LA"), abstract=g("AB", "N2"), _alt_id=alt)
        r["_src_known"] = bool(src)
        out.append(r)
    return out


def sniff_export(path, text):
    """认格式。返回 (格式名, 解析函数)。"""
    head = text.lstrip("﻿")[:4000]
    first = head.splitlines()[0] if head.strip() else ""
    if re.match(r"^(FN |VR |PT [A-Z])", head) or re.search(r"(?m)^PT [JBSP]\s*$", head[:400]):
        return "WoS 纯文本", _parse_wos_plain
    if re.search(r"(?m)^TY  - ", head):
        return "RIS", _parse_ris
    cols = [c.strip().strip('"') for c in first.split("\t")]
    if "\t" in first and "PT" in cols and ("TI" in cols or "UT" in cols):
        return "WoS 制表符分隔", _parse_tsv_wos
    if "," in first and ("EID" in first or "Source title" in first) and "Title" in first:
        return "Scopus CSV", _parse_scopus_csv
    raise ImportSkip("认不出 %s 是什么格式。能读的：WoS 纯文本（savedrecs.txt）、WoS 制表符分隔、Scopus CSV、RIS。\n"
        "  BibTeX、Excel 读不了，请回数据库按上面四种之一重新导出（带摘要）。" % path)


def _better(a, b):
    """同一篇在两个来源里都有：留信息多的那条，空字段用另一条补上。"""
    keep, other = (a, b) if (a["has_abstract"] == "Y" or b["has_abstract"] != "Y") else (b, a)
    for k in ("doi", "year", "journal", "authors", "abstract", "language", "type", "oa_url"):
        if not keep.get(k) and other.get(k):
            keep[k] = other[k]
    keep["has_abstract"] = "Y" if keep.get("abstract") else "N"
    if keep.get("doi") and not str(keep.get("uid", "")).startswith("10."):
        keep["uid"] = keep["doi"]
    try:
        keep["cited_by"] = max(int(keep.get("cited_by") or 0), int(other.get("cited_by") or 0))
    except ValueError:
        pass
    return keep


def cmd_import(args):
    csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
    blocks = load_cfg(args.config)["blocks"] if args.config else []
    if args.config:
        cfg_sent = load_cfg(args.config).get("sentinels") or []
    else:
        cfg_sent = []

    src_rows, skipped = [], []         # [(来源, 文件, rows)]
    for p in args.inputs:
        if not os.path.exists(p):
            die("导入文件不存在：%s" % p)
        try:
            text = _read_text(p)
            fmt, fn = sniff_export(p, text)
        except ImportSkip as e:
            print("  !! 跳过 %s —— %s" % (os.path.basename(p), e))
            skipped.append(p)
            continue
        rows = fn(text)
        unknown = [r for r in rows if r.pop("_src_known", True) is False]
        if unknown:
            if args.source:
                for r in unknown:
                    r["found_via"] = "database:%s" % args.source
            else:
                print("  ! %s 是 RIS，认不出来自哪个数据库，先记成 database:RIS——"
                      "知道来源的话加 --source WoS 或 --source Scopus 重跑。" % os.path.basename(p))
        if not rows:
            print("  !! 跳过 %s —— 认作 %s，可一条记录也没读出来，检查导出时是不是选错了格式。" % (os.path.basename(p), fmt))
            skipped.append(p)
            continue
        src = collections.Counter(r["found_via"].split(":", 1)[1] for r in rows).most_common(1)[0][0]
        n_ab = sum(1 for r in rows if r["has_abstract"] == "Y")
        print("读入 %s：%s，%d 条（%s），带摘要 %d 条（%.0f%%）"
              % (os.path.basename(p), fmt, len(rows), src, n_ab, 100.0 * n_ab / len(rows)))
        if n_ab < 0.5 * len(rows):
            print("  !! 一半以上没有摘要——多半导出时没选带摘要的完整记录（WoS 选 Full Record，Scopus 勾 Abstract）。"
                  "没摘要的只能标 unclear，建议回数据库重新导出。")
        src_rows.append((src, p, rows))

    if not src_rows:
        die("给的导出文件一个都读不了（见上面）。请回数据库按 WoS 纯文本 / 制表符分隔、Scopus CSV、RIS 之一重新导出（带摘要）。")
    if skipped:
        print("  !! 跳过了 %d 个文件：%s。写进降级记录，收尾汇报提醒用户重导；别的照常往下。"
              % (len(skipped), "、".join(os.path.basename(x) for x in skipped)))

    for p in (args.also or []):
        if not os.path.exists(p):
            die("--also 文件不存在：%s" % p)
        rows = read_csv(p)
        for r in rows:
            r.setdefault("found_via", "")
            if not r["found_via"]:
                r["found_via"] = "database:OpenAlex"
        src = collections.Counter((r["found_via"].split(":", 1) + [""])[1] or r["found_via"]
                                  for r in rows).most_common(1)[0][0] if rows else "OpenAlex"
        print("并入 %s：%d 条（%s）" % (os.path.basename(p), len(rows), src))
        src_rows.append((src, p, rows))

    # 识别数按来源（去重前）
    ident = collections.OrderedDict()
    for src, p, rows in src_rows:
        ident.setdefault(src, [0, 0])
        ident[src][0] += len(rows)
        ident[src][1] += 1

    # 合并去重：DOI → 归一化题名；同一来源内的重复（分批导出重叠）和跨来源重复分开数
    by_key, order = {}, []
    dup_within = dup_cross = 0
    for src, p, rows in src_rows:
        for r in rows:
            if blocks:
                hay = ((r.get("title") or "") + " " + (r.get("abstract") or "")).lower()
                hits = [b.get("name", "块%d" % (i + 1)) for i, b in enumerate(blocks)
                        if any(term_re(clean_term(t)).search(hay) for t in b["terms"] if clean_term(t))]
                r["blocks_hit"], r["n_blocks_hit"] = "|".join(hits), len(hits)
            keys = [k for k in (norm_doi(r.get("doi")), norm_title(r.get("title"))) if k]
            hit = next((by_key[k] for k in keys if k in by_key), None)
            if hit is None:
                for k in keys:
                    by_key[k] = r
                order.append(r)
                continue
            if hit["found_via"] == r["found_via"]:
                dup_within += 1
            else:
                dup_cross += 1
            kept = _better(hit, r)
            if kept is not hit:   # 换成了信息更多的那条：把它放回原来的位置
                order[order.index(hit)] = kept
            for k in keys + [norm_doi(kept.get("doi")), norm_title(kept.get("title"))]:
                if k:
                    by_key[k] = kept
    rows = order
    write_out(rows, args.out, "（导入）")

    total = sum(v[0] for v in ident.values())
    n_ab = sum(1 for r in rows if r.get("has_abstract") == "Y")
    print("\nPRISMA · Identification（导入，按来源，去重前）：")
    for s, (n, nf) in ident.items():
        print("  %-10s %d 条（%d 个文件）" % (s, n, nf))
    print("  合计 %d 条 → 去重删除 %d 条（来源内重复 %d：多半是分批导出有重叠；跨来源重复 %d）→ 去重后待筛 %d 条"
          % (total, dup_within + dup_cross, dup_within, dup_cross, len(rows)))
    print("  摘要覆盖：%d/%d (%.0f%%)；无摘要的不得据题名排除。" % (n_ab, len(rows), 100.0 * n_ab / max(len(rows), 1)))
    print("  这些数直接抄进选择流程；检索式和检索日期以学员在数据库里实际用的为准，不要替学员编。")
    if not blocks:
        print("!! 没给 -c：blocks_hit 留空。后面 rank 一定要给 -c，不然排序退化。")

    sent = [norm_doi(x) for x in (args.sentinels or cfg_sent) if norm_doi(x)]
    if sent:
        have = {norm_doi(r.get("doi")) for r in rows}
        miss = [d for d in sent if d not in have]
        print("\n种子文献在导入结果里：%d/%d" % (len(sent) - len(miss), len(sent)))
        for d in miss:
            print("  ❌ %s 不在导入结果里（如实记进检索记录；导入模式下不改学员的检索式）" % d)
    return rows


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="系统综述检索执行器（OpenAlex / Europe PMC）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("probe", "recall", "fetch", "cite"):
        s = sub.add_parser(name)
        s.add_argument("-c", "--config", required=True)
        s.add_argument("-o", "--out", default="records")
        s.add_argument("--dois", nargs="*")
        s.add_argument("--dois-file")
        s.add_argument("--known-csv")
        s.add_argument("--min-blocks", type=int, default=2)
        s.add_argument("--cap", type=int, default=0,
                       help="只抓前 N 条（试跑用）。加了 cap 的结果不得用来算 PRISMA 数字")
        s.add_argument("--force", action="store_true")
    e = sub.add_parser("epmc")
    e.add_argument("-q", "--query", required=True)
    e.add_argument("-o", "--out", default="epmc")
    e.add_argument("--force", action="store_true")
    rk = sub.add_parser("rank", help="records.csv → 按相关性排序的筛选台账 + 截断出候选集")
    rk.add_argument("-i", "--inputs", nargs="+", required=True)
    rk.add_argument("-o", "--out", default="筛选决定.csv")
    rk.add_argument("-c", "--config", help="给了才能按词权排序（**强烈建议给**，不给相关性会差很多）")
    rk.add_argument("--shortlist", type=int, default=None,
                    help="截断线：前 N 条进入摘要筛选，其余标 not-screened-lowrank（默认 %d，0=不截断）"
                         % SHORTLIST)
    rk.add_argument("--overwrite", action="store_true", help="覆盖已有判定的台账（危险，先备份）")
    ex = sub.add_parser("expand", help="扩截断线：把 seq ≤ N 的 lowrank 记录放回待筛（include 不足时用）")
    ex.add_argument("-b", "--base", required=True)
    ex.add_argument("-n", type=int, required=True, help="新的截断线，如 600")
    mg = sub.add_parser("merge", help="合并分片筛选结果 + 收敛检查 + 报续跑位置")
    mg.add_argument("-b", "--base", required=True)
    mg.add_argument("-p", "--parts", nargs="+", required=True)
    mg.add_argument("--no-archive", action="store_true", help="合并后不把分片移进 _parts/")
    ad = sub.add_parser("add", help="手工补充文献进台账（书 / 书章 / 库外经典），found_via=manual")
    ad.add_argument("-b", "--base", required=True)
    ad.add_argument("--dois", nargs="*", help="有 DOI 的走 OpenAlex 取题录")
    ad.add_argument("--csv", help="手工题录 CSV，至少含 title 列（可含 doi/year/journal/publisher/oa_url）")
    ad.add_argument("--reason", help="补充理由，写进 found_via，如「Torraco 概念奠基专著」")
    im = sub.add_parser("import", help="读学员从 WoS / Scopus 导出的文件 → records.csv（合并去重，不连网）")
    im.add_argument("-i", "--inputs", nargs="+", required=True,
                    help="WoS 纯文本 / WoS 制表符分隔 / Scopus CSV / RIS，可多个（WoS 分批导出的全给上）")
    im.add_argument("-c", "--config", help="检索配置.json：给了才能算命中块数，并读 sentinels 查种子")
    im.add_argument("-o", "--out", default="records")
    im.add_argument("--also", nargs="*", help="一并合并的 records.csv（如 fetch 抓的 OpenAlex 结果），来源按它的 found_via 记")
    im.add_argument("--source", help="认不出来源的 RIS 记成哪个库，如 WoS / Scopus")
    im.add_argument("--sentinels", nargs="*", help="种子 DOI（不给就读配置里的 sentinels）")
    args = ap.parse_args()

    if not MAILTO and args.cmd in ("probe", "recall", "fetch", "cite", "epmc", "add"):
        sys.stderr.write("[oa_search] 提示：未设 OPENALEX_MAILTO（也没有 ~/.config/openalex/mailto），未进礼貌池，量大时可能限流。\n")
    if not API_KEY and args.cmd in ("fetch", "cite"):
        sys.stderr.write("[oa_search] 提示：没有 OpenAlex API key，翻页会被拒，只能抓第一页。%s。\n" % NO_KEY_MSG)
    if args.cmd == "epmc":
        cmd_epmc(args)
        return
    if args.cmd == "rank":
        cmd_rank(args)
        return
    if args.cmd == "expand":
        cmd_expand(args)
        return
    if args.cmd == "merge":
        cmd_merge(args)
        return
    if args.cmd == "add":
        cmd_add(args)
        return
    if args.cmd == "import":
        cmd_import(args)
        return
    cfg = load_cfg(args.config)
    {"probe": cmd_probe, "recall": cmd_recall, "fetch": cmd_fetch, "cite": cmd_cite}[args.cmd](cfg, args)


if __name__ == "__main__":
    main()
