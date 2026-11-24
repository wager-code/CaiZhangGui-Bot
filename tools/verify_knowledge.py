"""Check only this repository's imported parser and synthetic knowledge."""
import argparse
from collections import Counter
import copy
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from recognize import ROOT,recognize
from engine import RuleError,default_config,new_ledger_config,load_catalog

def signature(value,pricing=True):
    return Counter((scope['region'],item['play'],tuple(item['content']),item['amount'],
                    item.get('odds') if pricing else None,item.get('rebate') if pricing else None)
                   for scope in value['scopes'] for item in scope['items'])

def variants(base):
    for decimal in (False,True):
        for shift in range(12):
            c=copy.deepcopy(base);c['decimal_amount']=decimal
            cycle=c['zodiac_cycle'];c['zodiac_cycle']=cycle[shift:]+cycle[:shift];yield c
        for shift in (1,2):
            c=copy.deepcopy(base);c['decimal_amount']=decimal
            keys=['red','blue','green'];values=[c[k] for k in keys]
            for i,k in enumerate(keys):c[k]=values[(i+shift)%3]
            yield c

def outcome(raw,config):
    try:return signature(recognize(raw,config))
    except RuleError as error:return type(error).__name__

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--write-outputs',action='store_true');args=parser.parse_args()
    provenance=json.loads((ROOT/'knowledge/provenance.json').read_text(encoding='utf-8'))
    checked=0
    for row in provenance['files']:
        actual=hashlib.sha256((ROOT/row['target']).read_bytes()).hexdigest()
        assert actual==row.get('target_sha256',row['source_sha256']),row['target'];checked+=1
    data=json.loads((ROOT/'knowledge/recognition/种子.json').read_text(encoding='utf-8'))
    entries=data['entries'];assert len(entries)==data['count']==168
    assert len({r['id'] for r in entries})==len({r['original'] for r in entries})==168
    catalog=load_catalog(ROOT);legacy=default_config(catalog);current=new_ledger_config(catalog)
    comparisons=accepted=rejected_pairs=0
    for config in [*variants(legacy),*variants(current)]:
        for entry in entries:
            before=outcome(entry['original'],config);after=outcome(entry['normalized'],config)
            assert before==after,(entry['id'],config['decimal_amount']);comparisons+=1
            if isinstance(before,str):rejected_pairs+=1
            else:accepted+=1
    expected_checks=0
    for name in ['分类案例.json','用户确认玩法案例.json']:
        for case in json.loads((ROOT/'knowledge/recognition'/name).read_text(encoding='utf-8'))['cases']:
            if 'items' not in case:continue
            config=legacy|{'decimal_amount':case.get('decimal_amount',False)}
            actual=signature(recognize(case['original'],config),False)
            expected=Counter((region or 'Macau',play,tuple(content),amount,None,None) for region,play,content,amount in case['items'])
            assert actual==expected,case['id'];expected_checks+=1
    distinct=recognize('香港\n07各10\n老澳\n18各20',current)
    assert [s['region'] for s in distinct['scopes']]==['HK','OldMacau'] and distinct['total']=='30'
    duplicate=recognize('07各10\n07各10',current)
    assert duplicate['total']=='20'
    group=recognize('三连肖 牛猪鼠各25',current)
    assert group['total']=='25' and group['scopes'][0]['pools']['complex']=='25'
    rejected=0
    for raw in ['','4612各10','07各10\n未知文字','[08:10]07各8','07各一二三']:
        try:recognize(raw,current)
        except RuleError:rejected+=1
        else:raise AssertionError('Expected rejection: '+raw)
    assert rejected==5
    decimals={}
    for name in ['knowledge/recognition/样例.json','knowledge/recognition/补测样例.json','knowledge/recognition/分类案例.json','knowledge/recognition/用户确认玩法案例.json','docs/caizhanggui/识别知识库样例.json']:
        for case in json.loads((ROOT/name).read_text(encoding='utf-8'))['cases']:
            decimals[case['id']]=case.get('decimal_amount',False)
    results=[]
    for entry in entries:
        row={'id':entry['id'],'original':entry['original'],'normalized':entry['normalized'],'synthetic_only':True,'observations':{}}
        for label,config in [('legacy_reference',legacy),('caizhanggui_new_ledger',current)]:
            used=config|{'decimal_amount':decimals.get(entry['id'],False)}
            row['observations'][label]=recognize(entry['original'],used)
            row['observations'][label]['decimal_amount']=used['decimal_amount']
        results.append(row)
    output={'checked_date':'2026-11-24','status':'passed','scope':'imported pure parser and synthetic knowledge only',
            'source_files_hash_checked':checked,'seed_entries':len(entries),'configuration_variants':56,
            'original_normalized_comparisons':comparisons,'independent_expected_case_checks':expected_checks,
            'accepted_comparisons':accepted,'matching_rejection_comparisons':rejected_pairs,
            'region_duplicate_group_checks':3,'explicit_rejections':rejected,
            'paid_ai_called':False,'wechat_tested':False,'real_ledger_accessed':False,
            'app_implemented':False,'notes':'Historical observations remain unchanged. Current results use imported source, not original app runtime.'}
    if args.write_outputs:
        (ROOT/'knowledge/validation.json').write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        (ROOT/'knowledge/recognition/当前种子原文识别结果.json').write_text(json.dumps({'schema':1,'synthetic_only':True,'cases':results},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(output,ensure_ascii=False,indent=2))
    return 0

if __name__=='__main__':sys.exit(main())
