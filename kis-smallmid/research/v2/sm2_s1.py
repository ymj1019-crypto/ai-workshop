"""Research only: first-stage retrospective signals, with holdout unopened."""
from __future__ import annotations
import argparse
from datetime import date
import json
from pathlib import Path
import numpy as np
import pandas as pd
from .corporate_actions import build_factor
from .data_loader import build_pit, load_marcap
from .regime import IndexGate
from .run import load_index
from .tags import is_common_stock

START, END = pd.Timestamp("2021-12-01"), pd.Timestamp("2024-11-30")
PROTINA = {"468530", "950160", "226950", "310210", "290650", "141080", "298380", "086520"}
SEED, NBOOT = 42, 10_000


def interval(daily, *, rng_seed=SEED, block=20):
    """Moving block bootstrap over sessions (not individual stock picks)."""
    x = np.asarray(daily, float).reshape(-1, 2)
    n = len(x)
    if n < 2 * block or x[:, 1].sum() == 0:
        return None
    rng = np.random.default_rng(rng_seed)
    starts = rng.integers(0, n - block + 1, (NBOOT, (n + block - 1) // block))
    sample = (starts[:, :, None] + np.arange(block)).reshape(NBOOT, -1)[:, :n]
    num, den = x[sample].sum(axis=1).T
    return np.percentile(num[den > 0] / den[den > 0], [2.5, 97.5]).tolist()


def feature_group(g, calendar, index, proxy, open_states):
    code = g.code.iloc[0]
    g = g.set_index("ds").reindex(calendar)
    valid = g.valid_bar.fillna(False).astype(bool)
    close = g.adj_close.where(valid)
    prev = close.shift()
    high = g.adj_high.where(valid)
    amount = g.amount.where(valid)
    volume = g.volume.where(valid)
    ma = {n: close.rolling(n).mean() for n in (10, 20, 50, 60, 150, 200)}
    hh = {n: high.shift().rolling(n).max() for n in (20, 60, 120, 250)}
    adv = amount.rolling(20).mean()
    ret = close.pct_change(fill_method=None)
    breadth = (valid & g.marcap.between(150e9, 2e12) & g.close.between(2000, 200000)
               & adv.between(3e9, 50e9) & ~proxy & ~g.basis_break.fillna(False).astype(bool))
    if code in PROTINA:
        breadth &= False
    age = valid.cumsum()
    u2 = breadth & age.ge(260)
    u3 = breadth & age.ge(60) & adv.ge(5e9)
    depth = 1 - close / hh[20]
    sm2 = (u2 & close.gt(ma[50]) & ma[50].gt(ma[150]) & ma[150].gt(ma[200])
           & ma[200].gt(ma[200].shift(20)) & close.ge(.75 * hh[250])
           & depth.between(.03, .10) & close.gt(ma[10]) & prev.le(ma[10].shift())
           & volume.le(1.2 * volume.shift().rolling(20).mean())
           & ret.le(.08) & (close / ma[20] - 1).le(.18) & amount.ge(3e9))
    # Market returns are aligned to the exchange sessions, not a security's
    # potentially gappy observation dates. Use the listing market as of D.
    b = index["KOSDAQ"].pct_change(fill_method=None).where(
        g.market.eq("KSQ"), index["KOSPI"].pct_change(fill_method=None))
    rs = {n: close.pct_change(n, fill_method=None) -
          index["KOSDAQ"].pct_change(n, fill_method=None).where(
              g.market.eq("KSQ"), index["KOSPI"].pct_change(n, fill_method=None))
          for n in (20, 60, 120)}
    ir = rs[60] / ((ret - b).rolling(60).std() * np.sqrt(60))
    # 126-session window: fit on the earlier 105 sessions, score the
    # trailing 21 with the held-back coefficients (same-window sum is zero).
    rm, bm = ret.rolling(105), b.rolling(105)
    beta = (rm.cov(b) / bm.var()).shift(21)
    alpha = rm.mean().shift(21) - beta * bm.mean().shift(21)
    res_sd = (rm.var().shift(21) - beta.pow(2) * bm.var().shift(21)).clip(lower=0).pow(.5)
    resid = (ret.rolling(21).sum() - 21 * alpha - beta * b.rolling(21).sum()) / res_sd.where(res_sd > 0)
    prox = sum(close / hh[n] for n in (20, 60, 120)) / 3
    acc = amount.rolling(5).mean() / adv - 1
    rawopen = g.open.where(valid).shift(-1)
    adjopen = (g.open * g.adj_factor).where(valid).shift(-1)
    gap = rawopen / g.close - 1
    breaks = g.basis_break.fillna(False).astype(int).cumsum()
    out = pd.DataFrame({"code": code, "u2":u2, "u3":u3, "s2":sm2,
        "market_open": open_states, "gap":gap, "trend":close.gt(ma[60]),
        "logcap":np.log(g.marcap.where(g.marcap.gt(0))),
        "C1":rs[20], "C2":rs[60], "C3":rs[120], "C5":ir, "C6":resid, "C7":prox, "C8":acc})
    out = out.loc[(out.u2 | out.u3) & (out.index >= START)]
    for h in range(1, 41):
        gross = (close.shift(-h) / adjopen)
        out[f"h{h}"] = (gross.where((breaks.shift(-h) - breaks).eq(0)) - 1).reindex(out.index)
    return out.replace([np.inf, -np.inf], np.nan)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--kospi-index", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args=ap.parse_args()
    # Read no equity observations past the training boundary.
    raw=load_marcap(args.data_dir, range(2020,2025), downcast=False)
    raw=raw.loc[(raw.Date < END + pd.Timedelta(days=1)) & raw.MarketId.isin(["STK","KSQ"])]
    by_name=raw[["Code","Name"]].drop_duplicates()
    by_name["common"]=[is_common_stock(c,n) for c,n in zip(by_name.Code,by_name.Name)]
    raw=raw.merge(by_name, on=["Code","Name"], validate="many_to_one")
    raw=raw.loc[raw.common].drop(columns="common")
    raw["ref_close"]=raw.Close - raw.Changes
    proxy=(raw.sort_values(["Date","Amount","Code"],ascending=[True,False,True])
        .groupby("Date",sort=False).head(60)[["Date","Code"]])
    proxy_by_code={code: pd.DatetimeIndex(f.Date) for code,f in proxy.groupby("Code")}
    lo=raw.Close * raw.Stocks
    keep=set(raw.loc[lo.between(150e9,2e12),"Code"])
    raw=raw[raw.Code.isin(keep)]
    print("input rows",len(raw), "codes",len(keep),flush=True)
    pit=build_factor(build_pit(raw, desc=None, delisting=None))
    del raw
    pit["ds"]=pd.to_datetime(pit.session_date)
    pit["valid_bar"]=pit.valid_bar & ~pit.basis_break
    pit["marcap"]=pit.close * pit.shares_outstanding
    kq=load_index(sorted(args.data_dir.glob("kq-*.csv")))
    ksf=pd.read_csv(args.kospi_index,dtype={"Date":str})
    kds=pd.to_datetime(ksf.Date,format="mixed",errors="raise")
    if kds.duplicated().any():
        raise ValueError("duplicate KOSPI sessions")
    ks=dict(zip(kds.dt.date,ksf.Close))
    calendar=pd.DatetimeIndex([d for d in kq if date(2020,1,1)<=d<=END.date()])
    index=pd.DataFrame({"KOSDAQ":pd.Series(kq),"KOSPI":pd.Series(ks)})
    index.index=pd.to_datetime(index.index)
    index=index.reindex(calendar)
    # 2-state documented first-stage approximation. The index gate reads
    # completed closes; D state is known at the prospective D+1 open.
    gate=IndexGate({d:v for d,v in kq.items() if d<=END.date()},60,2)
    states=pd.Series([gate.allow_new(d.date()) for d in calendar],index=calendar).eq(True)
    blocks=[]
    for code,g in pit.groupby("code",sort=True):
        pr=pd.Series(calendar.isin(proxy_by_code.get(code,[])),index=calendar)
        blocks.append(feature_group(g,calendar,index,pr,states))
    x=pd.concat(blocks)
    del pit, blocks
    train=calendar[calendar>=START]
    # 20-session purge; the holdout and its 20-session embargo are not opened.
    t=train[:-20]
    x=x.loc[x.index.isin(t)].copy()
    x["day"]=x.index
    def by_day(frame, column):
        return frame.groupby("day")[column].agg(["sum","count"]).reindex(t,fill_value=0)
    eligible=x.groupby("day")["u2"].sum().reindex(t,fill_value=0)
    picks=x.loc[x.s2 & x.market_open & x["day"].map(eligible).ge(20)].copy()
    fill2=picks.loc[picks.h20.notna()].copy()
    fill2["net"] = (1+fill2.h20)*(1-.00365)/(1+.00165)-1
    fill2["stress"]=(1+fill2.h20)*(1-.0068)/(1+.0033)-1
    a={"signals":len(picks),"usable":len(fill2),"gap_pass":int(fill2.gap.between(-.03,.03).sum()),"mean20_net":float(fill2.net.mean()),
       "ci":interval(by_day(fill2,"net")),"mean20_stress":float(fill2.stress.mean()),
       "ci_stress":interval(by_day(fill2,"stress")),
       "years":{str(y):{"n":len(g),"net":float(g.net.mean())} for y,g in fill2.groupby(fill2.index.year)},
       "universe_lt40_fraction":float((eligible<40).mean())}
    # Score on the D-close universe. Market state is applied to monthly picks,
    # not to the all-dates diagnostic rank correlations.
    u3=x.loc[x.u3].copy()
    u3=u3.loc[u3.groupby("day").code.transform("size").ge(20)].copy()
    c=["C1","C2","C3","C5","C6","C7","C8"]
    gg=u3.groupby("day")[c]
    lo=gg.transform("quantile",q=.01)
    hi=gg.transform("quantile",q=.99)
    cl=u3[c].clip(lo,hi,axis=None)
    ranks=cl.groupby(u3.day).rank(pct=True)
    u3["score"]=ranks.mean(axis=1).where(cl.notna().sum(axis=1).ge(6))
    u3=u3.dropna(subset=["score"])
    print("eligible u2/u3", int(x.u2.sum()), int(x.u3.sum()), "score rows",len(u3),flush=True)
    corr=pd.Series(dtype=float,index=pd.DatetimeIndex([])); all_ic={}
    for h in range(1,41):
        z=u3[["day","score",f"h{h}"]].dropna()
        rr=z.groupby("day")[["score",f"h{h}"]].rank()
        ic=pd.Series(dtype=float,index=pd.DatetimeIndex([]))
        if not rr.empty:
            ic=rr.groupby(z.day).apply(lambda g:g.score.corr(g[f"h{h}"]) if len(g)>=20 else np.nan).dropna()
        all_ic[str(h)]=float(ic.mean())
        if h==20:
            corr=ic
    icday=pd.DataFrame({"sum":corr,"count":1}).reindex(t,fill_value=0)
    rank=u3.groupby("day").score.rank(pct=True)
    u3["bucket"]=np.ceil(rank*10).astype(int).clip(1,10)
    d20=u3.groupby(["day","bucket"]).h20.mean().groupby("bucket").mean()
    month_end=pd.Series(calendar,index=calendar).dt.to_period("M").ne(
        pd.Series(calendar,index=calendar).shift(-1).dt.to_period("M"))
    top_rank=u3.groupby("day").score.rank(pct=True,ascending=False)
    monthly=u3.loc[u3.day.map(month_end) & u3.market_open & u3.trend & top_rank.le(.10)].copy()
    fill3=monthly.loc[monthly.gap.between(-.03,.05) & monthly.h20.notna()].copy()
    fill3["net"]=(1+fill3.h20)*(1-.00365)/(1+.00165)-1
    b={"n20_ic_days":len(corr),"score_rows":len(u3),"ic20":all_ic["20"],"ic_curve":all_ic,
       "ic20_ci":interval(icday),"ic20_years":{str(y):float(g.mean()) for y,g in corr.groupby(corr.index.year)},
       "decile20":{str(k):float(v) for k,v in d20.items()},
       "cap_corr":(float(u3.groupby("day").apply(lambda g:g.score.corr(g.logcap),include_groups=False).mean()) if len(u3) else None),
       "monthly_signal_candidates":len(monthly),"monthly_usable":len(fill3),
       "monthly_mean20_net":float(fill3.net.mean()),"monthly_ci":interval(by_day(fill3,"net"))}
    out={"provenance":"MEASURED / PROVISIONAL / G0_FAIL",
         "first_training_signal":str(t[0].date()),"last_training_signal":str(t[-1].date()),
         "training_sessions":len(t),"missing_kospi_sessions":int(index.KOSPI.isna().sum()),
         "SM2-02":a,"SM2-03":b}
    def clean(obj):
        if isinstance(obj, dict):
            return {k: clean(v) for k,v in obj.items()}
        return None if isinstance(obj,float) and not np.isfinite(obj) else obj
    out=clean(out)
    args.out.write_text(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    print(json.dumps(out,indent=2))


if __name__=="__main__":
    main()
