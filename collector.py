#!/usr/bin/env python3
"""Read-only Taiwan market collector. No strategy or service credentials."""
import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo('Asia/Taipei')
# TWSE annual trading calendars: https://www.twse.com.tw/holidaySchedule/holidaySchedule?response=html
CLOSED = frozenset('''2026-01-01 2026-02-12 2026-02-13 2026-02-15 2026-02-16 2026-02-17 2026-02-18 2026-02-19 2026-02-20 2026-02-27 2026-02-28 2026-04-03 2026-04-04 2026-04-05 2026-04-06 2026-05-01 2026-06-19 2026-09-25 2026-09-28 2026-10-09 2026-10-10 2026-10-25 2026-10-26 2026-12-25 2027-01-01 2027-02-02 2027-02-03 2027-02-04 2027-02-05 2027-02-06 2027-02-07 2027-02-08 2027-02-09 2027-02-10 2027-02-28 2027-03-01 2027-04-04 2027-04-05 2027-04-06 2027-04-30 2027-05-01 2027-06-09 2027-09-15 2027-09-28 2027-10-10 2027-10-11 2027-10-25 2027-12-24 2027-12-25 2027-12-31'''.split())
TWSE_URL = 'https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX'
TPEX_TABLE_URL = 'https://www.tpex.org.tw/www/zh-tw/afterTrading/otc'
TPEX_OPEN_URL = 'https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes'
PATTERNS = {'TWSE': re.compile(r'(?:\d{4,6}|\d{4,5}[A-Z])\Z'), 'TPEx': re.compile(r'(?:\d{4}|00\d{3}[A-Z0-9])\Z')}
MINIMUM = {'TWSE': 1000, 'TPEx': 700}
KEYS = ('code','name','open','high','low','close','volume','turnover','transactions')
MAX_BYTES = 20_000_000

class InvalidData(Exception): pass

def trading_day(day, additional=()):
    return day.weekday() < 5 and day.isoformat() not in CLOSED and day.isoformat() not in additional

def expected_date(now=None, additional=()):
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(TAIPEI)
    day = now.date() - dt.timedelta(days=int(now.hour < 18))
    for _ in range(370):
        if trading_day(day, additional): return day.isoformat()
        day -= dt.timedelta(days=1)
    raise InvalidData('No expected trading session found')

def normalize_date(raw):
    s = re.sub(r'[^0-9]', '', str(raw or ''))
    if len(s) not in (7, 8): raise InvalidData('Missing/invalid trading date')
    yr = int(s[:-4]) + (1911 if len(s)==7 else 0)
    try: return dt.date(yr, int(s[-4:-2]), int(s[-2:])).isoformat()
    except ValueError as exc: raise InvalidData('Invalid trading date') from exc

def fetch_json(url, *, attempts=3, timeout=25, opener=urlopen, pause=time.sleep):
    """Only retry transport errors, rate limiting and transient HTTP statuses."""
    for i in range(attempts):
        try:
            req = Request(url, headers={'User-Agent':'TaiwanMarketCollector/1.0', 'Accept':'application/json', 'Cache-Control':'no-cache', 'Accept-Language':'zh-TW,zh;q=0.9'})
            with opener(req, timeout=timeout) as res:
                raw = res.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES: raise InvalidData('Response exceeds byte limit')
            try: return json.loads(raw)
            except (ValueError, UnicodeError) as exc: raise InvalidData('Response is not JSON') from exc
        except HTTPError as exc:
            if exc.code not in (408, 425, 429) and not 500 <= exc.code <= 599: raise
            if i == attempts - 1: raise
            delay = min(30, 2 ** (i + 1))
            retry_after = exc.headers.get('Retry-After') if exc.headers else None
            if retry_after and retry_after.isdigit(): delay = min(30, max(delay, int(retry_after)))
        except (URLError, TimeoutError, socket.timeout, ConnectionError):
            if i == attempts - 1: raise
            delay = min(30, 2 ** (i + 1))
        pause(delay)
    raise RuntimeError('Unreachable')

def number(raw):
    if raw is None or isinstance(raw, bool): raise ValueError('missing number')
    text = re.sub(r'[,\s]', '', str(raw))
    value = float(text)
    if not math.isfinite(value): raise ValueError('non-finite number')
    return value

def validated_rows(market, date, records, minimum=None):
    output = {}
    for record in records:
        if not isinstance(record, dict): continue
        code = str(record.get('code') or '').strip().upper()
        if not PATTERNS[market].fullmatch(code): continue
        name = str(record.get('name') or '').strip()
        try: prices = [number(record.get(k)) for k in KEYS[2:6]]; counts = [number(record.get(k)) for k in KEYS[6:]]
        except (ValueError, TypeError, OverflowError): continue  # halted/nontraded instruments may have dashes
        if not name or min(prices) <= 0 or any(n < 0 or not n.is_integer() or n > 2**53-1 for n in counts): continue
        op, hi, lo, cl = prices
        if hi < max(op, lo, cl) or lo > min(op, hi, cl): raise InvalidData(f'{market}: incoherent OHLC')
        if code in output: raise InvalidData(f'{market}: duplicate security')
        output[code] = dict(zip(KEYS, (code, name, *prices, *map(int, counts))), market=market, date=date)
    if len(output) < (MINIMUM[market] if minimum is None else minimum): raise InvalidData(f'{market}: insufficient unique rows ({len(output)})')
    return [output[code] for code in sorted(output)]

def date_table_records(payload, date, names):
    if not isinstance(payload, dict) or str(payload.get('stat','')).lower() != 'ok' or not isinstance(payload.get('tables'), list): raise InvalidData('Invalid dated table response')
    if normalize_date(payload.get('date')) != date: raise InvalidData(f'Stale/mixed date; expected {date}')
    records = []
    matched = False
    for table in payload['tables']:
        if not isinstance(table, dict) or not isinstance(table.get('fields'), list) or not isinstance(table.get('data'), list): continue
        fields = [str(x).strip() for x in table['fields']]
        if not all(x in fields for x in names): continue
        matched = True
        indices = [fields.index(x) for x in names]
        records.extend(dict(zip(KEYS, (r[i] for i in indices))) for r in table['data'] if isinstance(r,list) and len(r)>max(indices))
    if not matched: raise InvalidData('Required table fields missing')
    return records

TWSE_FIELDS = ('證券代號','證券名稱','開盤價','最高價','最低價','收盤價','成交股數','成交金額','成交筆數')
TPEX_FIELDS = ('代號','名稱','開盤','最高','最低','收盤','成交股數','成交金額(元)','成交筆數')
TPEX_OPEN_FIELDS = ('SecuritiesCompanyCode','CompanyName','Open','High','Low','Close','TradingShares','TransactionAmount','TransactionNumber')

def parse_twse(payload, date):
    return validated_rows('TWSE', date, date_table_records(payload,date,TWSE_FIELDS))

def parse_tpex_table(payload, date):
    return validated_rows('TPEx', date, date_table_records(payload,date,TPEX_FIELDS))

def parse_tpex_open(payload, date):
    if not isinstance(payload,list) or len(payload)>20_000: raise InvalidData('Invalid TPEx OpenAPI response')
    records = []
    for r in payload:
        if not isinstance(r,dict) or not PATTERNS['TPEx'].fullmatch(str(r.get('SecuritiesCompanyCode') or '').strip().upper()): continue
        if normalize_date(r.get('Date')) != date: raise InvalidData(f'TPEx OpenAPI: stale/mixed date; expected {date}')
        records.append(dict(zip(KEYS,(r.get(k) for k in TPEX_OPEN_FIELDS))))
    return validated_rows('TPEx',date,records)

def collect_twse(date, fetch=fetch_json):
    url = TWSE_URL+'?'+urlencode({'date':date.replace('-',''),'type':'ALLBUT0999','response':'json'})
    return parse_twse(fetch(url),date), 'TWSE dated report'

def error_label(exc):
    if isinstance(exc,HTTPError): return f'HTTP {exc.code}'
    if isinstance(exc,InvalidData): return str(exc)
    if isinstance(exc,(TimeoutError,socket.timeout)) or isinstance(getattr(exc,'reason',None), (TimeoutError,socket.timeout)): return 'network timeout'
    return type(exc).__name__

def collect_tpex(date, fetch=fetch_json):
    year,month,day = map(int,date.split('-'))
    url = TPEX_TABLE_URL+'?'+urlencode({'date':f'{year-1911}/{month:02}/{day:02}','type':'EW','id':'','response':'json'})
    try: return parse_tpex_table(fetch(url),date), 'TPEx dated report'
    except (InvalidData,HTTPError,URLError,TimeoutError,ConnectionError) as first:
        # Latest OpenAPI is an independent endpoint, but cannot substitute old data.
        print(f'TPEx primary unavailable ({error_label(first)}); checking dated OpenAPI fallback',flush=True)
        try: return parse_tpex_open(fetch(TPEX_OPEN_URL),date), 'TPEx OpenAPI'
        except (InvalidData,HTTPError,URLError,TimeoutError,ConnectionError) as second:
            raise InvalidData(f'TPEx both sources failed: {error_label(first)}; {error_label(second)}') from second

def collect(date):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        t = executor.submit(collect_twse,date); o = executor.submit(collect_tpex,date)
        twse,twse_source=t.result();tpex,tpex_source=o.result()
    rows=twse+tpex
    body=json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode()
    manifest={'version':2,'market':'TWSE+TPEx','dataDate':date,'rowCount':len(rows),'markets':{'TWSE':{'dataDate':date,'rowCount':len(twse),'source':twse_source},'TPEx':{'dataDate':date,'rowCount':len(tpex),'source':tpex_source}},'byteSize':len(body),'sha256':hashlib.sha256(body).hexdigest()}
    return manifest, body, tpex

def tpex_compatible_source(date, rows):
    # Preserve the existing private ingest format; never include trading logic.
    table=[[r['code'],r['name'],r['close'],'',r['open'],r['high'],r['low'],r['volume'],r['turnover'],r['transactions']] for r in rows]
    return {'version':1,'dataDate':date,'expectedDataDate':date,'fetchedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'rowCount':len(table),'payload':{'stat':'ok','date':date.replace('-',''),'tables':[{'data':table}]}}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date',help='Optional past trading date YYYY-MM-DD')
    parser.add_argument('--output-dir', type=Path,help='Optional local-only data folder (no network write)')
    args=parser.parse_args()
    closed={v.strip() for v in os.environ.get('DATA_CENTER_CLOSED_DATES','').split(',') if v.strip()}
    expected=expected_date(additional=closed)
    date=args.date or expected
    if dt.date.fromisoformat(date).isoformat() != date or date > expected or not trading_day(dt.date.fromisoformat(date),closed): parser.error(f'Date must be a completed trading session (latest {expected})')
    try: manifest,body,tpex=collect(date)
    except (InvalidData,HTTPError,URLError,TimeoutError,ConnectionError) as exc:
        print(f'Collection failed: {error_label(exc)}',flush=True);return 1
    if args.output_dir:
        args.output_dir.mkdir(parents=True,exist_ok=True)
        for name,data in [('snapshot.json',body),('manifest.json',json.dumps(manifest,ensure_ascii=False).encode()),('tpex-source.json',json.dumps(tpex_compatible_source(date,tpex),ensure_ascii=False,separators=(',',':')).encode())]:
            dest=args.output_dir/name;tmp=dest.with_suffix('.tmp');tmp.write_bytes(data);tmp.replace(dest)
    print(json.dumps(manifest,ensure_ascii=False),flush=True)
    return 0

if __name__=='__main__': raise SystemExit(main())
