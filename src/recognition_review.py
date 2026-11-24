"""Known ambiguous input forms: explain the edit required, never guess amounts."""
import re,unicodedata
from input_compat import (AMOUNT_UNITS,EACH,expand_named_zodiac_groups,grouped_zodiacs_need_play,
                          normalize_confirmed_number_formats,normalize_input,region_prefix,standard_odds_note)

_NUMBER=r'(?:0?[1-9]|[1-4][0-9])'
_DOT_AMOUNT_BOUNDARY=re.compile(
 rf'{EACH}[ \t]*[0-9]+\.[1-9]\.{_NUMBER}(?:[. ,、+\t\-]+{_NUMBER})*[ \t]*{EACH}[ \t]*[0-9零一二两三四五六七八九十百千万]',
)
_NUMERIC_RUN=re.compile(r'(?<![\d.])[0-9]+(?:\.[0-9])?(?:[ \t]+[0-9]+(?:\.[0-9])?)*')
_RUN_END=re.compile(r'[ \t]*'+AMOUNT_UNITS+r'[ \t]*(?=$|[,、;。])',re.M)
_AMOUNT_INTRO=re.compile(r'(?:'+EACH+r'|号买|买|[/\-])[ \t]*$')
_CLOCK_TIME=r'(?:[01]?[0-9]|2[0-3]):[0-5][0-9]'
_CHAT_TIME_PREFIX=rf'(?m)^(?:\[{_CLOCK_TIME}\][ \t,、]*|{_CLOCK_TIME}[ \t,、]+)(?=[0-9])'
_DUNHAO_MARKED_ORDERS=rf'(?<![0-9.]){_NUMBER}[ \t]*=[ \t]*[0-9]+(?:\.[0-9])?{AMOUNT_UNITS}[ \t]*、[ \t]*{_NUMBER}[ \t]*=[ \t]*(?=[0-9])'
_HAN_DIGIT_AMOUNT=rf'{EACH}[ \t]*[零〇一二两三四五六七八九]{{2,}}(?=$|[ \t\n,、;。米元圆块斤快蚊焖闷])'


def has_unmarked_number_amounts(text):
 # Use the same continuation rules as the parser before checking numeric runs.
 # A preceding marked amount is outside the possible number list.
 text=normalize_input(text)
 for match in _NUMERIC_RUN.finditer(text):
  tokens=match[0].split()
  if len(tokens)<4 or not _RUN_END.match(text,match.end()):continue
  if _AMOUNT_INTRO.search(text[:match.start()]):tokens=tokens[1:]
  last_non_number=max((i for i,token in enumerate(tokens[:-1]) if not re.fullmatch(_NUMBER,token)),default=-1)
  first_possible_group=((last_non_number+2)//2)*2
  if len(tokens)-first_possible_group>=4:return True
 return False

def review_reason(raw):
 if not isinstance(raw,str) or len(raw)>20000:return None
 text=unicodedata.normalize('NFKC',raw)
 # Review the same explicit clauses accepted by the parser, including region headers.
 text='\n'.join(standard_odds_note(region_prefix(line.strip())[1])[0] for line in text.splitlines())
 if grouped_zodiacs_need_play(expand_named_zodiac_groups(text)):
  return {'code':'zodiac_group_play','message':'已看到三个生肖一组及共用金额，请明确玩法。如果是三连肖，请在第一组前写“三连肖”；其他玩法请分组注明。'}
 text=normalize_confirmed_number_formats(text)
 rules=[
  ('slash_numbers',r'(?<!\d)\d{1,2}(?:\s*/\s*\d{1,2})+\s*[,，、]?\s*(?:各|每个数各|各号|各数|每号)\s*\d','号码与金额存在歧义，可能被斜杠分错。请把号码改为空格或逗号分隔，并明确写“各金额”，例如：01 02 03各10。'),
  ('odds_note',r'倍','特码请在一行开头明确写“46倍”或“47倍”，或把倍数用括号写在行尾。每行只填一个倍率，其他说明请核对后移除。'),
  ('long_dash_amount',r'(?<!\d)\d{1,2}\s*[—–]\s*\d+(?:\.\d)?(?=$|[,，;；。\s])','长横线连接的内容可能是号码或金额。请逐笔改成明确格式，例如：01=20，02各30。'),
  ('per_number_suffix',r'\d+(?:\.\d)?\s*[元圆]?\s*一个数','“一个数”的金额对象需要明确。每个号码请写“牛各数10”；按生肖整注请写“特牛10”，核对后再识别。'),
  ('combined_sum_category',r'合数[单双][大小]','合数单双与号码单双是不同条件，不能猜测组合范围。请用挑码核对条件，或明确填写号码后再下单。'),
  ('dotted_chinese_amount',r'(?<!\d)\d{1,2}\s*[.。]\s*[一二两三四五六七八九十百千万]+','号码与中文金额用点连接，可能把多笔金额合并。请逐笔改成明确格式，例如：22各30，34 46各10。'),
  ('chat_time_prefix',_CHAT_TIME_PREFIX,'开头像聊天时间，也可能是号码和金额。请核实后移除时间，或用逗号逐笔写清金额。'),
  ('dunhao_marked_orders',_DUNHAO_MARKED_ORDERS,'顿号分开的两笔都有等号，前一笔金额可能被当成号码。请用逗号分笔，例如“07=8，18=6”。'),
  ('han_digit_amount',_HAN_DIGIT_AMOUNT,'连续中文数字缺少明确金额读法。请核实后改写成阿拉伯数字金额。')]
 for code,pattern,message in rules:
  if re.search(pattern,text):return {'code':code,'message':message}
 if _DOT_AMOUNT_BOUNDARY.search(text):
  return {'code':'decimal_group_boundary','message':'点号可能是金额的小数点，也可能分隔下一组号码。请用逗号或换行明确分组，例如“12.24.48各220，05.17各30”或“12.24.48各220.5，17各30”。'}
 if has_unmarked_number_amounts(text):
  return {'code':'unmarked_number_amounts','message':'连续数字没有明确号码和金额的边界。若多号同额，请写“12 24 48各220”；若是多笔单号，请逐笔写“12=24，48=220”。'}
 return None
