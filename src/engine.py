"""财掌柜计算核心。依据 reference/财富通，金额用 Decimal。"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, ROUND_FLOOR
import copy, csv, json, re, unicodedata, itertools, math
from collections import Counter
from pathlib import Path
from input_compat import (AMOUNT_UNITS, COMPLEX_EACH, EACH, expand_named_zodiac_groups,
                          explicit_reviewed_three_zodiac_groups, normalize_confirmed_number_formats, normalize_input,
                          standard_odds_note)
from original_text_formats import normalize_original_formats,position_numbers

ZODIACS = '鼠牛虎兔龙蛇马羊猴鸡狗猪'
CYCLE = list('马蛇龙兔虎牛鼠猪狗鸡猴羊')
REGIONS = {'Macau':'新澳','OldMacau':'老澳','HK':'香港'}
RED = [1,2,7,8,12,13,18,19,23,24,29,30,34,35,40,45,46]
BLUE = [3,4,9,10,14,15,20,25,26,31,36,37,41,42,47,48]
D = Decimal
class RuleError(ValueError): pass

class ReviewRequired(RuleError):
    def __init__(self,review):
        self.review=review
        super().__init__('需要核对并修改原文后再下单：'+review['message'])

def review_input(raw):
    from recognition_review import review_reason
    review=review_reason(raw)
    if review:raise ReviewRequired(review)


def dec(x):
    if isinstance(x, bool): raise RuleError('金额不能是布尔值')
    try: n=D(str(x))
    except (InvalidOperation, ValueError): raise RuleError('金额必须是数字')
    if not n.is_finite(): raise RuleError('金额不能是无穷或无效数字')
    return n

def fmt(x):
    n=dec(x); s=format(n,'f')
    return s.rstrip('0').rstrip('.') if '.' in s else s

def q1(n): return dec(n).quantize(D('.1'), rounding=ROUND_HALF_UP)
def js_round(n): return (dec(n)+D('.5')).to_integral_value(rounding=ROUND_FLOOR)
def refund_round(n):
    n=dec(n); low=n.to_integral_value(rounding=ROUND_FLOOR)
    return low+(1 if n-low>=D('.7') else 0)

THREE_NOT_HIT = {'id':'nhit3', 'name':'三不中', 'odds':'2', 'rebate':'4', 'basis':'用户确认'}
FOUR_IN_FOUR = {'id':'i4','name':'四中四','odds':'9800','rebate':'4','basis':'用户2026-11-22确认：全部七号中全中四个'}
SPECIAL_PAIR = {'id':'special_pair','name':'特碰','odds':'130','rebate':'4','basis':'用户确认：一特一平'}
SOFT_PAIR = {'id':'soft_pair','name':'软碰','odds':'100','rebate':'4','basis':'用户确认：全部七号中全中两号'}
DIGIT_SUM = {'id':'digit_sum','name':'独立合数','odds':'1.8','rebate':'4','basis':'用户2026-11-23确认：七号十位加个位，有中只赔一次，含本金1.8倍'}
ADDED_PLAYS = (THREE_NOT_HIT, FOUR_IN_FOUR, SPECIAL_PAIR, SOFT_PAIR, DIGIT_SUM)
CONFIRMED_DEFAULT_ODDS = {
    'std':'46','tail':'1.8','tail0':'1','oeven':'1.8','bsize':'1.8','beast':'1.8','digit_sum':'1.8',
    'szod':'1.8','szod5':'2.1','szod4':'2.7','pt_std':'2','pt_spec':'1.8',
    'l2':'4','l2_spec':'3.5','l3':'10','l3_spec':'9','l4':'30','l4_spec':'25',
    'l5':'100','l5_spec':'85','i4':'9800','i3':'600','i2':'60','i23':'20','special_pair':'130','soft_pair':'100',
    'tlink2':'3','tlink3':'5','tlink4':'15','tlink5':'40','pnum':'7',
    'nhit5':'2','nhit6':'2.4','nhit7':'2.8','nhit8':'3.5',
    'nhit9':'4.2','nhit10':'5','nhit11':'6','nhit12':'7'}
WAVE_SELECTIONS = ('红波','蓝波','绿波','红单','红双','蓝单','蓝双','绿单','绿双')
WAVE_PARAMETER_IDS = dict(zip(('wave_red','wave_blue','wave_green','wave_red_odd','wave_red_even','wave_blue_odd','wave_blue_even','wave_green_odd','wave_green_even'),WAVE_SELECTIONS))


def load_catalog(root):
    with (Path(root)/'data'/'财富通38项原始设置.csv').open(encoding='utf-8-sig') as f:
        catalog = list(csv.DictReader(f))
    return catalog + [play.copy() for play in ADDED_PLAYS]


def with_added_play_defaults(config):
    params = config.get('params')
    if isinstance(params,dict):
        additions={play['id']:{key:play[key] for key in ('odds','rebate')} for play in ADDED_PLAYS if play['id'] not in params}
        if additions:return config | {'params':params | additions}
    return config

def default_config(catalog):
    return {'schema':1,'zodiac_cycle':CYCLE[:],'map_name':'财富通安装包2026静态表（未核对旧后台）',
      'red':RED[:],'blue':BLUE[:],'green':[n for n in range(1,50) if n not in RED+BLUE],
      'decimal_amount':False,'risk_odds':'47','risk_pool_rate':'0.96','parameter_source':'财富通界面默认值',
      'params':{r['id']:{'odds':r['odds'],'rebate':r['rebate']} for r in catalog}}

def new_ledger_config(catalog):
    config = default_config(catalog)
    for play, odds in CONFIRMED_DEFAULT_ODDS.items():
        config['params'][play]['odds'] = odds
    config['params']['wave']['by_selection']={label:{'odds':('2.62' if label=='红波' else '2.65' if label.endswith('波') else '5'),'rebate':config['params']['wave']['rebate']} for label in WAVE_SELECTIONS}
    config['parameter_source'] = '财掌柜默认值（用户2026-11-22含本金赔付表）'
    return config

def validate_config(c, catalog):
    c=copy.deepcopy(with_added_play_defaults(c))
    cycle=c.get('zodiac_cycle',[])
    if len(cycle)!=12 or set(cycle)!=set(ZODIACS): raise RuleError('生肖顺序必须包含12个不同生肖')
    if not str(c.get('map_name','')).strip() or len(str(c['map_name']))>100: raise RuleError('请填写生肖表名称（100字以内）')
    balls=[]
    for k in ['red','blue','green']:
        nums=c.get(k,[])
        if not isinstance(nums,list) or any(type(n) is not int for n in nums): raise RuleError('波色号码格式错误')
        balls+=nums
    if sorted(balls)!=list(range(1,50)): raise RuleError('三个波色合起来必须恰好覆盖01—49，各号不重复')
    ids={r['id'] for r in catalog}
    if set(c.get('params',{}))!=ids: raise RuleError('玩法参数不完整')
    for key,p in c['params'].items():
        if not isinstance(p,dict):raise RuleError('玩法参数格式无效')
        odds,reb=dec(p.get('odds')),dec(p.get('rebate'))
        if not 0<odds<=100000 or not 0<=reb<=100: raise RuleError('赔率须大于0且不超过100000，返水须在0—100%')
        p['odds'],p['rebate']=fmt(odds),fmt(reb)
        if 'by_selection' in p:
            choices=p['by_selection']
            if key!='wave' or not isinstance(choices,dict) or not set(choices)<=set(WAVE_SELECTIONS):
                raise RuleError('独立波色分项参数无效')
            for label,pair in choices.items():
                if not isinstance(pair,dict) or set(pair)!={'odds','rebate'}:
                    raise RuleError('波色分项须填写赔率和返水')
                price,rate=dec(pair['odds']),dec(pair['rebate'])
                if not 0<price<=100000 or not 0<=rate<=100:
                    raise RuleError('波色赔率须大于0且不超过100000，返水须在0—100%')
                choices[label]={'odds':fmt(price),'rebate':fmt(rate)}
    if not 0<dec(c.get('risk_odds',0))<=100000 or not 0<=dec(c.get('risk_pool_rate',-1))<=1: raise RuleError('风险赔率或净收系数无效')
    c['decimal_amount']=bool(c.get('decimal_amount',True))
    return c

def zodiac(n,c):return c['zodiac_cycle'][(int(n)-1)%12]
def numbers_for(z,c):return [n for n in range(1,50) if zodiac(n,c)==z]
def wave(n,c):return next((label for key,label in [('red','红'),('blue','蓝'),('green','绿')] if int(n) in c[key]),'')
def base_play(p):return p[:-5] if p.endswith('_spec') else {'tx_spec':'tx_std','pt_spec':'pt_std'}.get(p,p)

def parameter_key(play,content,c):
    special=c['zodiac_cycle'][0]
    if play in ['tx_std','tx_spec']:return 'tx_spec' if content[0]==special else 'tx_std'
    if play in ['pt_std','pt_spec']:return 'pt_spec' if content[0]==special else 'pt_std'
    if re.fullmatch(r'l[2-5](?:_spec)?',play):return play.split('_')[0]+('_spec' if special in content else '')
    return play


def parameters_for_key(key,content,c):
    """Optional independent wave prices; old configs keep their original shared pair."""
    pair=c['params'][key]
    if key=='wave':
        return pair.get('by_selection',{}).get(content[0],pair)
    return pair

def number_list(text,lo=1,hi=49):
    text=unicodedata.normalize('NFKC',str(text)).strip()
    if re.search(r'[^\d\s.,，、。;；:/\\|_+=*×\-—()\[\]【】]',text): raise RuleError('号码中含无法识别的文字，请明确号码范围')
    chunks=re.findall(r'\d+',text)
    if not chunks or any(len(x)>2 for x in chunks): raise RuleError('请用分隔符分开号码，不自动切开连写数字')
    nums=[int(x) for x in chunks]
    if any(n<lo or n>hi for n in nums): raise RuleError(f'号码须在{lo}—{hi}之间')
    return nums

def make_items(play,selection,amount,c,raw=''):
    """明确结构化录入。组合只接收一组，不自动推断复式或拆组。"""
    play=str(play); amount=dec(amount)
    if amount<=0 or amount>D('1000000000'):raise RuleError('每项金额须大于0且不超过10亿')
    if amount!=q1(amount):raise RuleError('金额最多保留1位小数')
    if not c.get('decimal_amount',True) and amount!=amount.to_integral_value():raise RuleError('当前设置仅允许整数金额')
    if play not in c['params']:raise RuleError('未知玩法')
    p=base_play(play)
    if p in ['tx','pt']:p += '_std'
    selection=unicodedata.normalize('NFKC',str(selection)).strip()
    if p in ['std','pnum']:
        selections=[[n] for n in number_list(selection)]
    elif p in ['tx_std','pt_std']:
        if re.search('[^'+ZODIACS+r'\s,，、。+\-]',selection):raise RuleError('请只填写生肖名称')
        zs=re.findall('['+ZODIACS+']',selection)
        if not zs:raise RuleError('请选择生肖')
        selections=[[z] for z in zs]
    elif p.startswith('l') and p[1:].isdigit():
        n=int(p[1:]);zs=re.findall('['+ZODIACS+']',selection)
        if re.search('[^'+ZODIACS+r'\s,，、。+\-]',selection) or len(zs)!=n or len(set(zs))!=n:raise RuleError(f'此玩法须填写恰好{n}个不同生肖；复式/拖码请拆成明确组合后录入')
        selections=[zs]
    elif p.startswith('szod'):
        n={'szod4':4,'szod5':5,'szod':6}[p];zs=re.findall('['+ZODIACS+']',selection)
        if re.search('[^'+ZODIACS+r'\s,，、。+\-]',selection) or len(zs)!=n or len(set(zs))!=n:raise RuleError(f'请选择{n}个不同生肖')
        selections=[zs]
    elif p in ['i2','i3','i23','i4','special_pair','soft_pair'] or p.startswith('nhit'):
        n={'i2':2,'i3':3,'i23':3,'i4':4,'special_pair':2,'soft_pair':2}.get(p,int(p[4:]) if p.startswith('nhit') else 0);ns=number_list(selection)
        if len(ns)!=n or len(set(ns))!=n:raise RuleError(f'此玩法须填写恰好{n}个不同号码；不自动拆复式')
        selections=[ns]
    elif p.startswith('tlink'):
        n=int(p[5:]);ns=number_list(selection,0,9)
        if len(ns)!=n or len(set(ns))!=n:raise RuleError(f'此玩法须填写{n}个不同尾数0—9')
        selections=[ns]
    elif p in ['tail','tail0']:
        selections=[[0]] if p=='tail0' else [[n] for n in number_list(selection.replace('尾',''),0,9)]
    elif p=='digit_sum':
        selections=[[n] for n in number_list(selection,1,13)]
    else:
        allowed={'wave':['红波','蓝波','绿波','红单','红双','蓝单','蓝双','绿单','绿双'],'beast':['家禽','野兽'],'bsize':['大','小'],'oeven':['单','双']}.get(p,[])
        if selection not in allowed:raise RuleError('此玩法请选择：'+'、'.join(allowed))
        selections=[[selection]]
    out=[]
    for content in selections:
        key=parameter_key(p,content,c)
        pair=parameters_for_key(key,content,c)
        out.append({'play':p,'key':key,'content':content,'amount':fmt(amount),'odds':fmt(pair['odds']),'rebate':fmt(pair['rebate']),'raw':raw})
    return out

PREFIXES=[('平特0尾','tail0'),('平特','pt_std'),('特肖','tx_std'),('特码','std'),('散码','std'),('平码','pnum'),('独平','pnum'),('独','pnum'),('平尾','tail'),('平特尾','tail'),('波色','wave'),('家禽野兽','beast'),('大小','bsize'),('单双','oeven'),('二中二','i2'),('三中三','i3'),('三中二','i23')]
for n,cn in [(2,'二'),(3,'三'),(4,'四'),(5,'五')]:PREFIXES.extend([(cn+'连肖','l'+str(n)),(cn+'连尾','tlink'+str(n)),(str(n)+'连肖','l'+str(n)),(cn+'连','l'+str(n)),(str(n)+'有','l'+str(n)),(cn+'有','l'+str(n))])
PREFIXES.extend([('四中四','i4'),('4中4','i4')])
PREFIXES.extend([('特碰','special_pair'),('软碰','soft_pair')])
PREFIXES.extend([('独立合数','digit_sum'),('合数','digit_sum')])
for n in range(5,13):PREFIXES.append((str(n)+'不中','nhit'+str(n)))
PREFIXES.extend([('3不中','nhit3'), ('三不中','nhit3')])
PREFIXES.append(('五不中','nhit5'))
PREFIXES += [('四肖','szod4'),('五肖','szod5'),('六肖','szod')]
PREFIXES.sort(key=lambda x:len(x[0]),reverse=True)

def chinese_number(s):
    digits={'零':0,'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}
    unit=re.fullmatch(r'(\d+)([千百])',s)
    if unit:return str(int(unit[1])*{'千':1000,'百':100}[unit[2]])
    if re.fullmatch(r'\d+(?:\.\d)?',s):return s
    if not s or re.search('[^零一二两三四五六七八九十百千万]',s):raise RuleError('无法识别金额')
    if s in digits:return str(digits[s])
    # 原程序实测“一百八”=180，仅增加百位省略这一类。
    short=re.fullmatch('([一二两三四五六七八九])百([一二两三四五六七八九])',s)
    if short:return str(digits[short[1]]*100+digits[short[2]]*10)
    if re.search('[百千万][一二两三四五六七八九]$',s):raise RuleError('中文金额存在省略歧义，请改为数字金额')
    total=part=num=0
    for char in s:
        if char in digits:num=digits[char]
        elif char=='万':total+=(part+num)*10000;part=num=0
        else:part+=(num or 1)*{'十':10,'百':100,'千':1000}[char];num=0
    return str(total+part+num)

AMT=r'(?:\d+[千百]|\d+(?:\.\d)?|[零一二两三四五六七八九十百千万]+)'
_BARE_SPECIAL_ZODIAC = re.compile(
    rf'([{ZODIACS}])[ \t]*({AMT})[ \t]*{AMOUNT_UNITS}(?=$|[,，;；。\s]|[{ZODIACS}][ \t]*{AMT})'
)
# 原LegacyStandardRule和ComplexRule的金额后缀。它们是同一金额的写法，非汇率。


MAX_ORDER_ITEMS=20000  # 原三/二面板49选2和49选3合计19600组。

def parsed_groups(play,selection,amount,c,source,compound=False,max_items=MAX_ORDER_ITEMS):
    """已核对的复式/生肖拖码；原面板后置写法沿其组合函数，保持每组金额及独立参数。"""
    if '拖' in selection:
        sides=selection.split('拖')
        if play not in ('i2','special_pair','soft_pair') or compound or len(sides)!=2:raise RuleError('拖码须明确写二中二、特碰或软碰及左右两组，其余写法请明确拆组')
        left,right=(drag_numbers(side,c) for side in sides)
        if len(set(left+right))!=len(left)+len(right):raise RuleError('拖码号码不能重复或在两边重叠，请明确拆组')
        if len(left)*len(right)>max_items:raise RuleError(f'一次最多{MAX_ORDER_ITEMS}项，请分批')
        groups=itertools.product(left,right)
    elif compound:
        if play in ['i2','i3','i23','i4','special_pair','soft_pair']:
            choices=number_list(selection);size=2 if play in ('i2','special_pair','soft_pair') else 4 if play=='i4' else 3
        elif re.fullmatch('l[2-5]',play):
            if re.search('[^'+ZODIACS+r'\s,，、。+\-]',selection):raise RuleError('复式连肖只能填写生肖')
            choices=re.findall('['+ZODIACS+']',selection);size=int(play[1:])
        else:raise RuleError('请把该玩法的复式拆成单组录入')
        if len(set(choices))!=len(choices) or len(choices)<size:raise RuleError('复式选项不能重复，且数量不能少于每组数量')
        if math.comb(len(choices),size)>max_items:raise RuleError(f'一次最多{MAX_ORDER_ITEMS}项，请分批')
        groups=itertools.combinations(choices,size)
    else:return make_items(play,selection,amount,c,source)
    items=[]
    for group in groups:items.extend(make_items(play,' '.join(map(str,group)),amount,c,source))
    return items


def drag_numbers(side,config):
    side=side.strip()
    if len(side)==1 and side in ZODIACS:return numbers_for(side,config)
    if re.fullmatch(r'\d{1,2}(?:[ \t+.]+\d{1,2})*',side):return number_list(side)
    raise RuleError('二中二拖码的每边请填单个生肖或明确号码，号码可用加号、点或空格分开')


def wave_numbers(selection,c):
    """选号波色与独立wave金额分开，依据原程序识别预览。"""
    if selection not in ['红波','蓝波','绿波','红单','红双','蓝单','蓝双','绿单','绿双']:return None
    return [n for n in range(1,50) if wave(n,c)==selection[0] and ('单' not in selection or n%2==1) and ('双' not in selection or n%2==0)]


def zodiac_budget_items(zodiac_name, amount, config, source, warnings, *, exact=False):
    numbers=numbers_for(zodiac_name,config)
    budget=dec(amount)
    if budget<=0:raise RuleError('包金额须大于0')
    if exact and budget>D('1000000000'):raise RuleError('每肖包金额须不超过10亿')
    unit=budget/len(numbers)
    if exact:
        quantum=D('.1') if config.get('decimal_amount') else D(1)
        if unit!=unit.quantize(quantum):
            raise ReviewRequired({'code':'zodiac_budget_split','message':f'{zodiac_name}有{len(numbers)}个号码，按当前金额精度无法平分{fmt(budget)}元，请明确各号金额。'})
    else:
        unit=max(D(1),unit)
        if config.get('decimal_amount'):
            if unit!=q1(unit):raise RuleError('包金额分配后超过一位小数，请分别输入每个号码的金额')
        else:unit=unit.to_integral_value(rounding=ROUND_FLOOR)
        actual=unit*len(numbers)
        if actual!=budget:warnings.append(f'{source}：输入包金额{fmt(budget)}，分配为{len(numbers)}号各{fmt(unit)}，实际入账{fmt(actual)}。整数分配时舍去余数，每号最低1元。')
    return make_items('std',' '.join(map(str,numbers)),unit,config,source)


def parse_text(raw,c):
    if not isinstance(raw,str) or not raw.strip():raise RuleError('请先粘贴原文')
    if len(raw)>20000:raise RuleError('每次最多20000字，请分批录入')
    review_input(raw)
    if '倍' not in raw:
        return _parse_text(raw,c)
    blocks=[]
    plain=[]
    for line in raw.splitlines():
        body, odds = standard_odds_note(line)
        if odds is None:
            plain.append(line)
            continue
        if any(line.strip() for line in plain):
            blocks.append(('\n'.join(plain),None))
        plain.clear()
        blocks.append((body,odds))
    if any(line.strip() for line in plain):
        blocks.append(('\n'.join(plain),None))
    result={'items':[],'explanations':[],'warnings':[]}
    normalized=[]
    for body,odds in blocks:
        part=_parse_text(body,c)
        if odds is not None:
            if any(item['play']!='std' for item in part['items']):
                raise RuleError('46倍、47倍只适用于特码号码，请把其他玩法另起一行')
            for item in part['items']:
                item.update(odds=odds,odds_override=odds)
        for key in result:
            result[key].extend(part[key])
        normalized.append((odds+'倍 ' if odds is not None else '')+part['normalized'])
        if len(result['items'])>MAX_ORDER_ITEMS:
            raise RuleError(f'一次最多{MAX_ORDER_ITEMS}项，请分批')
    result['normalized']='\n'.join(normalized)
    result['total']=fmt(sum((dec(item['amount']) for item in result['items']),D(0)))
    return result

def matches_saved_item(item, built):
    """Validate saved explicit odds using the same constraints as text entry."""
    if 'odds_override' in item:
        if item['play']!='std' or item['odds_override'] not in ('46','47'):
            return False
        built=built|{'odds':item['odds_override']}
    return all(built[key]==item[key] for key in ('play','key','content','odds','rebate'))

def _parse_text(raw,c):
    work=unicodedata.normalize('NFKC',normalize_original_formats(raw)).replace('打','各').replace('压','各').replace('免','兔').replace('候','猴').replace('兰','蓝')
    work=expand_named_zodiac_groups(normalize_confirmed_number_formats(work))
    for x in ['联','莲','练']:work=work.replace(x,'连')
    if any(x in work for x in ['倍','取消','换成','撤单']):raise RuleError('请直接输入金额，或在「操作详单」中改单和撤单')
    work=re.sub(r'(['+ZODIACS+r']+)\s*平(?=\s*\d)',r'平特\1',work)
    work=re.sub(r'平(['+ZODIACS+r']+)(?=\s*\d)',r'平特\1',work)
    work=re.sub(r'(['+ZODIACS+r']+)(\d+(?:\.\d)?)平',r'平特\1各\2',work)
    work=re.sub(r'【([\d.,、\s-]+)】(三中三|二中二)('+AMT+r')',r'\2 \1各\3',work)
    work=normalize_input(work)
    items=[];explanations=[];warnings=[]
    for line_no,line in enumerate(work.splitlines(),1):
        text=line.strip(' ,，;；。')
        while text:
            original=text;play='std';compound=False;packed=False;category_word=None
            if text.startswith('复式'):compound=True;text=text[2:].lstrip()
            if text.startswith('包'):packed=True;text=text[1:].lstrip(' :：,，、')
            for prefix,p in PREFIXES:
                if text.startswith(prefix) and (prefix!='合数' or re.match(r'[\s:：]*\d',text[len(prefix):])):
                    play=p;text=text[len(prefix):].lstrip(' :：');break
            if text.startswith('特') and not text.startswith('特肖'):
                if re.match('特['+ZODIACS+']',text):play='tx_std'
                text=text[1:].lstrip(' :：,，、')
            if play=='tail0':text='0'+('各' if re.match(r'^\d',text) else '')+text
            each=EACH if play=='std' else COMPLEX_EACH
            bare = _BARE_SPECIAL_ZODIAC.match(text) if text == original and play == 'std' else None
            m=re.match(r'(.+?)\s*(?P<marker>'+each+r')\s*(?P<amount>'+AMT+r')\s*(?P<units>'+AMOUNT_UNITS+r')(?=$|[,，;；。\s]|\.)',text)
            zodiac_pair_budget=False
            if bare:
                play = 'tx_std'
                selection, amount = bare[1], chinese_number(bare[2])
                rest = text[bare.end():]
            elif m:
                selection,amount=m.group(1),chinese_number(m['amount']);rest=text[m.end():]
                zodiac_pair_budget=(play=='std' and not compound and not packed and m['marker']=='各'
                                    and m['units'] in ('元','圆') and re.fullmatch(f'[{ZODIACS}]{{2}}',selection))
            else:
                m=re.match(r'(\d{1,2})\s*(?:[/=\-]|号买|买|\s+)\s*('+AMT+r')\s*'+AMOUNT_UNITS+r'(?=$|[,，;；。\s])',text)
                if not m:
                    allowed='['+ZODIACS+']+' if not packed else '(?:['+ZODIACS+']|[红蓝绿]波?)'
                    m=re.match('('+allowed+r')\s*('+AMT+r')\s*'+AMOUNT_UNITS+r'(?=$|[,，;；。\s])',text) if packed or play in ['tx_std','pt_std'] or play.startswith(('l','szod')) else None
                if not m:raise RuleError(f'第{line_no}行无法完整识别：{original[:70]}。请写“玩法 内容各金额”，或使用明确录入。')
                selection,amount=m.group(1),chinese_number(m.group(2));rest=text[m.end():]
            selection=selection.strip(' ,，、。')
            if play=='std' and re.search(r'\d\s*/\s*\d',selection):raise RuleError('斜杠连号与单号/金额存在歧义，请用空格或逗号核对后录入')
            for prefix,p in PREFIXES:
                if selection.endswith(prefix):
                    play=p;selection=selection[:-len(prefix)].strip()
                    # 原挑码复试肖/三二按此后置写法提交，面板明确预览所有k组合。
                    if play in ['i2','i3','i4','l2','l3','l4','l5']:compound=True
                    break
            rng=re.fullmatch(r'(\d{1,2})\s*(到|至)\s*(\d{1,2})',selection.strip())
            if rng:
                if play=='digit_sum' and not 1<=int(rng[1])<=int(rng[3])<=13:raise RuleError('合数须在1—13之间，区间起止须递增')
                lo,hi=max(1,int(rng[1])),min(49,int(rng[3]))
                if lo>hi:raise RuleError('区间起止无效')
                selection=' '.join(map(str,range(lo,hi+1)))
            source=original[:len(original)-len(rest)]
            if packed:
                if compound or play!='std':raise RuleError('该玩法不能用这种包金额写法，请直接输入各项金额')
                label=selection.strip()
                if label in ['红','蓝','绿','红波','蓝波','绿波']:
                    part=make_items('wave',label if label.endswith('波') else label+'波',amount,c,source)
                elif label in ZODIACS and len(label)==1:
                    part=zodiac_budget_items(label,amount,c,source,warnings)
                else:raise RuleError('目前包金额已核对单生肖及包红/蓝/绿，其余写法请明确录入')
            elif zodiac_pair_budget:
                if selection[0]==selection[1]:
                    raise ReviewRequired({'code':'duplicate_zodiac_budget','message':'每肖包金额须填写两个不同生肖。'})
                part=[item for label in selection for item in zodiac_budget_items(label,amount,c,source,warnings,exact=True)]
            else:
                if play=='std' and re.fullmatch('['+ZODIACS+r'\s,，、]+',selection.strip()):
                    selection=' '.join(str(n) for z in re.findall('['+ZODIACS+']',selection) for n in numbers_for(z,c))
                if play=='std':
                    ns=wave_numbers(selection.strip(),c)
                    if ns is None:ns=position_numbers(selection)
                    if ns is None:
                        from number_categories import text_category_numbers
                        ns=text_category_numbers(selection,c)
                        if ns is not None:category_word=selection.strip()
                    if ns is not None:selection=' '.join(map(str,ns))
                    else:
                        labels={'家禽':'beast','野兽':'beast','大':'bsize','小':'bsize','单':'oeven','双':'oeven'}
                        play=labels.get(selection.strip(),play)
                part=parsed_groups(play,selection,amount,c,source,compound,MAX_ORDER_ITEMS-len(items))
            items.extend(part)
            if len(items)>MAX_ORDER_ITEMS:raise RuleError(f'一次最多{MAX_ORDER_ITEMS}项，请分批')
            explanation={'line':line_no,'source':source,'items':len(part),'subtotal':fmt(sum(dec(i['amount']) for i in part))}
            if category_word:explanation['category']=category_word
            explanations.append(explanation)
            text=rest.lstrip(' ,，;；。.\t')
    if not items:raise RuleError('没有完整识别的明细')
    return {'items':items,'explanations':explanations,'normalized':work,'warnings':warnings,'total':fmt(sum(dec(i['amount']) for i in items))}

def reviewed_three_zodiac_match(before, after, config):
    if before.keys() != after.keys():
        return False
    clarified = {region: explicit_reviewed_three_zodiac_groups(text) for region, text in before.items()}
    if not any(clarified.values()):
        return False

    def item_counts(text):
        return Counter((item['play'], tuple(sorted(item['content'])) if item['play'] == 'l3' else tuple(item['content']),
                        item['amount']) for item in parse_text(text, config)['items'])

    try:
        return all(item_counts(clarified[region] or text) == item_counts(after[region])
                   for region, text in before.items())
    except RuleError:
        return False


def validate_draw(nums):
    if not isinstance(nums,list) or len(nums)!=7 or any(type(n) is not int or not 1<=n<=49 for n in nums) or len(set(nums))!=7:raise RuleError('请输入7个不同的01—49号码，最后一个为特码')
    return nums

def is_win(item,nums,c,style='detail'):
    p=item['play'];v=item['content'];sp=nums[6];normal=nums[:6];zs=[zodiac(n,c) for n in nums]
    if p=='std':return v[0]==sp
    if p=='pnum':return v[0] in normal
    if p=='tx_std':return v[0]==zs[6]
    if p=='pt_std':return v[0] in zs
    if p in ['tail','tail0']:return v[0] in [n%10 for n in nums]
    if p=='digit_sum':return any(n//10+n%10==v[0] for n in nums)
    if p.startswith('tlink'):return all(t in [n%10 for n in nums] for t in v)
    if p.startswith('nhit'):return all(n not in nums for n in v)
    if p.startswith('szod'):return zs[6] in v
    if p in ['i2','i3']:return all(n in normal for n in v)
    if p=='i4':return all(n in nums for n in v)
    if p=='soft_pair':return all(n in nums for n in v)
    if p=='special_pair':return (v[0]==sp and v[1] in normal) or (v[1]==sp and v[0] in normal)
    if p=='i23':return sum(n in normal for n in v)>=2
    if re.fullmatch('l[2-5]',p):return all(z in zs for z in v)
    if p=='wave':return v[0][0]==wave(sp,c) and ('单' not in v[0] or sp%2==1) and ('双' not in v[0] or sp%2==0)
    if p=='beast':
        if style=='complex' and sp==49:return False
        sets={'家禽':list('鼠虎马羊鸡狗猪') if style=='complex' else list('牛马羊鸡狗猪'),'野兽':list('牛虎兔龙蛇猴') if style=='complex' else list('鼠虎兔龙蛇猴')}
        return zs[6] in sets[v[0]]
    if p in ['bsize','oeven']:
        if style=='complex' and sp==49:return False
        return (sp>=25 if v[0]=='大' else sp<25) if p=='bsize' else (sp%2==1 if v[0]=='单' else sp%2==0)
    raise RuleError('未实现的玩法')

def settle(orders,nums):
    validate_draw(nums);groups={};lines=[];complex_buckets={}
    for order in orders:
        order_config=order['snapshot'];b=w=r=D(0)
        for item in order['items']:
            c=item.get('basis_snapshot',order_config)
            amount=dec(item['amount']);reb=amount*dec(item['rebate'])/100;hit=is_win(item,nums,c);prize=amount*dec(item['odds']) if hit else D(0)
            b+=amount;r+=reb;w+=prize
            row={'order_id':order['id'],'client':order['client_name'],'play':item['play'],'key':item['key'],'content':item['content'],'amount':fmt(amount),'odds':item['odds'],'rebate':fmt(reb),'hit':hit,'payout':fmt(prize)}
            if item['play'] not in ['std','tx_std','pt_std']:
                k=(order['client_id'],item['play'],json.dumps(item['content'],ensure_ascii=False),item['odds'],json.dumps({k:c[k] for k in ['zodiac_cycle','red','blue','green']},sort_keys=True))
                entry=complex_buckets.setdefault(k,{'item':item,'config':c,'amount':D(0),'client':order['client_name']});entry['amount']+=amount
            lines.append(row)
        group=groups.setdefault(order['client_id'],{'client':order['client_name'],'bet':D(0),'payout':D(0),'rebate_raw':D(0),'order_net':D(0)})
        group['bet']+=q1(b);group['payout']+=q1(w);group['rebate_raw']+=r;group['order_net']+=q1(b-q1(r)-w)
    for g in groups.values():
        g['rebate']=refund_round(g['rebate_raw']);g['net']=q1(g['bet']-g['rebate']-g['payout'])
    total={k:fmt(sum((g[k] for g in groups.values()),D(0))) for k in ['bet','payout','rebate','net']}
    alt=[]
    for entry in complex_buckets.values():
        it=entry['item'];hit=is_win(it,nums,entry['config'],'complex');payout=js_round(entry['amount']*dec(it['odds'])) if hit else D(0)
        alt.append({'client':entry['client'],'key':it['key'],'content':it['content'],'amount':fmt(entry['amount']),'hit':hit,'payout':fmt(payout)})
    alt_b=sum((dec(x['amount']) for x in alt),D(0));alt_w=sum((dec(x['payout']) for x in alt),D(0))
    return {'lines':lines,'groups':[{k:fmt(v) if isinstance(v,D) else v for k,v in g.items()} for g in groups.values()],'total':total,'complex_page':{'lines':alt,'bet':fmt(alt_b),'payout':fmt(alt_w),'net':fmt(alt_b-alt_w)},'basis':'明细对账：每客户原始返水小计按0.7阈值取整；其他玩法页单独显示本金减中奖，不扣返水。'}

def summaries(orders,c):
    nums={n:D(0) for n in range(1,50)};zs={z:{'tx':D(0),'pt':D(0)} for z in ZODIACS};others={};total=D(0)
    payout_deltas=dict.fromkeys(nums,D(0));default_odds=dec(c['risk_odds'])
    for o in orders:
        for it in o['items']:
            a=dec(it['amount']);total+=a;p=it['play']
            if p=='std':
                number=it['content'][0];nums[number]+=a
                if 'odds_override' in it:payout_deltas[number]+=a*(dec(it['odds_override'])-default_odds)
            elif p in ['tx_std','pt_std']:zs[it['content'][0]]['tx' if p=='tx_std' else 'pt']+=a
            else:
                key=it['key']+'|'+','.join(map(str,it['content']));others[key]=others.get(key,D(0))+a
    pool=js_round(sum(nums.values())*dec(c['risk_pool_rate']))
    risk=[{'number':n,'amount':fmt(a),'risk':fmt(pool-a*default_odds-payout_deltas[n]),'zodiac':zodiac(n,c),'wave':wave(n,c)} for n,a in nums.items()]
    return {'total':fmt(total),'orders':len(orders),'standard_total':fmt(sum(nums.values())),'numbers':risk,'zodiacs':[{'zodiac':z,'tx':fmt(v['tx']),'pt':fmt(v['pt'])} for z,v in zs.items()],'other':[{'key':k.split('|')[0],'content':k.split('|')[1],'amount':fmt(a)} for k,a in sorted(others.items())],'risk_basis':f"标准特码报表按单注赔率或统一赔率{c['risk_odds']}、净收系数{c['risk_pool_rate']}试算"}
