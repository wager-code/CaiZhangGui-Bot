"""Input formats evidenced by WealthTong or confirmed by the user."""
import re
import unicodedata
ZOD='鼠牛虎兔龙蛇马羊猴鸡狗猪'
AMT=r'(?:\d+(?:\.\d)?|[零一二两三四五六七八九十百千万]+)'
# 普通解析和共享金额预处理使用同一金额后缀表。
AMOUNT_UNITS=r'[米元圆块斤快蚊焖闷A￥¥#]*'
EACH=r'(?:每个数各|每注|每组|各组|各数|个数|各号|个号|每号|每个|各买|各散|各|个|每|=)'
COMPLEX_EACH='(?:各注|组|:|：|-|'+EACH+')'
REGIONS={'新澳门':'Macau','新澳':'Macau','澳门':'Macau','澳':'Macau','门':'Macau','新':'Macau','老澳门':'OldMacau','老澳':'OldMacau','老奥':'OldMacau','旧澳':'OldMacau','旧奥':'OldMacau','旧':'OldMacau','老':'OldMacau','香港':'HK','港':'HK','香':'HK'}

_SPACE=r'[ \t]*'
_CLAUSE_BOUNDARY=r'(^|[,、;。])'+_SPACE
_CLAUSE_START=_CLAUSE_BOUNDARY+r'((?:特码|散码)'+_SPACE+r')?'
_CLAUSE_END=r'(?=$|[,、;。])'
_NUMERIC_AMOUNT=r'[0-9]+(?:\.[0-9])?'
# The knowledge seed uses this marker to defer examples on older servers.
FEEDBACK_FORMATS_SUPPORTED = True
_LEADING_STANDARD_ODDS = re.compile(r'^[ \t]*(46|47)[ \t]*倍[ \t,、:：]*(?=\S)')
_TRAILING_STANDARD_ODDS = re.compile(r'(?:[ \t,、]+(46|47)[ \t]*倍|[ \t]*\([ \t]*(46|47)[ \t]*倍[ \t]*\))[ \t,、;。]*$')
_NUMBER_AMOUNT_DASH = re.compile(
    _CLAUSE_START + rf'([0-9]{{1,2}}){_SPACE}一{_SPACE}({_NUMERIC_AMOUNT}{_SPACE}{AMOUNT_UNITS})(?=$|[\s,、;。])',
    re.M,
)
_NOT_HIT_SUFFIX = re.compile(
    rf'(?:(?P<numbers>[0-9]{{1,2}}(?:[ .、,，/\t-]+[0-9]{{1,2}})+)[ .、,，\t]+)?'
    rf'(?P<count>\d{{1,2}}|三|五)不中\s*(?P<amount>{AMT})\s*(?:元|米|块|斤)?'
)
_PER_NUMBER_SUFFIX=re.compile(
    _CLAUSE_START+rf'([{ZOD}]+){_SPACE}各{_SPACE}({_NUMERIC_AMOUNT})(?:{_SPACE}[元圆])?{_SPACE}一个数{_SPACE}'+_CLAUSE_END,
    re.M,
)
_SLASH_LIST=re.compile(
    _CLAUSE_START+rf'([0-9]{{1,2}}(?:{_SPACE}/{_SPACE}[0-9]{{1,2}})+)'
    rf'{_SPACE}(各(?:号|数)?|每号|每个数各){_SPACE}({_NUMERIC_AMOUNT})(?:{_SPACE}([元圆]))?{_SPACE}'+_CLAUSE_END,
    re.M,
)
_THREE_ZODIAC_GROUPS=re.compile(
    _CLAUSE_BOUNDARY+rf'(?:(三连肖|3连肖|特码|散码)(?:{_SPACE}:)?{_SPACE})?'
    rf'([{ZOD}]{{3}}(?:(?:[ \t\n]*[,、][ \t\n]*|[ \t\n]+)[{ZOD}]{{3}})+)'
    rf'{_SPACE}(?:一组|各组|各){_SPACE}({_NUMERIC_AMOUNT}(?:{_SPACE}[元圆])?)(?=$|[\s,、;。])',
    re.M,
)
_LINK_SIZES=dict(zip('二三四五2345',(2,3,4,5,2,3,4,5)))
_NAMED_SHARED_GROUPS=re.compile(
    rf'(?<![^\s,、;。])(?P<compound>复式{_SPACE})?(?P<size>[二三四五2-5])连肖(?:{_SPACE}:)?{_SPACE}'
    rf'(?P<groups>[{ZOD}]{{2,5}}(?:(?:[ \t\n]*[,、。-][ \t\n]*|[ \t\n]+)[{ZOD}]{{2,5}})+)'
    rf'(?:[ \t\n]*[。])?[ \t\n]*(?:一组|各组|各){_SPACE}(?P<amount>{_NUMERIC_AMOUNT}{_SPACE}{AMOUNT_UNITS})'
    r'(?=$|[\s,、;。])',
    re.M,
)

def standard_odds_note(line):
    """An unambiguous odds note applies to the standard items on one line."""
    normalized = unicodedata.normalize('NFKC', line)
    if '倍' not in normalized:
        return line, None
    leading = _LEADING_STANDARD_ODDS.match(normalized)
    if leading:
        return normalized[leading.end():], leading[1]
    trailing = _TRAILING_STANDARD_ODDS.search(normalized)
    if trailing and normalized[:trailing.start()].strip():
        return normalized[:trailing.start()], trailing[1] or trailing[2]
    return line, None

def normalize_confirmed_number_formats(text):
    """Rewrite complete clauses so the ordinary parser validates range and amount."""
    text = _NUMBER_AMOUNT_DASH.sub(lambda m: f'{m[1]}{m[2] or ""}{m[3]}={m[4]}', text)
    text=_PER_NUMBER_SUFFIX.sub(
        lambda m: f'{m[1]}{m[2] or ""}{m[3]}各号{m[4]}',text,
    )
    return _SLASH_LIST.sub(
        lambda m: f'{m[1]}{m[2] or ""}{" ".join(n.strip() for n in m[3].split("/"))}{m[4]}{m[5]}{m[6] or ""}',text,
    )

def grouped_zodiacs_need_play(text):
    return any(m[2] not in ('三连肖','3连肖') for m in _THREE_ZODIAC_GROUPS.finditer(text))

def explicit_reviewed_three_zodiac_groups(text):
    text = unicodedata.normalize('NFKC', text).strip()
    match = _THREE_ZODIAC_GROUPS.fullmatch(text)
    if not match or match[2] is not None:
        return None
    groups = re.findall(rf'[{ZOD}]{{3}}', match[3])
    if any(len(set(group)) != 3 for group in groups):
        return None
    return '\n'.join(f'三连肖 {group}各{match[4]}' for group in groups)

def expand_named_zodiac_groups(text):
    def expand(match):
        groups=re.findall(rf'[{ZOD}]+',match['groups'])
        if match['compound'] or any(len(group)!=_LINK_SIZES[match['size']] for group in groups):
            return match[0]
        play=match['size']+'连肖'
        return '\n'+'\n'.join(f'{play} {group}各{match["amount"].strip()}' for group in groups)
    return _NAMED_SHARED_GROUPS.sub(expand,text)

def region_prefix(line):
    names='|'.join(sorted(REGIONS,key=len,reverse=True))
    header=re.fullmatch(r'\s*('+names+r')[，,。；;：:\s]*',line)
    if header:return REGIONS[header[1]],''
    m=re.match('^('+names+r')(?=$|[\s,，:：、∴.]|。(?=[0-9])|特|男肖|女肖|[0-9'+ZOD+'])',line)
    if not m:return None,line
    text=line[m.end():].lstrip(' ,，:：、∴.。')
    heading=re.match(r'^(?:特码|特)(?=$|[\s,，:：、.]|\d)',text)
    if heading:text=text[heading.end():].lstrip(' ,，:：、.')
    return REGIONS[m[1]],text

def split_order_regions(text, default_region):
    groups = {}
    region = default_region
    for line in text.splitlines():
        identified, body = region_prefix(line.strip())
        if identified:
            region = identified
        if body:
            groups.setdefault(region, []).append(body)
    return {region: '\n'.join(lines) for region, lines in groups.items()}

def normalize_input(work):
    work=re.sub(r'(?<=\d)~(?=\d)',' ',work)
    work=re.sub(r'([红蓝绿])波([单双])数',r'\1\2',work)
    # 用户2026-11-23确认“红波双50”为独立红双整注50；带“数”的原号码写法保持。
    work=re.sub(r'(?<![^\s,，、;；。])(?:波色[ \t]*)?红波双[ \t]*(?:(?:每注|各注|每组|各组|各|=|:|：)[ \t]*)?('+AMT+r')(?=$|[\s,，、;；。米元圆块斤快蚊焖闷A￥¥#])',r'波色 红双各\1',work)
    work=re.sub(r'(?m)^\s*加(['+ZOD+r']+)\s*('+AMT+r')',r'\1各\2',work)
    work=re.sub('(['+ZOD+r']+)平特\s*('+AMT+r')',r'平特\1各\2',work)
    work=re.sub('(['+ZOD+r']+)(?:[ \t]*\.[ \t]*)?肖\s*('+AMT+r')',r'特肖\1各\2',work)
    work=re.sub('(['+ZOD+r']+)(二|三|四|五)连(?:肖)?\s*('+AMT+r')',r'\2连肖 \1各\3',work)
    work=re.sub(r'(?:特肖|特)\s*[:：]?\s*(['+ZOD+r']+)\s*[,，、]\s*('+AMT+r')',r'特肖\1各\2',work)
    work=re.sub(r'(?<!\d)(\d{1,2})-{2,}\s*买',r'\1买',work)
    bracket=re.fullmatch(r'\s*((?:【['+ZOD+r']+】\s*)+)(二|三|四|五)连(?:肖)?(?:各组|各)\s*('+AMT+r')\s*(?:元|米|块|斤)?\s*',work)
    if bracket:
        work='\n'.join(bracket[2]+'连肖 '+group+'各'+bracket[3] for group in re.findall('【(['+ZOD+']+)】',bracket[1]))
    lines=[];pending=[]
    for raw in work.splitlines():
        line=raw.strip()
        if not line:continue
        if re.fullmatch(r'[\d\s.,，、/\-]+',line):pending.append(line);continue
        not_hit = _NOT_HIT_SUFFIX.fullmatch(line)
        if not_hit and (pending or not_hit['numbers']):
            numbers = ' '.join([*pending, not_hit['numbers'] or '']).strip()
            line = f"{not_hit['count']}不中 {numbers}各{not_hit['amount']}"
            pending = []
        if pending:
            if re.match(r'^[\d\s.,，、/\-]+(?:每个数各|各数|个数|各号|各)',line):line=' '.join(pending+[line]);pending=[]
            else:lines.extend(pending);pending=[]
        lines.append(line)
    lines.extend(pending)
    return '\n'.join(lines)
