"""
用 Baostock 查询某只股票「最近一周」的日 K：每日开盘价、收盘价、最高价、最低价。
「一周」按最近 5 个交易日计（A 股通常一周 5 个交易日）。
"""

import csv

import baostock as bs
import pandas as pd
from datetime import datetime, timedelta


def get_recent_week_ohlc(stock_code: str, trading_days: int = 5, reuse_session: bool = False):
    """
    获取最近若干交易日的日 K（前复权）。

    stock_code: 如 '600000'、'000001'，不带市场前缀
    trading_days: 默认 5，表示最近 5 个交易日（约一周）
    reuse_session: True 表示外层已 bs.login()，本函数不再 login/logout（批量扫描时省时间）

    返回: list[dict]，每项为
        {"date", "open", "high", "low", "close", "volume"}
    """
    stock_code = stock_code.strip()
    if not stock_code:
        raise ValueError("股票代码不能为空")

    if not reuse_session:
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError("Baostock 登录失败: %s" % lg.error_msg)

    if stock_code.startswith("6"):
        symbol = "sh." + stock_code
    else:
        symbol = "sz." + stock_code

    # 多取一些自然日，保证能凑够 trading_days 个交易日
    start_time = datetime.now() - timedelta(days=trading_days * 2 + 14)
    start_date = start_time.strftime("%Y-%m-%d")
    end_date = datetime.now().strftime("%Y-%m-%d")

    rs = bs.query_history_k_data_plus(
        symbol,
        "date,open,high,low,close,volume",
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag="2",  # 前复权
    )

    if rs.error_code != "0":
        if not reuse_session:
            bs.logout()
        raise RuntimeError("Baostock 获取 %s 失败: %s" % (symbol, rs.error_msg))

    rows = []
    while (rs.error_code == "0") and rs.next():
        rows.append(rs.get_row_data())
    if not reuse_session:
        bs.logout()

    if not rows:
        raise RuntimeError("未返回任何 K 线数据，请检查股票代码")

    df = pd.DataFrame(rows, columns=rs.fields)
    df = df.tail(trading_days)

    result = []
    for _, row in df.iterrows():
        result.append({
            "date": row["date"],
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row["volume"]) if row["volume"] else 0.0,
        })
    return result


def candlestick_shadows(open_: float, high: float, low: float, close: float):
    """
    根据一根 K 线的 OHLC 计算实体长度、上影线长度、下影线长度（单位与价格一致）。

    约定：
    - 实体上沿 = max(开, 收)，实体下沿 = min(开, 收)
    - 实体长度 = 实体上沿 - 实体下沿 = |收 - 开|
    - 上影线 = 最高价 - 实体上沿（最高价到实体上沿的距离）
    - 下影线 = 实体下沿 - 最低价（实体下沿到最低价的距离）

    返回 dict: body（实体）, upper_shadow（上影线）, lower_shadow（下影线）,
               body_top, body_bottom（实体上下沿，便于核对）
    """
    body_top = max(open_, close)
    body_bottom = min(open_, close)
    return {
        "body": body_top - body_bottom,
        "upper_shadow": high - body_top,
        "lower_shadow": body_bottom - low,
        "body_top": body_top,
        "body_bottom": body_bottom,
    }


def enrich_bars_with_shadows(bars: list) -> list:
    """在每条 bar 上增加 body / upper_shadow / lower_shadow 等字段。"""
    out = []
    for b in bars:
        s = candlestick_shadows(b["open"], b["high"], b["low"], b["close"])
        merged = {**b, **{k: s[k] for k in ("body", "upper_shadow", "lower_shadow")}}
        out.append(merged)
    return out


def is_hammer_pattern(
    bars: list,
    index: int = -1,
    *,
    min_down_days: int = 5,
    lower_shadow_body_ratio: float = 2.0,
    upper_shadow_body_max_ratio: float = 4 / 5,
    upper_shadow_price_ratio: float = 1 / 10,
    open_near_prev_low_ratio: float = 0.02,
    obvious_drop_ratio: float = 0.03,
    body_epsilon: float = 1e-6,
):
    """
    判断是否出现锤头线（Hammer）形态（当前 K 在 index，默认最后一根）。

    条件概要：
    1) 下降波段底部：默认要求 index 前连续 min_down_days 个交易日「收盘 < 前一日收盘」；
       若不满足，则若 (index-min_down_days) 那根收盘到前一日收盘累计跌幅 >= obvious_drop_ratio，
       也视为「跌势明显」。
    2) 开盘价在前一根 K 线最低价附近：|开 - 前低| / 前低 <= open_near_prev_low_ratio（默认 2%）。
    3) 下影线长度 >= lower_shadow_body_ratio * 实体长度（默认 2 倍）。
    4) 上影线很短（相对股价）：上影线 <= upper_shadow_price_ratio * 参考价。
    5) 上影线相对实体：上影线 <= upper_shadow_body_max_ratio * 实体（默认 2/5）。
    6) 实体颜色不限（阴阳均可）。

    bars: 按日期从早到晚的 list[dict]，每项含 open, high, low, close（可有 date）。
    index: 要判定的 K 线索引，-1 表示最后一根。
    返回: (bool, dict) —— 是否成立，以及各项中间结果说明。
    """
    n = len(bars)
    if n < min_down_days + 2:
        return False, {"reason": "历史 K 线不足（锤头前至少需要 %d 根以上）" % (min_down_days + 2)}

    if index < 0:
        index = n + index
    if index < min_down_days + 1 or index >= n:
        return False, {"reason": "index 越界或不足以判断下跌段"}

    prev = bars[index - 1]
    cur = bars[index]
    o, h, low, c = cur["open"], cur["high"], cur["low"], cur["close"]
    prev_low = float(prev["low"])

    s = candlestick_shadows(o, h, low, c)
    body = s["body"]
    upper = s["upper_shadow"]
    lower = s["lower_shadow"]
    ref_price = max(abs(c), body_epsilon)  # 上影阈值用收盘价作「股价」参考

    detail = {
        "date": cur.get("date"),
        "body": body,
        "upper_shadow": upper,
        "lower_shadow": lower,
        "prev_low": prev_low,
        "open_vs_prev_low_pct": abs(o - prev_low) / prev_low if prev_low else None,
    }

    # 1) 下跌波段：连续 min_down_days 日收盘 < 前一日收盘
    strict_down = True
    for k in range(1, min_down_days + 1):
        i = index - k
        if bars[i]["close"] >= bars[i - 1]["close"]:
            strict_down = False
            break

    obvious_drop = False
    if not strict_down:
        old_close = bars[index - min_down_days - 1]["close"]
        recent_close = bars[index - 1]["close"]
        if old_close > 0 and (old_close - recent_close) / old_close >= obvious_drop_ratio:
            obvious_drop = True

    if not strict_down and not obvious_drop:
        detail["reason"] = "前段不满足连续下跌或累计跌幅不足"
        return False, detail

    # 2) 开盘价在前一根最低价附近
    if prev_low <= 0:
        detail["reason"] = "前一日最低价异常"
        return False, detail
    if abs(o - prev_low) / prev_low > open_near_prev_low_ratio:
        detail["reason"] = "开盘价未落在前一日最低价附近"
        return False, detail

    # 3) 下影线 >= 2 * 实体（实体极小时用 epsilon）
    eff_body = max(body, body_epsilon)
    if lower < lower_shadow_body_ratio * eff_body:
        detail["reason"] = "下影线未达到实体的 %.1f 倍" % lower_shadow_body_ratio
        return False, detail

    # 4) 上影线很短（相对股价）
    max_upper = ref_price * upper_shadow_price_ratio
    if upper > max_upper:
        detail["reason"] = "上影线过长（> 参考价×%.4f）" % upper_shadow_price_ratio
        return False, detail

    # 5) 上影线至多是实体的 2/5（相对实体）
    max_upper_by_body = eff_body * upper_shadow_body_max_ratio
    detail["max_upper_by_body"] = max_upper_by_body
    if upper > max_upper_by_body + 1e-9:
        detail["reason"] = "上影线超过实体的 %.2f（当前 上影/实体=%.4f）" % (
            upper_shadow_body_max_ratio,
            upper / eff_body if eff_body else 0,
        )
        return False, detail

    detail["reason"] = "满足锤头线条件"
    detail["strict_downtrend"] = strict_down
    detail["obvious_drop_fallback"] = obvious_drop and not strict_down
    return True, detail


def is_morning_star_pattern(
    bars: list,
    index: int = -1,
    *,
    min_down_days: int = 5,
    obvious_drop_ratio: float = 0.03,
    shadow_similar_max_ratio: float = 0.35,
    star_max_body_of_range: float = 0.35,
    body_epsilon: float = 1e-6,
):
    """
    早晨之星（仅判断「最后一根」K 线是否为星线信号，与锤头一致）。

    仅对「信号 K」所在根做形态判断，默认 index=-1 即最后一根。

    1) 下降波段底部：与锤头相同——该根之前连续 min_down_days 日收盘 < 前收，或累计跌幅明显。
    2) 开盘价在前一日收盘价之下：open < 前一日 close。
    3) 实体很小（相对当日振幅）或开盘≈收盘（十字星）。
    4) 上影线与下影线长度相差不大。

    返回 (bool, dict)。
    """
    n = len(bars)
    if index < 0:
        index = n + index
    if n < min_down_days + 2 or index < min_down_days + 1 or index >= n:
        return False, {"reason": "历史 K 线不足（早晨之星需至少 %d 根以上）" % (min_down_days + 2)}

    prev = bars[index - 1]
    cur = bars[index]
    o, h, low, c = float(cur["open"]), float(cur["high"]), float(cur["low"]), float(cur["close"])
    prev_close = float(prev["close"])

    s = candlestick_shadows(o, h, low, c)
    body = s["body"]
    up_s = s["upper_shadow"]
    lo_s = s["lower_shadow"]
    rng = max(h - low, body_epsilon)

    detail = {
        "date": cur.get("date"),
        "body": body,
        "upper_shadow": up_s,
        "lower_shadow": lo_s,
    }

    strict_down = True
    for k in range(1, min_down_days + 1):
        i = index - k
        if bars[i]["close"] >= bars[i - 1]["close"]:
            strict_down = False
            break

    obvious_drop = False
    if not strict_down:
        old_close = bars[index - min_down_days - 1]["close"]
        recent_close = bars[index - 1]["close"]
        if old_close > 0 and (old_close - recent_close) / old_close >= obvious_drop_ratio:
            obvious_drop = True

    if not strict_down and not obvious_drop:
        return False, {**detail, "reason": "前段不满足连续下跌或累计跌幅不足"}

    if o >= prev_close:
        return False, {**detail, "reason": "开盘未在前一日收盘价之下"}

    doji_like = abs(o - c) <= body_epsilon * max(abs(c), 1.0)
    small_body = body <= star_max_body_of_range * rng
    if not (doji_like or small_body):
        return False, {**detail, "reason": "实体不够小且非十字星"}

    denom = max(up_s, lo_s, body_epsilon)
    if abs(up_s - lo_s) / denom > shadow_similar_max_ratio:
        return False, {**detail, "reason": "上下影线长度相差过大"}

    detail["reason"] = "满足早晨之星（最后一根）条件"
    detail["strict_downtrend"] = strict_down
    detail["obvious_drop_fallback"] = obvious_drop and not strict_down
    return True, detail


def is_long_legged_doji_pattern(
    bars: list,
    index: int = -1,
    *,
    min_down_days: int = 5,
    obvious_drop_ratio: float = 0.03,
    shadow_similar_max_ratio: float = 0.35,
    min_leg_of_range: float = 0.22,
    max_body_of_range: float = 0.08,
    body_epsilon: float = 1e-6,
):
    """
    长腿十字线（只判断最后一根或 index 所指那一根）。

    1) 下降波段底部：与锤头相同——连续 min_down_days 日收 < 前收，或累计跌幅明显。
    2) 上影、下影都较长：二者均 >= min_leg_of_range × 当日振幅（high-low）。
    3) 上影与下影长度相差不大：|上影-下影| / max(上影,下影) <= shadow_similar_max_ratio。
    4) 实体很小或开盘≈收盘（十字）。

    返回 (bool, dict)。
    """
    n = len(bars)
    if index < 0:
        index = n + index
    if n < min_down_days + 2 or index < min_down_days + 1 or index >= n:
        return False, {"reason": "历史 K 线不足（长腿十字线需至少 %d 根以上）" % (min_down_days + 2)}

    cur = bars[index]
    o, h, low, c = float(cur["open"]), float(cur["high"]), float(cur["low"]), float(cur["close"])
    s = candlestick_shadows(o, h, low, c)
    body = s["body"]
    up_s = s["upper_shadow"]
    lo_s = s["lower_shadow"]
    rng = max(h - low, body_epsilon)

    detail = {
        "date": cur.get("date"),
        "body": body,
        "upper_shadow": up_s,
        "lower_shadow": lo_s,
        "range": rng,
    }

    strict_down = True
    for k in range(1, min_down_days + 1):
        i = index - k
        if bars[i]["close"] >= bars[i - 1]["close"]:
            strict_down = False
            break

    obvious_drop = False
    if not strict_down:
        old_close = bars[index - min_down_days - 1]["close"]
        recent_close = bars[index - 1]["close"]
        if old_close > 0 and (old_close - recent_close) / old_close >= obvious_drop_ratio:
            obvious_drop = True

    if not strict_down and not obvious_drop:
        return False, {**detail, "reason": "前段不满足连续下跌或累计跌幅不足"}

    doji_like = abs(o - c) <= body_epsilon * max(abs(c), 1.0)
    tiny_body = body <= max_body_of_range * rng
    if not (doji_like or tiny_body):
        return False, {**detail, "reason": "实体不够小且非十字"}

    if up_s < min_leg_of_range * rng or lo_s < min_leg_of_range * rng:
        return False, {**detail, "reason": "上下影未同时达到振幅的 %.0f%%（腿不够长）" % (min_leg_of_range * 100)}

    denom = max(up_s, lo_s, body_epsilon)
    if abs(up_s - lo_s) / denom > shadow_similar_max_ratio:
        return False, {**detail, "reason": "上下影线长度相差过大"}

    detail["reason"] = "满足长腿十字线（最后一根）条件"
    detail["strict_downtrend"] = strict_down
    detail["obvious_drop_fallback"] = obvious_drop and not strict_down
    return True, detail


def is_piercing_pattern(
    bars: list,
    index: int = -1,
    *,
    min_down_days: int = 5,
    obvious_drop_ratio: float = 0.03,
    min_bearish_body_of_range: float = 0.38,
    near_high_ratio: float = 0.12,
    body_epsilon: float = 1e-6,
):
    """
    刺透形态（两根 K 线）。index 为第二根（低开高走的长阳线）的索引，默认 -1 即最后一根。

    1) 下降波段底部：在第一根阴线之前，与锤头相同（连续 min_down_days 日收 < 前收，或累计跌幅明显）。
    2) 第一根（index-1）：阴线 close < open，且实体相对振幅为中阴以上（min_bearish_body_of_range）。
    3) 第二根（index）：低开 open < 前一根收盘价；阳线 close > open；
       收盘接近当日最高（上影相对振幅很小）；收盘价 > 第一根开盘价。

    返回 (bool, dict)。
    """
    n = len(bars)
    if index < 0:
        index = n + index
    if n < min_down_days + 3 or index < 1 or index >= n:
        return False, {"reason": "历史 K 线不足（刺透形态需至少 %d 根以上）" % (min_down_days + 3)}

    first = bars[index - 1]
    second = bars[index]
    o1, h1, l1, c1 = float(first["open"]), float(first["high"]), float(first["low"]), float(first["close"])
    o2, h2, l2, c2 = float(second["open"]), float(second["high"]), float(second["low"]), float(second["close"])

    rng1 = max(h1 - l1, body_epsilon)
    rng2 = max(h2 - l2, body_epsilon)
    body1 = o1 - c1  # 阴线实体（正）

    detail = {
        "date_first": first.get("date"),
        "date_second": second.get("date"),
        "open1": o1,
        "close1": c1,
        "open2": o2,
        "close2": c2,
    }

    anchor = index - 1
    strict_down = True
    for k in range(1, min_down_days + 1):
        i = anchor - k
        if bars[i]["close"] >= bars[i - 1]["close"]:
            strict_down = False
            break

    obvious_drop = False
    if not strict_down:
        old_close = bars[anchor - min_down_days - 1]["close"]
        recent_close = bars[anchor - 1]["close"]
        if old_close > 0 and (old_close - recent_close) / old_close >= obvious_drop_ratio:
            obvious_drop = True

    if not strict_down and not obvious_drop:
        return False, {**detail, "reason": "前段不满足连续下跌或累计跌幅不足"}

    if c1 >= o1:
        return False, {**detail, "reason": "第一根非阴线"}

    if body1 < min_bearish_body_of_range * rng1:
        return False, {**detail, "reason": "第一根实体不够（非中阴/长阴）"}

    if o2 >= c1:
        return False, {**detail, "reason": "第二根未低开（开盘未低于前收）"}

    if c2 <= o2:
        return False, {**detail, "reason": "第二根非阳线"}

    if c2 <= o1:
        return False, {**detail, "reason": "第二根收盘未高于第一根开盘价"}

    upper2 = h2 - c2
    if upper2 > near_high_ratio * rng2:
        return False, {**detail, "reason": "第二根收盘未在最高价附近（上影过长）"}

    detail["reason"] = "满足刺透形态条件"
    detail["strict_downtrend"] = strict_down
    detail["obvious_drop_fallback"] = obvious_drop and not strict_down
    return True, detail


if __name__ == "__main__":
    csv_path = "A股_主板股票列表.csv"
    trading_days = 30
    print(
        "从 %s 全表扫描：锤头线 / 早晨之星 / 长腿十字线 / 刺透形态（命中即打印编号与类型）。\n"
        % csv_path
    )

    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError("Baostock 登录失败: %s" % lg.error_msg)
    print("Baostock 已登录（全程只登录一次）\n")

    pattern_checks = (
        ("锤头线", is_hammer_pattern),
        ("早晨之星", is_morning_star_pattern),
        ("长腿十字线", is_long_legged_doji_pattern),
        ("刺透形态", is_piercing_pattern),
    )

    try:
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames or []
            code_key = None
            for col in fieldnames:
                if col.strip().replace("\ufeff", "") == "code":
                    code_key = col
                    break
            if code_key is None:
                raise ValueError("CSV 需有 code 列，当前表头: %s" % fieldnames)

            checked = 0
            hit_count = 0
            for row in reader:
                code = (row.get(code_key) or "").strip()
                if not code:
                    continue
                checked += 1
                print("\r  已扫描 %d 只股票，当前: %s   " % (checked, code), end="", flush=True)
                try:
                    data_long = get_recent_week_ohlc(
                        code, trading_days=trading_days, reuse_session=True
                    )
                    matched = []
                    for name, fn in pattern_checks:
                        ok, _ = fn(data_long, index=-1)
                        if ok:
                            matched.append(name)
                    if matched:
                        hit_count += 1
                        print()
                        print(
                            "  股票编号: %s  类型: %s"
                            % (code, "、".join(matched))
                        )
                        print("\r  已扫描 %d 只股票…   " % checked, end="", flush=True)
                except Exception as e:
                    print("\n  %s 跳过: %s" % (code, e))
                    print("\r  已扫描 %d 只股票…   " % checked, end="", flush=True)
                    continue
            print()
            print("\n扫描结束：共扫描 %d 只股票，命中 %d 次（同一只股票可命中多种形态）。" % (checked, hit_count))
    finally:
        bs.logout()
        print("Baostock 已登出。")
