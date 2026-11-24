"""Original number-picker categories, separate from conflicting payout page rules."""
import re
from engine import RuleError,ZODIACS,zodiac,numbers_for,wave

ELEMENTS={'金':[3,4,11,12,25,26,33,34,41,42],'木':[7,8,15,16,23,24,37,38,45,46],'水':[13,14,21,22,29,30,43,44],'火':[1,2,9,10,17,18,31,32,39,40,47,48],'土':[5,6,19,20,27,28,35,36,49]}
ZODIAC_GROUPS={'家禽':'牛马羊鸡狗猪','野兽':'鼠虎兔龙蛇猴','天肖':'兔马猴猪牛龙','地肖':'蛇羊鸡狗鼠虎','前肖':'鼠牛虎兔龙蛇','后肖':'马羊猴鸡狗猪','阴肖':'鼠龙蛇马狗猪','阳肖':'牛虎兔羊鸡猴'}
_RED_BLUE_PARITY_SIZE = re.compile(r'(红蓝|蓝红)([单双])([大小])')

def category_numbers(key,c):
    if not isinstance(key,str):raise RuleError('选号类别无效')
    key={'家肖':'家禽','野肖':'野兽','大尾':'尾大','小尾':'尾小'}.get(key,key)
    if key in ZODIACS and len(key)==1:return numbers_for(key,c)
    if key in ELEMENTS:return list(ELEMENTS[key])
    if key in ZODIAC_GROUPS:return [n for n in range(1,50) if zodiac(n,c) in ZODIAC_GROUPS[key]]
    checks={
      '单':lambda n:n%2==1,'双':lambda n:n%2==0,'大':lambda n:n>=25,'小':lambda n:n<25,
      '大单':lambda n:n>=25 and n%2==1,'大双':lambda n:n>=25 and n%2==0,'小单':lambda n:n<25 and n%2==1,'小双':lambda n:n<25 and n%2==0,
      '合单':lambda n:(n//10+n%10)%2==1,'合双':lambda n:(n//10+n%10)%2==0,'合大':lambda n:n//10+n%10>=7,'合小':lambda n:n//10+n%10<=6,
      '尾大':lambda n:n%10>=5,'尾小':lambda n:n%10<=4}
    if key in checks:return [n for n in range(1,50) if checks[key](n)]
    combined = _RED_BLUE_PARITY_SIZE.fullmatch(key)
    if combined:
        return [n for n in range(1,50) if wave(n,c) in combined[1]
                and checks[combined[2]](n) and checks[combined[3]](n)]
    m=re.fullmatch(r'([0-9])尾',key)
    if m:return [n for n in range(1,50) if n%10==int(m[1])]
    m=re.fullmatch(r'([0-4])头',key)
    if m:return [n for n in range(1,50) if n//10==int(m[1])]
    m=re.fullmatch(r'([1-5])门',key)
    if m:return [n for n in range(1,50) if (n-1)//10+1==int(m[1])]
    m=re.fullmatch(r'([1-7])段',key)
    if m:return [n for n in range(1,50) if (n-1)//7+1==int(m[1])]
    m=re.fullmatch('([红蓝绿])(?:波|([单双大小]))?',key)
    if m:
        return [n for n in range(1,50) if wave(n,c)==m[1] and (not m[2] or n in category_numbers(m[2],c))]
    raise RuleError('此选号类别尚未核对：'+key)


# 没有独立金额玩法歧义、可按原挑码集合展开的完整文字类别。
# 大/小、单/双、家禽/野兽继续沿其既有独立玩法路径。
TEXT_STANDARD_WORDS=frozenset(
    list(ELEMENTS)+['天肖','地肖','前肖','后肖','阴肖','阳肖',
    '大单','大双','小单','小双','合单','合双','合大','合小',
    '尾大','尾小','大尾','小尾','红','蓝','绿',
    '红大','红小','蓝大','蓝小','绿大','绿小']+
    [str(n)+'门' for n in range(1,6)]+[str(n)+'段' for n in range(1,8)])

def text_category_numbers(selection,config):
    key=selection.strip()
    return category_numbers(key,config) if key in TEXT_STANDARD_WORDS or _RED_BLUE_PARITY_SIZE.fullmatch(key) else None
