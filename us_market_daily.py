import os
import sys
import time
import unicodedata

import requests
import yfinance as yf
import pandas as pd
import pandas_market_calendars as mcal

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ============================================================
# 配置
# ============================================================

# code: (完整名称, 表格简写)
INDEXES = {
    "^IXIC": ("纳斯达克综合指数", "纳指综合"),
    "^NDX": ("纳斯达克100", "纳指100"),
    "^GSPC": ("标普500", "标普500"),
    "^DJI": ("道琼斯工业指数", "道指"),
    "^SOX": ("费城半导体指数", "费半"),
    "^RUT": ("罗素2000", "罗素2000"),
    "^VIX": ("VIX恐慌指数", "VIX"),
    "CL=F": ("WTI原油期货", "原油"),
    "GC=F": ("COMEX黄金期货", "黄金"),
}

# 需要展示的期货品种（想加布伦特原油就加 "BZ=F": ("布伦特原油期货", "布伦特")）
FUTURES = {
    "NQ=F": ("纳斯达克100期货", "纳指100期货"),
    "GC=F": ("COMEX黄金期货", "黄金"),
    "CL=F": ("WTI原油期货", "WTI原油"),
}

WEBHOOK = os.environ.get("WEWORK_WEBHOOK")

DRY_RUN = ("--dry-run" in sys.argv) or os.environ.get("DRY_RUN") == "1"

BJ_TZ = ZoneInfo("Asia/Shanghai")
UTC_TZ = ZoneInfo("UTC")


# ============================================================
# 文本表格工具（按东亚字符宽度对齐）
# ============================================================

def disp_width(text):
    width = 0
    for ch in str(text):
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def pad(text, width, align="left"):
    text = str(text)
    space = max(0, width - disp_width(text))

    if align == "right":
        return " " * space + text

    if align == "center":
        left = space // 2
        return " " * left + text + " " * (space - left)

    return text + " " * space


def render_rows(rows, aligns=None, gap=2, header=None):
    """输出按显示宽度对齐的纯文本列。
    不给 header 就没有表头，纯粹为了省行数和字数。"""

    if not rows:
        return []

    aligns = aligns or ["left"] * len(rows[0])
    column_count = len(rows[0])

    all_rows = ([header] if header else []) + rows

    widths = [
        max(disp_width(row[i]) for row in all_rows)
        for i in range(column_count)
    ]

    lines = []

    if header:
        lines.append(
            (" " * gap).join(
                pad(header[i], widths[i], "left")
                for i in range(column_count)
            ).rstrip()
        )

    for row in rows:
        parts = [
            pad(row[i], widths[i], aligns[i])
            for i in range(column_count)
        ]
        lines.append((" " * gap).join(parts).rstrip())

    return lines


def fmt_price(value):
    if value is None:
        return "-"
    return f"{value:,.2f}"


def fmt_pct(value):
    if value is None:
        return "-"
    return f"{value:+.2f}%"


# ============================================================
# 获取最近一个已完成的美国交易日
# ============================================================

def get_target_trading_date():
    now_utc = datetime.now(UTC_TZ)
    us_now = now_utc.astimezone(
        ZoneInfo("America/New_York")
    )
    us_date = us_now.date()
    calendar = mcal.get_calendar("NASDAQ")

    schedule = calendar.schedule(
        start_date=us_date - timedelta(days=10),
        end_date=us_date
    )

    if schedule.empty:
        return None

    completed = schedule[
        schedule["market_close"] < pd.Timestamp.now(tz="UTC")
    ]

    if completed.empty:
        return None

    return completed.index[-1].date()


# ============================================================
# 获取美国指数指定交易日收盘行情
# ============================================================

def get_market_data(code, name, short_name, target_date):
    for attempt in range(3):
        try:
            start_date = target_date - timedelta(days=10)
            end_date = target_date + timedelta(days=1)

            df = yf.Ticker(code).history(
                start=start_date.isoformat(),
                end=end_date.isoformat(),
                interval="1d",
                auto_adjust=False
            )

            if df is None or df.empty:
                raise ValueError("行情为空")

            df = df.dropna(subset=["Close"])

            df = df[
                df.index.date <= target_date
            ]

            if df.empty:
                raise ValueError("没有目标交易日行情")

            actual_date = df.index[-1].date()

            if actual_date != target_date:
                raise ValueError(
                    f"目标日期 {target_date}，"
                    f"实际最新数据 {actual_date}"
                )

            if len(df) < 2:
                raise ValueError("缺少前一交易日数据")

            latest = df.iloc[-1]
            previous = df.iloc[-2]

            close = float(latest["Close"])
            prev_close = float(previous["Close"])

            if prev_close == 0:
                raise ValueError("前一交易日收盘价为0")

            return {
                "name": name,
                "short": short_name,
                "date": actual_date.strftime("%Y-%m-%d"),
                "close": close,
                "change": close - prev_close,
                "pct": (close / prev_close - 1) * 100
            }

        except Exception as e:
            print(
                f"{name} 第{attempt + 1}次获取失败：{e}"
            )
            time.sleep(3)

    return None


# ============================================================
# 获取期货最新行情（5分钟级）
# ============================================================

def get_futures(code, name, short_name, target_date):
    for attempt in range(3):
        try:
            ticker = yf.Ticker(code)

            # 获取最近5天的5分钟行情
            df = ticker.history(
                period="5d",
                interval="5m",
                prepost=True,
                auto_adjust=False
            )

            if df is None or df.empty:
                raise ValueError("期货5分钟行情为空")

            df = df.dropna(subset=["Close"])

            if df.empty:
                raise ValueError("没有有效期货报价")

            latest = df.iloc[-1]

            latest_price = float(latest["Close"])

            quote_time = df.index[-1]

            if quote_time.tzinfo is None:
                quote_time = quote_time.tz_localize("UTC")

            quote_time_bj = quote_time.tz_convert(BJ_TZ)

            # 最近24小时行情区间高低
            cutoff = df.index[-1] - pd.Timedelta(hours=24)

            recent = df[df.index >= cutoff]

            high_price = float(recent["High"].max())
            low_price = float(recent["Low"].min())

            # 获取期货日线，寻找目标美股交易日收盘参考价
            daily = ticker.history(
                period="15d",
                interval="1d",
                auto_adjust=False
            )

            daily = daily.dropna(subset=["Close"])

            reference = daily[
                daily.index.date <= target_date
            ]

            reference_close = None
            reference_date = None

            if not reference.empty:

                reference_close = float(
                    reference.iloc[-1]["Close"]
                )

                reference_date = (
                    reference.index[-1].date().strftime("%Y-%m-%d")
                )

            pct = None
            high_pct = None
            low_pct = None

            if (
                reference_close is not None
                and reference_close != 0
            ):
                # 最新价相对参考收盘价
                pct = (latest_price / reference_close - 1) * 100

                # 24小时最高/最低，同样相对参考收盘价
                high_pct = (high_price / reference_close - 1) * 100
                low_pct = (low_price / reference_close - 1) * 100

            # 报价距离当前时间
            now_utc = datetime.now(UTC_TZ)

            quote_time_utc = quote_time.to_pydatetime()

            if quote_time_utc.tzinfo is None:
                quote_time_utc = quote_time_utc.replace(
                    tzinfo=UTC_TZ
                )

            quote_age = now_utc - quote_time_utc

            quote_age_minutes = max(
                0,
                int(quote_age.total_seconds() / 60)
            )

            return {
                "code": code,
                "name": name,
                "short": short_name,
                "price": latest_price,
                "pct": pct,
                "high": high_price,
                "low": low_price,
                "high_pct": high_pct,
                "low_pct": low_pct,
                "quote_time": quote_time_bj.strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "quote_clock": quote_time_bj.strftime("%H:%M"),
                "quote_date": quote_time_bj.strftime("%Y-%m-%d"),
                "quote_age_minutes": quote_age_minutes,
                "reference_date": reference_date
            }

        except Exception as e:
            print(
                f"{name} 第{attempt + 1}次获取失败：{e}"
            )

            time.sleep(3)

    return None


# ============================================================
# VIX风险等级判断
# ============================================================

def get_vix_risk(vix):
    if not vix:
        return {
            "level": "数据缺失",
            "description": "无法获取VIX数据。",
            "alert": False
        }

    value = vix["close"]
    pct = vix["pct"]

    if value >= 30:
        level = "极高风险"
        description = "VIX超过30，市场恐慌程度较高。"

    elif value >= 25:
        level = "高风险"
        description = "VIX超过25，市场避险情绪明显升温。"

    elif value >= 20:
        level = "风险升温"
        description = "VIX超过20，市场波动预期增加。"

    elif value >= 15:
        level = "正常波动"
        description = "VIX处于常见波动区间。"

    else:
        level = "低波动"
        description = "VIX低于15，市场波动预期相对较低。"

    alert = False

    if pct >= 20:
        description += (
            " VIX单日上涨超过20%，"
            "恐慌情绪快速升温。"
        )

        alert = True

    elif value >= 25:
        alert = True

    return {
        "level": level,
        "description": description,
        "alert": alert
    }


# ============================================================
# VIX + 纳指100 + 纳指期货综合分析
# ============================================================

def get_market_risk_analysis(vix, ndx, nq):
    if not vix or not ndx or not nq:
        return "", (
            "行情数据不完整，"
            "暂时无法进行综合风险分析。"
        )

    vix_pct = vix["pct"]
    ndx_pct = ndx["pct"]
    nq_pct = nq["pct"]

    if nq_pct is None:
        return "", (
            "纳指期货缺少有效参考收盘价，"
            "暂时无法进行三项联动分析。"
        )

    if vix_pct >= 20:
        vix_trend = "VIX单日快速上涨，避险需求明显增加。"

    elif vix_pct > 0:
        vix_trend = "VIX上涨，市场波动预期有所增加。"

    else:
        vix_trend = "VIX下降，市场波动预期有所缓和。"

    if (
        ndx_pct < 0
        and vix_pct > 0
        and nq_pct < 0
    ):

        conclusion = (
            "隔夜纳指下跌、VIX上涨，"
            "早盘期货继续走弱，风险压力仍在延续。"
        )

    elif (
        ndx_pct < 0
        and vix_pct > 0
        and nq_pct > 0
    ):

        conclusion = (
            "隔夜纳指下跌、VIX上涨，"
            "但早盘期货转涨，出现短线修复迹象，"
            "尚不能确认趋势反转。"
        )

    elif (
        ndx_pct > 0
        and vix_pct < 0
        and nq_pct > 0
    ):

        conclusion = (
            "隔夜纳指上涨、VIX下降，"
            "早盘期货继续走强，市场风险偏好有所改善。"
        )

    elif (
        ndx_pct > 0
        and vix_pct > 0
    ):

        conclusion = (
            "纳指上涨但VIX也上涨，市场存在分歧，"
            "需要关注潜在避险需求。"
        )

    elif (
        ndx_pct < 0
        and vix_pct < 0
    ):

        conclusion = (
            "纳指下跌但VIX下降，"
            "恐慌情绪没有同步升温，"
            "暂不属于典型恐慌性抛售组合。"
        )

    else:

        conclusion = (
            "纳指、VIX和期货走势没有形成明确一致信号，"
            "建议继续观察。"
        )

    return vix_trend, conclusion


# ============================================================
# 原油 + 黄金点评
# ============================================================

def get_commodity_comment(oil, gold):
    """根据原油、黄金隔夜涨跌给出避险/通胀点评。

    oil/gold 为指数表里的 dict（含 close、pct），可能为 None。
    大幅异动阈值：单日涨跌幅超过 ±3%。
    """
    if not oil and not gold:
        return ""

    parts = []

    # 组合点评（看方向，不看幅度）
    if oil and gold:
        if oil["pct"] > 0 and gold["pct"] > 0:
            parts.append(
                "原油与黄金同涨，避险+通胀/供给双重升温，"
                "典型 Risk-off，风险压力显著。"
            )
        elif oil["pct"] > 0 and gold["pct"] < 0:
            parts.append(
                "原油涨、黄金跌，通胀/供给担忧主导，"
                "黄金未受益，关注后续传导。"
            )
        elif oil["pct"] < 0 and gold["pct"] > 0:
            parts.append(
                "原油跌、黄金涨，纯避险情绪，"
                "资金从风险资产转向黄金。"
            )
        else:
            parts.append(
                "原油与黄金同跌，风险偏好改善，避险退潮。"
            )
    elif gold:
        trend = "上涨" if gold["pct"] > 0 else "下跌"
        parts.append(f"黄金{trend}，避险情绪{'升温' if gold['pct'] > 0 else '缓和'}。")
    elif oil:
        trend = "上涨" if oil["pct"] > 0 else "下跌"
        parts.append(f"原油{trend}，{'供给/通胀压力上升' if oil['pct'] > 0 else '需求担忧或风险资产联动走弱'}。")

    # 大幅异动单独提示（±3%）
    if gold and abs(gold["pct"]) >= 3:
        parts.append(
            f"黄金单日{'大涨' if gold['pct'] > 0 else '大跌'}"
            f"{fmt_pct(gold['pct'])}，波动异常，需重点关注。"
        )

    if oil and abs(oil["pct"]) >= 3:
        parts.append(
            f"原油单日{'大涨' if oil['pct'] > 0 else '大跌'}"
            f"{fmt_pct(oil['pct'])}，关注地缘/供需冲击。"
        )

    return " ".join(parts)


# ============================================================
# 企业微信推送
# ============================================================

def send_wechat(content):
    if not WEBHOOK:
        raise RuntimeError("没有配置WEWORK_WEBHOOK")

    payload = {
        "msgtype": "markdown",
        "markdown": {
            "content": content
        }
    }

    response = requests.post(
        WEBHOOK,
        json=payload,
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if result.get("errcode") != 0:
        raise RuntimeError(
            f"企业微信推送失败：{result}"
        )


# ============================================================
# 主程序
# ============================================================

def main():
    now = datetime.now(BJ_TZ)
    # 北京时间周末不推送
    if now.weekday() in (5, 6):
        print("北京时间周末，不执行日报。")
        return

    # 获取最近一个已完成的美国交易日
    target_date = get_target_trading_date()

    if target_date is None:
        print("没有找到最近已完成的美国交易日。")
        return

    print(f"指数目标交易日：{target_date}")

    # 获取美国指数
    results = []
    failed = []

    for code, (name, short_name) in INDEXES.items():
        data = get_market_data(
            code,
            name,
            short_name,
            target_date
        )

        if data:
            results.append(data)
            print(name, data)

        else:
            failed.append(name)

    if not results:
        raise RuntimeError("全部美国指数获取失败")

    # 获取期货行情
    futures_list = []
    futures_failed = []

    for code, (name, short_name) in FUTURES.items():
        data = get_futures(
            code,
            name,
            short_name,
            target_date
        )

        if data:
            futures_list.append(data)
            print(name, data)

        else:
            futures_failed.append(name)

    # 建立指数查询表
    lookup = {
        item["name"]: item
        for item in results
    }

    tech = lookup.get("纳斯达克综合指数")
    ndx = lookup.get("纳斯达克100")
    sp = lookup.get("标普500")
    vix = lookup.get("VIX恐慌指数")
    oil = lookup.get("WTI原油期货")
    gold = lookup.get("COMEX黄金期货")

    nq = next(
        (item for item in futures_list if item["code"] == "NQ=F"),
        None
    )

    # ---------------- 开始生成日报 ----------------
    lines = [
        "# 美股隔夜行情日报",
        f"> {target_date} 收盘 ｜ 报告 {now.strftime('%m-%d %H:%M')}",
        ""
    ]

    # 一、美国指数
    lines.append("## 一、指数")
    lines.append("")

    index_rows = [
        [
            item["short"],
            fmt_price(item["close"]),
            fmt_pct(item["pct"])
        ]
        for item in results
    ]

    lines += render_rows(
        index_rows,
        ["left", "right", "right"]
    )

    if failed:
        lines.append(f"（缺失：{'、'.join(failed)}）")

    lines.append("")

    # 二、风险（两行说完）
    lines.append("## 二、风险")

    if tech and sp:
        if tech["pct"] > 0 and sp["pct"] > 0:
            trend_text = "科技与大盘同涨"
        elif tech["pct"] < 0 and sp["pct"] < 0:
            trend_text = "科技与大盘同跌"
        else:
            trend_text = "科技与大盘分化"
    else:
        trend_text = "科技/大盘缺失"

    risk_parts = [trend_text]
    alert = False

    if vix:
        risk = get_vix_risk(vix)
        alert = risk["alert"]
        risk_parts.append(f"**{risk['level']}**")
        risk_parts.append(
            f"VIX {vix['close']:.2f}（{fmt_pct(vix['pct'])}）"
        )

    lines.append(" ｜ ".join(risk_parts))

    _, conclusion = get_market_risk_analysis(
        vix,
        ndx,
        nq
    )

    lines.append(("⚠️ " if alert else "") + conclusion)
    lines.append("")

    commodity_comment = get_commodity_comment(oil, gold)

    if commodity_comment:
        lines.append(commodity_comment)
        lines.append("")

    # 三、期货
    lines.append("## 三、期货")

    if futures_list:

        futures_rows = [
            [
                item["short"],
                fmt_price(item["price"]),
                fmt_pct(item["pct"]),
                f"{fmt_pct(item['high_pct'])} / {fmt_pct(item['low_pct'])}"
            ]
            for item in futures_list
        ]

        lines += render_rows(
            futures_rows,
            ["left", "right", "right", "right"],
            header=["品种", "最新", "较昨收", "24H高/低"]
        )

        # 报价时间：一致就合并，不一致按品种列
        clocks = {item["quote_clock"] for item in futures_list}

        if len(clocks) == 1:
            clock_text = next(iter(clocks))
        else:
            clock_text = " / ".join(
                f"{item['short']} {item['quote_clock']}"
                for item in futures_list
            )

        max_age = max(
            item["quote_age_minutes"] for item in futures_list
        )

        quote_dates = {
            item["quote_date"] for item in futures_list
            if item["quote_date"]
        }

        if len(quote_dates) == 1:
            quote_date = next(iter(quote_dates))
            if quote_date != now.strftime("%Y-%m-%d"):
                clock_text = f"{quote_date} {clock_text}"

        reference_dates = {
            item["reference_date"] for item in futures_list
            if item["reference_date"]
        }

        if reference_dates and reference_dates != {str(target_date)}:
            lines.append(
                f"> 参考收盘 {'、'.join(sorted(reference_dates))}"
            )

        if max_age > 15:
            lines.append(
                f"> ⚠️ 报价 {clock_text}，已滞后 {max_age} 分钟"
            )

        if futures_failed:
            lines.append(f"> 缺失：{'、'.join(futures_failed)}")

    else:

        lines.append("期货行情获取失败")

    lines.append("")

    report = "\n".join(lines)

    # 保存日报
    os.makedirs("reports", exist_ok=True)

    filename = now.strftime(
        "reports/us_market_%Y%m%d.md"
    )

    with open(
        filename,
        "w",
        encoding="utf-8"
    ) as f:

        f.write(report)

    print(report)

    if DRY_RUN:
        print("dry-run 模式，跳过企业微信推送")
        return

    # 推送企业微信
    send_wechat(report)

    print("企业微信推送成功")


if __name__ == "__main__":
    main()
