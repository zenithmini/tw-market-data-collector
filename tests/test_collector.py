import io
import datetime as dt
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch
import collector as c

class CollectorTests(unittest.TestCase):
    def test_date_weekend_and_before_close(self):
        self.assertEqual(c.expected_date(dt.datetime(2026,12,20,12,tzinfo=dt.timezone.utc)), '2026-12-18')
        self.assertEqual(c.expected_date(dt.datetime(2026,12,21,2,tzinfo=dt.timezone.utc)), '2026-12-18')
        self.assertEqual(c.expected_date(dt.datetime(2026,12,25,12,tzinfo=dt.timezone.utc)), '2026-12-24')
    def test_roc_date(self):
        self.assertEqual(c.normalize_date('115/12/18'),'2026-12-18')
    def test_retry_transient_only(self):
        calls=[]; waits=[]
        def request(req,timeout):
            calls.append(timeout)
            if len(calls)<3: raise HTTPError(req.full_url,520,'temporary',{},None)
            return io.BytesIO(b'{"ok":true}')
        self.assertEqual(c.fetch_json('https://example.test',opener=request,pause=waits.append),{'ok':True})
        self.assertEqual(calls,[25]*3);self.assertEqual(waits,[2,4])
    def test_no_retry_permanent(self):
        calls=[]
        def request(req,timeout):
            calls.append(timeout);raise HTTPError(req.full_url,403,'forbidden',{},None)
        with self.assertRaises(HTTPError):c.fetch_json('https://example.test',opener=request,pause=lambda _:None)
        self.assertEqual(len(calls),1)
    def test_reject_old_table(self):
        with self.assertRaisesRegex(c.InvalidData,'Stale'):
            c.parse_tpex_table({'stat':'ok','date':'20261217','tables':[]},'2026-12-18')
    def test_reject_mixed_open_api_dates(self):
        with self.assertRaisesRegex(c.InvalidData,'stale/mixed'):
            c.parse_tpex_open([{'Date':'1151217','SecuritiesCompanyCode':'1001'}],'2026-12-18')
    def test_unique_and_ohlc(self):
        record=dict(code='1001',name='fixture',open=10,high=12,low=9,close=11,volume=100,turnover=1100,transactions=1)
        rows=c.validated_rows('TPEx','2026-12-18',[record],minimum=1)
        self.assertEqual(len(rows),1)
        with self.assertRaisesRegex(c.InvalidData,'duplicate'):c.validated_rows('TPEx','2026-12-18',[record,record],minimum=1)
        with self.assertRaisesRegex(c.InvalidData,'OHLC'):c.validated_rows('TPEx','2026-12-18',[dict(record,high=8)],minimum=1)
        with self.assertRaisesRegex(c.InvalidData,'insufficient'):c.validated_rows('TPEx','2026-12-18',[record],minimum=2)
    def test_fallback_requires_exact_date(self):
        with patch.object(c,'parse_tpex_open',return_value=[{'date':'2026-12-18'}]) as fallback:
            def fetch(url):
                if url.startswith(c.TPEX_TABLE_URL):raise URLError('timeout')
                return []
            _,source=c.collect_tpex('2026-12-18',fetch=fetch)
            self.assertEqual(source,'TPEx OpenAPI');fallback.assert_called_once_with([],'2026-12-18')

if __name__=='__main__':unittest.main()
