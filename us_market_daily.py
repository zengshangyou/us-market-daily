
import os
import time
import requests
import yfinance as yf
import pandas as pd
import pandas_market_calendars as mcal

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ============================================================
# 配置
# ============================================================

INDEXES = {
    "^IXIC": "纳斯达克综合指数",
    "^NDX": "纳斯达克100",
    "^GSPC": "标普500",
    "^DJI": "道琼斯工业指数",
    "^SOX": "费城半导体指数",
    "^RUT": "罗素2000",
    "^VIX": "VIX恐慌指数"
}

NQ_FUTURES = "NQ=F"

WEBHOOK = os.environ.get("WEWORK_WEBHOOK")

BJ_TZ = ZoneInfo("Asia/Shanghai")
UTC_TZ = ZoneInfo("UTC")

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

def get_market_data(code, name, target_date):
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
# 获取纳指100期货最新行情
# ============================================================

def get_nq_futures(target_date):
    for attempt in range(3):
        try:
            ticker = yf.Ticker(NQ_FUTURES)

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

            if (
                reference_close is not None
                and reference_close != 0
            ):

                change = latest_price - reference_close

                pct = (
                    latest_price / reference_close - 1
                ) * 100

            else:
                change = None
                pct = None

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
                "price": latest_price,
                "change": change,
                "pct": pct,
                "high": high_price,
                "low": low_price,
                "quote_time": quote_time_bj.strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "quote_age_minutes": quote_age_minutes,
                "reference_date": reference_date
            }

        except Exception as e:
            print(
                f"纳指期货第{attempt + 1}次获取失败：{e}"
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
        return (
            "行情数据不完整，"
            "暂时无法进行综合风险分析。"
        )

    vix_pct = vix["pct"]
    ndx_pct = ndx["pct"]
    nq_pct = nq["pct"]

    if nq_pct is None:
        return (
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

    return vix_trend + "\n" + conclusion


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

    # 获取七个美国指数
    results = []
    failed = []

    for code, name in INDEXES.items():
        data = get_market_data(
            code,
            name,
            target_date
        )

        if data:
            results.append(data)
            print(name, data)

        else:
            failed.append(name)

    if not results:
        raise RuntimeError("全部美国指数获取失败")

    # 获取纳指期货最新行情
    nq = get_nq_futures(target_date)

    if nq:
        print("纳指期货行情：", nq)

    # 建立指数查询表
    lookup = {
        item["name"]: item
        for item in results
    }

    tech = lookup.get("纳斯达克综合指数")
    ndx = lookup.get("纳斯达克100")
    sp = lookup.get("标普500")
    sox = lookup.get("费城半导体指数")
    vix = lookup.get("VIX恐慌指数")

    # 开始生成日报
    lines = [
        "# 美股隔夜行情日报",
        f"> 报告时间：{now.strftime('%Y-%m-%d %H:%M')}",
        f"> 指数交易日期：{target_date}",
        "",
        "## 一、美国主要指数",
        ""
    ]

    for item in results:
        lines.append(
            f"**{item['name']}**\n"
            f"> 收盘：{item['close']:,.2f}\n"
            f"> 涨跌：{item['change']:+,.2f} "
            f"({item['pct']:+.2f}%)"
        )

        lines.append("")

    # 市场概况
    lines.append("## 二、市场概况")
    lines.append("")

    if tech and sp:
        if tech["pct"] > 0 and sp["pct"] > 0:
            lines.append("美国科技股及大盘均上涨。")
        elif tech["pct"] < 0 and sp["pct"] < 0:
            lines.append("美国科技股及大盘均下跌。")
        else:
            lines.append("美国科技股与大盘走势分化。")

    if sox:
        lines.append(
            f"费城半导体指数涨跌幅："
            f"{sox['pct']:+.2f}%"
        )

    if vix:
        lines.append(
            f"VIX收盘：{vix['close']:.2f}，"
            f"涨跌幅：{vix['pct']:+.2f}%"
        )

    lines.append("")

    # VIX风险监测
    lines.append("## 三、美股风险监测")
    lines.append("")

    if vix:
        risk = get_vix_risk(vix)

        lines.append(
            f"**VIX风险等级：{risk['level']}**"
        )

        lines.append(
            f"> VIX收盘：{vix['close']:.2f}"
        )

        lines.append(
            f"> VIX单日变化：{vix['pct']:+.2f}%"
        )

        lines.append(
            f"> 风险判断：{risk['description']}"
        )

        if risk["alert"]:

            lines.append(
                "> ⚠️ 风险预警：建议重点关注市场波动。"
            )

    else:

        lines.append("VIX数据缺失，无法判断市场风险等级。")

    lines.append("")

    lines.append("**VIX与纳指期货综合判断**")

    analysis = get_market_risk_analysis(
        vix,
        ndx,
        nq
    )

    lines.append(analysis)
    lines.append("")

    # 纳指期货行情
    lines.append("## 四、纳斯达克100期货")
    lines.append("")

    if nq:

        lines.append(
            f"**E-mini Nasdaq-100（NQ=F）**\n"
            f"> 最新报价：{nq['price']:,.2f}\n"
            f"> 近24小时最高：{nq['high']:,.2f}\n"
            f"> 近24小时最低：{nq['low']:,.2f}\n"
            f"> 报价时间：北京时间 {nq['quote_time']}\n"
            f"> 距当前时间：约 {nq['quote_age_minutes']} 分钟"
        )

        if nq["change"] is not None:

            lines.append(
                f"> 相对参考收盘价："
                f"{nq['change']:+,.2f} 点 "
                f"({nq['pct']:+.2f}%)"
            )

            if nq["reference_date"]:

                lines.append(
                    f"> 参考行情日期：{nq['reference_date']}"
                )

        else:
            lines.append(
                "> 暂时无法计算期货涨跌幅。"
            )

        if nq["quote_age_minutes"] > 15:

            lines.append(
                "> ⚠️ 报价可能滞后，请谨慎参考。"
            )

    else:

        lines.append("纳指期货行情获取失败。")

    lines.append("")

    dates = set(
        item["date"]
        for item in results
    )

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

    # 推送企业微信
    send_wechat(report)

    print("企业微信推送成功")


if __name__ == "__main__":
    main()
