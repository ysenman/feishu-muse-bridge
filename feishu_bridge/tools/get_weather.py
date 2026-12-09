#!/usr/bin/env python3
"""共用天气脚本（phase 2，D-F3-12，I-3）：快路径与 agent 共用的唯一天气入口。

来源：Open-Meteo（免 key、免注册、无额度；2026-12-07 在本 VM 实测可用）。
请求用 requests（默认读 HTTPS_PROXY 环境变量），不用裸 urllib；
单次调用超时 8 秒。城市转经纬度：先查内置常用城市表，查不到再调
Open-Meteo geocoding 接口。

用法：
    get_weather.py [--city <城市>]     # 默认上海；输出统一格式文本到 stdout
    get_weather.py --city 北京

退出码：0 成功；2 城市查不到；1 其它错误（网络/接口失败）。
输出格式（城市、日期、气温、天气状况、湿度/风速、出行提示；当天白天
预报 + 当前实况）：
    上海 · 2026-12-08（周二）
    实况：7°C，晴；湿度 62%，风速 10 km/h
    今日：最高 12°C / 最低 4°C，多云
    出行提示：天气晴朗，适宜出行；早晚温差大，注意添衣。
"""
import argparse
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT_SECS = 8
TZ = ZoneInfo("Asia/Shanghai")

# 常用城市内置经纬度表（省一次 geocoding 调用；表外城市走接口）。
# 坐标为约值（天气对 20 公里内的误差不敏感）。注意：Open-Meteo 的
# geocoding 对中文城市覆盖不全——扬州 2026-12-08 实测 0 条结果，
# 洛阳/大同/惠州等多同名结果且首条常是错的城市——所以常见地级市
# 尽量进表，不依赖接口排名。
CITY_COORDS = {
    "上海": (31.23, 121.47), "北京": (39.90, 116.41),
    "广州": (23.13, 113.26), "深圳": (22.54, 114.06),
    "杭州": (30.27, 120.15), "南京": (32.06, 118.80),
    "成都": (30.57, 104.07), "武汉": (30.59, 114.30),
    "西安": (34.34, 108.94), "重庆": (29.56, 106.55),
    "天津": (39.08, 117.20), "苏州": (31.30, 120.62),
    "长沙": (28.19, 112.98), "郑州": (34.75, 113.65),
    "济南": (36.65, 117.00), "青岛": (36.07, 120.38),
    "大连": (38.92, 121.62), "沈阳": (41.80, 123.43),
    "哈尔滨": (45.75, 126.63), "昆明": (25.04, 102.72),
    "福州": (26.08, 119.30), "厦门": (24.48, 118.09),
    "合肥": (31.86, 117.28), "南昌": (28.68, 115.85),
    "石家庄": (38.04, 114.51), "太原": (37.87, 112.55),
    "呼和浩特": (40.84, 111.75), "贵阳": (26.57, 106.71),
    "南宁": (22.84, 108.33), "海口": (20.02, 110.35),
    "兰州": (36.06, 103.82), "银川": (38.47, 106.27),
    "西宁": (36.62, 101.77), "乌鲁木齐": (43.83, 87.62),
    "拉萨": (29.65, 91.10), "台北": (25.03, 121.57),
    "香港": (22.32, 114.17), "澳门": (22.20, 113.55),
    # 第二批：常见地级市（geocoding 对这些名字多歧义或无结果）。
    "扬州": (32.39, 119.43), "洛阳": (34.62, 112.45),
    "大同": (40.08, 113.30), "惠州": (23.11, 114.42),
    "徐州": (34.20, 117.28), "无锡": (31.57, 120.30),
    "常州": (31.81, 119.97), "南通": (31.98, 120.89),
    "镇江": (32.20, 119.43), "嘉兴": (30.75, 120.76),
    "绍兴": (30.03, 120.58), "温州": (27.99, 120.70),
    "台州": (28.66, 121.42), "金华": (29.81, 119.60),
    "泉州": (24.87, 118.59), "漳州": (24.51, 117.65),
    "赣州": (25.83, 114.93), "宜春": (27.80, 114.42),
    "上饶": (28.45, 117.94), "淄博": (36.81, 118.05),
    "烟台": (37.46, 121.45), "潍坊": (36.71, 119.16),
    "临沂": (35.10, 118.36), "开封": (34.80, 114.35),
    "新乡": (35.30, 113.93), "焦作": (35.22, 113.24),
    "南阳": (32.99, 112.53), "荆州": (30.34, 112.24),
    "孝感": (30.92, 113.96), "黄冈": (30.45, 114.87),
    "株洲": (27.83, 113.13), "湘潭": (27.83, 112.94),
    "衡阳": (26.90, 112.57), "岳阳": (29.37, 113.13),
    "常德": (29.03, 111.70), "韶关": (24.81, 113.60),
    "汕头": (23.35, 116.68), "佛山": (23.02, 113.12),
    "江门": (22.58, 113.08), "湛江": (21.27, 110.36),
    "茂名": (21.66, 110.93), "肇庆": (23.05, 112.47),
    "梅州": (24.29, 116.12), "柳州": (24.33, 109.43),
    "桂林": (25.27, 110.29), "北海": (21.48, 109.12),
    "绵阳": (31.47, 104.68), "宜宾": (28.75, 104.64),
    "遵义": (27.73, 106.93), "曲靖": (25.49, 103.80),
}

# WMO weather_code → 中文天气现象。
WEATHER_CODE = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
    56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "阵雨", 82: "阵雨",
    85: "阵雪", 86: "阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "雷阵雨伴冰雹",
}

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


class UnknownCityError(ValueError):
    """城市查不到（geocoding 无结果）。"""


class WeatherError(RuntimeError):
    """网络或接口失败。"""


def resolve_coords(city):
    """城市名 → (latitude, longitude)。

    先查内置表；表外城市调 geocoding（count=5），恰好 1 条结果才用：
    0 条（查不到，如扬州在接口里无结果）或多条（同名歧义，如“火星”
    对应 3 个村、“洛阳”对应 5 个地方）都抛 UnknownCityError，
    由快路径回落 agent 追问/纠正，不拿错城市的天气回复。
    """
    if city in CITY_COORDS:
        return CITY_COORDS[city]
    try:
        resp = requests.get(
            GEOCODING_URL,
            params={"name": city, "count": 5, "language": "zh",
                    "format": "json"},
            timeout=TIMEOUT_SECS,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        raise WeatherError(f"geocoding 请求失败：{e}")
    results = (data or {}).get("results") or []
    if not results:
        raise UnknownCityError(f"查不到城市：{city}")
    if len(results) > 1:
        raise UnknownCityError(
            f"城市名有歧义：{city}（{len(results)} 个同名地点）")
    return results[0]["latitude"], results[0]["longitude"]


def fetch_weather(lat, lon):
    """调 forecast 接口，返回 (current, daily) 两段原始数据。"""
    try:
        resp = requests.get(
            FORECAST_URL,
            params={
                "latitude": lat, "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,"
                           "weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,"
                         "temperature_2m_min",
                "timezone": "Asia/Shanghai", "forecast_days": 1,
            },
            timeout=TIMEOUT_SECS,
        )
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        raise WeatherError(f"forecast 请求失败：{e}")


def build_tip(code, temp_max, temp_min):
    """按天气现象与气温给一句话出行提示。"""
    tips = []
    if code in (61, 63, 65, 66, 67, 80, 81, 82):
        tips.append("有雨，出门带伞")
    elif code in (71, 73, 75, 77, 85, 86):
        tips.append("有雪，注意路面湿滑、添衣保暖")
    elif code in (95, 96, 99):
        tips.append("雷阵雨，尽量避免户外活动")
    elif code in (45, 48):
        tips.append("有雾，能见度低，开车注意安全")
    elif code == 0:
        tips.append("天气晴朗，适宜出行")
    if temp_max is not None and temp_max >= 35:
        tips.append("高温，注意防暑补水")
    if temp_min is not None and temp_min <= 0:
        tips.append("气温在零度以下，注意防寒")
    elif temp_max is not None and temp_min is not None \
            and temp_max - temp_min >= 10:
        tips.append("早晚温差大，注意添衣")
    return "；".join(tips) if tips else "天气平稳，正常出行。"


def format_weather(city, data):
    """原始 forecast 数据 → 统一格式文本。"""
    current = data.get("current") or {}
    daily = data.get("daily") or {}
    now = datetime.now(TZ)
    code = current.get("weather_code")
    condition = WEATHER_CODE.get(code, "未知")
    temp = current.get("temperature_2m")
    humidity = current.get("relative_humidity_2m")
    wind = current.get("wind_speed_10m")
    daily_codes = daily.get("weather_code") or []
    daily_max = (daily.get("temperature_2m_max") or [None])[0]
    daily_min = (daily.get("temperature_2m_min") or [None])[0]
    daily_condition = WEATHER_CODE.get(
        daily_codes[0] if daily_codes else None, condition)
    tip = build_tip(code, daily_max, daily_min)
    lines = [
        f"{city} · {now.strftime('%Y-%m-%d')}（{WEEKDAYS[now.weekday()]}）",
        f"实况：{temp}°C，{condition}；湿度 {humidity}%，风速 {wind} km/h",
        f"今日：最高 {daily_max}°C / 最低 {daily_min}°C，{daily_condition}",
        f"出行提示：{tip}",
    ]
    return "\n".join(lines)


def get_weather(city="上海"):
    """查天气并返回统一格式文本。城市查不到抛 UnknownCityError。"""
    city = (city or "").strip() or "上海"
    lat, lon = resolve_coords(city)
    data = fetch_weather(lat, lon)
    return format_weather(city, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", default="上海", help="城市名（默认上海）")
    args = parser.parse_args()
    try:
        print(get_weather(args.city))
    except UnknownCityError as e:
        print(f"查不到城市：{args.city}", file=sys.stderr)
        return 2
    except WeatherError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
