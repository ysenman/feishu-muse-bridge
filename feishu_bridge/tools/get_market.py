#!/usr/bin/env python3
"""共用大盘脚本（phase 2，P4 已知缺口补齐）：快路径与 agent 共用的唯一大盘入口。

来源：biga.uioner.com（用户唯一的股票数据接口；2026-12-02 已核实
可用接口，2026-12-08 对照其公开前端 bundle 核对过字段名）。
流程与晨报/异动提醒同一套：先用 refresh cookie 换 access token，
再调 overview / market-pulse / dark-flow / limit-board / market-flow /
broad-etf 六个接口；不编造数字，取不到的段写“未取到”。

凭证：只从环境变量 BIGA_REFRESH_COOKIE 读 refresh cookie（与桥的
.env 同一保管方式：放进 .env，mode 600；不要贴在聊天里、不要写进
代码或日志）。换到的 access token 只活在本次进程内存里，不落盘；
服务端如轮换了 refresh cookie，本脚本不保存新值（与晨报任务一致，
下次仍用 .env 里的那枚）。

请求用 requests（默认读 HTTPS_PROXY 环境变量），不用裸 urllib；
单次调用超时 8 秒（与 get_weather.py 同款）。

用法：
    BIGA_REFRESH_COOKIE=<cookie> get_market.py   # 输出统一格式文本到 stdout

退出码：0 成功；2 未设置 BIGA_REFRESH_COOKIE；1 其它错误（刷新失败/
核心接口失败）。输出格式（日期、来源、情绪、涨跌、涨停、成交额、
指数、梯队、暗盘、国家队 ETF）：
    A股大盘 · 2026-12-08（周二） · 来源 biga
    情绪：36（偏冷防御）
    涨跌：上涨 1,556 家 / 下跌 3,886 家（个股中位数 -1.6%）
    涨停 61 家 / 跌停 59 家；封板率 55.7%，炸板 43 家
    成交：1.58 万亿
    指数：上证 -0.50% / 深成 -0.95% / 创业板 -2.25%
    涨停梯队：最高 4 连板 2 只（华映科技、格尔软件），3 连板 3 只
    暗盘：潜伏吸筹 105 只、双向流入 111 只、潜伏派发 22 只；暗盘净额 -15.07 亿
    主力资金净买 209.83 亿；国家队 ETF 净买 +16.28 亿（7/12 净买），信号“疑似大批量扫货”

口径说明：情绪/涨跌/涨停数取 market-pulse（与晨报、异动提醒一致；
overview 的涨停口径不同，2026-12-07 实测 market-pulse 61/59、
overview 53/48）；指数取 overview；封板率/炸板/梯队取 limit-board；
暗盘取 dark-flow；主力与国家队 ETF 取 market-flow（broad-etf 作备用）。
"""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

BASE = "https://biga.uioner.com"
API = BASE + "/api"
TIMEOUT_SECS = 8
TZ = ZoneInfo("Asia/Shanghai")

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 主力指数：按名字里的关键字匹配（overview indices 的 name 字段，
# 如“深证成指”），显示时用简写（深成）。
INDEX_KEYS = [("上证", "上证"), ("深证", "深成"), ("创业板", "创业板"),
              ("科创", "科创"), ("北证", "北证")]


class MissingCredentialError(RuntimeError):
    """未设置 BIGA_REFRESH_COOKIE。"""


class MarketError(RuntimeError):
    """刷新失败或接口失败。"""


def _pick(obj, *names):
    """按 camelCase / snake_case 两个写法取第一个非空值。"""
    if not isinstance(obj, dict):
        return None
    for name in names:
        value = obj.get(name)
        if value is not None and value != "":
            return value
    return None


def _num(value):
    """转成 float，非法值返回 None（不编造、不崩溃）。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value):
    number = _num(value)
    return int(number) if number is not None else None


def _fmt_count(value):
    number = _int(value)
    return f"{number:,}" if number is not None else "未取到"


def _fmt_yi(value):
    """亿元 → “X.XX 万亿”（≥1 万亿）或 “X 亿”；带正负号由调用方处理。"""
    number = _num(value)
    if number is None:
        return "未取到"
    if abs(number) >= 10000:
        return f"{number / 10000:.2f} 万亿".replace("-0.00", "0.00")
    return f"{number:.2f} 亿" if number % 1 else f"{int(number)} 亿"


def _fmt_signed_yi(value):
    number = _num(value)
    if number is None:
        return "未取到"
    return f"+{number:.2f} 亿" if number >= 0 else f"{number:.2f} 亿"


def _fmt_pct(value):
    number = _num(value)
    if number is None:
        return "未取到"
    return f"{number:+.2f}%"


def _fmt_rate(value):
    """比率（如封板率）：不带正负号，保留 1 位小数。"""
    number = _num(value)
    if number is None:
        return "未取到"
    return f"{number:.1f}%"


def _unwrap(payload):
    """market-flow / broad-etf 可能包一层 data（summary 为空时才拆）。"""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict) and payload.get("summary") is None:
            return data
    return payload


def refresh_access_token(cookie):
    """POST /api/auth/refresh（cookie 认证）→ access token 字符串。

    只认 {authenticated: true, token: "..."}；否则抛 MarketError。
    """
    try:
        resp = requests.post(
            f"{API}/auth/refresh",
            cookies={"astock_rt": cookie},
            headers={
                "Accept": "application/json",
                "Referer": f"{BASE}/",
                "Origin": BASE,
            },
            timeout=TIMEOUT_SECS,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        raise MarketError(f"biga 刷新请求失败：{e}")
    if not isinstance(data, dict) or data.get("authenticated") is not True:
        raise MarketError("biga 刷新失败：未认证（refresh cookie 可能已失效）")
    token = data.get("token")
    if not isinstance(token, str) or not token:
        raise MarketError("biga 刷新失败：响应里没有 access token")
    return token


def _get(session, token, path, params=None):
    try:
        resp = session.get(
            f"{API}{path}",
            params=params,
            headers={"Accept": "application/json",
                     "Authorization": f"Bearer {token}"},
            timeout=TIMEOUT_SECS,
        )
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        raise MarketError(f"biga 接口 {path} 请求失败：{e}")


def fetch_all(token):
    """取六个接口。market-pulse 是核心，失败直接抛；其余失败记 None，
    格式化时对应段写“未取到”，不让一个接口拖垮整条回复。"""
    session = requests.Session()
    pulse = _get(session, token, "/market-pulse")
    fetched = {"pulse": pulse}
    for key, path, params in [
        ("overview", "/overview", None),
        ("dark", "/dark-flow", {"limit": 5}),
        ("limit", "/limit-board", None),
        ("flow", "/market-flow", None),
        ("etf", "/broad-etf", None),
    ]:
        try:
            fetched[key] = _get(session, token, path, params)
        except MarketError:
            fetched[key] = None
    return fetched


def _parse_date(fetched):
    """数据日期：优先 market-pulse 的 updatedAt，其次 overview。"""
    for key in ("pulse", "overview"):
        payload = fetched.get(key) or {}
        raw = _pick(payload, "updatedAt", "updated_at")
        if isinstance(raw, str) and raw:
            try:
                moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return moment.astimezone(TZ)
            except ValueError:
                pass
    return datetime.now(TZ)


def _indices_text(overview):
    """overview indices → “上证 -0.50% / 深成 -0.95% / 创业板 -2.25%”。"""
    if not isinstance(overview, dict):
        return "未取到"
    rows = overview.get("indices") or []
    picked = []
    for match, display in INDEX_KEYS:
        for row in rows:
            if isinstance(row, dict) and match in str(row.get("name") or ""):
                picked.append((display, row))
                break
    if not picked:
        picked = [(str(r.get("name") or "?"), r) for r in rows[:3]]
    if not picked:
        return "未取到"
    parts = []
    for key, row in picked:
        pct = _fmt_pct(_pick(row, "changePct", "change_pct"))
        parts.append(f"{key} {pct}")
    return " / ".join(parts)


def _ladder_text(limit):
    """limit-board ladder → “最高 4 连板 2 只（A、B），3 连板 3 只”。"""
    if not isinstance(limit, dict):
        return "未取到"
    ladder = limit.get("ladder") or []
    rows = [r for r in ladder if isinstance(r, dict)]
    if not rows:
        return "未取到"
    rows.sort(key=lambda r: _int(r.get("streak")) or 0, reverse=True)
    parts = []
    for index, row in enumerate(rows[:2]):
        streak = _int(row.get("streak")) or 0
        count = _int(row.get("count"))
        count_text = f"{count} 只" if count is not None else "只数未取到"
        if index == 0:
            names = [s.get("name") for s in (row.get("stocks") or [])
                     if isinstance(s, dict) and s.get("name")][:3]
            suffix = f"（{'、'.join(names)}）" if names else ""
            parts.append(f"最高 {streak} 连板 {count_text}{suffix}")
        else:
            parts.append(f"{streak} 连板 {count_text}")
    return "，".join(parts)


def _etf_text(flow, etf):
    """国家队 ETF：优先 market-flow（etfNetBuyYi / etfNetBuyCount /
    trackedCount + nationalTeamSignal.label），broad-etf 作备用。"""
    summary = {}
    signal_label = None
    if isinstance(flow, dict):
        flow = _unwrap(flow)
        summary = flow.get("summary") or {}
        signal = _pick(flow, "nationalTeamSignal", "national_team_signal")
        if isinstance(signal, dict):
            signal_label = _pick(signal, "label")
    net = _num(_pick(summary, "etfNetBuyYi", "etf_net_buy_yi"))
    net_count = _int(_pick(summary, "etfNetBuyCount", "etf_net_buy_count"))
    tracked = _int(_pick(summary, "trackedCount", "tracked_count"))
    if net is None and isinstance(etf, dict):
        etf = _unwrap(etf)
        etf_summary = etf.get("summary") or {}
        net = _num(_pick(etf_summary, "totalNetBuyYi", "total_net_buy_yi"))
        net_count = _int(_pick(etf_summary, "buyGroups", "buy_groups"))
        tracked = _int(_pick(etf_summary, "trackedEtfCount",
                             "tracked_etf_count"))
        if signal_label is None:
            signal_label = _pick(etf_summary, "behaviorLabel",
                                 "behavior_label")
    if net is None:
        return "未取到"
    count_text = ""
    if net_count is not None and tracked is not None:
        count_text = f"（{net_count}/{tracked} 净买）"
    elif tracked is not None:
        count_text = f"（共 {tracked} 只）"
    label_text = f"，信号“{signal_label}”" if signal_label else ""
    return f"国家队 ETF 净买 {_fmt_signed_yi(net)}{count_text}{label_text}"


def format_market(fetched):
    """六个接口的原始数据 → 统一格式文本。缺失的段写“未取到”。"""
    pulse = fetched.get("pulse") or {}
    sentiment = pulse.get("sentiment") or {}
    overview = fetched.get("overview") or {}
    dark = fetched.get("dark") or {}
    limit = fetched.get("limit") or {}
    flow = fetched.get("flow") or {}
    etf = fetched.get("etf") or {}

    moment = _parse_date(fetched)
    date_text = (f"{moment.strftime('%Y-%m-%d')}"
                 f"（{WEEKDAYS[moment.weekday()]}）")

    score = _int(_pick(sentiment, "score"))
    score_text = str(score) if score is not None else "未取到"
    label = _pick(sentiment, "label")
    mood = f"{score_text}（{label}）" if label else score_text

    up = _fmt_count(_pick(sentiment, "upCount", "up_count"))
    down = _fmt_count(_pick(sentiment, "downCount", "down_count"))
    median = _fmt_pct(_pick(sentiment, "medianChangePct",
                            "median_change_pct"))
    median_text = f"（个股中位数 {median}）" if median != "未取到" else ""

    limit_up = _fmt_count(_pick(sentiment, "limitUpCount", "limit_up_count"))
    limit_down = _fmt_count(_pick(sentiment, "limitDownCount",
                                 "limit_down_count"))
    limit_summary = limit.get("summary") or {}
    seal = _fmt_rate(_pick(limit_summary, "sealRatePct", "seal_rate_pct"))
    broken = _fmt_count(_pick(limit_summary, "brokenCount", "broken_count"))
    seal_text = (f"；封板率 {seal}，炸板 {broken} 家"
                 if seal != "未取到" or broken != "未取到" else "")

    amount = _fmt_yi(_pick(sentiment, "totalAmountYi", "total_amount_yi"))

    dark_summary = _pick(dark, "marketSummary", "market_summary") or {}
    stealth_up = _fmt_count(_pick(dark_summary, "stealthAccumulateCount",
                                  "stealth_accumulate_count"))
    dual = _fmt_count(_pick(dark_summary, "dualInflowCount",
                            "dual_inflow_count"))
    stealth_down = _fmt_count(_pick(dark_summary, "stealthDistributeCount",
                                    "stealth_distribute_count"))
    dark_net = _fmt_signed_yi(_pick(dark_summary, "totalDarkNetYi",
                                    "total_dark_net_yi"))
    dark_text = (f"潜伏吸筹 {stealth_up} 只、双向流入 {dual} 只、"
                 f"潜伏派发 {stealth_down} 只；暗盘净额 {dark_net}")

    flow_summary = {}
    if isinstance(flow, dict):
        flow_summary = (_unwrap(flow).get("summary") or {})
    main_net = _fmt_signed_yi(_pick(flow_summary, "netBuyYi", "net_buy_yi"))

    lines = [
        f"A股大盘 · {date_text} · 来源 biga",
        f"情绪：{mood}",
        f"涨跌：上涨 {up} 家 / 下跌 {down} 家{median_text}",
        f"涨停 {limit_up} 家 / 跌停 {limit_down} 家{seal_text}",
        f"成交：{amount}",
        f"指数：{_indices_text(overview)}",
        f"涨停梯队：{_ladder_text(limit)}",
        f"暗盘：{dark_text}",
        f"主力资金净买 {main_net}；{_etf_text(flow, etf)}",
    ]
    return "\n".join(lines)


def get_market(cookie=None):
    """刷新 + 取数 + 格式化，返回统一格式文本。"""
    cookie = (cookie or os.environ.get("BIGA_REFRESH_COOKIE") or "").strip()
    if not cookie:
        raise MissingCredentialError(
            "未设置 BIGA_REFRESH_COOKIE（refresh cookie 在桥的 .env 里）")
    token = refresh_access_token(cookie)
    fetched = fetch_all(token)
    return format_market(fetched)


def main():
    try:
        print(get_market())
    except MissingCredentialError as e:
        print(str(e), file=sys.stderr)
        return 2
    except MarketError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
