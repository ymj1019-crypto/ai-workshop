import pandas as pd, numpy as np, math, json, itertools
from collections import Counter
from pathlib import Path
import argparse
P=argparse.ArgumentParser()
P.add_argument('--marcap',type=Path,default=Path('../abc-replay'))
P.add_argument('--base',type=float,required=True,help='hypothetical starting NAV in KRW, not published')
args=P.parse_args()
assert args.base>0
start='2021-12-01'; end='2026-11-30'; three='2023-12-01'
idx=pd.concat([pd.read_csv(f'kq-{y}.csv',parse_dates=['Date']).set_index('Date').Close for y in range(2021,2027)]).sort_index()
assert not idx.index.has_duplicates
cols='Code Name MarketId Date Close Open High Low Volume Amount Marcap Stocks Changes'.split()
raw=pd.concat([pd.read_parquet(args.marcap/f'marcap-{y}.parquet',columns=cols) for y in range(2021,2027)],ignore_index=True)
raw=raw[raw.MarketId.isin(['STK','KSQ']) & raw.Date.between('2021-03-01',end)]
raw=raw.sort_values(['Code','Date']).reset_index(drop=True)
assert not raw.duplicated(['Code','Date']).any()
cal=idx.loc['2021-03-01':end].index
assert set(raw.Date)==set(cal)
desc=pd.read_csv('desc-2026-11-30.csv',dtype={'Code':str}).drop_duplicates('Code').set_index('Code')
delist=pd.read_csv('delisting-2026-11-30.csv',dtype={'Symbol':str}).rename(columns={'Symbol':'Code'})
delist['listed']=pd.to_datetime(delist.ListingDate,errors='coerce',format='mixed')
delist['delisted']=pd.to_datetime(delist.DelistingDate,errors='coerce',format='mixed')
delist['admin_from']=pd.to_datetime(delist.ArrantEnforceDate,errors='coerce',format='mixed')
delist['admin_to']=pd.to_datetime(delist.ArrantEndDate,errors='coerce',format='mixed')
ddata=delist[delist.delisted.between('2021-03-01',end)&delist.Market.isin(['KOSPI','KOSDAQ']) & delist.Kind.eq('보통주')&delist.SecuGroup.eq('주권')].sort_values('delisted').drop_duplicates('Code',keep='last').set_index('Code')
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
buckets={day:{} for day in cal}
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
    fields=['Code','aOpen','aHigh','aLow','aClose','ma20','factor','MarketId','basis','admin','action']
    buckets[day]={v[0]:v[1:] for v in x[fields].itertuples(index=False,name=None)}
md=(idx>idx.rolling(60).mean()).to_dict()
dels={}
for s,r in ddata.iterrows():
    if s in eligible_codes: dels.setdefault(r.delisted,set()).add(s)
print(json.dumps(dict(raw_rows=len(raw),raw_codes=raw.Code.nunique(),tagged_codes=len(eligible_codes),tagged_delisted_codes=len(set(ddata.index)&eligible_codes),delisted_source=len(ddata),by_tag=json_counts(pd.Series(tags).value_counts()),tagged_rows=len(scope),invalid=int((~scope.valid).sum()),index_sessions=len(cal[cal>=pd.Timestamp(start)]),universe_median=float(np.median([v for k,v in uc.items() if k>=pd.Timestamp(start)])),filt=dict(filt),basis_actions=int(scope.action.sum()),missing_basis=int(scope.badbasis.sum())),ensure_ascii=False),flush=True)
def run(lo,hi=end,sl=.07,tp=.10,tr=.05,slip=.0015,tax_bump=0,smode='real',fill_mode='open',market_exit=False,patterns=('P1','P2'),time_cap=20,fee=.00015,mdd_lock=True):
    pos={}; cash=peak=last=args.base
    navs=[last]; exposures=[]; daily=[]; trades=[]; rejects=Counter(); months=Counter()
    week=None; next_week_block=False; week_block=False; week_start=last; wait=0; streak=0; peak_streak=0; hard=False; ks=None
    orders=0; parts=0; known_events=0; overrides=0
    def sell(code,when,mark,reason,n=None):
        nonlocal cash,streak,peak_streak,wait,parts
        p=pos[code]; market=p['market']
        tax={2021:.0023,2022:.0023,2023:.0020,2024:.0018,2025:.0015,2026:.0020}[when.year]
        if smode=='spec': tax=0 if market=='STK' else .0015
        if when>=pd.Timestamp('2025-12-29') and smode=='real': tax=.002
        if n is None:n=p['q']
        amount=n*max(0,mark)*(1-slip)*(1-fee-tax-tax_bump)
        p['out']+=amount; cash+=amount;p['q']-=n
        if p['q']<1e-9:
            r=p['out']/p['in']-1; pnl=p['out']-p['in']; trades.append((str(when.date()),p['pat'],r,pnl,p['riskbase'],reason))
            del pos[code];streak=streak+1 if pnl<0 else 0; peak_streak=max(peak_streak,streak)
            if streak==5:wait=2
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
            op,h,l,c,ma,f,m,ref,admin,action=r
            if op<=p['stop']:sell(code,d2,op,'GAP_STOP')
            elif p['pending']:sell(code,d2,op,p['pending'])
        def open_nav(at_close=False):
            return cash+sum(p['q']*(x[code][3 if at_close else 0] if code in x else p['mark']) for code,p in pos.items())
        def enter(at_close):
            nonlocal cash,orders,kill_today
            if not md[prevd]:
                rejects['F_MARKET']+=sum(z[2] in patterns for z in sigs[prevd]);return
            entry=0
            for code,sector,pattern,adv,pr in sigs[prevd]:
                if pattern not in patterns:continue
                if hard or week_block or wait or kill_today:rejects['F_KILL']+=1;continue
                if code in pos: rejects['F_HELD']+=1;continue
                r=x.get(code)
                if not r or r[8] or r[9] or is_locked(r,True):rejects['F_DATA_OR_LIMIT']+=1;continue
                op,h,l,c,ma,f,m,ref,adm,action=r
                if op>=pr*1.03 or op<pr*.97:rejects['F_GAP']+=1;continue
                mark=c if at_close else op
                price=mark*(1+slip)
                if price>min(pr*1.03,op*1.01): rejects['F_PRICE_CAP']+=1;continue
                if entry>=2:rejects['F_DAILY_CAP']+=1;continue
                if len(pos)>=5:rejects['F_SLOTS']+=1;continue
                if sum(p['sector']==sector for p in pos.values())>=2:rejects['F_SECTOR_CAP']+=1;continue
                nav=open_nav(at_close)
                if nav<=prior*.98:kill_today=True;rejects['KS_DAILY']+=1;continue
                if mdd_lock and nav<=peak*.90:kill_today=True;rejects['KS_MDD_INTRADAY_PROXY']+=1;continue
                heat=sum(p['q']*max(0,p['buy']-p['stop']) for p in pos.values())
                cap=min(nav*.15,nav*.01/sl,adv*.005,max(0,(cash-nav*.25)/(1+fee)),max(0,(nav*.05-heat)/sl))
                qty=math.floor(cap/(price/f))
                if not qty:rejects['F_SIZE']+=1;continue
                q=qty/f; spent=q*price*(1+fee);cash-=spent
                pos[code]=dict(q=q,buy=price,stop=price*(1-sl),mark=mark,peak=price,pat=pattern,sector=sector,market=m,first=False,pending='',t=t,under=0,inv=spent,out=0,**{'in':spent,'riskbase':nav})
                entry+=1;orders+=1;months[str(d2.to_period('M'))]+=1
        if fill_mode=='open':enter(False)
        for code in list(pos):
            p=pos[code]; r=x.get(code)
            if not r:continue
            op,h,l,c,ma,f,m,ref,admin,action=r
            p['mark']=c
            if is_locked(r,False):continue
            if l<=p['stop']:sell(code,d2,p['stop'],'SL');continue
            if not p['first'] and h>=p['buy']*(1+tp):
                qty=math.floor(p['q']*f*.5)/f
                if qty>0:
                    sell(code,d2,max(op,p['buy']*(1+tp)),'TP1',qty)
                    p['stop']=p['buy'];p['first']=True
            p['peak']=max(p['peak'],c)
            p['under']=p['under']+1 if c<ma else 0
            if p['first'] and c<=p['peak']*(1-tr):p['pending']='TRAIL'
            elif p['under']>=2:p['pending']='MA'
            elif t-p['t']+1>=time_cap:p['pending']='TIME'
            elif market_exit and not md[d2]:p['pending']='MARKET'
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
    for pat in ('P1','P2','P3'):
        subset=[z for z in trades if z[1]==pat]; pct=[z[2] for z in subset]; money=[z[3] for z in subset]
        closed_by[pat]=[len(subset),sum(money)/args.base,pf(money),float(np.mean(pct)) if pct else None]
    date_nav=pd.Series(a,index=[cal[cal.get_loc(daily[0])-1]]+daily)
    yearly={str(y):[float(date_nav.loc[:b].iloc[-1]/date_nav.loc[:b-pd.DateOffset(years=1)].iloc[-1]-1),sum(str(b-pd.DateOffset(years=1))[:10]<v[0]<=str(b)[:10] for v in trades)] for y,b in [(y,pd.Timestamp(f'{y}-11-30')) for y in range(daily[0].year+1,daily[-1].year+1)]}
    fy=(daily[-1]-daily[0]).days/365.2425
    bench=idx.loc[:daily[-1]].iloc[-1]/idx.loc[:cal[cal.get_loc(daily[0])-1]].iloc[-1]
    return dict(ret=last/args.base-1,cagr=(last/args.base)**(1/fy)-1,mdd=dd,pf=pf(pnl),mean=float(np.mean(r)) if r else None,meanR=float(np.mean(r)/sl) if r else None,wins=sum(v>0 for v in r)/len(r) if r else None,sharpe=float(change.mean()/change.std()*math.sqrt(252)) if change.std()>0 else None,streak=peak_streak,entered=orders,closed=len(trades),open=len(pos),partial=parts,net_closed=sum(pnl)/args.base,mtm_residual=(last-cash-sum(p['in']-p['out'] for p in pos.values()))/args.base,gap_loss=sum(z[3]<-.012*z[4] for z in trades),bench=bench-1,bench_cagr=bench**(1/fy)-1,exposure=float(np.mean(exposures)),hard_stop=ks,rejects=dict(rejects),closed_by=closed_by,months=dict(months),yearly=yearly,delist_zero=known_events)
out={}
out['5y']=run(start);out['3y']=run(three);out['5y_spec_tax']=run(start,smode='spec')
out['5y_spec_stress']=run(start,slip=.003,fee=.0003,smode='spec');out['5y_spec_taxstress']=run(start,slip=.003,fee=.0003,smode='spec',tax_bump=.0015);out['5y_stress']=run(start,slip=.003);out['5y_taxstress']=run(start,slip=.003,tax_bump=.0015)
out['sensitivity']={','.join(map(str,k)):run(start,sl=k[0],tp=k[1],tr=k[2]) for k in itertools.product((.05,.06,.07),(.07,.09,.10),(.03,.04,.05))}
out['diagnostics']={k:run(start,**v) for k,v in dict(no_mdd_lock=dict(mdd_lock=False),p1=dict(patterns=('P1',)),p123=dict(patterns=('P1','P2','P3')),close=dict(fill_mode='close'),market_exit=dict(market_exit=True),time15=dict(time_cap=15),time30=dict(time_cap=30),slip10=dict(slip=.001)).items()}
for n,train0,train1,test0,test1 in [(1,start,'2024-11-30','2024-12-01','2025-11-30'),(2,'2022-12-01','2025-11-30','2025-12-01',end)]:
    def trial(k,l,h):
        return run(l,h,sl=k[0],tp=k[1],tr=k[2])
    grid={k:trial(k,train0,train1) for k in itertools.product((.05,.06,.07),(.07,.09,.10),(.03,.04,.05))}
    valid=[k for k in grid if grid[k]['closed']>=50]
    best=max(valid,key=lambda k: (grid[k]['mean'],grid[k]['ret'])) if valid else (.07,.10,.05)
    out[f'walk{n}']={'choice':best,'trained':bool(valid),'train':grid[best],'test':trial(best,test0,test1)}
with open('results.json','w') as f:json.dump(out,f,indent=2,allow_nan=False)
for k in ['5y','3y','5y_spec_tax','5y_stress','5y_taxstress']:print(k,out[k],flush=True)
