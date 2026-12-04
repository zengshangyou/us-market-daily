
import os
import time
import requests
import yfinance as yf
import pandas as pd

from datetime import datetime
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


def send_wechat(content):

    if not WEBHOOK:
        raise RuntimeError("没有配置 WEWORK_WEBHOOK")

    url = WEBHOOK

    payload = {
        "msgtype": "markdown",
        "markdown": {
            "content": content
        }
    }

    response = requests.post(
        url,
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

    for code, name in INDEXES.items():

        data = get_market_data(code, name)

        if data:
            results.append(data)
            print(name, data)
        else:
            failed.append(name)

    if not results:
        raise RuntimeError("全部指数获取失败")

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
    lines.append("## 三、数据质量")

    if failed:
        lines.append("获取失败：" + "、".join(failed))
    else:
        lines.append("全部指数获取成功。")

    dates = set(x["date"] for x in results)

    if len(dates) > 1:
        lines.append(
            "⚠️ 各指数最新交易日期不一致，请留意数据延迟。"
        )

    lines.append("")
    lines.append("> 数据来源：Yahoo Finance")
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
