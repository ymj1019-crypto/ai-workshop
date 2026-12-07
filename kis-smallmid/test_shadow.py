import io
import os
import sqlite3
import unittest
from datetime import date, datetime
from unittest.mock import patch
from pathlib import Path

from shadow import KST, PROTINA, run, quote, parse_master, LAYOUT


class SmallmidTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,8,9,15,tzinfo=KST)
        self.env=patch.dict(os.environ,{"DRY_RUN":"true"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE sm_config(id INTEGER PRIMARY KEY,capital INTEGER)")
        self.db.execute("CREATE TABLE sm_entry(day,code PRIMARY KEY,sector,pattern,qty,price,cost,notional)")
        codes=[str(110000+i) for i in range(22)]
        self.c=codes[0]
        self.masters={c:("KOSDAQ",date(2020,1,1),10000000) for c in codes}
        price={"rt_cd":"0","output":{"iscd_stat_cls_code":"00","vi_cls_code":"N",
            "mrkt_warn_cls_code":"00","stck_shrn_iscd":self.c,"stck_prpr":"20000",
            "stck_oprc":"20000","aspr_unit":"10","stck_mxpr":"26000",
            **dict.fromkeys(("temp_stop_yn","mang_issu_cls_code","invt_caful_yn","short_over_yn","sltr_yn"),"N")}}
        book={"rt_cd":"0","output2":{"stck_shrn_iscd": self.c},"output1":{"aspr_acpt_hour":"091500","bidp1":"19990",
            "askp1":"20000","askp2":"20010","askp3":"20020",
            "askp_rsqn1":"100","askp_rsqn2":"110","askp_rsqn3":"120"}}
        self.d={"session":"2026-12-08","prev_session":"2026-12-07","master_session":"2026-12-08",
            "v3_session":"2026-12-08","v3_top60":[str(210000+i) for i in range(60)],
            "reviewed_normal_status_codes":["00"],"reviewed_inactive_vi_codes":["N"],
            "reviewed_master_share_scales":{"KOSPI":1,"KOSDAQ":1}, "ledger_base":1500000,"risk_paused":False,"kosdaq_above_ma60":True,
            "rows":[{"code":c,"asof":"2026-12-07","close":20000,"shares_normalized":10000000,
                "adv20":10000000000,"listed_sessions":200,"sector":"SEC","p1":c==self.c,
                "p2":c==self.c} for c in codes],
            "snapshots":{self.c:{"price_at":self.now.isoformat(),"price":price,"book":book}}}
        self.price=price["output"]
        self.book=book["output1"]

    def run_sm(self):
        return run(self.d,self.db,self.masters,self.now)

    def assert_block(self, reason):
        r=self.run_sm()
        self.assertEqual(r["orders_sent"],0)
        self.assertFalse(r["entries"])
        self.assertGreaterEqual(r["rejects"].get(reason,0),1)

    def test_dry_run_false(self):
        with patch.dict(os.environ,{"DRY_RUN":"false"}), self.assertRaisesRegex(ValueError,"DRY_RUN"):
            self.run_sm()

    def test_entry_and_idempotence(self):
        r=self.run_sm()
        self.assertEqual((r["orders_sent"],len(r["entries"]),r["entries"][0]["pattern"]),(0,1,"P1"))
        self.assert_block("F_HELD")

    def test_time(self):
        self.now=self.now.replace(minute=14)
        self.assert_block("F_TIME")

    def test_master_risk(self):
        self.masters.pop(self.c)
        self.assert_block("F_RISK_FLAG")

    def test_duplicate_v3(self):
        self.d["v3_top60"][0]=self.c
        self.assert_block("F_DUP_V3")

    def test_duplicate_protina(self):
        code=next(iter(PROTINA))
        self.d["rows"][0]["code"]=code
        self.masters[code]=self.masters.pop(self.c)
        self.assert_block("F_DUP_PROTINA")

    def test_stale_exclusion(self):
        self.d["v3_session"]="2026-12-07"
        with self.assertRaisesRegex(ValueError,"v3 exclusion"):
            self.run_sm()

    def test_refuses_missing_price_flag(self):
        del self.price["temp_stop_yn"]
        self.assert_block("F_RISK_LIVE")

    def test_vi(self):
        self.price["vi_cls_code"]="Y"
        self.assert_block("F_VI_WAIT")

    def test_unknown_normal_status(self):
        self.price["iscd_stat_cls_code"]="51"
        self.assert_block("F_RISK_LIVE")

    def test_gap_boundary(self):
        self.price["stck_oprc"]="20600"
        self.assert_block("F_GAP_UP")

    def test_missing_quote(self):
        self.d["snapshots"][self.c].pop("book")
        self.assert_block("F_NOQUOTE")

    def test_stale_quote(self):
        self.book["aspr_acpt_hour"]="090959"
        self.assert_block("F_NOQUOTE")

    def test_tick_spread(self):
        self.book["bidp1"]="19960"
        self.assert_block("F_SPREAD")

    def test_percent_spread(self):
        b={**self.book, "bidp1":"9970", "askp1":"10020", "askp2":"10040", "askp3":"10060"}
        self.assertEqual(quote({"rt_cd":"0","output1":b},self.now,20,10000,10000,13000)[0],"F_SPREAD")

    def test_depth_resize(self):
        self.book.update(askp_rsqn1="3",askp_rsqn2="2",askp_rsqn3="1")
        self.assertEqual(self.run_sm()["entries"][0]["qty"],2)

    def test_depth_refuse(self):
        self.book.update(askp_rsqn1="1",askp_rsqn2="0",askp_rsqn3="0")
        self.assert_block("F_DEPTH")

    def test_mismatched_quote_code(self):
        self.d["snapshots"][self.c]["book"]["output2"]["stck_shrn_iscd"]="951999"
        self.assert_block("F_NOQUOTE")

    def test_master_share_mismatch(self):
        self.d["rows"][0]["shares_normalized"]=25000000
        self.assert_block("F_MCAP_SOURCE")

    def test_cp949_master_layouts(self):
        for market,(size,etp,flags,warn,listed,shares) in LAYOUT.items():
            tail=list("0"*size)
            tail[:2]="ST"
            tail[listed:listed+8]="20190501"
            tail[shares:shares+15]="000000001234567"
            for i in flags: tail[i]="N"
            common=f"{self.c:<9}KRP000000000테스트"+"".join(tail)
            tail[flags[4]]="Y"
            blocked=f"{'234567':<9}KRP000000001주의종목"+"".join(tail)
            source=(common+"\n"+blocked+"\n").encode("cp949").decode("cp949")
            with patch.object(Path,"open",return_value=io.StringIO(source)):
                found=parse_master("test.mst",market)
            self.assertEqual(found,{self.c:(market,date(2019,5,1),1234567)})

    def test_market_and_kill(self):
        self.d["kosdaq_above_ma60"]=False
        self.assert_block("F_MARKET")
        self.d["kosdaq_above_ma60"]=True
        self.d["risk_paused"]=True
        self.assert_block("F_KILL")


if __name__=="__main__":
    unittest.main()
