#!/usr/bin/env python3
"""Offline daily research only. Derived from replay.py SHA256 200f1d1727906708cc0e0ed1096c1749f043d7751df296d751eb49d37829ac8a.
No API, account, order, or scheduler code. Run from the directory containing kq-YEAR.csv and the dated listings.
"""
from hashlib import sha256
from bisect import bisect_left
import pandas as pd, numpy as np, math, json, itertools
from collections import Counter
from pathlib import Path
import argparse
P=argparse.ArgumentParser()
P.add_argument('--marcap',type=Path,default=Path('../abc-replay'))
P.add_argument('--base',type=float,required=True,help='hypothetical starting NAV in KRW, not published')
P.add_argument('--legacy',action='store_true',help='use original 2021-03 warm-up for exact v1 comparison')
P.add_argument('--output',type=Path,default=Path('results_v2.json'))
P.add_argument('--only',choices=('all','E0'),default='all')
args=P.parse_args()
assert math.isfinite(args.base) and args.base>0
warm='2021-03-01' if args.legacy else '2015-01-01'
years=range(int(warm[:4]),2027)
start='2021-12-01'; end='2026-11-30'; three='2023-12-01'
idx=pd.concat([pd.read_csv(f'kq-{y}.csv',parse_dates=['Date']).set_index('Date').Close for y in years]).sort_index()
assert not idx.index.has_duplicates
cols='Code Name MarketId Date Close Open High Low Volume Amount Marcap Stocks Changes'.split()
raw=pd.concat([pd.read_parquet(args.marcap/f'marcap-{y}.parquet',columns=cols) for y in years],ignore_index=True)
raw=raw[raw.MarketId.isin(['STK','KSQ']) & raw.Date.between(warm,end)]
raw=raw.sort_values(['Code','Date']).reset_index(drop=True)
assert not raw.duplicated(['Code','Date']).any()
cal=idx.loc[warm:end].index
assert set(raw.Date)==set(cal)
desc=pd.read_csv('desc-2026-11-30.csv',dtype={'Code':str}).drop_duplicates('Code').set_index('Code')
delist=pd.read_csv('delisting-2026-11-30.csv',dtype={'Symbol':str}).rename(columns={'Symbol':'Code'})
delist['listed']=pd.to_datetime(delist.ListingDate,errors='coerce',format='mixed')
delist['delisted']=pd.to_datetime(delist.DelistingDate,errors='coerce',format='mixed')
delist['admin_from']=pd.to_datetime(delist.ArrantEnforceDate,errors='coerce',format='mixed')
delist['admin_to']=pd.to_datetime(delist.ArrantEndDate,errors='coerce',format='mixed')
ddata=delist[delist.delisted.between(warm,end)&delist.Market.isin(['KOSPI','KOSDAQ']) & delist.Kind.eq('보통주')&delist.SecuGroup.eq('주권')].sort_values('delisted').drop_duplicates('Code',keep='last').set_index('Code')
def tag(ind,prod=''):
    import re
    if re.search(r'정보보호|정보 보안|정보보안|사이버.?보안|보안.?솔루션|네트워크.?보안|암호인증|보안소프트웨어',prod): return 'SEC'
    if re.search(r'소프트웨어|시스템 통합|자료처리|정보 서비스|호스팅',ind):return 'SFT'
    if re.search(r'반도체|전자부품|이차전지|광학기기|컴퓨터 및 주변',ind):return 'PRT'
    if re.search(r'전동기|발전기|전기장비|케이블|일반 목적용 기계',ind):return 'PWR'
    if '특수 목적용 기계' in ind:
        if re.search(r'반도체|디스플레이|배터리|이차전지|2차전지|PCB|웨이퍼|OLED',prod,re.I):return 'PRT'
        if re.search(r'로봇|자동화|전력|기계|펌프|밸브|공작|장비',prod):return 'PWR'
    return ''
tags={c:tag(str(a.Industry),str(a.Products)) for c,a in desc.iterrows()}
for c,a in ddata.iterrows():
    if c not in desc.index:tags[c]=tag(str(a.Industry))
raw['sector']=raw.Code.map(tags).fillna('')
raw['sec_ok']=raw.Code.str.fullmatch('[0-9A-Z]{6}') & ~raw.Name.str.contains(r'스팩|SPAC|기업인수목적|리츠|(?:[1-9]?우[B]?)$',regex=True,case=False,na=True)
raw['valid']=(raw.Low>0)&(raw.Volume>0)&(raw.High>=raw[['Open','Close']].max(axis=1))&(raw.Low<=raw[['Open','Close']].min(axis=1))&(raw.Open>0)&(raw.Close>0)
# Historical v3 proxy: prev completed exchange day combined actual cash turnover, before smallcap filtering.
ranked=raw[raw.sec_ok & raw.valid].sort_values(['Date','Amount','Code'],ascending=[True,False,True]).groupby('Date',sort=False).head(60)
top=dict((d,set(x.Code)) for d,x in ranked.groupby('Date'))
eligible_codes=set(raw.loc[raw.sector.ne('')&raw.sec_ok,'Code'])
tagged=raw[raw.Code.isin(eligible_codes) & raw.sec_ok].copy()
scope=tagged[tagged.Date.ge(start)]
def json_counts(s): return {str(k):int(v) for k,v in s.items()}
dates_num=pd.Series(np.arange(len(cal)),index=cal)
tagged['ix']=tagged.Date.map(dates_num)
listed=pd.to_datetime(desc.ListingDate,errors='coerce',format='mixed').to_dict()
listed.update(ddata.listed.dropna().to_dict())
q=tagged.Code.map(listed)
tagged['known_age']=tagged.ix-np.searchsorted(cal.values,q.fillna(cal[-1]+pd.Timedelta(days=1)).values)+1
g=tagged.groupby('Code',sort=False)
prev=g.Close.shift()
prev_stock=g.Stocks.shift()
ref=tagged.Close-tagged.Changes
delta=(ref/prev-1).abs()
shares=(tagged.Stocks/prev_stock-1).abs()
# forward-linked reference ratio; cannot independently verify all KRX basis events
action=tagged.valid & (ref>0)&(prev>0)&(delta>.035)&((shares>.08)|(delta>.29))
tagged['action']=action
tagged['factor']=(prev/ref).where(action,1).groupby(tagged.Code).cumprod()
tagged['basis']=(ref.where(action,prev))
tagged['badbasis']=(delta>.035)&~action
scope=tagged[tagged.Date.ge(start)]
for c in ['Close','High','Low','Open']: tagged['a'+c]=tagged[c]*tagged.factor
tagged['aVolume']=tagged.Volume/tagged.factor
# Risk flags captured by delisting directory only; full dated master unavailable.
af=tagged.Code.map(ddata.admin_from); at=tagged.Code.map(ddata.admin_to)
tagged['admin']=af.notna() & (tagged.Date>=af) & ((tagged.Date<=at)|at.isna())
d=tagged[tagged.valid].copy()
g=d.groupby('Code',sort=False)
def roll(col,n,method='mean',shift=0):
    return g[col].transform(lambda s:getattr(s.shift(shift).rolling(n),method)())
c=d.aClose; p=g.aClose.shift()
ma5=roll('aClose',5); ma10=roll('aClose',10); ma20=roll('aClose',20); ma60=roll('aClose',60)
d['ma20']=ma20
d['adv']=roll('Amount',20)
median=roll('Amount',60,'median')
vol=d.aVolume; v20=roll('aVolume',20)
ma120=roll('aClose',120)
d['ma5']=ma5
def wilder(s):
    s=s.copy(); s.iloc[:]=s.to_numpy()
    z=s.dropna()
    if len(z)<14:return s*np.nan
    seed=z.iloc[:14].mean()
    a=z.iloc[13:].copy(); a.iloc[0]=seed
    return a.ewm(alpha=1/14,adjust=False).mean().reindex(s.index)
chg=c-p; gain=chg.clip(lower=0).groupby(d.Code).transform(wilder); loss=(-chg).clip(lower=0).groupby(d.Code).transform(wilder)
rsi=(100-100/(1+gain/loss)).mask((gain==0)&(loss==0),50)
tr=pd.concat([d.aHigh-d.aLow,(d.aHigh-p).abs(),(d.aLow-p).abs()],axis=1).max(axis=1)
d['atr14']=tr.groupby(d.Code).transform(wilder)
ret=c/p-1
hot=(ret<=.12)&(c/g.aClose.shift(5)<=1.25)&(c<=1.30*ma20)&(rsi<=78)&(vol<=8*v20)
trend=(c>ma60)&(ma20>ma60)&(d.adv>=.9*median)&(roll('badbasis',60,'max')==0)
below=c<ma5
p1=(c>ma5)&(below.groupby(d.Code).shift(1,fill_value=False)|below.groupby(d.Code).shift(2,fill_value=False))&(c>p)&ret.between(-.03,.08)&(c>=.97*ma20)&(np.minimum(d.aLow,g.aLow.shift())<=1.04*ma10)&(vol>=v20)
p2=(c>roll('aHigh',20,'max',1))&(c>p*1.01)&(vol>=1.3*v20)&(c>=.98*ma20)
p3=(c>roll('aHigh',60,'max',1))&(vol>=1.5*v20)
d['pattern']=np.select([p1 & hot & trend,p2 & hot & trend,p3 & hot & trend],['P1','P2','P3'],default='')
d['uni']=(d.Close.between(2000,200000)&d.Marcap.between(150e9,2e12)&d.adv.between(3e9,50e9)&(d.known_age>=60)&~d.admin&d.sector.ne(''))
proto=set('468530 950160 226950 310210 290650 141080 298380 086520'.split())
v3map=set('005930 000660 042700 058470 267260 298040 010120 001440 272210 012450 079550 047810 064350 141080 237690 298380'.split())
# Freeze matrix parameters before evaluation. C base has no absolute minimum;
# C strict uses 2x and 200e8 (§3.3); B additionally requires Close>MA60 (§3.2).
a=dict(patterns=('A',), entry_mode='pullback', sl=.03,tp=.06,tr=.03,
       time_cap=15,ma_exit_days=None,gap_up=.05, amount_mult=2.0,
       amount_min=100e8, atr_max=.04, brk=20)
b=dict(patterns=('B',), sl=.035,tp=.03,tr=.03, time_cap=3,
       tp_frac=1.,tp_ma=True,ma_exit_days=None, amount_min=30e8)
cc=dict(patterns=('C',),sl=.05,tp=.10,tr=.04,time_cap=30,amount_mult=1.5,
        amount_min=0,atr_max=.06,brk=60,max_pos=3,sector_max=1,daily_cap=1)
v2risk=dict(mdd_lock=False,market_gate='ma60_hyst2',streak_stop=3,cooldown_days=2)
matrix={
    'E0':{}, 'E1':dict(mdd_lock=False,streak_stop=3,cooldown_days=2),
    'E2':a, 'E3':dict(a,amount_min=200e8), 'E4':dict(a,amount_min=300e8),
    'E5':dict(a,amount_min=300e8,amount_mult=2.5),
    'E6':dict(a,amount_min=200e8,use_v3_excl=False),
    'E7':dict(a,brk=250),'E8':b,'E9':dict(b,deep=True),
    'E10':cc,'E11':dict(cc,market_exit=True),'E12':dict(cc,market_gate='ma60'),
    'E13':dict(a,amount_min=200e8,market_gate='none'),
    'E14':dict(cc,amount_min=200e8,amount_mult=2.0)
}
matrix={k:(dict(v2risk,**v) if not set(v)&set(v2risk) else {**v2risk,**v})
        if int(k[1:])>=2 else v for k,v in matrix.items()}
for n in (20,60,250):d[f'HH{n}']=roll('aHigh',n,'max',1)
d['ret1']=ret
d['dev20']=c/ma20-1
d['dev5']=c/ma5-1
d['rsi']=rsi
d['atr_ratio']=d.atr14/c
d['v2trend']=(c>ma60)&(ma20>ma60)
d['mrtrend']=(c>ma60)&(ma60>ma120)
buckets={day:{} for day in cal}
experiments=dict((k,{day:[] for day in cal}) for k in list(matrix)[2:])
signal_masks={}
for k,v in list(matrix.items())[2:]:
    pat=v['patterns'][0]
    if pat in ('A','C'):
        maxret,maxdev=(.12,.25) if pat=='A' else (.15,.30)
        signal_masks[k]=d.uni & (d.aClose>d[f'HH{v["brk"]}']) & (
            d.Amount>=v['amount_mult']*d.adv) & (d.Amount>=v['amount_min']) & (
            d.atr_ratio<=v['atr_max']) & d.v2trend & (d.ret1<=maxret) & (d.dev20<=maxdev)
    else:
        dev,rsi_cut=(-.08,25) if v.get('deep') else (-.05,32)
        signal_masks[k]=d.uni & d.mrtrend & (d.Amount>=v['amount_min']) & (
            (d.dev5<=dev)|(d.rsi<=rsi_cut))

sigs={day:[] for day in cal}; uc={}; filt=Counter()
for day,x in d.groupby('Date'):
    topcodes=top[day]|v3map
    u=x[x.uni]; n=len(u)
    excluded=u.Code.isin(topcodes)
    fail=(excluded.sum()/n>.30) if n else True
    u=u[~excluded & ~u.Code.isin(proto)]
    uc[day]=int(len(u))
    if fail:filt['overlap_days']+= day>=pd.Timestamp(start)
    if len(u)<20:filt['thin_days']+=day>=pd.Timestamp(start)
    if not fail and len(u)>=20:
        sigs[day]=list(u[u.pattern.ne('')].sort_values(['pattern','adv','Code'],ascending=[True,False,True])[['Code','sector','pattern','adv','aClose']].itertuples(index=False,name=None))
    # Exclusion-off E6 only removes the top-60/v3 exclusions, not Protina.
    off=x[x.uni & ~x.Code.isin(proto)]
    rows=[]
    if not fail and len(u)>=20:
        rank=u.Amount.rank(pct=True,ascending=False)
        for k in experiments:
            if k=='E6':continue
            ptn=matrix[k]['patterns'][0]
            mask=signal_masks[k].loc[u.index]
            if ptn=='B':mask=mask & rank.le(.20)
            rows.append((k,ptn,u.loc[mask]))
    if len(off)>=20:
        rows.append(('E6','A',off.loc[signal_masks['E6'].loc[off.index]]))
    for k,ptn,x1 in rows:
        experiments[k][day]=[(code,sect,ptn,adv,pr) for code,sect,adv,pr in
            x1.sort_values(['adv','Code'],ascending=[False,True])[['Code','sector','adv','aClose']].itertuples(index=False,name=None)]
    fields=['Code','aOpen','aHigh','aLow','aClose','ma20','factor','MarketId','basis','admin','action','ma5']
    buckets[day]={v[0]:v[1:] for v in x[fields].itertuples(index=False,name=None)}
md=(idx>idx.rolling(60).mean()).to_dict()
def hysteresis(values,n=2):
    state=streak=0
    prior=None
    result={}
    for day,yes in values.items():
        # Missing/equality use False (no confirmed uptrend).
        streak=streak+1 if yes==prior else 1
        if streak>=n:state=yes
        result[day]=bool(state)
        prior=yes
    return result
gates={'ma60':md,'ma60_hyst2':hysteresis(md),'none':dict.fromkeys(idx.index,True)}
# Record historical sessions for effective T+2 transfer date for 2019 only.
session_ord=tuple(cal)

dels={}
for s,r in ddata.iterrows():
    if s in eligible_codes: dels.setdefault(r.delisted,set()).add(s)
print(json.dumps(dict(raw_rows=len(raw),raw_codes=raw.Code.nunique(),tagged_codes=len(eligible_codes),tagged_delisted_codes=len(set(ddata.index)&eligible_codes),delisted_source=len(ddata),by_tag=json_counts(pd.Series(tags).value_counts()),tagged_rows=len(scope),invalid=int((~scope.valid).sum()),index_sessions=len(cal[cal>=pd.Timestamp(start)]),universe_median=float(np.median([v for k,v in uc.items() if k>=pd.Timestamp(start)])),filt=dict(filt),basis_actions=int(scope.action.sum()),missing_basis=int(scope.badbasis.sum())),ensure_ascii=False),flush=True)
def run(lo,hi=end,sl=.07,tp=.10,tr=.05,slip=.0015,tax_bump=0,smode='real',
        fill_mode='open',market_exit=False,patterns=('P1','P2'),time_cap=20,fee=.00015,
        mdd_lock=True, market_gate='ma60',streak_stop=None,cooldown_days=0,
        entry_mode='open', pullback_pct=0., gap_up=.03,gap_down=.03,tp_frac=.5,
        tp_ma=False,ma_exit_days=2,max_pos=5,sector_max=2,daily_cap=2,fill_rate=1.,
        fill_seed=0, variant=None):
    signals=sigs if variant in (None,'E0','E1') else experiments[variant]
    gate=gates[market_gate]
    stop_streak=0
    cooldown_to=-1
    pos={}; cash=peak=last=args.base
    navs=[last]; exposures=[]; daily=[]; trades=[]; rejects=Counter(); months=Counter()
    week=None; next_week_block=False; week_block=False; week_start=last; wait=0; streak=0; peak_streak=0; hard=False; ks=None
    orders=0; parts=0; known_events=0; overrides=0
    def sell(code,when,mark,reason,n=None):
        nonlocal cash,streak,peak_streak,wait,parts,stop_streak,cooldown_to
        p=pos[code]; market=p['market']
        tax={2020:.0025,2021:.0023,2022:.0023,2023:.0020,2024:.0018,2025:.0015,2026:.0020}.get(when.year,.0030)
        if when.year==2019 and when>=pd.Timestamp('2019-05-30'):tax=.0025
        if smode=='spec': tax=0 if market=='STK' else .0015
        if when>=pd.Timestamp('2025-12-29') and smode=='real': tax=.002
        if n is None:n=p['q']
        amount=n*max(0,mark)*(1-slip)*(1-fee-tax-tax_bump)
        p['out']+=amount; cash+=amount;p['q']-=n
        if p['q']<1e-9:
            r=p['out']/p['in']-1; pnl=p['out']-p['in']; trades.append((str(when.date()),p['pat'],r,pnl,p['riskbase'],reason))
            del pos[code];streak=streak+1 if pnl<0 else 0; peak_streak=max(peak_streak,streak)
            if streak_stop is None:
                if streak==5:wait=2
            else:
                stop_streak=stop_streak+1 if reason in ('SL','GAP_STOP') and pnl<0 else 0
                if stop_streak>=streak_stop:
                    cooldown_to=t+cooldown_days
                    stop_streak=0
        else:parts+=1
    for t,d2 in enumerate(cal):
        if d2<pd.Timestamp(lo) or d2>pd.Timestamp(hi):continue
        prevd=cal[t-1]; x=buckets[d2]; prior=last
        key=tuple(d2.isocalendar()[:2])
        if key!=week:
            week_block=next_week_block; next_week_block=False; week_start=last;week=key
        kill_today=False
        def is_locked(r,buy):
            op,h,l,c,_,f,_,ref,*_=r
            return h==l and ref>0 and ((op/f/ref>=1.295) if buy else (op/f/ref<=.705))
        for code in list(pos):
            p=pos[code]; r=x.get(code)
            if r: p['market']=r[6]
            if code in dels.get(d2,()) and not r:
                sell(code,d2,0,'DELIST_ZERO'); known_events+=1; continue
            if not r or is_locked(r,False):continue
            op,h,l,c,ma,f,m,ref,admin,action,ma5_today=r
            if op<=p['stop']:sell(code,d2,op,'GAP_STOP')
            elif p['pending']:sell(code,d2,op,p['pending'])
        def open_nav(at_close=False):
            return cash+sum(p['q']*(x[code][3 if at_close else 0] if code in x else p['mark']) for code,p in pos.items())
        def enter(at_close):
            nonlocal cash,orders,kill_today
            if not gate[prevd]:
                rejects['F_MARKET']+=sum(z[2] in patterns for z in signals[prevd]);return
            entry=0
            for code,sector,pattern,adv,pr in signals[prevd]:
                if pattern not in patterns:continue
                if hard or week_block or wait or t<=cooldown_to or kill_today:rejects['F_KILL']+=1;continue
                if code in pos: rejects['F_HELD']+=1;continue
                r=x.get(code)
                if not r or r[8] or r[9] or is_locked(r,True):rejects['F_DATA_OR_LIMIT']+=1;continue
                op,h,l,c,ma,f,m,ref,adm,action,ma5_today=r
                if op>=pr*(1+gap_up) or op<pr*(1-gap_down):rejects['F_GAP']+=1;continue
                mark=c if at_close else op
                if entry_mode=='pullback':
                    limit=pr*(1+pullback_pct)
                    if l>limit:
                        rejects['F_NOFILL']+=1;continue
                    key=f'{d2.date()}:{code}:{fill_seed}'.encode()
                    if fill_rate<1 and int.from_bytes(sha256(key).digest()[:8],'big')/2**64 >= fill_rate:
                        rejects['F_THIN_FILL']+=1;continue
                    mark=min(op,limit)
                price=mark*(1+slip)
                if entry_mode=='open' and price>min(pr*1.03,op*1.01): rejects['F_PRICE_CAP']+=1;continue
                if entry>=daily_cap:rejects['F_DAILY_CAP']+=1;continue
                if len(pos)>=max_pos:rejects['F_SLOTS']+=1;continue
                if sum(p['sector']==sector for p in pos.values())>=sector_max:rejects['F_SECTOR_CAP']+=1;continue
                nav=open_nav(at_close)
                if nav<=prior*.98:kill_today=True;rejects['KS_DAILY']+=1;continue
                if mdd_lock and nav<=peak*.90:kill_today=True;rejects['KS_MDD_INTRADAY_PROXY']+=1;continue
                heat=sum(p['q']*max(0,p['buy']-p['stop']) for p in pos.values())
                cap=min(nav*.15,nav*.01/sl,adv*.005,max(0,(cash-nav*.25)/(1+fee)),max(0,(nav*.05-heat)/sl))
                qty=math.floor(cap/(price/f))
                if not qty:rejects['F_SIZE']+=1;continue
                q=qty/f; spent=q*price*(1+fee);cash-=spent
                pos[code]=dict(q=q,buy=price,stop=price*(1-sl),mark=mark,mark_entry=mark,peak=price,pat=pattern,sector=sector,market=m,first=False,pending='',t=t,under=0,inv=spent,out=0,**{'in':spent,'riskbase':nav})
                entry+=1;orders+=1;months[str(d2.to_period('M'))]+=1
        if fill_mode=='open':enter(False)
        for code in list(pos):
            p=pos[code]; r=x.get(code)
            if not r:continue
            op,h,l,c,ma,f,m,ref,admin,action,ma5_today=r
            p['mark']=c
            if is_locked(r,False):continue
            if l<=p['stop']:sell(code,d2,p['stop'],'SL');continue
            if not p['first'] and h>=p['buy']*(1+tp) and not (
                    entry_mode=='pullback' and p['t']==t and op>p['mark_entry']):
                if tp_frac==1:
                    sell(code,d2,max(op,p['buy']*(1+tp)),'TP_FULL')
                    continue
                qty=math.floor(p['q']*f*tp_frac)/f
                if qty>0:
                    sell(code,d2,max(op,p['buy']*(1+tp)),'TP1',qty)
                    p['stop']=p['buy'];p['first']=True
            p['peak']=max(p['peak'],c)
            p['under']=p['under']+1 if c<ma else 0
            if p['first'] and c<=p['peak']*(1-tr):p['pending']='TRAIL'
            elif tp_ma and c>=ma5_today:p['pending']='MA5'
            elif ma_exit_days is not None and p['under']>=ma_exit_days:p['pending']='MA'
            elif t-p['t']+1>=time_cap:p['pending']='TIME'
            elif market_exit and not gate[d2]:p['pending']='MARKET'
        if fill_mode=='close':enter(True)
        last=cash+sum(p['q']*p['mark'] for p in pos.values())
        peak=max(peak,last)
        if mdd_lock and last<=peak*.90 and not hard:hard=True;ks=str(d2.date())
        if last<=week_start*.96:next_week_block=True
        if wait:wait-=1
        navs.append(last); daily.append(d2);exposures.append((last-cash)/last)
    a=np.asarray(navs); dd=min(a/np.maximum.accumulate(a)-1); change=a[1:]/a[:-1]-1
    pnl=[t[3] for t in trades]; r=[t[2] for t in trades]
    pf=lambda p:sum(v for v in p if v>0)/(-sum(v for v in p if v<0)) if any(v<0 for v in p) else None
    closed_by={}
    for pat in patterns:
        subset=[z for z in trades if z[1]==pat]; pct=[z[2] for z in subset]; money=[z[3] for z in subset]
        closed_by[pat]=[len(subset),sum(money)/args.base,pf(money),float(np.mean(pct)) if pct else None]
    date_nav=pd.Series(a,index=[cal[cal.get_loc(daily[0])-1]]+daily)
    yearly={}
    for y in range(daily[0].year,daily[-1].year+1):
        b=pd.Timestamp(f'{y}-11-30')
        p=b-pd.DateOffset(years=1)
        left=date_nav.loc[:p]
        if not left.empty and b<=daily[-1]:
            yearly[str(y)]=[float(date_nav.loc[:b].iloc[-1]/left.iloc[-1]-1),
                            sum(str(p.date())<v[0]<=str(b.date()) for v in trades)]
    fy=(daily[-1]-daily[0]).days/365.2425
    bench=idx.loc[:daily[-1]].iloc[-1]/idx.loc[:cal[cal.get_loc(daily[0])-1]].iloc[-1]
    return dict(ret=last/args.base-1,cagr=(last/args.base)**(1/fy)-1,mdd=dd,pf=pf(pnl),mean=float(np.mean(r)) if r else None,meanR=float(np.mean(r)/sl) if r else None,wins=sum(v>0 for v in r)/len(r) if r else None,sharpe=float(change.mean()/change.std()*math.sqrt(252)) if change.std()>0 else None,streak=peak_streak,entered=orders,closed=len(trades),open=len(pos),signals=sum(len(signals[cal[cal.get_loc(day)-1]]) for day in daily),partial=parts,net_closed=sum(pnl)/args.base,mtm_residual=(last-cash-sum(p['in']-p['out'] for p in pos.values()))/args.base,gap_loss=sum(z[3]<-.012*z[4] for z in trades),bench=bench-1,bench_cagr=bench**(1/fy)-1,exposure=float(np.mean(exposures)),hard_stop=ks,rejects=dict(rejects),closed_by=closed_by,months=dict(months),yearly=yearly,delist_zero=known_events)
def sim(variant,lo,hi,**overrides):
    keys={'patterns','sl','tp','tr','time_cap','ma_exit_days','gap_up','tp_frac',
          'tp_ma','max_pos','sector_max','daily_cap','market_exit','market_gate',
          'entry_mode','mdd_lock','streak_stop','cooldown_days'}
    cfg={k:v for k,v in matrix[variant].items() if k in keys}
    return run(lo,hi,variant=variant,**{**cfg,**overrides})

windows={'recent5':(start,end),'recent3':(three,end)}
if not args.legacy:
    windows.update(early=('2016-01-04','2020-12-30'),expanded=('2016-01-04',end))
out={'periods':windows,'variants':matrix,'runs':{},'sensitivity':{},'walk':{},
     'data':{'first':str(cal[0].date()),'last':str(cal[-1].date()),
             'raw_rows':len(raw),'sessions':len(cal),
             'tagged_codes':len(eligible_codes),'tagged_delisted':len(set(ddata.index)&eligible_codes)}}
for name,(lo,hi) in windows.items():
    out['runs'][name]={k:sim(k,lo,hi) for k in (('E0',) if args.only=='E0' else matrix)}
    print(name,[(k,round(v['ret'],4),v['closed']) for k,v in out['runs'][name].items()],flush=True)
    if args.only=='E0':continue
    for variant in ('E4','E5'):
        for label,p in [('cost',dict(slip=.003,fee=.0003,tax_bump=.0015)),
                        *[(f'fill{int(rate*100)}-seed{seed}',dict(fill_rate=rate,fill_seed=seed))
                          for rate in (.7,.5) for seed in range(5)]]:
            out['sensitivity'][f'{name}:{variant}:{label}']=sim(variant,lo,hi,**p)
    out['sensitivity'][f'{name}:E15:grid']={
        ','.join(map(str,k)):sim('E4',lo,hi,sl=k[0],tp=k[1],tr=k[2])
        for k in itertools.product((.025,.03,.035),(.05,.06,.07),(.025,.03,.035))}
if not args.legacy and args.only=='all':
    for train0,train1,test0,test1 in [
            ('2016-01-04','2018-12-28','2019-01-02','2019-12-30'),
            ('2017-01-02','2019-12-30','2020-01-02','2020-12-30'),
            ('2021-12-01','2024-11-29','2024-12-02','2025-11-28'),
            ('2022-12-01','2025-11-28','2025-12-01',end)]:
        # Preselected, not tuned against the test windows; does not establish true OOS.
        out['walk'][test0]={'train':sim('E5',train0,train1),'test':sim('E5',test0,test1)}
with args.output.open('w') as f:json.dump(out,f,indent=2,allow_nan=False)
