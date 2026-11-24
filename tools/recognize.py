"""Read-only CLI for the imported parser; no accounts, persistence or network."""
import argparse
import json
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from engine import RuleError,dec,default_config,fmt,load_catalog,new_ledger_config,parse_text,review_input
from input_compat import normalize_input,split_order_regions

def recognize(raw,config=None,default_region='Macau'):
    if default_region not in ('Macau','OldMacau','HK'):raise RuleError('默认地区无效')
    if not isinstance(raw,str) or not raw.strip():raise RuleError('请输入原文')
    if len(raw)>20000:raise RuleError('原文超过20000字符')
    config=config if config is not None else new_ledger_config(load_catalog(ROOT))
    review_input(raw)
    groups=split_order_regions(raw,default_region)
    if not groups:raise RuleError('没有可识别内容')
    scopes=[]
    for region,text in groups.items():
        parsed=parse_text(text,config)
        pools={key:dec(0) for key in ('standard','texiao','pingte','complex')}
        for item in parsed['items']:
            pool={'std':'standard','tx_std':'texiao','pt_std':'pingte'}.get(item['play'],'complex')
            pools[pool]+=dec(item['amount'])
        scopes.append({'region':region,'source_text':text,'rule_preprocessed':normalize_input(text),
                       'items':parsed['items'],'pools':{k:fmt(v) for k,v in pools.items()},'total':parsed['total']})
    return {'original':raw,'default_region':default_region,'parameter_source':config['parameter_source'],
            'scopes':scopes,'total':fmt(sum((dec(row['total']) for row in scopes),dec(0))),
            'persisted':False,'ai_called':False,'wechat_sent':False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--text',help='原文；省略时读取标准输入')
    parser.add_argument('--region',choices=['Macau','OldMacau','HK'],default='Macau')
    parser.add_argument('--legacy-defaults',action='store_true',help='采用历史参考默认值')
    parser.add_argument('--decimal',action='store_true',help='允许一位小数金额')
    args=parser.parse_args()
    config=(default_config if args.legacy_defaults else new_ledger_config)(load_catalog(ROOT))
    config['decimal_amount']=args.decimal
    try:result=recognize(args.text if args.text is not None else sys.stdin.read(),config,args.region)
    except RuleError as error:
        print(json.dumps({'original':args.text,'error':str(error),'persisted':False},ensure_ascii=False));return 2
    print(json.dumps(result,ensure_ascii=False,indent=2));return 0

if __name__=='__main__':sys.exit(main())
