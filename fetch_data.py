import json, urllib.request, ssl, datetime, sys, os

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

INDICES = ["H00922", "H20955", "H20269"]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai") if ZoneInfo else datetime.timezone(
    datetime.timedelta(hours=8))


def beijing_now():
    return datetime.datetime.now(datetime.timezone.utc).astimezone(SHANGHAI_TZ)


# ============ 交易日判定 ============
# 需求：只在 A 股交易日抓取数据，避免非交易日白跑和排队推迟导致的重复运行。
# 非交易日直接退出（exit 0），不写数据、不告警。
#
# 注意：本函数【只判定是否为交易日】，不再判断具体盘后小时。
# 原因：GitHub Actions 定时触发（schedule）经常因 runner 排队而被延迟数小时，
# 甚至可能跨过午夜到次日凌晨才执行；若在此做 "hour < 15" 判断，会把这种
# 延迟跨日的有效触发误判为"未到收盘"而漏抓。盘后时间统一由 workflow 的
# cron（北京时间 18:07 / 20:11 / 22:13）保证即可，运行时数据通常已发布。

# A 股休市日（法定节假日，仅周末之外补休/调休的特殊休市日），按年分组维护。
# 该表为手工维护，无法覆盖未来全部节假日，需每年按交易所年度休市安排公告补充。
# 说明：本脚本"工作日默认视为交易日"，仅在命中表内休市日时才判定为非交易日；
# 即便某节假日未收录导致白跑一次，数据也仅是多抓取相同数据，不会污染
# （受下方 MIN_RECORDS 校验保护）。
A_SHARE_HOLIDAYS: dict[int, set[str]] = {
    # 2026 年（农历/公历休市日，非周末部分）
    2026: {
        "2026-01-01", "2026-01-02",           # 元旦
        "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19",
        "2026-02-20", "2026-02-23",           # 春节（2/16-2/20 + 调休）
        "2026-04-06",                          # 清明
        "2026-05-01",                          # 劳动节
        "2026-06-19",                          # 端午
        "2026-09-25",                          # 中秋
        "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06",
        "2026-10-07",            # 国庆
    },
    # 2027 年（国务院办公厅 2026-11-05 发布的放假安排，非周末部分）
    2027: {
        "2027-01-01",                          # 元旦
        "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10",
        "2027-02-11", "2027-02-12",            # 春节
        "2027-04-05",                          # 清明
        "2027-05-03", "2027-05-04", "2027-05-05",  # 劳动节
        "2027-06-09",                          # 端午
        "2027-09-15",                          # 中秋
        "2027-10-01", "2027-10-04", "2027-10-05",
        "2027-10-06", "2027-10-07",            # 国庆
    },
}


def is_trading_day(now):
    """判断当前时间是否为 A 股交易日（不判断具体盘后小时）。
    规则：
      1. 周末不交易；
      2. 命中当年休市日表不交易（按 now 所在年份取表）。
    """
    local = now.astimezone(SHANGHAI_TZ)
    date_str = f"{local.year:04d}-{local.month:02d}-{local.day:02d}"
    # 周末
    if local.weekday() >= 5:
        return False
    # 当年法定休市日（未维护的年份返回空集合，工作日默认视为交易日）
    if date_str in A_SHARE_HOLIDAYS.get(local.year, set()):
        return False
    return True


# 手动触发（FORCE_UPDATE=1）时强制抓取，跳过交易日判定；
# 定时触发则只在 A 股交易日运行，避免非交易日白跑。
FORCE_UPDATE = os.environ.get("FORCE_UPDATE") == "1"
print("当前北京时间:", beijing_now().strftime("%Y-%m-%d %H:%M:%S"))
if not FORCE_UPDATE and not is_trading_day(datetime.datetime.now(datetime.timezone.utc)):
    print("非 A 股交易日（周末或当年休市日），跳过本次更新。")
    sys.exit(0)
# ============ 交易日判定结束 ============

def fetch(code):
    end = beijing_now().date()
    start = end - datetime.timedelta(days=700)
    url = (f"https://www.csindex.com.cn/csindex-home/perf/index-perf"
           f"?indexCode={code}&startDate={start:%Y%m%d}&endDate={end:%Y%m%d}")
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json",
        "Referer": "https://www.csindex.com.cn/"})
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
        j = json.loads(r.read())
    lst = j.get("data") or j.get("result") or j
    out = []
    for it in lst:
        date = str(it.get("tradeDate") or it.get("date") or "")[:10]
        try:
            close = float(it.get("close"))
        except (TypeError, ValueError):
            continue
        if date and close:
            out.append({"date": date, "close": close})
    out.sort(key=lambda x: x["date"])
    return out

data = {"updated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "indices": {}}
for c in INDICES:
    data["indices"][c] = fetch(c)
    series = data["indices"][c]
    last_date = series[-1]["date"] if series else "无数据"
    print(c, len(series), "个交易日，接口最新:", last_date)

# ============ 幂等检查 ============
# 多次定时触发时，若接口最新交易日并未比本地 data.json 已有数据更新，
# 说明没有新数据可抓（接口尚未发布/当天本就无新交易日），直接跳过，
# 避免重复抓取、重复覆盖产生无意义提交。手动强制模式（FORCE_UPDATE=1）
# 跳过此检查，尊重用户明确的重抓意图。
if not FORCE_UPDATE:
    has_new = False
    try:
        with open("data.json", encoding="utf-8") as f:
            old = json.load(f)
        old_indices = old.get("indices") or {}
    except (OSError, ValueError):
        old_indices = {}
    for c, series in data["indices"].items():
        if not series:
            has_new = True
            break
        last_api_date = series[-1]["date"]
        old_series = old_indices.get(c) or []
        last_local_date = old_series[-1]["date"] if old_series else ""
        if last_api_date > last_local_date:
            has_new = True
            break
    if not has_new:
        print("接口最新交易日未更新（无新数据），跳过本次写入。")
        sys.exit(0)
# ============ 幂等检查结束 ============

# 结果校验：任一只指数有效条数过低，视为接口异常，中止以免覆盖上一版 data.json
# 定时模式（FORCE_UPDATE=0）保持严格下限 400 条；手动强制模式放宽到 50 条，
# 仅防止完全空数据污染，避免手动更新被 400 条下限卡住。
MIN_RECORDS = 50 if FORCE_UPDATE else 400
for c, series in data["indices"].items():
    if len(series) < MIN_RECORDS:
        print(f"校验失败：{c} 有效交易日仅 {len(series)} 条，低于下限 {MIN_RECORDS}，"
              f"疑似接口异常（空数据/结构变更），已中止写入以避免污染数据。", file=sys.stderr)
        sys.exit(1)

with open("data.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)