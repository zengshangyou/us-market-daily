import os
import time
import requests
import yfinance as yf
import pandas as pd
import pandas_market_calendars as mcal

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


# 美国原生指数
INDEXES = {
    "^IXIC": "纳斯达克综合指数",
    "^NDX": "纳斯达克100",
    "^GSPC": "标普500",
    "^DJI": "道琼斯工业指数",
    "^SOX": "费城半导体指数",
    "^RUT": "罗素2000",
    "^VIX": "VIX恐慌指数"
}

# 纳斯达克100 E-mini 期货
NQ_FUTURES = "NQ=F"

WEBHOOK = os.environ.get("WEWORK_WEBHOOK")


def get_target_trading_date():
    """
    找到当前北京时间对应的最近一个已完成的纳斯达克交易日。

    例如：
    北京周一早上 -> 上周五
    北京周二早上 -> 美国周一
    """

    now_utc = datetime.now(ZoneInfo("UTC"))
    us_now = now_utc.astimezone(ZoneInfo("America/New_York"))
    us_date = us_now.date()

    calendar = mcal.get_calendar("NASDAQ")

    schedule = calendar.schedule(
        start_date=us_date - timedelta(days=10),
        end_date=us_date
    )

    if schedule.empty:
        return None

    # 只选已经收盘的交易日
    completed = schedule[
        schedule["market_close"] < pd.Timestamp.now(tz="UTC")
    ]

    if completed.empty:
        return None

    return completed.index[-1].date()


def get_market_data(code, name, target_date):
    """
    获取指定交易日的指数收盘价及相对前一交易日的涨跌幅。
    不允许悄悄使用其他日期的数据。
    """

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

            # 只保留目标日期及之前的数据
            df = df[df.index.date <= target_date]

            if df.empty:
                raise ValueError("没有目标交易日行情")

            latest = df.iloc[-1]
            actual_date = df.index[-1].date()

            # 必须与目标交易日一致，避免误取旧数据
            if actual_date != target_date:
                raise ValueError(
                    f"目标日期为 {target_date}，实际最新数据为 {actual_date}"
                )

            if len(df) < 2:
                raise ValueError("缺少前一交易日收盘价")

            previous = df.iloc[-2]

            close = float(latest["Close"])
            prev_close = float(previous["Close"])

            return {
                "name": name,
                "date": actual_date.strftime("%Y-%m-%d"),
                "close": close,
                "change": close - prev_close,
                "pct": (close / prev_close - 1) * 100
            }

        except Exception as e:
            print(f"{name} 第{attempt + 1}次获取失败: {e}")
            time.sleep(3)

    return None


def get_nq_futures():
    """
    获取纳指100期货最新可用的5分钟行情。
    期货报价独立于指数交易日，取当前最新报价。
    """

    for attempt in range(3):
        try:
            ticker = yf.Ticker(NQ_FUTURES)

            df = ticker.history(
                period="2d",
                interval="5m",
                prepost=True,
                auto_adjust=False
            )

            if df is None or df.empty:
                raise ValueError("期货行情为空")

            df = df.dropna(subset=["Close"])

            if df.empty:
                raise ValueError("没有有效期货报价")

            latest = df.iloc[-1]
            latest_price = float(latest["Close"])

            # 报价时间
            quote_time = df.index[-1]

            if quote_time.tzinfo is None:
                quote_time = quote_time.tz_localize("UTC")

            quote_time_bj = quote_time.tz_convert("Asia/Shanghai")

            # 最近24小时行情区间高低点
            cutoff = df.index[-1] - pd.Timedelta(hours=24)
            recent = df[df.index >= cutoff]

            high_price = float(recent["High"].max())
            low_price = float(recent["Low"].min())

            # 获取最近日线，寻找最近一个已完成美股交易日的收盘参考价
            daily = ticker.history(
                period="10d",
                interval="1d",
                auto_adjust=False
            )

            daily = daily.dropna(subset=["Close"])

            # 北京09:10对应的最近已完成美股交易日
            target_date = get_target_trading_date()

            reference_close = None

            if target_date and not daily.empty:
                reference = daily[daily.index.date <= target_date]

                if not reference.empty:
                    reference_close = float(
                        reference.iloc[-1]["Close"]
                    )

            if reference_close is not None and reference_close != 0:
                change = latest_price - reference_close
                pct = (latest_price / reference_close - 1) * 100
            else:
                change = None
                pct = None

            # 计算报价距离当前时间有多少分钟
            now_utc = datetime.now(ZoneInfo("UTC"))
            quote_time_utc = quote_time.to_pydatetime()

            if quote_time_utc.tzinfo is None:
                quote_time_utc = quote_time_utc.replace(
                    tzinfo=ZoneInfo("UTC")
                )

            quote_age = now_utc - quote_time_utc
            quote_age_minutes = max(
                0, int(quote_age.total_seconds() / 60)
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
                "quote_age_minutes": quote_age_minutes
            }

        except Exception as e:
            print(f"纳指期货第{attempt + 1}次获取失败: {e}")
            time.sleep(3)

    return None


def send_wechat(content):

    if not WEBHOOK:
        raise RuntimeError("没有配置 WEWORK_WEBHOOK")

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
        raise RuntimeError(f"企业微信推送失败: {result}")


def main():

    now = datetime.now(ZoneInfo("Asia/Shanghai"))

    # 周末不推送
    if now.weekday() in (5, 6):
        print("北京时间周末，不执行日报。")
        return

    target_date = get_target_trading_date()

    if target_date is None:
        print("没有找到最近已完成的美国交易日。")
        return

    print(f"本次指数目标交易日：{target_date}")

    print("开始获取美国市场指数")

    results = []
    failed = []

    for code, name in INDEXES.items():

        data = get_market_data(code, name, target_date)

        if data:
            results.append(data)
            print(name, data)
        else:
            failed.append(name)

    if not results:
        raise RuntimeError("全部指数获取失败")

    # 纳指期货独立获取最新报价
    print("开始获取纳指期货最新行情")
    nq = get_nq_futures()

    if nq:
        print("纳指期货行情：", nq)

    # 生成日报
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
    lookup = {x["name"]: x for x in results}

    lines.append("## 二、市场概况")
    lines.append("")

    tech = lookup.get("纳斯达克综合指数")
    sp = lookup.get("标普500")
    sox = lookup.get("费城半导体指数")
    vix = lookup.get("VIX恐慌指数")

    if tech and sp:
        if tech["pct"] > 0 and sp["pct"] > 0:
            lines.append("美国科技股及大盘均上涨。")
        elif tech["pct"] < 0 and sp["pct"] < 0:
            lines.append("美国科技股及大盘均下跌。")
        else:
            lines.append("美国科技股与大盘走势分化。")

    if sox:
        lines.append(
            f"费城半导体指数涨跌幅：{sox['pct']:+.2f}%"
        )

    if vix:
        lines.append(
            f"VIX收盘：{vix['close']:.2f}，"
            f"涨跌幅：{vix['pct']:+.2f}%"
        )

    lines.append("")

    # 纳指期货
    lines.append("## 三、纳斯达克100期货")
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
                f"> 相对最近美股收盘参考价："
                f"{nq['change']:+,.2f} 点 "
                f"({nq['pct']:+.2f}%)"
            )
        else:
            lines.append("> 暂时无法计算期货涨跌幅。")

        if nq["quote_age_minutes"] > 15:
            lines.append("> ⚠️ 期货报价可能滞后，请谨慎参考。")

    else:
        lines.append("纳指期货行情获取失败。")

    lines.append("")

    report = "\n".join(lines)

    # 保存日报
    os.makedirs("reports", exist_ok=True)

    filename = now.strftime("reports/us_market_%Y%m%d.md")

    with open(filename, "w", encoding="utf-8") as f:
        f.write(report)

    print(report)

    # 推送企业微信
    send_wechat(report)

    print("企业微信推送成功")


if __name__ == "__main__":
    main()
