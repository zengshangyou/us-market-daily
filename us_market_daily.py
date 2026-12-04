
import os
import time
import requests
import yfinance as yf
import pandas as pd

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


def get_market_data(code, name):

    for attempt in range(3):
        try:
            df = yf.Ticker(code).history(
                period="10d",
                interval="1d",
                auto_adjust=False
            )

            if df is None or df.empty:
                raise ValueError("行情为空")

            df = df.dropna(subset=["Close"])

            if len(df) < 2:
                raise ValueError("历史数据不足")

            latest = df.iloc[-1]
            previous = df.iloc[-2]

            close = float(latest["Close"])
            prev_close = float(previous["Close"])

            trade_date = df.index[-1].strftime("%Y-%m-%d")

            return {
                "name": name,
                "date": trade_date,
                "close": close,
                "change": close - prev_close,
                "pct": (close / prev_close - 1) * 100
            }

        except Exception as e:
            print(f"{name} 第{attempt + 1}次获取失败: {e}")
            time.sleep(3)

    return None


def get_nq_futures():

    """获取纳斯达克100期货最新可用的5分钟行情"""

    for attempt in range(3):
        try:
            ticker = yf.Ticker(NQ_FUTURES)

            # 获取最近两天5分钟行情，包含盘前盘后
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

            # 取最近24小时的行情计算区间高低
            cutoff = df.index[-1] - pd.Timedelta(hours=24)
            recent = df[df.index >= cutoff]

            high_price = float(recent["High"].max())
            low_price = float(recent["Low"].min())

            # 获取日线数据，作为前一交易日收盘参考
            daily = ticker.history(
                period="10d",
                interval="1d",
                auto_adjust=False
            )

            daily = daily.dropna(subset=["Close"])

            if len(daily) < 2:
                raise ValueError("期货日线历史数据不足")

            # 最近一个已完成日线之前的收盘价作为比较基准
            previous_close = float(daily["Close"].iloc[-2])

            change = latest_price - previous_close
            pct = (latest_price / previous_close - 1) * 100

            # 判断报价是否过旧
            now_utc = datetime.now(ZoneInfo("UTC"))
            quote_time_utc = quote_time.to_pydatetime()

            if quote_time_utc.tzinfo is None:
                quote_time_utc = quote_time_utc.replace(
                    tzinfo=ZoneInfo("UTC")
                )

            quote_age = now_utc - quote_time_utc

            return {
                "price": latest_price,
                "change": change,
                "pct": pct,
                "high": high_price,
                "low": low_price,
                "quote_time": quote_time_bj.strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "quote_age_minutes": int(
                    quote_age.total_seconds() / 60
                )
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

    print("开始获取美国市场行情")

    results = []
    failed = []

    # 获取七个美国指数
    for code, name in INDEXES.items():

        data = get_market_data(code, name)

        if data:
            results.append(data)
            print(name, data)
        else:
            failed.append(name)

    if not results:
        raise RuntimeError("全部指数获取失败")

    # 获取纳指期货
    nq = get_nq_futures()

    if nq:
        print("纳指期货行情：", nq)

    # 报告时间
    now = datetime.now(ZoneInfo("Asia/Shanghai"))

    lines = [
        "# 美股隔夜行情日报",
        f"> 报告时间：{now.strftime('%Y-%m-%d %H:%M')}",
        "",
        "## 一、美国主要指数",
        ""
    ]

    for item in results:

        lines.append(
            f"**{item['name']}**\n"
            f"> 交易日期：{item['date']}\n"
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
            f"> 涨跌：{nq['change']:+,.2f} 点 "
            f"({nq['pct']:+.2f}%)\n"
            f"> 近24小时最高：{nq['high']:,.2f}\n"
            f"> 近24小时最低：{nq['low']:,.2f}\n"
            f"> 报价时间：北京时间 {nq['quote_time']}"
        )

        if nq["quote_age_minutes"] > 15:
            lines.append(
                f"> ⚠️ 报价可能滞后，距最后一根行情约 "
                f"{nq['quote_age_minutes']} 分钟"
            )

        lines.append(
            "> 涨跌幅基准：最近一个已完成日线的收盘价"
        )

    else:
        lines.append("纳指期货行情获取失败，请留意数据源。")

    lines.append("")

    # 数据质量
    lines.append("## 四、数据质量")

    if failed:
        lines.append("指数获取失败：" + "、".join(failed))
    else:
        lines.append("七个美国指数全部获取成功。")

    dates = set(x["date"] for x in results)

    if len(dates) > 1:
        lines.append(
            "⚠️ 各指数最新交易日期不一致，请留意数据延迟。"
        )

    lines.append("")
    lines.append("> 数据来源：Yahoo Finance")
    lines.append("> 期货报价可能存在延迟，仅供研究参考。")
    lines.append("> 数据仅供研究参考，不构成投资建议。")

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
