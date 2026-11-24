# SixCount

SixCount 是本机微信统计工作台。当前实现会话名单、期号、消息收录、人工核对、开奖、命中明细、特码逐号风险和图片总结。

## 启动工作台

需要 Python 3.12。工作台和 SQLite 账本不需要第三方库。

```powershell
python -B -X utf8 tools/serve.py
```

打开 `http://127.0.0.1:8765`。用 `--demo` 启动会加载独立演示账本 `local/demo.sqlite3`。演示使用 2026-11-23 新澳 2026327 期，统计 749、赔付 1,630、返水 30，净额 −911。对参考资料中语义有歧义的一条，演示用明确的 `01到24各6` 复现已确认的金额分布。

1. 新建地区和期号。同一个地区同时只能有一期处于收录中。
2. 在「会话名单」只启用要统计的好友和群。未建立微信绑定的会话也能从工作台手动录入。
3. 录入消息后，在「入账明细」展开原文。有歧义时去「待核对」修正，原文始终保留。已经截止的原账期不会被替换为新一期。
4. 点「同步开奖」或录入六个平码及一个特码。成功保存后截止本期，并显示逐项命中、赔付、返水和净额。
5. 「特码逐号风险」按历史快照计算特码池的 49 种情景，查看单号时同时列出金额、赔付与净额。网页下载和微信发送的图片总结使用同一版式及结算数据。每页最多 54 笔，最后一页显示赔付、返水和净额。

后台只在本机回环地址提供服务。工作台的数据保存在 `local/sixcount.sqlite3`，可用 `--db` 指定其他本机文件。跨设备账户与账本同步、飞单及全玩法最差情景仍在后续范围。

### 新澳开奖

默认读取两个第三方开奖历史页。使用完整七位期号，例如 `2026327`。仅当两个页面都列出该期、日期相同且七个号码一致时，系统保存并记录来源。源不可用、同一期冲突或开奖尚未出现时，页面会显示失败并保留现有数据。

- [饕餮开奖网 · 新澳历史](https://www.taotielhc.cc/lottery/xam_lhc/history)
- [新澳 AI 智算 · 最近 30 期](https://1386668.com/tools/trend/xinao/)

可用 `SIXCOUNT_MACAU_DRAW_URL`、`SIXCOUNT_OLD_MACAU_DRAW_URL`、`SIXCOUNT_HK_DRAW_URL` 指定自己的 HTTPS JSON 源。地址可用 `{issue}` 占位符。返回一条记录或记录数组，约定如下。

```json
{"region":"Macau","issue":"2026327","date":"2026-11-23","numbers":[21,49,7,41,46,36,45]}
```

### 指定会话的微信连接器

可选依赖为 Windows 电脑微信和 [`wechatauto-replica`](https://github.com/fanyuantaier/wechatauto-replica)。需要发图片总结时另装 Pillow。电脑微信 4.1.15.56 与 `wechatauto-replica` 1.3.0.1 已通过单群新消息入账、自动文字回执及 PNG 发送验收。多群长时间运行、断线恢复和其他微信版本尚待验证。

```powershell
python -m pip install wechatauto-replica Pillow
python -B -X utf8 tools/wechat_connector.py --resolve "此处填你要绑定的群聊名称"
python -B -X utf8 tools/wechat_connector.py
```

将解析出来的会话标识填入后台的对应会话并启用。连接器启动时只订阅名单中的已绑定会话，新增或重绑时重启连接器。每条入账前复核名单和会话标识；停用会话立即阻止后续入账。若后台使用自定义 `--db`，连接器也要指定同一个路径。

加 `--reply` 且开启该会话的「允许自动回执和查询回复」，才会尝试发微信回执。来自该会话已配置查询人的入站独立口令「报表」「总结」「图片总结」只返回本会话的数据。报表不会跨群发送。 Windows 发送图片使用微软雅黑生成的分页 PNG。回执结果未知时保留记录，重复投递不会再次入账或自动重发。

### 验证

```powershell
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 tools/verify_knowledge.py
```

## 阅读入口

- [已确认需求与待决定项](docs/01-需求与边界.md)
- [关键词、自动回复与处理流程](docs/02-关键词与回复.md)
- [用户提供资料的证据分析](docs/03-参考证据分析.md)
- [飞单账务、赔率与风险](docs/04-账务与风险.md)
- [实施顺序和验收清单](docs/05-实施与验收.md)
- [原文、规范写法、识别知识库](knowledge/recognition/README.md)
- [识别核心接入与迁入范围](docs/06-识别核心接入.md)
- [迁入来源与摘要](knowledge/provenance.json)
- [本次检查结果](knowledge/validation.json)

## 本地查看原文识别结果

需要Python 3.12，无第三方依赖。在仓库根目录运行：

```text
python -B -X utf8 tools/recognize.py --text "香港：07.18各20"
python -B -X utf8 tools/verify_knowledge.py
```

第一个命令输出原文、规则预处理文本、地区、结构化明细及四池金额，不写账本、不联网、不发微信。预处理文本不冒充AI规范化。第二个命令检查知识库种子的原文/规范文本在多配置下等价、人工复核拦截和基本金额对象。

飞单的既有设计约定是登记即生效，无需接手人确认。历史需求文档仍保留原本的确认范围及证据。
