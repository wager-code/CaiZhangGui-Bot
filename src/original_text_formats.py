"""财富通可读 custom_formats.py 中有明确转换的输入格式。

依据 reference/财富通/app/services/custom_formats.py 的对应正则和常量。
保留未匹配文字交给主解析器完整校验，不执行原文件的整段兜底重写。
年龄、男女肖与波色的固定映射沿用该原文件；不从其他软件推导。
"""
import re
from input_compat import AMOUNT_UNITS,COMPLEX_EACH

ZOD='鼠牛虎兔龙蛇马羊猴鸡狗猪'
AGE_ZODIAC=['马','蛇','龙','兔','虎','牛','鼠','猪','狗','鸡','猴','羊']
GENDER_NUMBERS={
 '男肖':{1,13,25,37,49,3,15,27,39,5,17,29,41,6,18,30,42,7,19,31,43,9,21,33,45,11,23,35,47},
 '女肖':{2,14,26,38,4,16,28,40,8,20,32,44,10,22,34,46,12,24,36,48},
}
WAVE_NUMBERS={
 '红':{1,2,7,8,12,13,18,19,23,24,29,30,34,35,40,45,46},
 '蓝':{3,4,9,10,14,15,20,25,26,31,36,37,41,42,47,48},
 '绿':{5,6,11,16,17,21,22,27,28,32,33,38,39,43,44,49},
}

def small_chinese_amount(text):
 digits={z:i for i,z in enumerate('一二三四五六七八九',1)}
 if text in digits:return digits[text]
 if text=='十':return 10
 if text.startswith('十') and len(text)>1:return 10+digits.get(text[1],0)
 if text.endswith('十') and len(text)>1:return digits.get(text[0],0)*10
 return 0

def position_numbers(selection):
 match=re.fullmatch(r'([0-9])尾|([0-4])头',selection.strip())
 if not match:return None
 return [n for n in range(1,50) if (n%10==int(match[1]) if match[1] is not None else n//10==int(match[2]))]

def normalize_position_formats(text):
 # 原custom_formats的点分隔尾数及+共用金额转换；只重写完整匹配的行。
 if '尾' in text:text=re.sub(r'(\d(?:\.\d)+)尾\s*(?:各数|各号|个数|各|个)?\s*(\d+)',lambda m:'+'.join(d+'尾' for d in m[1].split('.'))+'各'+m[2],text)
 lines=[]
 category=r'(?:[0-9]尾|[0-4]头|['+ZOD+r']+|[红蓝绿]波|[红蓝绿][单双])'
 if '+' in text:
  from number_categories import TEXT_STANDARD_WORDS
  category='(?:'+category+'|'+'|'.join(re.escape(key) for key in sorted(TEXT_STANDARD_WORDS,key=lambda k:(-len(k),k)))+')'
 for line in text.splitlines():
  match=re.fullmatch(r'\s*('+category+r'(?:\s*\+\s*'+category+r')+)\s*各\s*(\d+)\s*('+AMOUNT_UNITS+r')\s*',line)
  if match:lines.extend(part.strip()+'各'+match[2]+(match[3] or '') for part in match[1].split('+'))
  else:lines.append(line)
 text='\n'.join(lines)
 # 原编译_tag_normal_num_a有“号码平码金额”标记；保留未知尾文校验。
 if '平码' not in text:return text
 # 明确的“平码 号码列表 金额标记 金额”不能被前一笔数字+平码吞并。
 horizontal=r'[^\S\r\n]*'
 prefix_pattern=r'平码'+horizontal+r'\d{1,2}(?:[ \t.,，、。;；:/\\|_+=*×—()\[\]【】-]+\d{1,2})*'+horizontal+COMPLEX_EACH+horizontal+r'\d+(?:\.\d)?'
 prefix_positions={match.start() for match in re.finditer(prefix_pattern,text)}
 def postfix(match):
  return match[0] if match.start('tag') in prefix_positions else '平码'+match[1]+'各'+match[3]
 return re.sub(r'(?<!\d)(\d{1,2})'+horizontal+r'(?P<tag>平码)'+horizontal+r'(?:各|每|[=:：])?'+horizontal+r'(\d+(?:\.\d)?)',postfix,text)

def normalize_original_formats(text):
 text=normalize_position_formats(text.replace('干','千').replace('兰','蓝'))
 def pack(match):
  amount=small_chinese_amount(match[2])
  return ' '.join(f'包{z}{amount}' for z in match[1]) if amount>0 else match[0]
 text=re.sub(r'包肖(['+ZOD+r']+)肖?([一二三四五六七八九十]+)',pack,text)
 def parenthesized_link(match):
  amount=int(match[3]) if match[3].isdigit() else small_chinese_amount(match[3])
  groups=re.findall('['+ZOD+']+',match[2])
  return '\n'.join(f'{match[1]}连肖 {g}各{amount}' for g in groups) if amount>0 and groups else match[0]
 if '有' in text:text=re.sub(r'([二三四五2345])有\s*((?:['+ZOD+r'（）\s]+?))\s*(?:各组|各)\s*([一二三四五六七八九十\d]+)',parenthesized_link,text)
 def named_link(match):
  zodiacs=''.join(re.findall('['+ZOD+']',match[3]))
  if not zodiacs:return match[0]
  return ('复式 ' if match[1] else '')+f'{match[2]}连肖 {zodiacs} {match[4] or "各"}{match[5]}'
 if '有' in text:text=re.sub(r'(复式)?\s*([二三四五2345])有\s*[:：]?\s*(['+ZOD+r'](?:[\-—、，,\s]*['+ZOD+r'])*)\s*(?:[=:：])?\s*(各组|每注|各)?\s*(\d+)',named_link,text)
 text=re.sub(r'(男肖|女肖)\s*(?:各数|各号|个数|各|个)(\d+)',lambda m:' '.join(f'{n:02d}' for n in sorted(GENDER_NUMBERS[m[1]]))+' 各'+m[2],text)
 def age(match):
  values=re.findall(r'1[0-2]|[1-9]',match[1])
  zodiacs=[AGE_ZODIAC[int(value)-1] for value in values if 1<=int(value)<=12]
  return ''.join(zodiacs)+' 各号'+match[2] if zodiacs else match[0]
 if '岁' in text:text=re.sub(r'(?<![\d])((?:1[0-2]|[1-9])(?:[岁/、.,，。\s\-]+(?:1[0-2]|[1-9]))*[、.,，。/\s\-]*岁)\s*(?:各号|各数|个数|各)\s*(\d+)',age,text)
 text=re.sub(r'(?<!\d)(\d{1,2})\s*([一二三四五六七八九十百千万两]{2,})(?=\s|$|\n)',r'\1=\2',text)
 text=re.sub(r'(?<!\d)(\d{1,2})\s*([一二三四五六七八九十]+)(?=[块元米钱斤])',r'\1各\2',text)
 def two_wave(match):
  numbers=WAVE_NUMBERS[match[1]]|WAVE_NUMBERS[match[2]]
  numbers={n for n in numbers if n%2==(1 if match[3]=='单' else 0)}
  return ' '.join(f'{n:02d}' for n in sorted(numbers))+' 各'+match[4] if numbers else match[0]
 return re.sub(r'([蓝绿红])([蓝绿红])([单双])各[号数](\d+)',two_wave,text)
