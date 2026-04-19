import atexit
import csv
import requests
from collections import defaultdict
from datetime import datetime, timedelta

try:
    import baostock as bs
    import pandas as pd
    _HAS_BAOSTOCK = True
except ImportError:
    _HAS_BAOSTOCK = False

_baostock_logged_in = False


def _baostock_ensure_login():
    """Baostock 只登录一次，进程退出时统一登出，避免每只股票都 login/logout。"""
    global _baostock_logged_in
    if not _HAS_BAOSTOCK:
        raise RuntimeError("未安装 baostock，请执行: pip install baostock pandas")
    if not _baostock_logged_in:
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError("Baostock 登录失败: %s" % lg.error_msg)
        _baostock_logged_in = True
        atexit.register(bs.logout)


def _get_last_30_prices_baostock(stock_code: str, datalen: int) -> list:
    """Baostock 获取日 K（前复权）。复用同一登录，不每次 logout。"""
    _baostock_ensure_login()
    if stock_code.startswith("6"):
        symbol = "sh." + stock_code
    else:
        symbol = "sz." + stock_code
    start_time = datetime.now() - timedelta(days=int(datalen * 1.5) + 30)
    start_date = start_time.strftime("%Y-%m-%d")
    end_date = datetime.now().strftime("%Y-%m-%d")
    rs = bs.query_history_k_data_plus(
        symbol,
        "date,open,high,low,close,volume",
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag="2",
    )
    if rs.error_code != "0":
        raise RuntimeError("Baostock 获取 %s 失败: %s" % (symbol, rs.error_msg))
    data_list = []
    while (rs.error_code == "0") and rs.next():
        data_list.append(rs.get_row_data())
    if not data_list:
        raise RuntimeError("Baostock 未返回 K 线数据")
    df = pd.DataFrame(data_list, columns=rs.fields)
    df = df.tail(datalen)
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


def _get_last_30_prices_sina(stock_code: str, datalen: int) -> list:
    """新浪 K 线接口，未复权。供东方财富失败时回退使用。datalen 内部限制为 60。"""
    if stock_code.startswith("6"):
        symbol = "sh" + stock_code
    else:
        symbol = "sz" + stock_code
    req_len = min(datalen, _MAX_DATALEN_SINA)
    url = (
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        "CN_MarketData.getKLineData"
    )
    params = {
        "symbol": symbol,
        "scale": "240",
        "ma": "no",
        "datalen": str(req_len),
    }
    headers = {
        "Referer": "https://finance.sina.com.cn/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36"
        ),
    }
    resp = requests.get(url, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if not data:
        raise RuntimeError("新浪接口未返回 K 线数据")
    data_sorted = sorted(data, key=lambda x: x["day"])
    result = []
    for item in data_sorted:
        result.append({
            "date": item["day"],
            "open": float(item["open"]),
            "high": float(item["high"]),
            "low": float(item["low"]),
            "close": float(item["close"]),
            "volume": float(item["volume"]),
        })
    return result


def _get_last_30_prices_eastmoney(stock_code: str, datalen: int) -> list:
    """东方财富 K 线接口，前复权（fqt=1）。"""
    if stock_code.startswith("6"):
        secid = "1." + stock_code
    else:
        secid = "0." + stock_code
    url = "http://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "101",
        "fqt": "1",
        "secid": secid,
        "beg": "0",
        "end": "20500000",
    }
    headers = {
        "Referer": "https://quote.eastmoney.com/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36"
        ),
    }
    resp = requests.get(url, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    body = resp.json()
    if body.get("data") is None or body["data"].get("klines") is None:
        raise RuntimeError("东方财富接口未返回 K 线数据")
    raw = body["data"]["klines"]
    result = []
    for s in raw:
        parts = s.split(",")
        if len(parts) < 6:
            continue
        result.append({
            "date": parts[0],
            "open": float(parts[1]),
            "close": float(parts[2]),
            "high": float(parts[3]),
            "low": float(parts[4]),
            "volume": float(parts[5]),
        })
    if len(result) > datalen:
        result = result[-datalen:]
    return result


# 新浪/东方财富 K 线接口单次请求条数上限，超过会 456 或报错
_MAX_DATALEN = 1023


def get_last_30_prices(stock_code: str, datalen: int = 30, use_sina_fallback=False):
    """
    获取 A 股日线数据（前复权）。优先 Baostock，其次东方财富，最后可选新浪。
    返回：按日期从早到晚的列表，每项为
    {"date": "YYYY-MM-DD", "open", "high", "low", "close", "volume"}。
    datalen 内部会限制在 1023 以内。
    """
    datalen = min(datalen, _MAX_DATALEN)
    if _HAS_BAOSTOCK:
        try:
            return _get_last_30_prices_baostock(stock_code, datalen)
        except Exception:
            pass
    try:
        return _get_last_30_prices_eastmoney(stock_code, datalen)
    except requests.exceptions.RequestException:
        pass
    if use_sina_fallback:
        try:
            return _get_last_30_prices_sina(stock_code, datalen)
        except requests.exceptions.HTTPError as e2:
            if e2.response is not None and e2.response.status_code == 456:
                try:
                    return _get_last_30_prices_sina(stock_code, 30)
                except Exception:
                    pass
                raise RuntimeError("新浪接口返回 456，请稍后重试或更换网络。") from e2
            raise
    raise RuntimeError(
        "获取日线失败（已试 Baostock/东方财富）。请安装 baostock 与 pandas，或检查网络。"
    )


def calculate_macd(prices, short=12, long=26, signal=9):
    """
    根据收盘价列表计算标准 MACD（DIF、DEA、MACD）。
    prices: 按日期从早到晚排序的列表，每个元素形如 {"date": ..., "close": ...}
    返回: 与 prices 同长度的列表，每个元素为:
        {
            "date": 日期,
            "close": 收盘价,
            "dif": DIF,
            "dea": DEA,
            "macd": MACD
        }
    """
    closes = [p["close"] for p in prices]
    if not closes:
        return []

    alpha_short = 2 / (short + 1)
    alpha_long = 2 / (long + 1)
    alpha_signal = 2 / (signal + 1)

    ema_short_list = []
    ema_long_list = []

    ema_short = closes[0]
    ema_long = closes[0]

    for c in closes:
        ema_short = alpha_short * c + (1 - alpha_short) * ema_short
        ema_long = alpha_long * c + (1 - alpha_long) * ema_long
        ema_short_list.append(ema_short)
        ema_long_list.append(ema_long)

    dif_list = [es - el for es, el in zip(ema_short_list, ema_long_list)]

    dea_list = []
    dea = dif_list[0]
    for d in dif_list:
        dea = alpha_signal * d + (1 - alpha_signal) * dea
        dea_list.append(dea)

    macd_list = [2 * (d - e) for d, e in zip(dif_list, dea_list)]

    result = []
    for p, dif, dea, macd in zip(prices, dif_list, dea_list, macd_list):
        result.append(
            {
                "date": p["date"],
                "close": p["close"],
                "dif": dif,
                "dea": dea,
                "macd": macd,
            }
        )

    return result


def daily_to_weekly(daily_prices):
    """
    将日 K 线列表聚合成周 K 线（按自然周，周一至周五）。
    每周：open=该周第一个交易日的开盘，high=该周最高，low=该周最低，
         close=该周最后一个交易日的收盘，volume=该周成交量之和，date=该周最后交易日日期。
    """
    if not daily_prices:
        return []

    # 按 (年, 周数) 分组，使用 ISO 周（周一为一周开始）
    weeks = defaultdict(list)
    for bar in daily_prices:
        dt = datetime.strptime(bar["date"], "%Y-%m-%d")
        y, w, _ = dt.isocalendar()
        weeks[(y, w)].append(bar)

    result = []
    for (y, w) in sorted(weeks.keys()):
        bars = weeks[(y, w)]
        bars_sorted = sorted(bars, key=lambda x: x["date"])
        result.append({
            "date": bars_sorted[-1]["date"],
            "open": bars_sorted[0]["open"],
            "high": max(b["high"] for b in bars_sorted),
            "low": min(b["low"] for b in bars_sorted),
            "close": bars_sorted[-1]["close"],
            "volume": sum(b["volume"] for b in bars_sorted),
        })
    # 按日期排序
    result.sort(key=lambda x: x["date"])
    return result


def get_weekly_macd(stock_code: str, num_weeks: int = 30, short=12, long=26, signal=9):
    """
    获取某只股票的周 K 线 MACD（DIF、DEA、MACD）。
    内部会拉取足够多的日 K 线（约 num_weeks*5 根）聚合成周 K，再在周线上算 MACD。
    返回: 与 calculate_macd 相同结构的列表，每个元素为
        {"date": 该周最后交易日, "close": 周收盘, "dif": DIF, "dea": DEA, "macd": MACD}
    """
    # 多取一些日线以便聚合出足够周数；新浪/东方财富单次请求上限约 1023，不能超过
    datalen = min(1023, max(250, num_weeks * 6))
    daily_prices = get_last_30_prices(stock_code, datalen=datalen)
    weekly_prices = daily_to_weekly(daily_prices)
    # 3. 核心修正：先用全部历史数据计算 MACD！
    # 这样可以让前面的几十周充当“炮灰”，充分平滑掉初始值的误差
    full_macd_results = calculate_macd(weekly_prices, short=short, long=long, signal=signal)
    
    # 4. 算完之后，再截取用户最终需要的最后几周数据
    if num_weeks < len(full_macd_results):
        return full_macd_results[-num_weeks:]
    else:
        return full_macd_results


def is_macd_near_zero_crossing(macd_result_list, n_min=7, small_positive=0.05, near_zero=0.05):
    """
    判断是否满足：最近 n_min 根里，除最后 3 根外都低于 0；
    最近 3 根允许超过 0，但必须严格上涨，且最近一根非常接近 0。
    适用于日 MACD 或周 MACD（calculate_macd / get_weekly_macd 的返回格式）。
    macd_result_list: 列表，每项为 {"date", "close", "dif", "dea", "macd"}
    n_min: 至少取最近几根（且 n_min >= 3）
    near_zero: 最近一根“接近 0”的绝对值上界（默认 0.02）
    """
    if not macd_result_list or len(macd_result_list) < n_min or n_min < 3:
        return False
    recent = macd_result_list[-n_min:]
    macd_values = [r["macd"] for r in recent]

    # 1. 除最后 3 根外，其余（前 n_min-3 根）都必须低于 0
    for i in range(0, n_min - 3):
        if macd_values[i] >= 0:
            return False

    # 2. 最近 3 根严格上涨（允许超过 0）
    last_3 = macd_values[-3:]
    for i in range(1, len(last_3)):
        if last_3[i] <= last_3[i - 1] + 1e-9:
            return False

    # 3. 最近一根非常接近 0
    if abs(macd_values[-1]) > near_zero:
        return False

    return True


def find_first_stock_macd_near_zero(
    csv_path="A股_主板股票列表.csv",
    datalen=250,
    num_weeks=60,
    n_min=7,
    small_positive=0.05,
    near_zero=0.05,
    k=1,
    use_weekly=False,
    max_stocks_to_check=None,
    min_close=10.0,
    print_every=10,
    reverse=False,
):
    """
    读取 A 股主板股票列表 CSV，按顺序检查每只股票的 MACD（日或周）。
    use_weekly=False：用日 K 算 MACD（datalen 有效）；
    use_weekly=True：用周 K 算 MACD（num_weeks 有效）。
    找到 k 只满足「接近 0 轴金叉」且最新收盘价 > min_close 的股票后停止。
    min_close：最新收盘价必须高于该值（默认 10 元）才计入结果。
    print_every：每检索多少只股票打印一次进度。
    reverse：True 时从列表末尾往前扫描（从后往前）。
    max_stocks_to_check：最多检查多少只股票后停止（None=不限制）。
    CSV 需包含表头，且有一列名为 code 的股票代码（如 000001、600000）。
    """
    if k < 1:
        return []
    found = []
    checked = 0
    tried = 0
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        code_key = None
        for col in fieldnames:
            if col.strip().replace("\ufeff", "") == "code":
                code_key = col
                break
        if code_key is None:
            raise ValueError("CSV 中需有 code 列，当前表头: %s" % fieldnames)
        rows = [r for r in reader if (r.get(code_key) or "").strip()]
        if reverse:
            rows = list(reversed(rows))
        for row in rows:
            if len(found) >= k:
                break
            code = (row.get(code_key) or "").strip()
            if not code:
                continue
            if max_stocks_to_check is not None and tried >= max_stocks_to_check:
                print("  已达最大检查数 %d，停止。" % max_stocks_to_check)
                break
            tried += 1
            try:
                if use_weekly:
                    macd_list = get_weekly_macd(code, num_weeks=num_weeks)
                else:
                    prices = get_last_30_prices(code, datalen=datalen)
                    if len(prices) < n_min:
                        continue
                    macd_list = calculate_macd(prices)
                if len(macd_list) < n_min:
                    continue
                if is_macd_near_zero_crossing(
                    macd_list,
                    n_min=n_min,
                    small_positive=small_positive,
                    near_zero=near_zero,
                ):
                    last_close = macd_list[-1]["close"]
                    if last_close > min_close:
                        found.append(code)
                        print("  已检索 %d 个股票，目前找到 %d 个 -> 当前: %s (最新收盘 %.2f)" % (checked + 1, len(found), code, last_close))
                checked += 1
                if print_every and checked % print_every == 0:
                    print("  已检索 %d 个股票，目前找到 %d 个" % (checked, len(found)))
            except Exception:
                continue
    print("  结束: 共检索 %d 个股票，找到 %d 个满足条件。" % (checked, len(found)))
    return found


if __name__ == "__main__":
    stock_code = "600000"  # 换成你想查的代码

    # 单股演示（若接口失败会跳过，不卡死）
    try:
        last_30_prices = get_last_30_prices(stock_code, datalen=250)
        macd_all = calculate_macd(last_30_prices)
        macd_last_10 = macd_all[-10:]
        print("最近 10 个交易日的 MACD：")
        for row in macd_last_10:
            print(row)
        weekly_macd = get_weekly_macd(stock_code, num_weeks=250)
        weekly_macd_last_10 = weekly_macd[-10:]
        print("\n最近 10 周的周 K MACD：")
        for row in weekly_macd_last_10:
            print(row)
        daily_signal = is_macd_near_zero_crossing(macd_all, n_min=7)
        print("\n日 MACD 是否满足接近 0 轴金叉条件:", daily_signal)
        weekly_signal = is_macd_near_zero_crossing(weekly_macd, n_min=7)
        print("周 MACD 是否满足接近 0 轴金叉条件:", weekly_signal)
    except Exception as e:
        print("获取行情失败，跳过单股演示（%s）。直接进行列表扫描。\n" % e)

    # 周 K：从后往前扫描；若遇 456/限流可改 max_stocks_to_check=10 或 1
    k = 100
    max_check = None
    reverse = True  # True=从后往前扫描
    print("正在从 A股_主板股票列表.csv 检查周 MACD（%s，最多检查 %s 只），找到 %d 只后停止……" % ("从后往前" if reverse else "从前往后", max_check if max_check else "全部", k))
    found_codes = find_first_stock_macd_near_zero(
        "A股_主板股票列表.csv",
        num_weeks=60,
        k=k,
        use_weekly=True,
        max_stocks_to_check=max_check,
        reverse=reverse,
    )
    if found_codes:
        print("满足条件的股票编号（共 %d 只）:" % len(found_codes), found_codes)
    else:
        print("未找到满足条件的股票（或接口不可用导致未取到数据）。")